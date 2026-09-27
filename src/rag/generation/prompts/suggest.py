# /src/rag/generation/prompts/suggest.py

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
