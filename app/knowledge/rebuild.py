"""Build a separate generation, then atomically swap it into service."""
import json
import time
import uuid

from meilisearch.errors import MeilisearchApiError

from app.ingest.sources import load_source_documents
from app.knowledge.config import get_config
from app.knowledge import indexing
from app.knowledge.processing import PIPELINE_VERSION
from app.knowledge.store import Conflict, digest, read_bundle
from app.runtime_config import apply_runtime_settings, read_state
from app.schemas import SearchDocument
from app.search.indexer import _embedder
from app.state_files import locked_file, write_json


def request_rebuild(base, reprocess=False):
    with locked_file(base.state_dir / 'knowledge-rebuild.lock'):
        path = base.state_dir / 'knowledge-rebuild.json'
        previous = read_bundle(path, {})
        if previous.get('status') not in {None, 'complete', 'failed', 'aborted'}:
            return previous
        # An ambiguous swap must be reconciled, never replaced by a new request.
        if previous.get('phase') == 'swap_submitting' and previous.get('status') != 'complete':
            return previous
        generation = uuid.uuid4().hex
        state = dict(id=generation, status='queued', error='', requested_at=time.time(),
                     reprocess=bool(reprocess), phase='preparing', tasks={})
        write_json(path, state)
        return state


def _hash(value):
    return digest(json.dumps(value, sort_keys=True))


def _inputs(worker):
    settings = apply_runtime_settings(worker.base)
    sources = worker.store.all()
    config = get_config(worker.base)
    batches = load_source_documents(worker.store.root, include_managed=False)
    snapshot = dict(sources=_hash(sources), config=_hash([PIPELINE_VERSION, config]),
                    embedding=_hash([settings.meili_url, settings.meili_index_uid, settings.embedding_name, _embedder(settings)]),
                    legacy=_hash({key: [d.as_meilisearch_document() for d in batch.documents] for key, batch in batches.items()}))
    return settings, sources, batches, snapshot


def _marker_visible(client, active, marker):
    try:
        document = client.index(active).get_document(marker)
        return indexing.value(document, 'document_id') == marker
    except MeilisearchApiError as exc:
        if exc.code in {'document_not_found', 'index_not_found'}:
            return False
        raise


def run_rebuild(worker):
    path = worker.base.state_dir / 'knowledge-rebuild.json'
    # Serializes requests with worker progress; source and index locks are only
    # held for publication, so staging does not prevent source review/editing.
    with locked_file(worker.base.state_dir / 'knowledge-rebuild.lock'):
        state = read_bundle(path, {})
        if not state or state.get('status') in {'complete', 'failed', 'aborted'}:
            return
        def save():
            state['updated_at'] = time.time()
            write_json(path, state)
        try:
            _run(worker, state, save)
        except indexing.IndexDeferred as exc:
            state.update(status='waiting', error=str(exc) or 'Waiting for the active embedding update.')
            save()
        except Conflict as exc:
            state.update(status='aborted', error=str(exc))
            save()
        except Exception as exc:
            # Preserve uncertain swap state for marker reconciliation next scan.
            if state.get('tasks', {}).get('swap', {}).get('status') in {'failed', 'canceled'}:
                state['phase'] = 'swap_failed'
            status = 'reconciling' if state.get('phase') == 'swap_submitting' else 'failed'
            state.update(status=status, error=f'{type(exc).__name__}: rebuild failed; active index was not cleared. Inspect tasks before retrying.')
            save()


