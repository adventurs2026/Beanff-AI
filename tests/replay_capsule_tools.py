"""Live regression for multi-turn BYO follow-ups. Never executes store actions."""
import asyncio
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.schemas import ChatMessage
from app.services.assistant import prepare_brewing_answer, answer_commerce_prepared
from app.settings import get_settings
from replay_byo_tools import replay_request


def capsule_request(model, stage='machine'):
    request = replay_request(model)
    turns = [
        ('user', 'how is it taste'),
        ('assistant', 'Balanced everyday blend: Brazil chocolate/cocoa, Ethiopia Yirgacheffe orange/blackcurrant, Colombia jasmine/honey.'),
        ('user', 'can you make it a little bit sour and rich'),
        ('assistant', "I've prepared the requested action for validation."),
        ('assistant', 'Storefront action result: Blend adjusted: Brazil 50% to 40%, Ethiopia Yirgacheffe 30% to 40%, Colombia 20% to 20%. Increased Ethiopia for brightness and kept Brazil for richness.'),
        ('user', 'i like the one with complicated favour, help me adjust it'),
        ('assistant', "I've prepared the requested action for validation."),
        ('assistant', 'Storefront action result: Blend adjusted: Brazil 40% to 30%, Ethiopia Yirgacheffe 40% to 50%, Colombia 20% to 20%. More layered fruit and floral complexity.'),
    ]
    question = 'if i use nespresso machine to brew it, should the ratio change? help me figure it out and adjust it'
    if stage != 'machine':
        turns.extend([('user', question), ('assistant', 'For a more balanced capsule-style cup, increase Brazil and decrease Ethiopia. Would you like me to adjust the ratios now to better balance that complicated profile for a capsule-style brew?')])
        question = 'yes please'
    if stage == 'retry':
        turns.extend([('user', 'yes please'), ('assistant', "I've prepared the requested action for validation.\n\nStorefront action result: Blend adjusted: Brazil 30% to 35%, Ethiopia Yirgacheffe 50% to 45%, Colombia 20% to 20%. More body to anchor the bright fruity notes.")])
        question = 'adjust it'
    request.question = question
    request.history = [ChatMessage(role=role, content=content) for role, content in turns]
    request.commerce_context.byo.ratios = [30,50,20]
    request.commerce_context.byo.beans[1].name = 'Ethiopia Yirgacheffe'
    request.commerce_context.operation_id = 'capsule-' + stage
    request.page_context.content = 'Current blend: Brazil 30%, Ethiopia Yirgacheffe 50%, Colombia 20%. Editable bean ratio sliders.'
    return request


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True, help='Exact OpenRouter catalog model ID; no default')
    parser.add_argument('stage', nargs='?', default='machine', choices=['machine', 'yes', 'retry'])
    args = parser.parse_args()
    request = capsule_request(args.model, args.stage)
    prepared = await prepare_brewing_answer(request)
    response = await answer_commerce_prepared(prepared, get_settings())
    print(json.dumps(response.model_dump(), ensure_ascii=False, indent=2))
    assert len(response.actions) == 1 and response.actions[0].name == 'adjust_byo_ratio', 'No actual ratio tool call'
    assert response.actions[0].arguments['ratios'] != request.commerce_context.byo.ratios, 'No actual ratio change'
    assert 'Storefront action result:' not in response.answer


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    asyncio.run(main())
