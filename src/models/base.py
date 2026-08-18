# /src/models/base.py

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Constraint naming convention. Without one, Postgres invents the names of indexes
# and constraints itself, autogenerate emits None where a name belongs, and a
# downgrade that has to drop a constraint has nothing to call it. Fixed here before
# the first table exists, so every migration from the first one on is reversible.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """The declarative base every ORM model inherits from.

    Alembic diffs Base.metadata against the live database, so a model file nobody
    imports is invisible to autogenerate — models/__init__.py is where models get
    imported for exactly that reason.
    """

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
