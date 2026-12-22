import base64
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app.settings import Settings
from app.state_files import StateFileError


PASSWORD = "a deliberately long test password"
SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
NOW = 1_700_000_000


class AdminAuthTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("app.services.admin_auth"),
                             "The standalone admin authentication service is required")
        from app.services import admin_auth
        self.auth = admin_auth
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = Settings(_env_file=None, state_dir=Path(self.directory.name),
                                 admin_session_seconds=3600)
        self.clock = patch("app.services.admin_auth.time.time", return_value=NOW)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def setup_account(self):
        self.auth.setup_account(self.settings, PASSWORD, SECRET)

    def sign_in(self, *, client="client", code=None):
        return self.auth.login(self.settings, PASSWORD,
                               code or self.auth.totp_code(SECRET, int(self.auth.time.time()) // 30),
                               client)

    def assert_failure(self, password=PASSWORD, code="bad", client="client", status=401):
        with self.assertRaises(HTTPException) as caught:
            self.auth.login(self.settings, password, code, client)
        self.assertEqual(caught.exception.status_code, status)
        self.assertIn("error", caught.exception.detail)
        return caught.exception

    def test_totp_matches_six_digit_rfc_6238_sha1_vectors(self):
        for timestamp, expected in [(59, "287082"), (1111111109, "081804"),
                                    (1111111111, "050471"), (1234567890, "005924"),
                                    (2000000000, "279037"), (20000000000, "353130")]:
            with self.subTest(timestamp=timestamp):
                self.assertEqual(self.auth.totp_code(SECRET, timestamp // 30), expected)

    def test_new_accounts_are_private_salted_and_require_explicit_reset(self):
        self.assertFalse(self.auth.is_configured(self.settings))
        self.setup_account()
        path = self.settings.state_dir / "admin-auth.json"
        before = path.read_text()
        self.assertTrue(self.auth.is_configured(self.settings))
        self.assertNotIn(PASSWORD, before)
        if os.name != "nt":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            self.auth.setup_account(self.settings, PASSWORD, SECRET)
        self.assertEqual(path.read_text(), before)
        self.auth.setup_account(self.settings, PASSWORD, SECRET, reset=True)
        self.assertNotEqual(path.read_text(), before)

    def test_setup_rejects_weak_password_and_invalid_authenticator_secret(self):
        for password, secret in [("too short", SECRET), (PASSWORD, "INVALID!"),
                                 (PASSWORD, "MY======"), ("x" * 1025, SECRET)]:
            with self.subTest(password_length=len(password), secret=secret):
                with self.assertRaises(ValueError):
                    self.auth.setup_account(self.settings, password, secret)
                self.assertFalse((self.settings.state_dir / "admin-auth.json").exists())
        first, second = self.auth.generate_totp_secret(), self.auth.generate_totp_secret()
        self.assertNotEqual(first, second)
        self.assertGreaterEqual(len(base64.b32decode(first)), 20)

    def test_login_requires_both_factors_without_revealing_which_failed(self):
        self.setup_account()
        code = self.auth.totp_code(SECRET, NOW // 30)
        password_failure = self.assert_failure(password="incorrect password", code=code)
        code_failure = self.assert_failure(code="12345")
        self.assertEqual(password_failure.detail, code_failure.detail)
        session = self.sign_in()
        self.assertEqual(session["expires_at"], NOW + 3600)
        self.assertGreaterEqual(len(session["token"]), 40)
        self.assertGreaterEqual(len(session["csrf_token"]), 40)
        self.assertNotEqual(session["token"], session["csrf_token"])
        stored = (self.settings.state_dir / "admin-auth.json").read_text()
        self.assertNotIn(session["token"], stored)
        self.assertIn(hashlib.sha256(session["token"].encode()).hexdigest(), stored)
        self.assertEqual(self.auth.get_session(self.settings, session["token"]),
                         {"csrf_token": session["csrf_token"], "expires_at": NOW + 3600})

    def test_malformed_unicode_password_is_a_generic_authentication_failure(self):
        self.setup_account()
        ordinary = self.assert_failure(password="incorrect password", code="123456")
        malformed = self.assert_failure(password="long password \ud800", code="123456")
        self.assertEqual(malformed.detail, ordinary.detail)

    def test_consumed_totp_cannot_be_replayed_across_clients_or_file_reloads(self):
        self.setup_account()
        self.sign_in()
        reloaded = Settings(_env_file=None, state_dir=self.settings.state_dir)
        with self.assertRaises(HTTPException) as caught:
            self.auth.login(reloaded, PASSWORD, self.auth.totp_code(SECRET, NOW // 30), "different")
        self.assertEqual(caught.exception.status_code, 401)
        with patch("app.services.admin_auth.time.time", return_value=NOW + 30):
            self.assertIn("token", self.sign_in(client="different"))

    def test_totp_allows_one_step_skew_but_rejects_stale_or_non_ascii_codes(self):
        self.setup_account()
        for code in [self.auth.totp_code(SECRET, NOW // 30 - 2), "１２３４５６", 123456, "123456\n"]:
            self.assert_failure(code=code)
        self.sign_in(code=self.auth.totp_code(SECRET, NOW // 30 + 1))
        with patch("app.services.admin_auth.time.time", return_value=NOW + 30):
            self.assert_failure(code=self.auth.totp_code(SECRET, (NOW + 30) // 30))

    def test_failed_login_is_throttled_persistently_and_recovers_after_window(self):
        self.setup_account()
        for _ in range(5):
            self.assert_failure()
        limited = self.assert_failure(status=429)
        self.assertIn("Retry-After", limited.headers)
        self.assert_failure(code=self.auth.totp_code(SECRET, NOW // 30), status=429)
        with patch("app.services.admin_auth.time.time", return_value=NOW + 301):
            self.assertIn("token", self.sign_in())

    def test_global_throttle_blocks_rotating_clients_and_prunes_old_attempts(self):
        self.setup_account()
        with patch("app.services.admin_auth.time.time", return_value=NOW + 299):
            for index in range(50):
                self.assert_failure(client=f"client-{index}")
            self.assert_failure(client="new-client", status=429)
        with patch("app.services.admin_auth.time.time", return_value=NOW + 301):
            self.assert_failure(client="new-client")
            self.assertIn("token", self.sign_in(client="new-client"))
        with patch("app.services.admin_auth.time.time", return_value=NOW + 601):
            self.sign_in(client="new-client")
        state = json.loads((self.settings.state_dir / "admin-auth.json").read_text())
        self.assertLess(len(json.dumps(state)), 3000)

    def test_sessions_expire_logout_is_durable_and_reset_revokes_all_sessions(self):
        self.setup_account()
        first = self.sign_in()
        self.assertIsNone(self.auth.get_session(self.settings, "unknown"))
        with patch("app.services.admin_auth.time.time", return_value=NOW + 3600):
            self.assertIsNone(self.auth.get_session(self.settings, first["token"]))
            second = self.sign_in()
        self.auth.logout(self.settings, second["token"])
        self.auth.logout(self.settings, "unknown")
        self.assertIsNone(self.auth.get_session(self.settings, second["token"]))
        with patch("app.services.admin_auth.time.time", return_value=NOW + 3630):
            third = self.sign_in()
        self.auth.setup_account(self.settings, PASSWORD, SECRET, reset=True)
        self.assertIsNone(self.auth.get_session(self.settings, third["token"]))

    def test_session_limit_evicts_oldest_and_config_cannot_extend_past_one_hour(self):
        self.setup_account()
        self.settings = self.settings.model_copy(update={"admin_session_seconds": 7200})
        sessions = []
        for index in range(9):
            with patch("app.services.admin_auth.time.time", return_value=NOW + index * 30):
                sessions.append(self.sign_in())
        self.assertEqual(sessions[-1]["expires_at"], NOW + 240 + 3600)
        self.assertIsNone(self.auth.get_session(self.settings, sessions[0]["token"]))
        self.assertIsNotNone(self.auth.get_session(self.settings, sessions[-1]["token"]))

    def test_corrupt_auth_file_fails_closed_and_is_not_overwritten_implicitly(self):
        path = self.settings.state_dir / "admin-auth.json"
        path.write_text('{"version": 1, "password": "incomplete"}')
        self.assertFalse(self.auth.is_configured(self.settings))
        self.assertIsNone(self.auth.get_session(self.settings, "unknown"))
        self.assert_failure(status=503)
        with self.assertRaises(ValueError):
            self.setup_account()
        self.assertEqual(json.loads(path.read_text())["password"], "incomplete")
        self.auth.setup_account(self.settings, PASSWORD, SECRET, reset=True)
        self.assertTrue(self.auth.is_configured(self.settings))

    def test_invalid_json_is_unconfigured_without_exposing_file_content(self):
        path = self.settings.state_dir / "admin-auth.json"
        path.write_text("private malformed content")
        self.assertFalse(self.auth.is_configured(self.settings))
        error = self.assert_failure(status=503)
        self.assertNotIn("private", str(error.detail))
        self.assertIsNone(self.auth.get_session(self.settings, "A" * 43))

    def test_auth_state_is_read_in_a_new_process_without_database_or_cached_account(self):
        self.setup_account()
        session = self.sign_in()
        script = """
import json, sys
from pathlib import Path
from unittest.mock import patch
from app.settings import Settings
from app.services.admin_auth import get_session, logout
settings = Settings(_env_file=None, state_dir=Path(sys.argv[1]))
with patch('app.services.admin_auth.time.time', return_value=1700000000):
    print(json.dumps(get_session(settings, sys.argv[2])))
    logout(settings, sys.argv[2])
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.settings.state_dir), session["token"]],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["csrf_token"], session["csrf_token"])
        self.assertIsNone(self.auth.get_session(self.settings, session["token"]))

    def test_failed_atomic_replace_preserves_previous_account_and_no_temp_secrets(self):
        self.setup_account()
        before = (self.settings.state_dir / "admin-auth.json").read_bytes()
        with patch("app.state_files.os.replace", side_effect=OSError("simulated disk error")):
            with self.assertRaises(StateFileError):
                self.auth.setup_account(self.settings, "another long test password", SECRET, reset=True)
        self.assertEqual((self.settings.state_dir / "admin-auth.json").read_bytes(), before)
        self.assertEqual({path.name for path in self.settings.state_dir.iterdir()},
                         {"admin-auth.json", "admin-auth.lock"})

    def test_cli_check_never_prompts_or_prints_enrollment_secrets(self):
        from app import admin_setup
        output = io.StringIO()
        with patch("app.admin_setup.get_base_settings", return_value=self.settings), redirect_stdout(output):
            self.assertEqual(admin_setup.main(["--check"]), 3)
            self.setup_account()
            self.assertEqual(admin_setup.main(["--check"]), 0)
        self.assertNotIn(SECRET, output.getvalue())

    def test_cli_requires_authenticator_confirmation_before_writing_account(self):
        from app import admin_setup
        output = io.StringIO()
        with patch("app.admin_setup.get_base_settings", return_value=self.settings), \
             patch("app.admin_setup.generate_totp_secret", return_value=SECRET), \
             patch("app.admin_setup.getpass", side_effect=[PASSWORD, PASSWORD, "000000"]), \
             redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(admin_setup.main([]), 1)
        self.assertFalse(self.auth.is_configured(self.settings))
        with patch("app.admin_setup.get_base_settings", return_value=self.settings), \
             patch("app.admin_setup.generate_totp_secret", return_value=SECRET), \
             patch("app.admin_setup.getpass", side_effect=[PASSWORD, PASSWORD, self.auth.totp_code(SECRET, NOW // 30)]), \
             redirect_stdout(output):
            self.assertEqual(admin_setup.main([]), 0)
        self.assertIn("otpauth://totp/", output.getvalue())
        self.assertIn(SECRET, output.getvalue())
        self.assertIn("token", self.sign_in())

    def test_cli_invalid_unicode_code_does_not_write_credentials(self):
        from app import admin_setup
        output = io.StringIO()
        with patch("app.admin_setup.get_base_settings", return_value=self.settings), \
             patch("app.admin_setup.getpass", side_effect=[PASSWORD, PASSWORD, "１２３４５６"]), \
             redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(admin_setup.main([]), 1)
        self.assertFalse(self.auth.is_configured(self.settings))

    def test_cli_explicit_reset_revokes_session_and_keeps_runtime_settings(self):
        from app import admin_setup
        self.setup_account()
        session = self.sign_in()
        runtime = self.settings.state_dir / "runtime-settings.json"
        runtime.write_text('{"unrelated": true}')
        output = io.StringIO()
        with patch("app.admin_setup.get_base_settings", return_value=self.settings), redirect_stderr(output):
            self.assertEqual(admin_setup.main([]), 1)
        with patch("app.admin_setup.get_base_settings", return_value=self.settings), \
             patch("app.admin_setup.generate_totp_secret", return_value=SECRET), \
             patch("app.admin_setup.getpass", side_effect=[PASSWORD, PASSWORD, self.auth.totp_code(SECRET, NOW // 30)]), \
             redirect_stdout(output):
            self.assertEqual(admin_setup.main(["--reset"]), 0)
        self.assertIsNone(self.auth.get_session(self.settings, session["token"]))
        self.assertEqual(runtime.read_text(), '{"unrelated": true}')


if __name__ == "__main__":
    unittest.main()
