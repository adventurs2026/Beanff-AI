"""One restartable worker; committed chunks are portable, jobs are deployment-local."""

import argparse
import json
import logging
from pathlib import Path
import time

from app.knowledge.config import get_config
from app.knowledge.failures import failure_message, is_transient, retry_after_deadline
from app.knowledge.processing import PIPELINE_VERSION, chunks, process_unit
from app.knowledge.store import Store, Conflict, digest, read_bundle
from app.schemas import SearchDocument
from app.settings import get_base_settings
from app.state_files import locked_file, write_json


def documents_for(source, results):
    if not source['enabled']:
        return []
    documents = []
    for unit in source['units']:
        result = results[unit['id']]
        content = result['content']
        if unit['kind'] == 'json':
            content = f"JSON {unit['key']}\n{content}"
        for number, part in enumerate(chunks(content)):
            documents.append(SearchDocument(
                document_id=f"managed-{source['id']}-{unit['id']}-{number}",
                document_type='handbook_section', title=f"{source['title']} · {unit['key']}",
                content=part, source_id=source['id'], source_url=source.get('url'),
                language='zh' if any('\u3400' <= c <= '\u9fff' for c in part) else 'en',
                assistant_eligible=result['status'] == 'approved',
                knowledge_topics=result['topics'], review_status=result['status'],
                metadata={'unit_id': unit['id'], 'locator': unit['key'], 'source_revision': source['revision'],
                          'human_reviewed': bool(unit.get('label')), 'reason': result.get('reason', '')}))
    return documents


