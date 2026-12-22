import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from app.schemas import ChatRequest
from app.services import commerce
from model_fixtures import MODEL, configure_models, settings


def request():
    return ChatRequest(model=MODEL, question='Adjust my blend', commerce_context={'operation_id':'operation-123', 'catalog':[{'id':7,'name':'Coffee','price':'20','currency':'USD','url':'https://example.com','description':'Chocolate','can_add':True,'grind_options':['whole']}], 'byo':{'revision':'rev1','product_id':9,'product_name':'Blend','ratios':[40,30,30],'beans':[{'name':'A','description':'sweet'}]*3,'min':10,'max':80,'blend_name':'Mine','grind_type':'whole','upgrade_option':''}})


def call(name,args):
    return {'function':{'name':name,'arguments':json.dumps(args)}}


class CommerceTests(unittest.TestCase):
    def test_context_is_preserved_and_actions_default_empty(self):
        self.assertIsNotNone(request().commerce_context)

    def test_ratio_validated_and_ids_stable(self):
        args={'ratios':[40,40,20],'reason':'Sweeter','revision':'rev1'}
        a=commerce.validate_actions([call('adjust_byo_ratio',args)],request().commerce_context)
        self.assertEqual(a[0].arguments,args)
        self.assertEqual(a,commerce.validate_actions([call('adjust_byo_ratio',args)],request().commerce_context))

    def test_invalid_batches_fail_closed(self):
        ratio={'ratios':[40,40,20],'reason':'Sweeter','revision':'rev1'}
        bad=[call('adjust_byo_ratio',{**ratio,'ratios':[90,5,5]}),call('adjust_byo_ratio',{**ratio,'revision':'old'}),call('suggest_items',{'items':[{'product_id':999,'reason':'Nice'}]}),call('add_to_cart',{'kind':'product','product_id':7,'quantity':1,'grind_type':'invalid','reason':'Requested','revision':''}),{'function':{'name':'add_to_cart','arguments':'broken'}}]
        for item in bad:
            with self.subTest(item=item): self.assertEqual(commerce.validate_actions([item],request().commerce_context),[])
        self.assertEqual(commerce.validate_actions([call('adjust_byo_ratio',ratio)]*2,request().commerce_context),[])

    def test_product_and_byo_cart_constraints(self):
        args={'kind':'product','product_id':7,'quantity':2,'grind_type':'whole','reason':'Requested','revision':''}
        self.assertEqual(len(commerce.validate_actions([call('add_to_cart',args)],request().commerce_context)),1)
        copied_operation = commerce.validate_actions([call('add_to_cart',{**args,'revision':'operation-123'})],request().commerce_context)
        self.assertEqual(copied_operation[0].arguments['revision'], '')
        for extra in ({'quantity':True},{'quantity':11},{'revision':'stale'},{'kind':'byo','product_id':9,'revision':'rev1','quantity':2}):
            self.assertEqual(commerce.validate_actions([call('add_to_cart',{**args,**extra})],request().commerce_context),[])

    def test_distinct_products_can_be_added_together_but_other_mutations_cannot(self):
        context = request().commerce_context
        context.catalog.append(context.catalog[0].model_copy(update={'id': 8, 'name': 'Paper filters'}))
        first = {'kind':'product','product_id':7,'quantity':1,'grind_type':'whole','reason':'Requested','revision':''}
        second = {**first, 'product_id': 8}
        actions = commerce.validate_actions([call('add_to_cart',first), call('add_to_cart',second)], context)
        self.assertEqual([action.arguments['product_id'] for action in actions], [7, 8])
        self.assertEqual(commerce.validate_actions([call('add_to_cart',first)] * 2, context), [])
        ratio = {'ratios':[40,40,20],'reason':'Sweeter','revision':'rev1'}
        self.assertEqual(commerce.validate_actions([call('add_to_cart',first), call('adjust_byo_ratio',ratio)], context), [])


class NativeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        configure_models(self)

    async def test_native_tools_used(self):
        from app.services.llm import complete_with_tools
        from app.settings import Settings
        response=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None,tool_calls=[call('suggest_items',{'items':[{'product_id':7,'reason':'Sweet'}]})]))])
        with patch('app.services.llm.acompletion',new=AsyncMock(return_value=response)) as mocked:
            text,calls=await complete_with_tools([{'role':'user','content':'suggest'}],settings(),commerce.TOOLS,model=MODEL)
        self.assertEqual(len(calls),1)
        self.assertEqual(mocked.call_args.kwargs['tool_choice'],'auto')
        self.assertEqual(len(mocked.call_args.kwargs['tools']),3)

    async def test_commerce_survives_search_failure(self):
        from app.services.assistant import prepare_brewing_answer
        with patch('app.services.assistant.get_search_index',side_effect=RuntimeError('offline')):
            prepared=await prepare_brewing_answer(request())
        self.assertIsNone(prepared.no_evidence)
        self.assertIsNotNone(prepared.commerce_context)

    async def test_required_ratio_tool_receives_enabled_approved_knowledge(self):
        from app.services.assistant import prepare_brewing_answer
        from app.knowledge.store import Store
        from app.settings import Settings
        with tempfile.TemporaryDirectory() as directory:
            base = Settings(_env_file=None, knowledge_source_dir=Path(directory))
            store = Store(base.knowledge_source_dir)
            source = store.upload('blend.txt', b'For a sweeter blend, increase the chocolate-toned bean.')
            unit = source['units'][0]
            source = store.label(source['id'], unit['id'], source['revision'], unit['content'],
                                 ['tweaking'], 'approved', 'Reviewed')
            row = {'document_id': f'managed-{source["id"]}-{unit["id"]}-0',
                   'document_type': 'handbook_section', 'title': 'Blend guidance',
                   'content': unit['content'], 'source_id': source['id'],
                   'assistant_eligible': True, 'review_status': 'approved',
                   'knowledge_topics': ['tweaking'],
                   'metadata': {'source_revision': source['revision'], 'unit_id': unit['id']}}
            with patch('app.services.assistant.get_search_index'), \
                 patch('app.services.assistant.search_index', return_value={'hits': [row]}):
                prepared = await prepare_brewing_answer(request(), settings=base)
            self.assertEqual(prepared.required_tool, 'adjust_byo_ratio')
            self.assertIn(unit['content'], prepared.messages[-1]['content'])
            self.assertIn(row['document_id'], prepared.messages[-1]['content'])
            self.assertNotIn(unit['content'], prepared.messages[0]['content'])
            self.assertEqual(list(prepared.evidence_by_id), [row['document_id']])

    async def test_disabled_or_changed_managed_source_is_not_used_before_reindex(self):
        from app.services.assistant import prepare_brewing_answer
        from app.knowledge.store import Store
        from app.settings import Settings
        with tempfile.TemporaryDirectory() as directory:
            base = Settings(_env_file=None, knowledge_source_dir=Path(directory))
            store = Store(base.knowledge_source_dir)
            source = store.upload('brew.txt', b'Use fresh water for brewing.')
            unit = source['units'][0]
            source = store.label(source['id'], unit['id'], source['revision'], unit['content'],
                                 ['brewing'], 'approved', 'Reviewed')
            row = {'document_id': f'managed-{source["id"]}-{unit["id"]}-0',
                   'document_type': 'handbook_section', 'title': 'Brew guidance',
                   'content': unit['content'], 'source_id': source['id'],
                   'assistant_eligible': True, 'review_status': 'approved',
                   'metadata': {'source_revision': source['revision'], 'unit_id': unit['id']}}
            with patch('app.services.assistant.get_search_index'), \
                 patch('app.services.assistant.search_index', return_value={'hits': [row]}):
                before = await prepare_brewing_answer(ChatRequest(model=MODEL, question='How should I brew?'), settings=base)
                self.assertIn(row['document_id'], before.evidence_by_id)
                source = store.update(source['id'], source['revision'], enabled=False)
                disabled = await prepare_brewing_answer(ChatRequest(model=MODEL, question='How should I brew?'), settings=base)
                self.assertEqual(disabled.evidence_by_id, {})
                self.assertIsNotNone(disabled.no_evidence)
                source = store.update(source['id'], source['revision'], enabled=True)
                changed = await prepare_brewing_answer(ChatRequest(model=MODEL, question='How should I brew?'), settings=base)
                self.assertEqual(changed.evidence_by_id, {})
                self.assertIsNotNone(changed.no_evidence)

    async def test_automatic_tool_call_and_reply_share_retrieved_knowledge(self):
        from app.services.assistant import answer_brewing_question
        payload = request()
        payload.question = 'Suggest a coffee with a chocolate note'
        row = {'document_id': 'seed-chocolate', 'document_type': 'flavor_term',
               'title': 'Chocolate note', 'content': 'Chocolate notes are associated with sweetness.',
               'assistant_eligible': True}
        native = call('suggest_items', {'items': [{'product_id': 7, 'reason': 'Chocolate note [seed-chocolate]'}]})
        with patch('app.services.assistant.get_search_index'), \
             patch('app.services.assistant.search_index', return_value={'hits': [row]}), \
             patch('app.services.assistant.complete_with_tools', new=AsyncMock(return_value=('Try this coffee [seed-chocolate].', [native]))) as provider:
            response = await answer_brewing_question(payload)
        self.assertIn(row['content'], str(provider.call_args.args[0]))
        self.assertEqual(response.citations[0].document_id, row['document_id'])
        self.assertEqual(response.actions[0].name, 'suggest_items')

    async def test_stale_hits_do_not_hide_lower_ranked_enabled_knowledge(self):
        from app.services.assistant import prepare_brewing_answer
        from app.knowledge.store import Store
        from app.settings import Settings
        with tempfile.TemporaryDirectory() as directory:
            base = Settings(_env_file=None, knowledge_source_dir=Path(directory), assistant_top_k=1)
            store = Store(base.knowledge_source_dir)
            source = store.upload('stale.txt', b'Stale brewing advice.')
            source = store.update(source['id'], source['revision'], enabled=False)
            stale = {'document_id': f'managed-{source["id"]}-unit-0', 'source_id': source['id'],
                     'assistant_eligible': True, 'review_status': 'approved',
                     'metadata': {'unit_id': 'unit', 'source_revision': source['revision'] - 1},
                     'document_type': 'handbook_section', 'title': 'Stale', 'content': 'Old.'}
            live = {'document_id': 'seed-live', 'document_type': 'principle',
                    'title': 'Live', 'content': 'Use fresh water.', 'assistant_eligible': True}
            def search(_index, _query, options):
                return {'hits': [stale, live][:options['limit']]}
            with patch('app.services.assistant.get_search_index'), \
                 patch('app.services.assistant.search_index', side_effect=search):
                prepared = await prepare_brewing_answer(ChatRequest(model=MODEL, question='How to brew?'), settings=base)
            self.assertEqual(list(prepared.evidence_by_id), ['seed-live'])
            self.assertIn('Use fresh water.', prepared.messages[-1]['content'])

class TransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        configure_models(self)

    async def test_complete_event_alone_carries_actions(self):
        from app.routers.assistant import _stream_events
        from app.services.assistant import PreparedAnswer
        from app.schemas import ChatResponse, CommerceAction
        from app.settings import Settings
        action=CommerceAction(id='a',name='suggest_items',arguments={'items':[{'product_id':7,'reason':'Sweet'}]})
        prepared=PreparedAnswer(model=MODEL,messages=[],evidence_by_id={},no_evidence=None,commerce_context=request().commerce_context)
        with patch('app.routers.assistant.answer_commerce_prepared',new=AsyncMock(return_value=ChatResponse(answer='Suggestion',actions=[action]))):
            events=[event async for event in _stream_events(prepared,Settings(),'request')]
        self.assertNotIn('actions',events[0])
        self.assertIn('"actions": [{',events[1])

    async def test_brewing_still_reports_search_failure(self):
        from app.services.assistant import prepare_brewing_answer
        from app.services.llm import LLMProviderError
        with patch('app.services.assistant.get_search_index',side_effect=RuntimeError('offline')):
            with self.assertRaises(LLMProviderError):
                await prepare_brewing_answer(ChatRequest(model=MODEL,question='brew'))

    async def test_json_propagates_native_proposals(self):
        from app.services.assistant import answer_brewing_question
        from app.schemas import ChatResponse
        calls=[call('suggest_items',{'items':[{'product_id':7,'reason':'Sweet'}]})]
        payload=request()
        payload.question='Suggest a coffee'
        with patch('app.services.assistant.get_search_index',side_effect=RuntimeError('offline')), patch('app.services.assistant.complete_with_tools',new=AsyncMock(return_value=('',calls))):
            response=await answer_brewing_question(payload)
        self.assertEqual(response.actions[0].name,'suggest_items')
        self.assertIn('validation',response.answer)

