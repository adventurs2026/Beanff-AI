"""Admin-only source management; no credentials or filesystem paths leave the API."""

from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from app.admin_access import require_admin
from app.knowledge.config import KnowledgeConfigUpdate, get_config, public_config, save_config
from app.knowledge.store import Store, Conflict, MAX_UPLOAD, read_bundle
from app.knowledge.worker import Worker
from app.routers.admin import protected_page
from app.settings import get_base_settings

router = APIRouter(tags=['knowledge-admin'])
api = APIRouter(prefix='/api/v1/admin/knowledge', dependencies=[Depends(require_admin)])


def operation(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except Conflict as exc:
        raise HTTPException(409, detail={'error': {'code': 'source_changed', 'message': str(exc)}}) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, detail={'error': {'code': 'source_not_found', 'message': 'Source or unit not found.'}}) from exc
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(422, detail={'error': {'code': 'invalid_source', 'message': str(exc)[:400]}}) from exc


def context():
    base = get_base_settings()
    return base, Store(base.knowledge_source_dir)


def job_for(base, source_id):
    return read_bundle(base.state_dir / 'knowledge-jobs' / f'{source_id}.json', {})


def public_source(source, base, *, detail=False):
    job = job_for(base, source['id'])
    current = job.get('revision') == source['revision']
    results = job.get('results', {}) if current else {}
    units = [{**u, **({'result': results[u['id']]} if u['id'] in results else {})} for u in source['units']]
    pending = sum((u.get('label') or u.get('result') or {}).get('status', 'pending') == 'pending' for u in units)
    info = {key: source[key] for key in ['id', 'title', 'kind', 'url', 'filename', 'revision', 'enabled', 'updated_at'] if key in source}
    origin = source.get('origin_path')
    if (isinstance(origin, str) and origin and not PurePosixPath(origin).is_absolute()
            and not PureWindowsPath(origin).anchor and '..' not in PureWindowsPath(origin).parts):
        info['origin_path'] = origin
    info.update(unit_count=len(units), pending_count=pending,
                job={key: job[key] for key in ['status', 'stage', 'completed', 'total', 'error', 'next_retry_at', 'updated_at', 'attempts'] if key in job} if current else {'status': 'queued', 'stage': 'queued'})
    if detail:
        info['units'] = units
    return info


def public_review_item(source, unit):
    decision = unit.get('label') or unit.get('result') or {}
    content = decision.get('content') or unit.get('content') or ''
    return {
        'source_id': source['id'],
        'source_title': source.get('title') or source.get('filename') or 'Untitled source',
        'source_path': source.get('origin_path') or '',
        'unit_id': unit['id'],
        'key': unit.get('key') or unit['id'],
        'kind': unit.get('kind') or 'text',
        'status': decision.get('status') or 'pending',
        'topics': decision.get('topics') or [],
        'preview': content[:240],
    }


class SourceCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    url: str = Field(max_length=2048)
    title: str = Field(default='', max_length=200)


class SourceUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    title: str | None = Field(default=None, max_length=200)
    enabled: bool | None = None
    url: str | None = Field(default=None, max_length=2048)


class LabelEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=2_000_000)
    topics: list[Literal['brewing', 'tweaking']] = Field(max_length=2)
    status: Literal['pending', 'approved', 'rejected']
    note: str = Field(default='', max_length=4000)


class SourceRemoval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)


class RetryRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    reprocess: bool = False


class RebuildRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reprocess: bool = False


@router.get('/admin/knowledge', include_in_schema=False)
def knowledge_page(request: Request):
    return protected_page(request, 'knowledge.html')


@router.get('/admin/knowledge/review', include_in_schema=False)
def knowledge_review_page(request: Request):
    return protected_page(request, 'knowledge_review.html')


@api.get('/sources')
def list_sources():
    base, store = context()
    rebuild = read_bundle(base.state_dir / 'knowledge-rebuild.json', {})
    return {'data': [public_source(source, base) for source in operation(store.all)],
            'worker': read_bundle(base.state_dir / 'knowledge-worker.json', {}),
            'rebuild': {key: rebuild[key] for key in ['id', 'status', 'stage', 'error', 'completed', 'total'] if key in rebuild}}


