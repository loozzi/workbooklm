# /src/rag/generation/verifier.py
"""Does the chunk a claim cites actually say it? (architecture.md §5.3, D6)

The model is asked to cite, and it mostly does — but "mostly" is the problem: a
marker is a syntactic gesture, and nothing in the generation call forces `[2]` to
have anything to do with source 2. This is the cheap check that catches the obvious
case. Claim and cited chunk are embedded and compared by cosine similarity; below
the threshold the citation is kept with `verified=False` rather than dropped, because
a dimmed claim tells the user something and a deleted one tells them nothing (§6.3).

Embedding similarity rather than an NLI cross-encoder or LLM-as-judge (D6): ~50ms,
no extra provider call, and it catches a citation pointing at an unrelated passage.
What it does not catch is a claim that *contradicts* a topically identical chunk —
that needs entailment, which is the eval pipeline's judge, not the request path.
"""

import math
from collections.abc import Sequence

import structlog

from rag.retrieval.embeddings import EmbeddingService
from rag.schemas import Citation, CitedAnswer

log = structlog.get_logger(__name__)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine of the angle between two vectors, 0.0 when either has no magnitude.

    Written out rather than pulled from numpy: this is the only arithmetic in
    `rag/generation/`, and a dependency carried for one dot product is a dependency
    `eval/` and every CLI inherit too.
    """
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


class CitationVerifier:
    """Scores each citation against the text it points at. Never raises.

    Takes an `EmbeddingService` rather than building one, for the same reason every
    other `rag/` collaborator does: the entry point owns the provider client, and a
    test passes a fake that returns fixed vectors.
    """

    def __init__(
        self,
        embedding_service: EmbeddingService,
        embedding_dimension: int,
        similarity_threshold: float = 0.75,
    ) -> None:
        self._embedding_service = embedding_service
        self._embedding_dimension = embedding_dimension
        self._threshold = similarity_threshold

    async def averify(self, answer: CitedAnswer) -> CitedAnswer:
        """A copy of `answer` with `confidence` and `verified` filled in.

        A copy, not a mutation: the unverified answer is what was streamed to the
        user, and a verifier that edited it in place would make "what did we show?"
        unanswerable after the fact.

        One batch call for every claim and every cited chunk together, not one call
        per pair: a ten-citation answer is one round trip, and the same chunk cited
        twice is embedded once.
        """
        if not answer.citations:
            return answer

        by_point_id = {chunk.chunk.point_id: chunk.chunk for chunk in answer.chunks_used}
        try:
            scores = await self._score(answer.citations, by_point_id)
        except Exception as exc:
            # Verification is a quality signal, not the answer. Losing it costs the
            # UI a checkmark; raising here would lose text the user already read.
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
        self, citations: Sequence[Citation], by_point_id: dict
    ) -> list[float]:
        """One similarity per citation: the best of the chunks it names.

        The best rather than the mean: a claim resting on two chunks is supported if
        *either* says it, and averaging in a weakly related second chunk would fail a
        citation that is perfectly sound.
        """
        # Deduplicated and embedded in one call. The order of `texts` is what the
        # returned vectors are indexed by, so it is built once and read twice.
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

        vectors = await self._embedding_service.abatch_embed(
            texts, dimension=self._embedding_dimension
        )

        scores: list[float] = []
        for claim_slot, slots in zip(claim_slots, chunk_slots, strict=True):
            if not slots:
                # The citation names a chunk that is not in the context. The model
                # invented the marker, which is precisely what 0.0 should mean.
                scores.append(0.0)
                continue
            claim_vector = vectors[claim_slot]
            scores.append(
                max(cosine_similarity(claim_vector, vectors[s]) for s in slots)
            )
        return scores

