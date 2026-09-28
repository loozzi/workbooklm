# /src/rag/generation/verifier.py

import asyncio
import math
from collections.abc import AsyncIterator, Sequence

import structlog

from rag.generation.citations import SENTENCE_BREAK, sentence_claim
from rag.retrieval.embeddings import EmbeddingService
from rag.schemas import Citation, ScoredChunk

log = structlog.get_logger(__name__)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine of the angle between two vectors, 0.0 when either has no magnitude."""
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


class CitationVerifier:
    """Scores each citation against the text it points at. Never raises."""

    def __init__(
        self,
        embedding_service: EmbeddingService,
        embedding_dimension: int,
        similarity_threshold: float = 0.75,
    ) -> None:
        self._embedding_service = embedding_service
        self._embedding_dimension = embedding_dimension
        self._threshold = similarity_threshold

    def session(self, context: Sequence[ScoredChunk] = ()) -> "VerificationSession":
        """A fresh embedding cache for one streamed answer. Close it with `aclose`."""
        return VerificationSession(
            self._embedding_service, self._embedding_dimension, self._threshold, context
        )


class VerificationSession:
    """Embeddings started early, scores read late — one answer's worth."""

    def __init__(
        self,
        embedding_service: EmbeddingService,
        embedding_dimension: int,
        similarity_threshold: float,
        context: Sequence[ScoredChunk] = (),
    ) -> None:
        self._embedding_service = embedding_service
        self._embedding_dimension = embedding_dimension
        self._threshold = similarity_threshold
        self._sources = [scored.chunk for scored in context]
        self._slots: dict[str, tuple[asyncio.Task[list[list[float]]], int]] = {}
        self._tasks: list[asyncio.Task[list[list[float]]]] = []
        # Chunks read back from Qdrant carry their vector: no embedding call for them (D46).
        self._known: dict[str, list[float]] = {
            scored.chunk.text: scored.dense_vector
            for scored in context
            if scored.dense_vector is not None
            and len(scored.dense_vector) == embedding_dimension
        }

    def prefetch_sentences(self, unfinished: str) -> str:
        """Start embedding every sentence `unfinished` completes; return the rest."""
        *finished, rest = SENTENCE_BREAK.split(unfinished)
        for sentence in finished:
            claim, markers = sentence_claim(sentence)
            chunk_texts = [self._source_text(m) for m in sorted(markers)]
            chunk_texts = [text for text in chunk_texts if text is not None]
            if claim and chunk_texts:
                self.prefetch([claim, *chunk_texts])
        return rest

    async def scores(
        self, citations: Sequence[Citation], claims: dict[int, list[str]]
    ) -> AsyncIterator[Citation]:
        """Each citation, scored, as soon as its own vectors are back."""
        tasks = [
            asyncio.create_task(
                self.ascore(
                    citation,
                    claims.get(citation.index, []),
                    [self._source_text(citation.index) or ""],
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

    def _source_text(self, marker: int) -> str | None:
        return self._sources[marker - 1].text if 1 <= marker <= len(self._sources) else None

    def prefetch(self, texts: Sequence[str]) -> None:
        """Start embedding every text not already started, in one call."""
        fresh = list(
            dict.fromkeys(
                text
                for text in texts
                if text and text not in self._slots and text not in self._known
            )
        )
        if not fresh:
            return
        task = asyncio.create_task(
            self._embedding_service.abatch_embed(fresh, dimension=self._embedding_dimension)
        )
        self._tasks.append(task)
        for position, text in enumerate(fresh):
            self._slots[text] = (task, position)

    async def ascore(
        self, citation: Citation, claims: Sequence[str], chunk_texts: Sequence[str]
    ) -> Citation:
        """`citation` with `confidence` and `verified` filled in. Never raises."""
        if not claims or not chunk_texts:
            return citation.model_copy(update={"confidence": 0.0, "verified": False})
        self.prefetch([*claims, *chunk_texts])
        try:
            chunk_vectors = [await self._vector(text) for text in chunk_texts]
            claim_vectors = [await self._vector(claim) for claim in claims]
            per_claim = [
                max(cosine_similarity(claim_vector, v) for v in chunk_vectors)
                for claim_vector in claim_vectors
            ]
        except Exception as exc:
            log.warning("citation_verify.failed", error_type=type(exc).__name__)
            return citation
        score = min(1.0, max(0.0, sum(per_claim) / len(per_claim)))
        return citation.model_copy(
            update={"confidence": round(score, 4), "verified": score >= self._threshold}
        )

    async def aclose(self) -> None:
        """Cancel whatever is still in flight and collect every outcome."""
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _vector(self, text: str) -> list[float]:
        if text in self._known:
            return self._known[text]
        task, position = self._slots[text]
        return (await asyncio.shield(task))[position]
