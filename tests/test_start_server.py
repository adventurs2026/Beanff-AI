"""Exercise the deployment launcher with real Bash and a fake Docker boundary."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "start-server.sh"
BASH = (
    str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe")
    if os.name == "nt" else shutil.which("bash")
)
INPUT_VARIABLES = (
    "BACKEND_DIR", "OPENROUTER_API_KEY", "MEILI_MASTER_KEY", "AGENT_SHARED_SECRET",
    "CORS_ALLOWED_ORIGINS", "API_HOST_PORT", "API_BIND_HOST", "APP_ENV",
    "MEILI_ALLOWED_IP_NETWORKS", "COMPOSE_FILE", "COMPOSE_PROJECT_NAME",
    "MEILI_INDEX_UID", "EMBEDDING_PROVIDER", "EMBEDDING_MODEL", "EMBEDDING_BASE_URL",
    "EMBEDDING_API_KEY", "EMBEDDING_DIMENSIONS", "EMBEDDING_REQUEST_JSON",
    "EMBEDDING_RESPONSE_JSON", "SEARCH_SEMANTIC_RATIO", "DOCKER_BUILD_EXIT",
    "DOCKER_FAIL_STAGE", "ADMIN_PUBLIC_URL", "ADMIN_ALLOWED_ORIGINS", "ADMIN_SESSION_SECONDS", "DOCKER_ADMIN_CHECK_EXIT",
)
DOCKER_STUB = r'''#!/usr/bin/env bash
{
  printf 'bind=%q master=%q ' "${API_BIND_HOST-}" "${MEILI_MASTER_KEY+set}"
  printf '%q ' "$@"
  printf '\n'
} >> "$DOCKER_LOG"
case " $* " in
  *" build "*) exit "${DOCKER_BUILD_EXIT:-0}" ;;
  *"app.admin_setup --check"*) exit "${DOCKER_ADMIN_CHECK_EXIT:-0}" ;;
  *"app.wait_for_embedding"*) [[ ${DOCKER_FAIL_STAGE:-} != embedding ]] || exit 31 ;;
  *"app.ingest.cli"*) [[ ${DOCKER_FAIL_STAGE:-} != ingest ]] || exit 23 ;;
  *" port api 8000 "*) printf '127.0.0.1:8080\n' ;;
  *"/health"*)
    [[ ${DOCKER_FAIL_STAGE:-} != health ]] || exit 29
    printf '{"status":"ok","index_documents":12}\n' ;;
esac
exit 0
'''


@unittest.skipUnless(BASH and Path(BASH).is_file(), "Bash is required")
class StartServerTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "Project-root start-server.sh is missing")
        self.temporary = tempfile.TemporaryDirectory(prefix="beanff-start-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.script = self.root / SCRIPT.name
        self.script.write_bytes(SCRIPT.read_bytes())
        self.backend = self.root / "backend"
        self.backend.mkdir()
        (self.backend / "app").mkdir()
        (self.backend / "data/sources").mkdir(parents=True)
        for name in ("Dockerfile", "docker-compose.yml", "pyproject.toml", "uv.lock"):
            (self.backend / name).write_text("# Test fixture\n", encoding="utf-8")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        docker = self.bin / "docker"
        docker.write_text(DOCKER_STUB, encoding="utf-8", newline="\n")
        docker.chmod(0o755)
        self.log = self.root / "docker.log"

    def run_script(self, *args, **settings):
        environment = os.environ.copy()
        for name in INPUT_VARIABLES:
            environment.pop(name, None)
        environment.update(
            PATH=str(self.bin) + os.pathsep + environment.get("PATH", ""),
            DOCKER_LOG=self.log.as_posix(),
        )
        environment.update(settings)
        return subprocess.run(
            [BASH, self.script.as_posix(), *args], cwd=self.root, env=environment,
            input="", text=True, capture_output=True, timeout=30,
        )

    def commands(self):
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def env_values(self):
        return {
            key: value.strip("'\"")
            for line in (self.backend / ".env").read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#") and "=" in line
            for key, value in [line.split("=", 1)]
        }

    def test_help_does_not_start_services_or_create_configuration(self):
        result = self.run_script("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.backend / ".env").exists())
        self.assertEqual(self.commands(), "")

    def test_first_run_creates_private_keyword_only_environment(self):
        result = self.run_script(OPENROUTER_API_KEY="sk-or-test-fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        values = self.env_values()
        for name in ("MEILI_MASTER_KEY", "AGENT_SHARED_SECRET"):
            self.assertRegex(values[name], r"^[0-9a-f]{64}$")
            self.assertNotIn(values[name], result.stdout + result.stderr)
        self.assertNotEqual(values["MEILI_MASTER_KEY"], values["AGENT_SHARED_SECRET"])
        self.assertEqual(values["OPENROUTER_API_KEY"], "sk-or-test-fixture")
        self.assertNotIn("sk-or-test-fixture", result.stdout + result.stderr)
        self.assertEqual(values["APP_ENV"], "production")
        self.assertEqual(values["ADMIN_PUBLIC_URL"], "https://api.beanff.com")
        self.assertEqual(values["ADMIN_ALLOWED_ORIGINS"], "https://api.beanff.com,https://apibeanff.uatsphere.ca")
        self.assertEqual(values["ADMIN_SESSION_SECONDS"], "3600")
        self.assertEqual(values["CORS_ALLOWED_ORIGINS"], "https://beanff.com")
        self.assertEqual(values["EMBEDDING_PROVIDER"], "")
        self.assertEqual(values["EMBEDDING_MODEL"], "")
        self.assertIn("bind=127.0.0.1", self.commands())
        self.assertIn("build api", self.commands())
        self.assertIn("up -d", self.commands())
        self.assertIn("exec -T", self.commands())
        if os.name != "nt":
            self.assertEqual((self.backend / ".env").stat().st_mode & 0o777, 0o600)

    def test_missing_key_fails_without_writing_environment(self):
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.backend / ".env").exists())
        self.assertNotIn("up -d", self.commands())

    def test_server_starts_before_waiting_for_website_selection_and_ingestion(self):
        result = self.run_script(OPENROUTER_API_KEY="sk-or-test-fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        self.assertIn("app.wait_for_embedding", commands)
        self.assertLess(commands.index("up -d"), commands.index("app.wait_for_embedding"))
        self.assertLess(commands.index("app.wait_for_search"), commands.index("app.wait_for_embedding"))
        self.assertLess(commands.index("app.wait_for_embedding"), commands.index("app.ingest.cli"))

    def test_embedding_wait_failure_never_starts_ingestion(self):
        result = self.run_script(OPENROUTER_API_KEY="sk-or-test-fixture", DOCKER_FAIL_STAGE="embedding")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("up -d", self.commands())
        self.assertNotIn("app.ingest.cli", self.commands())
        self.assertNotIn("Backend is running", result.stdout)

    def test_noninteractive_unconfigured_admin_stays_disabled_with_setup_instructions(self):
        result = self.run_script(OPENROUTER_API_KEY="sk-or-test-fixture", DOCKER_ADMIN_CHECK_EXIT="3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Admin access stays disabled", result.stdout)
        self.assertIn("python -m app.admin_setup", result.stdout)
        self.assertIn("up -d", self.commands())

    def test_admin_check_failure_stops_startup(self):
        result = self.run_script(OPENROUTER_API_KEY="sk-or-test-fixture", DOCKER_ADMIN_CHECK_EXIT="2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Admin account state could not be checked", result.stderr)
        self.assertNotIn("up -d", self.commands())

    def test_rerun_preserves_saved_configuration_and_ignores_ambient_key(self):
        saved = (
            "# Existing production configuration\nAPP_ENV=production\n"
            "MEILI_MASTER_KEY=0123456789abcdef0123456789abcdef\n"
            "OPENROUTER_API_KEY=sk-or-saved-fixture\n"
            "AGENT_SHARED_SECRET=abcdef0123456789abcdef0123456789\n"
        ).encode()
        (self.backend / ".env").write_bytes(saved)
        result = self.run_script(MEILI_MASTER_KEY="ambient-key-must-not-win")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.backend / ".env").read_bytes(), saved)
        compose_calls = [
            line for line in self.commands().splitlines() if " --project-directory " in line
        ]
        self.assertTrue(compose_calls)
        self.assertTrue(all("master=set" not in line for line in compose_calls))

    def test_backend_override_uses_selected_directory_and_supplied_settings(self):
        selected = self.root / "selected backend"
        self.backend.rename(selected)
        self.backend = selected
        result = self.run_script(
            BACKEND_DIR=selected.as_posix(), OPENROUTER_API_KEY="sk-or-input-fixture",
            MEILI_MASTER_KEY="a" * 64, AGENT_SHARED_SECRET="b" * 64,
            CORS_ALLOWED_ORIGINS="https://shop.example.com", API_HOST_PORT="8091",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        values = self.env_values()
        self.assertEqual(values["MEILI_MASTER_KEY"], "a" * 64)
        self.assertEqual(values["AGENT_SHARED_SECRET"], "b" * 64)
        self.assertEqual(values["CORS_ALLOWED_ORIGINS"], "https://shop.example.com")
        self.assertEqual(values["API_HOST_PORT"], "8091")

    def test_flat_backend_upload_is_detected(self):
        for child in self.backend.iterdir():
            child.rename(self.root / child.name)
        self.backend.rmdir()
        self.backend = self.root
        result = self.run_script(OPENROUTER_API_KEY="sk-or-flat-fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / ".env").exists())

    def test_build_failure_prevents_starting_services(self):
        result = self.run_script(
            OPENROUTER_API_KEY="sk-or-failure-fixture", DOCKER_BUILD_EXIT="17",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("build api", self.commands())
        self.assertNotIn("up -d", self.commands())

    def test_ambiguous_credentials_leave_no_configuration_or_temporary_file(self):
        for key in ("sk-or-first\nSECOND=value", "sk-or-first\rSECOND=value", "sk-or-it's-quoted", "sk-or-trailing\\"):
            with self.subTest(key=repr(key)):
                result = self.run_script(OPENROUTER_API_KEY=key)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.backend / ".env").exists())
                self.assertEqual(list(self.backend.glob(".env.setup.*")), [])
                self.assertNotIn("up -d", self.commands())

    def test_command_substitution_in_setting_is_saved_without_execution(self):
        literal = "literal-$(touch injected-dollar)-`touch injected-backtick`"
        result = self.run_script(
            OPENROUTER_API_KEY="sk-or-literal-fixture", AGENT_SHARED_SECRET=literal,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.env_values()["AGENT_SHARED_SECRET"], literal)
        self.assertEqual(list(self.root.rglob("injected-*")), [])

    def test_ingestion_and_health_failures_propagate_without_success(self):
        for stage in ("ingest", "health"):
            with self.subTest(stage=stage):
                self.log.unlink(missing_ok=True)
                result = self.run_script(
                    OPENROUTER_API_KEY="sk-or-stage-fixture", DOCKER_FAIL_STAGE=stage,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("up -d", self.commands())
                self.assertNotIn("port api 8000", self.commands())
                self.assertNotIn("Backend is running", result.stdout)


if __name__ == "__main__":
    unittest.main()
