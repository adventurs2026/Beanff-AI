import unittest
from unittest.mock import AsyncMock, patch

from app.schemas import ChatMessage
from app.services.assistant import prepare_brewing_answer, answer_commerce_prepared
from app.settings import Settings
from test_commerce import request, call
from model_fixtures import MODEL, configure_models


class ActionExecutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        configure_models(self)

    async def prepare(self, question, history=None, catalog=None):
        payload = request()
        payload.question = question
        payload.history = history or []
        if catalog is not None:
            payload.commerce_context.catalog = catalog
        with patch('app.services.assistant.get_search_index', side_effect=RuntimeError('offline')):
            return await prepare_brewing_answer(payload)

    async def test_explicit_machine_adjustment_requires_a_native_call_and_repairs_text_only(self):
        prepared = await self.prepare('if i use nespresso machine to brew it, should the ratio change? help me figure it out and adjust it')
        native = call('adjust_byo_ratio', {'ratios': [35,45,20], 'reason': 'More body', 'revision': 'rev1'})
        with patch('app.services.assistant.complete_with_tools', new=AsyncMock(side_effect=[('Storefront action result: Blend adjusted.', []), ('Done!', [native])])) as model:
            response = await answer_commerce_prepared(prepared, Settings())
        self.assertEqual(len(response.actions), 1)
        self.assertEqual(model.call_args.kwargs['tool_choice'], 'auto')
        self.assertEqual([attempt.kwargs['model'] for attempt in model.call_args_list], [MODEL, MODEL])
        self.assertNotIn('Done!', response.answer)

    async def test_missing_calls_never_present_fabricated_success(self):
        prepared = await self.prepare('adjust it')
        with patch('app.services.assistant.complete_with_tools', new=AsyncMock(return_value=("I've prepared the requested action for validation. Storefront action result: Blend adjusted.", []))) as model:
            response = await answer_commerce_prepared(prepared, Settings())
        self.assertEqual(model.await_count, 2)
        self.assertEqual(response.actions, [])
        self.assertNotIn('Blend adjusted', response.answer)
        self.assertIn('Nothing was changed', response.answer)

    async def test_receipts_are_not_assistant_messages_even_for_old_clients(self):
        prepared = await self.prepare('adjust it', [
            ChatMessage(role='assistant', content='Storefront action result: Blend adjusted: 40/40/20'),
            ChatMessage(role='assistant', content="I've prepared it.\nStorefront action result: Blend adjusted: 35/45/20"),
        ])
        assistant_messages = [row['content'] for row in prepared.messages if row['role'] == 'assistant']
        self.assertFalse(any('Storefront action result:' in text for text in assistant_messages))

    async def test_explicit_action_uses_focused_tool_context_without_brewing_evidence(self):
        prepared = await self.prepare('adjust it')
        self.assertNotIn('Retrieved evidence:', str(prepared.messages))
        self.assertNotIn('User-selected page context', str(prepared.messages))
        self.assertIn('current_byo', str(prepared.messages))

    async def test_unchanged_ratios_do_not_count_as_an_adjustment(self):
        prepared = await self.prepare('adjust it')
        same = call('adjust_byo_ratio', {'ratios': [40,30,30], 'reason': 'Maintain the current blend', 'revision': 'rev1'})
        changed = call('adjust_byo_ratio', {'ratios': [35,45,20], 'reason': 'More fruit', 'revision': 'rev1'})
        with patch('app.services.assistant.complete_with_tools', new=AsyncMock(side_effect=[('', [same]), ('', [changed])])) as model:
            response = await answer_commerce_prepared(prepared, Settings())
        self.assertEqual(model.await_count, 2)
        self.assertEqual(response.actions[0].arguments['ratios'], [35,45,20])

    async def test_yes_for_pending_proposal_requires_tool_but_analysis_does_not(self):
        proposal = [ChatMessage(role='assistant', content='Would you like me to adjust the ratios now for a capsule-style brew?')]
        for question, history, expected in [
            ('yes please', proposal, 'adjust_byo_ratio'),
            ('how is it taste', [], None), ('should the ratio change?', [], None),
            ('how do I adjust it?', [], None), ('do not adjust it', [], None),
            ('if I adjust it, what happens?', [], None),
            ('make it shorter', [], None),
            ('change the grind size', [], None),
            ('can you make it a little bit sour and rich', [], 'adjust_byo_ratio'),
            ('i like the one with complicated favour, help me adjust it', [], 'adjust_byo_ratio'),
            ('yes', [ChatMessage(role='assistant', content='Would you like to add this to cart?')], None),
            ('yes', [ChatMessage(role='assistant', content='Storefront action result: Blend adjusted.')], None),
            ('可以幫我調酸甜口一點嗎?', [], 'adjust_byo_ratio'),
        ]:
            with self.subTest(question=question):
                prepared = await self.prepare(question, history)
                self.assertEqual(prepared.required_tool, expected)

    async def test_add_them_after_unanswered_color_question_asks_for_selection(self):
        history = [
            ChatMessage(role='user', content='Help me choose a dripper and filters.'),
            ChatMessage(role='assistant', content='I recommend a V60 dripper and paper filters. Which color dripper do you prefer: Canyon, Juniper, or Pink?'),
        ]
        prepared = await self.prepare('add them into my cart', history)
        self.assertIsNotNone(prepared.no_evidence)
        self.assertIn('color', prepared.no_evidence.answer.lower())
        self.assertEqual(prepared.no_evidence.actions, [])
        selected = await self.prepare('Canyon', history + [
            ChatMessage(role='user', content='add them into my cart'),
            ChatMessage(role='assistant', content=prepared.no_evidence.answer),
        ])
        self.assertIsNone(selected.no_evidence)

    async def test_selected_variant_can_prepare_two_requested_cart_items(self):
        catalog = request().commerce_context.catalog
        catalog[0].name = 'V60 Dripper - Canyon'
        catalog.append(catalog[0].model_copy(update={'id': 8, 'name': 'V60 Paper Filters', 'grind_options': ['']}))
        history = [
            ChatMessage(role='user', content='Add the dripper and filters to my cart.'),
            ChatMessage(role='assistant', content='Which color dripper do you prefer?'),
        ]
        prepared = await self.prepare('Canyon', history, catalog)
        dripper = call('add_to_cart', {'kind':'product','product_id':7,'quantity':1,'grind_type':'whole','reason':'Requested dripper','revision':''})
        filters = call('add_to_cart', {'kind':'product','product_id':8,'quantity':1,'grind_type':'','reason':'Requested filters','revision':''})
        with patch('app.services.assistant.complete_with_tools', new=AsyncMock(return_value=('Added both to your cart.', [dripper, filters]))) as model:
            response = await answer_commerce_prepared(prepared, Settings())
        self.assertEqual([action.arguments['product_id'] for action in response.actions], [7, 8])
        self.assertEqual(model.await_count, 1)
        self.assertEqual(response.answer, 'Preparing your cart items. The results will appear below.')
