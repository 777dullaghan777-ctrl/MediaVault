"""Tests for the Alembic migration foundation."""

from __future__ import annotations

from pathlib import Path

import sqlalchemy
from alembic import command
from alembic.config import Config

from app.database.models import Base, create_engine_with_pragmas

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _upgrade_head(tmp_path):
    """Run ``alembic upgrade head`` against a throwaway SQLite file.

    The URL is passed as a Config main option so the migration does not depend
    on the order in which ``app.config`` was imported.
    """
    db_url = f"sqlite:///{(tmp_path / 'migration.db').as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")
    return db_url


def test_migrations_create_full_schema(tmp_path):
    db_url = _upgrade_head(tmp_path)

    engine = sqlalchemy.create_engine(db_url)
    inspector = sqlalchemy.inspect(engine)
    stmt = sqlalchemy.text("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    with engine.connect() as connection:
        tables = {row[0] for row in connection.execute(stmt)}
    assert {"alembic_version", "categories", "media_items", "user_library"} <= tables

    # Guard against drift: every model column must exist after migration.
    for table in Base.metadata.tables.values():
        migrated = {c["name"]: c["nullable"] for c in inspector.get_columns(table.name)}
        expected = {c.name: c.nullable for c in table.columns}
        assert migrated == expected, table.name

    engine.dispose()


def test_engine_applies_sqlite_pragmas(tmp_path):
    db_url = _upgrade_head(tmp_path)

    engine = create_engine_with_pragmas(db_url)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == 5000
    engine.dispose()
