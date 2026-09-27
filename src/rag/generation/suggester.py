# /src/rag/generation/suggester.py

import json
import re
from collections.abc import Sequence

import structlog
from langchain_core.messages import HumanMessage, SystemMessage

from rag.generation.prompts.suggest import FOLLOWUP_SYSTEM_PROMPT, STARTER_SYSTEM_PROMPT
from services.llm.client import LLMClient
from services.llm.schemas import Operation

log = structlog.get_logger(__name__)

MAX_QUESTION_CHARS = 150
PASSAGE_CHARS = 600

_NUMBERING = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")
_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
_WRAPPING = "\"'“”‘’`* "


def clean_questions(
    raw: str, *, limit: int, exclude: Sequence[str] = ()
) -> list[str]:
    """A model's reply as at most `limit` distinct questions. Never raises."""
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
        """What to ask after `answer`. Empty when there is nothing to stand on."""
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
            log.warning("suggestions.failed", operation=operation, error_type=type(exc).__name__)
            return []
        return clean_questions(response.text, limit=count, exclude=exclude)
