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
from rag.schemas import Chunk, Citation, CitedAnswer, ScoredChunk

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


def answer(claim: str, chunks: list[ScoredChunk], chunk_ids=None) -> CitedAnswer:
    return CitedAnswer(
        answer_text=claim,
        citations=[
            Citation(
                index=1,
                claim=claim,
                source_chunk_ids=chunk_ids
                or [chunk.chunk.point_id for chunk in chunks],
                source_ids=[SOURCE],
            )
        ],
        chunks_used=chunks,
        model_name="gpt-4o-mini",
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


async def test_a_claim_its_chunk_supports_is_verified():
    chunk = scored("the system is event-driven")
    embeddings = FakeEmbeddings(
        {"It is event-driven.": [1.0, 0.0, 0.0], chunk.chunk.text: [1.0, 0.0, 0.0]}
    )
    result = await verifier(embeddings).averify(answer("It is event-driven.", [chunk]))

    assert result.citations[0].verified is True
    assert result.citations[0].confidence == pytest.approx(1.0)


async def test_a_claim_pointing_at_an_unrelated_chunk_is_kept_but_unverified():
    """Kept, not dropped (§6.3): a dimmed claim tells the user something."""
    chunk = scored("the invoice was paid in March")
    embeddings = FakeEmbeddings(
        {"It is event-driven.": [1.0, 0.0, 0.0], chunk.chunk.text: [0.0, 1.0, 0.0]}
    )
    result = await verifier(embeddings).averify(answer("It is event-driven.", [chunk]))

    assert len(result.citations) == 1
    assert result.citations[0].verified is False
    assert result.citations[0].confidence == 0.0


async def test_a_claim_on_two_chunks_takes_the_best_of_them_not_the_mean():
    """Either chunk saying it is enough; averaging would fail a sound citation."""
    strong, weak = scored("exactly this", 0), scored("something else", 1)
    embeddings = FakeEmbeddings(
        {
            "A claim.": [1.0, 0.0, 0.0],
            strong.chunk.text: [1.0, 0.0, 0.0],
            weak.chunk.text: [0.0, 1.0, 0.0],
        }
    )
    result = await verifier(embeddings).averify(answer("A claim.", [strong, weak]))

    assert result.citations[0].confidence == pytest.approx(1.0)


async def test_a_citation_naming_a_chunk_outside_the_context_scores_zero():
    """The model invented the marker, which is exactly what 0.0 should mean."""
    chunk = scored("something")
    embeddings = FakeEmbeddings({})
    result = await verifier(embeddings).averify(
        answer("A claim.", [chunk], chunk_ids=[uuid.uuid4()])
    )

    assert result.citations[0].confidence == 0.0
    assert result.citations[0].verified is False


async def test_the_threshold_is_what_decides_verified():
    chunk = scored("text")
    # cos(claim, chunk) = 0.6 by construction: a 3-4-0 vector against 1-0-0.
    embeddings = FakeEmbeddings({"A claim.": [3.0, 4.0, 0.0], chunk.chunk.text: [1.0, 0.0, 0.0]})

    lenient = await verifier(embeddings, threshold=0.5).averify(answer("A claim.", [chunk]))
    strict = await verifier(embeddings, threshold=0.9).averify(answer("A claim.", [chunk]))

    assert lenient.citations[0].verified is True
    assert strict.citations[0].verified is False
    assert strict.citations[0].confidence == pytest.approx(0.6)


async def test_every_claim_and_chunk_is_embedded_in_one_call():
    """A ten-citation answer is one round trip, not ten."""
    chunks = [scored(f"chunk {i}", i) for i in range(3)]
    embeddings = FakeEmbeddings({})
    cited = CitedAnswer(
        answer_text="x",
        citations=[
            Citation(
                index=i + 1,
                claim=f"claim {i}",
                source_chunk_ids=[chunk.chunk.point_id],
                source_ids=[SOURCE],
            )
            for i, chunk in enumerate(chunks)
        ],
        chunks_used=chunks,
        model_name="m",
    )
    await verifier(embeddings).averify(cited)

    assert len(embeddings.batches) == 1
    assert len(embeddings.batches[0]) == 6


async def test_a_repeated_text_is_embedded_once():
    chunk = scored("shared")
    embeddings = FakeEmbeddings({})
    cited = CitedAnswer(
        answer_text="x",
        citations=[
            Citation(
                index=i + 1,
                claim="the same claim",
                source_chunk_ids=[chunk.chunk.point_id],
                source_ids=[SOURCE],
            )
            for i in range(3)
        ],
        chunks_used=[chunk],
        model_name="m",
    )
    await verifier(embeddings).averify(cited)

    assert embeddings.batches[0] == ["the same claim", "shared"]


async def test_a_dead_embedding_provider_costs_a_checkmark_not_the_answer():
    chunk = scored("text")
    embeddings = FakeEmbeddings({}, error=RuntimeError("embeddings are down"))
    original = answer("A claim.", [chunk])

    result = await verifier(embeddings).averify(original)

    assert result.citations == original.citations
    assert result.answer_text == original.answer_text


async def test_verifying_returns_a_copy_so_what_was_streamed_stays_readable():
    chunk = scored("text")
    embeddings = FakeEmbeddings({"A claim.": [1.0, 0.0, 0.0], chunk.chunk.text: [1.0, 0.0, 0.0]})
    original = answer("A claim.", [chunk])

    result = await verifier(embeddings).averify(original)

    assert result is not original
    assert original.citations[0].verified is False


async def test_an_answer_with_no_citations_never_calls_the_provider():
    embeddings = FakeEmbeddings({})
    cited = CitedAnswer(answer_text="I do not know.", model_name="m")

    assert await verifier(embeddings).averify(cited) is cited
    assert embeddings.batches == []


# ── the streaming session ────────────────────────────────────────────────────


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


async def test_a_chunk_with_its_stored_vector_is_not_embedded_again():
    embeddings = FakeEmbeddings({"It is so.": [1.0, 0.0, 0.0]})
    chunk = scored("A long passage.", vector=[1.0, 0.0, 0.0])

    verified = await verifier(embeddings).averify(answer("It is so.", [chunk]))

    assert embeddings.batches == [["It is so."]]
    assert verified.citations[0].verified is True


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
