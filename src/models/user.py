# /src/models/user.py

import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, TimestampMixin

# JSONB on Postgres, plain JSON everywhere else. The variant is what lets the unit
# tests run the real models against SQLite instead of a stand-in.
JSON_LIST = JSON().with_variant(JSONB(), "postgresql")


def enum_values(enum_class: type[enum.Enum]) -> list[str]:
    """Enum columns must render their values ('user'), not their Python member names
    ('USER') — otherwise the database holds a spelling no hand-written query uses."""
    return [member.value for member in enum_class]


class UserRole(enum.StrEnum):
    USER = "user"
    ADMIN = "admin"


class User(TimestampMixin, Base):
    """Identity mirrored from Firebase, plus the one column Firebase does not own.

    No password hash, no salt, no reset token, no session table. That absence is the
    whole argument for delegating identity: none of it is code this project has to
    get right.

    `role` is authoritative and is read from here on every request, never from a
    token claim — a claim is baked into a token that lives up to an hour, so a
    demotion would not take effect until the client refreshed. The same query
    returns `is_active`, which is this system's own revocation switch and is
    immediate.
    """

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # The token's `sub` claim, and the per-request lookup. Stable across provider
    # linking, which is why nothing else in the schema points at it — every foreign
    # key targets `id`, because the provider is replaceable and our keys are not.
    firebase_uid: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255))
    photo_url: Mapped[str | None] = mapped_column(String(1000))
    # ["google.com"], ["github.com", "google.com"]. Observability only — never read
    # for an authorization decision.
    auth_providers: Mapped[list[str]] = mapped_column(
        JSON_LIST, nullable=False, default=list, server_default=text("'[]'")
    )
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, name="user_role", values_callable=enum_values),
        nullable=False,
        default=UserRole.USER,
        server_default=UserRole.USER.value,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # Written at most once per auth.last_seen_throttle_seconds — an SSE chat must
    # not turn every request into a database write.
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def __repr__(self) -> str:
        return f"<User {self.email} role={self.role.value} active={self.is_active}>"
