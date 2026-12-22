"""Validated, secret-free runtime overrides stored on the deployment state volume."""

from pathlib import Path
from typing import Literal, TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.services.model_selection import valid_model_id
from app.state_files import StateFileError, read_json, write_json

if TYPE_CHECKING:
    from app.settings import Settings


class RuntimeValues(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    embedding_mode: Literal["existing", "keyword", "openrouter"] = "existing"
    embedding_model: str = Field(default="", max_length=200)
    search_semantic_ratio: float = Field(default=0.5, ge=0, le=1, strict=True)
    assistant_top_k: int = Field(default=6, ge=1, le=20, strict=True)
    chat_temperature: float = Field(default=0.3, ge=0, le=2, strict=True)
    chat_timeout_seconds: int = Field(default=60, ge=10, le=180, strict=True)

    @model_validator(mode="after")
    def check_embedding(self):
        if self.embedding_mode == "openrouter" and not valid_model_id(self.embedding_model):
            raise ValueError("An exact OpenRouter embedding model ID is required")
        if self.embedding_mode == "keyword":
            self.embedding_model = ""
        return self


class SaveSettings(RuntimeValues):
    revision: int = Field(ge=0, strict=True)


class ActiveEmbedding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["existing", "keyword", "openrouter"]
    model: str
    dimensions: int | None = Field(default=None, ge=1)
    name: str


class PendingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    started_at: float
    candidate: RuntimeValues
    embedding: ActiveEmbedding
    task_uid: int | None = Field(default=None, ge=0)


class RuntimeState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    revision: int = Field(default=0, ge=0)
    values: RuntimeValues
    active_embedding: ActiveEmbedding
    pending: PendingUpdate | None = None
    failure_message: str = ""
    failure_task_uid: int | None = Field(default=None, ge=0)


def settings_path(base: "Settings") -> Path:
    return base.state_dir / "runtime-settings.json"


def lock_path(base: "Settings") -> Path:
    return base.state_dir / "runtime-settings.lock"


def environment_embedding(base: "Settings") -> ActiveEmbedding:
    return ActiveEmbedding(mode="existing", model=base.embedding_model,
                           dimensions=base.embedding_dimensions, name=base.embedding_name)


def default_state(base: "Settings") -> RuntimeState:
    values = RuntimeValues(
        embedding_model=base.embedding_model,
        search_semantic_ratio=base.search_semantic_ratio,
        assistant_top_k=base.assistant_top_k,
        chat_temperature=base.chat_temperature,
        chat_timeout_seconds=int(base.chat_timeout_seconds),
    )
    return RuntimeState(values=values, active_embedding=environment_embedding(base))


def read_state(base: "Settings") -> RuntimeState:
    try:
        raw = read_json(settings_path(base), default_state(base).model_dump(mode="json"))
        state = RuntimeState.model_validate(raw)
        if state.values.embedding_mode == "existing":
            # Environment configuration remains authoritative until explicitly changed.
            state.active_embedding = environment_embedding(base)
        elif state.values.embedding_mode == "openrouter":
            active = state.active_embedding
            if (active.mode != "openrouter" or active.model != state.values.embedding_model
                    or not active.name or active.dimensions is None):
                raise ValueError("Incomplete active embedding configuration")
        return state
    except (ValueError, TypeError, OSError, StateFileError) as exc:
        raise ValueError("Runtime settings could not be read safely.") from exc


def write_state(base: "Settings", state: RuntimeState) -> None:
    write_json(settings_path(base), state.model_dump(mode="json"))


def apply_runtime_settings(base: "Settings") -> "Settings":
    # No file means the original environment behavior, including existing limits.
    if not settings_path(base).exists():
        return base.model_copy(deep=True)
    state = read_state(base)
    values = state.values
    changes = values.model_dump(exclude={"embedding_mode", "embedding_model"})
    if values.embedding_mode == "keyword":
        changes.update(embedding_provider="", embedding_model="", embedding_name="", embedding_dimensions=None)
    elif values.embedding_mode == "openrouter":
        changes.update(
            embedding_provider="openrouter", embedding_model=state.active_embedding.model,
            embedding_name=state.active_embedding.name, embedding_dimensions=state.active_embedding.dimensions,
            embedding_base_url="https://openrouter.ai/api/v1/embeddings", embedding_api_key=base.openrouter_api_key,
            embedding_request_json="", embedding_response_json="",
        )
    return base.model_copy(update=changes, deep=True)
