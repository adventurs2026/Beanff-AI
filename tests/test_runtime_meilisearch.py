"""Optional real-server regression for additive named embedder changes.

Uses only the locally available pinned image, a disposable network-none
container, and synthetic userProvided vectors. The installed Python SDK runs
unchanged; its HTTP transport executes curl inside the isolated container.
There are no host ports, mounts, external services, or provider credentials.
"""

import shutil
import subprocess
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import uuid

import meilisearch
import requests


IMAGE = "getmeili/meilisearch:v1.54.2"
KEY = "synthetic-runtime-embedder-test-key"
ORIGIN = "http://127.0.0.1:7700"
READY = """
for attempt in $(seq 1 100); do
    if curl --silent --fail http://127.0.0.1:7700/health >/dev/null; then exit 0; fi
    sleep 0.1
done
exit 1
"""


class RuntimeMeilisearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("docker"):
            raise unittest.SkipTest("Docker is required for isolated Meilisearch embedder checks")
        image = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True,
                               text=True, timeout=15)
        if image.returncode:
            raise unittest.SkipTest("A running Docker daemon and the locally pinned image are required")
        cls.name = "beanff-runtime-test-" + uuid.uuid4().hex[:12]
        cls.addClassCleanup(lambda: subprocess.run(["docker", "rm", "--force", cls.name],
                                                   capture_output=True, timeout=15))
        started = subprocess.run([
            "docker", "run", "--detach", "--rm", "--pull=never", "--name", cls.name,
            "--network", "none", "--env", "MEILI_ENV=production",
            "--env", "MEILI_MASTER_KEY=" + KEY, "--env", "MEILI_NO_ANALYTICS=true", IMAGE,
        ], capture_output=True, text=True, timeout=20)
        if started.returncode:
            raise AssertionError(started.stderr)
        ready = subprocess.run(["docker", "exec", cls.name, "/bin/sh", "-c", READY],
                               capture_output=True, text=True, timeout=20)
        if ready.returncode:
            raise AssertionError("The isolated Meilisearch server did not become healthy: " + ready.stderr)

        # Preserve the SDK's serialization, methods, and response handling. Only
        # transport changes so no host port or connected container is needed.
        def send(_session, request, **_kwargs):
            target = urlsplit(request.url)
            if f"{target.scheme}://{target.netloc}" != ORIGIN:
                raise AssertionError("Integration requests must remain inside isolated Meilisearch")
            command = ["docker", "exec", "--interactive", cls.name, "curl", "--silent", "--show-error",
                       "--max-time", "10", "--request", request.method,
                       "--write-out", "\n%{http_code}"]
            for header, value in request.headers.items():
                if header.casefold() in {"authorization", "content-type", "accept"}:
                    command.extend(["--header", f"{header}: {value}"])
            body = request.body
            if body is not None:
                command.extend(["--data-binary", "@-"])
            command.append(request.url)
            if isinstance(body, str):
                body = body.encode("utf-8")
            result = subprocess.run(command, input=body, capture_output=True, timeout=15)
            if result.returncode:
                raise AssertionError(result.stderr.decode("utf-8", errors="replace"))
            content, _, code = result.stdout.rpartition(b"\n")
            response = requests.Response()
            response.status_code = int(code)
            response._content = content
            response.url = request.url
            response.request = request
            response.headers["Content-Type"] = "application/json"
            return response

        transport = patch("requests.sessions.Session.send", new=send)
        transport.start()
        cls.addClassCleanup(transport.stop)
        cls.client = meilisearch.Client(ORIGIN, KEY, timeout=10)
        cls.version = cls.client.get_version()
        if cls.version.get("pkgVersion") != "1.54.2":
            raise AssertionError(f"Expected Meilisearch 1.54.2, received {cls.version}")

    def setUp(self):
        uid = "runtime-" + uuid.uuid4().hex[:12]
        self.wait_success(self.client.create_index(uid, {"primaryKey": "id"}))
        self.index = self.client.index(uid)
        self.wait_success(self.index.update_settings({
            "filterableAttributes": ["category"],
            "embedders": {"default": {"source": "userProvided", "dimensions": 2}},
        }))
        self.documents = [
            {"id": 1, "title": "Bright coffee", "category": "coffee", "_vectors": {"default": [1.0, 0.0]}},
            {"id": 2, "title": "Chocolate coffee", "category": "coffee", "_vectors": {"default": [0.0, 1.0]}},
        ]
        self.wait_success(self.index.add_documents(self.documents))

    def wait(self, task):
        return self.client.wait_for_task(task.task_uid, timeout_in_ms=20_000, interval_in_ms=50)

    def wait_success(self, task):
        completed = self.wait(task)
        self.assertEqual(completed.status, "succeeded", str(completed))
        return completed

    def best_hit(self, embedder, vector):
        response = self.index.search("", {"vector": vector, "hybrid": {
            "embedder": embedder, "semanticRatio": 1.0,
        }, "filter": "category = coffee", "limit": 1})
        return response["hits"][0]["id"]

    def vectors(self, document_id):
        document = self.index.get_document(document_id, {"retrieveVectors": "true"})
        return document._vectors

    def embedders(self):
        return self.index.get_embedders().model_dump(by_alias=True)["embedders"]

    def test_sdk_patch_preserves_existing_vectors_and_allows_returning_to_old_embedder(self):
        original_vectors = [self.vectors(document_id) for document_id in (1, 2)]
        self.assertEqual(self.best_hit("default", [1.0, 0.0]), 1)

        # userProvided has no remote generation step, so supply the candidate
        # vectors before configuring its name. An explicit null opts documents
        # out of the additional name used by the ingest settings check below.
        for document, vector in zip(self.documents, [[0.0, 1.0, 0.0], [1.0, 0.0, 0.0]]):
            document["_vectors"]["beanff-admin-candidate"] = vector
            document["_vectors"]["another-name"] = None
        self.wait_success(self.index.update_documents(self.documents))

        # The runtime settings service calls precisely this SDK/PATCH operation.
        self.wait_success(self.index.update_embedders({
            "beanff-admin-candidate": {"source": "userProvided", "dimensions": 3},
        }))
        embedders = self.embedders()
        self.assertEqual(set(embedders), {"default", "beanff-admin-candidate"})
        self.assertEqual(embedders["default"]["dimensions"], 2)
        self.assertEqual(self.index.get_settings()["filterableAttributes"], ["category"])
        self.assertEqual(self.index.get_stats().number_of_documents, 2)
        for position, document_id in enumerate((1, 2)):
            self.assertEqual(self.vectors(document_id)["default"], original_vectors[position]["default"])

        self.assertEqual(self.best_hit("beanff-admin-candidate", [1.0, 0.0, 0.0]), 2)
        # Returning to the old name must immediately use the original vectors.
        self.assertEqual(self.best_hit("default", [1.0, 0.0]), 1)

        # Ingest uses the broader PATCH /settings route; it must merge names too.
        self.wait_success(self.index.update_settings({
            "embedders": {"another-name": {"source": "userProvided", "dimensions": 4}},
        }))
        self.assertEqual(set(self.embedders()), {"default", "beanff-admin-candidate", "another-name"})
        self.assertEqual(self.best_hit("default", [1.0, 0.0]), 1)
        self.assertEqual(self.best_hit("beanff-admin-candidate", [1.0, 0.0, 0.0]), 2)

    def test_failed_embedding_reconfiguration_retains_document_vectors_and_settings(self):
        original_vectors = self.vectors(1)
        # Missing candidate vectors make userProvided indexing fail after task
        # submission, without any HTTP provider. The task must not partially
        # commit its candidate configuration or affect the active vectors.
        failed = self.wait(self.index.update_embedders({
            "failed-candidate": {"source": "userProvided", "dimensions": 4},
        }))
        self.assertEqual(failed.status, "failed", str(failed))
        self.assertEqual(failed.error["code"], "vector_embedding_error")
        self.assertEqual(set(self.embedders()), {"default"})
        self.assertEqual(self.embedders()["default"]["dimensions"], 2)
        self.assertEqual(self.vectors(1)["default"], original_vectors["default"])
        self.assertEqual(self.index.get_stats().number_of_documents, 2)
        self.assertEqual(self.best_hit("default", [1.0, 0.0]), 1)


if __name__ == "__main__":
    unittest.main()
