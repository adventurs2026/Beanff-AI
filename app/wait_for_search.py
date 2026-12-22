import sys
import time
import urllib.error
import urllib.request

from app.settings import get_settings


def main() -> int:
    settings = get_settings()
    url = settings.meili_url.rstrip("/") + "/health"
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    print("Meilisearch is ready.")
                    return 0
        except (urllib.error.URLError, TimeoutError):
            time.sleep(2)
    print(f"Meilisearch did not become ready at {url}.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
