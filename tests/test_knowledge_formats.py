import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from app.knowledge import formats


class FormatTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, name, content):
        path = self.root / name
        path.write_bytes(content.encode('utf-8'))
        return path

    def test_json_preserves_nested_types_and_pointer_escaping(self):
        path = self.write('source.json', '{"a/b~c":{"ratio":1.5,"tags":[true,null,3]},"count":2}')
        units = formats.extract_file(path)
        self.assertEqual([u['key'] for u in units], ['/a~1b~0c', '/count'])
        self.assertEqual(json.loads(units[0]['content']), {'ratio': 1.5, 'tags': [True, None, 3]})
        formats.replace_unit(path, '/count', '5')
        self.assertEqual(json.loads(path.read_text())['count'], 5)
        self.assertEqual(formats.extract_file(path)[0], units[0])

    def test_json_array_and_scalar_edit_validate_before_write(self):
        path = self.write('source.json', '[{"id":7},false]')
        self.assertEqual([u['key'] for u in formats.extract_file(path)], ['/0', '/1'])
        original = path.read_bytes()
        for content in ('{broken', 'NaN'):
            with self.assertRaises(ValueError):
                formats.replace_unit(path, '/0', content)
            self.assertEqual(path.read_bytes(), original)
        formats.replace_unit(path, '/1', 'null')
        self.assertEqual(json.loads(path.read_text()), [{'id': 7}, None])
        scalar = self.write('scalar.json', '42')
        formats.replace_unit(scalar, '', 'true')
        self.assertEqual(json.loads(scalar.read_text()), True)

    def test_json_edit_preserves_exact_decimal_lexemes(self):
        path = self.write('precision.json', '{"ratio":0.1234567890123456789012345,"edit":1}')
        self.assertEqual(formats.extract_file(path)[0]['content'], '0.1234567890123456789012345')
        formats.replace_unit(path, '/edit', '2')
        self.assertIn('0.1234567890123456789012345', path.read_text())
        path = self.write('precision.jsonl', '{"id":1,"ratio":0.1234567890123456789012345}\n')
        unit = formats.extract_file(path)[0]
        self.assertIn('0.1234567890123456789012345', unit['content'])
        formats.replace_unit(path, unit['key'], '{\n"id":1, "ratio":0.9876543210987654321098765\n}')
        self.assertIn('0.9876543210987654321098765', path.read_text())

    def test_ambiguous_duplicate_json_fields_are_rejected(self):
        path = self.write('duplicate.json', '{"ratio":1,"ratio":2}')
        with self.assertRaises(ValueError):
            formats.extract_file(path)

    def test_jsonl_ids_survive_reordering_and_untouched_records_keep_types(self):
        path = self.write('source.jsonl', '{"id":"coffee","ratio":16.5}\n{"id":2,"ok":true}\n')
        first = formats.extract_file(path)[0]
        path.write_text('{"id":2,"ok":true}\n{"id":"coffee","ratio":16.5}\n', encoding='utf-8')
        formats.replace_unit(path, first['key'], '{"id":"coffee","ratio":17,"nested":[false,1]}')
        values = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual(values, [{'id': 2, 'ok': True}, {'id': 'coffee', 'ratio': 17, 'nested': [False, 1]}])
        original = path.read_bytes()
        with self.assertRaises(ValueError):
            formats.replace_unit(path, first['key'], '{bad}')
        self.assertEqual(path.read_bytes(), original)

    def test_duplicate_jsonl_ids_remain_distinct(self):
        path = self.write('source.jsonl', '{"id":1,"a":1}\n{"id":1,"a":2}\n3\n')
        units = formats.extract_file(path)
        self.assertEqual(len(set(u['key'] for u in units)), 3)
        formats.replace_unit(path, units[1]['key'], '{"id":1,"a":4}')
        self.assertEqual(json.loads(path.read_text().splitlines()[1])['a'], 4)

    def test_text_edit_preserves_other_paragraph_keys_and_newlines(self):
        path = self.root / 'source.md'
        path.write_bytes(b'First paragraph.\r\n\r\nSecond paragraph.\r\n')
        before = formats.extract_file(path)
        formats.replace_unit(path, before[0]['key'], 'A longer first paragraph.')
        after = formats.extract_file(path)
        self.assertEqual(before[1], after[1])
        self.assertIn(b'\r\n\r\nSecond paragraph.\r\n', path.read_bytes())

    def test_code_is_exact_and_python_invalid_edits_do_not_change_file(self):
        code = '# keep comments\n\ndef brew():\n    return {"ratio": 16}\n'
        path = self.write('source.py', code)
        unit = formats.extract_file(path)[0]
        self.assertEqual(unit['kind'], 'code')
        self.assertEqual(unit['content'], code)
        with self.assertRaises((ValueError, SyntaxError)):
            formats.replace_unit(path, unit['key'], 'def broken(')
        self.assertEqual(path.read_text(), code)
        formats.replace_unit(path, unit['key'], code.replace('16', '17'))
        self.assertIn('17', path.read_text())

    def test_rejects_oversize_inputs_and_unsafe_archive_expansion(self):
        path = self.write('source.txt', 'A' * 12)
        with patch.object(formats, 'MAX_FILE_BYTES', 10), self.assertRaises(ValueError):
            formats.extract_file(path)
        path = self.root / 'source.docx'
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('word/document.xml', 'A' * 1000)
        with patch.object(formats, 'MAX_ARCHIVE_BYTES', 100), self.assertRaises(ValueError):
            formats.extract_file(path)

    def test_unknown_locator_and_binary_edits_do_not_overwrite(self):
        path = self.write('source.txt', 'Original')
        with self.assertRaises(ValueError):
            formats.replace_unit(path, 'missing', 'Changed')
        self.assertEqual(path.read_text(), 'Original')
        with self.assertRaises(ValueError):
            formats.replace_unit(self.root / 'file.pdf', 'page:1', 'Changed')

    def test_docx_extracts_paragraphs_and_table_cells(self):
        from docx import Document
        path = self.root / 'source.docx'
        document = Document()
        document.add_paragraph('Use 18 g coffee.')
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = 'Water'
        table.cell(0, 1).text = '300 ml'
        document.save(path)
        units = formats.extract_file(path)
        self.assertEqual([unit['content'] for unit in units], ['Use 18 g coffee.', 'Water\t300 ml'])

    def test_pdf_extracts_page_text_and_rejects_image_only_document(self):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
        path = self.root / 'source.pdf'
        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=300)
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 12 Tf 20 250 Td (Bloom for 30 seconds.) Tj ET')
        page[NameObject('/Contents')] = stream
        writer.write(path)
        self.assertEqual(formats.extract_file(path)[0]['content'], 'Bloom for 30 seconds.')
        blank = PdfWriter()
        blank.add_blank_page(width=300, height=300)
        blank.write(path)
        with self.assertRaisesRegex(ValueError, 'no extractable text'):
            formats.extract_file(path)


if __name__ == '__main__':
    unittest.main()
