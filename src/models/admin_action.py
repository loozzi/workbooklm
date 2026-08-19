# /src/models/admin_action.py

import enum
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, func
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base
from models.user import JSON_LIST, enum_values


def enum_check_clause(column: str, enum_class: type[enum.Enum]) -> str:
    """SQL text for a `<column> IN (...)` CHECK clause, built from an enum's values so
    the enum stays the single source of truth for the vocabulary a migration bakes in."""
    values = ", ".join(f"'{value}'" for value in enum_values(enum_class))
    return f"{column} IN ({values})"


class AdminActionType(enum.StrEnum):
    """Every action an admin can take against data that is not theirs.

    The four notebook and source values are unused until Phase 2 creates those
    tables. They are defined now so the column's CHECK constraint does not have to
    change when `owned_notebook` lands.
    """

    READ_NOTEBOOK = "read_notebook"
    DELETE_NOTEBOOK = "delete_notebook"
    READ_SOURCE = "read_source"
    READ_CHAT_SESSION = "read_chat_session"
    CHANGE_ROLE = "change_role"
    DEACTIVATE_USER = "deactivate_user"
    REACTIVATE_USER = "reactivate_user"


class AdminActionTarget(enum.StrEnum):
    USER = "user"
    NOTEBOOK = "notebook"
    SOURCE = "source"
    CHAT_SESSION = "chat_session"


class AdminAction(Base):
    """The audit trail that pays for admin's reach.

    One row per action an admin takes against a resource they do *not* own. Actions
    on their own data write nothing: a log that records ordinary work stops being
    read, and a log nobody reads is not a control.

    No `updated_at` and no TimestampMixin — an audit row that can be updated is not
    an audit row.
    """

    __tablename__ = "admin_actions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # RESTRICT: the trail outlives the convenience of deleting an account. A user
    # who has taken admin actions cannot be deleted out of the record.
    admin_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    # native_enum=False renders VARCHAR rather than a Postgres ENUM type: adding a
    # value to an audit vocabulary should be an ordinary migration, not an ALTER TYPE
    # that cannot run inside a transaction. create_constraint=False here because the
    # CHECK that enforces the vocabulary is declared explicitly below, in
    # __table_args__ — a constraint the type synthesizes itself is "type-bound" and
    # invisible to Alembic's autogenerate diff (SQLAlchemy #3260), which makes every
    # future `alembic revision --autogenerate` propose dropping it forever. An
    # explicit CheckConstraint emits the identical DDL and stays visible.
    action: Mapped[AdminActionType] = mapped_column(
        Enum(
            AdminActionType,
            name="admin_action_type_enum",
            native_enum=False,
            length=64,
            values_callable=enum_values,
            create_constraint=False,
        ),
        nullable=False,
    )
    target_type: Mapped[AdminActionTarget] = mapped_column(
        Enum(
            AdminActionTarget,
            name="admin_action_target_enum",
            native_enum=False,
            length=32,
            values_callable=enum_values,
            create_constraint=False,
        ),
        nullable=False,
    )
    # Deliberately not a foreign key — the most important row in an audit log is
    # often the one describing something that no longer exists.
    target_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    target_owner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    detail_json: Mapped[dict | None] = mapped_column(JSON_LIST)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # "what did this admin do" and "who touched this resource" — the only two
        # questions an audit log is ever asked.
        Index("ix_admin_actions_admin_user_id_created_at", "admin_user_id", created_at.desc()),
        Index(
            "ix_admin_actions_target_created_at",
            "target_type",
            "target_id",
            created_at.desc(),
        ),
        CheckConstraint(
            enum_check_clause("action", AdminActionType), name="admin_action_type"
        ),
        CheckConstraint(
            enum_check_clause("target_type", AdminActionTarget), name="admin_action_target"
        ),
    )
