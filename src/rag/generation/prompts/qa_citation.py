# /src/rag/generation/prompts/qa_citation.py

from collections.abc import Sequence

from rag.schemas import Chunk

SECTION_SEPARATOR = " > "


def format_source(index: int, chunk: Chunk) -> str:
    """One numbered source block, provenance line first."""
    parts: list[str] = []
    if chunk.url:
        parts.append(chunk.url)
    if chunk.page_number is not None:
        parts.append(f"page {chunk.page_number}")
    if chunk.section_path:
        parts.append(SECTION_SEPARATOR.join(chunk.section_path))
    label = " — ".join(parts) if parts else "no location recorded"
    return f"[{index}] ({label})\n{chunk.text}"


def format_context(chunks: Sequence[Chunk]) -> str:
    """The numbered sources, in rank order, as one block for the user message."""
    return "\n\n".join(format_source(i, chunk) for i, chunk in enumerate(chunks, start=1))


QA_USER_TEMPLATE = (
    "Sources:\n"
    "{context}\n"
    "\n"
    "Question: {question}"
)

NO_CONTEXT_ANSWER = (
    "I could not find anything in this notebook's sources that answers that. "
    "Try rephrasing the question, or add a source that covers it."
)
