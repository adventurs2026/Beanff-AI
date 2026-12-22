"""Apply runtime changes after durable Meilisearch embedding tasks succeed."""

import asyncio
from time import time
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from app.runtime_config import (
    ActiveEmbedding, PendingUpdate, RuntimeState, RuntimeValues, SaveSettings,
    environment_embedding, lock_path, read_state, write_state,
)
from app.search.client import get_client
from app.search.indexer import _embedder
from app.services.embedding_models import embedding_error, list_embedding_models, probe_embedding_model
from app.settings import Settings, get_base_settings
from app.state_files import StateFileError, locked_file

# A process can stop between reserving work and receiving the task ID. After
# bounded preflight/network time has elapsed, release that reservation safely.
# A submitted but unrecorded task may finish under its unique unused name; it
# cannot change the saved active embedder.
PREPARING_TIMEOUT_SECONDS = 120


def _read(base: Settings) -> RuntimeState:
    try:
        return read_state(base)
    except (ValueError, OSError) as exc:
        raise embedding_error("settings_unavailable", "Saved settings are unavailable. Check the server state files.", 503) from exc


def _write(base: Settings, state: RuntimeState) -> None:
    try:
        write_state(base, state)
    except (OSError, StateFileError) as exc:
        raise embedding_error("settings_save_failed", "Settings could not be saved. Check the server state directory.", 503) from exc


def _response(base: Settings, state: RuntimeState) -> dict[str, Any]:
    if state.pending:
        update = {
            "state": "indexing", "message": "Preparing embeddings. Current settings remain active until this finishes.",
            "task_uid": state.pending.task_uid,
        }
    elif state.failure_message:
        update = {"state": "failed", "message": state.failure_message, "task_uid": state.failure_task_uid}
    else:
        update = {"state": "idle", "message": "Settings are active.", "task_uid": None}
    return {
        "revision": state.revision, "values": state.values.model_dump(mode="json"),
        "active_embedding": state.active_embedding.model_dump(mode="json"),
        "openrouter_configured": bool(base.openrouter_api_key.strip()), "update": update,
    }


async def get_admin_settings() -> dict[str, Any]:
    return await settings_status()


def _fail_pending(base: Settings, operation_id: str, message: str) -> None:
    with locked_file(lock_path(base)):
        state = _read(base)
        if state.pending and state.pending.id == operation_id:
            state.failure_task_uid = state.pending.task_uid
            state.pending = None
            state.failure_message = message
            _write(base, state)


def _task_uid(task: Any) -> int:
    if isinstance(task, dict):
        uid = task.get("taskUid", task.get("task_uid", task.get("uid")))
    else:
        uid = getattr(task, "task_uid", None)
        if uid is None:
            uid = getattr(task, "taskUid", None)
    if type(uid) is not int or uid < 0:
        raise ValueError("Invalid Meilisearch task ID")
    return uid


def _submit_embedding(base: Settings, embedding: ActiveEmbedding) -> int:
    candidate = base.model_copy(update={
        "embedding_provider": "openrouter", "embedding_model": embedding.model,
        "embedding_name": embedding.name, "embedding_dimensions": embedding.dimensions,
    })
    # PATCH only this new name. Existing vectors, documents and settings survive.
    index = get_client(base).get_index(base.meili_index_uid)
    return _task_uid(index.update_embedders({embedding.name: _embedder(candidate)}))


