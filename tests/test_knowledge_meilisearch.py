"""Optional real-SDK knowledge lifecycle regression, with no external network.

Reuses the pinned, network-none Docker transport harness. Only synthetic
keyword documents enter this disposable server; no providers or host ports.
"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from tests import test_runtime_meilisearch as runtime

from app.ingest.sources import SourceBatch
from app.knowledge.indexing import IndexSink
from app.knowledge.rebuild import request_rebuild
from app.knowledge.store import Store, read_bundle
from app.knowledge.worker import Worker
from app.schemas import SearchDocument
from app.settings import Settings
from app.state_files import locked_file


class KnowledgeMeilisearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Compose the transport setup without inheriting its embedder tests.
        runtime.RuntimeMeilisearchTests.setUpClass.__func__(cls)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.base = Settings(_env_file=None, state_dir=root / 'state',
            knowledge_source_dir=root / 'sources', meili_url=runtime.ORIGIN,
            meili_master_key=runtime.KEY, meili_index_uid='knowledge-' + uuid.uuid4().hex[:12],
            embedding_provider='', embedding_model='', embedding_api_key='', openrouter_api_key='')
        self.store = Store(self.base.knowledge_source_dir)
        self.sink = IndexSink(self.base)

    def wait_success(self, task):
        result = self.client.wait_for_task(task.task_uid, timeout_in_ms=20_000, interval_in_ms=50)
        self.assertEqual(result.status, 'succeeded', str(result))

    def test_labeled_json_cleanup_recovery_and_staging_swap_with_real_sdk(self):
        source = self.store.upload('recipe.json', b'{"ratio": 16, "temperature_c": 93}')
        for unit in list(source['units']):
            source = self.store.label(source['id'], unit['id'], source['revision'],
                unit['content'], ['brewing'], 'approved', 'Synthetic reviewed recipe.')
        def no_provider(*args):
            raise AssertionError('Human-reviewed JSON must not invoke a provider.')
        worker = Worker(self.base, store=self.store, sink=self.sink, processor=no_provider)
        worker.run_once()
        job = worker.job(source['id'])
        self.assertEqual(job['status'], 'complete', job)
        self.assertEqual(job['expected_document_count'], 2)
        self.assertTrue(self.sink.is_current(source, job))
        original_identity = self.sink.identity()
        index = self.client.index(self.base.meili_index_uid)
        documents = index.get_documents({'limit': 10}).results
        self.assertEqual(len(documents), 2)
        for document in documents:
            self.assertTrue(document.assistant_eligible)
            self.assertEqual(document.metadata['source_revision'], source['revision'])
            self.assertIn('JSON ', document.content)

        # Exercise browse pagination beyond one cleanup page, retaining a seed.
        seed = SearchDocument(document_id='synthetic-seed', document_type='principle',
            source_id='seed', title='Synthetic seed', content='Use fresh water.', assistant_eligible=True)
        stale = [dict(document_id=f'stale-{number}', source_id=source['id'], content='Obsolete chunk')
                 for number in range(505)]
        self.wait_success(index.add_documents(stale + [seed.as_meilisearch_document()], primary_key='document_id'))
        self.assertFalse(self.sink.is_current(source, job))
        worker.last_audit = 0
        worker.run_once()
        self.assertEqual(worker.job(source['id'])['status'], 'complete')
        self.assertEqual(index.get_stats().number_of_documents, 3)
        self.assertEqual(index.get_document(seed.document_id).source_id, 'seed')
        self.assertTrue(self.sink.is_current(source, worker.job(source['id'])))

        # Loss of the server index must recover from retained source/job state.
        self.wait_success(self.client.delete_index(self.base.meili_index_uid))
        self.assertEqual(self.sink.identity(), 'missing')
        worker.last_audit = 0
        worker.run_once()
        job = worker.job(source['id'])
        self.assertEqual(job['status'], 'complete', job)
        self.assertTrue(self.sink.is_current(source, job))
        recreated_identity = self.sink.identity()
        self.assertNotEqual(recreated_identity, original_identity)
        self.assertEqual(index.get_stats().number_of_documents, 2)

        request = request_rebuild(self.base)
        with patch('app.knowledge.rebuild.load_source_documents',
                   return_value={'synthetic-seed': SourceBatch((), [seed])}):
            worker.run_once()
        rebuilt = read_bundle(self.base.state_dir / 'knowledge-rebuild.json')
        self.assertEqual(rebuilt['status'], 'complete', rebuilt)
        self.assertNotEqual(self.sink.identity(), recreated_identity)
        self.assertEqual(index.get_stats().number_of_documents, 4)
        marker = index.get_document('knowledge-generation-' + request['id'])
        self.assertFalse(marker.assistant_eligible)
        self.assertEqual(marker.content, request['id'])
        self.assertEqual(index.get_document(seed.document_id).source_id, 'seed')
        self.assertTrue(self.sink.is_current(source, worker.job(source['id'])))

    def test_rejected_markdown_retires_approved_legacy_ids_and_audits_reappearance(self):
        source = self.store.upload('brewing.md', b'Obsolete brewing advice.')
        unit = source['units'][0]
        source = self.store.label(source['id'], unit['id'], source['revision'],
                                 unit['content'], ['brewing'], 'approved', 'Initial review.')
        def no_provider(*args):
            raise AssertionError('Human reviews must not invoke a provider.')
        worker = Worker(self.base, store=self.store, sink=self.sink, processor=no_provider)
        worker.run_once()
        self.assertEqual(worker.job(source['id'])['status'], 'complete')
        with locked_file(self.store.lock):
            source['legacy_document_ids'] = [f'legacy-{number}' for number in range(501)]
            source['legacy_source_ids'] = ['wordpress-brewing-tips']
            source = self.store._commit(source)
        index = self.client.index(self.base.meili_index_uid)
        legacy = {'document_id': 'legacy-500', 'title': 'Legacy Markdown',
                  'content': 'Obsolete brewing advice.', 'assistant_eligible': True}
        old_tips = {'document_id': 'old-tips', 'source_id': 'wordpress-brewing-tips',
                    'title': 'Legacy tips', 'content': 'Obsolete brewing advice.', 'assistant_eligible': True}
        unrelated = {'document_id': 'unrelated-seed', 'source_id': 'seed',
                     'title': 'Retained seed', 'content': 'Keep this seed.', 'assistant_eligible': True}
        self.wait_success(index.add_documents([legacy, old_tips, unrelated], primary_key='document_id'))
        source = self.store.label(source['id'], unit['id'], source['revision'],
                                 unit['content'], [], 'rejected', 'Incorrect brewing advice.')
        worker.run_once()
        job = worker.job(source['id'])
        self.assertEqual(job['status'], 'complete', job)
        self.assertTrue(self.sink.is_current(source, job))
        approved = index.get_documents({'filter': 'assistant_eligible = true', 'limit': 10})
        self.assertEqual([document.document_id for document in approved.results], ['unrelated-seed'])

        # A later legacy ingest cannot silently reintroduce the rejected copy.
        self.wait_success(index.add_documents([legacy], primary_key='document_id'))
        self.assertFalse(self.sink.is_current(source, job))
        worker.last_audit = 0
        worker.run_once()
        self.assertEqual(worker.job(source['id'])['status'], 'complete')
        self.assertTrue(self.sink.is_current(source, worker.job(source['id'])))
        approved = index.get_documents({'filter': 'assistant_eligible = true', 'limit': 10})
        self.assertEqual([document.document_id for document in approved.results], ['unrelated-seed'])
