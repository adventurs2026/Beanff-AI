import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.services.llm import complete_with_tools, stream_complete
from app.services.usage import UsageCollector, usage_scope
from app.settings import Settings
from model_fixtures import MODEL, configure_models, settings


class UsageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        configure_models(self)

    async def test_native_calls_count_cached_prompt_and_each_repair_separately(self):
        result = SimpleNamespace(usage={'prompt_tokens': 1000, 'completion_tokens': 40, 'prompt_tokens_details': {'cached_tokens': 700}},
            choices=[SimpleNamespace(message=SimpleNamespace(content='OK', tool_calls=[]))])
        collector = UsageCollector()
        with usage_scope(collector), patch('app.services.llm.acompletion', new=AsyncMock(return_value=result)):
            await complete_with_tools([], settings(), [], model=MODEL)
            await complete_with_tools([], settings(), [], model=MODEL)
        self.assertEqual(len(collector.records), 2)
        self.assertNotEqual(collector.records[0].call_id, collector.records[1].call_id)
        self.assertEqual(collector.records[0].uncached_prompt_tokens, 300)
        self.assertEqual(collector.records[0].response_tokens, 40)

    async def test_stream_captures_usage_only_chunk_without_choices(self):
        async def chunks():
            yield {'choices': [{'delta': {'content': 'Hi'}}]}
            yield {'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 2}}
        collector = UsageCollector()
        with usage_scope(collector), patch('app.services.llm.acompletion', new=AsyncMock(return_value=chunks())) as provider:
            self.assertEqual([s async for s in stream_complete([], settings(), model=MODEL)], ['Hi'])
        self.assertTrue(provider.call_args.kwargs['stream_options']['include_usage'])
        record = collector.records[0]
        self.assertEqual(record.prompt_tokens, 12)
        self.assertIsNone(record.cached_prompt_tokens)
        self.assertIsNone(record.uncached_prompt_tokens)

    async def test_failed_call_is_unknown_not_zero(self):
        collector = UsageCollector()
        with usage_scope(collector), patch('app.services.llm.acompletion', new=AsyncMock(side_effect=RuntimeError('offline'))):
            with self.assertRaises(Exception): await complete_with_tools([], settings(), [], model=MODEL)
        self.assertEqual(collector.records[0].status, 'unavailable')
        self.assertIsNone(collector.records[0].prompt_tokens)

    async def test_live_usage_precedes_final_and_has_same_id(self):
        import json
        from app.routers.assistant import _stream_events
        from app.services.assistant import PreparedAnswer
        async def chunks():
            yield {'choices': [{'delta': {'content': 'Hi'}}]}
            yield {'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 2}}
        prepared = PreparedAnswer(model=MODEL, messages=[], evidence_by_id={}, no_evidence=None)
        with patch('app.services.llm.acompletion', new=AsyncMock(return_value=chunks())):
            events = [event async for event in _stream_events(prepared, settings(), 'test')]
        self.assertTrue(events[0].startswith('event: usage'))
        self.assertTrue(events[-1].startswith('event: complete'))
        final = json.loads(events[-1].split('data: ')[1])
        reported = json.loads(next(event for event in events if '"status": "reported"' in event).split('data: ')[1])
        self.assertEqual(final['usage'][0], reported['usage'])

    async def test_concurrent_requests_do_not_share_usage(self):
        import asyncio
        from app.services.usage import UsageCall
        async def collect(model):
            collector = UsageCollector()
            with usage_scope(collector):
                await asyncio.sleep(0)
                call = UsageCall(model)
                call.report({'prompt_tokens': 10, 'completion_tokens': 1})
            return collector.records
        first, second = await asyncio.gather(collect('first'), collect('second'))
        self.assertEqual([row.model for row in first], ['first'])
        self.assertEqual([row.model for row in second], ['second'])

    async def test_cache_write_and_malformed_counters(self):
        from app.services.usage import UsageCall
        collector = UsageCollector()
        with usage_scope(collector):
            call = UsageCall('test')
            call.report({'prompt_tokens': 1000, 'completion_tokens': 20, 'prompt_tokens_details': {'cached_tokens': 600, 'cache_write_tokens': 100}})
            self.assertEqual(collector.records[0].uncached_prompt_tokens, 400)
            self.assertEqual(collector.records[0].cache_write_tokens, 100)
            call.report({'prompt_tokens': 10, 'completion_tokens': -1, 'prompt_tokens_details': {'cached_tokens': 100}})
        self.assertIsNone(collector.records[0].cached_prompt_tokens)
        self.assertIsNone(collector.records[0].response_tokens)
