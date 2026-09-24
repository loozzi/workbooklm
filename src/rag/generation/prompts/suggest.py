# /src/rag/generation/prompts/suggest.py
"""Suggested questions: what to ask next, and what to ask first.

Both prompts ask for JSON rather than a numbered list. A list comes back numbered,
bulleted or prefixed in whatever style the model prefers that day; one JSON shape is
one parser, and `clean_questions` still copes when a model ignores it.

"Answerable from the passages" is the rule that matters. A suggestion the notebook
cannot answer is worse than none — the user clicks it and gets an abstention — so the
model sees the same passages the answer stood on (follow-ups) or a sample of every
source (starters), and is told to stay inside them.

The language rule is the titler's, for the titler's reason: without it a Vietnamese
conversation gets English chips.
"""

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
