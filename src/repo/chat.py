# /src/repo/chat.py
"""Chat persistence: sessions, the question tree, the answers hanging off it.

Like the other repositories, every method flushes and the handler commits — one
transaction per request, so an answer and the citations that justify it can never
land apart. Ownership is not decided here: the scope arrives as a Select from
`api/auth.py`, or is built from a notebook the caller has already been granted.

A conversation is a tree (D40). A question hangs off the answer it was asked after
(`ChatMessage.parent_answer_id`), a question has one answer per attempt
(`ChatAnswer.variant_index`), an edited question is a sibling of the one it replaces
(same parent, D41), and `ChatSession.active_answer_id` is the one pointer
saying which branch of that tree is the conversation right now. Everything in the
"turns" section below is either walking that tree or moving that pointer.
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
from models.chat import ChatAnswer, ChatCitation, ChatCitationChunk, ChatMessage, ChatSession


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


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    """One step along the active branch: a question, the answer showing, its siblings.

    `answer` is None for the question currently being answered and for one whose run
    failed — the row stays, because the user did ask it. `variants` is every attempt
    at this question including the one showing, so a caller can render "2 / 3" and
    switch between them without a second query.

    `question_variants` is the same for the question: every edit of it (the questions
    sharing its parent, D41), oldest first, itself included. Only answered ones, plus
    `question` itself when it is not — an unanswered sibling has no answer for the
    pointer to name, so a switcher offering it would offer a branch it cannot open.
    """

    question: ChatMessage
    answer: ChatAnswer | None
    variants: Sequence[ChatAnswer]
    question_variants: Sequence[ChatMessage] = ()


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
        """Delete a session; questions, answers, citations and chunks follow by cascade.

        The pointer is cleared first. Deleting the session cascades into the answers
        it points at, and clearing it by hand means the end state does not depend on
        which of two ON DELETE rules the database applies first — a difference
        Postgres and SQLite need not agree on.
        """
        chat_session.active_answer_id = None
        await self.db_session.flush()
        await self.db_session.delete(chat_session)
        await self.db_session.flush()

    # ── turns ─────────────────────────────────────────────────────────────────

    async def append_question(
        self, chat_session: ChatSession, content: str, *, parent_answer_id: uuid.UUID | None
    ) -> ChatMessage:
        """A question, asked after `parent_answer_id` — normally the active answer.

        `parent_answer_id=None` starts a branch at the root, which is what the first
        question of a session does. It is passed explicitly rather than read off the
        session here, because the caller is the one that knows whether this question
        continues the conversation or starts it.
        """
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
        # A turn is activity on the session, and `updated_at` is what the session
        # list is ordered by and shows as "last active". Its `onupdate` only fires
        # when the session row itself is written — a rename — so a message, which
        # is an insert into another table, left a busy chat sorted under idle ones.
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
        """An attempt at `message`, its citations, and the chunks behind each one.

        A retry lands here too and adds a row; nothing is ever overwritten, which is
        the whole point of the table. The new answer becomes the active one in the
        same flush — an answer nobody points at is an answer the user cannot see,
        and splitting the two writes means a crash in between can leave exactly that.

        Citations are written in one flush with the answer, not appended afterwards:
        an answer whose citations failed to save is an answer the UI renders as
        unsourced, and that is worse than an error the caller can retry.
        """
        answer = ChatAnswer(
            message_id=message.id,
            variant_index=await self._next_variant_index(message.id),
            content=content,
            model_name=model_name,
            retrieved_chunks_json=retrieved_chunks,
            stopped=stopped,
        )
        # Through the relationship rather than by setting `answer_id`: the answer's
        # own id is a Python-side default that does not exist until the flush, so
        # reading it here would write NULL into a NOT NULL column. Assigning the
        # collection lets the unit of work order the inserts and fill both keys.
        #
        # Sorted by ordinal rather than left in the order the engine reported them.
        # The relationship's `order_by` only applies to a collection loaded from the
        # database, so a caller that writes and reads back in one session would
        # otherwise see [2], [1] — the numbering is the contract, and it must not
        # depend on whether the rows happen to have been reloaded.
        answer.citations = [
            ChatCitation(
                ordinal=draft.ordinal,
                claim=draft.claim,
                confidence=draft.confidence,
                verified=draft.verified,
                chunks=[
                    ChatCitationChunk(chunk_id=chunk_id, source_id=source_id)
                    for chunk_id, source_id in draft.chunks
                ],
            )
            for draft in sorted(citations, key=lambda draft: draft.ordinal)
        ]
        self.db_session.add(answer)
        # Flushed before the pointer moves, for the same reason: `active_answer_id`
        # is a real foreign key and the row it names has to exist first.
        await self.db_session.flush()
        chat_session.active_answer_id = answer.id
        chat_session.updated_at = func.now()
        await self.db_session.flush()
        return answer

    async def set_active_answer(self, chat_session: ChatSession, answer: ChatAnswer) -> ChatSession:
        """Switch the conversation to the branch `answer` is on. Caller commits.

        Not simply `active_answer_id = answer.id`: a variant the user is switching
        back to may already have follow-up turns hanging off it, and pointing at the
        variant itself would cut them off. The walk descends to the deepest answer of
        that branch instead, so switching away and back is lossless.
        """
        chat_session.active_answer_id = (await self._deepest_answer(answer)).id
        await self.db_session.flush()
        return chat_session

    async def edit_question(
        self, chat_session: ChatSession, message: ChatMessage, content: str
    ) -> ChatMessage:
        """Ask `message` again with new text, as a sibling of it. Caller commits.

        The original is never rewritten (D41): the edit hangs off the same parent, so
        the old question keeps its answers and everything asked after them, and the
        `‹ 1 / 2 ›` switcher on the question can bring them back.

        The pointer moves to the parent *now*, unlike a retry, whose pointer moves only
        when its answer lands. A retry's question is on the active branch already; an
        edit's is not, and `load_history` shows an unanswered question only at the tip
        of the active branch. Left where it was, the pointer would hide the edit from
        a reload mid-answer — and for good if the run failed.
        """
        edited = await self.append_question(
            chat_session, content, parent_answer_id=message.parent_answer_id
        )
        chat_session.active_answer_id = message.parent_answer_id
        await self.db_session.flush()
        return edited

    async def set_active_question(
        self, chat_session: ChatSession, message: ChatMessage
    ) -> ChatSession:
        """Switch the conversation to the branch of one edit of a question. Caller commits.

        Its most recent answer, then down to the tip as `set_active_answer` does, so
        switching between edits is as lossless as switching between answers. A
        question with no answer leaves the pointer on its parent, which is where
        `load_history` looks for an unanswered question.
        """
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
        """Follow a branch down to its tip, taking the most recent answer each step.

        "Most recent" rather than "highest variant index": the step is choosing among
        the answers of *several* follow-up questions, which variant indexes cannot be
        compared across. It is deterministic either way, so switching to a branch and
        back lands on the same answer both times.
        """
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
        """Fill in `confidence`/`verified` on citations already written, by ordinal.

        The one write that lands *after* the answer: the answer is saved with its
        citations unscored so the user can move on while the verifier finishes
        (services/chat_answers.py), and the scores follow here. An ordinal with no
        row — impossible unless the engine invented one — is skipped, not an error.
        """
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
        """Store the follow-up chips generated after `answer_id` was saved.

        A late write like `record_verdicts`, for the same reason: the chips are made
        from the finished text, so they cannot exist when the answer is first written.
        """
        answer = await self.db_session.get(ChatAnswer, answer_id)
        if answer is None:  # deleted with its session while the chips were generated
            return
        answer.suggested_questions = list(questions)
        await self.db_session.flush()

    async def _next_variant_index(self, message_id: uuid.UUID) -> int:
        """One past this question's highest attempt, counting from 1.

        A SELECT per answer, which is the price of a numbering the database can
        enforce. Two concurrent answers to one question would collide on the unique
        constraint rather than silently share an index — the right failure, and one
        the route avoids reaching by refusing a second run on a busy session.
        """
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
        """The active branch, oldest turn first, citations and chunks already loaded.

        This is what a client re-renders: the branch the pointer names, plus the
        question that has been asked but not yet answered, if there is one.

        Takes an id and reads the pointer itself rather than taking a loaded
        `ChatSession`: the run that writes an answer moves `active_answer_id` from a
        session of its own, so a caller holding an object from an earlier transaction
        has a stale pointer and would silently render the branch as it was before the
        answer landed.
        """
        active_answer_id = await self.db_session.scalar(
            select(ChatSession.active_answer_id).where(ChatSession.id == session_id)
        )
        path = await self.branch_to(session_id, active_answer_id)

        # The unanswered tail: the route commits a question before the run starts, so
        # a client that reloads mid-answer must still see what it just asked. It hangs
        # off the tip of the branch (or off nothing, on a session's first question)
        # and has no answer to be found through.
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
        """The answered turns from the root down to `answer_id`, oldest first.

        Takes the end of the branch rather than reading the session's pointer,
        because the two differ in exactly the case that matters: a retry answers a
        question part-way up the tree, and the history it must be given is the path
        *to that question* — not the path to whatever is active, which includes the
        answer being retried and would have the model editing its own work.

        The whole session is read in two queries and the branch is assembled here
        rather than walked with a recursive CTE: a session is tens of turns, so
        loading all of them and following the parent links in Python is both cheaper
        than a round trip per level and far easier to read. If a session ever grows
        big enough for that to matter, the CTE is a change inside this one method.

        `selectinload` down both levels of citations is what keeps this from becoming
        an N+1: history is read on every page refresh, and the cost of forgetting it
        grows with the length of the conversation.
        """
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
        # Edits of one question are the questions sharing its parent. Answered ones
        # only: every question on a branch is answered, and an unanswered sibling
        # cannot be switched to (see HistoryTurn).
        siblings: dict[uuid.UUID | None, list[ChatMessage]] = {}
        for question in sorted(questions, key=lambda q: (q.created_at, q.id)):
            if question.id in by_question:
                siblings.setdefault(question.parent_answer_id, []).append(question)

        # Up from the end of the branch to the root, then reversed — the path is
        # discovered backwards because a node knows its parent and not its children.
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

    # ── what the relational shape buys ────────────────────────────────────────

    def _cited_in_notebook(self, notebook_id: uuid.UUID) -> Select:
        """Citation chunks of one notebook that still name a source — the rows both
        the ranking and its count are taken over, so the two cannot disagree."""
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
        """How many distinct sources the notebook's answers cite — `total` for the
        paged ranking, which the page's own length cannot stand in for."""
        query = select(func.count()).select_from(
            self._cited_in_notebook(notebook_id).group_by(ChatCitationChunk.source_id).subquery()
        )
        return (await self.db_session.execute(query)).scalar_one()

    async def most_cited_sources(
        self, notebook_id: uuid.UUID, *, limit: int = 10, offset: int = 0
    ) -> list[tuple[uuid.UUID, int]]:
        """(source_id, times cited) for one notebook, most cited first.

        This is the query `citations_json` could not answer (D34): counting over a
        JSON array means reading every message of every session and parsing it in
        Python, and no index can help. Here it is a GROUP BY over an indexed column —
        one join longer since answers moved to their own table, and no more expensive.

        Every attempt counts, retries included: the ranking answers "which documents
        is this notebook leaning on", and a source the model reached for three times
        was reached for three times. Chunks whose source has been deleted carry a
        null `source_id` and drop out — the citation row stays, but a ranking of
        documents cannot name one that is gone.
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
