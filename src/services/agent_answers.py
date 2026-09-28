# /src/services/agent_answers.py

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from functools import cached_property

import structlog
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph.state import CompiledStateGraph
from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes

from agents.agent import AGENT_NAME, make_agent
from agents.citations import CitationNumbering
from agents.state import AgentContext, NotebookSearch
from agents.stream import StreamTranslator
from common.tracing import operation_span
from rag.generation.citations import claims_by_marker, extract_citations
from rag.retrieval.pipeline import RetrievalPipeline
from rag.schemas import (
    ChatTurn,
    CitationEvent,
    ScoredChunk,
    StatusEvent,
    StatusStage,
    TextDoneEvent,
    TokenEvent,
)
from services.chat_answers import AnswerRun
from services.chat_events import EngineEvent
from services.llm.callbacks import UsageCallbackHandler
from services.llm.usage import UsageSink
from services.rag_answers import ModelAnswerEngine, _retrieval_attributes, snapshot

log = structlog.get_logger(__name__)


class AgentAnswerEngine(ModelAnswerEngine):
    """Answers with a tool-calling agent, behind the same protocol as `RagAnswerEngine`."""

    @cached_property
    def _agent(self) -> CompiledStateGraph:
        return make_agent(self._chat_model)

    async def answer(
        self,
        question: str,
        *,
        notebook_id: uuid.UUID | None = None,
        history: Sequence[ChatTurn] = (),
        source_ids: Sequence[uuid.UUID] | None = None,
        run: AnswerRun | None = None,
        **_: object,
    ) -> AsyncIterator[EngineEvent]:
        """One answer: `status`es, `tool`s, `token`s, a `citation` per marker, `text_done`."""
        if notebook_id is None:
            raise ValueError("AgentAnswerEngine.answer requires a notebook_id")

        run = run or AnswerRun()
        usage = run.usage
        agent_settings = self._settings.agent
        context = AgentContext(
            search=self._search(notebook_id, source_ids, usage),
            numbering=CitationNumbering(
                max_searches=agent_settings.max_searches,
                context_token_budget=agent_settings.context_token_budget,
                tokenizer=self._settings.inference.tokenizer,
            ),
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

        translator = StreamTranslator()
        pieces: list[str] = []
        async for part in self._agent.astream(
            {"messages": self._messages(question, history)},
            config=config,
            context=context,
            stream_mode=["messages", "custom"],
            subgraphs=True,
            version="v2",
        ):
            for event in translator.feed(part):
                if isinstance(event, TokenEvent):
                    pieces.append(event.text)
                yield event
        for event in translator.finish():
            yield event

        sources = translator.sources
        run.retrieved_chunks = snapshot(sources)
        async for event in self._citations("".join(pieces), sources, notebook_id, usage):
            yield event

    async def _citations(
        self,
        text: str,
        sources: Sequence[ScoredChunk],
        notebook_id: uuid.UUID,
        usage: UsageSink,
    ) -> AsyncIterator[EngineEvent]:
        """A pending `citation` per marker the answer used, `text_done`, then the scores."""
        claims = claims_by_marker(text)
        citations = extract_citations(text, [scored.chunk for scored in sources], claims)
        verify = self._settings.inference.verify_citations
        for citation in citations:
            yield CitationEvent.of(citation, pending=verify)
        yield TextDoneEvent()
        if not citations or not verify:
            return

        yield StatusEvent(stage=StatusStage.VERIFYING)
        # Unlike `GenerationService`, nothing is prefetched while tokens stream: the
        # agent's sources are only final once the run is.
        session = self._verifier(notebook_id, usage).session(sources)
        try:
            async with aclosing(session.scores(citations, claims)) as scores:
                async for verified in scores:
                    yield CitationEvent.of(verified)
        finally:
            await session.aclose()

    def _messages(self, question: str, history: Sequence[ChatTurn]) -> list[BaseMessage]:
        """The last `history_turns` of the conversation, then the question."""
        turns = list(history)[-self._settings.inference.history_turns :]
        messages: list[BaseMessage] = [
            HumanMessage(turn.content) if turn.role == "user" else AIMessage(turn.content)
            for turn in turns
        ]
        messages.append(HumanMessage(question))
        return messages

    def _search(
        self,
        notebook_id: uuid.UUID,
        source_ids: Sequence[uuid.UUID] | None,
        usage: UsageSink,
    ) -> NotebookSearch:
        """This answer's search, bound to its scope: no rewriting, one `retrieve` span each."""
        pipeline = self._pipeline(notebook_id, usage)
        # The agent writes standalone queries itself; condensing or rewriting them again
        # would only spend LLM calls.
        config = self._retrieval_config.model_copy(
            update={"rewrite_strategy": "none", "condense_history_max_tokens": 0}
        )

        async def search(query: str, top_k: int) -> Sequence[ScoredChunk]:
            run_config = config.model_copy(
                update={
                    "final_top_k": top_k,
                    "dense_top_k": max(top_k, config.dense_top_k),
                    "sparse_top_k": max(top_k, config.sparse_top_k),
                }
            )
            with operation_span(
                "retrieve",
                kind=OpenInferenceSpanKindValues.RETRIEVER,
                **{SpanAttributes.INPUT_VALUE: query},
            ) as span:
                result = await pipeline.aretrieve(
                    notebook_id, query, config=run_config, source_ids=source_ids
                )
                span.set(**_retrieval_attributes(result))
            return result.chunks

        return search

    def _pipeline(self, notebook_id: uuid.UUID, usage: UsageSink) -> RetrievalPipeline:
        """This answer's pipeline: no condenser and no rewriter."""
        return RetrievalPipeline(
            embedding_service=self._embedder("embed_query", notebook_id, usage),
            vector_store=self._vector_store,
            embedding_dimension=self._settings.embedding.dimensions,
            sparse_encoder=self._sparse_encoder,
        )
