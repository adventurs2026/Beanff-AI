import json
import unittest
from unittest.mock import patch
import httpx

from app.knowledge.processing import process_unit
from app.settings import Settings


class ProcessingContracts(unittest.TestCase):
    def run_model(self, content, *, parameters=(), finish='stop', refusal=None):
        self.requests = []
        def transport(request):
            self.requests.append(request)
            if request.method == 'GET':
                return httpx.Response(200, json={'data':[{'id':'fixture/model',
                    'architecture':{'input_modalities':['text'], 'output_modalities':['text']},
                    'supported_parameters':list(parameters)}]})
            return httpx.Response(200, json={'choices':[{'finish_reason':finish,'message':{'content':content, 'refusal':refusal}}]})
        client = httpx.Client(transport=httpx.MockTransport(transport))
        with patch('app.knowledge.processing.httpx.Client', return_value=client):
            return process_unit({'kind':'text','key':'p1','content':'Brew with 18 g coffee.'},
                                {'text_model':'fixture/model'}, Settings(_env_file=None, openrouter_api_key='fixture'))

    def test_invalid_model_fields_preserve_original_for_manual_review(self):
        result = self.run_model(json.dumps({'content':'SECRET MODEL RESPONSE', 'topics':['other'],
            'classification_confident':True, 'knowledge_confident':True, 'reason':'cleaned'}))
        self.assertEqual(result['status'], 'pending')
        self.assertEqual(result['content'], 'Brew with 18 g coffee.')
        self.assertEqual(result['topics'], [])
        self.assertIn('topics', result['reason'])
        self.assertNotIn('SECRET', result['reason'])

    def test_refusals_truncated_outputs_and_non_json_never_become_approved(self):
        for content, finish in [('not JSON', 'stop'), (None, 'stop'), ('{}', 'length'), ('{}', 'content_filter')]:
            with self.subTest(content=content, finish=finish):
                result = self.run_model(content, finish=finish)
                self.assertEqual(result['status'], 'pending')
                self.assertEqual(result['content'], 'Brew with 18 g coffee.')

    def test_schema_capable_model_receives_exact_schema_and_compatible_routing(self):
        self.run_model('{}', parameters=['structured_outputs', 'response_format', 'temperature'])
        payload = json.loads(self.requests[-1].content)
        self.assertEqual(payload['response_format']['type'], 'json_schema')
        schema = payload['response_format']['json_schema']
        self.assertTrue(schema['strict'])
        self.assertFalse(schema['schema']['additionalProperties'])
        self.assertEqual(set(schema['schema']['required']), {'content','topics','classification_confident','knowledge_confident','reason'})
        self.assertEqual(payload['provider'], {'require_parameters': True})

    def test_explicit_refusal_overrides_otherwise_valid_content(self):
        result = self.run_model(json.dumps({'content':'Brew with 18 g coffee.', 'topics':['brewing'],
            'classification_confident':True, 'knowledge_confident':True, 'reason':'cleaned'}), refusal='SECRET refusal text')
        self.assertEqual(result['status'], 'pending')
        self.assertEqual(result['content'], 'Brew with 18 g coffee.')
        self.assertNotIn('SECRET', result['reason'])

    def test_model_without_format_or_temperature_support_gets_prompt_schema_only(self):
        self.run_model('{}')
        payload = json.loads(self.requests[-1].content)
        self.assertNotIn('response_format', payload)
        self.assertNotIn('temperature', payload)
        self.assertIn('"required"', payload['messages'][0]['content'])

    def test_json_mode_and_fenced_json_are_supported_without_relaxing_validation(self):
        result = self.run_model('```json\n' + json.dumps({'content':'Brew with 18 g coffee.', 'topics':['brewing'],
            'classification_confident':True, 'knowledge_confident':True, 'reason':'Supported recipe.'}) + '\n```',
            parameters=['response_format'])
        payload = json.loads(self.requests[-1].content)
        self.assertEqual(payload['response_format'], {'type':'json_object'})
        self.assertEqual(result['status'], 'approved')

    def test_confirmed_brewing_and_tweaking_topics_are_automatically_approved(self):
        for topics in (['brewing'], ['tweaking'], ['brewing', 'tweaking']):
            with self.subTest(topics=topics):
                result = self.run_model(json.dumps({'content':'Brew with 18 g coffee.',
                    'topics': topics, 'classification_confident': True,
                    'knowledge_confident': True, 'reason': 'Relevant coffee guidance.'}))
                self.assertEqual(result['status'], 'approved')
                self.assertEqual(result['topics'], topics)

    def test_topic_or_knowledge_uncertainty_stays_pending(self):
        for topics, classified, grounded in [
            (['brewing'], False, True), (['tweaking'], True, False), ([], True, True),
        ]:
            with self.subTest(topics=topics, classified=classified, grounded=grounded):
                result = self.run_model(json.dumps({'content':'Brew with 18 g coffee.',
                    'topics': topics, 'classification_confident': classified,
                    'knowledge_confident': grounded, 'reason': 'Needs review.'}))
                self.assertEqual(result['status'], 'pending')

    def test_large_code_remains_reviewable_without_requesting_a_truncated_model_echo(self):
        code = 'const dose = 18;\n' * 2000
        with patch('app.knowledge.processing.httpx.Client', side_effect=AssertionError('must not send oversized unit')):
            result = process_unit({'kind':'code','key':'whole','content':code}, {'text_model':'fixture/model'}, Settings(_env_file=None))
        self.assertEqual(result['content'], code)
        self.assertEqual(result['status'], 'pending')

    def test_numeric_changes_from_model_require_human_review(self):
        def transport(request):
            if request.method == 'GET':
                return httpx.Response(200, json={'data':[{'id':'fixture/model','architecture':{'input_modalities':['text']}}]})
            return httpx.Response(200, json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps({
                'content':'Brew with 28 g coffee.', 'topics':['brewing'], 'classification_confident':True,
                'knowledge_confident':True, 'reason':'cleaned'})}}]})
        client = httpx.Client(transport=httpx.MockTransport(transport))
        with patch('app.knowledge.processing.httpx.Client', return_value=client):
            result = process_unit({'kind':'text','key':'p1','content':'Brew with 18 g coffee.'},
                                  {'text_model':'fixture/model'}, Settings(_env_file=None, openrouter_api_key='fixture'))
        self.assertEqual(result['status'], 'pending')


if __name__ == '__main__':
    unittest.main()
