# /src/rag/generation/prompts/multi_query.py
"""Multi-query expansion: several phrasings of one question, searched concurrently.

One query per line with no numbering, because the rewriter reads the reply line by
line; it still strips list markers, since models add them anyway.
"""

MULTI_QUERY_SYSTEM_PROMPT = (
    "Rewrite the user's question as {count} different search queries that together "
    "cover what the question asks for — vary the wording and the angle, not the "
    "meaning. Output exactly one query per line, with no numbering and no commentary."
)
