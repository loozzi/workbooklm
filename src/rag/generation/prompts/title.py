# /src/rag/generation/prompts/title.py
"""Titling: the first question of a chat, named in a few words for the session list.

"Do not answer" for the same reason the condense prompt says it — handed a question,
a model's instinct is to answer it, and a session list of half-answers is unreadable.
The language rule matters more than it looks: without it a Vietnamese question comes
back with an English title, and the list mixes languages the user never wrote in.
"""

TITLE_SYSTEM_PROMPT = (
    "You name chat conversations. Given the first question of a conversation, write a "
    "short title of at most six words that says what it is about. Use the language of "
    "the question. Do not answer the question. No quotes, no trailing punctuation, no "
    "prefix such as 'Title:'. Output the title only."
)
