from hashlib import sha256
from dataclasses import dataclass
import re
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from app.schemas import BrewContext, ChatRequest, ChatResponse
from app.services.commerce import required_ratio_tool
from app.services.assistant_memory import UserProfile, get_profile, update_profile
from app.services.assistant_slots import (
    CoffeePageMode,
    CoffeeIntent,
    SlotExtraction,
    SiteQuestion,
    build_retrieval_query,
    extract_slots,
    infer_method_family,
    merge_slots,
    missing_slots,
    product_identity_question,
    resolve_page_mode,
    resolved_topic,
)
from app.services.site_context import (
    SiteProductContext,
    SiteResearch,
    product_guide_matches_method,
    research_site,
)
from app.settings import Settings


class AssistantState(TypedDict, total=False):
    intent: CoffeeIntent
    topic: Literal["brewing", "tweaking"] | None
    slots: BrewContext
    missing_slots: list[str]
    page_mode: Literal["blending", "brewing"] | None
    ratio_action_intent: Literal["explicit_request"] | None
    site_follow_up: bool
    site_product: SiteProductContext | None


@dataclass(slots=True)
class AssistantContext:
    request: ChatRequest
    settings: Settings
    request_id: str | None
    actor_id: str | None
    page_mode: CoffeePageMode | None = None
    ratio_action_intent: str | None = None
    profile: UserProfile | None = None
    extraction: SlotExtraction | None = None
    slots: BrewContext | None = None
    topic: Literal["brewing", "tweaking"] | None = None
    intent: CoffeeIntent | None = None
    missing_slots: list[str] | None = None
    retrieval_query: str = ""
    site_research: SiteResearch | None = None
    site_follow_up: bool = False
    site_method_recheck: bool = False
    assumption_note: str = ""
    assumption_slot: str | None = None
    prepared: Any = None


def _profile_preferences(profile: UserProfile | None) -> dict[str, list[str]]:
    return profile.preferences if profile is not None else {}


def _asks_to_recheck_site(question: str) -> bool:
    normalized = " ".join(question.casefold().split())
    if re.search(r"\b(?:check|search|look up|verify|find)\b.{0,32}\bagain\b", normalized):
        return True
    return any(phrase in normalized for phrase in (
        "再查一次", "再查查看", "重新查", "再找一次", "再找找", "再確認", "再确认",
    ))


def _asks_to_create_blend(question: str) -> bool:
    normalized = " ".join(question.casefold().split())
    english = re.search(
        r"\b(?:how\s+(?:do|can)\s+i|how\s+to|help\s+me)\b.{0,50}"
        r"\b(?:create|build|make|design)\b.{0,30}\b(?:my|a|an|your|own)\b.{0,15}\bblend\b",
        normalized,
    ) or re.search(
        r"\b(?:create|build|make|design)\s+(?:my|a|an|your|own)\s+(?:own\s+)?blend\b",
        normalized,
    ) or re.search(r"\b(?:custom|build\s+your\s+own)\s+blend\b", normalized)
    chinese = any(phrase in normalized for phrase in (
        "自訂咖啡配方", "自定义咖啡配方", "自己調配咖啡", "自己调配咖啡",
        "建立自己的咖啡配方", "创建自己的咖啡配方", "調自己的配方", "调自己的配方",
    ))
    return bool(english or chinese)


def _blend_creation_tutorial(is_chinese: bool) -> str:
    if is_chinese:
        return (
            "建立專屬配方的流程很簡單：\n"
            "1. 打開 **Build Your Own**。\n"
            "2. 回答兩個問題，讓我們了解你的飲用習慣和喜歡或想避開的風味。\n"
            "3. BeanFF 會依照你的回答推薦一份起始配方，你可以再微調各款豆子的比例。\n\n"
            "如果第一包喝起來不合口味，請儘快告訴我們；我們會免費幫你調整，直到你滿意。準備好時，打開 **Build Your Own**，我會帶你完成。"
        )
    return (
        "Creating your own blend is simple:\n"
        "1. Open **Build Your Own**.\n"
        "2. Answer two questions so we can learn about your coffee habits and the flavors you enjoy or avoid.\n"
        "3. BeanFF will recommend a starting blend for you. You can then fine-tune the bean ratios to suit your taste.\n\n"
        "If the first bag isn’t quite right, let us know promptly. We’ll adjust it for free until you’re happy. When you’re ready, open **Build Your Own** and I’ll guide you through it."
    )


