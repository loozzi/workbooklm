# /src/rag/generation/citations.py
"""The rules that turn `[n]` markers into `Citation`s, and the verification around them.

Module-level functions over `(answer_text, sources)` rather than methods on
`GenerationService`, because two engines produce answer text: `GenerationService`
from one streamed call, and the agent engine (D47, architecture.md §5.7) from the
final turn of a tool loop. Both must read `[n]` back identically — a marker that
becomes a citation under one engine and is dropped under the other is a difference
no eval would attribute to its cause — so the rules exist here once.

`sources` is always the list `[n]` indexes into, 1-based: `sources[n - 1]` is the
chunk marker `n` names. How the list was built (a fitted context prefix, or the
sources collected from a run's tool results) is the caller's business.
"""

import asyncio
import re
from collections.abc import AsyncIterator, Sequence

import structlog

from rag.generation.verifier import VerificationSession
from rag.schemas import Chunk, Citation

log = structlog.get_logger(__name__)

# "[1]", "[1][3]" (two matches) and "[1, 3]" (one match, two numbers). Models produce
# all three whatever the prompt says, so all three are read back.
_MARKER = re.compile(r"\[\s*(\d+(?:\s*,\s*\d+)*)\s*\]")

# A sentence ends at ./!/? followed by whitespace, or at a line break. Deliberately
# naive: this splits a claim, not a document, and the failure mode of a wrong split
# ("Fig. 2 shows...") is a claim with an extra clause in it — which is still a true
# statement about what the chunk supports, and still lines up with its marker.
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")

# What removing a marker leaves behind. "event-driven [1]." becomes "event-driven ."
# without this, and that string is not cosmetic: it is the claim the verifier embeds
# and the claim the citation chip shows.
_ORPHANED_SPACE = re.compile(r"\s+(?=[.,;:!?)\]])")
_RUN_OF_SPACES = re.compile(r"[ \t]{2,}")


def extract_citations(
    answer_text: str,
    sources: Sequence[Chunk],
    claims: dict[int, list[str]] | None = None,
) -> list[Citation]:
    """One `Citation` per distinct `[n]` the answer used, in marker order.

    Per *marker*, not per sentence, because `chat_citations` is unique on
    (message_id, ordinal) and `ordinal` is the marker (D34, models/chat.py): two
    sentences citing [2] are one citation whose claim names both, not two rows
    that collide on insert.

    A marker outside the sources is dropped rather than stored with a null chunk.
    It names nothing — the model invented a source — and a citation chip that
    opens no document is worse than no chip.

    `claims` is `claims_by_marker(answer_text)`, passed in by a caller that also
    needs it for `scores_as_they_land`, so the answer is split once.
    """
    if claims is None:
        claims = claims_by_marker(answer_text)

    citations: list[Citation] = []
    for marker in sorted(claims):
        if not 1 <= marker <= len(sources):
            log.warning("generation.invented_marker", marker=marker, sources=len(sources))
            continue
        chunk = sources[marker - 1]
        citations.append(
            Citation(
                index=marker,
                claim=" ".join(claims[marker]),
                source_chunk_ids=[chunk.point_id],
                source_ids=[chunk.source_id],
            )
        )
    return citations


def claims_by_marker(answer_text: str) -> dict[int, list[str]]:
    """Every marker the answer used, with the sentences that used it, in order."""
    claims: dict[int, list[str]] = {}
    for sentence in _SENTENCE.split(answer_text):
        claim, markers = _sentence_claim(sentence)
        if not claim:
            continue
        for marker in markers:
            claims.setdefault(marker, []).append(claim)
    return claims


def prefetch_finished(
    verification: VerificationSession, unfinished: str, sources: Sequence[Chunk]
) -> str:
    """Hand every sentence `unfinished` completes to the embedder; return the rest.

    Called between tokens, so it must not wait: `prefetch` only starts the calls.
    A marker outside the sources is skipped here exactly as `extract_citations`
    drops it — there is no chunk to embed.

    The split is the same `_SENTENCE` the final parse uses, applied to a suffix of
    the text rather than all of it, so a boundary can occasionally fall differently
    (a whitespace run cut across two tokens). That costs a cache miss in
    `VerificationSession`, which embeds the final claim at the end instead.
    """
    *finished, rest = _SENTENCE.split(unfinished)
    for sentence in finished:
        claim, markers = _sentence_claim(sentence)
        chunk_texts = [sources[m - 1].text for m in sorted(markers) if 1 <= m <= len(sources)]
        if claim and chunk_texts:
            verification.prefetch([claim, *chunk_texts])
    return rest


async def scores_as_they_land(
    verification: VerificationSession,
    citations: Sequence[Citation],
    claims: dict[int, list[str]],
    sources: Sequence[Chunk],
) -> AsyncIterator[Citation]:
    """Each citation, scored, as soon as its own vectors are back.

    One task per citation rather than one `gather`, so a citation whose sentence was
    prefetched early is not held back by the last sentence's embedding call. The
    tasks are cancelled if the consumer stops reading (Stop, or a disconnect that
    closes the generator); `ascore` never raises, so nothing else can end them.
    Wrap it in `aclosing` so an early exit cancels them now, not at collection.
    """
    tasks = [
        asyncio.create_task(
            verification.ascore(
                citation, claims.get(citation.index, []), [sources[citation.index - 1].text]
            )
        )
        for citation in citations
    ]
    try:
        for next_done in asyncio.as_completed(tasks):
            yield await next_done
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _sentence_claim(sentence: str) -> tuple[str, set[int]]:
    """The claim a sentence makes and the markers it cites; ("", ...) if it asserts
    nothing citable — no marker, or a marker on a line of its own."""
    markers = {
        int(number)
        for match in _MARKER.finditer(sentence)
        for number in match.group(1).split(",")
    }
    if not markers:
        return "", markers
    return _clean_claim(sentence), markers


def _clean_claim(sentence: str) -> str:
    """A sentence with its markers removed and the gaps they left closed up."""
    without_markers = _MARKER.sub("", sentence)
    return _RUN_OF_SPACES.sub(" ", _ORPHANED_SPACE.sub("", without_markers)).strip()
