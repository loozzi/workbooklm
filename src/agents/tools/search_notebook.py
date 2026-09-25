# /src/agents/tools/search_notebook.py
"""`search_notebook(query)`: the agent's one project tool, and the scope it cannot see.

Constraint 9 (software-architecture.md §10): the scope — `notebook_id`, `source_ids` —
is bound in the factory's closure and is never a tool argument. An argument is chosen
by the model, and so by any instruction hidden in a document the model has read; a
closure is chosen by the engine, from the authenticated request. The model sets only
`query`, and `test_search_notebook_tool.py` fails the build if that ever changes.

Passed through the closure rather than `ToolRuntime`/`config["configurable"]`: both are
out of the model's reach, but a closure is a plain function to test and cannot be left
off at the call site — a tool built without a scope does not exist.
"""

import asyncio
import uuid
from collections.abc import Sequence

from langchain_core.tools import BaseTool, tool
from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes

from agents.citations import CitationNumbering, NumberedSource
from common.tracing import operation_span
from rag.generation.prompts.qa_citation import format_source
from rag.retrieval.pipeline import RetrievalPipeline
from rag.schemas import RetrievalConfig
from services.chat_stream import EVENT_STATUS
from services.rag_answers import _retrieval_attributes

# The wire stage for a search (architecture.md §6.2, §7.2). Sent in place of
# `retrieving`, once per search, with the query the agent wrote — the one thing the
# user could not otherwise see about why the answer took three searches.
STAGE_SEARCHING = "searching"

# What the model reads instead of passages. Strings, not exceptions: an empty or
# refused search is information the model acts on (rephrase, or answer), and an
# exception would end the run over something the model could have handled.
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
    """Build one answer's `search_notebook`, closed over that answer's scope and state.

    Args:
        notebook_id (uuid.UUID): The notebook every search is filtered to inside
            Qdrant (constraint 8), from `owned_notebook`.
        source_ids (Sequence[uuid.UUID] | None): The user's source selection, or
            None for all of them. Narrows the same Qdrant query.
        pipeline (RetrievalPipeline): Built by the engine per answer, with that
            answer's metered embedders.
        config (RetrievalConfig): The app's retrieval config. The tool searches with a
            copy that has rewriting and condensing off — see below.
        numbering (CitationNumbering): The run's `[n]` numbering and budgets.
        events (asyncio.Queue[tuple[str, dict]]): The run's side channel of wire
            events, which the engine merges with the graph stream (§6).

    Returns:
        BaseTool: `search_notebook`, whose argument schema is `{query}` alone.
    """
    # The agent writes standalone search queries itself. Condensing them against the
    # history, or HyDE-rewriting them, would spend an LLM call per search to rewrite
    # what an LLM just wrote. No history is passed either, so the condenser would not
    # run anyway; the explicit 0 keeps that true if someone adds history later.
    search_config = config.model_copy(
        update={"rewrite_strategy": "none", "condense_history_max_tokens": 0}
    )

    @tool(response_format="content_and_artifact")
    async def search_notebook(query: str) -> tuple[str, list[NumberedSource]]:
        """Search the user's notebook sources. Returns numbered passages; cite them as [n].

        Write `query` as a standalone search query: the search does not see the
        conversation. A passage keeps its number across searches.
        """
        # Counted before the search, so a search past the cap costs no embedding call
        # and no Qdrant query.
        if not numbering.start_search():
            return BUDGET_SPENT, []

        events.put_nowait((EVENT_STATUS, {"stage": STAGE_SEARCHING, "query": query}))

        # The same span `RagAnswerEngine._retrieve` opens, so Phoenix shows what each
        # of the agent's searches found, and "found nothing" stays distinguishable
        # from "found it and the model ignored it".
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

        # Numbered here, before the result leaves the tool, and printed into both
        # halves: if Deep Agents evicts a long `content` to its filesystem, the
        # markers move with it and the artifact stays on the ToolMessage.
        sources = numbering.number(result.chunks)
        if not sources:
            return BUDGET_SPENT, []
        content = "\n\n".join(format_source(s.index, s.chunk.chunk) for s in sources)
        return content, sources

    return search_notebook