def _refers_to_current_coffee(question: str) -> bool:
    normalized = " ".join(question.casefold().split())
    return bool(
        re.search(r"\b(?:the|this|that) coffee\b", normalized)
        or re.search(r"\b(?:brew|make|prepare)\s+(?:it|this|that)\b", normalized)
        or any(phrase in normalized for phrase in (
            "這款咖啡", "这款咖啡", "這杯咖啡", "这杯咖啡", "沖這款", "冲这款",
            "沖這杯", "冲这杯", "泡這款", "泡这款", "泡這杯", "泡这杯",
        ))
    )


def _explicit_consumption_style(text: str) -> str | None:
    text = text.casefold()
    black = bool(re.search(r"\bblack(?:\s+coffee)?\b|黑咖啡|純黑|纯黑|不加奶|不加牛奶", text))
    milk = bool(re.search(r"\bwith\s+milk\b|\bmilk\b|加奶|加牛奶", text))
    if black == milk:
        return None
    return "black_coffee" if black else "with_milk"


async def _load_profile(_state: AssistantState, runtime: Runtime[AssistantContext]) -> dict[str, Any]:
    context = runtime.context
    if context.actor_id:
        context.profile = await get_profile(context.actor_id, context.settings)
    return {}


async def _extract(state: AssistantState, runtime: Runtime[AssistantContext]) -> dict[str, Any]:
    context = runtime.context
    same_page_mode = not state or state.get("page_mode") == (context.page_mode.value if context.page_mode else None)
    context.extraction = await extract_slots(
        context.request,
        context.settings,
        request_id=context.request_id,
        prior_slots=state.get("slots") if same_page_mode else None,
        preferences=_profile_preferences(context.profile),
        prior_intent=state.get("intent") if same_page_mode else None,
        prior_topic=state.get("topic") if same_page_mode else None,
        page_mode=context.page_mode,
    )
    if _asks_to_create_blend(context.request.question):
        context.extraction = context.extraction.model_copy(update={
            "intent": CoffeeIntent.BLEND_RECOMMENDATION,
            "topic": "tweaking",
        })
    ratio_action = context.extraction.ratio_action_intent
    if (
        ratio_action == "none"
        and required_ratio_tool(
            context.request.question,
            context.request.history,
            context.request.commerce_context,
            contextual_action="none",
        ) == "adjust_byo_ratio"
    ):
        ratio_action = "explicit_request"
    if (
        ratio_action == "none"
        and same_page_mode
        and state.get("ratio_action_intent") == "explicit_request"
        and context.extraction.continues_prior_intent
    ):
        ratio_action = "explicit_request"
    context.ratio_action_intent = (
        "explicit_request" if ratio_action == "continue_request" else ratio_action
    )
    return {}