async def save_admin_settings(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        if not isinstance(payload, dict) or not set(RuntimeValues.model_fields).issubset(payload):
            raise ValueError("Incomplete settings")
        request = SaveSettings.model_validate(payload)
    except (ValidationError, ValueError, TypeError) as exc:
        raise embedding_error("settings_invalid", "Provide valid values for every settings field.", 422) from exc
    base = get_base_settings()
    candidate = RuntimeValues.model_validate(request.model_dump(exclude={"revision"}))
    if candidate.embedding_mode == "existing":
        candidate.embedding_model = base.embedding_model

    reserved = await asyncio.to_thread(_reserve_settings, base, request, candidate)
    if isinstance(reserved, dict):
        return reserved
    pending = reserved
    operation_id = pending.id

    try:
        dimensions = await probe_embedding_model(candidate.embedding_model, base)
        pending.embedding.dimensions = dimensions
        with locked_file(lock_path(base)):
            state = _read(base)
            if not state.pending or state.pending.id != operation_id:
                raise embedding_error("settings_conflict", "The pending update expired. Reload settings and try again.", 409)
            state.pending.embedding = pending.embedding
            _write(base, state)
        task_uid = await asyncio.wait_for(asyncio.to_thread(_submit_embedding, base, pending.embedding), timeout=30)
        with locked_file(lock_path(base)):
            state = _read(base)
            if not state.pending or state.pending.id != operation_id:
                raise embedding_error("settings_conflict", "The pending update expired. Reload settings and try again.", 409)
            state.pending.task_uid = task_uid
            _write(base, state)
            return _response(base, state)
    except HTTPException:
        _fail_pending(base, operation_id, "The embedding update could not start. Current settings remain active.")
        raise
    except Exception as exc:
        _fail_pending(base, operation_id, "The search service could not start the embedding update. Current settings remain active.")
        raise embedding_error("embedding_update_failed", "The search service could not start the embedding update. Try again.") from exc


def _reserve_settings(base, request, candidate):
    # Coordinate only the reservation; provider work stays outside both locks.
    with locked_file(base.state_dir / 'knowledge-index.lock'), locked_file(lock_path(base)):
        state = _read(base)
        if state.pending:
            raise embedding_error("settings_update_in_progress", "Wait for the current embedding update to finish.", 409)
        if request.revision != state.revision:
            raise embedding_error("settings_conflict", "Settings changed. Reload them before saving again.", 409)
        needs_embedding = candidate.embedding_mode == "openrouter" and (
            state.active_embedding.mode != "openrouter" or state.active_embedding.model != candidate.embedding_model
        )
        if not needs_embedding:
            state.values = candidate
            if candidate.embedding_mode == "keyword":
                state.active_embedding = ActiveEmbedding(mode="keyword", model="", dimensions=None, name="")
            elif candidate.embedding_mode == "existing":
                state.active_embedding = environment_embedding(base)
            state.revision += 1
            state.failure_message = ""
            state.failure_task_uid = None
            _write(base, state)
            return _response(base, state)

        operation_id = uuid4().hex
        pending = PendingUpdate(
            id=operation_id, started_at=time(), candidate=candidate,
            embedding=ActiveEmbedding(mode="openrouter", model=candidate.embedding_model,
                                      name=f"beanff-admin-{operation_id}", dimensions=None),
        )
        state.pending = pending
        state.failure_message = ""
        state.failure_task_uid = None
        _write(base, state)
        return pending


async def settings_status() -> dict[str, Any]:
    base = get_base_settings()
    with locked_file(lock_path(base)):
        state = _read(base)
        pending = state.pending
        if pending is None:
            return _response(base, state)
        if pending.task_uid is None:
            if time() - pending.started_at > PREPARING_TIMEOUT_SECONDS:
                state.pending = None
                state.failure_message = "The embedding update was interrupted before task tracking started. Current settings remain active; you can retry."
                _write(base, state)
            return _response(base, state)

    try:
        task = await asyncio.wait_for(asyncio.to_thread(get_client(base).get_task, pending.task_uid), timeout=10)
    except Exception:
        # Transient search outages leave the durable task available for later polls.
        with locked_file(lock_path(base)):
            return _response(base, _read(base))
    status = task.get("status") if isinstance(task, dict) else getattr(task, "status", None)
    with locked_file(lock_path(base)):
        state = _read(base)
        if not state.pending or state.pending.id != pending.id:
            return _response(base, state)
        if status == "succeeded":
            state.values = pending.candidate
            state.active_embedding = pending.embedding
            state.pending = None
            state.revision += 1
            state.failure_message = ""
            state.failure_task_uid = None
            _write(base, state)
        elif status in {"failed", "canceled"}:
            state.failure_task_uid = pending.task_uid
            state.pending = None
            state.failure_message = "Embedding generation did not finish successfully. Current settings remain active; you can retry."
            _write(base, state)
        return _response(base, state)
