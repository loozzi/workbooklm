# /src/agents/state.py

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from agents.citations import CitationNumbering
from rag.schemas import ScoredChunk

NotebookSearch = Callable[[str, int], Awaitable[Sequence[ScoredChunk]]]


@dataclass(frozen=True)
class AgentContext:
    """One answer's runtime context: a search already bound to its scope, and the numbering."""

    search: NotebookSearch
    numbering: CitationNumbering
