# /src/rag/generation/prompts/multi_query.py

MULTI_QUERY_SYSTEM_PROMPT = (
    "Rewrite the user's question as {count} different search queries that together "
    "cover what the question asks for — vary the wording and the angle, not the "
    "meaning. Output exactly one query per line, with no numbering and no commentary."
)