async def _research_site(_state: AssistantState, runtime: Runtime[AssistantContext]) -> dict[str, Any]:
    context = runtime.context
    extraction = context.extraction
    if extraction is None or extraction.turn_relation == "setup_correction":
        return {"site_follow_up": False}
    prior_slots = _state.get("slots")
    prior_coffee = (
        prior_slots.get("coffee") if isinstance(prior_slots, dict)
        else getattr(prior_slots, "coffee", None)
    )
    saved_product = _state.get("site_product")
    refers_to_saved_product = bool(
        saved_product and _refers_to_current_coffee(context.request.question)
    )
    coffee = (
        extraction.history_slots.coffee
        or extraction.turn_slots.coffee
        or prior_coffee
        or (context.request.brew_context.coffee if context.request.brew_context else None)
        or (saved_product["title"] if refers_to_saved_product else None)
    )
    method_family = infer_method_family(
        context.request.question,
        extraction.history_slots.method or extraction.turn_slots.method
        or (context.request.brew_context.method if context.request.brew_context else None),
        extraction.history_slots.brewer_device or extraction.turn_slots.brewer_device
        or (context.request.brew_context.brewer_device if context.request.brew_context else None),
    )
    explicit_recheck = bool(
        coffee and method_family and _asks_to_recheck_site(context.request.question)
    )
    equipment_answer = extraction.turn_relation == "slot_answer" and bool(
        extraction.turn_slots.method or extraction.turn_slots.brewer_device
    )
    use_saved_product = bool(
        (equipment_answer or explicit_recheck or refers_to_saved_product)
        and saved_product
        and coffee
        and " ".join(saved_product["title"].casefold().split())
        == " ".join(coffee.casefold().split())
    )
    site_question = extraction.site_question
    if coffee and product_identity_question(context.request.question, coffee):
        site_question = SiteQuestion(kind="product", query=coffee, needs_guide=False)
        extraction = extraction.model_copy(update={"site_question": site_question})
    elif (
        site_question is None
        and refers_to_saved_product
        and extraction.intent in {CoffeeIntent.RECIPE_GUIDANCE, CoffeeIntent.BREWING_GUIDANCE}
    ):
        site_question = SiteQuestion(kind="product", query=coffee, needs_guide=True)
        history_slots = extraction.history_slots
        if history_slots.coffee is None:
            history_slots = history_slots.model_copy(update={"coffee": coffee})
        extraction = extraction.model_copy(update={
            "history_slots": history_slots,
            "site_question": site_question,
        })
    if extraction is not context.extraction:
        context.extraction = extraction
    optional_refresh = False
    if explicit_recheck:
        site_question = SiteQuestion(kind="product", query=coffee, needs_guide=True)
        context.site_method_recheck = True
        optional_refresh = True
    elif equipment_answer:
        if coffee:
            site_question = SiteQuestion(kind="product", query=coffee, needs_guide=True)
            optional_refresh = True
        else:
            site_question = None
    if site_question is None:
        return {"site_follow_up": False}
    catalog_product_id = None
    if site_question.kind == "product" and context.request.commerce_context is not None:
        query_name = " ".join(site_question.query.casefold().split())
        catalog_matches = [
            item for item in context.request.commerce_context.catalog
            if " ".join(item.name.casefold().split()) == query_name
        ]
        if len(catalog_matches) == 1:
            catalog_product_id = catalog_matches[0].id
    context.site_research = await research_site(
        site_question,
        context.settings,
        product_slug=saved_product["slug"] if use_saved_product else None,
        product_id=(
            saved_product["product_id"] if use_saved_product else catalog_product_id
        ),
    )
    state_update: dict[str, Any] = {"site_follow_up": False}
    if context.site_research.product_context is not None:
        state_update["site_product"] = context.site_research.product_context
    if optional_refresh:
        return state_update
    page_text = " ".join((
        context.request.page_context.title if context.request.page_context else "",
        context.request.page_context.content if context.request.page_context else "",
    )).casefold()
    page_identifies_query = bool(site_question.query.casefold() in page_text)
    if site_question.kind == "product":
        context.site_follow_up = (
            context.site_research.needs_product_clarification
            and not page_identifies_query
        )
    else:
        context.site_follow_up = context.site_research.needs_guide_clarification and not page_identifies_query
    state_update["site_follow_up"] = context.site_follow_up
    return state_update


