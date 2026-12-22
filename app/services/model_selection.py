"""Fail-closed validation of explicit OpenRouter catalog IDs; no model defaults."""

import re
from typing import Any

import httpx

from app.errors import LLMProviderError, MODEL_INVALID_MESSAGE, MODEL_REQUIRED_MESSAGE
from app.settings import Settings

OPENROUTER_API_BASE = "https://openrouter.ai/api/v1"


def valid_model_id(model: object) -> bool:
    # Reject LiteLLM prefixes, routing selectors, presets and model lists.
    return (
        isinstance(model, str)
        and len(model) <= 200
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._:-]*", model) is not None
        and not model.casefold().startswith("openrouter/")
    )


async def _fetch_catalog() -> list[dict[str, Any]]:
    # The catalog is public; never send a backend credential to this request.
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
        response = await client.get(f"{OPENROUTER_API_BASE}/models", headers={"Cache-Control": "no-cache, no-store"})
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("Invalid OpenRouter catalog")
    return payload["data"]


async def _models() -> dict[str, dict[str, Any]]:
    try:
        rows = await _fetch_catalog()
        catalog = {row["id"]: row for row in rows if isinstance(row, dict) and valid_model_id(row.get("id"))}
        if not catalog:
            raise ValueError("Empty OpenRouter catalog")
    except Exception as exc:
        raise LLMProviderError(
            "model_unavailable", "Chat model availability could not be verified. Please contact customer service.", 503,
        ) from exc
    return catalog


async def validate_model(model: str, settings: Settings, *, require_tools: bool = False) -> dict[str, Any]:
    if model is None or isinstance(model, str) and not model.strip():
        raise LLMProviderError("model_required", MODEL_REQUIRED_MESSAGE, 422)
    if not valid_model_id(model):
        raise LLMProviderError("model_invalid", MODEL_INVALID_MESSAGE, 422)
    if not settings.openrouter_api_key.strip():
        raise LLMProviderError("model_not_configured", "Chat is not configured. Please contact customer service.", 503)
    row = (await _models()).get(model)
    if row is None:
        raise LLMProviderError("model_invalid", MODEL_INVALID_MESSAGE, 422)
    architecture = row.get("architecture")
    if (not isinstance(architecture, dict)
        or not isinstance(architecture.get("input_modalities"), list)
        or "text" not in architecture["input_modalities"]
        or architecture.get("output_modalities") != ["text"]):
        raise LLMProviderError("model_invalid", MODEL_INVALID_MESSAGE, 422)
    supported = row.get("supported_parameters", [])
    if not isinstance(supported, list) or not all(isinstance(parameter, str) for parameter in supported):
        raise LLMProviderError("model_invalid", MODEL_INVALID_MESSAGE, 422)
    if require_tools and not {"tools", "tool_choice"}.issubset(supported):
        raise LLMProviderError(
            "model_invalid", "The selected chat model cannot make the required structured tool call. Please contact customer service.", 422,
        )
    return row
