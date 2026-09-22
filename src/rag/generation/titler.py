# /src/rag/generation/titler.py
"""A chat session's title, from the question that opened it.

One cheap call, made alongside the first answer rather than before it: the title is
decoration, and a user waiting on an answer must not also wait on a label. Like the
condenser, this degrades rather than fails — a blank or failed call falls back to the
question itself, cut to fit, which is a worse title but never a missing one.
"""

import re

import structlog
from langchain_core.messages import HumanMessage, SystemMessage

from rag.generation.prompts.title import TITLE_SYSTEM_PROMPT
from services.llm.client import LLMClient

log = structlog.get_logger(__name__)

# What the session list can show on one line. The column allows 255; a title that
# long is a paragraph, and a model that returns one ignored the prompt.
MAX_TITLE_CHARS = 80
# The fallback is cut shorter than a model title may be: a truncated question reads
# as truncated, so it should at least be brief.
FALLBACK_TITLE_CHARS = 60

_PREFIX = re.compile(r"^(title|tiêu đề)\s*:\s*", re.IGNORECASE)
_WRAPPING = "\"'“”‘’`*#_ "


def fallback_title(question: str) -> str:
    """The question itself, on one line and cut at a word boundary."""
    text = " ".join(question.split())
    if len(text) <= FALLBACK_TITLE_CHARS:
        return text
    cut = text[:FALLBACK_TITLE_CHARS].rsplit(" ", 1)[0] or text[:FALLBACK_TITLE_CHARS]
    return f"{cut.rstrip(' ,;:.-')}…"


def clean_title(raw: str) -> str | None:
    """A model's reply as a title, or None when nothing usable is left.

    Models decorate despite the prompt — quotes, a markdown heading, "Title:", a full
    stop — and a title that arrives as two lines is a title and an explanation.
    """
    line = next((ln.strip() for ln in raw.splitlines() if ln.strip()), "")
    line = _PREFIX.sub("", line).strip(_WRAPPING).rstrip(".。!?:;").strip(_WRAPPING)
    line = " ".join(line.split())
    if not line:
        return None
    if len(line) > MAX_TITLE_CHARS:
        line = line[:MAX_TITLE_CHARS].rsplit(" ", 1)[0] + "…"
    return line


class LLMSessionTitler:
    """Takes an `LLMClient` rather than building one (D27), like the condenser."""

    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm

    async def atitle(self, question: str) -> str:
        messages = [SystemMessage(TITLE_SYSTEM_PROMPT), HumanMessage(question)]
        try:
            response = await self._llm.ainvoke("title", messages)
        except Exception as exc:
            # `LLMClient` has already recorded the failed attempt.
            log.warning("session_title.failed", error_type=type(exc).__name__)
            return fallback_title(question)
        return clean_title(response.text) or fallback_title(question)