async def _merge(state: AssistantState, runtime: Runtime[AssistantContext]) -> dict[str, Any]:
    context = runtime.context
    request = context.request
    extraction = context.extraction
    assert extraction is not None
    prior_intent = state.get("intent")
    same_page_mode = not state or state.get("page_mode") == (context.page_mode.value if context.page_mode else None)
    setup_correction = extraction.turn_relation == "setup_correction"
    named_coffee_setup_answer = (
        extraction.turn_relation == "slot_answer"
        and bool(extraction.turn_slots.method or extraction.turn_slots.brewer_device)
        and bool(extraction.history_slots.coffee or extraction.turn_slots.coffee)
    )
    continue_intent = same_page_mode and (
        extraction.continues_prior_intent or extraction.turn_relation == "slot_answer"
    )
    page_intent = {
        CoffeePageMode.BLENDING: CoffeeIntent.BLEND_RECOMMENDATION,
        CoffeePageMode.BREWING: CoffeeIntent.BREWING_GUIDANCE,
    }.get(context.page_mode)
    intent = (
        CoffeeIntent.RECIPE_GUIDANCE if setup_correction or named_coffee_setup_answer
        else prior_intent if continue_intent and prior_intent
        else page_intent if continue_intent and page_intent
        else extraction.intent
    )
    continuing_follow_up = continue_intent
    previous_slots = state.get("slots", BrewContext()) if same_page_mode else BrewContext()
    if not continuing_follow_up and prior_intent and extraction.intent != prior_intent:
        previous_slots = BrewContext()
    turn_slots = extraction.turn_slots
    if context.page_mode == CoffeePageMode.BLENDING:
        turn_slots = turn_slots.model_copy(update={
            "consumption_style": _explicit_consumption_style(request.question),
        })
    slots = merge_slots(previous_slots, extraction.history_slots, request.brew_context, turn_slots)
    prior_family = previous_slots.method_family
    if extraction.turn_slots.method_family is None and (
        extraction.turn_slots.method or extraction.turn_slots.brewer_device
    ):
        current_family = infer_method_family(
            request.question,
            extraction.turn_slots.method,
            extraction.turn_slots.brewer_device,
        )
        slots = slots.model_copy(update={"method_family": current_family})
    elif extraction.continues_prior_intent:
        current_family = infer_method_family(request.question)
        if current_family and current_family != slots.method_family:
            slots = slots.model_copy(update={"method_family": current_family})
    if slots.method_family and prior_family and slots.method_family != prior_family:
        update: dict[str, Any] = {}
        if extraction.turn_slots.brewer_device is None:
            update["brewer_device"] = None
        if extraction.turn_slots.method is None and extraction.turn_slots.brewer_device is None:
            update["method"] = slots.method_family
        if update:
            slots = slots.model_copy(update=update)
    preferences = dict(_profile_preferences(context.profile))
    user_texts = [message.content for message in request.history if message.role == "user"] + [request.question]
    for update in extraction.preference_updates:
        if update.key == "consumption_style":
            explicit_style = _explicit_consumption_style(request.question)
            if explicit_style is None or update.values != [explicit_style]:
                continue
        if any(update.source_quote in text for text in user_texts):
            preferences[update.key] = update.values
    if slots.consumption_style is None and preferences.get("consumption_style"):
        saved_style = preferences["consumption_style"][0]
        if saved_style in {"black_coffee", "with_milk"}:
            slots = slots.model_copy(update={"consumption_style": saved_style})
    if context.page_mode == CoffeePageMode.BREWING:
        if not slots.method and not slots.brewer_device and preferences.get("brew_methods"):
            slots = slots.model_copy(update={"brewer_device": preferences["brew_methods"][0]})
        if not slots.target_flavor and preferences.get("preferred_flavors"):
            slots = slots.model_copy(update={"target_flavor": ", ".join(preferences["preferred_flavors"][:3])})
    if context.page_mode == CoffeePageMode.BREWING and intent in {
        CoffeeIntent.BREWING_GUIDANCE,
        CoffeeIntent.RECIPE_GUIDANCE,
        CoffeeIntent.BREW_DIAGNOSIS,
        CoffeeIntent.BEAN_RECOMMENDATION,
    }:
        topic = "brewing"
    elif context.page_mode == CoffeePageMode.BLENDING and intent in {
        CoffeeIntent.BLEND_RECOMMENDATION,
        CoffeeIntent.BLEND_ADJUSTMENT,
    }:
        topic = "tweaking"
    else:
        topic = resolved_topic(extraction)
    if continuing_follow_up:
        topic = state.get("topic") or topic
    missing = missing_slots(intent, slots, preferences, context.page_mode)
    prior_missing = state.get("missing_slots") or []
    unanswered_slot = (
        prior_missing[0]
        if continuing_follow_up and prior_missing and prior_missing[0] in missing
        else None
    )
    if unanswered_slot and not context.site_follow_up and not setup_correction:
        context.assumption_slot = unanswered_slot
        suggested_values: dict[str, Any] = {
            "current_result": {"current_result": "unsure"},
            "target_flavor": {"target_flavor": "balanced"},
            "roast_level": {"roast_level": "medium"},
            "consumption_style": {"consumption_style": "black_coffee"},
        }
        if unanswered_slot in suggested_values and intent != CoffeeIntent.BLEND_RECOMMENDATION:
            slots = slots.model_copy(update=suggested_values[unanswered_slot])
            if unanswered_slot == "current_result":
                context.assumption_note = "The user did not describe the cup result, so offer broad troubleshooting options without assuming a specific taste problem."
            elif unanswered_slot == "target_flavor":
                context.assumption_note = "The user did not choose a flavor profile, so use a balanced flavor direction as a starting point."
            elif unanswered_slot == "roast_level":
                context.assumption_note = "The user did not provide a roast level, so use medium roast as a starting point."
            elif unanswered_slot == "consumption_style":
                context.assumption_note = "The user did not provide a serving preference, so use black coffee as a starting point."
            missing = missing_slots(intent, slots, preferences, context.page_mode)
        elif unanswered_slot == "disliked_flavors":
            preferences["disliked_flavors"] = []
            context.assumption_note = "The user did not name any flavors to avoid, so do not apply a disliked-flavor restriction."
            missing = missing_slots(intent, slots, preferences, context.page_mode)
    if context.site_follow_up:
        missing = []
    if (
        context.ratio_action_intent in {"explicit_request", "accept_proposal"}
        and (request.commerce_context is None or request.commerce_context.byo is None)
    ):
        missing = []
    query = build_retrieval_query(
        request.question,
        slots,
        [message.model_dump() for message in request.history[-context.settings.max_history_messages:]],
        preferences,
        rewritten_query=extraction.rewritten_query,
    )
    if context.assumption_note:
        query = f"{query}\nGuidance for unanswered detail: {context.assumption_note}"[:8000]
    if context.page_mode == CoffeePageMode.BLENDING and request.commerce_context and request.commerce_context.byo:
        selected_beans = []
        for bean in request.commerce_context.byo.beans:
            profile = bean.profile.model_dump(exclude_none=True)
            selected_beans.append(
                f"{bean.name[:120]}: notes={bean.description[:240]}; profile={profile}"
            )
        if selected_beans:
            query = f"{query}\nSelected blend bean flavor metadata: {' | '.join(selected_beans)}"[:8000]
    context.slots = slots
    context.intent = intent
    context.topic = topic
    context.missing_slots = missing
    context.retrieval_query = query
    return {
        "intent": intent,
        "topic": topic,
        "slots": slots,
        "missing_slots": missing,
        "page_mode": context.page_mode.value if context.page_mode else None,
        "ratio_action_intent": (
            "explicit_request"
            if missing and context.ratio_action_intent == "explicit_request"
            else None
        ),
        "site_follow_up": context.site_follow_up,
    }


