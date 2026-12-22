from pathlib import Path
import shutil
import tempfile
import unittest
import httpx
import json
from unittest.mock import patch

from app.knowledge.store import Store
from app.knowledge.worker import Worker
from app.settings import Settings


class MemoryIndex:
    def __init__(self):
        self.documents = {}

    def publish(self, source, documents, job, save):
        ids = {d.document_id for d in documents}
        self.documents = {key: value for key, value in self.documents.items()
                          if value.source_id != source['id'] or key in ids}
        self.documents.update({d.document_id: d for d in documents})


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = Settings(_env_file=None, state_dir=self.root / 'state', knowledge_source_dir=self.root / 'sources')
        self.store = Store(self.root / 'sources')
        self.sink = MemoryIndex()

    def test_crash_between_units_resumes_without_reprocessing_completed_unit(self):
        source = self.store.upload('notes.txt', b'Brew with 93 C water.\n\nUse a finer grind for a sour cup.')
        visited = []
        def process(unit, config, settings):
            visited.append(unit['content'])
            if len(visited) == 2:
                raise KeyboardInterrupt('simulated process death')
            return dict(content=unit['content'], topics=['brewing'], status='approved', reason='fixture')
        with self.assertRaises(KeyboardInterrupt):
            Worker(self.settings, self.store, self.sink, process).run_once()
        def resume(unit, config, settings):
            self.assertNotEqual(unit['content'], 'Brew with 93 C water.')
            return dict(content=unit['content'], topics=['tweaking'], status='approved', reason='fixture')
        worker = Worker(self.settings, self.store, self.sink, resume)
        worker.run_once()
        self.assertEqual(worker.job(source['id'])['status'], 'complete')
        self.assertEqual(len(self.sink.documents), 2)

    def test_migration_uses_human_labels_without_machine_processing(self):
        source = self.store.upload('notes.txt', b'Use 93 C water.')
        source = self.store.label(source['id'], source['units'][0]['id'], 1, 'Use 92 C water.', ['brewing'], 'approved', 'Measured')
        copied = self.root / 'migrated'
        shutil.copytree(self.store.root, copied)
        settings = self.settings.model_copy(update={'state_dir': self.root / 'new-state', 'knowledge_source_dir': copied})
        def forbidden(*args):
            raise AssertionError('Human reviewed units must not be sent to a machine')
        Worker(settings, Store(copied), self.sink, forbidden).run_once()
        document = next(iter(self.sink.documents.values()))
        self.assertEqual(document.content, 'Use 92 C water.')
        self.assertEqual(document.knowledge_topics, ['brewing'])
        self.assertTrue(document.assistant_eligible)

    def test_uncertain_and_rejected_knowledge_never_become_assistant_evidence(self):
        source = self.store.upload('notes.txt', b'Unknown coffee claim.')
        worker = Worker(self.settings, self.store, self.sink)
        worker.run_once()
        self.assertFalse(next(iter(self.sink.documents.values())).assistant_eligible)
        self.store.label(source['id'], source['units'][0]['id'], 1, source['units'][0]['content'], [], 'rejected', 'Incorrect')
        worker.run_once()
        self.assertFalse(any(d.assistant_eligible for d in self.sink.documents.values()))

    def test_selecting_processing_model_classifies_and_auto_approves_existing_source(self):
        from app.state_files import write_json
        source = self.store.upload('tweak.txt', b'If coffee tastes sour, use a finer grind.')
        worker = Worker(self.settings, self.store, self.sink)
        worker.run_once()
        self.assertEqual(worker.job(source['id'])['results'][source['units'][0]['id']]['status'], 'pending')
        write_json(self.settings.state_dir / 'knowledge-config.json', {'text_model': 'fixture/model'})
        def transport(request):
            if request.method == 'GET':
                return httpx.Response(200, json={'data': [{'id': 'fixture/model',
                    'architecture': {'input_modalities': ['text']}}]})
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
                'message': {'content': json.dumps({'content': source['units'][0]['content'],
                    'topics': ['tweaking'], 'classification_confident': True,
                    'knowledge_confident': True, 'reason': 'Direct coffee adjustment.'})}}]})
        client = httpx.Client(transport=httpx.MockTransport(transport))
        with patch('app.knowledge.processing.httpx.Client', return_value=client):
            Worker(self.settings.model_copy(update={'openrouter_api_key': 'fixture'}),
                   self.store, self.sink).run_once()
        document = next(iter(self.sink.documents.values()))
        self.assertEqual(worker.job(source['id'])['results'][source['units'][0]['id']]['status'], 'approved')
        self.assertEqual(document.knowledge_topics, ['tweaking'])
        self.assertTrue(document.assistant_eligible)
        self.assertIsNone(self.store.get(source['id'])['units'][0].get('label'))

    def test_admin_label_during_processing_requeues_current_revision_without_failure(self):
        source = self.store.upload('tweak.txt', b'If coffee tastes sour, use a finer grind.')
        calls = []
        def processing(unit, config, settings):
            calls.append(unit['content'])
            if len(calls) == 1:
                self.store.label(source['id'], unit['id'], source['revision'],
                    unit['content'], ['tweaking'], 'approved', 'Admin reviewed during processing')
            return dict(content=unit['content'], topics=['brewing'], status='approved', reason='stale model result')
        worker = Worker(self.settings, self.store, self.sink, processing)
        worker.run_once()
        job = worker.job(source['id'])
        self.assertEqual(job['status'], 'queued')
        self.assertEqual(job['revision'], self.store.get(source['id'])['revision'])
        self.assertEqual(job['attempts'], 0)
        self.assertEqual(job.get('error', ''), '')
        self.assertEqual(self.sink.documents, {})
        worker.run_once()
        self.assertEqual(worker.job(source['id'])['status'], 'complete')
        self.assertEqual(calls, ['If coffee tastes sour, use a finer grind.'])
        evidence = next(iter(self.sink.documents.values()))
        self.assertEqual(evidence.knowledge_topics, ['tweaking'])
        self.assertTrue(evidence.assistant_eligible)

    def test_source_replacement_during_processing_requeues_new_content(self):
        source = self.store.upload('replace.txt', b'Use 90 C water.')
        calls = []
        def processing(unit, config, settings):
            calls.append(unit['content'])
            if len(calls) == 1:
                self.store.upload('replace.txt', b'Use 95 C water.', source_id=source['id'], revision=source['revision'])
            return dict(content=unit['content'], topics=['brewing'], status='approved', reason='fixture')
        worker = Worker(self.settings, self.store, self.sink, processing)
        worker.run_once()
        self.assertEqual(worker.job(source['id'])['status'], 'queued')
        worker.run_once()
        self.assertEqual(worker.job(source['id'])['status'], 'complete')
        self.assertEqual(calls, ['Use 90 C water.', 'Use 95 C water.'])
        self.assertEqual(next(iter(self.sink.documents.values())).content, 'Use 95 C water.')

    def test_failed_publish_retries_without_rerunning_cleaning(self):
        source = self.store.upload('notes.txt', b'Brew 15 g coffee.')
        class FailingIndex(MemoryIndex):
            def publish(self, *args):
                raise RuntimeError('search temporarily unavailable')
        first = Worker(self.settings, self.store, FailingIndex())
        first.run_once()
        self.assertEqual(first.job(source['id'])['status'], 'failed')
        first.retry(source['id'])
        second = Worker(self.settings, self.store, self.sink, lambda *a: self.fail('reprocessed committed chunk'))
        second.run_once()
        self.assertEqual(second.job(source['id'])['status'], 'complete')

    def test_deactivated_source_removed_from_index(self):
        source = self.store.upload('notes.txt', b'Brew coffee.')
        worker = Worker(self.settings, self.store, self.sink)
        worker.run_once()
        self.store.update(source['id'], 1, enabled=False)
        worker.run_once()
        self.assertEqual(self.sink.documents, {})

    def test_invalid_backlog_row_does_not_hide_valid_links_or_error(self):
        from unittest.mock import patch
        from app.knowledge.store import read_bundle
        backlog = self.store.root / 'youtube' / 'links.jsonl'
        backlog.parent.mkdir(parents=True)
        backlog.write_text('{"url":"typo"}\n{"url":"https://youtu.be/abcdefghijk"}\n')
        worker = Worker(self.settings, self.store, self.sink)
        with patch('app.knowledge.acquisition.acquire_youtube', return_value=[{'key':'p1','kind':'text','content':'Brew coffee.'}]):
            worker.run_once()
        self.assertEqual(len(self.store.all()), 1)
        status = read_bundle(self.settings.state_dir / 'knowledge-worker.json')
        self.assertIn('line 1', status['error'])

    def test_changed_human_reviewed_unit_needs_new_human_review(self):
        source = self.store.upload('notes.txt', b'Use 93 C water.')
        self.store.label(source['id'], source['units'][0]['id'], 1, source['units'][0]['content'], ['brewing'], 'approved', '')
        self.store.upload('notes.txt', b'Use 99 C water.', source_id=source['id'], revision=2)
        def confident(unit, *args):
            return dict(content=unit['content'], topics=['brewing'], status='approved', reason='fixture')
        Worker(self.settings, self.store, self.sink, confident).run_once()
        self.assertFalse(next(iter(self.sink.documents.values())).assistant_eligible)

    def test_http_failures_report_status_and_remediation_without_upstream_secrets(self):
        for status, hint in [(400,'request'),(401,'key'),(402,'credit'),(403,'access'),(429,'rate'),(503,'unavailable')]:
            with self.subTest(status=status):
                source = self.store.upload(f'failure-{status}.txt', b'Brew coffee.')
                def failing(*args):
                    response = httpx.Response(status, request=httpx.Request('POST', 'https://openrouter.ai/api/v1/chat/completions?key=SECRET'),
                                              json={'error': {'message':'SECRET provider response'}})
                    response.raise_for_status()
                worker = Worker(self.settings, self.store, self.sink, failing)
                with self.assertLogs('app.knowledge.worker', level='WARNING') as captured:
                    worker.run_once()
                error = worker.job(source['id'])['error']
                self.assertIn(str(status), error)
                self.assertIn(hint, error.lower())
                self.assertIn(str(status), ' '.join(captured.output))
                self.assertNotIn('SECRET', error + ' '.join(captured.output))

    def test_rate_limit_retry_after_is_respected(self):
        source = self.store.upload('rate-limit.txt', b'Brew coffee.')
        def failing(*args):
            httpx.Response(429, headers={'Retry-After':'300'}, request=httpx.Request('POST', 'https://openrouter.ai/api/v1/chat/completions')).raise_for_status()
        with patch('app.knowledge.worker.time.time', return_value=1000):
            worker = Worker(self.settings, self.store, self.sink, failing)
            worker.run_once()
        self.assertGreaterEqual(worker.job(source['id'])['next_retry_at'], 1300)

    def test_restart_recovers_exhausted_failure_and_reuses_completed_chunks(self):
        source = self.store.upload('restart.txt', b'Brew 15 g coffee.')
        worker = Worker(self.settings, self.store, self.sink)
        worker.run_once()
        job = worker.job(source['id'])
        job.update(status='failed', stage='indexing', attempts=5, next_retry_at=9999999999)
        worker.save(source['id'], job)
        restarted = Worker(self.settings, self.store, self.sink,
                           lambda *args: self.fail('Completed chunks must be retained'))
        restarted.run_once()
        self.assertEqual(restarted.job(source['id'])['status'], 'complete')

    def test_restart_leaves_completed_checkpoint_unchanged(self):
        source = self.store.upload('complete.txt', b'Brew coffee.')
        worker = Worker(self.settings, self.store, self.sink)
        worker.run_once()
        path = worker.jobs / f"{source['id']}.json"
        before = path.read_bytes()
        class ForbiddenIndex:
            def publish(self, *args):
                raise AssertionError('Complete sources must not be republished')
        Worker(self.settings, self.store, ForbiddenIndex(),
               lambda *args: self.fail('Complete sources must not be processed')).run_once()
        self.assertEqual(path.read_bytes(), before)

    def test_restart_preserves_pending_and_completed_index_tasks(self):
        from app.knowledge.indexing import task
        source = self.store.upload('pending.txt', b'Brew coffee.')
        submissions = []
        waiting_for = []
        class TaskClient:
            def wait_for_task(self, uid, **kwargs):
                waiting_for.append(uid)
                if len(waiting_for) == 2:
                    raise httpx.ConnectError('Index connection unavailable')
                return {'status': 'succeeded'}
        client = TaskClient()
        class CheckpointIndex:
            def publish(self, source, documents, job, save):
                def submit(name):
                    submissions.append(name)
                    return {'taskUid': len(submissions)}
                checkpoints = job.setdefault('index_tasks', {})
                for name in ('settings', 'upsert'):
                    task(client, checkpoints, name, lambda: submit(name), save)
        sink = CheckpointIndex()
        worker = Worker(self.settings, self.store, sink)
        with patch('app.knowledge.worker.time.time', return_value=1000):
            worker.run_once()
        restarted = Worker(self.settings, self.store, sink,
                           lambda *args: self.fail('Completed chunks must be retained'))
        with patch('app.knowledge.worker.time.time', return_value=1001):
            restarted.run_once()
        self.assertEqual(restarted.job(source['id'])['status'], 'complete')
        self.assertEqual(submissions, ['settings', 'upsert'])
        self.assertEqual(waiting_for, [1, 2, 2])

    def test_restart_honors_explicit_retry_after_and_recovers_only_once(self):
        source = self.store.upload('deadline.txt', b'Brew coffee.')
        calls = []
        def failing(*args):
            calls.append(True)
            httpx.Response(429, headers={'Retry-After': '300'},
                request=httpx.Request('POST', 'https://provider.example/v1/chat/completions')).raise_for_status()
        worker = Worker(self.settings, self.store, self.sink, failing)
        with patch('app.knowledge.worker.time.time', return_value=1000):
            worker.run_once()
        job = worker.job(source['id'])
        self.assertEqual(job.get('retry_after_at'), 1300)
        job.update(attempts=5)
        worker.save(source['id'], job)
        restarted = Worker(self.settings, self.store, self.sink, failing)
        with patch('app.knowledge.worker.time.time', return_value=1100):
            restarted.run_once()
        self.assertEqual(len(calls), 1)
        self.assertEqual(restarted.job(source['id'])['attempts'], 0)
        with patch('app.knowledge.worker.time.time', return_value=1300):
            restarted.run_once()
        with patch('app.knowledge.worker.time.time', return_value=1301):
            restarted.run_once()
        self.assertEqual(len(calls), 2)
        self.assertEqual(restarted.job(source['id'])['attempts'], 1)

    def test_transient_failures_keep_retrying_after_five_attempts_with_capped_backoff(self):
        errors = [httpx.ConnectError('offline'), httpx.ReadTimeout('timed out')]
        for status in (408, 429, 500, 502, 503, 504):
            response = httpx.Response(status, request=httpx.Request('POST', 'https://provider.example/v1'))
            errors.append(httpx.HTTPStatusError('unavailable', request=response.request, response=response))
        for number, error in enumerate(errors):
            with self.subTest(error=type(error).__name__, status=getattr(getattr(error, 'response', None), 'status_code', None)):
                # Independent stores keep other failed sources out of this scan.
                settings = self.settings.model_copy(update={'state_dir': self.root / f'state-{number}',
                    'knowledge_source_dir': self.root / f'sources-{number}'})
                store = Store(settings.knowledge_source_dir)
                source = store.upload('transient.txt', b'Brew coffee.')
                def failing(*args):
                    raise error
                worker = Worker(settings, store, self.sink, failing)
                for attempt in range(1, 9):
                    now = 1000 * attempt
                    with patch('app.knowledge.worker.time.time', return_value=now):
                        worker.run_once()
                    job = worker.job(source['id'])
                    self.assertEqual(job['attempts'], attempt)
                    self.assertGreater(job['next_retry_at'], now)
                    self.assertLessEqual(job['next_retry_at'], now + 900)

    def test_permanent_failures_stop_until_restart_or_manual_retry(self):
        source = self.store.upload('permanent.txt', b'Brew coffee.')
        def failing(*args):
            httpx.Response(401, request=httpx.Request('POST', 'https://provider.example/v1')).raise_for_status()
        worker = Worker(self.settings, self.store, self.sink, failing)
        for attempt in range(1, 8):
            with patch('app.knowledge.worker.time.time', return_value=1000 * attempt):
                worker.run_once()
        self.assertEqual(worker.job(source['id'])['attempts'], 5)
        worker.retry(source['id'])
        with patch('app.knowledge.worker.time.time', return_value=8000):
            worker.run_once()
        self.assertEqual(worker.job(source['id'])['attempts'], 1)
        restarted = Worker(self.settings, self.store, self.sink, failing)
        with patch('app.knowledge.worker.time.time', return_value=8001):
            restarted.run_once()
        self.assertEqual(restarted.job(source['id'])['attempts'], 1)
        self.assertEqual(restarted.job(source['id'])['next_retry_at'], 8031)
        with patch('app.knowledge.worker.time.time', return_value=8002):
            restarted.run_once()
        self.assertEqual(restarted.job(source['id'])['next_retry_at'], 8031)

    def test_invalid_model_unit_does_not_block_following_notes_and_resumes_from_cache(self):
        from app.knowledge.config import save_config
        source = self.store.upload('mixed.txt', b'Brew with 18 g coffee.\n\nUse 93 C water.')
        base = self.settings.model_copy(update={'openrouter_api_key':'fixture-key'})
        save_config(base, {'text_model':'fixture/model'})
        posts = []
        def transport(request):
            if request.method == 'GET':
                return httpx.Response(200, json={'data':[{'id':'fixture/model', 'architecture':{'input_modalities':['text']}}]})
            content = json.loads(json.loads(request.content)['messages'][1]['content'])['content']
            posts.append(content)
            answer = {'content':content, 'topics':['brewing'], 'classification_confident':True, 'knowledge_confident':True, 'reason':'fixture'}
            if content.startswith('Brew'):
                answer['topics'] = ['unknown-topic']
            return httpx.Response(200, json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps(answer)}}]})
        client_type = httpx.Client
        with patch('app.knowledge.processing.httpx.Client', side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(transport))):
            worker = Worker(base, self.store, self.sink)
            worker.run_once()
        self.assertEqual(worker.job(source['id'])['status'], 'complete')
        self.assertEqual(posts, ['Brew with 18 g coffee.', 'Use 93 C water.'])
        results = worker.job(source['id'])['results']
        self.assertEqual([r['status'] for r in results.values()], ['pending','approved'])
        self.assertEqual(sum(d.assistant_eligible for d in self.sink.documents.values()), 1)
        worker.retry(source['id'])
        with patch('app.knowledge.processing.httpx.Client', side_effect=AssertionError('completed chunks must be reused')):
            worker.run_once()
        self.assertEqual(worker.job(source['id'])['status'], 'complete')


if __name__ == '__main__':
    unittest.main()
