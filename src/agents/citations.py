# /src/services/agent/citations.py
"""What the `search_notebook` tool hands the engine, and the numbering behind `[n]`.

The tool returns `(content, artifact)` (`response_format="content_and_artifact"`,
architecture.md §5.7, D47): the model reads `content`, the engine reads `artifact`, and
both halves ride on the same `ToolMessage`. The artifact is a `list[NumberedSource]`, so
an answer's sources arrive with the search that found them instead of being looked up
afterwards from some registry the tool and the engine would have to share.

Not in `rag/schemas.py`: this is the agent's tool protocol, not the engine's I/O.
`rag/generation/citations.py` never sees a `NumberedSource` — the engine turns the
collected list into the plain `Sequence[Chunk]`, in index order, that it takes.
"""

from collections.abc import Iterable, Sequence
from functools import lru_cache

import structlog
import tiktoken
from pydantic import BaseModel

from rag.schemas import Chunk, ScoredChunk

log = structlog.get_logger(__name__)


@lru_cache(maxsize=4)
def _encoding(name: str) -> tiktoken.Encoding:
    """Built once per tokenizer name: `get_encoding` reads the BPE ranks from disk.

    A twin of the helper in `rag/generation/service.py` rather than an import of it:
    that one is private to `GenerationService`, and a three-line cache is not worth
    widening `rag/`'s surface for.
    """
    return tiktoken.get_encoding(name)


class NumberedSource(BaseModel):
    """One passage a search returned, with the `[n]` the model was shown for it.

    The number is assigned inside the tool and printed into `content` as well, so it
    survives Deep Agents evicting a long result into its filesystem: only `content`
    moves, with its markers, and the artifact stays on the `ToolMessage`.

    `chunk` is the whole `ScoredChunk`, not an id to look up later: it already carries
    what citations need (point id, source id, text, provenance) and the stored
    `dense_vector` the verifier reuses (D46). That vector is `exclude=True`, so a dump
    of this model — graph state, a tool-output span — leaves its ~10 KB out.
    """

    index: int
    chunk: ScoredChunk


class CitationNumbering:
    """The one piece of per-run state the search tool closes over.

    Two searches would each number their results from `[1]`, and the final answer's
    `[1]` would name two chunks. So one object per `answer()` maps chunk id → number:
    a new chunk gets the next number, a chunk seen before gets its old one, and `[n]`
    means the same passage in every search result and in the answer.

    It also holds the run's two budgets. `max_searches` caps the tool calls;
    `context_token_budget` caps the search-result text the run puts in context, since
    every result is re-read on every later turn. Tokens are counted the way
    `GenerationService._fit` counts them — `chunk.text` with tiktoken, whole chunks
    only — so the two engines' budgets mean the same thing.

    Not a source list: it keeps ids and counters, never the chunks, and nothing reads
    it back when the run ends. The sources are what the artifacts carried.

    Every method is synchronous, so two tool calls the agent makes in parallel (a
    `ToolNode` gathers them on one event loop) can never interleave inside one and
    hand out the same number twice.
    """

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
        """Count a search against `max_searches`; False, and nothing counted, if spent.

        Called by the tool before it retrieves, so a search past a budget costs no
        embedding call and no Qdrant query — the tool answers "budget spent" instead.
        """
        if self.exhausted:
            return False
        self._searches += 1
        return True

    def number(self, results: Sequence[ScoredChunk]) -> list[NumberedSource]:
        """Number the ranked prefix of `results` that fits the token budget.

        Whole chunks only, and a prefix rather than "whatever fits": a `[n]` has to
        point at a passage the model read in full (see `GenerationService._fit`), and
        skipping a large chunk to squeeze in a smaller, lower-ranked one would reorder
        what retrieval ranked. An empty return with results given means the budget ran
        out; the tool tells the model to answer with what it has.

        The very first passage of a run is kept even when it alone exceeds the budget,
        for `_fit`'s reason: a configuration mistake should not turn a grounded answer
        into "nothing found".

        A chunk already numbered keeps its number and still costs tokens: the tool
        prints it again, and the model reads it again.
        """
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
    """An answer's source list from the artifacts of its `search_notebook` results.

    Each index kept once (a chunk two searches both found appears in both artifacts),
    sorted by index, so `sources[n - 1]` is the chunk `[n]` names — the contract
    `rag/generation/citations.py` reads markers against.

    That contract needs the numbers to run 1..N without a hole. `CitationNumbering`
    only hands out a number inside a result it returns, so a hole means an artifact
    never reached the engine (a subagent namespace the stream reader skipped, say).
    The list stops at the hole rather than closing it up: closing it would shift every
    later chunk down one place, and each later `[n]` would silently cite the wrong
    passage. Stopping costs those citations instead, and the warning says why.
    """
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
