# /src/models/chat.py

import uuid

from sqlalchemy import (
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import JSON_LIST, Base, TimestampMixin


class ChatSession(TimestampMixin, Base):
    """One conversation inside a notebook."""

    __tablename__ = "chat_sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    notebook_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notebooks.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str | None] = mapped_column(String(255))
    active_answer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("chat_answers.id", ondelete="SET NULL", use_alter=True), nullable=True
    )

    __table_args__ = (
        Index("ix_chat_sessions_notebook_id_updated_at", notebook_id, "updated_at"),
    )


class ChatMessage(TimestampMixin, Base):
    """One question, and the point in the tree it was asked from."""

    __tablename__ = "chat_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    parent_answer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("chat_answers.id", ondelete="CASCADE", use_alter=True), nullable=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    depth: Mapped[int] = mapped_column(nullable=False)
    answers: Mapped[list["ChatAnswer"]] = relationship(
        back_populates="message",
        order_by="ChatAnswer.variant_index",
        cascade="all, delete-orphan",
        passive_deletes=True,
        foreign_keys="ChatAnswer.message_id",
    )

    __table_args__ = (
        CheckConstraint("depth >= 1", name="depth_starts_at_one"),
        Index("ix_chat_messages_session_id_depth", session_id, depth),
        Index("ix_chat_messages_parent_answer_id", parent_answer_id),
    )


class ChatAnswer(TimestampMixin, Base):
    """One attempt at answering one question."""

    __tablename__ = "chat_answers"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False
    )
    message: Mapped["ChatMessage"] = relationship(
        back_populates="answers", foreign_keys=[message_id]
    )
    variant_index: Mapped[int] = mapped_column(nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(100))
    stopped: Mapped[bool] = mapped_column(nullable=False, default=False)
    retrieved_chunks_json: Mapped[list | None] = mapped_column(JSON_LIST, nullable=True)
    suggested_questions: Mapped[list | None] = mapped_column(JSON_LIST, nullable=True)
    tool_calls: Mapped[list | None] = mapped_column(JSON_LIST, nullable=True)
    citations: Mapped[list["ChatCitation"]] = relationship(
        back_populates="answer",
        order_by="ChatCitation.ordinal",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        CheckConstraint("variant_index >= 1", name="variant_index_starts_at_one"),
        UniqueConstraint(
            "message_id", "variant_index", name="uq_chat_answers_message_id_variant_index"
        ),
        Index("ix_chat_answers_message_id_variant_index", message_id, variant_index),
    )


class ChatCitation(TimestampMixin, Base):
    """One claim in an answer, and how confident the verifier was."""

    __tablename__ = "chat_citations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    answer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_answers.id", ondelete="CASCADE"), nullable=False
    )
    answer: Mapped["ChatAnswer"] = relationship(back_populates="citations")
    chunks: Mapped[list["ChatCitationChunk"]] = relationship(
        back_populates="citation",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    ordinal: Mapped[int] = mapped_column(nullable=False)
    claim: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    verified: Mapped[bool] = mapped_column(nullable=False, default=False)

    __table_args__ = (
        CheckConstraint("confidence >= 0.0 AND confidence <= 1.0", name="confidence_is_a_ratio"),
        CheckConstraint("ordinal >= 1", name="ordinal_starts_at_one"),
        UniqueConstraint("answer_id", "ordinal", name="uq_chat_citations_answer_id_ordinal"),
        Index("ix_chat_citations_answer_id_ordinal", answer_id, ordinal),
    )


class ChatCitationChunk(Base):
    """One chunk supporting one claim — the join that makes the counting possible."""

    __tablename__ = "chat_citation_chunks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    citation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_citations.id", ondelete="CASCADE"), nullable=False
    )
    citation: Mapped["ChatCitation"] = relationship(back_populates="chunks")
    chunk_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sources.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        Index("ix_chat_citation_chunks_citation_id", citation_id),
        Index("ix_chat_citation_chunks_source_id", source_id),
    )
