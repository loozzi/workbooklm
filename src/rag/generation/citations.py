# /src/rag/generation/citations.py

import asyncio
import re
from collections.abc import AsyncIterator, Sequence

import structlog

from rag.generation.verifier import VerificationSession
from rag.schemas import Chunk, Citation

log = structlog.get_logger(__name__)

_MARKER = re.compile(r"\[\s*(\d+(?:\s*,\s*\d+)*)\s*\]")

_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")

_ORPHANED_SPACE = re.compile(r"\s+(?=[.,;:!?)\]])")
_RUN_OF_SPACES = re.compile(r"[ \t]{2,}")


def extract_citations(
    answer_text: str,
    sources: Sequence[Chunk],
    claims: dict[int, list[str]] | None = None,
) -> list[Citation]:
    """One `Citation` per distinct `[n]` the answer used, in marker order."""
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
    """Hand every sentence `unfinished` completes to the embedder; return the rest."""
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
    """Each citation, scored, as soon as its own vectors are back."""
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
    """The claim a sentence makes and the markers it cites; ("", ...) if it cites none."""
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
