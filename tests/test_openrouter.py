import asyncio
import base64
import hashlib
import hmac
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError

from app.schemas import ChatRequest
from app.services import llm
from app.settings import Settings


MODELS = [
    {'id': model, 'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']},
     'supported_parameters': ['tools', 'tool_choice'], 'pricing': {'prompt': '0.000001', 'completion': '0.000002'}}
    for model in ['vendor/first', 'vendor/second']
]


def token(settings, **extra):
    def segment(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b'=').decode()
    now = int(time.time())
    payload = {'sub': 'test', 'aud': 'beanff-agent-chat', 'scope': 'assistant:chat:stream',
               'iat': now, 'exp': now + 60, **extra}
    unsigned = segment({'alg': 'HS256'}) + '.' + segment(payload)
    signature = hmac.new(settings.agent_shared_secret.encode(), unsigned.encode(), hashlib.sha256).digest()
    return unsigned + '.' + base64.urlsafe_b64encode(signature).rstrip(b'=').decode()


class ModelContractTests(unittest.TestCase):
    def test_request_has_no_model_default(self):
        for payload in ({}, {'model': ''}, {'model': ' '}, {'model': None}, {'model': ['vendor/first']},
                        {'model': 'openai/vendor/first'}, {'model': '@preset/example'}, {'model': 'openrouter/auto'},
                        {'model': 'openrouter/free'}, {'model': 'openrouter/bodybuilder'}):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                ChatRequest(question='brew', **payload)

    def test_exact_catalog_id_is_preserved(self):
        self.assertEqual(ChatRequest(question='brew', model='vendor/model:free').model, 'vendor/model:free')


class OpenRouterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # These tests exercise model contracts; admin access has its own route tests.
        from app.main import app
        from app.admin_access import require_admin
        app.dependency_overrides[require_admin] = lambda: {"csrf_token": "model-test", "expires_at": 9999999999}
        self.addCleanup(app.dependency_overrides.pop, require_admin, None)
        from app.services import model_selection
        self.settings = Settings(_env_file=None, openrouter_api_key='backend-test-key', agent_shared_secret='test-secret')
        self.fetch = self.enterContext(patch.object(model_selection, '_fetch_catalog', new=AsyncMock(return_value=MODELS)))
        self.enterContext(patch('app.services.assistant.get_settings', return_value=self.settings))
        self.enterContext(patch('app.routers.assistant.get_settings', return_value=self.settings))

    async def test_all_completion_types_route_exact_model_and_disable_fallbacks(self):
        async def chunks():
            yield {'choices': [{'delta': {'content': 'answer'}}]}
        result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='answer', tool_calls=[]))])
        with patch('app.services.llm.acompletion', new=AsyncMock(side_effect=[result, chunks(), result])) as provider:
            self.assertEqual(await llm.complete([], self.settings, model='vendor/first'), 'answer')
            self.assertEqual([part async for part in llm.stream_complete([], self.settings, model='vendor/second')], ['answer'])
            self.assertEqual(await llm.complete_with_tools([], self.settings, [{'type': 'function'}], model='vendor/first'), ('answer', []))
        for call, model in zip(provider.call_args_list, ['vendor/first', 'vendor/second', 'vendor/first']):
            self.assertEqual(call.kwargs['model'], 'openrouter/' + model)
            self.assertEqual(call.kwargs['api_base'], 'https://openrouter.ai/api/v1')
            self.assertEqual(call.kwargs['api_key'], 'backend-test-key')
            self.assertEqual(call.kwargs['num_retries'], 0)
            self.assertFalse(call.kwargs['extra_body']['provider']['allow_fallbacks'])
            self.assertTrue(call.kwargs['extra_body']['provider']['require_parameters'])
            self.assertNotIn('fallbacks', call.kwargs)
            self.assertNotIn('models', call.kwargs)
        self.assertEqual(provider.call_args.kwargs['tools'], [{'type': 'function'}])

    async def test_interleaved_requests_keep_model_and_usage_isolated(self):
        from app.services.usage import UsageCollector, usage_scope
        entered = asyncio.Event()
        async def provider(**kwargs):
            if kwargs['model'] == 'openrouter/vendor/first':
                entered.set()
                await asyncio.sleep(0.01)
            else:
                await entered.wait()
            return SimpleNamespace(usage={'prompt_tokens': 10, 'completion_tokens': 2},
                choices=[SimpleNamespace(message=SimpleNamespace(content=kwargs['model']))])
        async def run(model):
            collector = UsageCollector()
            with usage_scope(collector):
                answer = await llm.complete([], self.settings, model=model)
            return answer, [record.model for record in collector.records]
        with patch('app.services.llm.acompletion', new=provider):
            results = await asyncio.gather(run('vendor/first'), run('vendor/second'))
        self.assertEqual(results, [('openrouter/vendor/first', ['vendor/first']), ('openrouter/vendor/second', ['vendor/second'])])

    async def test_unknown_model_rejected_before_retrieval_or_no_evidence(self):
        from app.services.assistant import prepare_brewing_answer
        with patch('app.services.assistant.get_search_index') as search:
            with self.assertRaises(llm.LLMProviderError) as error:
                await prepare_brewing_answer(ChatRequest(question='brew', model='vendor/missing'))
        self.assertEqual(error.exception.code, 'model_invalid')
        self.assertIn('contact customer service', error.exception.message)
        search.assert_not_called()

    async def test_catalog_reads_are_fresh_and_failure_is_fail_closed(self):
        from app.services import model_selection
        await model_selection.validate_model('vendor/first', self.settings)
        await model_selection.validate_model('vendor/second', self.settings)
        self.assertEqual(self.fetch.await_count, 2)
        self.fetch.return_value = [MODELS[1]]
        with self.assertRaises(llm.LLMProviderError) as error:
            await model_selection.validate_model('vendor/first', self.settings)
        self.assertEqual(error.exception.code, 'model_invalid')
        self.fetch.side_effect = httpx.ConnectError('private upstream diagnostic')
        with self.assertRaises(llm.LLMProviderError) as error:
            await model_selection.validate_model('vendor/second', self.settings)
        self.assertEqual(error.exception.code, 'model_unavailable')
        self.assertNotIn('private', error.exception.message)

    async def test_non_text_and_unsupported_tools_fail_without_provider_calls(self):
        from app.services import model_selection
        for entry, tools in [({'architecture': {'input_modalities': ['image'], 'output_modalities': ['text']}}, False),
                             ({'architecture': {'input_modalities': ['text'], 'output_modalities': ['image']}}, False),
                             ({'architecture': {'input_modalities': ['text'], 'output_modalities': ['text', 'image']}}, False),
                             ({'supported_parameters': []}, True),
                             ({'supported_parameters': ['tools']}, True),
                             ({'supported_parameters': [{'tools': True}]}, True),
                             ({'supported_parameters': 1}, False)]:
            with self.subTest(entry=entry):
                self.fetch.return_value = [{**MODELS[0], **entry}]
                with self.assertRaises(llm.LLMProviderError) as error:
                    await model_selection.validate_model('vendor/first', self.settings, require_tools=tools)
                self.assertEqual(error.exception.code, 'model_invalid')

    async def test_unsupported_temperature_is_omitted_without_changing_model(self):
        result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='answer'))])
        with patch('app.services.llm.acompletion', new=AsyncMock(return_value=result)) as provider:
            await llm.complete([], self.settings, model='vendor/first')
        self.assertNotIn('temperature', provider.call_args.kwargs)
        self.assertEqual(provider.call_args.kwargs['model'], 'openrouter/vendor/first')

    async def test_supported_temperature_is_forwarded(self):
        self.fetch.return_value = [{**MODELS[0], 'supported_parameters': ['temperature']}]
        result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='answer'))])
        with patch('app.services.llm.acompletion', new=AsyncMock(return_value=result)) as provider:
            await llm.complete([], self.settings, model='vendor/first')
        self.assertEqual(provider.call_args.kwargs['temperature'], self.settings.chat_temperature)

    async def test_litellm_sends_exact_openrouter_wire_contract(self):
        self.fetch.return_value = [{**MODELS[0], 'reasoning': {'default_enabled': True, 'supports_max_tokens': True}}]
        sent = []
        async def send(client, request, **kwargs):
            sent.append(request)
            return httpx.Response(200, request=request, json={
                'id': 'fixture', 'object': 'chat.completion', 'created': 1, 'model': 'vendor/first',
                'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'answer'}}],
                'usage': {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2},
            })
        tools = [{'type': 'function', 'function': {'name': 'suggest_items', 'parameters': {'type': 'object', 'properties': {}}}}]
        with patch('httpx.AsyncClient.send', new=send):
            answer, _ = await llm.complete_with_tools([{'role': 'user', 'content': 'test'}], self.settings, tools, model='vendor/first')
        self.assertEqual(answer, 'answer')
        self.assertEqual(len(sent), 1)
        self.assertEqual(str(sent[0].url), 'https://openrouter.ai/api/v1/chat/completions')
        body = json.loads(sent[0].content)
        self.assertEqual(body['model'], 'vendor/first')
        self.assertEqual(body['provider'], {'allow_fallbacks': False, 'require_parameters': True})
        self.assertEqual(body['reasoning'], {'max_tokens': 512})
        self.assertEqual(body['max_tokens'], 4096)
        self.assertEqual(body['tools'], tools)
        self.assertNotIn('models', body)

    async def test_tool_request_caps_reasoning_when_catalog_supports_budget(self):
        self.fetch.return_value = [{**MODELS[0], 'reasoning': {'default_enabled': True, 'supports_max_tokens': True}}]
        result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='answer', tool_calls=[]))])
        with patch('app.services.llm.acompletion', new=AsyncMock(return_value=result)) as provider:
            await llm.complete_with_tools([{'role': 'user', 'content': 'test'}], self.settings, [], model='vendor/first')
        self.assertEqual(provider.call_args.kwargs['max_tokens'], 4096)
        self.assertEqual(provider.call_args.kwargs['extra_body']['reasoning'], {'max_tokens': 512})

    async def test_provider_failure_uses_customer_service_error_without_retry(self):
        with patch('app.services.llm.acompletion', new=AsyncMock(side_effect=RuntimeError('secret upstream failure'))) as provider:
            with self.assertRaises(llm.LLMProviderError) as error:
                await llm.complete([], self.settings, model='vendor/first')
        self.assertEqual(provider.await_count, 1)
        self.assertEqual(error.exception.code, 'model_unavailable')
        self.assertIn('contact customer service', error.exception.message)
        self.assertNotIn('secret', error.exception.message)

    async def test_stream_failure_logs_safe_upstream_status_for_diagnosis(self):
        class ProviderFailure(Exception):
            status_code = 402
        with patch('app.services.llm.acompletion', new=AsyncMock(side_effect=ProviderFailure('SECRET provider response'))):
            with self.assertLogs('app.services.llm', level='WARNING') as captured:
                with self.assertRaises(llm.LLMProviderError):
                    _ = [part async for part in llm.stream_complete([], self.settings, model='vendor/first')]
        self.assertIn('upstream_status=402', ' '.join(captured.output))
        self.assertNotIn('SECRET', ' '.join(captured.output))

    async def test_tool_failure_logs_safe_upstream_status_for_diagnosis(self):
        class ProviderFailure(Exception):
            status_code = 402

        with patch('app.services.llm.acompletion', new=AsyncMock(side_effect=ProviderFailure('SECRET provider response'))):
            with self.assertLogs('app.services.llm', level='WARNING') as captured:
                with self.assertRaises(llm.LLMProviderError):
                    await llm.complete_with_tools([], self.settings, [], model='vendor/first')
        logged = ' '.join(captured.output)
        self.assertIn('mode=tools', logged)
        self.assertIn('upstream_status=402', logged)
        self.assertNotIn('SECRET', logged)

    async def test_provider_rate_limit_is_distinct_for_all_completion_types_without_retry(self):
        from litellm import RateLimitError
        for mode in ['complete', 'stream', 'tools']:
            failure = RateLimitError('private upstream diagnostic', llm_provider='openrouter', model='vendor/first')
            with self.subTest(mode=mode), patch('app.services.llm.acompletion', new=AsyncMock(side_effect=failure)) as provider:
                with self.assertRaises(llm.LLMProviderError) as error:
                    if mode == 'stream':
                        _ = [part async for part in llm.stream_complete([], self.settings, model='vendor/first')]
                    elif mode == 'tools':
                        await llm.complete_with_tools([], self.settings, [], model='vendor/first')
                    else:
                        await llm.complete([], self.settings, model='vendor/first')
                self.assertEqual(error.exception.code, 'model_rate_limited')
                self.assertEqual(error.exception.status_code, 429)
                self.assertIn('rate limited', error.exception.message)
                self.assertIn('contact customer service', error.exception.message)
                self.assertNotIn('private', error.exception.message)
                self.assertEqual(provider.await_count, 1)

    async def test_provider_payment_required_is_distinct_for_all_completion_types(self):
        class PaymentRequired(Exception):
            status_code = 402

        for mode in ['complete', 'stream', 'tools']:
            with self.subTest(mode=mode), patch('app.services.llm.acompletion', new=AsyncMock(side_effect=PaymentRequired('SECRET billing details'))):
                with self.assertRaises(llm.LLMProviderError) as error:
                    if mode == 'stream':
                        _ = [part async for part in llm.stream_complete([], self.settings, model='vendor/first')]
                    elif mode == 'tools':
                        await llm.complete_with_tools([], self.settings, [], model='vendor/first')
                    else:
                        await llm.complete([], self.settings, model='vendor/first')
                self.assertEqual(error.exception.code, 'model_budget_exhausted')
                self.assertEqual(error.exception.status_code, 503)
                self.assertIn('credit or spending limit', error.exception.message)
                self.assertNotIn('SECRET', error.exception.message)

    async def test_empty_or_malformed_completion_has_safe_model_error(self):
        responses = [SimpleNamespace(choices=[]), SimpleNamespace(choices=None),
                     SimpleNamespace(choices=[SimpleNamespace(message=None)]),
                     *[SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=value))])
                       for value in ['', '   ', None, [], [{'type': 'image'}]]]]
        for response in responses:
            with self.subTest(response=response), patch('app.services.llm.acompletion', new=AsyncMock(return_value=response)):
                with self.assertRaises(llm.LLMProviderError) as error:
                    await llm.complete([], self.settings, model='vendor/first')
                self.assertEqual(error.exception.code, 'invalid_model_response')
                self.assertIn('contact customer service', error.exception.message)

    async def test_whitespace_stream_and_tools_response_are_errors(self):
        async def chunks():
            yield {'choices': [{'delta': {'content': '  '}}]}
        with patch('app.services.llm.acompletion', new=AsyncMock(return_value=chunks())):
            with self.assertRaises(llm.LLMProviderError):
                _ = [text async for text in llm.stream_complete([], self.settings, model='vendor/first')]
        result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='  ', tool_calls=[]))])
        with patch('app.services.llm.acompletion', new=AsyncMock(return_value=result)):
            with self.assertRaises(llm.LLMProviderError):
                await llm.complete_with_tools([], self.settings, [], model='vendor/first')

    async def test_empty_tool_response_logs_finish_reason_and_token_counts_without_content(self):
        response = SimpleNamespace(
            choices=[SimpleNamespace(finish_reason='length', message=SimpleNamespace(content=None, tool_calls=[]))],
            usage=SimpleNamespace(completion_tokens=1800, completion_tokens_details=SimpleNamespace(reasoning_tokens=1799)),
        )
        with patch('app.services.llm.acompletion', new=AsyncMock(return_value=response)):
            with self.assertLogs('app.services.llm', level='WARNING') as captured:
                with self.assertRaises(llm.LLMProviderError):
                    await llm.complete_with_tools([], self.settings, [], model='vendor/first')
        logged = ' '.join(captured.output)
        self.assertIn('mode=tools', logged)
        self.assertIn('finish_reason=length', logged)
        self.assertIn('completion_tokens=1800', logged)
        self.assertIn('reasoning_tokens=1799', logged)

    async def test_missing_key_does_not_use_legacy_provider_environment(self):
        with patch('app.services.llm.acompletion', new=AsyncMock()) as provider:
            with self.assertRaises(llm.LLMProviderError) as error:
                await llm.complete([], Settings(_env_file=None, openrouter_api_key='', chat_model='vendor/first', chat_api_key='old'), model='vendor/first')
        self.assertEqual(error.exception.code, 'model_not_configured')
        provider.assert_not_called()

    async def test_all_routes_require_model_with_safe_json_error(self):
        from app.main import app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            for route in ['chat', 'chat/ui/stream', 'chat/stream']:
                for model in [None, '', ' ', ['vendor/first'], 'openrouter/auto', 'vendor/missing']:
                    body = {'question': 'brew'}
                    if model is not None:
                        body['model'] = model
                    headers = {'Authorization': 'Bearer ' + token(self.settings, model=model)}
                    response = await client.post('/api/v1/assistant/' + route, json=body, headers=headers)
                    with self.subTest(route=route, model=model):
                        self.assertEqual(response.status_code, 422)
                        self.assertIn(response.json()['error']['code'], ['model_required', 'model_invalid'])
                        self.assertIn('contact customer service', response.json()['error']['message'])

    async def test_signed_model_mismatch_and_missing_claim_rejected_before_search(self):
        from app.main import app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            with patch('app.services.assistant.get_search_index') as search:
                for claims in [{}, {'model': 'vendor/second'}, {'model': ['vendor/first']}]:
                    response = await client.post('/api/v1/assistant/chat/stream', json={'question': 'brew', 'model': 'vendor/first'},
                        headers={'Authorization': 'Bearer ' + token(self.settings, **claims)})
                    self.assertEqual(response.status_code, 422)
                    self.assertEqual(response.json()['error']['code'], 'model_invalid')
                    self.assertIn('contact customer service', response.json()['error']['message'])
                search.assert_not_called()

    async def test_matching_signed_model_allows_no_evidence_response(self):
        from app.main import app
        with patch('app.services.assistant.get_search_index'), patch('app.services.assistant.search_index', return_value={'hits': []}):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.post('/api/v1/assistant/chat/stream', json={'question': 'brew', 'model': 'vendor/first'},
                    headers={'Authorization': 'Bearer ' + token(self.settings, model='vendor/first')})
        self.assertEqual(response.status_code, 200)
        self.assertIn('event: complete', response.text)

    async def test_catalog_outage_returns_json_error_before_any_stream_or_retrieval(self):
        from app.main import app
        self.fetch.side_effect = httpx.ConnectError('private upstream diagnostic')
        headers = {'Authorization': 'Bearer ' + token(self.settings, model='vendor/first')}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            with patch('app.services.assistant.get_search_index') as search:
                for route in ['chat', 'chat/ui/stream', 'chat/stream']:
                    response = await client.post('/api/v1/assistant/' + route,
                        json={'question': 'brew', 'model': 'vendor/first'}, headers=headers)
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.json()['error']['code'], 'model_unavailable')
                    self.assertIn('contact customer service', response.json()['error']['message'])
                search.assert_not_called()

    async def test_provider_outage_is_safe_json_or_sse_error_without_fallback_answer(self):
        from app.main import app
        body = {'question': 'brew', 'model': 'vendor/first',
                'page_context': {'title': 'Coffee', 'url': 'https://example.com', 'content': 'Coffee'}}
        headers = {'Authorization': 'Bearer ' + token(self.settings, model='vendor/first')}
        with patch('app.services.assistant.get_search_index'), patch('app.services.assistant.search_index', return_value={'hits': []}), \
             patch('app.services.llm.acompletion', new=AsyncMock(side_effect=RuntimeError('private upstream diagnostic'))) as provider:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.post('/api/v1/assistant/chat', json=body)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()['error']['code'], 'model_unavailable')
                for route in ['chat/ui/stream', 'chat/stream']:
                    response = await client.post('/api/v1/assistant/' + route, json=body, headers=headers)
                    self.assertIn('event: error', response.text)
                    self.assertIn('contact customer service', response.text)
                    self.assertNotIn('event: complete', response.text)
                    self.assertNotIn('private upstream diagnostic', response.text)
        self.assertEqual(provider.await_count, 3)

