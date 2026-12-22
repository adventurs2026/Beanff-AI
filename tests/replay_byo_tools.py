"""Opt-in real-provider replay: python tests/replay_byo_tools.py --model <catalog-id> (never adds to a cart)."""
import asyncio
import argparse
import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.schemas import ChatRequest
from app.services.assistant import prepare_brewing_answer, answer_commerce_prepared
from app.services.llm import LLMProviderError
from app.settings import get_settings


def local_api_request(api_url):
    """Build an authenticated local request without exposing the credentials."""
    endpoint = api_url.rstrip('/') + '/assistant/chat'
    parsed = urlsplit(endpoint)
    if (parsed.scheme != 'http' or parsed.hostname not in ('localhost', '127.0.0.1')
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError('--api requires a local HTTP backend base URL without credentials, a query, or a fragment.')
    credentials = {name: os.environ.get(name, '').strip()
                   for name in ('BEANFF_ADMIN_SESSION', 'BEANFF_ADMIN_CSRF')}
    missing = [name for name, value in credentials.items() if not value]
    if missing:
        raise ValueError('The --api replay requires ' + ' and '.join(missing)
                         + ' from the same signed-in local admin session; no request was sent.')
    if any(not re.fullmatch(r'[A-Za-z0-9_-]+', value) for value in credentials.values()):
        raise ValueError('BEANFF_ADMIN_SESSION and BEANFF_ADMIN_CSRF must contain only their raw token values.')
    return endpoint, {
        'Cookie': 'beanff_admin_session=' + credentials['BEANFF_ADMIN_SESSION'],
        'X-CSRF-Token': credentials['BEANFF_ADMIN_CSRF'],
        'Origin': f'{parsed.scheme}://{parsed.netloc}',
    }


def replay_request(model, confirmed=False):
    history = [
        {"role": "user", "content": "分析一下"},
        {"role": "assistant", "content": "你的配方比例是：巴西 50% + 埃塞俄比亞 30% + 哥倫比亞 20%。巴西提供巧克力和可可，埃塞提供柑橘和黑醋栗，哥倫比亞提供茉莉和蜂蜜。"},
    ]
    if confirmed:
        history += [
            {"role": "user", "content": "可以幫我調酸甜口一點嗎?"},
            {"role": "assistant", "content": "New Ratio Suggestion: Ethiopia Yirgacheffe: 40% (up from 30%), Colombia: 30% (up from 20%), Brazil: 30% (down from 50%). Would you like me to apply this new ratio to your blend?"},
        ]
    return ChatRequest(model=model, question="yes" if confirmed else "可以幫我調酸甜口一點嗎?", locale="en_US", history=history,
        page_context={"title":"Build Your Own Blend", "url":"https://beanff.com/byo/", "content":"Brazil 50%, Ethiopia 30%, Colombia 20%. Adjust your blend. The three always add up to 100%."},
        commerce_context={"operation_id":"replay-byo-yes" if confirmed else "replay-byo-direct", "catalog":[], "byo":{
            "revision":"ef934ba2-522d-41cd-bdfd-baba01f96fa2:3", "product_id":42, "product_name":"Everyday",
            "ratios":[50,30,20], "beans":[{"name":"Brazil","description":"Chocolate, cocoa"},{"name":"Ethiopia","description":"Citrus, blackcurrant"},{"name":"Colombia","description":"Jasmine, honey"}],
            "min":8, "max":75, "blend_name":"Morning", "grind_type":"Whole bean", "upgrade_option":"none",
        }})


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True, help='Exact OpenRouter catalog model ID; no default')
    parser.add_argument('--scenario', choices=['direct', 'yes', 'repeated-yes', 'analysis', 'declined', 'missing-byo', 'unselected-grind'], default='direct')
    parser.add_argument('--yes', action='store_true')
    parser.add_argument('--api', help='Optional local backend base URL, e.g. http://localhost:8080/api/v1; requires BEANFF_ADMIN_SESSION and BEANFF_ADMIN_CSRF')
    args = parser.parse_args()
    api_request = None
    if args.api:
        try:
            api_request = local_api_request(args.api)
        except ValueError as exc:
            parser.error(str(exc))
    scenario = 'yes' if args.yes else args.scenario
    confirmed = scenario in ('yes', 'repeated-yes', 'declined')
    request = replay_request(args.model, confirmed)
    if scenario == 'repeated-yes':
        from app.schemas import ChatMessage
        request.history.extend([ChatMessage(role='user', content='yes'), request.history[-1]])
    if scenario == 'analysis': request.question = '分析一下，先不要改比例'
    if scenario == 'declined': request.question = '不要改，只解釋一下'
    if scenario == 'missing-byo': request.commerce_context.byo = None
    if scenario == 'unselected-grind':
        request.commerce_context.byo.grind_type = ''
        request.commerce_context.byo.blend_name = ''
    try:
        if args.api:
            import httpx
            from app.schemas import ChatResponse
            async with httpx.AsyncClient(timeout=150) as client:
                endpoint, headers = api_request
                http_response = await client.post(endpoint, headers=headers, json=request.model_dump())
                http_response.raise_for_status()
                response = ChatResponse.model_validate(http_response.json())
        else:
            with patch('app.services.assistant.get_search_index', side_effect=RuntimeError('replay omits unrelated retrieval')):
                prepared = await prepare_brewing_answer(request)
            response = await answer_commerce_prepared(prepared, get_settings())
    except LLMProviderError as exc:
        print(json.dumps({"provider_error":exc.code})); return 2
    actions = response.actions
    print(json.dumps({'scenario':scenario, **response.model_dump()}, ensure_ascii=False, indent=2))
    if scenario in ('analysis', 'declined', 'missing-byo'):
        return 0 if not actions else 1
    valid = len(actions) == 1 and actions[0].name == 'adjust_byo_ratio'
    if valid:
        valid = actions[0].arguments['revision'] == request.commerce_context.byo.revision
        valid = valid and any('\u3400' <= char <= '\u9fff' for char in actions[0].arguments['reason'])
        if confirmed: valid = valid and actions[0].arguments['ratios'] == [30,40,30]
    return 0 if valid else 1


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(asyncio.run(main()))
