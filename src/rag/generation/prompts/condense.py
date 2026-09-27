# /src/rag/generation/prompts/condense.py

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
