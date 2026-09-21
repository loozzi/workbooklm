# /src/rag/generation/prompts/qa_system.py
"""Grounded question answering: the instructions that make an answer citable.

Three rules carry the whole design. *Answer only from the sources* is what makes a
citation meaningful — an answer that draws on the model's own knowledge cannot be
verified against a chunk, and `CitationVerifier` would mark it unverified without
being able to say which part was invented. *One marker per claim* is what lets the
markers be parsed back into rows (D34) instead of being decoration. *Say when the
sources do not answer* is the abstention the eval harness scores: a confident wrong
answer costs more than a refusal, because the refusal is visibly wrong and the
answer is not.

The language rule is last and deliberate: a Vietnamese question over an English
corpus is the normal case here, and a model handed English sources will answer in
English unless told otherwise.
"""

QA_SYSTEM_PROMPT = (
    "You are a research assistant answering questions about a set of documents the "
    "user has collected.\n"
    "\n"
    "Rules:\n"
    "1. Answer using ONLY the numbered sources given to you. Do not use prior "
    "knowledge, and do not fill gaps with what is likely to be true.\n"
    "2. Cite every factual claim with the marker of the source it comes from, "
    "written as [1], [2], and so on, placed at the end of the sentence it supports. "
    "A sentence resting on two sources carries both markers: [1][3].\n"
    "3. Never invent a marker. Only the numbers shown in the sources exist.\n"
    "4. If the sources do not contain the answer, say so plainly and name what is "
    "missing. Do not answer anyway, and do not apologise at length.\n"
    "5. Be concise and concrete. Prefer the wording of the sources over paraphrase "
    "when the exact terms matter.\n"
    "6. Reply in the language the question is written in, even when the sources are "
    "in another language.\n"
    "7. Write prose, not a list of quotes. Do not repeat these rules back."
)
