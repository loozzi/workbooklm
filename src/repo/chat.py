# /src/repo/chat.py
"""Chat persistence: sessions, turns, and the citations behind an answer.

Like the other repositories, every method flushes and the handler commits — one
transaction per request, so an answer and the citations that justify it can never
land apart. Ownership is not decided here: the scope arrives as a Select from
`api/auth.py`, or is built from a notebook the caller has already been granted.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from api.dependencies import SessionDep
from models.chat import ChatCitation, ChatCitationChunk, ChatMessage, ChatRole, ChatSession


@dataclass(frozen=True, slots=True)
class CitationDraft:
    """One citation as the caller has it, before it becomes rows.

    A plain dataclass rather than the ORM objects because the caller is the
    generation path, which works in `rag/` types and must not be handed SQLAlchemy
    ones (the dependency rule). When `rag/` grows its own `Citation`, the mapping to
    this lives in the route, which is where every other ORM boundary is crossed.

    `chunks` is (chunk_id, source_id) per supporting chunk: the chunk id is a Qdrant
    point and has no row to reference, the source id does.
    """

    ordinal: int
    claim: str
    confidence: float
    verified: bool
    chunks: Sequence[tuple[uuid.UUID, uuid.UUID | None]] = field(default_factory=tuple)


class ChatRepository:
    """Reads and writes chat on one caller-owned session."""

    def __init__(self, db_session: AsyncSession) -> None:
        self.db_session = db_session

    # ── sessions ──────────────────────────────────────────────────────────────

    def in_notebook(self, notebook_id: uuid.UUID) -> Select[tuple[ChatSession]]:
        """The chat sessions of one notebook, as a statement for `list_page`/`count`.

        No ownership decision here and none needed: the caller reaches this only
        through `OwnedNotebook`, which has already answered whose notebook it is.
        """
        return select(ChatSession).where(ChatSession.notebook_id == notebook_id)

    async def list_page(
        self, scope: Select[tuple[ChatSession]], *, limit: int, offset: int
    ) -> Sequence[ChatSession]:
        """One page of `scope`, newest first, id breaking ties as everywhere else."""
        query = (
            scope.order_by(ChatSession.updated_at.desc(), ChatSession.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.db_session.execute(query)
        return result.scalars().all()

    async def count(self, scope: Select[tuple[ChatSession]]) -> int:
        query = select(func.count()).select_from(scope.order_by(None).subquery())
        result = await self.db_session.execute(query)
        return result.scalar_one()

    async def get_session(
        self, scope: Select[tuple[ChatSession]], session_id: uuid.UUID
    ) -> ChatSession | None:
        query = scope.where(ChatSession.id == session_id)
        result = await self.db_session.execute(query)
        return result.scalar_one_or_none()

    async def create_session(
        self, notebook_id: uuid.UUID, *, title: str | None = None
    ) -> ChatSession:
        """Open a conversation. The caller commits."""
        chat_session = ChatSession(notebook_id=notebook_id, title=title)
        self.db_session.add(chat_session)
        await self.db_session.flush()
        return chat_session

    async def rename_session(
        self, chat_session: ChatSession, changes: Mapping[str, object]
    ) -> ChatSession:
        """Apply `changes` to a loaded session, `exclude_unset`-style. Caller commits."""
        for field_name, value in changes.items():
            setattr(chat_session, field_name, value)
        await self.db_session.flush()
        return chat_session

    async def delete_session(self, chat_session: ChatSession) -> None:
        """Delete a session; messages, citations and their chunks follow by cascade."""
        await self.db_session.delete(chat_session)
        await self.db_session.flush()

    # ── turns ─────────────────────────────────────────────────────────────────

    async def append_user_message(self, chat_session: ChatSession, content: str) -> ChatMessage:
        """A question. No citations and no model: the user is not a model."""
        return await self._append(chat_session, ChatRole.USER, content)

    async def append_assistant_message(
        self,
        chat_session: ChatSession,
        content: str,
        *,
        model_name: str | None = None,
        citations: Sequence[CitationDraft] = (),
        retrieved_chunks: list | None = None,
        stopped: bool = False,
    ) -> ChatMessage:
        """An answer, its citations, and the chunks behind each one.

        Written in one flush with the message, not appended afterwards: an answer
        whose citations failed to save is an answer the UI renders as unsourced, and
        that is worse than an error the caller can retry.
        """
        message = await self._append(
            chat_session,
            ChatRole.ASSISTANT,
            content,
            model_name=model_name,
            retrieved_chunks=retrieved_chunks,
            stopped=stopped,
        )
        for draft in citations:
            citation = ChatCitation(
                message_id=message.id,
                ordinal=draft.ordinal,
                claim=draft.claim,
                confidence=draft.confidence,
                verified=draft.verified,
            )
            citation.chunks = [
                ChatCitationChunk(chunk_id=chunk_id, source_id=source_id)
                for chunk_id, source_id in draft.chunks
            ]
            self.db_session.add(citation)
        await self.db_session.flush()
        return message

    async def record_verdicts(
        self, message_id: uuid.UUID, verdicts: Mapping[int, tuple[float, bool]]
    ) -> None:
        """Fill in `confidence`/`verified` on citations already written, by ordinal.

        The one write that lands *after* the answer: the message is saved with its
        citations unscored so the user can move on while the verifier finishes
        (services/chat_answers.py), and the scores follow here. An ordinal with no
        row — impossible unless the engine invented one — is skipped, not an error.
        """
        if not verdicts:
            return
        rows = await self.db_session.execute(
            select(ChatCitation).where(
                ChatCitation.message_id == message_id,
                ChatCitation.ordinal.in_(list(verdicts)),
            )
        )
        for citation in rows.scalars():
            citation.confidence, citation.verified = verdicts[citation.ordinal]
        await self.db_session.flush()

    async def _append(
        self,
        chat_session: ChatSession,
        role: ChatRole,
        content: str,
        *,
        model_name: str | None = None,
        retrieved_chunks: list | None = None,
        stopped: bool = False,
    ) -> ChatMessage:
        message = ChatMessage(
            session_id=chat_session.id,
            position=await self._next_position(chat_session.id),
            role=role,
            content=content,
            model_name=model_name,
            retrieved_chunks_json=retrieved_chunks,
            stopped=stopped,
        )
        self.db_session.add(message)
        # A turn is activity on the session, and `updated_at` is what the session
        # list is ordered by and shows as "last active". Its `onupdate` only fires
        # when the session row itself is written — a rename — so a message, which
        # is an insert into another table, left a busy chat sorted under idle ones.
        chat_session.updated_at = func.now()
        await self.db_session.flush()
        return message

    async def _next_position(self, session_id: uuid.UUID) -> int:
        """One past the highest position in this session, counting from 1.

        A SELECT per append, which is the price of an ordering the database can
        enforce. Two concurrent appends to one session would collide on the unique
        constraint rather than silently interleave — the right failure, and one a
        single-writer chat path does not reach anyway.
        """
        highest = await self.db_session.scalar(
            select(func.max(ChatMessage.position)).where(ChatMessage.session_id == session_id)
        )
        return (highest or 0) + 1

    async def has_answer(self, session_id: uuid.UUID) -> bool:
        """Whether any run in this session has written an answer, stopped ones included."""
        found = await self.db_session.scalar(
            select(ChatMessage.id)
            .where(ChatMessage.session_id == session_id, ChatMessage.role == ChatRole.ASSISTANT)
            .limit(1)
        )
        return found is not None

    async def load_history(self, session_id: uuid.UUID) -> Sequence[ChatMessage]:
        """Every turn of a session, oldest first, citations and chunks already loaded.

        `selectinload` down both levels is what keeps this three queries instead of
        one per citation: history is read on every page refresh, and an N+1 there
        grows with the length of the conversation.
        """
        query = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.position)
            .options(selectinload(ChatMessage.citations).selectinload(ChatCitation.chunks))
        )
        result = await self.db_session.execute(query)
        return result.scalars().all()

    # ── what the relational shape buys ────────────────────────────────────────

    def _cited_in_notebook(self, notebook_id: uuid.UUID) -> Select:
        """Citation chunks of one notebook that still name a source — the rows both
        the ranking and its count are taken over, so the two cannot disagree."""
        return (
            select(ChatCitationChunk.source_id)
            .join(ChatCitation, ChatCitation.id == ChatCitationChunk.citation_id)
            .join(ChatMessage, ChatMessage.id == ChatCitation.message_id)
            .join(ChatSession, ChatSession.id == ChatMessage.session_id)
            .where(
                ChatSession.notebook_id == notebook_id,
                ChatCitationChunk.source_id.is_not(None),
            )
        )

    async def count_cited_sources(self, notebook_id: uuid.UUID) -> int:
        """How many distinct sources the notebook's answers cite — `total` for the
        paged ranking, which the page's own length cannot stand in for."""
        query = select(func.count()).select_from(
            self._cited_in_notebook(notebook_id)
            .group_by(ChatCitationChunk.source_id)
            .subquery()
        )
        return (await self.db_session.execute(query)).scalar_one()

    async def most_cited_sources(
        self, notebook_id: uuid.UUID, *, limit: int = 10, offset: int = 0
    ) -> list[tuple[uuid.UUID, int]]:
        """(source_id, times cited) for one notebook, most cited first.

        This is the query `citations_json` could not answer (D34): counting over a
        JSON array means reading every message of every session and parsing it in
        Python, and no index can help. Here it is a GROUP BY over an indexed column.

        Chunks whose source has been deleted carry a null `source_id` and drop out —
        the citation row stays, but a ranking of documents cannot name one that is
        gone.
        """
        query = (
            self._cited_in_notebook(notebook_id)
            .add_columns(func.count().label("times"))
            .group_by(ChatCitationChunk.source_id)
            # source_id breaks ties, so a page boundary never falls between two
            # equally cited sources differently from one request to the next.
            .order_by(func.count().desc(), ChatCitationChunk.source_id)
            .limit(limit)
            .offset(offset)
        )
        result = await self.db_session.execute(query)
        return [(row.source_id, row.times) for row in result.all()]


def get_chat_repository(session: SessionDep) -> ChatRepository:
    """Dependency to get the chat repository."""
    return ChatRepository(session)


ChatDep = Annotated[ChatRepository, Depends(get_chat_repository)]
