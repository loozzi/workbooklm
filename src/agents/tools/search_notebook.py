# /src/agents/tools/search_notebook.py

import asyncio
import uuid
from collections.abc import Sequence

from langchain_core.tools import BaseTool, tool
from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes

from agents.citations import CitationNumbering, NumberedSource
from common.tracing import operation_span
from rag.generation.prompts import format_source
from rag.retrieval.pipeline import RetrievalPipeline
from rag.schemas import RetrievalConfig
from services.chat_stream import EVENT_STATUS
from services.rag_answers import _retrieval_attributes

STAGE_SEARCHING = "searching"

NO_PASSAGES = "No passages found for this query."
BUDGET_SPENT = (
    "Search budget spent. Do not search again; answer with the passages you already have."
)


def make_search_tool(
    *,
    notebook_id: uuid.UUID,
    source_ids: Sequence[uuid.UUID] | None,
    pipeline: RetrievalPipeline,
    config: RetrievalConfig,
    numbering: CitationNumbering,
    events: asyncio.Queue[tuple[str, dict]],
) -> BaseTool:
    """Build one answer's `search_notebook`, closed over that answer's scope and state."""
    search_config = config.model_copy(
        update={"rewrite_strategy": "none", "condense_history_max_tokens": 0}
    )

    @tool(response_format="content_and_artifact")
    async def search_notebook(query: str) -> tuple[str, list[NumberedSource]]:
        """Search the user's notebook sources."""
        if not numbering.start_search():
            return BUDGET_SPENT, []

        events.put_nowait((EVENT_STATUS, {"stage": STAGE_SEARCHING, "query": query}))

        with operation_span(
            "retrieve",
            kind=OpenInferenceSpanKindValues.RETRIEVER,
            **{SpanAttributes.INPUT_VALUE: query},
        ) as span:
            result = await pipeline.aretrieve(
                notebook_id, query, config=search_config, source_ids=source_ids
            )
            span.set(**_retrieval_attributes(result))

        if not result.chunks:
            return NO_PASSAGES, []

        sources = numbering.number(result.chunks)
        if not sources:
            return BUDGET_SPENT, []
        content = "\n\n".join(format_source(s.index, s.chunk.chunk) for s in sources)
        return content, sources

    return search_notebook
