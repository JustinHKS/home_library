"""Application settings, loaded from environment variables and an optional .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic import PositiveInt, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Placeholder so `uv run` works out of the box locally; rejected in production (see below).
DEV_SECRET_KEY = "dev-insecure-change-me"  # noqa: S105


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Home Library"
    secret_key: str = DEV_SECRET_KEY
    data_dir: Path = Path("data")
    https_only: bool = False
    google_books_api_key: str | None = None
    log_level: str = "INFO"
    session_max_age_days: PositiveInt = 30
    # Base for links the app hands out (invites), e.g. https://books.yourdomain.com
    # If unset, the address the admin is browsing on is used.
    public_base_url: str | None = None
    # Trust Cloudflare's CF-Connecting-IP header for the visitor's IP (production behind the
    # tunnel only; the app port must not be reachable any other way).
    trust_proxy_headers: bool = False
    # "Send to Dropbox" (optional): a Dropbox app with Full Dropbox access. When unset the
    # feature is hidden. Register <PUBLIC_BASE_URL>/dropbox/callback as a redirect URI.
    dropbox_app_key: str | None = None
    dropbox_app_secret: str | None = None
    dropbox_default_folder: str = "/Books"
    # Sign in with Cloudflare (optional; docs/DEPLOY.md). When unset the button is hidden.
    cloudflare_login_issuer: str | None = None
    cloudflare_login_client_id: str | None = None
    cloudflare_login_client_secret: str | None = None
    # Recommendations: semantic matching with a small local embedding model (fastembed/ONNX).
    # The Docker image bakes the model into /app/models; set SEMANTIC_SEARCH=false to use
    # keyword matching only.
    semantic_search: bool = True
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_model_dir: Path | None = None

    @property
    def dropbox_enabled(self) -> bool:
        return bool(self.dropbox_app_key and self.dropbox_app_secret)

    @property
    def cloudflare_login_enabled(self) -> bool:
        return bool(
            self.cloudflare_login_issuer
            and self.cloudflare_login_client_id
            and self.cloudflare_login_client_secret
        )

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.data_dir / 'library.db'}"

    @model_validator(mode="after")
    def _require_real_secret_in_production(self) -> "Settings":
        if self.https_only and self.secret_key in (DEV_SECRET_KEY, "change-me", ""):
            raise ValueError("SECRET_KEY must be set to a random value when HTTPS_ONLY=true")
        if self.https_only and not (self.public_base_url or "").startswith("https://"):
            # Behind the tunnel the app can't see its public address, so invite links
            # would point at http:// or an internal host.
            raise ValueError(
                "PUBLIC_BASE_URL must be set to the https:// address when HTTPS_ONLY=true"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
