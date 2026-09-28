# /src/models/base.py

import enum
from datetime import datetime

from sqlalchemy import JSON, DateTime, MetaData, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

JSON_LIST = JSON().with_variant(JSONB(), "postgresql")


def enum_values(enum_class: type[enum.Enum]) -> list[str]:
    """Enum columns must render their values ('user'), not their Python member names ('USER') —
    otherwise the database holds a spelling no hand-written query uses.
    """
    return [member.value for member in enum_class]


def enum_check_clause(column: str, enum_class: type[enum.Enum]) -> str:
    """SQL text for a `<column> IN (...)` CHECK clause, built from an enum's values so the enum
    stays the single source of truth for the vocabulary a migration bakes in.
    """
    values = ", ".join(f"'{value}'" for value in enum_values(enum_class))
    return f"{column} IN ({values})"


class Base(DeclarativeBase):
    """The declarative base every ORM model inherits from."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """created_at / updated_at, defaulted by the database rather than by Python."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
