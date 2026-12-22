"""Crash/retry tests with an asynchronous in-memory Meilisearch service."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from meilisearch.errors import MeilisearchApiError, MeilisearchTimeoutError

from app.knowledge.store import Store, read_bundle
from app.knowledge.worker import Worker
from app.schemas import SearchDocument
from app.settings import Settings


class Missing(MeilisearchApiError):
    def __init__(self, code='index_not_found'):
        self.code = code


class FakeIndex:
    def __init__(self, client, uid):
        self.client, self.uid = client, uid
        self.created_at = client.identities.get(uid)

    def update_settings(self, values):
        self.client.settings_payloads.append(deepcopy(values))
        return self.client.submit('settings', lambda: None)

    def add_documents(self, documents, primary_key=None):
        def apply():
            self.client.data[self.uid].update({d['document_id']: deepcopy(d) for d in documents})
        return self.client.submit('add', apply)

    def delete_documents(self, ids):
        def apply():
            for key in ids:
                self.client.data[self.uid].pop(key, None)
        return self.client.submit('delete', apply)

    def get_documents(self, parameters):
        if self.uid not in self.client.data:
            raise Missing()
        self.client.document_queries.append(deepcopy(parameters))
        expression = parameters['filter']
        if expression.startswith('document_id IN '):
            ids = json.loads(expression.removeprefix('document_id IN '))
            docs = [d for d in self.client.data[self.uid].values() if d['document_id'] in ids]
        else:
            sid = json.loads(expression.split(' = ', 1)[1])
            docs = [d for d in self.client.data[self.uid].values() if d.get('source_id') == sid]
        start = parameters['offset']
        return SimpleNamespace(results=deepcopy(docs[start:start + parameters['limit']]), total=len(docs))

    def get_document(self, key):
        if key not in self.client.data.get(self.uid, {}):
            raise Missing('document_not_found')
        return deepcopy(self.client.data[self.uid][key])


class FakeClient:
    def __init__(self, active):
        self.data = {active: {}}
        self.identities = {active: '2026-10-19T00:00:00.000001Z'}
        self.tasks = {}
        self.config = SimpleNamespace(timeout=None)
        self.crash = None
        self.fail = None
        self.after = None
        self.settings_payloads = []
        self.document_queries = []

    def submit(self, kind, action):
        uid = len(self.tasks) + 1
        self.tasks[uid] = dict(kind=kind, action=action, status='enqueued')
        return {'taskUid': uid}

    def wait_for_task(self, uid, **kwargs):
        task = self.tasks[uid]
        if task['status'] == 'enqueued':
            if self.fail == task['kind']:
                task['status'] = 'failed'
            else:
                task['action']()
                task['status'] = 'succeeded'
            if self.after:
                self.after(task['kind'])
            if self.crash == task['kind']:
                self.crash = None
                raise KeyboardInterrupt('death after remote task completion')
        return {'status': task['status'], 'error': {'message': 'fixture failure'}}

    def index(self, uid):
        return FakeIndex(self, uid)

    def get_index(self, uid):
        if uid not in self.data:
            raise Missing()
        return self.index(uid)

    def create_index(self, uid, options):
        def create():
            self.data.setdefault(uid, {})
            self.identities.setdefault(uid, f'2026-10-19T00:00:00.{len(self.tasks) + 2:06}Z')
        return self.submit('create', create)

    def swap_indexes(self, pairs):
        first, second = pairs[0]['indexes']
        def swap():
            self.data[first], self.data[second] = self.data[second], self.data[first]
            self.identities[first], self.identities[second] = self.identities[second], self.identities[first]
        return self.submit('swap', swap)


class IndexingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.base = Settings(_env_file=None, state_dir=root / 'state', knowledge_source_dir=root / 'sources', embedding_provider='', embedding_model='')
        self.client = FakeClient(self.base.meili_index_uid)

    def document(self, key='new', source_id='managed-test'):
        return SearchDocument(document_id=key, source_id=source_id, document_type='handbook_section', title='Brew', content='Use 93 C water.')

    def test_publish_removes_all_stale_source_documents_but_keeps_seed(self):
        from app.knowledge.indexing import IndexSink
        index = self.client.data[self.base.meili_index_uid]
        index.update({str(i): self.document(str(i)).model_dump() for i in range(1201)})
        index['seed'] = self.document('seed', 'seed').model_dump()
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            IndexSink(self.base).publish({'id': 'managed-test'}, [self.document()], {}, lambda: None)
        self.assertEqual(set(index), {'new', 'seed'})
        self.assertIsNotNone(self.client.config.timeout)

    def test_resume_waits_persisted_success_task_without_duplicate_upsert(self):
        from app.knowledge.indexing import IndexSink
        job, saved = {}, []
        self.client.crash = 'add'
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            sink = IndexSink(self.base)
            with self.assertRaises(KeyboardInterrupt):
                sink.publish({'id': 'managed-test'}, [self.document()], job, lambda: saved.append(deepcopy(job)))
            sink.publish({'id': 'managed-test'}, [self.document()], deepcopy(saved[-1]), lambda: None)
        self.assertEqual(sum(t['kind'] == 'add' for t in self.client.tasks.values()), 1)

    def test_identity_stable_after_writes_changes_when_index_recreated(self):
        from app.knowledge.indexing import IndexSink
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            sink = IndexSink(self.base)
            before = sink.identity()
            job = {}
            sink.publish({'id': 'managed-test'}, [self.document()], job, lambda: None)
            self.assertEqual(sink.identity(), before)
            self.assertEqual(job['index_identity'], before)
            self.client.data[self.base.meili_index_uid] = {}
            self.client.identities[self.base.meili_index_uid] = '2026-10-19T00:00:01Z'
            self.assertNotEqual(sink.identity(), before)
            sink.publish({'id': 'managed-test'}, [self.document()], job, lambda: None)
            self.assertIn('new', self.client.data[self.base.meili_index_uid])
            self.assertEqual(sum(t['kind'] == 'add' for t in self.client.tasks.values()), 2)
            self.assertEqual(job['index_identity'], sink.identity())

    def test_identity_changes_on_atomic_swap(self):
        from app.knowledge.indexing import IndexSink
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            sink = IndexSink(self.base)
            before = sink.identity()
            self.client.wait_for_task(self.client.create_index('staging', {})['taskUid'])
            self.client.wait_for_task(self.client.swap_indexes([{'indexes': [self.base.meili_index_uid, 'staging']}])['taskUid'])
            self.assertNotEqual(sink.identity(), before)

    def test_identity_missing_is_distinct_from_network_failure(self):
        from app.knowledge.indexing import IndexSink
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            sink = IndexSink(self.base)
            self.client.data.clear()
            self.assertEqual(sink.identity(), 'missing')
            with patch.object(self.client, 'get_index', side_effect=ConnectionError('offline')):
                with self.assertRaises(ConnectionError):
                    sink.identity()

    def test_first_creation_resume_preserves_pending_task_identity(self):
        from app.knowledge.indexing import IndexSink
        self.client.data.clear()
        self.client.identities.clear()
        self.client.crash = 'create'
        job = {}
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            sink = IndexSink(self.base)
            with self.assertRaises(KeyboardInterrupt):
                sink.publish({'id': 'managed-test'}, [self.document()], job, lambda: None)
            sink.publish({'id': 'managed-test'}, [self.document()], job, lambda: None)
            self.assertEqual(job['index_identity'], sink.identity())
        self.assertEqual(sum(t['kind'] == 'create' for t in self.client.tasks.values()), 1)
        self.assertIn('new', self.client.data[self.base.meili_index_uid])

    def test_source_audit_detects_cleared_documents_and_wrong_revision(self):
        from app.knowledge.indexing import IndexSink
        source = {'id': 'managed-test', 'revision': 1, 'enabled': True}
        document = self.document().model_copy(update={'metadata': {'source_revision': 1}})
        job = {}
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            sink = IndexSink(self.base)
            sink.publish(source, [document], job, lambda: None)
            identity = sink.identity()
            self.assertEqual(job['expected_document_count'], 1)
            self.assertTrue(sink.is_current(source, job))
            self.client.data[self.base.meili_index_uid]['new']['metadata']['source_revision'] = 0
            self.assertFalse(sink.is_current(source, job))
            self.client.data[self.base.meili_index_uid].clear()
            self.assertEqual(sink.identity(), identity)
            self.assertFalse(sink.is_current(source, job))
            source['enabled'] = False
            self.assertTrue(sink.is_current(source, {'expected_document_count': 0}))

    def test_rejected_managed_copy_retires_legacy_ids_and_source_aliases(self):
        from app.knowledge.indexing import IndexSink
        source = {'id': 'managed-test', 'revision': 1, 'enabled': True,
                  'legacy_document_ids': ['old-markdown'], 'legacy_source_ids': ['wordpress-brewing-tips']}
        index = self.client.data[self.base.meili_index_uid]
        index['old-markdown'] = self.document('old-markdown', None).model_copy(update={'assistant_eligible': True}).model_dump()
        index['old-tips'] = self.document('old-tips', 'wordpress-brewing-tips').model_copy(update={'assistant_eligible': True}).model_dump()
        index['unrelated'] = self.document('unrelated', 'seed').model_copy(update={'assistant_eligible': True}).model_dump()
        rejected = self.document().model_copy(update={'assistant_eligible': False, 'review_status': 'rejected',
                                                    'metadata': {'source_revision': 1}})
        job = {}
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            sink = IndexSink(self.base)
            sink.publish(source, [rejected], job, lambda: None)
            self.assertEqual(set(index), {'new', 'unrelated'})
            self.assertFalse(index['new']['assistant_eligible'])
            self.assertTrue(sink.is_current(source, job))
            index['old-markdown'] = self.document('old-markdown', None).model_copy(update={'assistant_eligible': True}).model_dump()
            self.assertFalse(sink.is_current(source, job))

    def test_legacy_id_audit_checks_all_bounded_batches_and_missing_index(self):
        from app.knowledge.indexing import IndexSink
        source = {'id': 'managed-test', 'revision': 1, 'enabled': False,
                  'legacy_document_ids': [f'old-{number}' for number in range(1001)]}
        index = self.client.data[self.base.meili_index_uid]
        index['old-1000'] = self.document('old-1000', None).model_dump()
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            sink = IndexSink(self.base)
            self.assertFalse(sink.is_current(source, {'expected_document_count': 0}))
            queries = [q for q in self.client.document_queries if q['filter'].startswith('document_id IN ')]
            self.assertEqual([len(json.loads(q['filter'].removeprefix('document_id IN '))) for q in queries], [500, 500, 1])
            sink.publish(source, [], {}, lambda: None)
            self.assertEqual(index, {})
            self.client.data.clear()
            self.assertFalse(sink.is_current(source, {'expected_document_count': 0}))

    def test_failed_async_upsert_is_not_forgotten_or_followed_by_deletion(self):
        from app.knowledge.indexing import IndexSink
        self.client.fail = 'add'
        job = {}
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    IndexSink(self.base).publish({'id': 'managed-test'}, [self.document()], job, lambda: None)
        self.assertEqual([t['kind'] for t in self.client.tasks.values()].count('add'), 1)
        self.assertNotIn('delete', [t['kind'] for t in self.client.tasks.values()])

    def test_disabled_source_removes_only_its_records(self):
        from app.knowledge.indexing import IndexSink
        index = self.client.data[self.base.meili_index_uid]
        index['old'] = self.document('old').model_dump()
        index['seed'] = self.document('seed', 'seed').model_dump()
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            IndexSink(self.base).publish({'id': 'managed-test', 'enabled': False}, [], {}, lambda: None)
        self.assertEqual(set(index), {'seed'})

    def test_pending_embedding_migration_defers_without_writes(self):
        from app.knowledge.indexing import IndexSink, IndexDeferred
        with patch('app.knowledge.indexing.read_state', return_value=SimpleNamespace(pending=object())), patch('app.knowledge.indexing.get_client', return_value=self.client):
            with self.assertRaises(IndexDeferred):
                IndexSink(self.base).publish({'id': 'managed-test'}, [self.document()], {}, lambda: None)
        self.assertEqual(self.client.tasks, {})

    def test_keyword_publication_preserves_existing_embedder_configuration(self):
        from app.knowledge.indexing import IndexSink
        with patch('app.knowledge.indexing.get_client', return_value=self.client):
            IndexSink(self.base).publish({'id': 'managed-test'}, [self.document()], {}, lambda: None)
        self.assertNotIn('embedders', self.client.settings_payloads[0])

    def setup_rebuild(self):
        from app.knowledge.rebuild import request_rebuild
        store = Store(self.base.knowledge_source_dir)
        source = store.upload('brew.txt', b'Use 93 C water.')
        worker = Worker(self.base, store=store, sink=SimpleNamespace(publish=lambda *args: None))
        worker.run_once()
        self.client.data[self.base.meili_index_uid]['original'] = self.document('original', 'seed').model_dump()
        request_rebuild(self.base)
        return worker, source

    def rebuild_patches(self):
        from app.ingest.sources import SourceBatch
        return (patch('app.knowledge.indexing.get_client', return_value=self.client),
                patch('app.knowledge.rebuild.load_source_documents', return_value={'seed': SourceBatch((), [self.document('seed', 'seed')])}))

    def test_staging_failure_preserves_live_index(self):
        from app.knowledge.rebuild import run_rebuild
        worker, _ = self.setup_rebuild()
        self.client.fail = 'add'
        first, second = self.rebuild_patches()
        with first, second:
            run_rebuild(worker)
        self.assertEqual(set(self.client.data[self.base.meili_index_uid]), {'original'})
        self.assertEqual(read_bundle(self.base.state_dir / 'knowledge-rebuild.json')['status'], 'failed')

    def test_rebuild_resume_and_marker_prevent_second_swap_after_crash(self):
        from app.knowledge.rebuild import run_rebuild
        worker, _ = self.setup_rebuild()
        self.client.crash = 'swap'
        first, second = self.rebuild_patches()
        with first, second:
            with self.assertRaises(KeyboardInterrupt):
                run_rebuild(worker)
            run_rebuild(worker)
        current = self.client.data[self.base.meili_index_uid]
        self.assertIn('seed', current)
        self.assertNotIn('original', current)
        self.assertEqual(sum(t['kind'] == 'swap' for t in self.client.tasks.values()), 1)
        self.assertEqual(read_bundle(self.base.state_dir / 'knowledge-rebuild.json')['status'], 'complete')

    def test_changed_source_during_staging_never_swaps(self):
        from app.knowledge.rebuild import run_rebuild
        worker, source = self.setup_rebuild()
        def change(kind):
            if kind == 'add':
                self.client.after = None
                worker.store.update(source['id'], source['revision'], title='Changed')
        self.client.after = change
        first, second = self.rebuild_patches()
        with first, second:
            run_rebuild(worker)
        self.assertEqual(set(self.client.data[self.base.meili_index_uid]), {'original'})
        self.assertNotIn('swap', [t['kind'] for t in self.client.tasks.values()])

    def test_crash_after_staging_batch_resumes_without_reupload(self):
        from app.knowledge.rebuild import run_rebuild
        worker, _ = self.setup_rebuild()
        self.client.crash = 'add'
        first, second = self.rebuild_patches()
        with first, second:
            with self.assertRaises(KeyboardInterrupt):
                run_rebuild(worker)
            run_rebuild(worker)
        # One legacy batch, one managed batch and one generation marker.
        self.assertEqual(sum(t['kind'] == 'add' for t in self.client.tasks.values()), 3)
        self.assertEqual(read_bundle(self.base.state_dir / 'knowledge-rebuild.json')['status'], 'complete')

    def test_slow_staging_task_stays_resumable_after_wait_timeout(self):
        from app.knowledge.rebuild import run_rebuild
        worker, _ = self.setup_rebuild()
        original_wait = self.client.wait_for_task
        timed_out = []
        def wait(uid, **kwargs):
            if self.client.tasks[uid]['kind'] == 'add' and not timed_out:
                timed_out.append(uid)
                raise MeilisearchTimeoutError('still indexing')
            return original_wait(uid, **kwargs)
        first, second = self.rebuild_patches()
        with first, second, patch.object(self.client, 'wait_for_task', side_effect=wait):
            run_rebuild(worker)
            self.assertEqual(read_bundle(self.base.state_dir / 'knowledge-rebuild.json')['status'], 'waiting')
            run_rebuild(worker)
        self.assertEqual(read_bundle(self.base.state_dir / 'knowledge-rebuild.json')['status'], 'complete')
        self.assertEqual(sum(t['kind'] == 'add' for t in self.client.tasks.values()), 3)

    def test_unknown_swap_acknowledgement_is_reconciled_without_resubmission(self):
        from app.knowledge.rebuild import run_rebuild
        worker, _ = self.setup_rebuild()
        original_swap = self.client.swap_indexes
        def lost_response(pairs):
            result = original_swap(pairs)
            self.client.wait_for_task(result['taskUid'])
            raise ConnectionError('response lost')
        first, second = self.rebuild_patches()
        with first, second, patch.object(self.client, 'swap_indexes', side_effect=lost_response):
            run_rebuild(worker)
            self.assertEqual(read_bundle(self.base.state_dir / 'knowledge-rebuild.json')['status'], 'reconciling')
            run_rebuild(worker)
        self.assertEqual(sum(t['kind'] == 'swap' for t in self.client.tasks.values()), 1)
        self.assertEqual(read_bundle(self.base.state_dir / 'knowledge-rebuild.json')['status'], 'complete')

    def test_unknown_swap_still_pending_is_not_resubmitted_or_replaced(self):
        from app.knowledge.rebuild import run_rebuild, request_rebuild
        worker, _ = self.setup_rebuild()
        original_swap = self.client.swap_indexes
        def lost_response(pairs):
            original_swap(pairs)
            raise ConnectionError('response lost before task completes')
        first, second = self.rebuild_patches()
        with first, second, patch.object(self.client, 'swap_indexes', side_effect=lost_response):
            run_rebuild(worker)
            run_rebuild(worker)
            request = read_bundle(self.base.state_dir / 'knowledge-rebuild.json')
            self.assertEqual(request_rebuild(self.base)['id'], request['id'])
            self.assertEqual(request['status'], 'reconciling')
            task_id = next(uid for uid, task in self.client.tasks.items() if task['kind'] == 'swap')
            self.client.wait_for_task(task_id)
            run_rebuild(worker)
        self.assertEqual(sum(t['kind'] == 'swap' for t in self.client.tasks.values()), 1)
        self.assertEqual(read_bundle(self.base.state_dir / 'knowledge-rebuild.json')['status'], 'complete')

    def test_confirmed_failed_swap_allows_safe_new_rebuild_request(self):
        from app.knowledge.rebuild import run_rebuild, request_rebuild
        worker, _ = self.setup_rebuild()
        self.client.fail = 'swap'
        first, second = self.rebuild_patches()
        with first, second:
            run_rebuild(worker)
        state = read_bundle(self.base.state_dir / 'knowledge-rebuild.json')
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(set(self.client.data[self.base.meili_index_uid]), {'original'})
        self.assertNotEqual(request_rebuild(self.base)['id'], state['id'])

    def test_processing_config_change_during_staging_aborts(self):
        from app.knowledge.rebuild import run_rebuild
        from app.state_files import write_json
        worker, _ = self.setup_rebuild()
        def change(kind):
            if kind == 'add':
                self.client.after = None
                write_json(self.base.state_dir / 'knowledge-config.json', {'languages': ['en']})
        self.client.after = change
        first, second = self.rebuild_patches()
        with first, second:
            run_rebuild(worker)
        self.assertEqual(set(self.client.data[self.base.meili_index_uid]), {'original'})
        self.assertEqual(read_bundle(self.base.state_dir / 'knowledge-rebuild.json')['status'], 'aborted')

    def test_reprocess_happens_once_and_waits_for_new_jobs(self):
        from app.knowledge.rebuild import run_rebuild
        from app.state_files import write_json
        worker, source = self.setup_rebuild()
        path = self.base.state_dir / 'knowledge-rebuild.json'
        state = read_bundle(path)
        state['reprocess'] = True
        write_json(path, state)
        first, second = self.rebuild_patches()
        with first, second:
            run_rebuild(worker)
            run_rebuild(worker)
            self.assertEqual(worker.store.get(source['id'])['revision'], source['revision'] + 1)
            self.assertEqual(read_bundle(path)['status'], 'waiting')
            worker.run_once()
        self.assertEqual(read_bundle(path)['status'], 'complete')
