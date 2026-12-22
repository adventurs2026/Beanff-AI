import json
import re
from enum import StrEnum
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.errors import LLMProviderError
from app.schemas import BrewContext, ChatRequest
from app.services.llm import complete_with_tools
from app.services.prompt_library import ExtractRoute, select_prompts
from app.settings import Settings


class CoffeeIntent(StrEnum):
    RECIPE_GUIDANCE = "recipe_guidance"
    BREWING_GUIDANCE = "brewing_guidance"
    BREW_DIAGNOSIS = "brew_diagnosis"
    BEAN_RECOMMENDATION = "bean_recommendation"
    BLEND_RECOMMENDATION = "blend_recommendation"
    BLEND_ADJUSTMENT = "blend_adjustment"
    GENERAL = "general"


class CoffeePageMode(StrEnum):
    BLENDING = "blending"
    BREWING = "brewing"


class PreferenceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: Literal[
        "disliked_flavors", "preferred_flavors", "brew_methods", "roast_preferences",
        "consumption_style", "favorite_coffees", "response_preferences", "ongoing_decisions",
    ]
    values: list[str] = Field(max_length=10)
    source_quote: str = Field(min_length=1, max_length=300)
    durable: bool = False
    clear: bool = False

    @field_validator("values")
    @classmethod
    def validate_values(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values]
        if any(not value or len(value) > 240 for value in cleaned):
            raise ValueError("Preference values must contain 1 to 240 characters")
        return cleaned

    @model_validator(mode="after")
    def validate_consumption_style(self):
        if self.clear and self.values:
            raise ValueError("A cleared preference cannot include values")
        if self.key == "consumption_style" and any(value not in {"black_coffee", "with_milk"} for value in self.values):
            raise ValueError("Consumption style must be black_coffee or with_milk")
        return self


class SiteQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["product", "guide"]
    query: str = Field(min_length=1, max_length=200)
    needs_guide: bool = Field(
        default=False,
        description="True only when the user explicitly requests a recipe, brewing steps, or full brewing instructions.",
    )

    @field_validator("query")
    @classmethod
    def clean_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Website search query cannot be empty")
        return value


class SlotExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: CoffeeIntent
    turn_relation: Literal["new_request", "slot_answer", "setup_correction"] = "new_request"
    topic: Literal["brewing", "tweaking"] | None = None
    history_slots: BrewContext = Field(default_factory=BrewContext)
    turn_slots: BrewContext = Field(default_factory=BrewContext)
    preference_updates: list[PreferenceUpdate] = Field(default_factory=list, max_length=8)
    rewritten_query: str = Field(min_length=1, max_length=2000)
    continues_prior_intent: bool = False
    ratio_action_intent: Literal["none", "explicit_request", "continue_request", "accept_proposal"]
    site_question: SiteQuestion | None = None


def product_identity_question(question: str, product_name: str) -> bool:
    normalized = " ".join(question.casefold().strip().rstrip("?.! ").split())
    product = " ".join(product_name.casefold().split())
    for prefix in ("what is ", "what's ", "tell me about "):
        if normalized.startswith(prefix):
            subject = normalized[len(prefix):]
            subject = re.sub(r"^(?:the|a)\s+", "", subject)
            subject = re.sub(r"\s+(?:coffee blend|blend|coffee)$", "", subject)
            return subject == product
    for prefix in ("什么是", "什麼是", "介绍一下", "介紹一下"):
        if normalized.startswith(prefix):
            subject = normalized[len(prefix):].removeprefix("这款").removeprefix("這款")
            subject = subject.removesuffix("咖啡").strip()
            return subject.casefold() == product
    return False


_REQUIRED_SLOT_GROUPS: dict[CoffeeIntent, tuple[tuple[str, ...], ...]] = {
    CoffeeIntent.RECIPE_GUIDANCE: (("method", "brewer_device"),),
    CoffeeIntent.BREWING_GUIDANCE: (),
    CoffeeIntent.BREW_DIAGNOSIS: (("method", "brewer_device"), ("current_result",)),
    CoffeeIntent.BEAN_RECOMMENDATION: (("target_flavor", "method", "brewer_device", "roast_level"),),
    CoffeeIntent.BLEND_RECOMMENDATION: (),
    CoffeeIntent.BLEND_ADJUSTMENT: (),
    CoffeeIntent.GENERAL: (),
}

