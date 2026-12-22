import json
from typing import Any

import meilisearch
from meilisearch.errors import MeilisearchApiError

from app.schemas import SearchDocument
from app.settings import Settings

FILTERABLE_ATTRIBUTES = ["document_id", "document_type", "method_family", "confidence", "contested", "assistant_eligible", "brewer_device", "method", "source_id", "knowledge_topics", "review_status"]
SEARCHABLE_ATTRIBUTES = ["title", "content", "method", "brewer_device", "document_id"]
DISPLAYED_ATTRIBUTES = [
    "document_id", "document_type", "title", "content", "language", "source_url",
    "confidence", "contested", "assistant_eligible", "source_id", "method_family", "method", "brewer_device", "metadata", "knowledge_topics", "review_status",
]


def _wait(client: meilisearch.Client, task: Any) -> None:
    task_uid = getattr(task, "task_uid", None)
    if task_uid is None:
        task_uid = getattr(task, "taskUid", None)
    if task_uid is None and isinstance(task, dict):
        task_uid = task.get("taskUid")
    if task_uid is not None:
        result = client.wait_for_task(task_uid, timeout_in_ms=120_000)
        status = getattr(result, "status", None)
        error = getattr(result, "error", None)
        if isinstance(result, dict):
            status = result.get("status", status)
            error = result.get("error", error)
        if status != "succeeded":
            message = error.get("message", "unknown Meilisearch task error") if isinstance(error, dict) else str(error or "unknown Meilisearch task error")
            raise RuntimeError(f"Meilisearch task {task_uid} failed: {message}")
    else:
        raise RuntimeError("Meilisearch did not return a task ID")


def _embedder(settings: Settings) -> dict[str, Any] | None:
    provider = settings.embedding_provider.strip().casefold()
    if not provider or not settings.embedding_model:
        return None
    model: dict[str, Any] = {"model": settings.embedding_model}
    if provider == "openrouter":
        model = {
            "source": "rest", "url": "https://openrouter.ai/api/v1/embeddings",
            "apiKey": settings.openrouter_api_key,
            "request": {"model": settings.embedding_model, "input": ["{{text}}", "{{..}}"], "encoding_format": "float"},
            "response": {"data": [{"embedding": "{{embedding}}"}, "{{..}}"]},
        }
    elif provider == "ollama":
        model["source"] = "ollama"
        if settings.embedding_base_url:
            base = settings.embedding_base_url.rstrip("/")
            model["url"] = base if base.endswith("/api/embed") else base + "/api/embed"
    elif provider == "openai":
        model["source"] = "openAi"
        if settings.embedding_base_url:
            model["url"] = settings.embedding_base_url
        if settings.embedding_api_key:
            model["apiKey"] = settings.embedding_api_key
    elif provider == "openai-compatible":
        if not settings.embedding_base_url:
            raise ValueError("EMBEDDING_BASE_URL is required for openai-compatible embeddings")
        model.pop("model")
        base_url = settings.embedding_base_url.rstrip("/")
        if base_url.endswith("/embeddings"):
            url = base_url
        elif base_url.endswith("/v1"):
            url = base_url + "/embeddings"
        else:
            url = base_url + "/v1/embeddings"
        model.update({
            "source": "rest",
            "url": url,
            "request": json.loads(settings.embedding_request_json) if settings.embedding_request_json else {
                "model": settings.embedding_model,
                "input": ["{{text}}", "{{..}}"],
            },
            "response": json.loads(settings.embedding_response_json) if settings.embedding_response_json else {
                "data": [{"embedding": "{{embedding}}"}, "{{..}}"],
            },
        })
        if settings.embedding_api_key:
            model["apiKey"] = settings.embedding_api_key
    elif provider == "huggingface":
        model["source"] = "huggingFace"
        if settings.embedding_base_url:
            model["url"] = settings.embedding_base_url
    elif provider == "rest":
        if not settings.embedding_base_url:
            raise ValueError("EMBEDDING_BASE_URL is required for rest embeddings")
        if not settings.embedding_request_json or not settings.embedding_response_json:
            raise ValueError("EMBEDDING_REQUEST_JSON and EMBEDDING_RESPONSE_JSON are required for rest embeddings")
        model.pop("model")
        model.update({
            "source": "rest",
            "url": settings.embedding_base_url,
            "request": json.loads(settings.embedding_request_json),
            "response": json.loads(settings.embedding_response_json),
        })
        if settings.embedding_api_key:
            model["apiKey"] = settings.embedding_api_key
    else:
        raise ValueError("EMBEDDING_PROVIDER must be openrouter, ollama, openai, openai-compatible, rest, or huggingface")
    if settings.embedding_dimensions:
        model["dimensions"] = settings.embedding_dimensions
    return model


def ensure_index(client: meilisearch.Client, settings: Settings) -> meilisearch.index.Index:
    try:
        index = client.get_index(settings.meili_index_uid)
    except MeilisearchApiError as exc:
        if getattr(exc, "code", "") != "index_not_found":
            raise
        _wait(client, client.create_index(settings.meili_index_uid, {"primaryKey": "document_id"}))
        index = client.get_index(settings.meili_index_uid)

    settings_payload: dict[str, Any] = {
        "filterableAttributes": FILTERABLE_ATTRIBUTES,
        "searchableAttributes": SEARCHABLE_ATTRIBUTES,
        "displayedAttributes": DISPLAYED_ATTRIBUTES,
        "localizedAttributes": [
            {"attributePatterns": ["title", "content"], "locales": ["eng", "zho"]},
        ],
    }
    embedder = _embedder(settings)
    if embedder:
        settings_payload["embedders"] = {settings.embedding_name: embedder}
    _wait(client, index.update_settings(settings_payload))
    return index


def upsert_documents(client: meilisearch.Client, documents: list[SearchDocument], index: meilisearch.index.Index) -> dict[str, int]:
    payload = [document.as_meilisearch_document() for document in documents]
    if not payload:
        return {"read_count": 0, "uploaded_count": 0, "skipped_count": 0, "error_count": 0}
    _wait(client, index.add_documents(payload, primary_key="document_id"))
    return {"read_count": len(payload), "uploaded_count": len(payload), "skipped_count": 0, "error_count": 0}


def delete_documents_by_ids(
    client: meilisearch.Client,
    document_ids: list[str],
    index: meilisearch.index.Index,
) -> int:
    if not document_ids:
        return 0
    _wait(client, index.delete_documents(document_ids))
    return len(document_ids)


