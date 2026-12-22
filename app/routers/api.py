from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.search.retriever import build_filters, find_document, get_search_index, search_index
from app.settings import get_settings

router = APIRouter(tags=["recipes", "knowledge"])


class SearchHit(BaseModel):
    document_id: str
    document_type: str
    title: str
    content: str
    language: str = "und"
    source_url: str | None = None
    confidence: str | None = None
    contested: bool = False
    assistant_eligible: bool = False
    source_id: str | None = None
    method_family: str | None = None
    method: str | None = None
    brewer_device: str | None = None
    knowledge_topics: list[str] = Field(default_factory=list)
    review_status: str = 'approved'
    metadata: dict[str, Any] = Field(default_factory=dict)
    score: float | None = None


class SearchResponse(BaseModel):
    items: list[SearchHit]
    total: int
    limit: int
    offset: int = 0


def _hit(row: dict[str, Any]) -> SearchHit:
    fields = {key: value for key, value in row.items() if key in SearchHit.model_fields}
    fields["score"] = row.get("_rankingScore")
    return SearchHit(**fields)


def _response(result: dict[str, Any], limit: int, offset: int = 0) -> SearchResponse:
    hits = [_hit(row) for row in result.get("hits", [])]
    total = result.get("totalHits", result.get("estimatedTotalHits", len(hits)))
    return SearchResponse(items=hits, total=total, limit=limit, offset=offset)


@router.get("/recipes", response_model=SearchResponse)
async def recipes(
    q: str = Query("", max_length=1000),
    method_family: str | None = None,
    method: str | None = None,
    brewer_device: str | None = None,
    confidence: str | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> SearchResponse:
    filters = ["document_type = \"recipe\"", *build_filters([
        ("method_family", method_family), ("method", method),
        ("brewer_device", brewer_device), ("confidence", confidence),
    ])]
    result = search_index(get_search_index(), q, {
        "filter": filters, "limit": limit, "offset": offset, "showRankingScore": True,
    })
    return _response(result, limit, offset)


@router.get("/recipes/{recipe_id}", response_model=SearchHit)
async def recipe_detail(recipe_id: str) -> SearchHit:
    row = find_document(get_search_index(), recipe_id, "recipe")
    if row is None:
        raise HTTPException(status_code=404, detail={"error": {"code": "recipe_not_found", "message": "Recipe not found."}})
    return _hit(row)


@router.get("/knowledge/search", response_model=SearchResponse)
async def knowledge_search(
    q: str = Query(..., min_length=1, max_length=1000),
    document_type: str | None = None,
    method_family: str | None = None,
    confidence: str | None = None,
    contested: bool | None = None,
    knowledge_topic: str | None = Query(None, pattern="^(brewing|tweaking)$"),
    limit: int = Query(10, ge=1, le=100),
) -> SearchResponse:
    settings = get_settings()
    filters = build_filters([
        ("document_type", document_type), ("method_family", method_family),
        ("confidence", confidence), ("contested", contested),
        ("knowledge_topics", knowledge_topic), ("assistant_eligible", True),
    ])
    options: dict[str, Any] = {"limit": limit, "showRankingScore": True}
    if filters:
        options["filter"] = filters
    if settings.embedding_provider and settings.embedding_model:
        options["hybrid"] = {"embedder": settings.embedding_name, "semanticRatio": settings.search_semantic_ratio}
    return _response(search_index(get_search_index(settings), q, options), limit)
