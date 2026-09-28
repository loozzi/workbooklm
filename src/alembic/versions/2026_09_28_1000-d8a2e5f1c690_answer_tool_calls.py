"""answer_tool_calls

The agent's tool calls on each answer, as the `tool` events left them. Nullable:
an existing answer, and every answer from the RAG engine, made none.

Revision ID: d8a2e5f1c690
Revises: c3f9a1d7e524
Create Date: 2026-09-28 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'd8a2e5f1c690'
down_revision: Union[str, Sequence[str], None] = 'c3f9a1d7e524'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON_LIST = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('chat_answers', sa.Column('tool_calls', JSON_LIST, nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('chat_answers', 'tool_calls')
