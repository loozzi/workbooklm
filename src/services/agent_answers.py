# /src/services/agent_answers.py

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
        """One answer as wire events: `status`es, then `token`s."""
        if notebook_id is None:
            raise ValueError("AgentAnswerEngine.answer requires a notebook_id")

        usage: UsageSink = run.usage if run is not None else ListUsageSink()
        agent_settings = self._settings.agent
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
        """The last `history_turns` of the conversation, then the question."""
        turns = list(history)[-self._settings.inference.history_turns :]
        messages: list[BaseMessage] = [
            HumanMessage(turn.content) if turn.role == "user" else AIMessage(turn.content)
            for turn in turns
        ]
        messages.append(HumanMessage(question))
        return messages

    def _pipeline(self, notebook_id: uuid.UUID, usage: UsageSink) -> RetrievalPipeline:
        """This answer's pipeline: no condenser and no rewriter."""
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
    """The graph stream and the tool's events, in the order they happened."""

    async def pump() -> None:
        try:
            async for part in stream:
                queue.put_nowait(_GraphPart(part))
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
