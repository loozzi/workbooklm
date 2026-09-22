# /src/rag/generation/prompts/condense.py
"""Condensing: a follow-up rewritten as a question that stands on its own.

"And the second one?" means nothing to BM25, to an embedding, or to a cross-encoder;
the question it stands for does. The prompt says "do not answer" because the model's
instinct, handed a conversation, is to continue it — and an answer searched for as
if it were a question retrieves whatever the model guessed.

A follow-up that is a request about the conversation rather than a question in it —
"search again", "try again", "more detail" — has no pronoun to resolve, and without
a rule for it the model read it as addressed to itself and wrote a clarifying
question *to the user* ("What would you like to search for again?"). That question
was then searched for, and retrieved nothing to do with what was asked. Hence the
rule to restate the user's last question, the words about searching dropped since
they only add noise to a search, and the ban on questions to the user. A bare "ok"
after an answer that ends "Would you like to know more about X?" failed the same way
("How else can I help you?"), which is what the rule about accepted offers is for.
"""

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
