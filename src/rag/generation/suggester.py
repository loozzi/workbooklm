# /src/rag/generation/suggester.py
"""Questions to offer the user: follow-ups after an answer, starters for a notebook.

Decoration, like the session title, so it degrades the same way: a failed call or an
unreadable reply is an empty list, never an exception. A missing chip costs nothing;
an answer that errors because its chips did is a regression.

Both calls take plain text in — the passages are already strings by the time they
reach here — so the caller decides where they come from: the chunks an answer was
generated from, or a sample of every source in the notebook.
"""

import json
import re
from collections.abc import Sequence

import structlog
from langchain_core.messages import HumanMessage, SystemMessage

from rag.generation.prompts.suggest import FOLLOWUP_SYSTEM_PROMPT, STARTER_SYSTEM_PROMPT
from services.llm.client import LLMClient
from services.llm.schemas import Operation

log = structlog.get_logger(__name__)

# A chip is one line of a button. The prompt asks for fifteen words; this is the
# hard stop for a model that wrote a paragraph anyway.
MAX_QUESTION_CHARS = 150
# How much of each passage the prompt carries. The model needs the topic of a
# passage, not all of it, and a follow-up call must stay cheap beside the answer.
PASSAGE_CHARS = 600

_NUMBERING = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")
_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
_WRAPPING = "\"'“”‘’`* "


def clean_questions(
    raw: str, *, limit: int, exclude: Sequence[str] = ()
) -> list[str]:
    """A model's reply as at most `limit` distinct questions. Never raises.

    JSON first; when the reply is not JSON — a code fence, a preamble, a plain list —
    each non-empty line is read as a question instead. Duplicates and anything equal
    to `exclude` (the question just asked) are dropped, compared case-insensitively.
    """
    candidates: list[str] = []
    match = _JSON_OBJECT.search(raw)
    if match:
        try:
            parsed = json.loads(match.group(0))
            questions = parsed.get("questions") if isinstance(parsed, dict) else None
            if isinstance(questions, list):
                candidates = [str(q) for q in questions if isinstance(q, str | int | float)]
        except json.JSONDecodeError:
            candidates = []
    if not candidates:
        candidates = [
            line for line in raw.splitlines() if line.strip() and not line.strip().startswith("`")
        ]

    seen = {" ".join(text.split()).casefold() for text in exclude}
    cleaned: list[str] = []
    for candidate in candidates:
        text = " ".join(_NUMBERING.sub("", candidate).split()).strip(_WRAPPING)
        if not text or len(text) > MAX_QUESTION_CHARS or text.startswith(("{", "}")):
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(text)
        if len(cleaned) == limit:
            break
    return cleaned


def _passages(texts: Sequence[str]) -> str:
    return "\n\n".join(
        f"[{position}] {' '.join(text.split())[:PASSAGE_CHARS]}"
        for position, text in enumerate(texts, start=1)
    )


class LLMQuestionSuggester:
    """Takes an `LLMClient` rather than building one (D27), like the titler."""

    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm

    async def afollowups(
        self, question: str, answer: str, passages: Sequence[str], *, count: int = 3
    ) -> list[str]:
        """What to ask after `answer`. Empty when there is nothing to stand on.

        No passages means the answer was an abstention or had no evidence; follow-ups
        drawn from the answer text alone would invite questions the notebook cannot
        answer either.
        """
        if count <= 0 or not passages or not answer.strip():
            return []
        messages = [
            SystemMessage(FOLLOWUP_SYSTEM_PROMPT.format(count=count)),
            HumanMessage(
                f"Question:\n{question}\n\nAnswer:\n{answer}\n\nPassages:\n{_passages(passages)}"
            ),
        ]
        return await self._ask("suggest_followups", messages, count, exclude=[question])

    async def astarters(self, passages: Sequence[str], *, count: int = 5) -> list[str]:
        """What to ask first in a notebook, from a sample of its sources."""
        if count <= 0 or not passages:
            return []
        messages = [
            SystemMessage(STARTER_SYSTEM_PROMPT.format(count=count)),
            HumanMessage(f"Excerpts:\n{_passages(passages)}"),
        ]
        return await self._ask("suggest_starters", messages, count)

    async def _ask(
        self, operation: Operation, messages: list, count: int, *, exclude: Sequence[str] = ()
    ) -> list[str]:
        try:
            response = await self._llm.ainvoke(operation, messages)
        except Exception as exc:
            # `LLMClient` has already recorded the failed attempt.
            log.warning("suggestions.failed", operation=operation, error_type=type(exc).__name__)
            return []
        return clean_questions(response.text, limit=count, exclude=exclude)
