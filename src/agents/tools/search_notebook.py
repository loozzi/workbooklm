# /src/agents/tools/search_notebook.py

from typing import Annotated

from langchain.tools import ToolRuntime, tool
from pydantic import Field

from agents.citations import NumberedSource
from agents.state import AgentContext
from rag.generation.prompts import format_source

STAGE_SEARCHING = "searching"
DEFAULT_TOP_K = 5
MAX_TOP_K = 20

NO_PASSAGES = "No passages found for this query."
BUDGET_SPENT = (
    "Search budget spent. Do not search again; answer with the passages you already have."
)


@tool(response_format="content_and_artifact")
async def search_notebook(
    query: Annotated[
        str, Field(description="A standalone search phrase; the search does not see the chat.")
    ],
    runtime: ToolRuntime[AgentContext],
    # Bounded here, not only in the prompt: the model's arguments are validated against it.
    top_k: Annotated[
        int,
        Field(
            ge=1,
            le=MAX_TOP_K,
            description="How many passages to return: 3-5 for one fact, 8-12 for an "
            "explanation, 15-20 only for an overview of a whole document or topic.",
        ),
    ] = DEFAULT_TOP_K,
) -> tuple[str, list[NumberedSource]]:
    """Search the user's notebook sources."""
    numbering = runtime.context.numbering
    if not numbering.start_search():
        return BUDGET_SPENT, []

    runtime.stream_writer(
        {
            "stage": STAGE_SEARCHING,
            "query": query,
            "top_k": top_k,
            "tool_call_id": runtime.tool_call_id,
        }
    )

    chunks = await runtime.context.search(query, top_k=top_k)
    if not chunks:
        return NO_PASSAGES, []

    sources = numbering.number(chunks)
    if not sources:
        return BUDGET_SPENT, []
    content = "\n\n".join(format_source(s.index, s.chunk.chunk) for s in sources)
    return content, sources