class Worker:
    def __init__(self, settings, store=None, sink=None, processor=None):
        self.base = settings
        self.store = store or Store(settings.knowledge_source_dir)
        if sink is None:
            from app.knowledge.indexing import IndexSink
            sink = IndexSink(settings)
        self.sink = sink
        self.processor = processor or process_unit
        self.jobs = settings.state_dir / 'knowledge-jobs'
        self.scan_errors = []
        self.last_audit = 0
        self.seen_sources = set()

    def job(self, source_id):
        self.store.directory(source_id)
        return read_bundle(self.jobs / f'{source_id}.json', {})

    def save(self, source_id, job):
        job['updated_at'] = time.time()
        write_json(self.jobs / f'{source_id}.json', job)
        self.heartbeat(source_id=source_id, stage=job.get('stage'))

    def heartbeat(self, **values):
        if self.scan_errors:
            values['error'] = '; '.join(self.scan_errors[:10])
        write_json(self.base.state_dir / 'knowledge-worker.json', {'heartbeat': time.time(), **values})

    def retry(self, source_id):
        # A separate request marker avoids overwriting an active worker checkpoint.
        self.store.get(source_id)
        write_json(self.jobs / f'{source_id}.retry.json', {'requested_at': time.time()})

    def _process(self, source, config, job):
        sid = source['id']
        if source['enabled'] and source['kind'] == 'youtube' and (
            not source['units'] or source.get('extracted_version') != source.get('acquisition_version')):
            from app.knowledge.acquisition import acquire_youtube
            job.update(status='running', stage='extracting')
            self.save(sid, job)
            directory = self.store.directory(sid) / 'acquired' / (str(source.get('acquisition_version', 1)) + '-' + digest(json.dumps(config.get('languages')))[:12])
            units = acquire_youtube(source['url'], directory, config, self.base)
            source = self.store.extracted(sid, source['revision'], units)
        job.update(status='running', stage='processing', total=len(source['units']), completed=0)
        self.save(sid, job)
        results = {}
        for unit in source['units'] if source['enabled'] else []:
            label = unit.get('label')
            if label and label['input_hash'] == unit['input_hash']:
                result = dict(content=unit['content'], topics=label['topics'], status=label['status'], reason=label['note'])
            else:
                outputs = []
                pieces = chunks(unit['content']) if unit['kind'] == 'text' else [unit['content']]
                for number, content in enumerate(pieces):
                    cache_key = digest(json.dumps([PIPELINE_VERSION, source.get('processing_generation', 0), config, unit['kind'], unit['key'], content], sort_keys=True))
                    path = self.store.directory(sid) / 'processed' / f'{cache_key}.json'
                    output = read_bundle(path)
                    if output is None:
                        output = self.processor({**unit, 'content': content}, config, self.base)
                        write_json(path, output)
                    outputs.append(output)
                    job['chunk'] = number + 1
                    self.save(sid, job)
                statuses = {o['status'] for o in outputs}
                status = ('pending' if 'pending' in statuses else
                          'rejected' if statuses == {'rejected'} else 'approved')
                result = dict(content='\n'.join(o['content'] for o in outputs if o['status'] != 'rejected'),
                    topics=sorted({t for o in outputs if o['status'] == 'approved' for t in o['topics']}),
                    status=status,
                    reason='; '.join(dict.fromkeys(o.get('reason', '') for o in outputs)))
                if unit.get('previous_label'):
                    result.update(status='pending', reason='Previously reviewed source changed; human review is required. ' + result['reason'])
            results[unit['id']] = result
            job['completed'] += 1
            job['results'] = results
            self.save(sid, job)
        documents = documents_for(source, results)
        # Source mutation cannot race index publication. Network calls are bounded.
        with locked_file(self.store.lock):
            if self.store.get(sid)['revision'] != source['revision']:
                raise Conflict('Source changed during processing; restarting the changed source.')
            job.update(stage='indexing', results=results)
            write_json(self.store.directory(sid) / 'prepared.json', {'revision': source['revision'], 'results': results})
            self.save(sid, job)
            self.sink.publish(source, documents, job, lambda: self.save(sid, job))
            job.update(status='complete', stage='complete', error='', attempts=0,
                       next_retry_at=0, retry_after_at=0, retryable=False)
            self.save(sid, job)

    def _sync_links(self):
        path = self.store.root / 'youtube' / 'links.jsonl'
        if path.exists():
            if path.stat().st_size > 10 * 1024 * 1024:
                raise ValueError('URL backlog exceeds 10 MiB.')
            for number, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                    from app.knowledge.acquisition import normalize_youtube_url
                    video_id, url = normalize_youtube_url(item['url'])
                    catalog_key = item.get('source_id')
                    existing = next((s for s in self.store.all() if catalog_key and s.get('catalog_key') == catalog_key), None)
                    if existing and existing.get('url') != url:
                        source = self.store.update(existing['id'], existing['revision'], url=url)
                    else:
                        source = self.store.youtube(url, item.get('title', ''))
                    if catalog_key and not source.get('catalog_key'):
                        with locked_file(self.store.lock):
                            source = self.store.get(source['id'])
                            source['catalog_key'] = catalog_key
                            self.store._commit(source)
                    retained = self.store.root / 'youtube' / video_id / 'source.md'
                    if not source['units'] and retained.is_file():
                        from app.knowledge.formats import extract_file
                        self.store.extracted(source['id'], source['revision'], extract_file(retained))
                except Exception as exc:
                    self.scan_errors.append(f'links.jsonl line {number}: {type(exc).__name__}; fix or remove this entry.')

    def run_once(self):
        with locked_file(self.base.state_dir / 'knowledge-worker.lock'):
            self.scan_errors = []
            self.heartbeat()
            from app.knowledge.discovery import discover_files
            self.scan_errors.extend(discover_files(self.store, self.base.state_dir))
            try:
                self._sync_links()
            except Exception as exc:
                self.scan_errors.append(f'YouTube backlog: {type(exc).__name__}; check links.jsonl.')
            config = get_config(self.base)
            fingerprint = digest(json.dumps([PIPELINE_VERSION, config], sort_keys=True))
            audit = time.time() - self.last_audit >= 60 and hasattr(self.sink, 'is_current')
            for source in self.store.all():
                sid = source['id']
                job = self.job(sid)
                if job.get('revision') != source['revision'] or job.get('config_hash') != fingerprint:
                    job = dict(revision=source['revision'], config_hash=fingerprint, status='queued', attempts=0)
                if sid not in self.seen_sources:
                    # Recover once per process, including legacy exhausted jobs.
                    # Completed chunks and active remote task IDs remain reusable.
                    if job.get('status') == 'failed':
                        job.update(status='queued', attempts=0, next_retry_at=job.get('retry_after_at', 0))
                        job['index_tasks'] = {key: value for key, value in job.get('index_tasks', {}).items()
                                              if value.get('status') not in {'failed', 'canceled'}}
                        self.save(sid, job)
                    self.seen_sources.add(sid)
                retry_path = self.jobs / f'{sid}.retry.json'
                if retry_path.exists():
                    job.update(status='queued', attempts=0, next_retry_at=job.get('retry_after_at', 0))
                    job['index_tasks'] = {key: value for key, value in job.get('index_tasks', {}).items()
                                          if not value.get('complete') and value.get('status') not in {'failed', 'canceled'}}
                    job.pop('stale_ids', None)
                    self.save(sid, job)
                    retry_path.unlink(missing_ok=True)
                if job.get('status') == 'complete':
                    if not audit:
                        continue
                    try:
                        current = self.sink.is_current(source, job)
                    except Exception:
                        self.scan_errors.append('Index audit unavailable; existing completion checkpoints retained.')
                        continue
                    if current:
                        continue
                    job.update(status='queued', index_tasks={})
                    job.pop('stale_ids', None)
                if (job.get('attempts', 0) >= 5 and not job.get('retryable')) or job.get('next_retry_at', 0) > time.time():
                    continue
                try:
                    self._process(source, config, job)
                except Exception as exc:
                    from app.knowledge.indexing import IndexDeferred
                    if isinstance(exc, Conflict):
                        current = self.store.get(sid)
                        if current['revision'] != source['revision']:
                            # An admin edit or file replacement superseded this
                            # snapshot. The next scan must use the new revision;
                            # saved chunks remain available by content hash.
                            job = dict(revision=current['revision'], config_hash=fingerprint,
                                       status='queued', stage='queued', attempts=0, error='', next_retry_at=0)
                            self.save(sid, job)
                            logging.getLogger(__name__).info('knowledge_source_updated source=%s revision=%s', sid, current['revision'])
                            continue
                    if isinstance(exc, IndexDeferred):
                        job.update(status='waiting', error='Waiting for the embedding update.', next_retry_at=time.time() + 5)
                        self.save(sid, job)
                        continue
                    attempts = job.get('attempts', 0) + 1
                    error = failure_message(exc)
                    now = time.time()
                    deadline = retry_after_deadline(exc, now) or 0
                    backoff = min(900, 15 * 2 ** min(attempts, 6))
                    job.update(status='failed', error=error, attempts=attempts,
                               retryable=is_transient(exc), retry_after_at=deadline,
                               next_retry_at=max(now + backoff, deadline))
                    self.save(sid, job)
                    logging.getLogger(__name__).warning('knowledge_failed source=%s stage=%s type=%s detail=%s', sid, job.get('stage'), type(exc).__name__, error)
            from app.knowledge.rebuild import run_rebuild
            run_rebuild(self)
            if audit:
                self.last_audit = time.time()
            self.heartbeat()


def main():
    parser = argparse.ArgumentParser(description='Resume BeanFF knowledge acquisition and indexing')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    base = get_base_settings()
    worker = Worker(base)
    while True:
        try:
            worker.run_once()
        except KeyboardInterrupt:
            return
        except Exception as exc:
            worker.heartbeat(error=f'{type(exc).__name__}: worker could not complete its scan.')
            logging.getLogger(__name__).exception('Knowledge scan failed')
            if args.once:
                raise
        if args.once:
            return
        time.sleep(max(1, base.knowledge_poll_seconds))


if __name__ == '__main__':
    main()
