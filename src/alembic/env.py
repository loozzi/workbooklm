# /src/alembic/env.py

import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from config import get_settings
from models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# The DSN comes from settings, never from alembic.ini: one source of truth with the
# app, and no database password living in a versioned file. The %-escaping is for
# configparser, which would otherwise read a percent-encoded password as a token.
config.set_main_option("sqlalchemy.url", get_settings().database.dsn.replace("%", "%%"))

# Autogenerate diffs this against the live database. It is populated by importing
# models — see models/__init__.py.
target_metadata = Base.metadata

# compare_type / compare_server_default: off by default, which means a changed column
# type or default silently produces an empty migration.
CONTEXT_OPTS = {
    "target_metadata": target_metadata,
    "compare_type": True,
    "compare_server_default": True,
}


def run_migrations_offline() -> None:
    """Render migrations as SQL text instead of running them (`alembic upgrade --sql`).

    Needs no database and no DBAPI — useful for reviewing a migration, or handing the
    SQL to whoever owns production.
    """
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        **CONTEXT_OPTS,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, **CONTEXT_OPTS)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Alembic's migration API is synchronous, so run it inside run_sync on an async
    connection — asyncpg is the only driver configured for this project."""
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        # NullPool: a migration is one short-lived connection; pooling it serves nothing.
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
