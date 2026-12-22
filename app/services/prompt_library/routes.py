from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias

if TYPE_CHECKING:
    from app.services.assistant_slots import CoffeeIntent, CoffeePageMode


@dataclass(frozen=True, slots=True)
class ExtractRoute:
    pass


@dataclass(frozen=True, slots=True)
class AnswerRoute:
    intent: CoffeeIntent
    page_mode: CoffeePageMode | None
    has_page_context: bool
    has_product_context: bool
    has_commerce: bool
    saved_preferences: dict[str, list[str]] | None


@dataclass(frozen=True, slots=True)
class RatioActionRoute:
    pass


@dataclass(frozen=True, slots=True)
class RepairRoute:
    errors: tuple[str, ...]


PromptRoute: TypeAlias = ExtractRoute | AnswerRoute | RatioActionRoute | RepairRoute
