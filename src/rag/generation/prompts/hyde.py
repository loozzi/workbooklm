# /src/rag/generation/prompts/hyde.py
"""HyDE: search with a hypothetical answer instead of the question.

A question and the passage that answers it are phrased differently, so embedding a
plausible answer lands nearer the real passage than embedding the question does. The
passage only has to *look* like the answer — a wrong fact in it costs nothing,
because it is never shown to the user, only searched with.
"""

HYDE_SYSTEM_PROMPT = (
    "Write one short paragraph that answers the user's question, in the style of a "
    "passage from a reference document. If you are unsure of the facts, write what a "
    "plausible answer would look like rather than saying you do not know. Output the "
    "passage only, with no preamble."
)
