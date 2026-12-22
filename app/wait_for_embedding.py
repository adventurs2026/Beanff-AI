"""Keep the admin site available while startup waits for its search configuration."""

import asyncio
import sys

from app.search.client import get_client
from app.search.indexer import ensure_index
from app.services.admin_settings import settings_status
from app.settings import get_base_settings


async def wait_for_embedding() -> None:
    base = get_base_settings()
    # A fresh deployment needs an index before the website can submit a named
    # embedder. Omit embeddings here; only ingestion uses the selected model.
    # ensure_index updates attributes without deleting existing vectors/documents.
    setup_settings = base.model_copy(update={"embedding_provider": "", "embedding_model": ""})
    await asyncio.to_thread(ensure_index, get_client(base), setup_settings)
    print(f"Admin website: {base.admin_public_url.rstrip('/')}/admin", flush=True)
    print("Save an OpenRouter embedding model, or explicitly select Keyword search only and Apply settings.", flush=True)
    print("Keep this script running; ingestion continues automatically when the selection is ready.", flush=True)
    last_message = None
    while True:
        # Reconcile durable tasks here as well as in the UI, so closing the
        # browser after saving cannot leave startup waiting for activation.
        status = await settings_status()
        update = status["update"]["state"]
        mode = status["values"]["embedding_mode"]
        configured = mode in {"openrouter", "keyword"} or (
            mode == "existing" and bool(base.embedding_provider.strip() and base.embedding_model.strip())
        )
        if update == "idle" and configured:
            print("Search configuration is ready. Continuing ingestion with the saved settings.", flush=True)
            return
        message = {
            "indexing": "Waiting for the selected embedding model to finish preparing...",
            "failed": "The embedding update failed. Correct the selection in Settings and apply it again; ingestion is paused.",
        }.get(update, "Waiting for a search configuration to be saved in Settings...")
        if message != last_message:
            print(message, flush=True)
            last_message = message
        await asyncio.sleep(2)


def main() -> int:
    try:
        asyncio.run(wait_for_embedding())
    except KeyboardInterrupt:
        print("Startup interrupted; Docker services remain running. Rerun start-server.sh to continue ingestion.", flush=True)
        return 130
    except Exception:
        print("Search setup could not be checked. Docker services remain running; check the search service and saved settings, then rerun start-server.sh.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