def _run(worker, state, save):
    from app.knowledge.worker import documents_for
    base = worker.base
    marker = 'knowledge-generation-' + state['id']
    # Reconciliation comes before source validation: a completed swap must not
    # be repeated, even when a source changed after the process died.
    if state.get('phase') == 'swap_submitting':
        with locked_file(worker.store.lock), locked_file(base.state_dir / 'knowledge-index.lock'):
            client = indexing.client_for(apply_runtime_settings(base))
            if _marker_visible(client, state['active'], marker):
                state.update(status='complete', phase='complete', error='')
                save()
                return
            checkpoint = state['tasks'].get('swap', {})
            if 'uid' not in checkpoint:
                state.update(status='reconciling', error='Swap outcome unknown. Check Meilisearch swap tasks; do not resubmit this generation.')
                save()
                return
            indexing.task(client, state['tasks'], 'swap', lambda: None, save)
            if not _marker_visible(client, state['active'], marker):
                raise RuntimeError('Completed swap generation marker is missing.')
            state.update(status='complete', phase='complete', error='')
            save()
            return

    if state.get('reprocess') and not state.get('reprocessed'):
        if 'reprocess_targets' not in state:
            state['reprocess_targets'] = {s['id']: s['revision'] for s in worker.store.all() if s['enabled']}
            state['reprocess_done'] = []
            save()
        for sid, revision in state['reprocess_targets'].items():
            if sid in state['reprocess_done']:
                continue
            source = worker.store.get(sid)
            if source['revision'] == revision:
                worker.store.reprocess(sid, revision)
            elif source['revision'] != revision + 1:
                raise Conflict('A source changed during reprocessing. Request a new rebuild.')
            worker.retry(sid)
            state['reprocess_done'].append(sid)
            save()
        state.update(reprocessed=True, status='waiting', error='Waiting for reprocessed source jobs.')
        save()
        return

    with locked_file(base.state_dir / 'knowledge-index.lock'):
        if read_state(base).pending is not None:
            raise indexing.IndexDeferred()
        settings, sources, batches, snapshot = _inputs(worker)
    if state.get('snapshot') and state['snapshot'] != snapshot:
        raise Conflict('Sources or configuration changed during rebuild. Request a new rebuild.')
    for source in sources:
        if not source['enabled']:
            continue
        job = worker.job(source['id'])
        if job.get('status') != 'complete' or job.get('revision') != source['revision'] or job.get('config_hash') != snapshot['config']:
            state.update(status='waiting', error='Waiting for all enabled source jobs to complete.')
            save()
            return
    if not state.get('snapshot'):
        state.update(snapshot=snapshot, active=settings.meili_index_uid,
                     staging=settings.meili_index_uid + '-rebuild-' + state['id'], status='running')
        save()
    payloads = {f'legacy:{key}': batch.documents for key, batch in batches.items()}
    payloads.update({f"managed:{s['id']}": documents_for(s, worker.job(s['id']).get('results', {})) for s in sources if s['enabled']})
    payloads['generation'] = [SearchDocument(document_id=marker, document_type='quality_note',
        title='Index generation', content=state['id'], assistant_eligible=False, source_id='knowledge-generation')]
    with locked_file(base.state_dir / 'knowledge-index.lock'):
        if read_state(base).pending is not None:
            raise indexing.IndexDeferred()
        if _inputs(worker)[3] != snapshot:
            raise Conflict('Sources or configuration changed during rebuild. Request a new rebuild.')
        client = indexing.client_for(settings)
        staging = settings.model_copy(update={'meili_index_uid': state['staging']})
        index = indexing.prepare_index(client, staging, state['tasks'].setdefault('setup', {}), save)
        for key, documents in payloads.items():
            for offset in range(0, len(documents), 500):
                payload = [d.as_meilisearch_document() for d in documents[offset:offset + 500]]
                indexing.task(client, state['tasks'], f'{key}:{offset}', lambda payload=payload: index.add_documents(payload, primary_key='document_id'), save)
    with locked_file(worker.store.lock), locked_file(base.state_dir / 'knowledge-index.lock'):
        if read_state(base).pending is not None:
            raise indexing.IndexDeferred()
        if _inputs(worker)[3] != snapshot:
            raise Conflict('Sources or configuration changed during rebuild. Request a new rebuild.')
        indexing.ensure_created(client, state['active'], state['tasks'].setdefault('active_setup', {}), save)
        state.update(phase='swap_submitting', status='running')
        save()
        indexing.task(client, state['tasks'], 'swap', lambda: client.swap_indexes([{'indexes': [state['active'], state['staging']]}]), save)
        state.update(status='complete', phase='complete', error='')
        save()
