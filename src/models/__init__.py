# /src/models/__init__.py
"""ORM models.

Every model must be imported here. Alembic autogenerate only sees what has been
registered on Base.metadata by import time, and a table missing from metadata reads
as "drop this table" in the generated migration.
"""

from models.base import Base

__all__ = ["Base"]
