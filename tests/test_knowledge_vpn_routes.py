from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from app.settings import Settings


class VPNRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.main import app
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings(_env_file=None, state_dir=Path(self.temp.name), admin_public_url='https://admin.example')
        self.enterContext(patch('app.admin_access.get_base_settings', return_value=self.settings))
        self.enterContext(patch('app.routers.knowledge_vpn.get_base_settings', return_value=self.settings))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://admin.example')
        self.addAsyncCleanup(self.client.aclose)
        self.headers = {'Origin': 'https://admin.example', 'X-CSRF-Token': 'csrf'}
        self.prefix = '/api/v1/admin/knowledge/vpn'

    async def test_every_vpn_route_requires_admin_and_mutations_require_csrf(self):
        with patch('app.services.admin_auth.get_session', return_value=None):
            for method, path in [('GET', ''), ('POST', '/profile'), ('POST', '/connect'), ('POST', '/disconnect')]:
                response = await self.client.request(method, self.prefix + path)
                self.assertEqual(response.status_code, 401)
        with patch('app.services.admin_auth.get_session', return_value={'csrf_token': 'csrf'}):
            for path in ['/profile', '/connect', '/disconnect']:
                response = await self.client.post(self.prefix + path)
                self.assertEqual(response.status_code, 403)
        self.assertFalse((self.settings.state_dir / 'knowledge-vpn/control.json').exists())

    async def test_upload_and_status_never_return_secrets_or_profile(self):
        profile = b'client\ndev tun\nremote vpn.example 1194\nauth-user-pass\n<ca>\nPRIVATE CERT\n</ca>\n'
        with patch('app.services.admin_auth.get_session', return_value={'csrf_token': 'csrf'}):
            response = await self.client.post(self.prefix + '/profile', headers=self.headers,
                files={'file': ('office.ovpn', profile)}, data={'username': 'private-user', 'password': 'private-password'})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()['credentials_set'])
            for path, method in [('', 'GET'), ('/connect', 'POST'), ('/disconnect', 'POST')]:
                response = await self.client.request(method, self.prefix + path, headers=self.headers)
                self.assertEqual(response.status_code, 200)
                for secret in ['private-user', 'private-password', 'PRIVATE CERT', 'vpn.example']:
                    self.assertNotIn(secret, response.text)
            self.assertFalse(response.json()['desired'])

    async def test_legacy_profile_upload_saves_gateway_compatible_normalization(self):
        from app.state_files import read_json
        from app.vpn_gateway.profile import validate_profile
        profile = (b'dev tun\ntls-client\npull\nremote vpn.example 1194\nproto udp\n'
                   b'script-security 2\ncomp-lzo\ncipher AES-256-CBC\nauth SHA512\n'
                   b'auth-user-pass\n<ca>\nSYNTHETIC CERT\n</ca>\n')
        with patch('app.services.admin_auth.get_session', return_value={'csrf_token': 'csrf'}):
            response = await self.client.post(self.prefix + '/profile', headers=self.headers,
                files={'file': ('legacy.ovpn', profile)})
        self.assertEqual(response.status_code, 200)
        saved = read_json(self.settings.state_dir / 'knowledge-vpn/control.json')['profile']
        self.assertEqual(validate_profile(saved.encode()), saved)
        self.assertIn('allow-compression asym\n', saved)
        self.assertNotIn('script-security', saved)
        self.assertNotIn('SYNTHETIC CERT', response.text)


if __name__ == '__main__':
    unittest.main()
