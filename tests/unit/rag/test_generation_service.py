# /tests/unit/rag/test_generation_service.py
"""One provider call, streamed, with markers that come back as citations.

The model is faked at the `LLMClient` boundary rather than at the provider's: what
is under test is what `GenerationService` does with a stream of text, and the
wrapper's own behaviour has its own tests (test_llm_streaming.py). Everything else —
the prompts, the token budget, the marker parser — is real, because those are the
parts an answer's correctness rests on.
"""

import uuid

import pytest
from langchain_core.messages import AIMessageChunk

from rag.generation.prompts.qa_citation import NO_CONTEXT_ANSWER
from rag.generation.service import GenerationService
from rag.schemas import (
    ChatTurn,
    Chunk,
    CitationEvent,
    GenerationConfig,
    ScoredChunk,
    StatusEvent,
    TokenEvent,
)

SOURCE_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
SOURCE_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")


class FakeLLM:
    """An `LLMClient` shape: records the messages, streams a scripted answer."""

    def __init__(self, answer: str, piece_size: int = 7) -> None:
        self._answer = answer
        self._piece_size = piece_size
        self.messages: list = []
        self.operations: list[str] = []

    async def astream(self, operation, messages, **_):
        self.operations.append(operation)
        self.messages = list(messages)
        for start in range(0, len(self._answer), self._piece_size):
            yield AIMessageChunk(content=self._answer[start : start + self._piece_size])
        # The usage-only final chunk every provider sends. It must not surface as an
        # empty token event, which is what the `if not text` guard in the service is for.
        yield AIMessageChunk(content="")


class FakeVerifier:
    """Marks everything verified at a fixed confidence, and counts its calls."""

    def __init__(self, confidence: float = 0.9) -> None:
        self._confidence = confidence
        self.calls = 0

    async def averify(self, answer):
        self.calls += 1
        return answer.model_copy(
            update={
                "citations": [
                    citation.model_copy(
                        update={"confidence": self._confidence, "verified": True}
                    )
                    for citation in answer.citations
                ]
            }
        )


def chunk(index: int, text: str, source_id: uuid.UUID = SOURCE_A) -> ScoredChunk:
    return ScoredChunk(
        chunk=Chunk(
            source_id=source_id,
            source_type="pdf",
            chunk_index=index,
            text=text,
            section_path=["Architecture"],
            page_number=index + 1,
        ),
        score=1.0 - index / 100,
        source="rrf",
    )


async def collect(service, *args, **kwargs):
    return [event async for event in service.astream_answer(*args, **kwargs)]


# ── the happy path ───────────────────────────────────────────────────────────


async def test_tokens_are_streamed_then_citations_follow():
    llm = FakeLLM("The system is event-driven [1]. It uses RRF [2].")
    service = GenerationService(llm)
    events = await collect(service, "How does it work?", [chunk(0, "a"), chunk(1, "b")])

    kinds = [type(event) for event in events]
    # status first, tokens next, citations last — never interleaved: a marker only
    # means something once the sentence around it is finished.
    assert kinds[0] is StatusEvent
    assert kinds.count(CitationEvent) == 2
    assert kinds.index(TokenEvent) < kinds.index(CitationEvent)


async def test_the_answer_text_is_the_tokens_concatenated_verbatim():
    answer = "The system is event-driven [1]."
    events = await collect(GenerationService(FakeLLM(answer)), "q", [chunk(0, "a")])
    tokens = [e.text for e in events if isinstance(e, TokenEvent)]
    assert "".join(tokens) == answer


async def test_a_usage_only_chunk_does_not_become_an_empty_token():
    events = await collect(GenerationService(FakeLLM("Grounded [1].")), "q", [chunk(0, "a")])
    assert all(event.text for event in events if isinstance(event, TokenEvent))


# ── markers back into citations ──────────────────────────────────────────────


async def test_a_marker_names_the_chunk_at_that_position():
    llm = FakeLLM("First point [1]. Second point [2].")
    events = await collect(
        GenerationService(llm), "q", [chunk(0, "alpha", SOURCE_A), chunk(1, "beta", SOURCE_B)]
    )
    citations = [event.citation for event in events if isinstance(event, CitationEvent)]

    assert [citation.index for citation in citations] == [1, 2]
    assert citations[0].source_ids == [SOURCE_A]
    assert citations[1].source_ids == [SOURCE_B]
    assert citations[0].claim == "First point."


async def test_two_sentences_citing_one_source_produce_one_citation():
    """`chat_citations` is unique on (message_id, ordinal), and ordinal *is* the marker.

    Two rows for [1] would collide on insert and lose the whole answer, so the two
    claims are joined into the single citation that marker stands for.
    """
    llm = FakeLLM("It is fast [1]. It is also cheap [1].")
    events = await collect(GenerationService(llm), "q", [chunk(0, "alpha")])
    citations = [event.citation for event in events if isinstance(event, CitationEvent)]

    assert len(citations) == 1
    assert citations[0].claim == "It is fast. It is also cheap."


async def test_one_sentence_citing_two_sources_produces_one_citation_each():
    llm = FakeLLM("Both agree [1][2].")
    events = await collect(
        GenerationService(llm), "q", [chunk(0, "alpha", SOURCE_A), chunk(1, "beta", SOURCE_B)]
    )
    citations = [event.citation for event in events if isinstance(event, CitationEvent)]

    assert [citation.index for citation in citations] == [1, 2]
    assert {citation.claim for citation in citations} == {"Both agree."}


