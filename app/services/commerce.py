"""Native commerce proposals. Execution always belongs to the browser/store."""
import hashlib
import json
import math
import re
from typing import Literal
from pydantic import Field, ValidationError
from app.schemas import CommerceAction, CommerceContext, CommerceModel


class RatioArguments(CommerceModel):
    ratios: list[float] = Field(min_length=3, max_length=3)
    reason: str = Field(
        min_length=1,
        max_length=600,
        description=(
            "Explain why each changed bean ratio serves the user's taste goal. "
            "Name the bean, use its flavor notes from base_blend_page or current_byo, "
            "connect those notes to the goal, and show the percentage arithmetic. "
            "Do not give only a calculation or a generic balancing explanation."
        ),
    )
    revision: str = Field(min_length=1, max_length=200)


class SuggestedItem(CommerceModel):
    product_id: int = Field(gt=0)
    reason: str = Field(min_length=1, max_length=600)


class SuggestArguments(CommerceModel):
    items: list[SuggestedItem] = Field(min_length=1, max_length=4)


class CartArguments(CommerceModel):
    kind: Literal['product', 'byo']
    product_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=10)
    grind_type: str = Field(max_length=100)
    reason: str = Field(min_length=1, max_length=600)
    revision: str = Field(max_length=200)


ARGUMENT_MODELS = {'adjust_byo_ratio': RatioArguments, 'suggest_items': SuggestArguments, 'add_to_cart': CartArguments}
TOOLS = [{'type':'function','function':{'name':name,'description':description,'strict':True,'parameters':model.model_json_schema()}} for (name,model),description in zip(ARGUMENT_MODELS.items(),[
    'Apply a requested BYO ratio adjustment now. The page updates the sliders and shows the explanation and Undo. Ratios follow the exact order of beans in the current snapshot.',
    'Recommend up to four known catalog products.',
    'Propose adding an explicitly requested product or current BYO to the cart, pending store validation.'
])]

def required_ratio_tool(question, history, context, *, contextual_action=None):
    """Require user authorization before exposing the live blend tool.

    The workflow may supply a structured, history-aware action classification.
    Without one, this function retains explicit-request and immediate-offer
    fallbacks. Page content, evidence, and execution receipts never authorize.
    """
    if context is None or context.byo is None:
        return None
    text = question.strip().casefold().replace('’', "'")
    if re.search(r"\b(?:don't|do not|don't ever|no need to|without)\b|不要|唔好|不用", text):
        return None
    # Quoted examples are not imperatives.
    text = re.sub(r'"[^"\n]*"|“[^”\n]*”', '', text)
    verbs = r'(?:adjust|rebalance|change|update|set|apply|increase|decrease|reduce)'
    target = r'(?:my blend|the blend|my recipe|the recipe|the ratios?|my ratios?|the proportions?|(?:this|that)\s+(?:blend|recipe|ratio|proportion))\b'
    clause = r'(?:^|[.!?;,]\s*|\b(?:and|then)\s+)(?:(?:please|can you|could you|would you|will you|help me)\s+)*'
    explicit = re.search(
        clause + verbs + r'\s+' + target, text,
    ) or re.search(
        clause + r'make\s+(?:it|this|that)\s+[^.!?;]*\b(?:sour\w*|sweet\w*|rich\w*|bright\w*|fruity|complex|smooth\w*|bold\w*|balanced)\b', text,
    ) or re.search(
        clause + r'make\s+' + target + r'[^.!?;]*\b(?:sour\w*|sweet\w*|rich\w*|bright\w*|fruity|complex|smooth\w*|bold\w*|balanced)\b', text,
    ) or re.search(r'(?:幫我|帮我|請|请)(?:直接|立即|稍微)?(?:調|调|改|增加|減少|减少)', text)
    if explicit:
        return 'adjust_byo_ratio'
    if re.fullmatch(r'(?:yes(?: please)?|please do|go ahead|apply it|好|可以|好呀|可以呀)[.!！。\s]*', text) and history:
        last = history[-1]
        proposal = last.content.casefold()
        if last.role == 'assistant' and 'storefront action result:' not in proposal:
            asked_to_apply = bool(
                re.search(r'(?:would you like|shall i|want me to|do you want).*(?:adjust|apply|change).*(?:ratio|blend|proportion)', proposal, re.S)
                or re.search(r'(?:要|想).*(?:套用|調整|调整|比例)', proposal)
            )
            proposed_then_invited = (
                len(re.findall(r'\b\d{1,3}(?:\.\d+)?\s*%', proposal)) >= 2
                and bool(re.search(
                    r"\b(?:i propose|proposed adjustment|i recommend|let'?s apply|apply these changes|here is my proposal)\b|(?:我建議|我建议|建議調整|建议调整|套用以下調整|套用以下调整)",
                    proposal,
                ))
            )
            if asked_to_apply or proposed_then_invited:
                return 'adjust_byo_ratio'
    if contextual_action is not None:
        return 'adjust_byo_ratio' if contextual_action in {'explicit_request', 'accept_proposal'} else None
    return None


