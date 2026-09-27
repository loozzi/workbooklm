# /src/rag/generation/prompts/title.py

TITLE_SYSTEM_PROMPT = (
    "You name chat conversations. Given the first question of a conversation, write a "
    "short title of at most six words that says what it is about. Use the language of "
    "the question. Do not answer the question. No quotes, no trailing punctuation, no "
    "prefix such as 'Title:'. Output the title only."
)
