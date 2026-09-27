# /src/agents/citations.py

from collections.abc import Iterable, Sequence
from functools import lru_cache

import structlog
import tiktoken
from pydantic import BaseModel

from rag.schemas import Chunk, ScoredChunk

log = structlog.get_logger(__name__)


@lru_cache(maxsize=4)
def _encoding(name: str) -> tiktoken.Encoding:
    """Built once per tokenizer name: `get_encoding` reads the BPE ranks from disk."""
    return tiktoken.get_encoding(name)


class NumberedSource(BaseModel):
    """One passage a search returned, with the `[n]` the model was shown for it."""

    index: int
    chunk: ScoredChunk


class CitationNumbering:
    """The one piece of per-run state the search tool closes over."""

    def __init__(
        self,
        *,
        max_searches: int,
        context_token_budget: int,
        tokenizer: str = "cl100k_base",
    ) -> None:
        self._numbers: dict[str, int] = {}
        self._max_searches = max_searches
        self._searches = 0
        self._tokens_left = context_token_budget
        self._encoding = _encoding(tokenizer)

    @property
    def searches(self) -> int:
        """Searches this run has started."""
        return self._searches

    @property
    def exhausted(self) -> bool:
        """True once no further search may run: the cap is reached or no tokens are left."""
        return self._searches >= self._max_searches or self._tokens_left <= 0

    def start_search(self) -> bool:
        """Count a search against `max_searches`; False, and nothing counted, if spent."""
        if self.exhausted:
            return False
        self._searches += 1
        return True

    def number(self, results: Sequence[ScoredChunk]) -> list[NumberedSource]:
        """Number the ranked prefix of `results` that fits the token budget."""
        numbered: list[NumberedSource] = []
        for scored in results:
            cost = len(self._encoding.encode(scored.chunk.text))
            if cost > self._tokens_left and self._numbers:
                break
            self._tokens_left -= cost
            numbered.append(NumberedSource(index=self._index_of(scored.chunk), chunk=scored))
        if len(numbered) < len(results):
            log.info(
                "agent.search_trimmed",
                kept=len(numbered),
                retrieved=len(results),
                searches=self._searches,
            )
        return numbered

    def _index_of(self, chunk: Chunk) -> int:
        key = str(chunk.point_id)
        if key not in self._numbers:
            self._numbers[key] = len(self._numbers) + 1
        return self._numbers[key]


def collect_sources(artifacts: Iterable[Sequence[NumberedSource]]) -> list[ScoredChunk]:
    """An answer's source list from the artifacts of its `search_notebook` results."""
    by_index: dict[int, ScoredChunk] = {}
    for artifact in artifacts:
        for source in artifact:
            by_index.setdefault(source.index, source.chunk)

    sources: list[ScoredChunk] = []
    for expected in range(1, len(by_index) + 1):
        if expected not in by_index:
            log.warning(
                "agent.source_numbering_gap",
                missing=expected,
                collected=len(by_index),
                highest=max(by_index),
            )
            break
        sources.append(by_index[expected])
    return sources