_INTENT_TOPICS: dict[CoffeeIntent, Literal["brewing", "tweaking"] | None] = {
    CoffeeIntent.RECIPE_GUIDANCE: "brewing",
    CoffeeIntent.BREWING_GUIDANCE: "brewing",
    CoffeeIntent.BREW_DIAGNOSIS: "tweaking",
    CoffeeIntent.BEAN_RECOMMENDATION: "brewing",
    CoffeeIntent.BLEND_RECOMMENDATION: "tweaking",
    CoffeeIntent.BLEND_ADJUSTMENT: "tweaking",
    CoffeeIntent.GENERAL: None,
}


def resolve_page_mode(request: ChatRequest) -> CoffeePageMode | None:
    """Select the page-specific slot policy from the informational page path."""
    if request.page_context is None:
        return None
    path = urlparse(request.page_context.url).path.casefold().strip("/")
    segments = set(path.split("/")) if path else set()
    if segments.intersection({"byo", "blend", "blending", "build-your-own", "build-your-own-blend"}):
        return CoffeePageMode.BLENDING
    return CoffeePageMode.BREWING


def infer_method_family(question: str, method: str | None = None, brewer_device: str | None = None) -> str | None:
    text = " ".join(value for value in (method, brewer_device, question) if value).casefold()
    families = (
        (("espresso", "義式", "意式", "濃縮咖啡", "浓缩咖啡"), "espresso"),
        (("cold brew", "cold-brew", "coldbrew", "冷萃"), "cold"),
        (("french press", "french-press", "aeropress", "aero press", "immersion", "法壓", "法压", "愛樂壓", "爱乐压"), "immersion"),
        (("v60", "kalita", "chemex", "pour-over", "pour over", "pourover", "dripper", "filter coffee", "手沖", "手冲", "濾杯", "滤杯"), "pour_over"),
        (("moka", "siphon", "percolator", "虹吸", "摩卡壺", "摩卡壶"), "percolation_other"),
    )
    return next((family for terms, family in families if any(term in text for term in terms)), None)


def merge_slots(
    previous: BrewContext,
    history_slots: BrewContext,
    request_context: BrewContext | None,
    turn_slots: BrewContext,
) -> BrewContext:
    """Merge older context first so explicit current-turn values take precedence."""
    values = history_slots.model_dump()
    values.update(previous.model_dump(exclude_none=True))
    if request_context is not None:
        values.update(request_context.model_dump(exclude_none=True))
    values.update(turn_slots.model_dump(exclude_none=True))
    return BrewContext.model_validate(values)


def missing_slots(
    intent: CoffeeIntent,
    slots: BrewContext,
    preferences: dict[str, list[str]] | None = None,
    page_mode: CoffeePageMode | None = None,
) -> list[str]:
    preferences = preferences or {}
    brewing_intents = {
        CoffeeIntent.BREWING_GUIDANCE,
        CoffeeIntent.RECIPE_GUIDANCE,
        CoffeeIntent.BREW_DIAGNOSIS,
        CoffeeIntent.BEAN_RECOMMENDATION,
    }
    if intent == CoffeeIntent.BLEND_RECOMMENDATION:
        values = slots.model_dump(exclude_none=True)
        missing = []
        if not values.get("consumption_style") and not preferences.get("consumption_style"):
            missing.append("consumption_style")
        if not values.get("target_flavor") and not preferences.get("preferred_flavors"):
            missing.append("target_flavor")
        return missing
    if page_mode == CoffeePageMode.BREWING and intent in brewing_intents:
        values = slots.model_dump(exclude_none=True)
        missing = []
        if not any(values.get(field) not in (None, "") for field in ("method", "brewer_device")):
            missing.append("brewer_device")
        if intent == CoffeeIntent.BREW_DIAGNOSIS and not values.get("current_result"):
            missing.append("current_result")
        if intent == CoffeeIntent.BEAN_RECOMMENDATION:
            if not values.get("roast_level") and not preferences.get("roast_preferences"):
                missing.append("roast_level")
            if not values.get("target_flavor") and not preferences.get("preferred_flavors"):
                missing.append("target_flavor")
        return missing
    if intent == CoffeeIntent.BEAN_RECOMMENDATION and any(
        preferences.get(key) for key in ("disliked_flavors", "preferred_flavors")
    ):
        return []
    values = slots.model_dump(exclude_none=True)
    missing = []
    for alternatives in _REQUIRED_SLOT_GROUPS[intent]:
        if not any(values.get(field) not in (None, "") for field in alternatives):
            missing.append(alternatives[0])
    return missing


def resolved_topic(extraction: SlotExtraction) -> Literal["brewing", "tweaking"] | None:
    return _INTENT_TOPICS[extraction.intent] or extraction.topic


