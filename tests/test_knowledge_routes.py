import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import httpx

from app.settings import Settings


class KnowledgeRoutes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.main import app
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.settings = Settings(_env_file=None, state_dir=root / 'state', knowledge_source_dir=root / 'sources',
                                 admin_public_url='https://api.example.com')
        self.enterContext(patch('app.admin_access.get_base_settings', return_value=self.settings))
        self.enterContext(patch('app.routers.knowledge_admin.get_base_settings', return_value=self.settings))
        self.session = self.enterContext(patch('app.services.admin_auth.get_session', return_value={'csrf_token':'test-csrf'}))
        self.headers = {'Origin':'https://api.example.com', 'X-CSRF-Token':'test-csrf'}
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://api.example.com')
        self.addAsyncCleanup(self.client.aclose)

    async def test_upload_label_revision_and_canonical_source(self):
        uploaded = await self.client.post('/api/v1/admin/knowledge/sources/upload', headers=self.headers,
                                         files={'file':('recipe.json', b'{"ratio":16}', 'application/json')})
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        source = uploaded.json()
        unit = source['units'][0]
        path = f"/api/v1/admin/knowledge/sources/{source['id']}/labels/{unit['id']}"
        payload = {'revision':1,'content':'17','topics':['brewing'],'status':'approved','note':'measured'}
        saved = await self.client.put(path, headers=self.headers, json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['units'][0]['label']['status'], 'approved')
        stale = await self.client.put(path, headers=self.headers, json=payload)
        self.assertEqual(stale.status_code, 409)
        downloaded = await self.client.get(f"/api/v1/admin/knowledge/sources/{source['id']}/download")
        self.assertEqual(downloaded.json()['ratio'], 17)

    async def test_auth_and_csrf_guard_source_mutations(self):
        response = await self.client.post('/api/v1/admin/knowledge/sources', json={'url':'https://youtu.be/abcdefghijk'})
        self.assertEqual(response.status_code, 403)
        self.session.return_value = None
        response = await self.client.get('/api/v1/admin/knowledge/sources')
        self.assertEqual(response.status_code, 401)

    async def test_invalid_json_and_unsupported_files_fail_without_creating_sources(self):
        for filename, data in [('bad.json', b'{broken'), ('run.exe', b'MZ')]:
            response = await self.client.post('/api/v1/admin/knowledge/sources/upload', headers=self.headers,
                                             files={'file':(filename, data)})
            self.assertEqual(response.status_code, 422, response.text)
        response = await self.client.get('/api/v1/admin/knowledge/sources')
        self.assertEqual(response.json()['data'], [])

    async def test_youtube_duplicate_normalization_and_non_youtube_rejection(self):
        first = await self.client.post('/api/v1/admin/knowledge/sources', headers=self.headers,
                                      json={'url':'https://youtu.be/abcdefghijk'})
        second = await self.client.post('/api/v1/admin/knowledge/sources', headers=self.headers,
                                       json={'url':'https://www.youtube.com/watch?v=abcdefghijk'})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()['id'], second.json()['id'])
        response = await self.client.post('/api/v1/admin/knowledge/sources', headers=self.headers,
                                         json={'url':'http://127.0.0.1/private'})
        self.assertEqual(response.status_code, 422)

    async def test_topic_search_filters_unapproved_evidence(self):
        with patch('app.routers.api.get_settings', return_value=self.settings), \
             patch('app.routers.api.get_search_index', return_value=object()), \
             patch('app.routers.api.search_index', return_value={'hits':[], 'estimatedTotalHits':0}) as search:
            response = await self.client.get('/api/v1/knowledge/search', params={'q':'sour coffee', 'knowledge_topic':'tweaking'})
        self.assertEqual(response.status_code, 200, response.text)
        filters = search.call_args.args[2]['filter']
        self.assertIn('knowledge_topics = "tweaking"', filters)
        self.assertIn('assistant_eligible = true', filters)


if __name__ == '__main__':
    unittest.main()