@api.get('/review-queue')
def review_queue():
    base, store = context()
    items = []
    for source in operation(store.all):
        detail = public_source(source, base, detail=True)
        items.extend(public_review_item(detail, unit) for unit in detail['units'])
    items.sort(key=lambda item: ((item['source_path'] or item['source_title']).casefold(), str(item['key']).casefold()))
    return {'data': items}


@api.post('/sources/upload')
def upload(file: UploadFile = File(...)):
    base, store = context()
    data = file.file.read(MAX_UPLOAD + 1)
    source = operation(store.upload, file.filename or 'source.txt', data)
    return public_source(source, base, detail=True)


@api.post('/sources')
def add_youtube(body: SourceCreate):
    base, store = context()
    return public_source(operation(store.youtube, body.url, body.title), base, detail=True)


@api.get('/sources/{source_id}')
def source_detail(source_id: str):
    base, store = context()
    return public_source(operation(store.get, source_id), base, detail=True)


@api.put('/sources/{source_id}')
def update_source(source_id: str, body: SourceUpdate):
    base, store = context()
    return public_source(operation(store.update, source_id, **body.model_dump(exclude_none=True)), base, detail=True)


@api.put('/sources/{source_id}/file')
def replace_source(source_id: str, revision: int = Form(...), file: UploadFile = File(...)):
    base, store = context()
    return public_source(operation(store.upload, file.filename or 'source.txt', file.file.read(MAX_UPLOAD + 1),
                                   source_id=source_id, revision=revision), base, detail=True)


@api.put('/sources/{source_id}/labels/{unit_id}')
def label_source(source_id: str, unit_id: str, body: LabelEdit):
    base, store = context()
    return public_source(operation(store.label, source_id, unit_id, **body.model_dump()), base, detail=True)


@api.post('/sources/{source_id}/remove-notes')
def remove_source_notes(source_id: str, body: SourceRemoval):
    base, store = context()
    return public_source(operation(store.remove_all_notes, source_id, body.revision), base, detail=True)


@api.post('/sources/{source_id}/retry')
def retry_source(source_id: str, body: RetryRequest):
    base, store = context()
    source = operation(store.get, source_id)
    operation(store._revision, source, body.revision)
    if body.reprocess:
        source = operation(store.reprocess, source_id, body.revision)
    operation(Worker(base, store).retry, source_id)
    return public_source(source, base, detail=True)


@api.get('/sources/{source_id}/download')
def download_source(source_id: str, original: bool = False):
    _, store = context()
    source = operation(store.get, source_id)
    relative = source.get('original_path') if original else source.get('canonical_path')
    if not relative:
        raise HTTPException(404, 'Source has not been extracted yet.')
    directory = store.directory(source_id).resolve()
    path = (directory / relative).resolve()
    if not path.is_relative_to(directory) or not path.is_file():
        raise HTTPException(404, 'Source file not found.')
    # Always attachment; uploaded HTML/code must never execute in the admin origin.
    return FileResponse(path, media_type='application/octet-stream', filename='source' + path.suffix,
                        headers={'Content-Security-Policy': "default-src 'none'; sandbox"})


@api.get('/config')
def read_config():
    return operation(public_config, get_base_settings())


@api.get('/models')
async def list_processing_models():
    from app.errors import LLMProviderError, api_error
    from app.knowledge.models import processing_models
    try:
        base = get_base_settings()
        return await processing_models(base, get_config(base))
    except LLMProviderError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@api.put('/config')
def update_config(body: KnowledgeConfigUpdate):
    return operation(save_config, get_base_settings(), body.model_dump())


@api.post('/connection')
async def processing_connection():
    from app.errors import LLMProviderError, api_error
    from app.knowledge.models import test_connection
    base = get_base_settings()
    try:
        return await test_connection(base, get_config(base))
    except LLMProviderError as exc:
        return api_error(exc.code, exc.message, exc.status_code)


@api.post('/rebuild')
def rebuild(body: RebuildRequest):
    from app.knowledge.rebuild import request_rebuild
    return operation(request_rebuild, get_base_settings(), reprocess=body.reprocess)


router.include_router(api)