class ContextBoundsTests(unittest.TestCase):
    def test_unbounded_grind_strings_are_rejected(self):
        from pydantic import ValidationError
        payload=request().model_dump()
        payload['commerce_context']['catalog'][0]['grind_options']=['x'*101]
        with self.assertRaises(ValidationError): ChatRequest.model_validate(payload)

    def test_input_ratio_bounds_are_rejected(self):
        from pydantic import ValidationError
        payload=request().model_dump()
        payload['commerce_context']['byo']['ratios']=[101.,0.,-1.]
        with self.assertRaises(ValidationError): ChatRequest.model_validate(payload)

class ActiveSlotsTests(unittest.TestCase):
    def test_inactive_slots_zero_and_single_active_100(self):
        context=request().commerce_context
        context.byo.beans[1].name=''
        context.byo.beans[2].name=' '
        for ratios,expected in [([100,0,0],1),([80,20,0],0),([0,0,100],0)]:
            self.assertEqual(len(commerce.validate_actions([call('adjust_byo_ratio',{'ratios':ratios,'reason':'Requested','revision':'rev1'})],context)),expected)

    def test_two_active_slots_apply_bounds_only_to_named_slots(self):
        context=request().commerce_context
        context.byo.beans[1].name=''
        for ratios,expected in [([60,0,40],1),([90,0,10],0),([50,10,40],0)]:
            self.assertEqual(len(commerce.validate_actions([call('adjust_byo_ratio',{'ratios':ratios,'reason':'Requested','revision':'rev1'})],context)),expected)

    def test_merchandise_empty_grind_choice_is_valid(self):
        context=request().commerce_context
        context.catalog[0].grind_options=['']
        args={'kind':'product','product_id':7,'quantity':1,'grind_type':'','reason':'Requested','revision':''}
        self.assertEqual(len(commerce.validate_actions([call('add_to_cart',args)],context)),1)


class InvalidOutputTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_ratio_is_repaired_before_returning_any_action(self):
        from app.services.assistant import PreparedAnswer, answer_commerce_prepared
        from app.settings import Settings
        prepared=PreparedAnswer(model=MODEL,messages=[{'role':'user','content':'Make my blend brighter'}],evidence_by_id={},no_evidence=None,commerce_context=request().commerce_context)
        invalid=call('adjust_byo_ratio',{'ratios':[30,40,30],'reason':'Brighter','revision':'old'})
        valid=call('adjust_byo_ratio',{'ratios':[30,40,30],'reason':'Brighter','revision':'rev1'})
        with patch('app.services.assistant.complete_with_tools',new=AsyncMock(side_effect=[('Done!', [invalid]), ('', [valid])])) as provider:
            response=await answer_commerce_prepared(prepared,Settings())
        self.assertEqual(len(response.actions),1)
        self.assertEqual(response.actions[0].arguments['revision'],'rev1')
        self.assertNotIn('Done!',response.answer)
        repair_messages=provider.call_args.args[0]
        self.assertIn('revision_mismatch',str(repair_messages))
        self.assertEqual([attempt.kwargs['model'] for attempt in provider.call_args_list], [MODEL, MODEL])

    async def test_invalid_batch_retry_is_bounded_and_reports_no_change(self):
        from app.services.assistant import PreparedAnswer, answer_commerce_prepared
        from app.settings import Settings
        prepared=PreparedAnswer(model=MODEL,messages=[],evidence_by_id={},no_evidence=None,commerce_context=request().commerce_context)
        with patch('app.services.assistant.complete_with_tools',new=AsyncMock(return_value=('Done!', [call('unknown',{})]))) as provider:
            response=await answer_commerce_prepared(prepared,Settings())
        self.assertEqual(provider.await_count,2)
        self.assertEqual(response.actions,[])
        self.assertIn('Nothing was changed',response.answer)

    async def test_invalid_action_batch_discards_misleading_model_text(self):
        from app.services.assistant import PreparedAnswer, answer_commerce_prepared
        from app.settings import Settings
        prepared=PreparedAnswer(model=MODEL,messages=[],evidence_by_id={},no_evidence=None,commerce_context=request().commerce_context)
        with patch('app.services.assistant.complete_with_tools',new=AsyncMock(return_value=('Added to cart!',[call('unknown',{})]))):
            response=await answer_commerce_prepared(prepared,Settings())
        self.assertEqual(response.actions,[])
        self.assertNotIn('Added to cart',response.answer)
        self.assertIn('valid action',response.answer)
