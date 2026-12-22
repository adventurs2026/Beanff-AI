import json

from app.services.prompt_library.answers import (
    BLEND_RECOMMENDATION_PROMPT,
    BLENDING_PAGE_PROMPT,
    BREWING_PAGE_PROMPT,
    CORE_ANSWER_PROMPT,
    DIAGNOSIS_PROMPT,
    MEMORY_PROMPT,
    PAGE_CONTEXT_PROMPT,
    PRODUCT_CONTEXT_PROMPT,
    RECIPE_PROMPT,
)
from app.services.prompt_library.commerce import (
    COMMERCE_PROMPT,
    RATIO_EXECUTION_PROMPT,
    repair_prompt,
)
from app.services.prompt_library.extraction import EXTRACTION_PROMPT
from app.services.prompt_library.routes import (
    AnswerRoute,
    ExtractRoute,
    PromptRoute,
    RatioActionRoute,
    RepairRoute,
)

_INTENT_PROMPTS = {
    "recipe_guidance": (RECIPE_PROMPT,),
    "brewing_guidance": (RECIPE_PROMPT,),
    "brew_diagnosis": (DIAGNOSIS_PROMPT,),
    "blend_recommendation": (BLEND_RECOMMENDATION_PROMPT,),
}
_PAGE_PROMPTS = {
    "blending": BLENDING_PAGE_PROMPT,
    "brewing": BREWING_PAGE_PROMPT,
}


def select_prompts(route: PromptRoute) -> tuple[str, ...]:
    """Select ordered assistant instructions for an already-resolved workflow route."""
    if isinstance(route, ExtractRoute):
        return (EXTRACTION_PROMPT,)
    if isinstance(route, RatioActionRoute):
        return (RATIO_EXECUTION_PROMPT,)
    if isinstance(route, RepairRoute):
        return (repair_prompt(route.errors),)
    if not isinstance(route, AnswerRoute):
        raise TypeError(f"Unsupported prompt route: {type(route).__name__}")

    intent = getattr(route.intent, "value", route.intent)
    page_mode = getattr(route.page_mode, "value", route.page_mode)
    prompts = [CORE_ANSWER_PROMPT]
    prompts.extend(_INTENT_PROMPTS.get(intent, ()))
    if route.has_page_context:
        prompts.append(PAGE_CONTEXT_PROMPT)
    if route.has_product_context:
        prompts.append(PRODUCT_CONTEXT_PROMPT)
    if page_mode in _PAGE_PROMPTS:
        prompts.append(_PAGE_PROMPTS[page_mode])
    if route.has_commerce:
        prompts.append(COMMERCE_PROMPT)
    if route.saved_preferences is not None:
        prompts.append(MEMORY_PROMPT + json.dumps(route.saved_preferences, ensure_ascii=False))
    return tuple(prompts)


__all__ = [
    "AnswerRoute",
    "ExtractRoute",
    "RatioActionRoute",
    "RepairRoute",
    "select_prompts",
]
