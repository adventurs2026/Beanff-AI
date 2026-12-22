from fastapi import APIRouter, Response
from pydantic import BaseModel

from app.errors import api_error
from app.search.client import get_client
from app.settings import get_settings

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str
    version: str
    meilisearch: str
    index_uid: str
    index_documents: int | None
    embedding_configured: bool


@router.get("/health", response_model=HealthResponse)
async def health(response: Response):
    settings = get_settings()
    try:
        client = get_client(settings)
        client.health()
        index = client.get_index(settings.meili_index_uid)
        stats = index.get_stats()
        if hasattr(stats, "number_of_documents"):
            document_count = stats.number_of_documents
        elif isinstance(stats, dict):
            document_count = stats.get("numberOfDocuments", 0)
        else:
            document_count = getattr(stats, "numberOfDocuments", 0)
    except Exception:
        return api_error("search_unavailable", "Meilisearch or the configured index is unavailable.", 503)
    response.status_code = 200
    return HealthResponse(
        status="ok",
        version=settings.app_version,
        meilisearch="ok",
        index_uid=settings.meili_index_uid,
        index_documents=document_count,
        embedding_configured=bool(settings.embedding_provider and settings.embedding_model),
    )
