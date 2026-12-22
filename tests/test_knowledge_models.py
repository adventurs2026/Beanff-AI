"""Catalog choices must be explicit, modality-compatible, and safe to expose."""
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from app.settings import Settings


class KnowledgeModels(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.main import app
        base = Settings(_env_file=None, admin_public_url='https://api.example.com', openrouter_api_key='server-secret')
        self.enterContext(patch('app.admin_access.get_base_settings', return_value=base))
        self.session = self.enterContext(patch('app.services.admin_auth.get_session', return_value={'csrf_token': 'test-csrf'}))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://api.example.com')
        self.addAsyncCleanup(self.client.aclose)

    async def test_catalog_filters_modalities_and_exposes_only_ids_and_names(self):
        rows = [
            {'id': 'test/text', 'name': 'Text model', 'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']}, 'private': 'do not expose'},
            {'id': 'test/video', 'name': 'Video model', 'architecture': {'input_modalities': ['text', 'image', 'video'], 'output_modalities': ['text']}},
            {'id': 'test/vision', 'architecture': {'input_modalities': ['text', 'image'], 'output_modalities': ['text']}},
            {'id': 'test/audio', 'architecture': {'input_modalities': ['audio'], 'output_modalities': ['text']}},
            {'id': 'test/image-output', 'architecture': {'input_modalities': ['text', 'video'], 'output_modalities': ['image']}},
            {'id': 'test/ambiguous-output', 'architecture': {'input_modalities': ['text', 'video'], 'output_modalities': ['text', 'image']}},
            {'id': 'openrouter/auto', 'architecture': {'input_modalities': ['text', 'video'], 'output_modalities': ['text']}},
            {'id': '../bad', 'architecture': {'input_modalities': ['text', 'video'], 'output_modalities': ['text']}},
            {'id': 'test/malformed', 'architecture': {'input_modalities': 'text,video', 'output_modalities': ['text']}},
            {'id': 'test/mixed', 'architecture': {'input_modalities': ['text', None], 'output_modalities': ['text']}},
            {'id': 'test/text', 'name': 'Duplicate', 'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']}},
            None,
        ]
        with patch('app.services.model_selection._fetch_catalog', return_value=rows):
            response = await self.client.get('/api/v1/admin/knowledge/models')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {
            'text_models': [{'id': 'test/text', 'name': 'Text model'}, {'id': 'test/video', 'name': 'Video model'}, {'id': 'test/vision', 'name': 'test/vision'}],
            'video_models': [{'id': 'test/video', 'name': 'Video model'}],
        })

    async def test_catalog_requires_an_admin_session(self):
        self.session.return_value = None
        response = await self.client.get('/api/v1/admin/knowledge/models')
        self.assertEqual(response.status_code, 401, response.text)

    async def test_catalog_exposes_input_output_rates_without_other_provider_fields(self):
        row = {'id': 'test/video', 'name': 'Video',
               'architecture': {'input_modalities': ['text', 'video'], 'output_modalities': ['text']},
               'pricing': {'prompt': '0.00000015', 'completion': '0.0000006', 'internal': 'not exposed'}}
        with patch('app.services.model_selection._fetch_catalog', return_value=[row]):
            response = await self.client.get('/api/v1/admin/knowledge/models')
        self.assertEqual(response.status_code, 200, response.text)
        for kind in ('text_models', 'video_models'):
            self.assertEqual(response.json()[kind][0]['pricing'], {'prompt': '0.00000015', 'completion': '0.0000006'})

    async def test_invalid_rates_are_unavailable_and_zero_is_retained(self):
        for invalid in (None, True, '', 'NaN', 'Infinity', '-1', {}, []):
            with self.subTest(invalid=invalid):
                row = {'id': 'test/text', 'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']},
                       'pricing': {'prompt': invalid, 'completion': 0}}
                with patch('app.services.model_selection._fetch_catalog', return_value=[row]):
                    response = await self.client.get('/api/v1/admin/knowledge/models')
                self.assertEqual(response.json()['text_models'][0]['pricing'], {'prompt': None, 'completion': '0'})

    async def test_catalog_failure_is_retryable_without_leaking_provider_details(self):
        with patch('app.services.model_selection._fetch_catalog', side_effect=ValueError('secret upstream URL server-secret')):
            response = await self.client.get('/api/v1/admin/knowledge/models')
        self.assertEqual(response.status_code, 503, response.text)
        self.assertNotIn('server-secret', response.text)
        self.assertNotIn('upstream URL', response.text)
        self.assertIn('retry', response.text.lower())

    async def test_no_compatible_video_models_is_a_valid_empty_choice_list(self):
        with patch('app.services.model_selection._fetch_catalog', return_value=[{'id': 'test/text', 'architecture': {'input_modalities': ['text'], 'output_modalities': ['text']}}]):
            response = await self.client.get('/api/v1/admin/knowledge/models')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['video_models'], [])

    async def test_public_catalog_fetch_has_no_credentials_or_redirects(self):
        from app.services import model_selection
        requests = []
        transport = httpx.MockTransport(lambda request: (requests.append(request) or httpx.Response(200, json={'data': [{'id': 'test/text'}]})))
        client_type = httpx.AsyncClient
        def public_client(**kwargs):
            self.assertFalse(kwargs['follow_redirects'])
            return client_type(transport=transport, **kwargs)
        with patch('app.services.model_selection.httpx.AsyncClient', side_effect=public_client):
            await model_selection._fetch_catalog()
        self.assertEqual(len(requests), 1)
        self.assertNotIn('authorization', requests[0].headers)
        self.assertNotIn('cookie', requests[0].headers)

    def test_public_source_exposes_only_relative_origin_paths(self):
        from app.routers.knowledge_admin import public_source
        source = {'id': 'source-id', 'title': 'Seed', 'kind': 'markdown', 'revision': 1, 'enabled': True, 'units': []}
        with tempfile.TemporaryDirectory() as directory:
            base = SimpleNamespace(state_dir=Path(directory))
            safe = public_source({**source, 'origin_path': 'seed/数据集说明.md'}, base)
            self.assertEqual(safe.get('origin_path'), 'seed/数据集说明.md')
            for unsafe in ('/private/file.md', 'C:\\private\\file.md', '..\\private.md', '\\private.md'):
                result = public_source({**source, 'origin_path': unsafe}, base)
                self.assertNotIn('origin_path', result)


if __name__ == '__main__':
    unittest.main()
