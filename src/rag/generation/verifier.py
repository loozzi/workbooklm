# /src/rag/generation/verifier.py

import asyncio
import math
from collections.abc import Mapping, Sequence

import structlog

from rag.retrieval.embeddings import EmbeddingService
from rag.schemas import Citation, CitedAnswer, ScoredChunk

log = structlog.get_logger(__name__)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine of the angle between two vectors, 0.0 when either has no magnitude."""
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


def known_vectors(chunks: Sequence[ScoredChunk], dimension: int) -> dict[str, list[float]]:
    """Chunk text -> its stored dense vector, for the chunks that came with one."""
    return {
        scored.chunk.text: scored.dense_vector
        for scored in chunks
        if scored.dense_vector is not None and len(scored.dense_vector) == dimension
    }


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
        session = VerificationSession(
            self._embedding_service, self._embedding_dimension, self._threshold
        )
        session.seed(known_vectors(context, self._embedding_dimension))
        return session

    async def averify(self, answer: CitedAnswer) -> CitedAnswer:
        """A copy of `answer` with `confidence` and `verified` filled in."""
        if not answer.citations:
            return answer

        by_point_id = {chunk.chunk.point_id: chunk.chunk for chunk in answer.chunks_used}
        known = known_vectors(answer.chunks_used, self._embedding_dimension)
        try:
            scores = await self._score(answer.citations, by_point_id, known)
        except Exception as exc:
            log.warning("citation_verify.failed", error_type=type(exc).__name__)
            return answer

        return answer.model_copy(
            update={
                "citations": [
                    citation.model_copy(
                        update={
                            "confidence": round(score, 4),
                            "verified": score >= self._threshold,
                        }
                    )
                    for citation, score in zip(answer.citations, scores, strict=True)
                ]
            }
        )

    async def _score(
        self,
        citations: Sequence[Citation],
        by_point_id: dict,
        known: Mapping[str, list[float]] | None = None,
    ) -> list[float]:
        """One similarity per citation: the best of the chunks it names."""
        wanted: dict[str, int] = {}
        texts: list[str] = []

        def slot(text: str) -> int:
            if text not in wanted:
                wanted[text] = len(texts)
                texts.append(text)
            return wanted[text]

        claim_slots = [slot(citation.claim) for citation in citations]
        chunk_slots: list[list[int]] = [
            [
                slot(chunk.text)
                for point_id in citation.source_chunk_ids
                if (chunk := by_point_id.get(point_id)) is not None
            ]
            for citation in citations
        ]

        known = known or {}
        missing = [text for text in texts if text not in known]
        embedded = (
            await self._embedding_service.abatch_embed(
                missing, dimension=self._embedding_dimension
            )
            if missing
            else []
        )
        fresh = dict(zip(missing, embedded, strict=True))
        vectors = [known[text] if text in known else fresh[text] for text in texts]

        scores: list[float] = []
        for claim_slot, slots in zip(claim_slots, chunk_slots, strict=True):
            if not slots:
                scores.append(0.0)
                continue
            claim_vector = vectors[claim_slot]
            scores.append(
                max(cosine_similarity(claim_vector, vectors[s]) for s in slots)
            )
        return scores


class VerificationSession:
    """Embeddings started early, scores read late — one answer's worth."""

    def __init__(
        self,
        embedding_service: EmbeddingService,
        embedding_dimension: int,
        similarity_threshold: float,
    ) -> None:
        self._embedding_service = embedding_service
        self._embedding_dimension = embedding_dimension
        self._threshold = similarity_threshold
        self._slots: dict[str, tuple[asyncio.Task[list[list[float]]], int]] = {}
        self._tasks: list[asyncio.Task[list[list[float]]]] = []
        self._known: dict[str, list[float]] = {}

    def seed(self, vectors: Mapping[str, list[float]]) -> None:
        """Vectors for texts that need no embedding call (see `known_vectors`)."""
        self._known.update(vectors)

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
