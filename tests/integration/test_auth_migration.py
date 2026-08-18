# /tests/integration/test_auth_migration.py
"""The migration against a real Postgres.

Run `make up` first. Without Postgres the file skips rather than failing — an
integration test that goes red for missing infrastructure tells you nothing.
"""

import socket

import pytest
from sqlalchemy import text

from config import get_settings
from services.database import Database


def _reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture
async def database():
    settings = get_settings().database
    if not _reachable(settings.host, settings.port):
        pytest.skip(f"No Postgres reachable at {settings.host}:{settings.port}")
    async with Database(settings) as db:
        yield db


async def test_users_table_exists_with_the_columns_the_request_path_reads(database) -> None:
    async with database.session() as session:
        columns = set(
            await session.scalars(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'users'"
                )
            )
        )
    assert {"id", "firebase_uid", "email", "role", "is_active", "last_seen_at"} <= columns


async def test_the_role_enum_holds_lowercase_values(database) -> None:
    """'USER' in the database would mean every hand-written query misses."""
    async with database.session() as session:
        labels = set(
            await session.scalars(
                text(
                    "SELECT enumlabel FROM pg_enum "
                    "JOIN pg_type ON pg_type.oid = pg_enum.enumtypid "
                    "WHERE pg_type.typname = 'user_role'"
                )
            )
        )
    assert labels == {"user", "admin"}


async def test_admin_actions_target_id_has_no_foreign_key(database) -> None:
    """An audit row must survive the deletion of what it describes."""
    async with database.session() as session:
        constrained = set(
            await session.scalars(
                text(
                    "SELECT kcu.column_name FROM information_schema.table_constraints tc "
                    "JOIN information_schema.key_column_usage kcu "
                    "  ON tc.constraint_name = kcu.constraint_name "
                    "WHERE tc.table_name = 'admin_actions' "
                    "  AND tc.constraint_type = 'FOREIGN KEY'"
                )
            )
        )
    assert "target_id" not in constrained
    assert {"admin_user_id", "target_owner_id"} <= constrained
