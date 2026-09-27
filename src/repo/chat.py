# /src/repo/chat.py

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy import Select, func, select
from sqlalchemy.orm import selectinload

from models.chat import ChatAnswer, ChatCitation, ChatCitationChunk, ChatMessage, ChatSession
from models.source import Source
from rag.schemas import ChatTurn, Citation
from repo.base import Repository, repository_dep


@dataclass(frozen=True, slots=True)
class CitationDraft:
    """One citation as the caller has it, before it becomes rows."""

    ordinal: int
    claim: str
    confidence: float
    verified: bool
    chunks: Sequence[tuple[uuid.UUID, uuid.UUID | None]] = field(default_factory=tuple)

    @classmethod
    def of(cls, citation: Citation) -> "CitationDraft":
        return cls(
            ordinal=citation.index,
            claim=citation.claim,
            confidence=citation.confidence,
            verified=citation.verified,
            chunks=tuple(zip(citation.source_chunk_ids, citation.source_ids, strict=True)),
        )


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    """One step along the active branch: a question, the answer showing, its siblings."""

    question: ChatMessage
    answer: ChatAnswer | None
    variants: Sequence[ChatAnswer]
    question_variants: Sequence[ChatMessage] = ()


class ChatRepository(Repository):
    """Reads and writes chat on one caller-owned session."""

    def in_notebook(self, notebook_id: uuid.UUID) -> Select[tuple[ChatSession]]:
        """The chat sessions of one notebook, as a statement for `list_page`/`count`."""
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
        """Delete a session; questions, answers, citations and chunks follow by cascade."""
        chat_session.active_answer_id = None
        await self.db_session.flush()
        await self.db_session.delete(chat_session)
        await self.db_session.flush()

    async def append_question(
        self, chat_session: ChatSession, content: str, *, parent_answer_id: uuid.UUID | None
    ) -> ChatMessage:
        """A question, asked after `parent_answer_id` — normally the active answer."""
        parent_depth = 0
        if parent_answer_id is not None:
            parent_depth = (
                await self.db_session.scalar(
                    select(ChatMessage.depth)
                    .join(ChatAnswer, ChatAnswer.message_id == ChatMessage.id)
                    .where(ChatAnswer.id == parent_answer_id)
                )
                or 0
            )
        message = ChatMessage(
            session_id=chat_session.id,
            parent_answer_id=parent_answer_id,
            content=content,
            depth=parent_depth + 1,
        )
        self.db_session.add(message)
        chat_session.updated_at = func.now()
        await self.db_session.flush()
        return message

    async def append_answer(
        self,
        chat_session: ChatSession,
        message: ChatMessage,
        content: str,
        *,
        model_name: str | None = None,
        citations: Sequence[CitationDraft] = (),
        retrieved_chunks: list | None = None,
        stopped: bool = False,
    ) -> ChatAnswer:
        """An attempt at `message`, its citations, and the chunks behind each one."""
        # A source deleted mid-answer is stored as a null `source_id`, not a lost answer.
        known = await self._existing_sources(
            {source_id for draft in citations for _, source_id in draft.chunks if source_id}
        )
        answer = ChatAnswer(
            message_id=message.id,
            variant_index=await self._next_variant_index(message.id),
            content=content,
            model_name=model_name,
            retrieved_chunks_json=retrieved_chunks,
            stopped=stopped,
        )
        answer.citations = [
            ChatCitation(
                ordinal=draft.ordinal,
                claim=draft.claim,
                confidence=draft.confidence,
                verified=draft.verified,
                chunks=[
                    ChatCitationChunk(
                        chunk_id=chunk_id, source_id=source_id if source_id in known else None
                    )
                    for chunk_id, source_id in draft.chunks
                ],
            )
            for draft in sorted(citations, key=lambda draft: draft.ordinal)
        ]
        self.db_session.add(answer)
        await self.db_session.flush()
        chat_session.active_answer_id = answer.id
        chat_session.updated_at = func.now()
        await self.db_session.flush()
        return answer

    async def _existing_sources(self, source_ids: set[uuid.UUID]) -> set[uuid.UUID]:
        if not source_ids:
            return set()
        rows = await self.db_session.execute(select(Source.id).where(Source.id.in_(source_ids)))
        return set(rows.scalars().all())

    async def conversation(self, session_id: uuid.UUID, message_id: uuid.UUID) -> list[ChatTurn]:
        """The answered turns leading up to `message_id`, as `rag/` types, oldest first."""
        message = await self.db_session.get(ChatMessage, message_id)
        if message is None:
            return []
        turns: list[ChatTurn] = []
        for turn in await self.branch_to(session_id, message.parent_answer_id):
            if turn.answer is not None and turn.answer.content.strip():
                turns += [
                    ChatTurn(role="user", content=turn.question.content),
                    ChatTurn(role="assistant", content=turn.answer.content),
                ]
        return turns

    async def set_active_answer(self, chat_session: ChatSession, answer: ChatAnswer) -> ChatSession:
        """Switch the conversation to the branch `answer` is on."""
        chat_session.active_answer_id = (await self._deepest_answer(answer)).id
        await self.db_session.flush()
        return chat_session

    async def edit_question(
        self, chat_session: ChatSession, message: ChatMessage, content: str
    ) -> ChatMessage:
        """Ask `message` again with new text, as a sibling of it."""
        edited = await self.append_question(
            chat_session, content, parent_answer_id=message.parent_answer_id
        )
        chat_session.active_answer_id = message.parent_answer_id
        await self.db_session.flush()
        return edited

    async def set_active_question(
        self, chat_session: ChatSession, message: ChatMessage
    ) -> ChatSession:
        """Switch the conversation to the branch of one edit of a question."""
        latest = await self.db_session.scalar(
            select(ChatAnswer)
            .where(ChatAnswer.message_id == message.id)
            .order_by(ChatAnswer.created_at.desc(), ChatAnswer.id.desc())
            .limit(1)
        )
        chat_session.active_answer_id = (
            (await self._deepest_answer(latest)).id if latest else message.parent_answer_id
        )
        await self.db_session.flush()
        return chat_session

    async def _deepest_answer(self, answer: ChatAnswer) -> ChatAnswer:
        """Follow a branch down to its tip, taking the most recent answer each step."""
        current = answer
        while True:
            deeper = await self.db_session.execute(
                select(ChatAnswer)
                .join(ChatMessage, ChatMessage.id == ChatAnswer.message_id)
                .where(ChatMessage.parent_answer_id == current.id)
                .order_by(ChatAnswer.created_at.desc(), ChatAnswer.id.desc())
                .limit(1)
            )
            nxt = deeper.scalar_one_or_none()
            if nxt is None:
                return current
            current = nxt

    async def get_message(self, message_id: uuid.UUID) -> ChatMessage | None:
        """One question by id. The caller checks ownership through its session."""
        return await self.db_session.get(ChatMessage, message_id)

    async def get_answer(self, answer_id: uuid.UUID) -> ChatAnswer | None:
        """One answer by id. The caller checks ownership through its question's session."""
        return await self.db_session.get(ChatAnswer, answer_id)

    async def record_verdicts(
        self, answer_id: uuid.UUID, verdicts: Mapping[int, tuple[float, bool]]
    ) -> None:
        """Fill in `confidence`/`verified` on citations already written, by ordinal."""
        if not verdicts:
            return
        rows = await self.db_session.execute(
            select(ChatCitation).where(
                ChatCitation.answer_id == answer_id,
                ChatCitation.ordinal.in_(list(verdicts)),
            )
        )
        for citation in rows.scalars():
            citation.confidence, citation.verified = verdicts[citation.ordinal]
        await self.db_session.flush()

    async def record_suggestions(self, answer_id: uuid.UUID, questions: Sequence[str]) -> None:
        """Store the follow-up chips generated after `answer_id` was saved."""
        answer = await self.db_session.get(ChatAnswer, answer_id)
        if answer is None:
            return
        answer.suggested_questions = list(questions)
        await self.db_session.flush()

    async def _next_variant_index(self, message_id: uuid.UUID) -> int:
        """One past this question's highest attempt, counting from 1."""
        highest = await self.db_session.scalar(
            select(func.max(ChatAnswer.variant_index)).where(ChatAnswer.message_id == message_id)
        )
        return (highest or 0) + 1

    async def has_answer(self, session_id: uuid.UUID) -> bool:
        """Whether any run in this session has written an answer, stopped ones included."""
        found = await self.db_session.scalar(
            select(ChatAnswer.id)
            .join(ChatMessage, ChatMessage.id == ChatAnswer.message_id)
            .where(ChatMessage.session_id == session_id)
            .limit(1)
        )
        return found is not None

    async def load_history(self, session_id: uuid.UUID) -> list[HistoryTurn]:
        """The active branch, oldest turn first, citations and chunks already loaded."""
        active_answer_id = await self.db_session.scalar(
            select(ChatSession.active_answer_id).where(ChatSession.id == session_id)
        )
        path = await self.branch_to(session_id, active_answer_id)

        tip = path[-1].answer.id if path and path[-1].answer else None
        questions = (
            (
                await self.db_session.execute(
                    select(ChatMessage).where(
                        ChatMessage.session_id == session_id,
                        ChatMessage.parent_answer_id == tip
                        if tip is not None
                        else ChatMessage.parent_answer_id.is_(None),
                        ~ChatMessage.answers.any(),
                    )
                )
            )
            .scalars()
            .all()
        )
        if questions:
            latest = max(questions, key=lambda question: (question.created_at, question.id))
            path.append(
                HistoryTurn(latest, None, (), await self._question_variants(session_id, latest))
            )
        return path

    async def _question_variants(
        self, session_id: uuid.UUID, question: ChatMessage
    ) -> list[ChatMessage]:
        """The answered siblings of an unanswered `question`, and itself, oldest first."""
        parent = (
            ChatMessage.parent_answer_id == question.parent_answer_id
            if question.parent_answer_id is not None
            else ChatMessage.parent_answer_id.is_(None)
        )
        siblings = (
            await self.db_session.execute(
                select(ChatMessage).where(
                    ChatMessage.session_id == session_id,
                    parent,
                    ChatMessage.answers.any() | (ChatMessage.id == question.id),
                )
            )
        ).scalars()
        return sorted(siblings, key=lambda sibling: (sibling.created_at, sibling.id))

    async def branch_to(
        self, session_id: uuid.UUID, answer_id: uuid.UUID | None
    ) -> list[HistoryTurn]:
        """The answered turns from the root down to `answer_id`, oldest first."""
        if answer_id is None:
            return []
        questions = (
            (
                await self.db_session.execute(
                    select(ChatMessage).where(ChatMessage.session_id == session_id)
                )
            )
            .scalars()
            .all()
        )
        answers = (
            (
                await self.db_session.execute(
                    select(ChatAnswer)
                    .join(ChatMessage, ChatMessage.id == ChatAnswer.message_id)
                    .where(ChatMessage.session_id == session_id)
                    .order_by(ChatAnswer.variant_index)
                    .options(selectinload(ChatAnswer.citations).selectinload(ChatCitation.chunks))
                )
            )
            .scalars()
            .all()
        )

        by_question: dict[uuid.UUID, list[ChatAnswer]] = {}
        by_id: dict[uuid.UUID, ChatAnswer] = {}
        for answer in answers:
            by_question.setdefault(answer.message_id, []).append(answer)
            by_id[answer.id] = answer
        questions_by_id = {question.id: question for question in questions}
        siblings: dict[uuid.UUID | None, list[ChatMessage]] = {}
        for question in sorted(questions, key=lambda q: (q.created_at, q.id)):
            if question.id in by_question:
                siblings.setdefault(question.parent_answer_id, []).append(question)

        path: list[HistoryTurn] = []
        answer = by_id.get(answer_id)
        while answer is not None:
            question = questions_by_id.get(answer.message_id)
            if question is None:  # pragma: no cover - a FK makes this unreachable
                break
            path.append(
                HistoryTurn(
                    question,
                    answer,
                    by_question.get(question.id, []),
                    siblings.get(question.parent_answer_id, []),
                )
            )
            answer = by_id.get(question.parent_answer_id) if question.parent_answer_id else None
        path.reverse()
        return path

    def _cited_in_notebook(self, notebook_id: uuid.UUID) -> Select:
        """Citation chunks of one notebook that still name a source — the rows both the ranking
        and its count are taken over, so the two cannot disagree.
        """
        return (
            select(ChatCitationChunk.source_id)
            .join(ChatCitation, ChatCitation.id == ChatCitationChunk.citation_id)
            .join(ChatAnswer, ChatAnswer.id == ChatCitation.answer_id)
            .join(ChatMessage, ChatMessage.id == ChatAnswer.message_id)
            .join(ChatSession, ChatSession.id == ChatMessage.session_id)
            .where(
                ChatSession.notebook_id == notebook_id,
                ChatCitationChunk.source_id.is_not(None),
            )
        )

    async def count_cited_sources(self, notebook_id: uuid.UUID) -> int:
        """How many distinct sources the notebook's answers cite — `total` for the paged
        ranking, which the page's own length cannot stand in for.
        """
        query = select(func.count()).select_from(
            self._cited_in_notebook(notebook_id).group_by(ChatCitationChunk.source_id).subquery()
        )
        return (await self.db_session.execute(query)).scalar_one()

    async def most_cited_sources(
        self, notebook_id: uuid.UUID, *, limit: int = 10, offset: int = 0
    ) -> list[tuple[uuid.UUID, int]]:
        """(source_id, times cited) for one notebook, most cited first."""
        query = (
            self._cited_in_notebook(notebook_id)
            .add_columns(func.count().label("times"))
            .group_by(ChatCitationChunk.source_id)
            .order_by(func.count().desc(), ChatCitationChunk.source_id)
            .limit(limit)
            .offset(offset)
        )
        result = await self.db_session.execute(query)
        return [(row.source_id, row.times) for row in result.all()]


ChatDep = repository_dep(ChatRepository)
