import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from app.knowledge.config import KnowledgeConfig, get_config, save_config
from app.knowledge.processing import process_unit
from app.state_files import read_json, write_json


class PrivateProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = SimpleNamespace(state_dir=Path(self.temp.name), openrouter_api_key='public-secret')
        self.config = dict(provider='openai_compatible', base_url='http://127.0.0.1:8080/v1', text_model='local-model')

    def test_manual_model_and_private_key_are_endpoint_scoped_and_not_portable(self):
        saved = save_config(self.base, {**self.config, 'api_key':'private-secret'})
        self.assertTrue(saved['api_key_set'])
        self.assertNotIn('private-secret', json.dumps(saved))
        self.assertNotIn('private-secret', json.dumps(get_config(self.base)))
        self.assertNotIn('private-secret', (self.base.state_dir / 'knowledge-config.json').read_text())
        self.assertTrue(save_config(self.base, self.config)['api_key_set'])
        self.assertFalse(save_config(self.base, {**self.config, 'base_url':'http://localhost:9090/v1'})['api_key_set'])

    def test_default_internal_configuration_keeps_legacy_fingerprint(self):
        self.assertEqual(get_config(self.base), {'text_model':'', 'video_model':'', 'languages':['zh-Hant','zh-Hans','zh','en']})

    def test_private_completion_skips_catalog_and_never_uses_openrouter_key(self):
        save_config(self.base, self.config)
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps(dict(content='Use 18 g coffee.', topics=['brewing'], classification_confident=True, knowledge_confident=True, reason='Recipe'))}}]})
        client = httpx.Client(transport=httpx.MockTransport(respond))
        with patch('httpx.Client', return_value=client):
            result = process_unit({'kind':'text','key':'p1','content':'Use 18 g coffee.'}, get_config(self.base), self.base)
        self.assertEqual(result['status'], 'approved')
        self.assertEqual(len(requests), 1)
        self.assertEqual(str(requests[0].url), self.config['base_url'] + '/chat/completions')
        self.assertNotIn('authorization', requests[0].headers)
        payload = json.loads(requests[0].content)
        self.assertNotIn('provider', payload)
        self.assertNotIn('temperature', payload)
        self.assertEqual(payload['response_format']['type'], 'json_schema')

    def test_url_rejects_credentials_queries_fragments_and_non_http_schemes(self):
        for url in ('file:///tmp/api', 'http://user:secret@localhost/v1', 'http://localhost/v1?key=secret', 'http://localhost/v1#fragment'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                KnowledgeConfig.model_validate({**self.config, 'base_url':url})

    def test_key_only_save_retries_failed_jobs_without_removing_chunks(self):
        save_config(self.base, self.config)
        job = self.base.state_dir / 'knowledge-jobs' / 'source.json'
        write_json(job, {'status':'failed','config_hash':'unchanged','results':{'unit':'retained'}})
        save_config(self.base, {**self.config, 'api_key':'replacement'})
        self.assertEqual(read_json(job)['results'], {'unit':'retained'})
        self.assertTrue(job.with_name('source.retry.json').exists())


    def test_large_failed_job_does_not_block_config_save(self):
        save_config(self.base, self.config)
        job = self.base.state_dir / 'knowledge-jobs' / 'source.json'
        write_json(job, {'status':'failed','results':{'unit':'retained' * 160000}})
        result = save_config(self.base, {**self.config, 'api_key':'replacement'})
        self.assertTrue(result['api_key_set'])
        self.assertTrue(job.with_name('source.retry.json').exists())

    def test_formats_optional_auth_and_output_limit(self):
        from app.knowledge.provider import completion
        for mode in ('json_schema', 'json_object', 'text'):
            config = {**self.config, 'response_format': mode, 'max_output_tokens': 1234}
            save_config(self.base, {**config, 'api_key':'private-secret'})
            requests = []
            client = httpx.Client(transport=httpx.MockTransport(lambda request: requests.append(request) or httpx.Response(200, json={})))
            with patch('httpx.Client', return_value=client):
                completion(self.base, config, 'local-model', [], {}, 'test')
            payload = json.loads(requests[0].content)
            self.assertEqual(payload['max_tokens'], 1234)
            self.assertEqual(requests[0].headers['authorization'], 'Bearer private-secret')
            self.assertNotIn('provider', payload)
            if mode == 'text':
                self.assertNotIn('response_format', payload)
            else:
                self.assertEqual(payload['response_format']['type'], mode)
        self.assertFalse(save_config(self.base, {**self.config, 'clear_api_key':True})['api_key_set'])

    def test_disconnected_vpn_fails_before_any_http_request(self):
        from app.knowledge.provider import completion
        config = {**self.config, 'vpn_enabled':True}
        save_config(self.base, config)
        with patch('httpx.Client', side_effect=AssertionError('must not bypass disconnected VPN')):
            with self.assertRaises(ConnectionError):
                completion(self.base, config, 'local-model', [], {}, 'test')

    def test_video_completion_uses_private_endpoint_and_manual_model(self):
        from app.knowledge.acquisition import _fetch_video
        save_config(self.base, self.config)
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={'choices':[{'message':{'content':'{"status":"ok","content":"Bloom 30 seconds."}'}}]})
        client = httpx.Client(transport=httpx.MockTransport(respond))
        with patch('httpx.Client', return_value=client):
            result = _fetch_video('https://www.youtube.com/watch?v=abcdefghijk', 'local-video', self.base, self.config)
        self.assertEqual(result[0]['text'], 'Bloom 30 seconds.')
        self.assertEqual(len(requests), 1)
        self.assertEqual(str(requests[0].url), self.config['base_url'] + '/chat/completions')
        self.assertNotIn('authorization', requests[0].headers)

    def test_transient_video_failures_preserve_retry_after(self):
        from app.knowledge.acquisition import acquire_youtube
        request = httpx.Request('POST', self.config['base_url'] + '/chat/completions')
        response = httpx.Response(429, request=request, headers={'Retry-After':'120'})
        exc = httpx.HTTPStatusError('private-secret', request=request, response=response)
        with patch('app.knowledge.acquisition._fetch_transcript', return_value=[]), patch('app.knowledge.acquisition._fetch_subtitles', return_value=[]), patch('app.knowledge.acquisition._fetch_video', side_effect=exc):
            with self.assertRaises(httpx.HTTPStatusError) as caught:
                acquire_youtube('https://youtu.be/abcdefghijk', self.base.state_dir / 'acquisition', self.config, self.base)
        self.assertEqual(caught.exception.response.headers['Retry-After'], '120')
        self.assertNotIn('private-secret', (self.base.state_dir / 'acquisition/acquisition.json').read_text())


class PrivateCatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = SimpleNamespace(state_dir=Path(self.temp.name), openrouter_api_key='public-secret')
        self.config = dict(provider='openai_compatible', base_url='http://localhost:8080/v1', text_model='local-model')
        save_config(self.base, {**self.config, 'api_key': 'private-secret'})

    async def test_missing_catalog_supports_manual_ids_and_connection_does_not_generate(self):
        from app.knowledge.models import processing_models, test_connection
        requests = []
        client_type = httpx.AsyncClient
        def respond(request):
            requests.append(request)
            return httpx.Response(404)
        def client(**options):
            self.assertFalse(options['follow_redirects'])
            self.assertFalse(options['trust_env'])
            return client_type(transport=httpx.MockTransport(respond), **options)
        with patch('httpx.AsyncClient', side_effect=client):
            models = await processing_models(self.base, self.config)
            connection = await test_connection(self.base, self.config)
        self.assertTrue(models['manual_models'])
        self.assertFalse(models['catalog_available'])
        self.assertTrue(connection['ok'])
        self.assertIn('unverified', connection['message'])
        for request in requests:
            self.assertEqual(request.method, 'GET')
            self.assertEqual(str(request.url), self.config['base_url'] + '/models')
            self.assertEqual(request.headers['authorization'], 'Bearer private-secret')

    async def test_custom_catalog_keeps_safe_prices_and_only_advertised_video_choices(self):
        from app.knowledge.models import processing_models
        rows = [
            {'id':'local-text', 'name':'Local text', 'pricing':{'prompt':'0.001','completion':'NaN','secret':'hidden'}},
            {'id':'local-video', 'name':'Local video', 'architecture':{'input_modalities':['video','text']}, 'pricing':{'prompt':0,'completion':'0.002'}},
        ]
        with patch('app.knowledge.provider.catalog', return_value=rows):
            result = await processing_models(self.base, self.config)
        self.assertEqual([row['id'] for row in result['video_models']], ['local-video'])
        self.assertEqual(result['text_models'][0]['name'], 'Local text')
        self.assertEqual(result['text_models'][0]['pricing'], {'prompt':'0.001','completion':None})

    async def test_catalog_errors_and_redirects_never_fallback_or_leak_provider_body(self):
        from app.knowledge.models import processing_models
        from app.errors import LLMProviderError
        client_type = httpx.AsyncClient
        for status in (302, 401, 500):
            requests = []
            def respond(request):
                requests.append(request)
                return httpx.Response(status, headers={'Location':'https://openrouter.ai/api/v1/models'}, text='private-secret')
            with self.subTest(status=status), patch('httpx.AsyncClient', side_effect=lambda **options: client_type(transport=httpx.MockTransport(respond), **options)):
                with self.assertRaises(LLMProviderError) as caught:
                    await processing_models(self.base, self.config)
                self.assertNotIn('private-secret', str(caught.exception))
                self.assertEqual(len(requests), 1)


