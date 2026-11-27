"""Explicit application bootstrap: run Alembic migrations, then seed.

Every schema change must ship as an Alembic revision; the application never
calls ``Base.metadata.create_all``. ``bootstrap()`` upgrades the database to
``head`` programmatically so a fresh checkout starts with the correct schema.
"""

from __future__ import annotations

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config

from app.config import BACKEND_DIR, settings
from app.database.seed import seed_categories
from app.database.session import SessionLocal

logger = logging.getLogger(__name__)

ALEMBIC_INI = BACKEND_DIR / "alembic.ini"
ALEMBIC_DIR = BACKEND_DIR / "alembic"


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    prefix = "sqlite:///"
    if not database_url.startswith(prefix):
        return
    raw_path = database_url.removeprefix(prefix).split("?", 1)[0]
    if not raw_path or raw_path.startswith(":memory:"):
        return
    Path(raw_path).parent.mkdir(parents=True, exist_ok=True)


def run_migrations() -> None:
    """Apply all pending Alembic revisions up to ``head``."""
    if not ALEMBIC_INI.is_file():
        raise RuntimeError(f"alembic.ini not found: {ALEMBIC_INI}")
    alembic_config = Config(str(ALEMBIC_INI))
    alembic_config.set_main_option("script_location", str(ALEMBIC_DIR))
    command.upgrade(alembic_config, "head")


def bootstrap() -> None:
    """Bring the database to a known-good state.

    1. apply migrations (single source of truth for the schema),
    2. seed the fixed category rows (idempotent).
    """
    logger.info("Bootstrapping database: %s", settings.database_url)
    _ensure_sqlite_parent_dir(settings.database_url)
    run_migrations()
    with SessionLocal() as db:
        seed_categories(db)
    logger.info("Database bootstrap complete")
