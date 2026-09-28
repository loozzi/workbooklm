# /src/agents/tools/search_notebook.py

from langchain.tools import ToolRuntime, tool

from agents.citations import NumberedSource
from agents.state import AgentContext
from rag.generation.prompts import format_source

STAGE_SEARCHING = "searching"

NO_PASSAGES = "No passages found for this query."
BUDGET_SPENT = (
    "Search budget spent. Do not search again; answer with the passages you already have."
)


@tool(response_format="content_and_artifact")
async def search_notebook(
    query: str, runtime: ToolRuntime[AgentContext]
) -> tuple[str, list[NumberedSource]]:
    """Search the user's notebook sources."""
    numbering = runtime.context.numbering
    if not numbering.start_search():
        return BUDGET_SPENT, []

    runtime.stream_writer(
        {"stage": STAGE_SEARCHING, "query": query, "tool_call_id": runtime.tool_call_id}
    )

    chunks = await runtime.context.search(query)
    if not chunks:
        return NO_PASSAGES, []

    sources = numbering.number(chunks)
    if not sources:
        return BUDGET_SPENT, []
    content = "\n\n".join(format_source(s.index, s.chunk.chunk) for s in sources)
    return content, sources
