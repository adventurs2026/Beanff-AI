"""Existing documents must join the same resumable review flow as uploads."""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from app.knowledge.store import Store, read_bundle
from app.knowledge.worker import Worker
from app.ingest.sources import load_source_documents
from app.settings import Settings
from tests.test_knowledge_worker import MemoryIndex


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = Settings(_env_file=None, state_dir=self.root / 'state',
                             knowledge_source_dir=self.root / 'sources',
                             embedding_provider='', embedding_model='')
        self.store = Store(self.base.knowledge_source_dir)
        self.sink = MemoryIndex()

    def put(self, name, text):
        path = self.store.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_existing_documents_are_discovered_once_and_processed(self):
        self.put('seed/notes.txt', 'Use 93 C water.')
        self.put('inbox/recipe.json', '{"ratio":16}')
        self.put('inbox/sample.py', 'dose = 18\n')
        worker = Worker(self.base, self.store, self.sink)
        worker.run_once()
        sources = self.store.all()
        self.assertEqual(len(sources), 3)
        self.assertEqual({s['origin_path'] for s in sources}, {'seed/notes.txt', 'inbox/recipe.json', 'inbox/sample.py'})
        self.assertEqual({worker.job(s['id'])['status'] for s in sources}, {'complete'})
        self.assertFalse(any(d.assistant_eligible for d in self.sink.documents.values()))
        with patch('app.knowledge.formats.extract_file', side_effect=AssertionError('unchanged file parsed again')):
            worker.run_once()
        self.assertEqual(self.store.all(), sources)

    def test_changed_files_keep_identity_and_unchanged_human_corrections_after_migration(self):
        path = self.put('notes.txt', 'Use 93 C water.\n\nTry a finer grind.')
        Worker(self.base, self.store, self.sink).run_once()
        source = self.store.all()[0]
        self.store.label(source['id'], source['units'][0]['id'], 1, 'Use 92 C water.', ['brewing'], 'approved', '')
        moved = self.root / 'migrated'
        shutil.copytree(self.store.root, moved)
        base = self.base.model_copy(update={'state_dir': self.root / 'fresh-state', 'knowledge_source_dir': moved})
        migrated = Store(moved)
        worker = Worker(base, migrated, self.sink)
        worker.run_once()
        self.assertEqual(migrated.all()[0]['revision'], 2)
        (moved / path.relative_to(self.store.root)).write_text('Use 93 C water.\n\nTry a coarser grind.', encoding='utf-8')
        worker.run_once()
        updated = migrated.all()[0]
        self.assertEqual(updated['id'], source['id'])
        self.assertEqual(updated['revision'], 3)
        self.assertEqual(updated['units'][0]['content'], 'Use 92 C water.')
        self.assertEqual(updated['units'][0]['label']['status'], 'approved')
        self.assertEqual(updated['units'][1]['content'], 'Try a coarser grind.')

    def test_invalid_documents_do_not_block_other_files_and_internal_files_are_ignored(self):
        self.put('bad.json', '{broken')
        self.put('good.txt', 'Brew coffee.')
        self.put('.private/secret.txt', 'Not a source')
        self.put('youtube/links.jsonl', '')
        self.put('seed/jsonl/recipes.jsonl', '{"recipe_id":"curated"}')
        self.put('managed/orphan/revisions/raw.txt', 'Do not recursively import bundles')
        Worker(self.base, self.store, self.sink).run_once()
        self.assertEqual([s['origin_path'] for s in self.store.all()], ['good.txt'])
        self.assertIn('bad.json', read_bundle(self.base.state_dir / 'knowledge-worker.json')['error'])

    def test_seed_markdown_and_tips_are_retired_from_legacy_batches(self):
        self.put('seed/数据集说明.md', '# 冲煮配方\nUse 93 C water.')
        self.put('seed/brewing_tips.jsonl', '{"tip_id":"tip-1","title":"Filter","content":"Use 16 g coffee."}')
        Worker(self.base, self.store, self.sink).run_once()
        sources = {s['origin_path']: s for s in self.store.all()}
        self.assertTrue(sources['seed/数据集说明.md']['legacy_document_ids'])
        self.assertEqual(sources['seed/brewing_tips.jsonl']['legacy_source_ids'], ['wordpress-brewing-tips'])
        with patch('app.ingest.sources.load_jsonl_file', return_value=[]), \
             patch('app.ingest.sources.load_workbook_documents', return_value=[]), \
             patch('app.ingest.sources.load_markdown_file', return_value=[]):
            batches = load_source_documents(self.store.root, include_managed=False)
        self.assertEqual(batches['seed/数据集说明.md'].documents, [])
        self.assertEqual(batches['seed/brewing_tips.jsonl'].documents, [])
        self.assertIn(self.store.directory(sources['seed/数据集说明.md']['id']) / 'source.json',
                      batches['seed/数据集说明.md'].input_paths)

    def test_legacy_loader_finds_brewing_tips_at_actual_seed_location(self):
        self.put('seed/brewing_tips.jsonl', '{"tip_id":"tip-1","title":"Filter","content":"Use 16 g coffee."}')
        with patch('app.ingest.sources.load_jsonl_file', return_value=[]), \
             patch('app.ingest.sources.load_workbook_documents', return_value=[]), \
             patch('app.ingest.sources.load_markdown_file', return_value=[]):
            batches = load_source_documents(self.store.root, include_managed=False)
        self.assertEqual(len(batches['seed/brewing_tips.jsonl'].documents), 1)

    def test_current_tip_path_takes_precedence_without_old_path_bypassing_review(self):
        current = self.put('seed/brewing_tips.jsonl', '{"tip_id":"tip-1","title":"Filter","content":"Current tip"}')
        self.put('seed/jsonl/brewing_tips.jsonl', '{"tip_id":"tip-1","title":"Filter","content":"Old tip"}')
        worker = Worker(self.base, self.store, self.sink)
        worker.run_once()
        self.assertEqual(len(self.store.all()), 1)
        # Removing the raw import doesn't remove the durable reviewed bundle or
        # revive a legacy fallback with potentially outdated approved content.
        current.unlink()
        worker.run_once()
        self.assertEqual(len(self.store.all()), 1)
        with patch('app.ingest.sources.load_jsonl_file', return_value=[]), \
             patch('app.ingest.sources.load_workbook_documents', return_value=[]), \
             patch('app.ingest.sources.load_markdown_file', return_value=[]):
            batches = load_source_documents(self.store.root, include_managed=False)
        self.assertEqual(batches['seed/jsonl/brewing_tips.jsonl'].documents, [])

    def test_moving_previously_reviewed_tips_to_current_path_keeps_one_identity(self):
        self.put('seed/jsonl/brewing_tips.jsonl', '{"tip_id":"tip-1","title":"Filter","content":"Use 93 C water."}')
        worker = Worker(self.base, self.store, self.sink)
        worker.run_once()
        source = self.store.all()[0]
        unit = source['units'][0]
        self.store.label(source['id'], unit['id'], 1, unit['content'], ['brewing'], 'approved', '')
        worker.run_once()
        self.put('seed/brewing_tips.jsonl', '{"tip_id":"tip-1","title":"Filter","content":"Use 90 C water."}')
        worker.run_once()
        self.assertEqual(len(self.store.all()), 1)
        source = self.store.all()[0]
        self.assertEqual(source['origin_path'], 'seed/brewing_tips.jsonl')
        self.assertEqual(source['revision'], 3)
        self.assertEqual(len(self.sink.documents), 1)
        self.assertFalse(any(d.assistant_eligible for d in self.sink.documents.values()))

    def test_configured_state_subtree_is_never_discovered(self):
        self.put('runtime/admin-auth.json', '{"totp_secret":"fake-secret-never-a-source"}')
        self.put('notes.txt', 'Brew coffee.')
        base = self.base.model_copy(update={'state_dir': self.store.root / 'runtime'})
        Worker(base, self.store, self.sink).run_once()
        self.assertEqual([s['origin_path'] for s in self.store.all()], ['notes.txt'])


if __name__ == '__main__':
    unittest.main()
