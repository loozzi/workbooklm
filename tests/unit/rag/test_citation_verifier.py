# /tests/unit/rag/test_citation_verifier.py
"""Does the chunk a claim cites actually say it? (D6)

The embedding service is faked with a deterministic toy embedder, so a similarity is
something the test can predict rather than something it has to trust. What is under
test is the wiring — which text is embedded, how many calls that takes, and what
happens when the provider is down — not whether cosine similarity works.
"""

import uuid

import pytest

from rag.generation.verifier import CitationVerifier, cosine_similarity
from rag.schemas import Chunk, Citation, ScoredChunk

SOURCE = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
DIMENSION = 3


class FakeEmbeddings:
    """Maps a text to a fixed vector by lookup, defaulting to an orthogonal one."""

    def __init__(self, vectors: dict[str, list[float]], error: Exception | None = None):
        self._vectors = vectors
        self._error = error
        self.batches: list[list[str]] = []

    async def abatch_embed(self, texts, dimension):
        if self._error is not None:
            raise self._error
        self.batches.append(list(texts))
        return [self._vectors.get(text, [0.0, 0.0, 1.0]) for text in texts]


def scored(text: str, index: int = 0, vector: list[float] | None = None) -> ScoredChunk:
    return ScoredChunk(
        chunk=Chunk(
            source_id=SOURCE,
            source_type="text",
            chunk_index=index,
            text=text,
            section_path=[],
        ),
        score=1.0,
        source="rrf",
        dense_vector=vector,
    )


def verifier(embeddings, threshold: float = 0.75) -> CitationVerifier:
    return CitationVerifier(embeddings, DIMENSION, similarity_threshold=threshold)


# ── the maths, so the wiring tests can rely on it ────────────────────────────


def test_cosine_of_identical_vectors_is_one():
    assert cosine_similarity([1.0, 2.0, 3.0], [1.0, 2.0, 3.0]) == pytest.approx(1.0)


def test_cosine_of_orthogonal_vectors_is_zero():
    assert cosine_similarity([1.0, 0.0, 0.0], [0.0, 1.0, 0.0]) == 0.0


def test_a_zero_vector_scores_zero_rather_than_dividing_by_zero():
    assert cosine_similarity([0.0, 0.0, 0.0], [1.0, 2.0, 3.0]) == 0.0


# ── verification ─────────────────────────────────────────────────────────────


def a_citation(claim: str = "A. B.") -> Citation:
    return Citation(index=1, claim=claim, source_chunk_ids=[uuid.uuid4()], source_ids=[SOURCE])


async def test_a_session_averages_the_sentences_that_share_a_marker():
    """Each sentence is what was prefetched while it streamed, so each is scored on
    its own; the join would be a fresh embedding call for every multi-use marker."""
    embeddings = FakeEmbeddings(
        {"A.": [1.0, 0.0, 0.0], "B.": [0.0, 1.0, 0.0], "chunk": [1.0, 0.0, 0.0]}
    )
    session = verifier(embeddings).session()

    scored_citation = await session.ascore(a_citation(), ["A.", "B."], ["chunk"])
    await session.aclose()

    assert scored_citation.confidence == pytest.approx(0.5)
    assert scored_citation.verified is False


async def test_a_session_embeds_a_prefetched_text_only_once():
    embeddings = FakeEmbeddings({})
    session = verifier(embeddings).session()

    session.prefetch(["A.", "chunk"])
    await session.ascore(a_citation("A."), ["A."], ["chunk"])
    await session.aclose()

    assert embeddings.batches == [["A.", "chunk"]]


async def test_a_negative_similarity_is_clamped_to_the_ratio_the_table_accepts():
    embeddings = FakeEmbeddings({"A.": [1.0, 0.0, 0.0], "chunk": [-1.0, 0.0, 0.0]})
    session = verifier(embeddings).session()

    scored_citation = await session.ascore(a_citation("A."), ["A."], ["chunk"])
    await session.aclose()

    assert scored_citation.confidence == 0.0


async def test_a_session_whose_provider_is_down_leaves_the_citation_as_it_was():
    embeddings = FakeEmbeddings({}, error=RuntimeError("embeddings are down"))
    session = verifier(embeddings).session()
    original = a_citation("A.")

    result = await session.ascore(original, ["A."], ["chunk"])
    await session.aclose()

    assert result == original


# ── stored chunk vectors (D46) ───────────────────────────────────────────────


async def test_a_seeded_session_embeds_only_the_claims():
    embeddings = FakeEmbeddings({"A.": [1.0, 0.0, 0.0]})
    session = verifier(embeddings).session([scored("chunk", vector=[1.0, 0.0, 0.0])])

    session.prefetch(["A.", "chunk"])
    result = await session.ascore(a_citation("A."), ["A."], ["chunk"])
    await session.aclose()

    assert embeddings.batches == [["A."]]
    assert result.confidence == pytest.approx(1.0)


async def test_a_stored_vector_of_another_width_is_embedded_instead():
    """A collection and an embedder that disagree on width: trust neither, embed."""
    embeddings = FakeEmbeddings({"A.": [1.0, 0.0, 0.0], "chunk": [1.0, 0.0, 0.0]})
    session = verifier(embeddings).session([scored("chunk", vector=[1.0, 0.0])])

    result = await session.ascore(a_citation("A."), ["A."], ["chunk"])
    await session.aclose()

    assert embeddings.batches == [["A.", "chunk"]]
    assert result.verified is True
