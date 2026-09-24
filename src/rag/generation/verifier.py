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

Two entry points. `averify` scores a finished answer in one batch — what a caller
holding a whole `CitedAnswer` wants. `session()` is the streaming path: the
embeddings are started while the answer is still being written, one sentence at a
time, so by the last token most of them are already back. On a local embedding
model the batch `averify` makes is seconds of dead air after the text is complete;
spread across the stream it hides behind generation, which is slower anyway.

Only claims are embedded when retrieval returned the chunks' stored vectors
(`ScoredChunk.dense_vector`, D46): the chunk side of every comparison is already in
Qdrant, computed from the same text by the same model. Chunks are hundreds of tokens
and claims one sentence, so that is most of the tokens — and, with a hosted
embedder, most of the payload of every request made while the answer streams.
"""

import asyncio
import math
from collections.abc import Mapping, Sequence

import structlog

from rag.retrieval.embeddings import EmbeddingService
from rag.schemas import Citation, CitedAnswer, ScoredChunk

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


def known_vectors(chunks: Sequence[ScoredChunk], dimension: int) -> dict[str, list[float]]:
    """Chunk text -> its stored dense vector, for the chunks that came with one.

    A vector of another width is left out rather than trusted: it would mean the
    collection and the verifier's embedder disagree (a hand-edited `dimensions`), and
    `cosine_similarity` would refuse the pair anyway. Leaving it out costs one
    embedding call, which is exactly what the chunk cost before D46.
    """
    return {
        scored.chunk.text: scored.dense_vector
        for scored in chunks
        if scored.dense_vector is not None and len(scored.dense_vector) == dimension
    }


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

    def session(self, context: Sequence[ScoredChunk] = ()) -> "VerificationSession":
        """A fresh embedding cache for one streamed answer. Close it with `aclose`.

        `context` seeds it with the stored vectors of the chunks the answer may cite,
        so only claims are embedded.
        """
        session = VerificationSession(
            self._embedding_service, self._embedding_dimension, self._threshold
        )
        session.seed(known_vectors(context, self._embedding_dimension))
        return session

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
        known = known_vectors(answer.chunks_used, self._embedding_dimension)
        try:
            scores = await self._score(answer.citations, by_point_id, known)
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
        self,
        citations: Sequence[Citation],
        by_point_id: dict,
        known: Mapping[str, list[float]] | None = None,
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
                # The citation names a chunk that is not in the context. The model
                # invented the marker, which is precisely what 0.0 should mean.
                scores.append(0.0)
                continue
            claim_vector = vectors[claim_slot]
            scores.append(
                max(cosine_similarity(claim_vector, vectors[s]) for s in slots)
            )
        return scores


class VerificationSession:
    """Embeddings started early, scores read late — one answer's worth.

    `prefetch` is fire-and-forget: it starts one batch embedding call for whatever
    texts have not been asked for yet and returns at once, so the generator that
    calls it between tokens never waits. `ascore` then awaits only the vectors it
    needs, starting any still missing (the last sentence of an answer has no
    boundary after it, so it is always one of those).

    Keyed by text, not by position: the claim a sentence produced mid-stream and the
    claim the final parse produces are the same string in practice, and when they
    are not — a sentence boundary the stream split differently — the cost is one
    more embedding call at the end, never a wrong score.
    """

    def __init__(
        self,
        embedding_service: EmbeddingService,
        embedding_dimension: int,
        similarity_threshold: float,
    ) -> None:
        self._embedding_service = embedding_service
        self._embedding_dimension = embedding_dimension
        self._threshold = similarity_threshold
        # text -> (the batch call embedding it, its position in that batch)
        self._slots: dict[str, tuple[asyncio.Task[list[list[float]]], int]] = {}
        self._tasks: list[asyncio.Task[list[list[float]]]] = []
        # Vectors already in hand — the chunks' stored ones — never sent to the embedder.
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
        """`citation` with `confidence` and `verified` filled in. Never raises.

        `claims` is every sentence that used the marker, scored one by one and
        averaged, rather than their concatenation embedded once: each sentence is
        what was prefetched while it streamed, and embedding the join would undo the
        head start for every marker cited twice. Each sentence takes the best of the
        chunks it names, for the reason `_score` gives.
        """
        if not claims or not chunk_texts:
            # Nothing cited that the context holds: the model invented the marker.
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
            # Same rule as `averify`: losing the score costs a checkmark, not the answer.
            log.warning("citation_verify.failed", error_type=type(exc).__name__)
            return citation
        # Clamped: a cosine can dip below zero, and `chat_citations.confidence` is a
        # ratio the database refuses outside [0, 1].
        score = min(1.0, max(0.0, sum(per_claim) / len(per_claim)))
        return citation.model_copy(
            update={"confidence": round(score, 4), "verified": score >= self._threshold}
        )

    async def aclose(self) -> None:
        """Cancel whatever is still in flight and collect every outcome.

        Collected so an embedding call that failed with no scorer left to await it
        does not surface later as "Task exception was never retrieved".
        """
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _vector(self, text: str) -> list[float]:
        if text in self._known:
            return self._known[text]
        task, position = self._slots[text]
        # Shielded: several scorers share one batch, and cancelling the one awaiting
        # it must not cancel the call the others are waiting on too.
        return (await asyncio.shield(task))[position]
