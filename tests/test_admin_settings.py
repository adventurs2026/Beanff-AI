"""Runtime settings exercise real state files with paid/search boundaries replaced."""

import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from fastapi import HTTPException

from app.settings import Settings


CATALOG = [{
    'id': 'vendor/embed-one', 'name': 'Embedding One', 'context_length': 8192,
    'architecture': {'input_modalities': ['text'], 'output_modalities': ['embeddings']},
    'pricing': {'prompt': '0.00000002'},
}]


class SearchBoundary:
    def __init__(self):
        self.embedders = {'default': {'source': 'ollama', 'model': 'old-local'}}
        self.task = {'uid': 0, 'status': 'enqueued'}
        self.sent = []

    def get_index(self, uid):
        return self

    def update_embedders(self, payload):
        self.sent.append(payload)
        return SimpleNamespace(task_uid=0)

    def get_task(self, uid):
        if self.task['status'] == 'succeeded':
            self.embedders.update(self.sent[-1])
        return self.task


class AdminSettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.services import admin_settings
        self.service = admin_settings
        self.temp = tempfile.TemporaryDirectory(prefix='beanff-runtime-test-')
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.base = Settings(_env_file=None, state_dir=self.directory,
                             openrouter_api_key='private-test-key', embedding_provider='ollama',
                             embedding_model='old-local', embedding_dimensions=3)
        self.enterContext(patch('app.settings.get_base_settings', return_value=self.base))
        self.enterContext(patch.object(admin_settings, 'get_base_settings', return_value=self.base))
        self.search = SearchBoundary()
        self.enterContext(patch.object(admin_settings, 'get_client', return_value=self.search))
        self.requests = []
        self.catalog = CATALOG
        self.provider_failure = False
        self.vector = [0.1, 0.2, 0.3, 0.4]

        async def send(client, request, **kwargs):
            self.requests.append(request)
            if self.provider_failure:
                return httpx.Response(401, request=request, json={'error': 'private-test-key'})
            payload = {'data': self.catalog} if request.method == 'GET' else {
                'data': [{'index': 0, 'embedding': self.vector}], 'model': 'vendor/embed-one',
            }
            return httpx.Response(200, request=request, json=payload)
        self.enterContext(patch('httpx.AsyncClient.send', new=send))

    async def payload(self, **changes):
        current = await self.service.get_admin_settings()
        return {'revision': current['revision'], **current['values'], **changes}

    async def test_numeric_settings_persist_and_reload_without_changing_environment_embedding(self):
        from app.settings import get_settings
        before = await self.service.get_admin_settings()
        self.assertEqual(before['active_embedding']['model'], 'old-local')
        result = await self.service.save_admin_settings(await self.payload(assistant_top_k=13, chat_temperature=0.8))
        self.assertEqual(result['revision'], 1)
        current = get_settings()
        self.assertEqual((current.assistant_top_k, current.chat_temperature), (13, 0.8))
        self.assertEqual((current.embedding_provider, current.embedding_model), ('ollama', 'old-local'))
        saved = (self.directory / 'runtime-settings.json').read_text()
        self.assertNotIn('private-test-key', saved)
        self.assertNotIn('api_key', saved)
        self.assertEqual((await self.service.get_admin_settings())['revision'], 1)

    async def test_keyword_mode_disables_hybrid_without_deleting_embedders(self):
        from app.settings import get_settings
        await self.service.save_admin_settings(await self.payload(embedding_mode='keyword', embedding_model=''))
        self.assertFalse(get_settings().embedding_provider)
        self.assertFalse(get_settings().embedding_model)
        self.assertEqual(self.search.embedders['default']['model'], 'old-local')
        self.assertEqual(self.search.sent, [])

    async def test_stage_task_zero_then_activate_only_after_explicit_success(self):
        from app.settings import get_settings
        result = await self.service.save_admin_settings(await self.payload(
            embedding_mode='openrouter', embedding_model='vendor/embed-one', assistant_top_k=14))
        self.assertEqual(result['update']['state'], 'indexing')
        self.assertEqual(result['update']['task_uid'], 0)
        self.assertEqual(result['revision'], 0)
        self.assertEqual(get_settings().embedding_model, 'old-local')
        self.assertEqual(get_settings().assistant_top_k, 6)
        name, embedder = next(iter(self.search.sent[0].items()))
        self.assertNotEqual(name, 'default')
        self.assertEqual(embedder['url'], 'https://openrouter.ai/api/v1/embeddings')
        self.assertEqual(embedder['request'], {'model': 'vendor/embed-one', 'input': ['{{text}}', '{{..}}'], 'encoding_format': 'float'})
        self.assertEqual(embedder['dimensions'], 4)
        self.assertEqual(embedder['apiKey'], 'private-test-key')
        self.assertEqual((await self.service.settings_status())['revision'], 0)
        self.search.task['status'] = 'succeeded'
        result = await self.service.settings_status()
        self.assertEqual(result['revision'], 1)
        self.assertEqual(result['update']['state'], 'idle')
        self.assertEqual(result['active_embedding'], {'mode': 'openrouter', 'model': 'vendor/embed-one', 'dimensions': 4, 'name': name})
        self.assertEqual((get_settings().embedding_name, get_settings().assistant_top_k), (name, 14))
        self.assertIn('default', self.search.embedders)
        self.assertNotIn('private-test-key', (self.directory / 'runtime-settings.json').read_text())

    async def test_failed_or_canceled_job_never_activates_and_can_be_retried(self):
        from app.settings import get_settings
        for status in ['failed', 'canceled']:
            with self.subTest(status=status):
                self.search.task = {'uid': 0, 'status': 'enqueued'}
                await self.service.save_admin_settings(await self.payload(embedding_mode='openrouter', embedding_model='vendor/embed-one'))
                self.search.task = {'uid': 0, 'status': status, 'error': {'message': 'private-test-key'}}
                result = await self.service.settings_status()
                self.assertEqual((result['revision'], result['update']['state']), (0, 'failed'))
                self.assertEqual(get_settings().embedding_model, 'old-local')
                self.assertNotIn('private-test-key', json.dumps(result))

    async def test_pending_and_stale_revisions_reject_updates(self):
        original = await self.payload()
        await self.service.save_admin_settings({**original, 'assistant_top_k': 9})
        with self.assertRaises(HTTPException) as stale:
            await self.service.save_admin_settings(original)
        self.assertEqual(stale.exception.status_code, 409)
        await self.service.save_admin_settings(await self.payload(embedding_mode='openrouter', embedding_model='vendor/embed-one'))
        with self.assertRaises(HTTPException) as pending:
            await self.service.save_admin_settings(await self.payload(chat_temperature=0.6))
        self.assertEqual(pending.exception.status_code, 409)

    async def test_invalid_fields_and_provider_failure_preserve_saved_settings(self):
        original = await self.payload()
        for changes in [{'assistant_top_k': 21}, {'search_semantic_ratio': -0.1}, {'chat_timeout_seconds': 9},
                        {'chat_temperature': 3}, {'openrouter_api_key': 'injected'}, {'embedding_model': 'openrouter/auto', 'embedding_mode': 'openrouter'}]:
            with self.subTest(changes=changes), self.assertRaises(HTTPException) as error:
                await self.service.save_admin_settings({**original, **changes})
            self.assertEqual(error.exception.status_code, 422)
        self.provider_failure = True
        with self.assertRaises(HTTPException) as error:
            await self.service.save_admin_settings({**original, 'embedding_mode': 'openrouter', 'embedding_model': 'vendor/embed-one'})
        self.assertEqual(error.exception.status_code, 502)
        self.assertNotIn('private-test-key', str(error.exception.detail))
        self.assertEqual((await self.service.get_admin_settings())['revision'], 0)

    async def test_probe_rejects_empty_or_nonfinite_vector_before_search_changes(self):
        for vector in [[], [True], ['value'], [float('nan')]]:
            with self.subTest(vector=vector):
                self.vector = vector
                with self.assertRaises(HTTPException):
                    await self.service.save_admin_settings(await self.payload(embedding_mode='openrouter', embedding_model='vendor/embed-one'))
                self.assertEqual(self.search.sent, [])

    async def test_embedding_catalog_returns_only_text_embedding_choices(self):
        from app.services.embedding_models import list_embedding_models
        self.catalog = [*CATALOG,
                        {**CATALOG[0], 'id': 'vendor/chat', 'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']}},
                        {**CATALOG[0], 'id': 'vendor/image', 'architecture': {'input_modalities': ['image'], 'output_modalities': ['embeddings']}},
                        {**CATALOG[0], 'id': 'openrouter/auto'}]
        choices = await list_embedding_models()
        self.assertEqual(choices, [{'id': 'vendor/embed-one', 'name': 'Embedding One', 'price_per_million': '0.02', 'context_length': 8192}])
        self.assertEqual(str(self.requests[0].url), 'https://openrouter.ai/api/v1/embeddings/models')

    async def test_unknown_model_or_missing_key_never_submits_paid_probe(self):
        payload = await self.payload(embedding_mode='openrouter', embedding_model='vendor/not-listed')
        with self.assertRaises(HTTPException) as error:
            await self.service.save_admin_settings(payload)
        self.assertEqual(error.exception.status_code, 422)
        self.assertEqual([request.method for request in self.requests], ['GET'])
        self.requests.clear()
        self.base.openrouter_api_key = ''
        with self.assertRaises(HTTPException) as error:
            await self.service.save_admin_settings({**payload, 'embedding_model': 'vendor/embed-one'})
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(self.requests, [])

    async def test_pending_task_recovers_after_search_outage(self):
        await self.service.save_admin_settings(await self.payload(embedding_mode='openrouter', embedding_model='vendor/embed-one'))
        with patch.object(self.search, 'get_task', side_effect=RuntimeError('private-upstream-error')):
            status = await self.service.settings_status()
        self.assertEqual((status['revision'], status['update']['state']), (0, 'indexing'))
        self.assertNotIn('private-upstream-error', json.dumps(status))
        self.search.task['status'] = 'succeeded'
        self.assertEqual((await self.service.settings_status())['revision'], 1)

    async def test_initial_get_reconciles_durable_task_and_same_model_does_not_reembed(self):
        await self.service.save_admin_settings(await self.payload(embedding_mode='openrouter', embedding_model='vendor/embed-one'))
        self.search.task['status'] = 'succeeded'
        current = await self.service.get_admin_settings()
        self.assertEqual(current['revision'], 1)
        count = len(self.requests)
        result = await self.service.save_admin_settings({'revision': current['revision'], **current['values'], 'assistant_top_k': 17})
        self.assertEqual(result['revision'], 2)
        self.assertEqual(len(self.requests), count)
        self.assertEqual(len(self.search.sent), 1)

    async def test_broken_state_file_returns_safe_error_instead_of_resetting(self):
        path = self.directory / 'runtime-settings.json'
        path.write_text('private-malformed-state', encoding='utf-8')
        with self.assertRaises(HTTPException) as error:
            await self.service.get_admin_settings()
        self.assertEqual(error.exception.status_code, 503)
        self.assertNotIn('private-malformed-state', str(error.exception.detail))
        self.assertEqual(path.read_text(), 'private-malformed-state')

    async def test_persistence_failure_after_task_success_keeps_previous_revision_active(self):
        from app.settings import get_settings
        from app.state_files import StateFileError
        await self.service.save_admin_settings(await self.payload(embedding_mode='openrouter', embedding_model='vendor/embed-one'))
        self.search.task['status'] = 'succeeded'
        with patch('app.runtime_config.write_json', side_effect=StateFileError('private-path')):
            with self.assertRaises(HTTPException) as error:
                await self.service.settings_status()
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(get_settings().embedding_model, 'old-local')
        self.assertEqual((await self.service.settings_status())['revision'], 1)

    async def test_reservation_blocks_concurrent_save_without_holding_file_lock(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def probe(*args):
            entered.set()
            await release.wait()
            return 4
        payload = await self.payload(embedding_mode='openrouter', embedding_model='vendor/embed-one')
        with patch.object(self.service, 'probe_embedding_model', new=probe):
            operation = asyncio.create_task(self.service.save_admin_settings(payload))
            await entered.wait()
            try:
                status = await asyncio.wait_for(self.service.get_admin_settings(), timeout=1)
                self.assertEqual(status['update']['state'], 'indexing')
                with self.assertRaises(HTTPException) as error:
                    await self.service.save_admin_settings(payload)
                self.assertEqual(error.exception.status_code, 409)
            finally:
                release.set()
                await operation

    async def test_lost_task_reservation_expires_without_activating_candidate(self):
        from app.runtime_config import read_state, write_state
        await self.service.save_admin_settings(await self.payload(embedding_mode='openrouter', embedding_model='vendor/embed-one'))
        state = read_state(self.base)
        state.pending.task_uid = None
        state.pending.started_at = 0
        write_state(self.base, state)
        result = await self.service.settings_status()
        self.assertEqual((result['revision'], result['update']['state']), (0, 'failed'))
        self.assertEqual(result['active_embedding']['model'], 'old-local')


class IndexTaskTests(unittest.TestCase):
    def test_task_zero_waits_and_canceled_task_is_not_success(self):
        from app.search.indexer import _wait
        for status in ['succeeded', 'failed', 'canceled', 'processing']:
            calls = []
            def wait(uid, **kwargs):
                calls.append(uid)
                return {'status': status}
            client = SimpleNamespace(wait_for_task=wait)
            if status == 'succeeded':
                _wait(client, SimpleNamespace(task_uid=0))
            else:
                with self.assertRaises(RuntimeError):
                    _wait(client, SimpleNamespace(task_uid=0))
            self.assertEqual(calls, [0])

    def test_ingestion_configures_active_name_without_replacing_default(self):
        from app.search.indexer import ensure_index
        captured = []
        index = SimpleNamespace(update_settings=lambda payload: captured.append(payload) or {'taskUid': 0})
        client = SimpleNamespace(get_index=lambda uid: index, wait_for_task=lambda uid, **kwargs: {'status': 'succeeded'})
        settings = Settings(_env_file=None, embedding_provider='openrouter', embedding_model='vendor/embed-one',
                            embedding_name='beanff-admin-active', openrouter_api_key='private-test-key')
        ensure_index(client, settings)
        self.assertEqual(set(captured[0]['embedders']), {'beanff-admin-active'})
        self.assertEqual(captured[0]['embedders']['beanff-admin-active']['request']['model'], 'vendor/embed-one')


if __name__ == '__main__':
    unittest.main()
