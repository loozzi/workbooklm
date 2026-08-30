# /src/models/base.py

import enum
from datetime import datetime

from sqlalchemy import JSON, DateTime, MetaData, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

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

# JSONB on Postgres, plain JSON everywhere else. The variant is what lets the unit
# tests run the real models against SQLite instead of a stand-in.
JSON_LIST = JSON().with_variant(JSONB(), "postgresql")


def enum_values(enum_class: type[enum.Enum]) -> list[str]:
    """Enum columns must render their values ('user'), not their Python member names
    ('USER') — otherwise the database holds a spelling no hand-written query uses."""
    return [member.value for member in enum_class]


def enum_check_clause(column: str, enum_class: type[enum.Enum]) -> str:
    """SQL text for a `<column> IN (...)` CHECK clause, built from an enum's values so
    the enum stays the single source of truth for the vocabulary a migration bakes in.

    Lives here rather than beside its first caller because a hand-typed copy of the
    vocabulary drifts the moment the enum changes, and every model that constrains an
    enum column needs the same guarantee.
    """
    values = ", ".join(f"'{value}'" for value in enum_values(enum_class))
    return f"{column} IN ({values})"


class Base(DeclarativeBase):
    """The declarative base every ORM model inherits from.

    Alembic diffs Base.metadata against the live database, so a model file nobody
    imports is invisible to autogenerate — models/__init__.py is where models get
    imported for exactly that reason.
    """

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """created_at / updated_at, defaulted by the database rather than by Python.

    server_default means a row inserted by a migration or by hand gets the columns
    too, and every row's timestamp comes from one clock — the database's — instead of
    from whichever machine happened to run the insert.
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
