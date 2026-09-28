# /src/services/agent_answers.py

import uuid
from collections.abc import AsyncIterator, Sequence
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
from rag.retrieval.pipeline import RetrievalPipeline
from rag.schemas import ChatTurn, ScoredChunk
from services.chat_answers import AnswerRun
from services.llm.callbacks import UsageCallbackHandler
from services.llm.usage import UsageSink
from services.rag_answers import ModelAnswerEngine, _retrieval_attributes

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
    ) -> AsyncIterator[tuple[str, dict]]:
        """One answer as wire events: `status`es, then `token`s."""
        if notebook_id is None:
            raise ValueError("AgentAnswerEngine.answer requires a notebook_id")

        usage = (run or AnswerRun()).usage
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
        async for part in self._agent.astream(
            {"messages": self._messages(question, history)},
            config=config,
            context=context,
            stream_mode=["messages", "custom"],
            subgraphs=True,
            version="v2",
        ):
            for event in translator.feed(part):
                yield event
        for event in translator.finish():
            yield event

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

        async def search(query: str) -> Sequence[ScoredChunk]:
            with operation_span(
                "retrieve",
                kind=OpenInferenceSpanKindValues.RETRIEVER,
                **{SpanAttributes.INPUT_VALUE: query},
            ) as span:
                result = await pipeline.aretrieve(
                    notebook_id, query, config=config, source_ids=source_ids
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
