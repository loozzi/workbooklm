"""suggested_questions

Follow-up chips on each answer, and a notebook's starter questions with the
fingerprint of the source set they were generated from. All nullable: every existing
row simply has none yet, which is what NULL means for all three.

Revision ID: c3f9a1d7e524
Revises: b7e41c9d20a3
Create Date: 2026-09-24 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c3f9a1d7e524'
down_revision: Union[str, Sequence[str], None] = 'b7e41c9d20a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON_LIST = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('chat_answers', sa.Column('suggested_questions', JSON_LIST, nullable=True))
    op.add_column('notebooks', sa.Column('starter_questions', JSON_LIST, nullable=True))
    op.add_column(
        'notebooks', sa.Column('starter_fingerprint', sa.String(length=64), nullable=True)
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('notebooks', 'starter_fingerprint')
    op.drop_column('notebooks', 'starter_questions')
    op.drop_column('chat_answers', 'suggested_questions')
