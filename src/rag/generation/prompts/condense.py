# /src/rag/generation/prompts/condense.py
"""Condensing: a follow-up rewritten as a question that stands on its own.

"And the second one?" means nothing to BM25, to an embedding, or to a cross-encoder;
the question it stands for does. The prompt says "do not answer" because the model's
instinct, handed a conversation, is to continue it — and an answer searched for as
if it were a question retrieves whatever the model guessed.
"""

CONDENSE_SYSTEM_PROMPT = (
    "You are given a conversation and a follow-up question. Rewrite the follow-up as "
    "one standalone question that can be understood without the conversation: "
    "resolve pronouns and references such as 'the second one' or 'that' from what "
    "was said. Keep the language of the follow-up question. If it is already "
    "standalone, return it unchanged. Do not answer it. Output the question only."
)
