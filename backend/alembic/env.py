from logging.config import fileConfig

import os

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import settings
from app.database.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# URL precedence (highest first):
#   1. an explicit ``sqlalchemy.url`` already on the Alembic Config -- set by
#      the caller (``Config.set_main_option`` in tests/scripts) or present in
#      alembic.ini. It names the exact database that was requested, so it must
#      never be silently replaced;
#   2. the runtime ``MEDIAVAULT_DATABASE_URL`` environment variable, read
#      lazily (not through the cached Settings instance) so application
#      bootstrap always retargets the migration;
#   3. ``settings.database_url`` (application default).
_PLACEHOLDER_URLS = frozenset({"", "driver://user:pass@localhost/dbname"})

configured_url = config.get_main_option("sqlalchemy.url")
if configured_url is not None and configured_url.strip() not in _PLACEHOLDER_URLS:
    database_url = configured_url
else:
    database_url = os.environ.get("MEDIAVAULT_DATABASE_URL") or settings.database_url
config.set_main_option("sqlalchemy.url", database_url)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