async def _save_preferences(_state: AssistantState, runtime: Runtime[AssistantContext]) -> dict[str, Any]:
    context = runtime.context
    extraction = context.extraction
    if not context.actor_id or extraction is None or not extraction.preference_updates:
        return {}
    request = context.request
    user_texts = [message.content for message in request.history if message.role == "user"]
    user_texts.append(request.question)
    context.profile = await update_profile(context.actor_id, extraction.preference_updates, user_texts, context.settings)
    return {}


async def _follow_up(state: AssistantState, runtime: Runtime[AssistantContext]) -> dict[str, Any]:
    from app.services.assistant import PreparedAnswer

    context = runtime.context
    question = context.request.question
    locale = (context.request.locale or "").lower()
    is_chinese = locale.startswith("zh") or any("\u3400" <= char <= "\u9fff" for char in question)
    missing = state["missing_slots"]
    if context.site_follow_up and context.site_research is not None:
        site_question = context.extraction.site_question if context.extraction is not None else None
        is_guide = site_question is not None and site_question.kind == "guide"
        lookup = context.site_research.guide_lookup if is_guide else context.site_research.product_lookup
        names = [record.title for record in lookup.records]
        if lookup.status == "candidates" and names:
            if is_chinese:
                label = "指南" if is_guide else "商品"
                answer = f"網站上找到幾個可能的{label}：{'、'.join(names[:5])}。"
                follow_up = "你要找哪一份指南？" if is_guide else "你問的是哪一款？"
            else:
                label = "guides" if is_guide else "products"
                answer = f"I found a few possible website {label}: {', '.join(names[:5])}."
                follow_up = "Which guide did you mean?" if is_guide else "Which product did you mean?"
        elif lookup.status == "unavailable":
            if is_chinese:
                answer = "我暫時無法查詢網站沖煮指南。" if is_guide else "我暫時無法查詢網站商品資料。"
                follow_up = "可以貼上指南或商品頁連結嗎？" if is_guide else "可以貼上商品連結或完整名稱嗎？"
            else:
                answer = "I couldn't reach the website brewing-guide search just now." if is_guide else "I couldn't reach the website product search just now."
                follow_up = "Could you share the guide or product-page link?" if is_guide else "Could you share the product link or full name?"
        else:
            if is_chinese:
                answer = "這次查到的網站指南資料中沒有找到明確相符的指南。" if is_guide else "我在這次查到的網站商品資料中沒有找到明確相符的商品。"
                follow_up = "可以提供指南名稱或商品頁連結嗎？" if is_guide else "可以提供商品連結或更完整的名稱嗎？"
            else:
                answer = "I couldn't find a clear guide match in the website results for that search." if is_guide else "I couldn't find a clear product match in the website results for that search."
                follow_up = "Could you share the guide name or product-page link?" if is_guide else "Could you share the product link or a fuller name?"
        context.prepared = PreparedAnswer(
            model=context.request.model,
            messages=None,
            evidence_by_id=context.site_research.evidence_by_id,
            no_evidence=ChatResponse(answer=answer, follow_up_question=follow_up),
        )
        return {}
    questions_zh = {
        "method": "你想用什麼方式或器具沖？例如義式咖啡機、手沖、法壓或冷萃。",
        "current_result": "這杯喝起來偏酸、偏苦，還是味道太淡？",
        "target_flavor": "你偏好哪種風味方向，例如堅果、巧克力或花香？不確定的話，我可以先推薦一個方向。",
        "brewer_device": "你在家用哪種器具沖咖啡？例如義式咖啡機、V60、法壓壺或其他器具。",
        "roast_level": "咖啡包裝標示淺焙、中焙還是深焙？不確定的話，我可以先按中焙給你建議。",
        "consumption_style": "你平常喝黑咖啡，還是會加牛奶？不確定的話，我可以先按黑咖啡給你建議。",
        "disliked_flavors": "你一定想避開像檸檬般的酸、黑巧克力般的苦，還是沒有特別雷區？",
    }
    questions_en = {
        "method": "What method or equipment do you want to use, such as an espresso machine, pour-over, French press, or cold brew?",
        "current_result": "How does the cup taste? For example, is it sour, bitter, or weak?",
        "target_flavor": "Which flavor profile sounds best, such as nutty, chocolatey, or floral? If you’re unsure, I can suggest one.",
        "brewer_device": "What do you use to brew coffee at home, such as an espresso machine, V60, French press, or another brewer?",
        "roast_level": "Does the bag say light, medium, or dark roast? If you’re unsure, I can use medium roast as a starting point.",
        "consumption_style": "Do you usually drink coffee black or with milk? If you’re unsure, I can use black coffee as a starting point.",
        "disliked_flavors": "Do you avoid a flavor like lemony acidity or dark-chocolate bitterness, or is there no particular flavor to avoid?",
    }
    question_map = questions_zh if is_chinese else questions_en
    lead_ins_zh = {
        "method": "先從沖煮方式開始。",
        "current_result": "先了解這杯目前的味道。",
        "target_flavor": "先確認你偏好的風味。",
        "brewer_device": "先確認你手上的沖煮器具。",
        "roast_level": "烘焙度會影響建議，先看一下包裝標示。",
        "consumption_style": "飲用方式會影響配方方向。",
        "disliked_flavors": "先確認有沒有想避開的風味。",
    }
    lead_ins_en = {
        "method": "Let’s start with your brewing method.",
        "current_result": "First, let’s identify how the cup tastes now.",
        "target_flavor": "First, let’s pin down the flavor you enjoy.",
        "brewer_device": "Let’s start with the brewing equipment you have.",
        "roast_level": "Roast level shapes the advice, so let’s check the bag.",
        "consumption_style": "How you drink it helps shape the blend.",
        "disliked_flavors": "Let’s check whether there are flavors you avoid.",
    }
    lead_ins = lead_ins_zh if is_chinese else lead_ins_en
    next_slot = missing[0]
    follow_up = question_map.get(next_slot, question_map["method"])
    setup_correction = context.extraction is not None and context.extraction.turn_relation == "setup_correction"
    if setup_correction:
        answer = "你說得對，我應該先問你在家用什麼器具。" if is_chinese else "You're right. I should have asked what equipment you use first."
        answer = f"{answer} {follow_up}"
        follow_up = None
    elif (
        context.intent == CoffeeIntent.BLEND_RECOMMENDATION
        and context.page_mode != CoffeePageMode.BLENDING
    ):
        answer = _blend_creation_tutorial(is_chinese)
        follow_up = None
    elif (
        context.intent == CoffeeIntent.BLEND_RECOMMENDATION
        and {"consumption_style", "target_flavor"}.issubset(missing)
    ):
        answer = (
            "我會先問兩個問題，再依照你的習慣推薦一份起始配方；之後你可以微調比例。\n"
            "1. 你平常喝黑咖啡，還是會加牛奶？\n"
            "2. 你喜歡什麼風味，或有特別想避開的味道？例如巧克力、堅果、果香或花香。"
            if is_chinese else
            "I’ll ask two quick questions, then recommend a starting blend for you. You can fine-tune the ratios afterward.\n"
            "1. Do you usually drink coffee black or with milk?\n"
            "2. What flavors do you enjoy, or prefer to avoid, such as chocolatey, nutty, fruity, or floral notes?"
        )
        follow_up = None
    else:
        answer = lead_ins.get(next_slot, lead_ins["method"])
    if context.assumption_note:
        assumption_zh = {
            "current_result": "還不確定味道也沒關係，我先提供幾個常見調整方向。",
            "target_flavor": "還沒決定風味也沒關係，我先以均衡風味作為起點。",
            "roast_level": "不確定烘焙度也沒關係，我先按中焙建議。",
            "consumption_style": "不確定也沒關係，我先按黑咖啡建議。",
            "disliked_flavors": "沒有特別想避開的風味也沒關係，我先不套用忌口限制。",
        }
        assumption_en = {
            "current_result": "No problem if you’re unsure; I’ll give a few common adjustment options.",
            "target_flavor": "No problem if you’re unsure; I’ll start with a balanced flavor profile.",
            "roast_level": "No problem if you’re unsure; I’ll use medium roast as a starting point.",
            "consumption_style": "No problem if you’re unsure; I’ll assume black coffee for now.",
            "disliked_flavors": "No problem if you’re unsure; I won’t apply a flavor restriction for now.",
        }
        default_text = assumption_zh if is_chinese else assumption_en
        answer = f"{default_text.get(context.assumption_slot or '', '')} {answer}".strip()
    context.prepared = PreparedAnswer(
        model=context.request.model,
        messages=None,
        evidence_by_id={},
        no_evidence=ChatResponse(answer=answer, follow_up_question=follow_up),
    )
    return {}


