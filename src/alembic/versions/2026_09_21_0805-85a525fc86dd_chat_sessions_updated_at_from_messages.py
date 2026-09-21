"""chat_sessions_updated_at_from_messages

Data only. Until now a message did not bump its session's `updated_at` (the column's
`onupdate` fires on the session row, and a message is an insert elsewhere), so every
existing session carries its creation or last-rename time. Recompute it as the later
of that and its newest message, so the list is ordered by activity from the start.

Revision ID: 85a525fc86dd
Revises: 6e8859131826
Create Date: 2026-09-21 08:05:20.285284

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '85a525fc86dd'
down_revision: Union[str, Sequence[str], None] = '6e8859131826'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Move each session's `updated_at` up to its newest message, never back."""
    sessions = sa.table(
        "chat_sessions",
        sa.column("id", sa.Uuid()),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    messages = sa.table(
        "chat_messages",
        sa.column("session_id", sa.Uuid()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    newest = (
        sa.select(sa.func.max(messages.c.created_at))
        .where(messages.c.session_id == sessions.c.id)
        .scalar_subquery()
    )
    op.execute(
        sa.update(sessions)
        .where(newest > sessions.c.updated_at)
        .values(updated_at=newest)
    )


def downgrade() -> None:
    """Nothing to undo: the old values were wrong, and a later one is still valid."""
