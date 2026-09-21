# /tests/unit/rag/test_generation_service.py
"""One provider call, streamed, with markers that come back as citations.

The model is faked at the `LLMClient` boundary rather than at the provider's: what
is under test is what `GenerationService` does with a stream of text, and the
wrapper's own behaviour has its own tests (test_llm_streaming.py). Everything else —
the prompts, the token budget, the marker parser — is real, because those are the
parts an answer's correctness rests on.
"""

import asyncio
import uuid

import pytest
from langchain_core.messages import AIMessageChunk

from rag.generation.prompts.qa_citation import NO_CONTEXT_ANSWER
from rag.generation.service import GenerationService
from rag.generation.verifier import CitationVerifier
from rag.schemas import (
    ChatTurn,
    Chunk,
    CitationEvent,
    CitationVerifiedEvent,
    GenerationConfig,
    ScoredChunk,
    StatusEvent,
    StatusStage,
    TokenEvent,
)

SOURCE_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
SOURCE_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")


class FakeLLM:
    """An `LLMClient` shape: records the messages, streams a scripted answer.

    Yields to the event loop between pieces, as a real network stream does — that
    is what gives the verifier's background embedding calls a chance to run while
    the answer is still being written. `log` records each piece as it goes out.
    """

    def __init__(self, answer: str, piece_size: int = 7, log: list | None = None) -> None:
        self._answer = answer
        self._piece_size = piece_size
        self.messages: list = []
        self.operations: list[str] = []
        self.log = log if log is not None else []

    async def astream(self, operation, messages, **_):
        self.operations.append(operation)
        self.messages = list(messages)
        for start in range(0, len(self._answer), self._piece_size):
            await asyncio.sleep(0)
            self.log.append(("token", self._answer[start : start + self._piece_size]))
            yield AIMessageChunk(content=self._answer[start : start + self._piece_size])
        # The usage-only final chunk every provider sends. It must not surface as an
        # empty token event, which is what the `if not text` guard in the service is for.
        yield AIMessageChunk(content="")


class FakeEmbeddings:
    """Every text on one axis, so every citation scores 1.0; logs each batch."""

    def __init__(self, log: list | None = None) -> None:
        self.batches: list[list[str]] = []
        self.log = log if log is not None else []

    async def abatch_embed(self, texts, dimension):
        self.batches.append(list(texts))
        self.log.append(("embed", list(texts)))
        return [[1.0, 0.0, 0.0] for _ in texts]


def verifier(embeddings: FakeEmbeddings | None = None) -> CitationVerifier:
    return CitationVerifier(embeddings or FakeEmbeddings(), embedding_dimension=3)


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


async def test_citations_go_out_pending_then_each_is_scored():
    llm = FakeLLM("Grounded [1]. Also [2].")
    events = await collect(
        GenerationService(llm, verifier()), "q", [chunk(0, "alpha"), chunk(1, "beta")]
    )
    tail = events[[isinstance(e, TokenEvent) for e in events].index(True) :]
    tail = [e for e in tail if not isinstance(e, TokenEvent)]

    # Both citations first, pending and unscored; then the promise that the text is
    # final; then the scores, in whatever order they land.
    assert [type(e) for e in tail] == [
        CitationEvent, CitationEvent, StatusEvent, CitationVerifiedEvent, CitationVerifiedEvent,
    ]
    assert all(e.pending and not e.citation.verified for e in tail[:2])
    assert tail[2].stage is StatusStage.VERIFYING
    assert sorted(e.citation.index for e in tail[3:]) == [1, 2]
    assert all(e.citation.verified for e in tail[3:])
    assert all(e.citation.confidence == pytest.approx(1.0) for e in tail[3:])


async def test_embedding_starts_while_the_answer_is_still_streaming():
    """The whole point of the streaming path: a finished sentence is sent to the
    embedder before the model has written the next one."""
    log: list = []
    llm = FakeLLM("First claim [1]. Then a long tail of text follows.", 5, log)
    await collect(GenerationService(llm, verifier(FakeEmbeddings(log))), "q", [chunk(0, "a")])

    first_embed = next(i for i, (kind, _) in enumerate(log) if kind == "embed")
    last_token = max(i for i, (kind, _) in enumerate(log) if kind == "token")
    assert first_embed < last_token
    assert log[first_embed][1] == ["First claim.", "a"]


