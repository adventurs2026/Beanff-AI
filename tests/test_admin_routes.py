import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.settings import Settings


class AdminRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.main import app
        self.app = app
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = Settings(_env_file=None, app_env="production", state_dir=Path(self.directory.name),
                                 admin_public_url="https://api.example.com")
        self.enterContext(patch("app.admin_access.get_base_settings", return_value=self.settings))
        self.enterContext(patch("app.routers.admin.get_base_settings", return_value=self.settings))
        self.session = {"csrf_token": "fixture-csrf", "expires_at": 9999999999}
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://api.example.com")
        self.addAsyncCleanup(self.client.aclose)

    async def test_public_demo_and_settings_cannot_be_used_without_login(self):
        with patch("app.services.admin_auth.get_session", return_value=None), \
             patch("app.services.assistant.prepare_brewing_answer", new=AsyncMock()) as prepare:
            for method, path in (("GET", "/api/v1/admin/settings"), ("PUT", "/api/v1/admin/settings"),
                                 ("GET", "/api/v1/admin/embedding-models"),
                                 ("GET", "/api/v1/admin/settings/status"),
                                 ("POST", "/api/v1/assistant/chat"),
                                 ("POST", "/api/v1/assistant/chat/ui/stream")):
                response = await self.client.request(method, path, json={"question": "brew", "model": "vendor/model"})
                self.assertEqual(response.status_code, 401, (path, response.text))
            prepare.assert_not_called()
            for path in ("/admin", "/admin/chat"):
                response = await self.client.get(path)
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.headers["location"], "/admin/login")

    async def test_static_paths_do_not_bypass_admin_html_gate(self):
        for path in ("/ui-assets/index.html", "/ui-assets/admin.html", "/ui-assets/login.html"):
            self.assertEqual((await self.client.get(path)).status_code, 404)

    async def test_mutations_require_csrf_and_matching_origin(self):
        self.client.cookies.set("beanff_admin_session", "fixture-session")
        with patch("app.services.admin_auth.get_session", return_value=self.session), \
             patch("app.services.admin_auth.logout") as logout:
            for headers in ({}, {"X-CSRF-Token": "fixture-csrf"},
                            {"Origin": "https://evil.example", "X-CSRF-Token": "fixture-csrf"},
                            {"Origin": "https://api.example.com", "X-CSRF-Token": "wrong"},
                            {b"Origin": b"https://api.example.com", b"X-CSRF-Token": b"\xff"}):
                response = await self.client.post("/api/v1/admin/logout", headers=headers)
                self.assertEqual(response.status_code, 403)
            logout.assert_not_called()
            response = await self.client.post("/api/v1/admin/logout", headers={
                "Origin": "https://api.example.com", "X-CSRF-Token": "fixture-csrf"})
            self.assertEqual(response.status_code, 200)
            logout.assert_called_once()

    async def test_login_sets_private_cookie_and_never_returns_session_token(self):
        result = {**self.session, "token": "private-fixture-session"}
        with patch("app.services.admin_auth.login", return_value=result):
            response = await self.client.post("/api/v1/admin/login", json={"password": "test password", "code": "123456"},
                                              headers={"Origin": "https://api.example.com"})
        self.assertEqual(response.status_code, 200, response.text)
        cookie = response.headers["set-cookie"]
        for attribute in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"):
            self.assertIn(attribute, cookie)
        self.assertNotIn("private-fixture-session", response.text)
        self.assertEqual(response.json()["csrf_token"], "fixture-csrf")
        self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_cross_site_login_does_not_check_password(self):
        with patch("app.services.admin_auth.login") as login:
            response = await self.client.post("/api/v1/admin/login", json={"password": "test password", "code": "123456"},
                                              headers={"Origin": "https://evil.example"})
        self.assertEqual(response.status_code, 403)
        login.assert_not_called()

    async def test_production_and_uat_admin_origins_allow_login_and_protected_writes(self):
        for origin in ("https://api.beanff.com", "https://apibeanff.uatsphere.ca"):
            with self.subTest(origin=origin), \
                 patch("app.services.admin_auth.login", return_value={**self.session, "token": "fixture-token"}), \
                 patch("app.services.admin_auth.get_session", return_value=self.session), \
                 patch("app.services.admin_auth.logout"):
                response = await self.client.post(origin + "/api/v1/admin/login",
                    headers={"Origin": origin}, json={"password": "test password", "code": "123456"})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn("Secure", response.headers["set-cookie"])
                self.assertNotIn("Domain=", response.headers["set-cookie"])
                response = await self.client.post(origin + "/api/v1/admin/logout",
                    headers={"Origin": origin, "X-CSRF-Token": "fixture-csrf"})
                self.assertEqual(response.status_code, 200, response.text)

    async def test_uat_lookalikes_and_http_are_rejected(self):
        with patch("app.services.admin_auth.login") as login:
            for origin in ("http://apibeanff.uatsphere.ca", "https://apibeanff.uatsphere.ca.evil.example",
                           "https://evil.apibeanff.uatsphere.ca", "null"):
                response = await self.client.post("/api/v1/admin/login", headers={"Origin": origin},
                    json={"password": "test password", "code": "123456"})
                self.assertEqual(response.status_code, 403)
            login.assert_not_called()

    async def test_empty_extra_origins_allows_only_primary_origin(self):
        self.settings.admin_allowed_origins = ""
        with patch("app.services.admin_auth.login", return_value={**self.session, "token": "fixture-token"}) as login:
            response = await self.client.post("/api/v1/admin/login",
                headers={"Origin": "https://apibeanff.uatsphere.ca"},
                json={"password": "test password", "code": "123456"})
            self.assertEqual(response.status_code, 403)
            login.assert_not_called()
            response = await self.client.post("/api/v1/admin/login",
                headers={"Origin": "https://api.example.com"},
                json={"password": "test password", "code": "123456"})
            self.assertEqual(response.status_code, 200)

    async def test_invalid_extra_origins_fail_closed_before_password_check(self):
        with patch("app.services.admin_auth.login") as login:
            for origin in ("http://apibeanff.uatsphere.ca", "https://api.example.com/private",
                           "https://api.example.com:invalid", "https://[bad"):
                self.settings.admin_allowed_origins = origin
                response = await self.client.post("/api/v1/admin/login",
                    headers={"Origin": "https://api.example.com"},
                    json={"password": "test password", "code": "123456"})
                self.assertEqual(response.status_code, 503, response.text)
            login.assert_not_called()

    async def test_wordpress_chat_token_cannot_authorize_admin(self):
        response = await self.client.get("/api/v1/admin/settings", headers={"Authorization": "Bearer guest-chat-token"})
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
