from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError

from app.errors import MODEL_INVALID_MESSAGE, MODEL_REQUIRED_MESSAGE
from app.services.model_selection import valid_model_id

DocumentType = Literal[
    "recipe", "principle", "flavor_term", "source", "quality_note",
    "field_definition", "handbook_section",
]


class SearchDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: str
    document_type: DocumentType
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
    knowledge_topics: list[Literal["brewing", "tweaking"]] = Field(default_factory=list)
    review_status: Literal["pending", "approved", "rejected"] = "approved"
    metadata: dict[str, Any] = Field(default_factory=dict)

    def as_meilisearch_document(self) -> dict[str, Any]:
        return self.model_dump()


class BrewContext(BaseModel):
    consumption_style: Literal["black_coffee", "with_milk"] | None = None
    method_family: Literal["cold", "espresso", "immersion", "percolation_other", "pour_over"] | None = None
    method: str | None = Field(default=None, max_length=120)
    brewer_device: str | None = Field(default=None, max_length=120)
    dose_g: float | None = Field(default=None, gt=0, le=500)
    water_g: float | None = Field(default=None, gt=0, le=10_000)
    ratio: str | None = Field(default=None, max_length=40)
    coffee: str | None = Field(default=None, max_length=200)
    roast_level: str | None = Field(default=None, max_length=80)
    target_flavor: str | None = Field(default=None, max_length=200)
    current_result: str | None = Field(default=None, max_length=500)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class PageContext(BaseModel):
    title: str = Field(max_length=300)
    url: str = Field(max_length=2048)
    content: str = Field(max_length=8000)


class ChatRequest(BaseModel):
    model: str = Field(description="Required exact OpenRouter catalog ID; no default or routing aliases.", max_length=200)
    conversation_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    storefront_results: list[Annotated[str, Field(max_length=3500)]] = Field(default_factory=list, max_length=6)
    commerce_context: "CommerceContext | None" = None
    question: str = Field(min_length=1, max_length=4000)
    locale: str | None = Field(default=None, max_length=24)
    brew_context: BrewContext | None = None
    page_context: PageContext | None = None
    history: list[ChatMessage] = Field(default_factory=list, max_length=24)

    @field_validator("model", mode="before")
    @classmethod
    def require_explicit_model(cls, value: Any) -> str:
        if value is None or isinstance(value, str) and not value.strip():
            raise PydanticCustomError("model_required", MODEL_REQUIRED_MESSAGE)
        if not valid_model_id(value):
            raise PydanticCustomError("model_invalid", MODEL_INVALID_MESSAGE)
        return value


class Citation(BaseModel):
    document_id: str
    document_type: DocumentType
    title: str
    source_url: str | None = None
    confidence: str | None = None
    contested: bool = False


class ModelUsage(BaseModel):
    call_id: str
    model: str
    status: Literal['pending', 'reported', 'unavailable'] = 'pending'
    prompt_tokens: int | None = None
    response_tokens: int | None = None
    cached_prompt_tokens: int | None = None
    uncached_prompt_tokens: int | None = None
    cache_write_tokens: int | None = None


class ChatResponse(BaseModel):
    usage: list[ModelUsage] = Field(default_factory=list)
    actions: list["CommerceAction"] = Field(default_factory=list, max_length=3)
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    follow_up_question: str | None = None


class CommerceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class CatalogItem(CommerceModel):
    id: int = Field(gt=0)
    name: str = Field(max_length=200)
    price: str = Field(max_length=80)
    currency: str = Field(max_length=12)
    url: str = Field(max_length=2048)
    description: str = Field(max_length=2000)
    can_add: bool
    grind_options: list[Annotated[str, Field(max_length=100)]] = Field(max_length=20)


class BeanProfile(CommerceModel):
    acidity: float | None = Field(default=None, ge=0, le=100)
    sweet: float | None = Field(default=None, ge=0, le=100)
    body: float | None = Field(default=None, ge=0, le=100)
    balance: float | None = Field(default=None, ge=0, le=100)
    aftertaste: float | None = Field(default=None, ge=0, le=100)


class CommerceBean(CommerceModel):
    name: str = Field(max_length=200)
    description: str = Field(max_length=2000)
    profile: BeanProfile = Field(default_factory=BeanProfile)


class ByoSnapshot(CommerceModel):
    revision: str = Field(min_length=1, max_length=200)
    product_id: int = Field(gt=0)
    product_name: str = Field(max_length=200)
    ratios: list[Annotated[float, Field(ge=0, le=100)]] = Field(min_length=3, max_length=3)
    beans: list[CommerceBean] = Field(min_length=3, max_length=3)
    min: float = Field(ge=0, le=100)
    max: float = Field(ge=0, le=100)
    blend_name: str = Field(max_length=200)
    grind_type: str = Field(max_length=100)
    upgrade_option: str = Field(max_length=100)


class CommerceContext(CommerceModel):
    operation_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    catalog: list[CatalogItem] = Field(default_factory=list, max_length=60)
    byo: ByoSnapshot | None = None


class CommerceAction(CommerceModel):
    id: str = Field(max_length=80)
    name: Literal["adjust_byo_ratio", "suggest_items", "add_to_cart"]
    arguments: dict[str, Any]


ChatRequest.model_rebuild()
ChatResponse.model_rebuild()
