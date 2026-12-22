"""Bounded, non-executing extraction and atomic edits of original source files."""

import ast
from collections import Counter
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import quote

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 2_000_000
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 2000
CODE_EXTENSIONS = {'.py', '.js', '.jsx', '.ts', '.tsx', '.php', '.java', '.c', '.h', '.cpp', '.cs', '.go', '.rs', '.rb', '.sh', '.sql', '.html', '.css', '.yaml', '.yml', '.toml'}
TEXT_EXTENSIONS = {'.txt', '.md', '.markdown', '.rst', '.log', '.srt', '.vtt'}
SUPPORTED_EXTENSIONS = CODE_EXTENSIONS | TEXT_EXTENSIONS | {'.json', '.jsonl', '.ndjson', '.pdf', '.docx'}


def _loads(content):
    def reject(value):
        raise ValueError(f'Non-finite JSON value: {value}')
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'Duplicate JSON field: {key}')
            result[key] = value
        return result
    return json.loads(content, parse_constant=reject, object_pairs_hook=unique)


def _json_spans(content):
    """Locate top-level values without reserializing precision-sensitive numbers."""
    value = _loads(content)
    decoder = json.JSONDecoder()
    start = len(content) - len(content.lstrip())
    if not isinstance(value, (dict, list)) or not value:
        return [('', start, len(content.rstrip()))]
    spans = []
    cursor = start + 1
    for index in range(len(value)):
        while content[cursor].isspace():
            cursor += 1
        if isinstance(value, dict):
            key, cursor = decoder.raw_decode(content, cursor)
            while content[cursor].isspace() or content[cursor] == ':':
                cursor += 1
        else:
            key = index
        begin = cursor
        _, cursor = decoder.raw_decode(content, cursor)
        spans.append(('/' + _pointer(key), begin, cursor))
        while content[cursor].isspace():
            cursor += 1
        if content[cursor] == ',':
            cursor += 1
    return spans


def _pointer(value):
    return str(value).replace('~', '~0').replace('/', '~1')


def _unit(key, content, kind='text'):
    return {'key': key, 'content': content, 'kind': kind}


def _bounded(units):
    if sum(len(unit['content']) for unit in units) > MAX_TEXT_CHARS:
        raise ValueError('Extracted text exceeds the size limit')
    if not units or not any(unit['content'].strip() for unit in units):
        raise ValueError('Source contains no extractable text')
    return units


def _read(path):
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError('Source exceeds the file size limit')
    # Preserve original newline sequences when editing text and code.
    return path.read_bytes().decode('utf-8-sig')


def _paragraphs(content):
    return list(re.finditer(r'\S[^\r\n]*(?:(?:\r?\n)(?![ \t]*\r?\n)[^\r\n]+)*', content))


def _jsonl_records(content):
    records = [(index, _loads(line)) for index, line in enumerate(content.splitlines()) if line.strip()]
    ids = [json.dumps(value['id'], ensure_ascii=False, sort_keys=True) if isinstance(value, dict) and 'id' in value else None for _, value in records]
    counts = Counter(ids)
    return [(('jsonl:id:' + quote(identity, safe='')) if identity is not None and counts[identity] == 1 else f'jsonl:line:{index + 1}', index, value)
            for (index, value), identity in zip(records, ids)]


def _check_archive(path):
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_ARCHIVE_MEMBERS or sum(item.file_size for item in entries) > MAX_ARCHIVE_BYTES:
            raise ValueError('Document archive exceeds the expanded size limit')


def extract_file(path: Path) -> list[dict]:
    path = Path(path)
    extension = path.suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise ValueError(f'Unsupported source format: {extension}')
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError('Source exceeds the file size limit')
    if extension == '.pdf':
        from pypdf import PdfReader
        units = []
        total = 0
        for index, page in enumerate(PdfReader(path).pages):
            text = page.extract_text() or ''
            total += len(text)
            if total > MAX_TEXT_CHARS:
                raise ValueError('Extracted text exceeds the size limit')
            if text.strip():
                units.append(_unit(f'page:{index + 1}', text))
        return _bounded(units)
    if extension == '.docx':
        _check_archive(path)
        from docx import Document
        document = Document(path)
        units = [_unit(f'paragraph:{i + 1}', p.text) for i, p in enumerate(document.paragraphs) if p.text.strip()]
        for table_index, table in enumerate(document.tables):
            for row_index, row in enumerate(table.rows):
                content = '\t'.join(cell.text for cell in row.cells)
                if content.strip():
                    units.append(_unit(f'table:{table_index + 1}:row:{row_index + 1}', content))
        return _bounded(units)
    content = _read(path)
    if len(content) > MAX_TEXT_CHARS:
        raise ValueError('Extracted text exceeds the size limit')
    if extension == '.json':
        units = [_unit(key, content[start:end], 'json') for key, start, end in _json_spans(content)]
    elif extension in {'.jsonl', '.ndjson'}:
        lines = content.splitlines()
        units = [_unit(key, lines[index].strip(), 'json') for key, index, _ in _jsonl_records(content)]
    elif extension in CODE_EXTENSIONS:
        units = [_unit('code:whole', content, 'code')]
    else:
        units = [_unit(f'paragraph:{index + 1}', match.group(), 'text') for index, match in enumerate(_paragraphs(content))]
    return _bounded(units)


def _atomic_write(path, content):
    encoded = content.encode('utf-8')
    if len(encoded) > MAX_FILE_BYTES or len(content) > MAX_TEXT_CHARS:
        raise ValueError('Edited source exceeds the size limit')
    descriptor, name = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def replace_unit(path: Path, key: str, content: str) -> None:
    path = Path(path)
    extension = path.suffix.lower()
    if extension in {'.pdf', '.docx'}:
        raise ValueError('Edit the canonical extracted text for binary documents')
    if key not in {unit['key'] for unit in extract_file(path)}:
        raise ValueError(f'Unknown source unit: {key}')
    original = _read(path)
    if extension == '.json':
        _loads(content)
        start, end = next((start, end) for locator, start, end in _json_spans(original) if locator == key)
        updated = original[:start] + content.strip() + original[end:]
        _loads(updated)
    elif extension in {'.jsonl', '.ndjson'}:
        _loads(content)
        lines = original.splitlines(keepends=True)
        index = next(index for locator, index, _ in _jsonl_records(original) if locator == key)
        newline = '\r\n' if lines[index].endswith('\r\n') else '\n' if lines[index].endswith('\n') else ''
        # Compact only whitespace outside quoted strings; preserve numeric lexemes.
        compact = ''.join(re.findall(r'"(?:[^"\\]|\\.)*"|[^\s"]+', content))
        lines[index] = compact + newline
        updated = ''.join(lines)
        _jsonl_records(updated)
    elif extension in CODE_EXTENSIONS:
        updated = content
        if extension == '.py':
            ast.parse(updated)
    else:
        index = int(key.split(':')[1]) - 1
        match = _paragraphs(original)[index]
        updated = original[:match.start()] + content + original[match.end():]
    _atomic_write(path, updated)
