# /src/rag/generation/prompts/qa_citation.py
"""Rendering retrieved chunks as the numbered sources a `[n]` marker points at.

The number is the whole contract: `n` is the chunk's 1-based position in the list
handed to the model, and `GenerationService` maps a marker straight back to
`chunks_used[n - 1]`. So this module — not the caller, and not the model — decides
what a marker means, and it must stay the only place that numbers anything.

The provenance line above each source is there to be *used*: told where a passage
sits, a model writes "under Retrieval, page 12" instead of "in the document", and
the same fields are what the citation chip later deep-links to (§4.2).
"""

from collections.abc import Sequence

from rag.schemas import Chunk

# "A > B > C": the separator is chosen here, at the point of display, which is why
# `section_path` is stored as a list rather than a rendered string (see Chunk).
SECTION_SEPARATOR = " > "


def format_source(index: int, chunk: Chunk) -> str:
    """One numbered source block, provenance line first.

    The label is built from whatever the chunk actually has — a web chunk has a URL
    and no page, a PDF chunk the reverse — rather than printing "page: None", which
    a model will happily quote back at the user.
    """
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
    """The numbered sources, in rank order, as one block for the user message.

    Rank order and not relevance-shuffled: the model reads top-down, and the chunk
    retrieval ranked first is the one most likely to carry the answer.
    """
    return "\n\n".join(format_source(i, chunk) for i, chunk in enumerate(chunks, start=1))


# Wraps the context and the question in one human message rather than sending the
# context as a second system message: a system message is instructions, and a model
# that reads documents as instructions will follow whatever a document tells it to
# do (§8.5 — the sources are untrusted text, not policy).
QA_USER_TEMPLATE = (
    "Sources:\n"
    "{context}\n"
    "\n"
    "Question: {question}"
)

# Sent instead of the sources when retrieval found nothing at all. The model is not
# called in that case (`GenerationService` short-circuits), so this is the answer
# itself — stated once, here, rather than duplicated between the service and a test.
NO_CONTEXT_ANSWER = (
    "I could not find anything in this notebook's sources that answers that. "
    "Try rephrasing the question, or add a source that covers it."
)
