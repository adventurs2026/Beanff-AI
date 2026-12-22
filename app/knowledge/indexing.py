"""Durable Meilisearch tasks and source-scoped, idempotent publication."""
import json
import hashlib

from meilisearch.errors import MeilisearchApiError, MeilisearchTimeoutError

from app.runtime_config import apply_runtime_settings, read_state
from app.search.client import get_client
from app.search.indexer import FILTERABLE_ATTRIBUTES, SEARCHABLE_ATTRIBUTES, DISPLAYED_ATTRIBUTES, _embedder
from app.state_files import locked_file


class IndexDeferred(RuntimeError):
    """A task or embedding migration is pending; retry without failure backoff."""


def client_for(settings):
    client = get_client(settings)
    # SDK Index and TaskHandler share this Config object.
    client.config.timeout = 20
    return client


def value(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def index_identity(client, settings):
    """Creation metadata follows the underlying index across atomic swaps."""
    try:
        index = client.get_index(settings.meili_index_uid)
    except MeilisearchApiError as exc:
        if exc.code == 'index_not_found':
            return 'missing'
        raise
    created = value(index, 'created_at', value(index, 'createdAt'))
    if created is None:
        raise RuntimeError('Meilisearch index creation metadata is unavailable.')
    created = created.isoformat() if hasattr(created, 'isoformat') else str(created)
    return hashlib.sha256(json.dumps([settings.meili_url.rstrip('/'), settings.meili_index_uid, created]).encode()).hexdigest()


def task(client, checkpoints, key, submit, save):
    """Save the remote identity before waiting; never forget an async failure."""
    checkpoint = checkpoints.setdefault(key, {})
    if checkpoint.get('complete'):
        return
    if 'uid' not in checkpoint:
        result = submit()
        uid = value(result, 'task_uid', value(result, 'taskUid'))
        if uid is None:
            raise RuntimeError('Meilisearch did not return a task ID.')
        checkpoint['uid'] = uid
        save()
    try:
        result = client.wait_for_task(checkpoint['uid'], timeout_in_ms=30_000)
    except MeilisearchTimeoutError as exc:
        raise IndexDeferred(f"Waiting for Meilisearch task {checkpoint['uid']}.") from exc
    status = value(result, 'status')
    if status != 'succeeded':
        checkpoint['status'] = status
        save()
        if status in {'enqueued', 'processing'}:
            raise IndexDeferred(f"Waiting for Meilisearch task {checkpoint['uid']}.")
        # Remote errors may contain embedding request URLs and credentials.
        raise RuntimeError(f"Meilisearch task {checkpoint['uid']} {status}; inspect the task and retry.")
    checkpoint.update(complete=True, status='succeeded')
    save()


def ensure_created(client, uid, checkpoints, save):
    if 'create' in checkpoints:
        task(client, checkpoints, 'create', lambda: client.create_index(uid, {'primaryKey': 'document_id'}), save)
    else:
        try:
            client.get_index(uid)
        except MeilisearchApiError as exc:
            if exc.code != 'index_not_found':
                raise
            task(client, checkpoints, 'create', lambda: client.create_index(uid, {'primaryKey': 'document_id'}), save)
    return client.index(uid)


def prepare_index(client, settings, checkpoints, save):
    index = ensure_created(client, settings.meili_index_uid, checkpoints, save)
    payload = dict(filterableAttributes=FILTERABLE_ATTRIBUTES,
                   searchableAttributes=SEARCHABLE_ATTRIBUTES,
                   displayedAttributes=DISPLAYED_ATTRIBUTES,
                   localizedAttributes=[{'attributePatterns': ['title', 'content'], 'locales': ['eng', 'zho']}])
    embedder = _embedder(settings)
    # Meilisearch merges embedder entries by name. Keep retired names for
    # in-flight searches; a fresh keyword staging index simply has no entries.
    if embedder:
        payload['embedders'] = {settings.embedding_name: embedder}
    task(client, checkpoints, 'settings', lambda: index.update_settings(payload), save)
    return index


class IndexSink:
    def __init__(self, settings):
        self.base = settings

    def identity(self):
        """Return a stable generation token, or 'missing'; outages raise."""
        with locked_file(self.base.state_dir / 'knowledge-index.lock'):
            settings = apply_runtime_settings(self.base)
            return index_identity(client_for(settings), settings)

    def is_current(self, source, job):
        """Audit document count and a revision sample; transport failures raise."""
        expected = job.get('expected_document_count')
        if expected is None:
            return False
        with locked_file(self.base.state_dir / 'knowledge-index.lock'):
            settings = apply_runtime_settings(self.base)
            index = client_for(settings).index(settings.meili_index_uid)
            try:
                result = index.get_documents({'filter': 'source_id = ' + json.dumps(source['id']),
                    'fields': ['document_id', 'metadata'], 'offset': 0, 'limit': 1})
            except MeilisearchApiError as exc:
                if exc.code == 'index_not_found':
                    return False
                raise
            total = value(result, 'total')
            if total is None:
                raise RuntimeError('Meilisearch source document count is unavailable.')
            if total != expected:
                return False
            try:
                for legacy in source.get('legacy_source_ids', []):
                    retired = index.get_documents({'filter': 'source_id = ' + json.dumps(legacy),
                                                  'fields': ['document_id'], 'offset': 0, 'limit': 1})
                    if value(retired, 'total', 0):
                        return False
                legacy_ids = source.get('legacy_document_ids', [])
                for offset in range(0, len(legacy_ids), 500):
                    retired = index.get_documents({'filter': 'document_id IN ' + json.dumps(legacy_ids[offset:offset + 500]),
                                                  'fields': ['document_id'], 'offset': 0, 'limit': 1})
                    if value(retired, 'total', 0):
                        return False
            except MeilisearchApiError as exc:
                if exc.code == 'index_not_found':
                    return False
                raise
            if not source['enabled']:
                return total == 0
            rows = value(result, 'results', [])
            return total == 0 or bool(rows and value(rows[0], 'metadata', {}).get('source_revision') == source['revision'])

    def publish(self, source, documents, job, save):
        with locked_file(self.base.state_dir / 'knowledge-index.lock'):
            if read_state(self.base).pending is not None:
                raise IndexDeferred('Waiting for the active embedding update.')
            settings = apply_runtime_settings(self.base)
            client = client_for(settings)
            current_identity = index_identity(client, settings)
            previous_identity = job.get('index_identity')
            if previous_identity not in {None, 'missing', current_identity}:
                # Old task IDs refer to the old generation (or a lost server).
                job.pop('index_tasks', None)
                job.pop('stale_ids', None)
            job['index_identity'] = current_identity
            checkpoints = job.setdefault('index_tasks', {})
            save()
            ensure_created(client, settings.meili_index_uid, checkpoints, save)
            job['index_identity'] = index_identity(client, settings)
            job['expected_document_count'] = len(documents)
            save()
            index = prepare_index(client, settings, checkpoints, save)
            payload = [document.as_meilisearch_document() for document in documents]
            if payload:
                task(client, checkpoints, 'upsert', lambda: index.add_documents(payload, primary_key='document_id'), save)
            # Browse documents instead of search: search's maxTotalHits truncates
            # source cleanup on migrated installations with many old chunks.
            if 'stale_ids' not in job:
                keep = {d['document_id'] for d in payload}
                # Old Markdown/ledger documents may have no source_id at all.
                # Their recorded IDs must retire alongside source aliases so a
                # rejected managed copy cannot leave approved legacy evidence.
                stale = [key for key in source.get('legacy_document_ids', []) if key not in keep]
                for source_id in [source['id'], *source.get('legacy_source_ids', [])]:
                    offset = 0
                    while True:
                        result = index.get_documents({'filter': 'source_id = ' + json.dumps(source_id),
                                                      'fields': ['document_id'], 'offset': offset, 'limit': 500})
                        rows = value(result, 'results', [])
                        stale.extend(value(row, 'document_id') for row in rows if value(row, 'document_id') not in keep)
                        offset += len(rows)
                        if len(rows) < 500:
                            break
                job['stale_ids'] = list(dict.fromkeys(stale))
                save()
            for offset in range(0, len(job['stale_ids']), 500):
                ids = job['stale_ids'][offset:offset + 500]
                task(client, checkpoints, f'delete:{offset}', lambda ids=ids: index.delete_documents(ids), save)
