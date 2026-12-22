import json
from pathlib import Path
import shutil
import tempfile
import unittest

from app.knowledge.store import Store, Conflict


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'sources'
        self.store = Store(self.root)

    def test_human_json_correction_updates_source_and_survives_migration(self):
        source = self.store.upload('recipe.json', b'{"ratio":16,"temperature":93}')
        unit = next(u for u in source['units'] if '16' in u['content'])
        updated = self.store.label(source['id'], unit['id'], source['revision'],
                                   unit['content'].replace('16', '17'), ['brewing'], 'approved', 'Verified')
        canonical = self.store.directory(source['id']) / updated['canonical_path']
        self.assertEqual(json.loads(canonical.read_text())['ratio'], 17)
        migrated = Path(self.temp.name) / 'new-server' / 'sources'
        shutil.copytree(self.root, migrated)
        retained = Store(migrated).get(source['id'])
        reviewed = next(u for u in retained['units'] if u['id'] == unit['id'])
        self.assertEqual(reviewed['label']['status'], 'approved')
        self.assertEqual(reviewed['label']['topics'], ['brewing'])
        self.assertEqual(reviewed['label']['note'], 'Verified')

    def test_stale_label_rejected_without_overwriting(self):
        source = self.store.upload('notes.txt', b'Use 93 C water.')
        unit = source['units'][0]
        self.store.label(source['id'], unit['id'], 1, unit['content'], ['brewing'], 'approved', '')
        with self.assertRaises(Conflict):
            self.store.label(source['id'], unit['id'], 1, 'bad', ['tweaking'], 'rejected', '')
        self.assertEqual(self.store.get(source['id'])['units'][0]['content'], 'Use 93 C water.')

    def test_invalid_json_correction_does_not_mutate_source(self):
        source = self.store.upload('notes.json', b'{"ratio":16}')
        with self.assertRaises(ValueError):
            self.store.label(source['id'], source['units'][0]['id'], 1, '{broken', ['brewing'], 'approved', '')
        self.assertEqual(self.store.get(source['id'])['revision'], 1)

    def test_replacement_preserves_only_unchanged_human_labels(self):
        source = self.store.upload('notes.json', b'[{"id":"a","ratio":16},{"id":"b","ratio":18}]')
        for unit in list(source['units']):
            source = self.store.label(source['id'], unit['id'], source['revision'], unit['content'], ['brewing'], 'approved', '')
        changed = self.store.upload('notes.json', b'[{"id":"a","ratio":16},{"id":"b","ratio":19}]',
                                    source_id=source['id'], revision=source['revision'])
        self.assertEqual(sum(u.get('label', {}).get('status') == 'approved' for u in changed['units']), 1)
        self.assertEqual(len(changed['annotation_history']), 2)

    def test_duplicate_upload_is_idempotent_and_traversal_is_rejected(self):
        first = self.store.upload('notes.txt', b'Coffee')
        self.assertEqual(self.store.upload('notes.txt', b'Coffee')['id'], first['id'])
        with self.assertRaises(ValueError):
            self.store.get('../outside')

    def test_disable_changes_revision_but_retains_labels(self):
        source = self.store.upload('notes.txt', b'Coffee')
        changed = self.store.update(source['id'], source['revision'], enabled=False)
        self.assertFalse(changed['enabled'])
        self.assertEqual(changed['revision'], 2)

    def test_jsonl_id_correction_updates_locator_and_supports_second_edit(self):
        source = self.store.upload('notes.jsonl', b'{"id":"old","ratio":16}\n')
        source = self.store.label(source['id'], source['units'][0]['id'], 1, '{"id":"new","ratio":17}', ['brewing'], 'approved', '')
        source = self.store.label(source['id'], source['units'][0]['id'], 2, '{"id":"new","ratio":18}', ['brewing'], 'approved', '')
        from app.knowledge.formats import extract_file
        actual = extract_file(self.store.directory(source['id']) / source['canonical_path'])
        self.assertEqual([(u['key'],u['content']) for u in source['units']], [(u['key'],u['content']) for u in actual])

    def test_split_paragraphs_retain_their_review_and_other_labels(self):
        source = self.store.upload('notes.txt', b'First\n\nSecond')
        source = self.store.label(source['id'], source['units'][1]['id'], 1, 'Second', ['tweaking'], 'rejected', 'Wrong')
        source = self.store.label(source['id'], source['units'][0]['id'], 2, 'First corrected\n\nInserted', ['brewing'], 'approved', '')
        self.assertEqual([u['content'] for u in source['units']], ['First corrected', 'Inserted', 'Second'])
        self.assertEqual([u['label']['status'] for u in source['units']], ['approved', 'approved', 'rejected'])
        source = self.store.label(source['id'], source['units'][2]['id'], 3, 'Second corrected', ['tweaking'], 'approved', '')
        canonical = (self.store.directory(source['id']) / source['canonical_path']).read_text()
        self.assertEqual(canonical, 'First corrected\n\nInserted\n\nSecond corrected')

    def test_youtube_reextraction_retains_correction_for_same_raw_but_flags_changed_raw(self):
        source = self.store.youtube('https://youtu.be/dQw4w9WgXcQ')
        raw = [{'key':'transcript:1','content':'Use 18 g','kind':'text'}]
        source = self.store.extracted(source['id'], 1, raw)
        source = self.store.label(source['id'], source['units'][0]['id'], 1, 'Use 19 g', ['brewing'], 'approved', 'Measured')
        source = self.store.reprocess(source['id'], source['revision'])
        source = self.store.extracted(source['id'], source['revision'], raw)
        self.assertEqual(source['units'][0]['content'], 'Use 19 g')
        self.assertEqual(source['units'][0]['label']['status'], 'approved')
        changed = self.store.extracted(source['id'], source['revision'], [{'key':'transcript:1','content':'Use 20 g','kind':'text'}])
        self.assertNotIn('label', changed['units'][0])
        self.assertEqual(changed['units'][0]['previous_label']['content'], 'Use 19 g')

    def test_raw_replacement_reapplies_correction_to_canonical_and_preserves_original(self):
        raw = b'{"ratio":16,"temperature":93}'
        source = self.store.upload('notes.json', raw)
        original_path = source['original_path']
        source = self.store.label(source['id'], source['units'][0]['id'], 1, '17', ['brewing'], 'approved', '')
        source = self.store.upload('notes.json', b'{"ratio":16,"temperature":94}', source_id=source['id'], revision=source['revision'])
        self.assertEqual(source['units'][0]['content'], '17')
        self.assertEqual(source['units'][0]['label']['status'], 'approved')
        self.assertEqual(json.loads((self.store.directory(source['id']) / source['canonical_path']).read_text()), {'ratio':17,'temperature':94})
        self.assertEqual((self.store.directory(source['id']) / original_path).read_bytes(), raw)

    def test_reupload_of_raw_split_paragraph_reapplies_entire_correction(self):
        raw = b'First\n\nSecond'
        source = self.store.upload('notes.txt', raw)
        source = self.store.label(source['id'], source['units'][0]['id'], 1, 'First corrected\n\nInserted', ['brewing'], 'approved', '')
        source = self.store.upload('notes.txt', raw, source_id=source['id'], revision=source['revision'])
        self.assertEqual([u['content'] for u in source['units']], ['First corrected','Inserted','Second'])
        self.assertEqual([u.get('label',{}).get('status') for u in source['units']], ['approved','approved',None])

    def test_editing_youtube_url_does_not_break_deduplication(self):
        first = self.store.youtube('https://youtu.be/dQw4w9WgXcQ')
        moved = self.store.update(first['id'], 1, url='https://youtu.be/abcdefghijk')
        self.assertEqual(self.store.youtube('https://youtu.be/abcdefghijk')['id'], moved['id'])
        restored = self.store.youtube('https://youtu.be/dQw4w9WgXcQ')
        self.assertNotEqual(restored['id'], moved['id'])
        self.assertEqual(restored['url'], 'https://www.youtube.com/watch?v=dQw4w9WgXcQ')

    def test_inserted_paragraph_does_not_lose_unchanged_raw_correction(self):
        source = self.store.upload('notes.txt', b'First\n\nSecond')
        source = self.store.label(source['id'], source['units'][0]['id'], 1, 'First corrected', ['brewing'], 'approved', '')
        source = self.store.upload('notes.txt', b'Preface\n\nFirst\n\nSecond', source_id=source['id'], revision=2)
        self.assertEqual(source['units'][1]['content'], 'First corrected')
        self.assertEqual(source['units'][1]['label']['status'], 'approved')
        source = self.store.upload('notes.txt', b'Preface\n\nFirst\n\nSecond', source_id=source['id'], revision=3)
        self.assertEqual(source['units'][1]['content'], 'First corrected')

    def test_equal_json_scalars_never_transfer_reviews_between_fields(self):
        source = self.store.upload('notes.json', b'{"ratio":18,"temperature":19}')
        source = self.store.label(source['id'], source['units'][0]['id'], 1, '18', ['brewing'], 'approved', 'Ratio only')
        source = self.store.upload('notes.json', b'{"ratio":19,"temperature":18}', source_id=source['id'], revision=2)
        self.assertTrue(all('label' not in u for u in source['units']))
        self.assertEqual(source['units'][0]['previous_label']['note'], 'Ratio only')

    def test_replacement_retains_correction_when_json_root_becomes_object(self):
        source = self.store.upload('notes.json', b'{}')
        source = self.store.label(source['id'], source['units'][0]['id'], 1, '{"ratio":17,"temperature":93}', ['brewing'], 'approved', '')
        source = self.store.upload('notes.json', b'{}', source_id=source['id'], revision=2)
        self.assertEqual([u['content'] for u in source['units']], ['17','93'])
        self.assertTrue(all(u['label']['status'] == 'approved' for u in source['units']))


if __name__ == '__main__':
    unittest.main()
