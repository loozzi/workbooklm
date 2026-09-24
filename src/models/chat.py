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
    # Which branch of the tree is the conversation right now (D40).
    #
    # One pointer, on the session, rather than an `is_active` flag on every answer:
    # a flag per row can express "variant 1 of turn 1 is active" together with "the
    # variant-2 branch's turn 2 is active", which is not a conversation, and no
    # constraint in the database can forbid it. A single pointer makes that state
    # unrepresentable instead of merely illegal.
    #
    # `use_alter` because the three tables reference each other in a cycle
    # (session → answer → message → session). Postgres adds this one with an ALTER
    # after the tables exist; SQLite, which does not care about creation order,
    # writes it inline.
    active_answer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("chat_answers.id", ondelete="SET NULL", use_alter=True), nullable=True
    )

    __table_args__ = (
        Index("ix_chat_sessions_notebook_id_updated_at", notebook_id, "updated_at"),
    )


class ChatMessage(TimestampMixin, Base):
    """One question, and the point in the tree it was asked from.

    Questions only — there is no `role` column and no assistant row (D40). A question
    has exactly one text; an answer has N of them, one per retry. Forcing both into
    one table behind a `role` discriminator is what made branching hard, and it left
    `stopped` / `model_name` / `retrieved_chunks_json` nullable on rows where they
    simply did not apply. They live on `ChatAnswer` now.

    `parent_answer_id` is the whole tree: a follow-up hangs off the answer it was
    asked after, so retrying that answer and asking again builds a separate branch
    rather than rewriting history in place.
    """

    __tablename__ = "chat_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    # NULL for the first question of a session. CASCADE because a branch deleted at
    # the root takes everything hanging off it.
    #
    # `use_alter` for the same reason as `ChatSession.active_answer_id`: this closes
    # the second cycle (message → answer → message). Without it SQLAlchemy cannot
    # order the two CREATE TABLEs and drops both tables' foreign keys from
    # consideration — with a warning that says a future release will make it an error.
    parent_answer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("chat_answers.id", ondelete="CASCADE", use_alter=True), nullable=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # How deep in the tree this question sits — for display only ("turn 3"), never
    # for ordering. Two different branches both have a depth 3, so this is not
    # unique and cannot be: the transcript's real order is the path from the root to
    # `ChatSession.active_answer_id`. The old `position` column, which was both the
    # sort key and a uniqueness constraint, has no meaning in a tree.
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
    """One attempt at answering one question. Retrying adds a row, never replaces one.

    `retrieved_chunks_json` is the diagnostic snapshot of everything retrieval
    returned, cited or not — read by a human debugging a bad answer, never queried —
    whereas the citations below are data the product asks questions of. The two are
    separate columns precisely because they are separate kinds of thing.
    `suggested_questions` is JSON for the same reason the snapshot is: it is read
    back whole, with its answer, and nothing ever asks which answers suggested what.
    """

    __tablename__ = "chat_answers"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_messages.id", ondelete="CASCADE"), nullable=False
    )
    message: Mapped["ChatMessage"] = relationship(
        back_populates="answers", foreign_keys=[message_id]
    )
    # 1 for the first answer, 2 for the first retry, and so on. It is what the UI
    # renders as "2 / 3", so it survives a reload independently of row order.
    variant_index: Mapped[int] = mapped_column(nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(100))
    # True when the user pressed Stop: the text is what had been generated by then,
    # not the answer the model would have given. Without the column a truncated
    # answer is indistinguishable from a short one — which matters when reading a
    # transcript back, and when judging answer quality offline.
    stopped: Mapped[bool] = mapped_column(nullable=False, default=False)
    retrieved_chunks_json: Mapped[list | None] = mapped_column(JSON_LIST, nullable=True)
    # The follow-up chips shown under this answer. On the answer, not the session, so
    # each variant keeps the ones generated from its own text. NULL means none were
    # generated (a stopped answer, suggestions off, a failed call); written after the
    # answer, in the same late update as the citation scores.
    suggested_questions: Mapped[list | None] = mapped_column(JSON_LIST, nullable=True)
    # Ordered by ordinal so [1] is first whatever order the rows come back in, and
    # cascaded in the ORM as well as in the database: a delete issued through the
    # session must not depend on the DB-side rule to leave the same end state.
    citations: Mapped[list["ChatCitation"]] = relationship(
        back_populates="answer",
        order_by="ChatCitation.ordinal",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        CheckConstraint("variant_index >= 1", name="variant_index_starts_at_one"),
        # Two answers numbered 2 for one question is a "2 / 3" that reads
        # differently on every reload; the database refuses it outright.
        UniqueConstraint(
            "message_id", "variant_index", name="uq_chat_answers_message_id_variant_index"
        ),
        Index("ix_chat_answers_message_id_variant_index", message_id, variant_index),
    )


class ChatCitation(TimestampMixin, Base):
    """One claim in an answer, and how confident the verifier was.

    A row rather than an entry in a `citations_json` array (D34). The cost is two
    tables and a join on the read path; what it buys is every question about
    citations being a query — which source is cited most, how often the verifier
    disagrees, which claims cite a source that has since been deleted — none of which
    a JSON column can answer without reading every row and parsing it.

    Hangs off an answer rather than a message (D40): a claim belongs to the attempt
    that made it, so two variants of one question keep their own citations.

    `ordinal` is the [1], [2] marker in the answer text, so the numbering survives a
    reload independently of row order.
    """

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
        # Two citations numbered [1] in one answer is a rendering bug the database
        # can refuse outright.
        UniqueConstraint("answer_id", "ordinal", name="uq_chat_citations_answer_id_ordinal"),
        Index("ix_chat_citations_answer_id_ordinal", answer_id, ordinal),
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
