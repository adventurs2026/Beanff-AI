import meilisearch

from app.settings import Settings


def get_client(settings: Settings) -> meilisearch.Client:
    return meilisearch.Client(settings.meili_url.rstrip("/"), settings.meili_master_key or None)