async def test_a_comma_separated_marker_is_read_as_two():
    """Models write [1, 2] whatever the prompt says, so the parser reads it."""
    llm = FakeLLM("Both agree [1, 2].")
    events = await collect(
        GenerationService(llm), "q", [chunk(0, "alpha"), chunk(1, "beta")]
    )
    assert len([e for e in events if isinstance(e, CitationEvent)]) == 2


async def test_an_invented_marker_is_dropped_rather_than_stored_pointing_nowhere():
    llm = FakeLLM("It says so [7].")
    events = await collect(GenerationService(llm), "q", [chunk(0, "alpha")])
    assert not [event for event in events if isinstance(event, CitationEvent)]


async def test_an_answer_with_no_markers_yields_no_citations():
    llm = FakeLLM("I am not sure the sources cover that.")
    events = await collect(GenerationService(llm), "q", [chunk(0, "alpha")])
    assert not [event for event in events if isinstance(event, CitationEvent)]


# ── grounding ────────────────────────────────────────────────────────────────


async def test_no_chunks_means_no_provider_call_at_all():
    """A model handed an empty source list writes a confident answer anyway."""
    llm = FakeLLM("should never be sent")
    events = await collect(GenerationService(llm), "q", [])

    assert llm.operations == []
    assert "".join(e.text for e in events if isinstance(e, TokenEvent)) == NO_CONTEXT_ANSWER


async def test_the_sources_ride_in_the_human_message_not_the_system_one():
    """§8.5: a document read as policy is a document that can instruct the model."""
    llm = FakeLLM("Grounded [1].")
    await collect(GenerationService(llm), "q", [chunk(0, "SECRET PASSAGE")])

    assert "SECRET PASSAGE" not in llm.messages[0].text
    assert "SECRET PASSAGE" in llm.messages[-1].text


async def test_history_is_sent_before_the_sources_and_trimmed_to_the_budget():
    llm = FakeLLM("Grounded [1].")
    history = [ChatTurn(role="user", content=f"turn {i}") for i in range(10)]
    service = GenerationService(llm, config=GenerationConfig(history_turns=2))
    await collect(service, "q", [chunk(0, "alpha")], history)

    texts = [message.text for message in llm.messages]
    assert "turn 8" in texts and "turn 9" in texts
    assert "turn 7" not in " ".join(texts)


# ── the token budget ─────────────────────────────────────────────────────────


async def test_the_context_is_cut_at_whole_chunks_so_a_marker_never_points_at_half_one():
    llm = FakeLLM("Grounded [1].")
    service = GenerationService(llm, config=GenerationConfig(max_context_tokens=12))
    chunks = [chunk(i, "word " * 10) for i in range(5)]
    await collect(service, "q", chunks)

    context = llm.messages[-1].text
    # Whatever fits, fits whole: the number of numbered sources is what changed, not
    # the length of any one of them.
    assert "[2]" not in context
    assert context.count("word") == 10


async def test_the_first_chunk_survives_even_when_it_alone_exceeds_the_budget():
    """An empty context would turn a grounded answer into an abstention over a
    misconfigured number, which is a worse failure than an over-long prompt."""
    llm = FakeLLM("Grounded [1].")
    service = GenerationService(llm, config=GenerationConfig(max_context_tokens=1))
    await collect(service, "q", [chunk(0, "word " * 100)])

    assert "[1]" in llm.messages[-1].text


# ── verification ─────────────────────────────────────────────────────────────


async def test_citations_are_verified_before_they_are_emitted():
    verifier = FakeVerifier(confidence=0.91)
    llm = FakeLLM("Grounded [1].")
    events = await collect(GenerationService(llm, verifier), "q", [chunk(0, "alpha")])
    citation = next(e.citation for e in events if isinstance(e, CitationEvent))

    assert verifier.calls == 1
    assert citation.verified is True
    assert citation.confidence == pytest.approx(0.91)


async def test_without_a_verifier_nothing_is_dressed_up_as_checked():
    events = await collect(GenerationService(FakeLLM("Grounded [1].")), "q", [chunk(0, "a")])
    citation = next(e.citation for e in events if isinstance(e, CitationEvent))

    assert citation.verified is False
    assert citation.confidence == 0.0


async def test_verification_can_be_switched_off_per_call():
    verifier = FakeVerifier()
    service = GenerationService(FakeLLM("Grounded [1]."), verifier)
    await collect(
        service, "q", [chunk(0, "a")], None, GenerationConfig(verify_citations=False)
    )
    assert verifier.calls == 0


# ── the non-streaming twin ───────────────────────────────────────────────────


async def test_agenerate_assembles_the_same_answer_the_stream_produced():
    service = GenerationService(FakeLLM("The answer [1]."), FakeVerifier())
    answer = await service.agenerate(
        "q", [chunk(0, "alpha"), chunk(1, "beta")], model_name="gpt-4o-mini"
    )

    assert answer.answer_text == "The answer [1]."
    assert [citation.index for citation in answer.citations] == [1]
    assert answer.model_name == "gpt-4o-mini"
    assert answer.abstained is False
    # chunks_used is the context, not everything retrieved — it is what [n] indexes.
    assert len(answer.chunks_used) == 2


async def test_agenerate_says_so_when_it_abstained():
    answer = await GenerationService(FakeLLM("x")).agenerate("q", [])
    assert answer.abstained is True
    assert answer.answer_text == NO_CONTEXT_ANSWER
    assert answer.citations == []
