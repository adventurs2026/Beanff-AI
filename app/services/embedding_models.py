"""Fixed-origin OpenRouter embedding catalog and credential/model preflight."""

from decimal import Decimal, InvalidOperation
import math
from typing import Any

from fastapi import HTTPException
import httpx

from app.services.model_selection import OPENROUTER_API_BASE, valid_model_id
from app import settings as settings_module
from app.settings import Settings

EMBEDDING_URL = f"{OPENROUTER_API_BASE}/embeddings"


def embedding_error(code: str, message: str, status: int = 502) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": {"code": code, "message": message}})


def _headers(settings: Settings) -> dict[str, str]:
    if not settings.openrouter_api_key.strip():
        raise embedding_error("embedding_not_configured", "Configure the backend OpenRouter API key first.", 503)
    return {"Authorization": f"Bearer {settings.openrouter_api_key}", "Cache-Control": "no-store"}


async def _catalog(settings: Settings) -> list[dict[str, Any]]:
    headers = _headers(settings)
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            response = await client.get(f"{EMBEDDING_URL}/models", headers=headers)
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError("Invalid catalog")
        rows = []
        for row in payload["data"]:
            if not isinstance(row, dict) or not valid_model_id(row.get("id")):
                continue
            architecture = row.get("architecture")
            if (not isinstance(architecture, dict)
                    or not isinstance(architecture.get("input_modalities"), list)
                    or "text" not in architecture["input_modalities"]
                    or architecture.get("output_modalities") != ["embeddings"]):
                continue
            rows.append(row)
        return rows
    except Exception as exc:
        raise embedding_error("embedding_catalog_unavailable", "The OpenRouter embedding catalog is unavailable. Try again.") from exc


def _price(row: dict[str, Any]) -> str | None:
    try:
        price = Decimal(str(row["pricing"]["prompt"])) * 1_000_000
        return format(price.normalize(), "f") if price.is_finite() and price >= 0 else None
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return None


async def list_embedding_models() -> list[dict[str, Any]]:
    rows = await _catalog(settings_module.get_base_settings())
    choices = []
    for row in rows:
        context = row.get("context_length")
        choices.append({
            "id": row["id"], "name": row.get("name") if isinstance(row.get("name"), str) else row["id"],
            "price_per_million": _price(row),
            "context_length": context if type(context) is int and context > 0 else None,
        })
    return sorted(choices, key=lambda row: (row["name"].casefold(), row["id"]))


async def probe_embedding_model(model: str, settings: Settings) -> int:
    if not valid_model_id(model) or model not in {row["id"] for row in await _catalog(settings)}:
        raise embedding_error("embedding_model_invalid", "Select an available OpenRouter text embedding model.", 422)
    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
            response = await client.post(EMBEDDING_URL, headers=_headers(settings), json={
                "model": model, "input": ["Coffee brewing knowledge."], "encoding_format": "float",
            })
            response.raise_for_status()
            payload = response.json()
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError("Invalid embedding response")
        vector = rows[0].get("embedding")
        if (not isinstance(vector, list) or not 1 <= len(vector) <= 65536
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in vector)):
            raise ValueError("Invalid embedding vector")
        return len(vector)
    except Exception as exc:
        raise embedding_error("embedding_probe_failed", "The selected embedding model could not be verified. Check OpenRouter access and try again.") from exc
