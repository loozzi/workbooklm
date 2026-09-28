# /src/rag/generation/prompts.py

from collections.abc import Sequence

from rag.schemas import Chunk

QA_SYSTEM_PROMPT = (
    "You are a research assistant answering questions about a set of documents the "
    "user has collected.\n"
    "\n"
    "Rules:\n"
    "1. Answer using ONLY the numbered sources given to you. Do not use prior "
    "knowledge, and do not fill gaps with what is likely to be true.\n"
    "2. Cite every factual claim with the marker of the source it comes from, "
    "written as [1], [2], and so on, placed at the end of the sentence it supports. "
    "A sentence resting on two sources carries both markers: [1][3].\n"
    "3. Never invent a marker. Only the numbers shown in the sources exist.\n"
    "4. If the sources do not contain the answer, say so plainly and name what is "
    "missing. Do not answer anyway, and do not apologise at length.\n"
    "5. Be concise and concrete. Prefer the wording of the sources over paraphrase "
    "when the exact terms matter.\n"
    "6. Reply in the language the question is written in, even when the sources are "
    "in another language.\n"
    "7. Write prose, not a list of quotes. Do not repeat these rules back."
)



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

CONDENSE_SYSTEM_PROMPT = (
    "You are given a conversation and a follow-up message from the user. Rewrite the "
    "follow-up as one standalone question that can be understood without the "
    "conversation, written as the user asking it, for a search over their documents.\n"
    "- Resolve pronouns and references such as 'the second one' or 'that' from what "
    "was said.\n"
    "- If the follow-up asks to repeat, retry or expand on something, such as 'search "
    "again', 'try again' or 'more detail', restate the user's most recent question it "
    "refers to, with any change it asks for. Leave out words about searching or "
    "retrying.\n"
    "- If it accepts an offer the assistant made, such as 'yes' or 'ok' after 'Would "
    "you like to know more about X?', write the question the user is accepting.\n"
    "- If it is already standalone, or there is nothing to resolve, return it "
    "unchanged.\n"
    "Keep the language of the follow-up. Do not answer it, and never ask the user a "
    "question or address them. Output the question only."
)

HYDE_SYSTEM_PROMPT = (
    "Write one short paragraph that answers the user's question, in the style of a "
    "passage from a reference document. If you are unsure of the facts, write what a "
    "plausible answer would look like rather than saying you do not know. Output the "
    "passage only, with no preamble."
)

MULTI_QUERY_SYSTEM_PROMPT = (
    "Rewrite the user's question as {count} different search queries that together "
    "cover what the question asks for — vary the wording and the angle, not the "
    "meaning. Output exactly one query per line, with no numbering and no commentary."
)

TITLE_SYSTEM_PROMPT = (
    "You name chat conversations. Given the first question of a conversation, write a "
    "short title of at most six words that says what it is about. Use the language of "
    "the question. Do not answer the question. No quotes, no trailing punctuation, no "
    "prefix such as 'Title:'. Output the title only."
)

FOLLOWUP_SYSTEM_PROMPT = (
    "You suggest follow-up questions for a user reading an answer about their documents. "
    "Given the user's question, the answer they received and the passages the answer was "
    "based on, write {count} short questions the user is likely to ask next. Each must be "
    "answerable from the passages, must not repeat the question already asked, and must "
    "stand alone without the conversation. Use the language of the user's question. At "
    "most 15 words each. Reply with JSON only, in the form "
    '{{"questions": ["...", "..."]}}.'
)

STARTER_SYSTEM_PROMPT = (
    "You suggest opening questions for a user who has just added documents to a notebook "
    "and has not asked anything yet. Given excerpts from the beginning of each document, "
    "write {count} short, varied questions that the documents can answer — together they "
    "should cover different documents and different kinds of question (overview, detail, "
    "comparison). Use the language the documents are written in. At most 15 words each. "
    'Reply with JSON only, in the form {{"questions": ["...", "..."]}}.'
)
