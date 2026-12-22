"""Portable source bundles. A single atomic manifest commits each revision."""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from time import time

from app.state_files import locked_file, write_json

MAX_UPLOAD = 10 * 1024 * 1024
MAX_BUNDLE = 64 * 1024 * 1024


class Conflict(ValueError):
    pass


def digest(value: str | bytes) -> str:
    return hashlib.sha256(value.encode('utf-8') if isinstance(value, str) else value).hexdigest()


def read_bundle(path: Path, default=None):
    if not path.exists():
        return deepcopy(default)
    with path.open('rb') as stream:
        raw = stream.read(MAX_BUNDLE + 1)
    if len(raw) > MAX_BUNDLE:
        raise ValueError('Knowledge data exceeds the supported size.')
    return json.loads(raw)


def atomic_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.write-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        if os.name != 'nt':
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.managed = self.root / 'managed'
        self.lock = self.root / '.knowledge.lock'

    def directory(self, source_id: str) -> Path:
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', source_id):
            raise ValueError('Invalid source ID.')
        path = self.managed / source_id
        if path.is_symlink():
            raise ValueError('Source symlinks are not supported.')
        return path

    def get(self, source_id: str) -> dict:
        source = read_bundle(self.directory(source_id) / 'source.json')
        if source is None:
            raise FileNotFoundError('Source not found.')
        if source.get('version') != 1 or source.get('id') != source_id:
            raise ValueError('Invalid source bundle.')
        return source

    def all(self) -> list[dict]:
        if not self.managed.exists():
            return []
        return [self.get(p.name) for p in sorted(self.managed.iterdir())
                if p.is_dir() and (p / 'source.json').exists()]

    def _commit(self, source: dict) -> dict:
        source['updated_at'] = time()
        if len(json.dumps(source, ensure_ascii=False).encode('utf-8')) > MAX_BUNDLE:
            raise ValueError('Source review history exceeds the supported bundle size; split this source before adding more edits.')
        write_json(self.directory(source['id']) / 'source.json', source)
        return deepcopy(source)

    def _blob(self, source_id: str, data: bytes, suffix: str) -> str:
        relative = f'revisions/{digest(data)}{suffix}'
        path = self.directory(source_id) / relative
        if not path.exists():
            atomic_bytes(path, data)
        return relative

    @staticmethod
    def _revision(source, revision):
        if source['revision'] != revision:
            raise Conflict('Source changed. Reload before saving your edits.')

    @staticmethod
    def _units(extracted: list[dict], previous: list[dict], *, raw=False) -> list[dict]:
        by_key = {u.get('provenance_key', u['key']) if raw else u['key']: u for u in previous}
        by_hash: dict[str, list[dict]] = {}
        for old in previous:
            by_hash.setdefault(old.get('provenance_hash', old['input_hash']) if raw else old['input_hash'], []).append(old)
        units = []
        used = set()
        for item in extracted:
            hashed = digest(item['content'])
            unit = {**item, 'id': digest(item['key'])[:24], 'input_hash': hashed,
                    'provenance_hash': hashed, 'provenance_key': item['key']}
            old = by_key.get(item['key'])
            old_hash = old.get('provenance_hash', old['input_hash']) if old and raw else old['input_hash'] if old else None
            if old_hash != hashed:
                # Scalar JSON values are not identities: ratio=18 must not inherit temperature=18.
                relocatable = item['kind'] != 'json' or item['content'].lstrip().startswith(('{', '['))
                matches = [u for u in by_hash.get(hashed, []) if u['id'] not in used and u['kind'] == item['kind']]
                if relocatable and len(matches) == 1:
                    old = matches[0]
                    old_hash = hashed
            if old and old['id'] not in used:
                if old_hash == hashed and old['kind'] == item['kind']:
                    used.add(old['id'])
                    if raw:
                        unit['content'] = old['content']
                        unit['input_hash'] = old['input_hash']
                    unit['provenance_hash'] = old.get('provenance_hash', old['input_hash'])
                    unit['provenance_key'] = item['key'] if raw else old.get('provenance_key', old['key'])
                    for field in ('label', 'previous_label'):
                        if old.get(field):
                            unit[field] = deepcopy(old[field])
                elif old.get('label') or old.get('previous_label'):
                    unit['previous_label'] = deepcopy(old.get('label') or old['previous_label'])
            units.append(unit)
        if len({u['id'] for u in units}) != len(units):
            raise ValueError('Source contains duplicate unit keys.')
        return units

    @staticmethod
    def _edit_file(path, units, index, content):
        """An edit can change locators or split one unit; map unaffected spans by order."""
        from app.knowledge.formats import extract_file, replace_unit
        old = units[index]
        replace_unit(path, old['key'], content)
        extracted = extract_file(path)
        end = len(extracted) - (len(units) - index - 1)
        if end <= index:
            raise ValueError('An edit must retain readable content.')
        mapped = []
        for position, item in enumerate(extracted):
            target = index <= position < end
            prior = old if target else units[position if position < index else position - end + index + 1]
            if not target and item['content'] != prior['content']:
                raise ValueError('The edit unexpectedly changed a neighboring source unit.')
            unit = {**deepcopy(prior), **item, 'id': digest(item['key'])[:24], 'input_hash': digest(item['content']),
                    'provenance_hash': prior.get('provenance_hash', prior['input_hash']),
                    'provenance_key': prior.get('provenance_key', prior['key'])}
            if target:
                unit.pop('label', None)
                unit.pop('previous_label', None)
            mapped.append(unit)
        return mapped, range(index, end)

    def _corrected_upload(self, source, path, extracted, suffix):
        """Reapply reviewed overlays only when their original input is unchanged."""
        previous = source['units']
        units = self._units(extracted, previous)
        corrections = source.get('corrections', []) if Path(source.get('filename', '')).suffix.lower() == suffix else []
        applicable = []
        input_counts = {}
        for item in extracted:
            hashed = digest(item['content'])
            input_counts[hashed] = input_counts.get(hashed, 0) + 1
        for index, item in enumerate(extracted):
            hashed = digest(item['content'])
            matches = [c for c in corrections if c['provenance_key'] == item['key'] and c['provenance_hash'] == hashed]
            if not matches and input_counts[hashed] == 1 and (item['kind'] != 'json' or item['content'].lstrip().startswith(('{', '['))):
                matches = [c for c in corrections if c['provenance_hash'] == hashed]
            if len(matches) == 1:
                applicable.append((index, {**matches[0], 'provenance_key': item['key']}))
        if not applicable:
            return units, None, []
        fd, name = tempfile.mkstemp(suffix=suffix, dir=path.parent)
        os.close(fd)
        temporary = Path(name)
        try:
            temporary.write_bytes(path.read_bytes())
            for index, correction in reversed(applicable):
                units[index]['provenance_key'] = correction['provenance_key']
                units[index]['provenance_hash'] = correction['provenance_hash']
                units, _ = self._edit_file(temporary, units, index, correction['content'])
            # Restore each reviewed fragment independently after the overlay has split it.
            reconciled = self._units(units, previous)
            for unit, mapped in zip(reconciled, units):
                unit['provenance_hash'] = mapped['provenance_hash']
                unit['provenance_key'] = mapped['provenance_key']
            return reconciled, self._blob(source['id'], temporary.read_bytes(), suffix), [c for _, c in applicable]
        finally:
            temporary.unlink(missing_ok=True)

    def upload(self, filename: str, data: bytes, *, source_id=None, revision=None,
               origin_path=None, origin_key=None, legacy_document_ids=(), legacy_source_ids=()) -> dict:
        from app.knowledge.formats import extract_file
        if not data or len(data) > MAX_UPLOAD:
            raise ValueError('Upload an empty-free file no larger than 10 MiB.')
        filename = filename.replace('\\', '/').rsplit('/', 1)[-1][:200]
        suffix = Path(filename).suffix.lower()
        with locked_file(self.lock):
            if origin_path is not None:
                # Discovery identity is relative to the portable source root, never
                # to this server's absolute path or a mutable content hash.
                origin_key = origin_key or origin_path
                for relative in (origin_path, origin_key):
                    if not relative or any(p in {'', '.', '..'} for p in relative.split('/')) or '\\' in relative or ':' in relative:
                        raise ValueError('Invalid source origin.')
                source_id = 'disk-' + digest(origin_key)[:24]
                if (self.directory(source_id) / 'source.json').exists():
                    source = self.get(source_id)
                    if source.get('discovered_hash') == digest(data) and source.get('origin_path') == origin_path:
                        return source
                else:
                    source = dict(version=1, id=source_id, kind='file', revision=0, enabled=True,
                                  title=filename, units=[], annotation_history=[])
                source.update(origin_path=origin_path, origin_key=origin_key, discovered_hash=digest(data),
                    legacy_document_ids=sorted(set(source.get('legacy_document_ids', [])) | set(legacy_document_ids)),
                    legacy_source_ids=sorted(set(source.get('legacy_source_ids', [])) | set(legacy_source_ids)))
            elif source_id:
                source = self.get(source_id)
                self._revision(source, revision)
                if source['kind'] != 'file':
                    raise ValueError('Only uploaded sources can be replaced with a file.')
            else:
                source_id = 'file-' + digest(filename.encode() + b'\0' + data)[:24]
                if (self.directory(source_id) / 'source.json').exists():
                    return self.get(source_id)
                source = dict(version=1, id=source_id, kind='file', revision=0, enabled=True,
                              title=filename, units=[], annotation_history=[])
            relative = self._blob(source_id, data, suffix)
            extracted = extract_file(self.directory(source_id) / relative)
            if not extracted:
                raise ValueError('No readable content. Scanned documents need OCR before upload.')
            binary = suffix in {'.pdf', '.docx', '.xlsx', '.xls'}
            if binary:
                source['units'] = self._units(extracted, source['units'], raw=True)
                corrected = None
                source['corrections'] = []
            else:
                source['units'], corrected, source['corrections'] = self._corrected_upload(
                    source, self.directory(source_id) / relative, extracted, suffix)
            source.update(filename=filename, original_path=relative, canonical_path=relative,
                          revision=source['revision'] + 1, input_hash=digest(data))
            # Binary attachments remain unchanged; their editable text is portable too.
            if binary:
                source['canonical_path'] = self._blob(source_id, self._markdown(source['units']), '.md')
                source['canonical_units'] = True
            else:
                source['canonical_units'] = False
                if corrected:
                    source['canonical_path'] = corrected
            return self._commit(source)

    @staticmethod
    def _markdown(units):
        return '\n\n'.join(f"<!-- unit:{u['id']} -->\n{u['content']}" for u in units).encode('utf-8')

    def youtube(self, url: str, title: str = '') -> dict:
        from app.knowledge.acquisition import normalize_youtube_url
        video_id, url = normalize_youtube_url(url)
        source_id = 'yt-' + video_id
        with locked_file(self.lock):
            for source in self.all():
                if source['kind'] == 'youtube' and source['url'] == url:
                    return source
            base_id = source_id
            alias = 1
            while (self.directory(source_id) / 'source.json').exists():
                source_id = f'{base_id}-{alias}'
                alias += 1
            return self._commit(dict(version=1, id=source_id, kind='youtube', url=url,
                title=title.strip()[:200] or video_id, revision=1, enabled=True, units=[],
                annotation_history=[], canonical_units=True, acquisition_version=1,
                legacy_source_ids=['youtube:' + video_id]))

    def update(self, source_id: str, revision: int, *, title=None, enabled=None, url=None):
        with locked_file(self.lock):
            source = self.get(source_id)
            self._revision(source, revision)
            if title is not None:
                source['title'] = title.strip()[:200] or source['title']
            if enabled is not None:
                source['enabled'] = enabled
            if url is not None:
                from app.knowledge.acquisition import normalize_youtube_url
                if source['kind'] != 'youtube':
                    raise ValueError('Only YouTube sources have an editable URL.')
                video_id, normalized = normalize_youtube_url(url)
                if normalized != source['url']:
                    if any(other['id'] != source_id and other['kind'] == 'youtube' and other['url'] == normalized for other in self.all()):
                        raise ValueError('That YouTube video already exists as another source.')
                    old_video, _ = normalize_youtube_url(source['url'])
                    source['legacy_source_ids'] = sorted(set(source.get('legacy_source_ids', []) + ['youtube:' + old_video, 'youtube:' + video_id]))
                    source['url'] = normalized
                    source['units'] = []
                    source['corrections'] = []
                    source.pop('canonical_path', None)
                    source['acquisition_version'] += 1
            source['revision'] += 1
            return self._commit(source)

    def extracted(self, source_id: str, revision: int, units: list[dict]):
        with locked_file(self.lock):
            source = self.get(source_id)
            self._revision(source, revision)
            if not units:
                raise ValueError('Extraction returned no usable content.')
            source['units'] = self._units(units, source['units'], raw=True)
            source['canonical_path'] = self._blob(source_id, self._markdown(source['units']), '.md')
            source['extracted_version'] = source.get('acquisition_version', 1)
            return self._commit(source)

    def label(self, source_id, unit_id, revision, content, topics, status, note):
        if status not in {'pending', 'approved', 'rejected'} or not set(topics) <= {'brewing', 'tweaking'}:
            raise ValueError('Invalid review status or topics.')
        if status == 'approved' and not topics:
            raise ValueError('Choose at least one topic before approving.')
        if not content.strip() or len(content) > 2_000_000 or len(note) > 4000:
            raise ValueError('Content or note is empty or too large.')
        with locked_file(self.lock):
            source = self.get(source_id)
            self._revision(source, revision)
            unit = next((u for u in source['units'] if u['id'] == unit_id), None)
            if unit is None:
                raise FileNotFoundError('Knowledge unit not found.')
            index = source['units'].index(unit)
            affected = range(index, index + 1)
            unit.setdefault('provenance_hash', unit['input_hash'])
            unit.setdefault('provenance_key', unit['key'])
            if content != unit['content']:
                if source.get('canonical_units'):
                    unit['content'] = content
                    relative = self._blob(source_id, self._markdown(source['units']), '.md')
                else:
                    canonical = self.directory(source_id) / source['canonical_path']
                    # Work on a temporary copy. Invalid edits cannot change a committed revision.
                    fd, name = tempfile.mkstemp(suffix=canonical.suffix, dir=self.directory(source_id))
                    os.close(fd)
                    temporary = Path(name)
                    try:
                        temporary.write_bytes(canonical.read_bytes())
                        source['units'], affected = self._edit_file(temporary, source['units'], index, content)
                        relative = self._blob(source_id, temporary.read_bytes(), canonical.suffix)
                    finally:
                        temporary.unlink(missing_ok=True)
                source['canonical_path'] = relative
            for position in affected:
                current = source['units'][position]
                current['input_hash'] = digest(current['content'])
                label = dict(status=status, topics=sorted(set(topics)), note=note,
                             input_hash=current['input_hash'], reviewed_at=time(), content=current['content'])
                current['label'] = label
                current.pop('previous_label', None)
                source['annotation_history'].append({'unit_id': current['id'], **deepcopy(label)})
            if not source.get('canonical_units'):
                origin = (unit['provenance_key'], unit['provenance_hash'])
                group = [u for u in source['units'] if (u.get('provenance_key'), u.get('provenance_hash')) == origin]
                if Path(source['canonical_path']).suffix == '.json' and origin[0] == '':
                    replacement = (self.directory(source_id) / source['canonical_path']).read_text(encoding='utf-8')
                else:
                    replacement = '\n\n'.join(u['content'] for u in group)
                corrections = [c for c in source.get('corrections', []) if (c['provenance_key'], c['provenance_hash']) != origin]
                corrections.append(dict(provenance_key=origin[0], provenance_hash=origin[1], content=replacement))
                source['corrections'] = corrections
            source['revision'] += 1
            return self._commit(source)

    def remove_all_notes(self, source_id, revision):
        """Remove a source's notes from use while retaining their content for recovery."""
        with locked_file(self.lock):
            source = self.get(source_id)
            self._revision(source, revision)
            if not source['units']:
                raise ValueError('This source has no notes to remove.')
            reviewed_at = time()
            source.setdefault('annotation_history', [])
            for unit in source['units']:
                unit.setdefault('provenance_hash', unit['input_hash'])
                unit.setdefault('provenance_key', unit['key'])
                label = dict(status='rejected', topics=[], note='Removed from the knowledge library.',
                             input_hash=unit['input_hash'], reviewed_at=reviewed_at,
                             content=unit['content'])
                unit['label'] = label
                unit.pop('previous_label', None)
                source['annotation_history'].append({'unit_id': unit['id'], **deepcopy(label)})
            source['revision'] += 1
            return self._commit(source)

    def reprocess(self, source_id, revision):
        with locked_file(self.lock):
            source = self.get(source_id)
            self._revision(source, revision)
            source['revision'] += 1
            source['processing_generation'] = source.get('processing_generation', 0) + 1
            if source['kind'] == 'youtube':
                source['acquisition_version'] = source.get('acquisition_version', 1) + 1
            return self._commit(source)
