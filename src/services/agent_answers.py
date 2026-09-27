# /src/services/agent_answers.py
"""The agent answer engine: Deep Agents, with retrieval as one tool (D47, §5.7).

A second `AnswerEngineProtocol` beside `RagAnswerEngine`. The gateway, persistence,
the conversation tree and the Redis Stream do not know which one answered.

Structured like `RagAnswerEngine`: long-lived collaborators on `__init__`, and
everything per answer — the numbering, the metered embedder, the pipeline, the tool,
the agent itself — built inside `answer`. Compiling the agent per answer costs
milliseconds and guarantees nothing leaks from one chat into another: the tool
closes over this answer's notebook, and the numbering is this answer's alone.

No checkpointer. The conversation is a tree in Postgres (D40–D41), and a retry or an
edit starts a new branch; a checkpointer keyed on a thread id would remember the
branch the user just left. History is sent in full each run, as the RAG engine does.

`deepagents` and `langgraph` are imported here and under `agents/` only (§3.1).
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any

import structlog
from deepagents import create_deep_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from agents.citations import CitationNumbering
from agents.prompts import AGENT_SYSTEM_PROMPT
from agents.stream import StreamTranslator
from agents.tools.search_notebook import make_search_tool
from config import Settings
from rag.generation.suggester import LLMQuestionSuggester
from rag.generation.titler import LLMSessionTitler
from rag.retrieval.embeddings import EmbeddingService
from rag.retrieval.pipeline import RetrievalPipeline
from rag.retrieval.sparse_encoder import SparseEncoder
from rag.retrieval.vector_store import VectorStore
from rag.schemas import ChatTurn
from services.chat_answers import AnswerRun
from services.llm.callbacks import UsageCallbackHandler
from services.llm.client import LLMClient
from services.llm.embeddings import MeteredEmbeddingService
from services.llm.usage import ListUsageSink, UsageSink
from services.rag_answers import retrieval_config

log = structlog.get_logger(__name__)

# The main agent's name. Deep Agents stamps it on every run of the main agent as
# `lc_agent_name`, which is how `UsageCallbackHandler` tells a subagent's turn from
# the main agent's — so both must be given the same string.
AGENT_NAME = "workbooklm"


class AgentAnswerEngine:
    """Answers with a tool-calling agent, behind the same protocol as `RagAnswerEngine`."""

    def __init__(
        self,
        *,
        settings: Settings,
        chat_model: BaseChatModel,
        embedding_service: EmbeddingService,
        vector_store: VectorStore,
        sparse_encoder: SparseEncoder | None = None,
    ) -> None:
        self._settings = settings
        # The app's instance, never a "provider:model" string: Deep Agents would build
        # a fresh model from a string, without `factory.py`'s provider quirks, and an
        # OpenAI stream built that way reports zero tokens to the ledger.
        self._chat_model = chat_model
        self._embedding_service = embedding_service
        self._vector_store = vector_store
        self._sparse_encoder = sparse_encoder
        self._retrieval_config = retrieval_config(settings)

    async def answer(
        self,
        question: str,
        *,
        notebook_id: uuid.UUID | None = None,
        history: Sequence[ChatTurn] = (),
        source_ids: Sequence[uuid.UUID] | None = None,
        run: AnswerRun | None = None,
        **_: object,
    ) -> AsyncIterator[tuple[str, dict]]:
        """One answer as wire events: `status`es, then `token`s.

        No `done` and no `error`, as for `RagAnswerEngine`. A `GraphRecursionError`
        (the step limit, a safety net) propagates and becomes `error` in `ChatRunner`.
        """
        if notebook_id is None:
            raise ValueError("AgentAnswerEngine.answer requires a notebook_id")

        usage: UsageSink = run.usage if run is not None else ListUsageSink()
        agent_settings = self._settings.agent
        # One queue for the tool's `searching` events and the graph's parts, so they
        # reach the wire in the order they happened (see `_merged`).
        queue: asyncio.Queue[Any] = asyncio.Queue()

        tool = make_search_tool(
            notebook_id=notebook_id,
            source_ids=source_ids,
            pipeline=self._pipeline(notebook_id, usage),
            config=self._retrieval_config,
            numbering=CitationNumbering(
                max_searches=agent_settings.max_searches,
                context_token_budget=agent_settings.context_token_budget,
                tokenizer=self._settings.inference.tokenizer,
            ),
            events=queue,
        )
        agent = create_deep_agent(
            model=self._chat_model,
            tools=[tool],
            system_prompt=AGENT_SYSTEM_PROMPT,
            name=AGENT_NAME,
        )
        config = {
            # Propagated by LangChain into every nested run, subagents included, so
            # every model call of this answer lands in its sink (§8.3).
            "callbacks": [
                UsageCallbackHandler(
                    usage,
                    provider=self._settings.llm.provider,
                    model_name=self._settings.llm.model,
                    notebook_id=notebook_id,
                    main_agent_name=AGENT_NAME,
                )
            ],
            "recursion_limit": agent_settings.recursion_limit,
        }
        stream = agent.astream(
            {"messages": self._messages(question, history)},
            config=config,
            stream_mode="messages",
            subgraphs=True,
            version="v2",
        )

        translator = StreamTranslator()
        async for item in _merged(stream, queue):
            if isinstance(item, _GraphPart):
                for event in translator.feed(item.part):
                    yield event
            else:
                yield item
        for event in translator.finish():
            yield event
        # `translator.sources` is the answer's source list: citations, verification
        # and the run's snapshot are built from it after the text (§5.7, §8).

    async def title(
        self,
        question: str,
        *,
        notebook_id: uuid.UUID | None = None,
        usage: UsageSink | None = None,
    ) -> str:
        """A session title — the same one-call titler the RAG engine uses. No agent."""
        return await LLMSessionTitler(self._client(notebook_id, usage)).atitle(question)

    async def suggest_followups(
        self,
        question: str,
        answer: str,
        passages: Sequence[str],
        *,
        notebook_id: uuid.UUID | None = None,
        usage: UsageSink | None = None,
    ) -> list[str]:
        """Follow-up chips — the same one-call suggester the RAG engine uses."""
        return await LLMQuestionSuggester(self._client(notebook_id, usage)).afollowups(
            question, answer, passages, count=self._settings.suggestions.followup_count
        )

    def _messages(self, question: str, history: Sequence[ChatTurn]) -> list[BaseMessage]:
        """The last `history_turns` of the conversation, then the question.

        The same window the RAG engine sends, so switching engines does not change
        how much of the conversation the model sees.
        """
        turns = list(history)[-self._settings.inference.history_turns :]
        messages: list[BaseMessage] = [
            HumanMessage(turn.content) if turn.role == "user" else AIMessage(turn.content)
            for turn in turns
        ]
        messages.append(HumanMessage(question))
        return messages

    def _pipeline(self, notebook_id: uuid.UUID, usage: UsageSink) -> RetrievalPipeline:
        """This answer's pipeline: no condenser and no rewriter.

        The agent writes standalone queries, and the tool turns both stages off
        (`make_search_tool`). Leaving them out of the wiring as well means a config
        that asked for them fails loudly in `_check_wiring` instead of spending calls.
        """
        return RetrievalPipeline(
            embedding_service=MeteredEmbeddingService(
                self._embedding_service,
                operation="embed_query",
                provider=self._settings.embedding.provider,
                model_name=self._settings.embedding.model,
                sink=usage,
                notebook_id=notebook_id,
            ),
            vector_store=self._vector_store,
            embedding_dimension=self._settings.embedding.dimensions,
            sparse_encoder=self._sparse_encoder,
        )

    def _client(self, notebook_id: uuid.UUID | None, usage: UsageSink | None) -> LLMClient:
        return LLMClient(
            model=self._chat_model,
            provider=self._settings.llm.provider,
            model_name=self._settings.llm.model,
            sink=usage if usage is not None else ListUsageSink(),
            notebook_id=notebook_id,
        )


@dataclass(frozen=True)
class _GraphPart:
    """A graph stream part on the shared queue, told apart from the tool's events."""

    part: dict[str, Any]


_END = object()


@dataclass(frozen=True)
class _Failed:
    error: Exception


async def _merged(
    stream: AsyncIterator[dict[str, Any]], queue: asyncio.Queue[Any]
) -> AsyncIterator[Any]:
    """The graph stream and the tool's events, in the order they happened.

    The graph is pumped into the same queue the tool pushes onto, from a task of its
    own. Reading the two sources separately would hold `searching` back until the
    next graph part — which, for a search, is its result: the user would see
    "searching" only once the search was over.

    Closing this generator (Stop, a disconnect) cancels the pump, and with it the
    graph run and any model call in flight. The pump is created inside the caller's
    context, so it inherits the answer's trace span.
    """

    async def pump() -> None:
        try:
            async for part in stream:
                queue.put_nowait(_GraphPart(part))
        # Exception, not BaseException: a CancelledError is this generator closing,
        # and nobody is left to read a `_Failed`.
        except Exception as exc:
            queue.put_nowait(_Failed(exc))
        else:
            queue.put_nowait(_END)

    task = asyncio.create_task(pump())
    try:
        while True:
            item = await queue.get()
            if item is _END:
                return
            if isinstance(item, _Failed):
                raise item.error
            yield item
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
