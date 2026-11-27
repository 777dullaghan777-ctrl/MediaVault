"""Application settings.

Configuration is read from environment variables prefixed with ``MEDIAVAULT_``
(e.g. ``MEDIAVAULT_DATABASE_URL``). There is no required configuration for
local development: the default database lives in the repository ``data/``
directory.
"""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/ -> app/config.py
BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
DATA_DIR = REPO_DIR / "data"

DEFAULT_DATABASE_URL = f"sqlite:///{(DATA_DIR / 'mediavault.db').as_posix()}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MEDIAVAULT_",
        env_file=REPO_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = DEFAULT_DATABASE_URL
    rawg_api_key: str | None = None
    tmdb_access_token: str | None = None
    tmdb_api_key: str | None = None
    proxy_url: str | None = None
    ai_api_key: str | None = None
    ai_base_url: str = "https://api.openai.com/v1"
    ai_model: str = "gpt-4o-mini"


settings = Settings()
