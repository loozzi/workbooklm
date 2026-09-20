# /src/models/chat.py

import enum
import uuid

from sqlalchemy import (
    CheckConstraint,
    Enum,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import JSON_LIST, Base, TimestampMixin, enum_values


class ChatRole(enum.StrEnum):
    """Who produced a message. No 'system' member: the system prompt is built from
    configuration on every call and is not part of the transcript a user reloads."""

    USER = "user"
    ASSISTANT = "assistant"


class ChatSession(TimestampMixin, Base):
    """One conversation inside a notebook.

    Scoped by `notebook_id` and nothing else — a session has no owner column of its
    own (D18), it inherits one from the notebook, which is what makes "is this mine?"
    a single join in `api/auth.py` rather than a second ownership rule.
    """

    __tablename__ = "chat_sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    notebook_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notebooks.id", ondelete="CASCADE"), nullable=False
    )
    # Nullable because it is written from the first question, which arrives after the
    # session row does.
    title: Mapped[str | None] = mapped_column(String(255))

    __table_args__ = (
        Index("ix_chat_sessions_notebook_id_updated_at", notebook_id, "updated_at"),
    )


class ChatMessage(TimestampMixin, Base):
    """One turn of a conversation.

    `retrieved_chunks_json` is deliberately the one JSON column here. It is the
    diagnostic snapshot of everything retrieval returned, cited or not — read by a
    human debugging a bad answer, never queried — whereas the citations below are
    data the product asks questions of. The two are separate columns precisely
    because they are separate kinds of thing.
    """

    __tablename__ = "chat_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[ChatRole] = mapped_column(
        Enum(
            ChatRole,
            name="chat_role_enum",
            native_enum=False,
            length=16,
            values_callable=enum_values,
            create_constraint=False,
        ),
        nullable=False,
    )
    # The conversation's own ordering, not the clock's. `created_at` defaults to
    # now(), which in Postgres is the *transaction* timestamp: a question and the
    # answer written in the same transaction get identical values, and ordering by
    # (created_at, id) then falls back to a random uuid4 — the turns come back
    # shuffled. `position` is assigned per session and is the sort key history uses.
    position: Mapped[int] = mapped_column(nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(100))
    # Ordered by ordinal so [1] is first whatever order the rows come back in, and
    # cascaded in the ORM as well as in the database: a delete issued through the
    # session must not depend on the DB-side rule to leave the same end state.
    citations: Mapped[list["ChatCitation"]] = relationship(
        back_populates="message",
        order_by="ChatCitation.ordinal",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    retrieved_chunks_json: Mapped[list | None] = mapped_column(JSON_LIST, nullable=True)

    __table_args__ = (
        CheckConstraint("position >= 1", name="position_starts_at_one"),
        # Two turns at the same position in one session is a transcript that reads
        # differently on every reload; the database refuses it outright.
        UniqueConstraint("session_id", "position", name="uq_chat_messages_session_id_position"),
        Index("ix_chat_messages_session_id_position", session_id, position),
    )


class ChatCitation(TimestampMixin, Base):
    """One claim in an assistant message, and how confident the verifier was.

    A row rather than an entry in a `citations_json` array (D34). The cost is two
    tables and a join on the read path; what it buys is every question about
    citations being a query — which source is cited most, how often the verifier
    disagrees, which claims cite a source that has since been deleted — none of which
    a JSON column can answer without reading every row and parsing it.

    `ordinal` is the [1], [2] marker in the answer text, so the numbering survives a
    reload independently of row order.
    """

    __tablename__ = "chat_citations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False
    )
    message: Mapped["ChatMessage"] = relationship(back_populates="citations")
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
        # Two citations numbered [1] in one answer is a rendering bug the database
        # can refuse outright.
        UniqueConstraint("message_id", "ordinal", name="uq_chat_citations_message_id_ordinal"),
        Index("ix_chat_citations_message_id_ordinal", message_id, ordinal),
    )


class ChatCitationChunk(Base):
    """One chunk supporting one claim — the join that makes the counting possible.

    `chunk_id` carries no foreign key: chunks live in Qdrant, and Postgres has no row
    to point at. `source_id` does, because the source *is* a row, and it is the column
    every interesting question groups by.

    ON DELETE SET NULL rather than CASCADE, for the reason `llm_calls` uses it: the
    answer was given, and deleting the document later must not quietly rewrite the
    transcript into one that cited nothing.
    """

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
        # The index behind "which source is cited most".
        Index("ix_chat_citation_chunks_source_id", source_id),
    )
