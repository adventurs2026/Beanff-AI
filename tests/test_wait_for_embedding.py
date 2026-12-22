import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from app.settings import Settings
from app.runtime_config import default_state, write_state


class WaitForEmbeddingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app import wait_for_embedding
        self.module = wait_for_embedding
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        # LiteLLM imports load .env into os.environ in earlier suites. A fresh
        # startup fixture must not inherit an existing deployment's embedder.
        self.base = Settings(_env_file=None, state_dir=Path(self.directory.name),
                             embedding_provider="", embedding_model="")
        self.enterContext(patch.object(self.module, "get_base_settings", return_value=self.base))
        self.ensure = self.enterContext(patch.object(self.module, "ensure_index"))
        self.enterContext(patch.object(self.module, "get_client", return_value=Mock()))
        self.sleep = self.enterContext(patch.object(self.module.asyncio, "sleep", new_callable=AsyncMock))

    async def test_initial_setup_waits_for_explicit_keyword_choice(self):
        from app.services import admin_settings
        self.enterContext(patch.object(admin_settings, "get_base_settings", return_value=self.base))
        async def save_from_website(_seconds):
            current = await admin_settings.get_admin_settings()
            await admin_settings.save_admin_settings({"revision": current["revision"],
                **current["values"], "embedding_mode": "keyword"})
        self.sleep.side_effect = save_from_website
        await self.module.wait_for_embedding()
        self.sleep.assert_awaited_once()
        configured = self.ensure.call_args.args[1]
        self.assertEqual(configured.embedding_provider, "")
        self.assertEqual(configured.embedding_model, "")

    async def test_environment_model_continues_without_waiting_or_preflight_embedding(self):
        from app.services import admin_settings
        self.base.embedding_provider = "ollama"
        self.base.embedding_model = "existing-model"
        self.enterContext(patch.object(admin_settings, "get_base_settings", return_value=self.base))
        await self.module.wait_for_embedding()
        self.sleep.assert_not_awaited()
        self.assertFalse(self.ensure.call_args.args[1].embedding_provider)

    async def test_restart_uses_saved_keyword_choice_without_waiting(self):
        from app.services import admin_settings
        state = default_state(self.base)
        state.values.embedding_mode = "keyword"
        state.active_embedding.mode = "keyword"
        write_state(self.base, state)
        self.enterContext(patch.object(admin_settings, "get_base_settings", return_value=self.base))
        await self.module.wait_for_embedding()
        self.sleep.assert_not_awaited()

    async def test_website_model_save_resumes_only_after_task_success_without_browser_polling(self):
        from app.services import admin_settings
        from app.settings import get_settings
        self.enterContext(patch.object(admin_settings, "get_base_settings", return_value=self.base))
        self.enterContext(patch("app.settings.get_base_settings", return_value=self.base))
        self.enterContext(patch.object(admin_settings, "probe_embedding_model", new=AsyncMock(return_value=3)))
        self.enterContext(patch.object(admin_settings, "_submit_embedding", return_value=0))
        search = Mock()
        search.get_task.return_value = {"status": "processing"}
        self.enterContext(patch.object(admin_settings, "get_client", return_value=search))
        sleeps = 0
        async def website_and_search_progress(_seconds):
            nonlocal sleeps
            sleeps += 1
            if sleeps == 1:
                self.ensure.assert_called_once()
                current = await admin_settings.get_admin_settings()
                await admin_settings.save_admin_settings({"revision": current["revision"],
                    **current["values"], "embedding_mode": "openrouter", "embedding_model": "vendor/embed"})
                self.assertFalse(get_settings().embedding_model)
            elif sleeps == 2:
                search.get_task.return_value = {"status": "succeeded"}
            else:
                self.fail("Startup did not resume after model activation")
        self.sleep.side_effect = website_and_search_progress
        await self.module.wait_for_embedding()
        self.assertEqual(sleeps, 2)
        self.assertEqual(get_settings().embedding_model, "vendor/embed")
        self.assertEqual(get_settings().embedding_dimensions, 3)

    async def test_pending_and_failed_updates_do_not_release_even_with_existing_model(self):
        self.base.embedding_provider = "ollama"
        self.base.embedding_model = "old-model"
        statuses = [
            {"values": {"embedding_mode": "existing"}, "update": {"state": "indexing"}},
            {"values": {"embedding_mode": "existing"}, "update": {"state": "failed"}},
            {"values": {"embedding_mode": "openrouter"}, "update": {"state": "idle"}},
        ]
        with patch.object(self.module, "settings_status", new=AsyncMock(side_effect=statuses)) as status:
            await self.module.wait_for_embedding()
        self.assertEqual(status.await_count, 3)
        self.assertEqual(self.sleep.await_count, 2)

    async def test_index_setup_failure_is_not_ignored(self):
        self.ensure.side_effect = RuntimeError("search unavailable")
        with self.assertRaises(RuntimeError):
            await self.module.wait_for_embedding()
        self.sleep.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