class PrivateProviderRoutes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.main import app
        from app.settings import Settings
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Settings(_env_file=None, state_dir=Path(self.temp.name), admin_public_url='https://admin.example.com', openrouter_api_key='public-secret')
        self.enterContext(patch('app.admin_access.get_base_settings', return_value=self.base))
        self.enterContext(patch('app.routers.knowledge_admin.get_base_settings', return_value=self.base))
        self.session = self.enterContext(patch('app.services.admin_auth.get_session', return_value={'csrf_token':'csrf'}))
        self.headers = {'Origin':'https://admin.example.com','X-CSRF-Token':'csrf'}
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://admin.example.com')
        self.addAsyncCleanup(self.client.aclose)
        self.config = dict(provider='openai_compatible', base_url='http://localhost:8080/v1', text_model='local-model', api_key='private-secret')

    async def test_public_config_is_write_only_and_validation_does_not_echo_keys(self):
        response = await self.client.put('/api/v1/admin/knowledge/config', json=self.config, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()['api_key_set'])
        self.assertNotIn('api_key', {key for key in response.json() if key != 'api_key_set'})
        self.assertNotIn('private-secret', response.text)
        response = await self.client.get('/api/v1/admin/knowledge/config')
        self.assertNotIn('private-secret', response.text)
        response = await self.client.put('/api/v1/admin/knowledge/config', json={**self.config, 'base_url':'file:///invalid'}, headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn('private-secret', response.text)

    async def test_connection_is_admin_and_csrf_protected_and_uses_saved_config(self):
        save_config(self.base, self.config)
        response = await self.client.post('/api/v1/admin/knowledge/connection')
        self.assertEqual(response.status_code, 403)
        with patch('app.knowledge.provider.catalog', return_value=[{'id':'local-model'}]) as catalog:
            response = await self.client.post('/api/v1/admin/knowledge/connection', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['model_count'], 1)
        self.assertEqual(catalog.call_args.args[1]['base_url'], self.config['base_url'])
        self.assertNotIn('api_key', catalog.call_args.args[1])
        self.session.return_value = None
        response = await self.client.post('/api/v1/admin/knowledge/connection', headers=self.headers)
        self.assertEqual(response.status_code, 401)


if __name__ == '__main__':
    unittest.main()