async def _retrieve(state: AssistantState, runtime: Runtime[AssistantContext]) -> dict[str, Any]:
    from app.services.assistant import (
        prepare_brewing_answer,
        prepare_product_facts_answer,
        prepare_product_guide_limit_answer,
    )

    context = runtime.context
    extraction = context.extraction
    if (
        context.intent == CoffeeIntent.BLEND_RECOMMENDATION
        and context.page_mode != CoffeePageMode.BLENDING
    ):
        from app.services.assistant import PreparedAnswer

        is_chinese = (context.request.locale or "").lower().startswith("zh") or any(
            "\u3400" <= char <= "\u9fff" for char in context.request.question
        )
        answer = _blend_creation_tutorial(is_chinese)
        context.prepared = PreparedAnswer(
            model=context.request.model,
            messages=None,
            evidence_by_id={},
            no_evidence=ChatResponse(answer=answer),
        )
        return {}
    if (
        context.intent == CoffeeIntent.BLEND_RECOMMENDATION
        and (context.request.commerce_context is None or context.request.commerce_context.byo is None)
    ):
        from app.services.assistant import PreparedAnswer

        is_chinese = (context.request.locale or "").lower().startswith("zh") or any(
            "\u3400" <= char <= "\u9fff" for char in context.request.question
        )
        answer = (
            "謝謝，我會依照你的飲用習慣和風味偏好來推薦起始比例。請打開 BeanFF 的 Build Your Own 頁面；我會根據可選豆子幫你配好起始配方，不需要你先挑一款基底。之後你可以微調比例；如果第一包不合口味，回覆我們，我們會免費調整，直到你滿意。"
            if is_chinese else
            "Thanks. I’ll use your coffee habits and flavor preferences to recommend the starting ratios. Open BeanFF’s Build Your Own page and I’ll create a starting blend from the available beans—you won’t need to choose a base blend first. You can fine-tune the ratios, and if the first bag isn’t to your taste, contact us for free adjustments until you’re happy."
        )
        context.prepared = PreparedAnswer(
            model=context.request.model,
            messages=None,
            evidence_by_id={},
            no_evidence=ChatResponse(answer=answer),
        )
        return {}
    if (
        extraction is not None
        and extraction.site_question is not None
        and extraction.site_question.kind == "product"
    ):
        product_answer = prepare_product_facts_answer(context.request, context.site_research)
        if product_answer is not None:
            context.prepared = product_answer
            return {}
    coffee = (
        context.slots.coffee if context.slots is not None else None
    ) or (extraction.history_slots.coffee if extraction is not None else None)
    if (
        context.intent in {CoffeeIntent.RECIPE_GUIDANCE, CoffeeIntent.BREWING_GUIDANCE}
        and extraction is not None
        and context.site_research is not None
        and context.site_research.guide_lookup.status != "not_requested"
        and (extraction.turn_relation == "slot_answer" or context.site_method_recheck)
        and coffee
        and context.slots is not None
        and context.slots.method_family
        and not product_guide_matches_method(context.site_research, context.slots.method_family)
    ):
        context.prepared = prepare_product_guide_limit_answer(
            context.request,
            context.site_research,
            coffee,
            context.slots.method_family,
        )
        return {}
    context.prepared = await prepare_brewing_answer(
        context.request,
        request_id=context.request_id,
        settings=context.settings,
        actor_id=context.actor_id,
        _skip_workflow=True,
        _retrieval_query_override=context.retrieval_query,
        _knowledge_topic=state.get("topic"),
        _resolved_slots=context.slots,
        _profile_preferences=(
            _profile_preferences(context.profile) if context.actor_id is not None else None
        ),
        _page_mode=context.page_mode.value if context.page_mode else None,
        _intent=context.intent,
        _ratio_action_intent=context.ratio_action_intent,
        _site_research=context.site_research,
    )
    return {}


