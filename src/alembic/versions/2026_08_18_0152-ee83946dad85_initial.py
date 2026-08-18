"""initial

An empty baseline. It creates no tables — it exists so alembic_version has a
row from the start and every later migration chains off a fixed root.

Revision ID: ee83946dad85
Revises: 
Create Date: 2026-08-18 01:52:57.712279

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'ee83946dad85'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
