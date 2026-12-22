from typing import Any

import meilisearch
from fastapi import HTTPException

from app.search.client import get_client
from app.settings import Settings, get_settings


def quote_filter(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def build_filters(filters: list[tuple[str, str | bool | None]]) -> list[str]:
    return [
        f"{field} = {quote_filter(value) if isinstance(value, str) else str(value).lower()}"
        for field, value in filters if value is not None
    ]


def get_search_index(settings: Settings | None = None):
    current = settings or get_settings()
    try:
        return get_client(current).get_index(current.meili_index_uid)
    except Exception as exc:
        raise HTTPException(status_code=503, detail={
            "error": {"code": "search_unavailable", "message": "Search index is unavailable. Run the knowledge import command."}
        }) from exc


def search_index(index: Any, query: str, options: dict[str, Any]) -> dict[str, Any]:
    try:
        return index.search(query, options)
    except Exception as exc:
        raise HTTPException(status_code=503, detail={
            "error": {"code": "search_unavailable", "message": "The knowledge search service is unavailable."}
        }) from exc


def find_document(index: Any, document_id: str, document_type: str) -> dict[str, Any] | None:
    result = search_index(index, "", {
        "filter": [
            f"document_type = {quote_filter(document_type)}",
            f"document_id = {quote_filter(document_id)}",
        ],
        "limit": 1,
    })
    hits = result.get("hits", [])
    return hits[0] if hits else None