def build_retrieval_query(
    question: str,
    slots: BrewContext,
    history: list[dict[str, str]],
    preferences: dict[str, list[str]],
    *,
    rewritten_query: str = "",
) -> str:
    lines = [question.strip()]
    if rewritten_query.strip() and rewritten_query.strip() != question.strip():
        lines.append("Rewritten query: " + rewritten_query.strip())
    context = slots.model_dump(exclude_none=True)
    if context:
        lines.append("Brewing context: " + "; ".join(f"{key}={value}" for key, value in context.items()))
    safe_preferences = {
        key: [value[:80] for value in values[:4] if isinstance(value, str)]
        for key, values in preferences.items()
        if key in {
            "disliked_flavors", "preferred_flavors", "brew_methods", "roast_preferences",
            "consumption_style", "favorite_coffees",
        }
        and isinstance(values, list)
    }
    if safe_preferences:
        lines.append("User coffee preferences: " + "; ".join(
            f"{key}={', '.join(values)}" for key, values in safe_preferences.items() if values
        ))
    turns = [
        f"{item['role']}: {item['content'][:400]}"
        for item in history[-4:]
        if item.get("content")
    ]
    if turns:
        lines.append("Recent conversation: " + "\n".join(turns))
    return "\n".join(lines)[:8000]


def _field(value: Any, name: str) -> Any:
    if isinstance(value, dict):
        return value.get(name)
    return getattr(value, name, None)


def _extract_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "extract_coffee_context",
            "description": (
                "Extract the user's coffee intent and facts. Extract turn_slots only from the latest user message. "
                "Use history and saved preferences only to resolve references and rewrite the retrieval query. "
                "Return a preference update only for durable user information with an exact quote from a "
                "user-authored message. Set clear only for an explicit request to forget a saved category."
            ),
            "parameters": SlotExtraction.model_json_schema(),
        },
    }


async def extract_slots(
    request: ChatRequest,
    settings: Settings,
    request_id: str | None = None,
    *,
    prior_slots: BrewContext | None = None,
    preferences: dict[str, list[str]] | None = None,
    prior_intent: CoffeeIntent | None = None,
    prior_topic: Literal["brewing", "tweaking"] | None = None,
    page_mode: CoffeePageMode | None = None,
) -> SlotExtraction:
    """Resolve exact catalog identity questions locally; model-extract other context."""
    catalog = request.commerce_context.catalog if request.commerce_context else []
    products = [
        item for item in catalog
        if item.name.strip() and product_identity_question(request.question, item.name)
    ]
    if len(products) == 1:
        product = products[0]
        return SlotExtraction(
            intent=CoffeeIntent.GENERAL,
            rewritten_query=product.name,
            ratio_action_intent="none",
            site_question=SiteQuestion(kind="product", query=product.name, needs_guide=False),
        )

    history = request.history[-settings.max_history_messages:]
    extraction_context = {
        "latest_user_message": request.question,
        "recent_history": [message.model_dump() for message in history],
        "checkpoint_slots": (prior_slots or BrewContext()).model_dump(exclude_none=True),
        "checkpoint_intent": prior_intent.value if prior_intent else None,
        "checkpoint_topic": prior_topic,
        "page_mode": page_mode.value if page_mode else None,
        "request_brewing_context": request.brew_context.model_dump(exclude_none=True) if request.brew_context else {},
        "saved_preferences": preferences or {},
        "locale": request.locale,
        "selected_page_context": {
            "title": request.page_context.title,
            "content": request.page_context.content[:1200],
        } if request.page_context else None,
    }
    messages = [
        {"role": "system", "content": select_prompts(ExtractRoute())[0]},
        {"role": "user", "content": json.dumps(extraction_context, ensure_ascii=False)},
    ]
    _, calls = await complete_with_tools(
        messages,
        settings,
        [_extract_tool()],
        request_id=request_id,
        tool_choice={"type": "function", "function": {"name": "extract_coffee_context"}},
        model=request.model,
    )
    matches = [
        call for call in calls
        if _field(_field(call, "function"), "name") == "extract_coffee_context"
    ]
    if len(matches) == 1:
        arguments = _field(_field(matches[0], "function"), "arguments")
        try:
            if isinstance(arguments, str):
                return SlotExtraction.model_validate_json(arguments)
            if isinstance(arguments, dict):
                return SlotExtraction.model_validate(arguments)
        except Exception as exc:
            raise LLMProviderError(
                "invalid_model_response",
                "The selected chat model returned invalid structured coffee context. Please contact customer service.",
                502,
            ) from exc
    raise LLMProviderError(
        "invalid_model_response",
        "The selected chat model returned no structured coffee context. Please contact customer service.",
        502,
    )

