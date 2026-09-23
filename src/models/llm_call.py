# /src/models/llm_call.py

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    desc,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, enum_check_clause, enum_values


class LlmCallStatus(enum.StrEnum):
    OK = "ok"
    ERROR = "error"


class LlmCall(Base):
    """The cost ledger: one row per attempted call to a text-generating model (§4.1).

    Counts and money only — never prompt or completion text (§8.3). Every foreign key
    is ON DELETE SET NULL: spend history outlives the notebook, the account, the
    answer and the job it was spent on, and a cascade would quietly shrink last
    month's bill whenever someone tidied up.

    No `TimestampMixin`: a ledger row is written once and never updated, so an
    `updated_at` would only ever equal `created_at`.
    """

    __tablename__ = "llm_calls"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    notebook_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("notebooks.id", ondelete="SET NULL"), nullable=True
    )
    # The *answer*, not the question (D40): every retry is its own bill, and
    # "what did retrying cost?" is exactly the question that becomes worth asking
    # the moment retrying exists. Grouping by turn is still one join away.
    answer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("chat_answers.id", ondelete="SET NULL"), nullable=True
    )
    # Its own column rather than reached through `answer_id`: a run that fails has
    # no answer, yet its calls were spent in that chat, and per-chat usage is asked
    # of the ledger directly.
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingestion_jobs.id", ondelete="SET NULL"), nullable=True
    )
    # VARCHAR, not an enum: adding an operation (§8.3) is a Literal edit, not a migration.
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    input_tokens: Mapped[int] = mapped_column(nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(nullable=False, default=0)
    cached_input_tokens: Mapped[int] = mapped_column(nullable=False, default=0)
    # NUMERIC, never a float — this is money. NULL means "model absent from the price
    # table", which is a different fact from 0 ("a local model, free").
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    pricing_version: Mapped[str | None] = mapped_column(String(16), nullable=True)
    latency_ms: Mapped[int] = mapped_column(nullable=False)
    status: Mapped[LlmCallStatus] = mapped_column(
        Enum(
            LlmCallStatus,
            name="llm_call_status_enum",
            native_enum=False,
            length=16,
            values_callable=enum_values,
            create_constraint=False,
        ),
        nullable=False,
    )
    error_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # The four axes every cost question is asked along (§4.1).
        Index("ix_llm_calls_notebook_id_created_at", notebook_id, desc("created_at")),
        Index("ix_llm_calls_operation_created_at", operation, desc("created_at")),
        Index("ix_llm_calls_model_created_at", model, desc("created_at")),
        Index("ix_llm_calls_user_id_created_at", user_id, desc("created_at")),
        Index("ix_llm_calls_session_id", session_id),
        CheckConstraint(enum_check_clause("status", LlmCallStatus), name="llm_call_status"),
        CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND cached_input_tokens >= 0",
            name="llm_call_tokens_non_negative",
        ),
        CheckConstraint("attempt >= 1", name="llm_call_attempt_positive"),
    )