def pending_cart_clarification(question, history):
    """Do not let a generic add/yes silently choose an option just requested."""
    if not history or history[-1].role != 'assistant':
        return None
    if not re.search(r'\bwhich\s+(?:colou?r|option|variant|size)\b', history[-1].content, re.I):
        return None
    text = question.strip().casefold().rstrip(' .!?')
    generic_add = re.fullmatch(r'(?:please\s+)?(?:add|put)\s+(?:them|both|these|those)(?:\s+items|\s+products)?\s+(?:in|into|to)\s+(?:my|the)\s+cart(?:\s+now)?', text)
    if not generic_add and text not in {'yes', 'yes please', 'go ahead', 'please do'}:
        return None
    return 'Which color or option would you like? Please choose one so I can add the exact requested items to your cart.'


def _field(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def validate_actions(calls, context: CommerceContext, errors: list[str] | None = None) -> list[CommerceAction]:
    """An invalid batch yields no proposals, including otherwise valid mutations."""
    def reject(code):
        if errors is not None:
            errors.append(code)
        return []

    if not isinstance(calls, list) or len(calls) > 3:
        return reject('invalid_batch')
    catalog = {item.id:item for item in context.catalog}
    actions = []
    mutations = []
    try:
        for index, call in enumerate(calls):
            function = _field(call, 'function')
            name = _field(function, 'name')
            raw = _field(function, 'arguments')
            if name not in ARGUMENT_MODELS or not isinstance(raw, str) or len(raw) > 8000:
                return reject('unknown_tool_or_invalid_arguments')
            args = ARGUMENT_MODELS[name].model_validate(json.loads(raw))
            byo = context.byo
            if name == 'suggest_items':
                if any(item.product_id not in catalog for item in args.items): return reject('unknown_catalog_product')
            elif name == 'adjust_byo_ratio':
                mutations.append(('ratio', None))
                if not byo: return reject('byo_unavailable')
                if args.revision != byo.revision: return reject('revision_mismatch')
                active = [i for i, bean in enumerate(byo.beans) if bean.name.strip()]
                if not active or not math.isclose(sum(args.ratios), 100, rel_tol=0, abs_tol=1e-7): return reject('ratios_must_total_100')
                if any(args.ratios[i] != 0 for i in range(3) if i not in active): return reject('unnamed_slots_must_be_zero')
                if len(active) == 1:
                    if args.ratios[active[0]] != 100: return reject('single_bean_must_be_100')
                elif any(args.ratios[i] < byo.min - 1e-10 or args.ratios[i] > byo.max + 1e-10 for i in active): return reject('ratios_outside_min_max')
            else:
                mutations.append((args.kind, args.product_id))
                if args.kind == 'byo':
                    if not byo or args.product_id != byo.product_id or args.revision != byo.revision or args.quantity != 1 or args.grind_type != byo.grind_type or not byo.grind_type: return reject('byo_cart_selections_mismatch')
                else:
                    product = catalog.get(args.product_id)
                    # The operation ID is not a product revision. Some tool
                    # models copy it into the required field; discard only that
                    # harmless value while still rejecting stale revisions.
                    if args.revision == context.operation_id:
                        args.revision = ''
                    if not product or not product.can_add or args.revision or args.grind_type not in product.grind_options: return reject('product_cart_selections_invalid')
            action_id = hashlib.sha256(f'{context.operation_id}:{index}'.encode()).hexdigest()
            actions.append(CommerceAction(id=action_id,name=name,arguments=args.model_dump()))
    except ValidationError as exc:
        # Only schema paths/types, never user values or provider output, enter logs.
        detail = ','.join('.'.join(map(str, error['loc'])) + ':' + error['type'] for error in exc.errors(include_input=False)[:5])
        return reject('argument_schema:' + detail)
    except (ValueError, TypeError, KeyError):
        return reject('invalid_argument_json')
    if len(mutations) > 1:
        if any(kind != 'product' for kind, _ in mutations): return reject('only_one_mutation_allowed')
        if len({product_id for _, product_id in mutations}) != len(mutations): return reject('duplicate_cart_product')
    return actions

