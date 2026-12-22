"""Adopting retained YouTube text must retire its legacy evidence copy."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.ingest.sources import _youtube_documents, load_source_documents
from app.knowledge.store import Store
from app.knowledge.worker import Worker
from app.settings import Settings
from tests.test_knowledge_indexing import FakeClient


class LegacyAdoptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.base = Settings(_env_file=None, state_dir=root / 'state',
                             knowledge_source_dir=root / 'sources',
                             embedding_provider='', embedding_model='')
        self.video_id = 'abcdefghijk'
        folder = self.base.knowledge_source_dir / 'youtube' / self.video_id
        folder.mkdir(parents=True)
        url = 'https://youtu.be/' + self.video_id
        (folder / 'source.md').write_text('Use 93 C water.', encoding='utf-8')
        (folder / 'metadata.json').write_text(json.dumps({'url': url}), encoding='utf-8')
        (folder.parent / 'links.jsonl').write_text(json.dumps({'url': url}), encoding='utf-8')
        self.legacy = _youtube_documents(self.video_id, folder / 'source.md', folder / 'metadata.json')
        self.store = Store(self.base.knowledge_source_dir)
        self.client = FakeClient(self.base.meili_index_uid)
        self.client.data[self.base.meili_index_uid].update({d.document_id: d.as_meilisearch_document() for d in self.legacy})
        self.enterContext(patch('app.knowledge.indexing.get_client', return_value=self.client))
        self.worker = Worker(self.base, store=self.store)
        self.worker.run_once()

    def test_rejected_adopted_source_has_no_eligible_legacy_copy(self):
        source = self.store.all()[0]
        unit = source['units'][0]
        self.store.label(source['id'], unit['id'], source['revision'], unit['content'], [], 'rejected', 'Incorrect')
        self.worker.run_once()
        documents = self.client.data[self.base.meili_index_uid]
        self.assertFalse(any(d['assistant_eligible'] for d in documents.values()))
        self.assertFalse(any(d['source_id'] == 'youtube:' + self.video_id for d in documents.values()))

    def test_rebuild_and_cli_retire_adopted_legacy_batch(self):
        with patch('app.ingest.sources.load_jsonl_file', return_value=[]), \
             patch('app.ingest.sources.load_workbook_documents', return_value=[]), \
             patch('app.ingest.sources.load_markdown_file', return_value=[]):
            for include_managed in (False, True):
                with self.subTest(include_managed=include_managed):
                    batches = load_source_documents(self.store.root, include_managed=include_managed)
                    batch = batches['youtube/' + self.video_id]
                    self.assertEqual(batch.documents, [])
                    self.assertIn(self.store.directory(self.store.all()[0]['id']) / 'source.json', batch.input_paths)


if __name__ == '__main__':
    unittest.main()
