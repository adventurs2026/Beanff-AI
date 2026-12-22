"""Optional Docker integration check using isolated, temporary Meilisearch containers."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import uuid


COMPOSE_FILE = Path(__file__).resolve().parents[1] / "docker-compose.yml"
IMAGE = "getmeili/meilisearch:v1.54.2"
START_AND_CHECK = r'''
"$@" &
server_pid=$!
trap 'kill "$server_pid" 2>/dev/null || true; wait "$server_pid" 2>/dev/null || true' EXIT
for attempt in $(seq 1 100); do
    if ! kill -0 "$server_pid" 2>/dev/null; then
        wait "$server_pid"
        exit 1
    fi
    if curl --silent --fail http://127.0.0.1:7700/health >/dev/null; then
        exit 0
    fi
    sleep 0.1
done
exit 1
'''


class MeilisearchStartupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("docker"):
            raise unittest.SkipTest("Docker is required for Meilisearch startup checks")
        result = subprocess.run(
            ["docker", "image", "inspect", IMAGE], capture_output=True, text=True, timeout=15,
        )
        if result.returncode:
            raise unittest.SkipTest("Running Docker and a locally available Meilisearch image are required")
        cls.default_command = json.loads(result.stdout)[0]["Config"]["Cmd"]

    def check_startup(self, allowed_networks):
        with tempfile.TemporaryDirectory(prefix="beanff-meili-startup-") as directory:
            env_file = Path(directory) / ".env"
            contents = "APP_ENV=production\nMEILI_MASTER_KEY=synthetic-integration-test-key\n"
            if allowed_networks is not None:
                contents += f"MEILI_ALLOWED_IP_NETWORKS={allowed_networks}\n"
            env_file.write_text(contents, encoding="utf-8")
            environment = os.environ.copy()
            for key in ("MEILI_ALLOWED_IP_NETWORKS", "MEILI_MASTER_KEY", "APP_ENV", "COMPOSE_PROJECT_NAME"):
                environment.pop(key, None)
            result = subprocess.run(
                ["docker", "compose", "--project-directory", directory, "--env-file", str(env_file),
                 "-f", str(COMPOSE_FILE), "config", "--format", "json"],
                env=environment, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            service = json.loads(result.stdout)["services"]["meilisearch"]
            if allowed_networks:
                self.assertEqual(service["environment"]["MEILI_EXPERIMENTAL_ALLOWED_IP_NETWORKS"], allowed_networks)
            name = "beanff-meili-test-" + uuid.uuid4().hex[:12]
            # `compose config` re-escapes dollars for reuse as Compose input.
            # Run through Compose too, preserving its real command interpolation.
            # The isolated service has no host ports, mounts, or external network.
            isolated = Path(directory) / "isolated.json"
            service["environment"]["MEILI_NO_ANALYTICS"] = "true"
            isolated.write_text(json.dumps({"services": {"meilisearch": {
                "image": service["image"],
                "network_mode": "none",
                "environment": service["environment"],
                "command": ["/bin/sh", "-c", START_AND_CHECK.replace("$", "$$"), "--",
                            *(service.get("command") or self.default_command)],
            }}}), encoding="utf-8")
            command = ["docker", "compose", "--project-name", name, "--env-file", str(env_file),
                       "-f", str(isolated), "run", "--rm", "--no-deps", "--name", name, "meilisearch"]
            try:
                result = subprocess.run(command, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            finally:
                subprocess.run(["docker", "rm", "--force", name], capture_output=True, timeout=15)

    def test_starts_when_optional_network_allowlist_is_empty(self):
        self.check_startup("")

    def test_starts_when_optional_network_allowlist_is_unset(self):
        self.check_startup(None)

    def test_starts_with_explicit_ipv4_and_ipv6_networks(self):
        self.check_startup("192.168.0.184/32,fd00::1/128")


if __name__ == "__main__":
    unittest.main()