def _route(state: AssistantState) -> Literal["follow_up", "retrieve"]:
    return "follow_up" if state.get("site_follow_up") or state.get("missing_slots") else "retrieve"


def build_assistant_graph(checkpointer: AsyncSqliteSaver | None = None):
    graph = StateGraph(AssistantState, context_schema=AssistantContext)
    graph.add_node("load_profile", _load_profile)
    graph.add_node("extract", _extract)
    graph.add_node("research_site", _research_site)
    graph.add_node("merge", _merge)
    graph.add_node("save_preferences", _save_preferences)
    graph.add_node("follow_up", _follow_up)
    graph.add_node("retrieve", _retrieve)
    graph.add_node("route", lambda state: {})
    graph.add_edge(START, "load_profile")
    graph.add_edge("load_profile", "extract")
    graph.add_edge("extract", "research_site")
    graph.add_edge("research_site", "merge")
    graph.add_edge("merge", "save_preferences")
    graph.add_edge("save_preferences", "route")
    graph.add_conditional_edges("route", _route, {"follow_up": "follow_up", "retrieve": "retrieve"})
    graph.add_edge("follow_up", END)
    graph.add_edge("retrieve", END)
    return graph.compile(checkpointer=checkpointer)


async def run_assistant_workflow(
    request: ChatRequest,
    settings: Settings,
    request_id: str | None,
    actor_id: str | None,
) -> Any:
    from app.services.assistant_checkpoints import open_assistant_graph

    persistent = bool(actor_id and request.conversation_id)
    graph = await open_assistant_graph(settings, persistent=persistent)
    config = None
    if actor_id and request.conversation_id:
        digest = sha256(request.conversation_id.encode("utf-8")).hexdigest()
        config = {"configurable": {"thread_id": f"{actor_id}:{digest}"}}
    context = AssistantContext(request=request, settings=settings, request_id=request_id, actor_id=actor_id)
    context.page_mode = resolve_page_mode(request)
    if config is None:
        await graph.ainvoke({}, context=context)
    else:
        await graph.ainvoke({}, config=config, context=context)
    return context.prepared