async def test_a_sentence_prefetched_mid_stream_is_not_embedded_again():
    embeddings = FakeEmbeddings()
    llm = FakeLLM("First claim [1]. Second one here [1].")
    await collect(GenerationService(llm, verifier(embeddings)), "q", [chunk(0, "a")])

    embedded = [text for batch in embeddings.batches for text in batch]
    assert sorted(embedded) == sorted(["First claim.", "a", "Second one here."])


async def test_a_citation_whose_embedding_fails_ends_unverified_not_missing():
    class Down:
        async def abatch_embed(self, texts, dimension):
            raise ConnectionError("embedder down")

    events = await collect(
        GenerationService(FakeLLM("Grounded [1]."), verifier(Down())), "q", [chunk(0, "a")]
    )
    scored = [e for e in events if isinstance(e, CitationVerifiedEvent)]

    assert len(scored) == 1
    assert scored[0].citation.verified is False


async def test_without_a_verifier_nothing_is_dressed_up_as_checked():
    events = await collect(GenerationService(FakeLLM("Grounded [1].")), "q", [chunk(0, "a")])
    citation_events = [e for e in events if isinstance(e, CitationEvent)]

    # No verifier, no promise of a score: nothing pending, no verifying stage.
    assert [e.pending for e in citation_events] == [False]
    assert citation_events[0].citation.verified is False
    assert citation_events[0].citation.confidence == 0.0
    assert not any(isinstance(e, StatusEvent | CitationVerifiedEvent) for e in events[1:])


async def test_verification_can_be_switched_off_per_call():
    embeddings = FakeEmbeddings()
    service = GenerationService(FakeLLM("Grounded [1]."), verifier(embeddings))
    events = await collect(
        service, "q", [chunk(0, "a")], None, GenerationConfig(verify_citations=False)
    )
    assert embeddings.batches == []
    assert not any(isinstance(e, CitationVerifiedEvent) for e in events)


async def test_closing_the_stream_early_cancels_the_scoring():
    """Stop mid-verification: nothing may keep running after the consumer is gone."""
    started = asyncio.Event()

    class Hanging:
        async def abatch_embed(self, texts, dimension):
            started.set()
            await asyncio.Event().wait()

    # A finished first sentence, so its embedding call is already hanging by the
    # time the stream reaches `verifying`.
    llm = FakeLLM("Grounded [1]. And more.")
    stream = GenerationService(llm, verifier(Hanging())).astream_answer("q", [chunk(0, "a")])
    async for event in stream:
        if isinstance(event, StatusEvent) and event.stage is StatusStage.VERIFYING:
            break
    await asyncio.wait_for(started.wait(), timeout=1)
    await stream.aclose()

    pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert pending == []


# ── the non-streaming twin ───────────────────────────────────────────────────


async def test_agenerate_assembles_the_same_answer_the_stream_produced():
    service = GenerationService(FakeLLM("The answer [1]."), verifier())
    answer = await service.agenerate(
        "q", [chunk(0, "alpha"), chunk(1, "beta")], model_name="gpt-4o-mini"
    )

    assert answer.answer_text == "The answer [1]."
    assert [citation.index for citation in answer.citations] == [1]
    # The scored copy, not the pending one the stream sent first.
    assert answer.citations[0].verified is True
    assert answer.model_name == "gpt-4o-mini"
    assert answer.abstained is False
    # chunks_used is the context, not everything retrieved — it is what [n] indexes.
    assert len(answer.chunks_used) == 2


async def test_agenerate_says_so_when_it_abstained():
    answer = await GenerationService(FakeLLM("x")).agenerate("q", [])
    assert answer.abstained is True
    assert answer.answer_text == NO_CONTEXT_ANSWER
    assert answer.citations == []
