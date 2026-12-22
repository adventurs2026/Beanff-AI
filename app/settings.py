from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", case_sensitive=False, extra="ignore")

    app_env: str = "development"
    app_version: str = "0.1.0"
    state_dir: Path = Path(__file__).resolve().parents[1] / "data" / "state"
    knowledge_source_dir: Path = Path(__file__).resolve().parents[1] / "data" / "sources"
    knowledge_poll_seconds: float = 5.0
    admin_public_url: str = "https://api.beanff.com"
    admin_allowed_origins: str = "https://api.beanff.com,https://apibeanff.uatsphere.ca"
    admin_session_seconds: int = 3600
    cors_allowed_origins: str = "http://localhost:3000,http://localhost:8080"
    wordpress_public_url: str = "https://beanff.uatsphere.ca"
    meili_url: str = "http://localhost:7700"
    meili_master_key: str = ""
    meili_index_uid: str = "beanff_coffee_v1"
    embedding_provider: str = ""
    embedding_model: str = ""
    embedding_name: str = "default"
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_dimensions: int | None = None
    embedding_request_json: str = ""
    embedding_response_json: str = ""
    search_semantic_ratio: float = 0.5
    openrouter_api_key: str = ""
    chat_temperature: float = 0.3
    chat_timeout_seconds: float = 60.0
    agent_shared_secret: str = ""
    assistant_top_k: int = 6
    max_question_chars: int = 4000
    max_history_messages: int = 12

    @field_validator("wordpress_public_url")
    @classmethod
    def validate_wordpress_public_url(cls, value: str) -> str:
        parsed = urlsplit(value.strip())
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.password or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment):
            raise ValueError("WORDPRESS_PUBLIC_URL must be an exact HTTP(S) origin")
        return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), "", "", ""))

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_base_settings() -> Settings:
    return Settings()


def get_settings() -> Settings:
    # Import lazily: runtime schemas depend on the settings type, not its loader.
    from app.runtime_config import apply_runtime_settings

    return apply_runtime_settings(get_base_settings())
