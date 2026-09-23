# /tests/unit/services/test_rag_answer_engine.py
"""The wiring between retrieval and generation, and the wire events it produces.

Everything the engine coordinates is real — the retrieval pipeline, the generation
service, the marker parser, the config mapping. Faked are only the three things that
would otherwise reach the network: the chat model, the embedder and Qdrant.

What these tests are for is the seam, not the engine's parts: that one `LLMClient`
carries the notebook id into every call an answer makes, that a `rag/` event becomes
the payload architecture.md §7.2 documents, and that the retrieval snapshot reaches
the producer without being published to every reader.
"""

import asyncio
import uuid

import pytest
from langchain_core.messages import AIMessageChunk

from config import AuthSettings, InferenceSettings, LLMSettings, Settings
from rag.schemas import ChatTurn, Chunk, ScoredChunk
from services.chat_answers import AnswerRun
from services.rag_answers import RagAnswerEngine, generation_config, retrieval_config

NOTEBOOK = uuid.UUID("11111111-1111-1111-1111-111111111111")
SOURCE = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")


class FakeChatModel:
    def __init__(self, answer: str) -> None:
        self._answer = answer
        self.prompts: list[list] = []

    async def astream(self, messages, **_):
        self.prompts.append(list(messages))
        yield AIMessageChunk(content=self._answer)
        yield AIMessageChunk(
            content="",
            usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        )


class FakeEmbeddings:
    async def abatch_embed(self, texts, dimension):
        return [[1.0] * dimension for _ in texts]


class FakeVectorStore:
    """Records what it was asked for and returns a fixed ranking."""

    def __init__(self, chunks: list[ScoredChunk]) -> None:
        self._chunks = chunks
        self.searches: list[dict] = []

    async def search(self, **kwargs):
        self.searches.append(kwargs)
        return list(self._chunks)


def scored(index: int) -> ScoredChunk:
    return ScoredChunk(
        chunk=Chunk(
            source_id=SOURCE,
            source_type="text",
            chunk_index=index,
            text=f"passage {index}",
            section_path=[],
        ),
        score=1.0 - index / 10,
        source="dense",
    )


def settings(**inference) -> Settings:
    """Sparse off so no BM25 model is downloaded; rewriting off so the fake chat
    model answers the question rather than a rewrite of it."""
    return Settings(
        _env_file=None,
        environment="test",
        auth=AuthSettings(enabled=True, provider="dev"),
        llm=LLMSettings(provider="openai", model="gpt-4o-mini", api_key="unused"),
        inference=InferenceSettings(
            sparse_enabled=False,
            fusion_strategy="none",
            rewrite_strategy="none",
            **inference,
        ),
    )


def engine(chat_model, store, config=None) -> RagAnswerEngine:
    return RagAnswerEngine(
        settings=config or settings(),
        chat_model=chat_model,
        embedding_service=FakeEmbeddings(),
        vector_store=store,
        sparse_encoder=None,
    )


async def collect(engine, question: str, **kwargs) -> list[tuple[str, dict]]:
    return [event async for event in engine.answer(question, notebook_id=NOTEBOOK, **kwargs)]


# ── the config mapping ───────────────────────────────────────────────────────


def test_inference_settings_map_onto_the_engine_configs_field_for_field():
    resolved = settings(dense_top_k=4, final_top_k=3, max_context_tokens=99, history_turns=2)

    assert retrieval_config(resolved).dense_top_k == 4
    assert retrieval_config(resolved).final_top_k == 3
    assert generation_config(resolved).max_context_tokens == 99
    assert generation_config(resolved).history_turns == 2


# ── the event sequence ───────────────────────────────────────────────────────


async def test_an_answer_is_retrieving_then_generating_then_citations():
    events = await collect(
        engine(FakeChatModel("Grounded [1]."), FakeVectorStore([scored(0)])), "why?"
    )
    names = [name for name, _ in events]

    assert names[0] == "status"
    assert events[0][1] == {"stage": "retrieving"}
    assert "token" in names
    # Citations go out pending the moment the text is done; `status: verifying` is the
    # producer's cue to persist, and each score follows as `citation_verified`.
    assert names[-3:] == ["citation", "status", "citation_verified"]
    assert events[-2][1] == {"stage": "verifying"}
    assert events[-3][1]["pending"] is True
    # The engine never ends a thread: done belongs to the producer, error to the runner.
    assert "done" not in names and "error" not in names


async def test_a_citation_payload_carries_the_documented_fields():
    events = await collect(
        engine(FakeChatModel("Grounded [1]."), FakeVectorStore([scored(0)])), "why?"
    )
    _, payload = events[-1]

    assert payload["index"] == 1
    assert payload["claim"] == "Grounded."
    assert payload["source_chunk_ids"] == [str(scored(0).chunk.point_id)]
    # Singular for the documented contract, plural because a claim can rest on
    # chunks from two documents and the table records one source per chunk.
    assert payload["source_id"] == str(SOURCE)
    assert payload["source_ids"] == [str(SOURCE)]
    assert payload["verified"] is True
    assert payload["pending"] is False
    # The pending copy and the scored one share one shape, so a client replaces by index.
    pending = next(data for name, data in events if name == "citation")
    assert set(pending) == set(payload)


async def test_a_notebook_with_nothing_indexed_abstains_without_calling_the_model():
    model = FakeChatModel("should never be sent")
    events = await collect(engine(model, FakeVectorStore([])), "why?")

    assert model.prompts == []
    assert [name for name, _ in events] == ["status", "status", "token"]


# ── what reaches retrieval ───────────────────────────────────────────────────


async def test_the_notebook_is_what_is_searched_and_a_source_subset_is_passed_through():
    store = FakeVectorStore([scored(0)])
    only = [SOURCE]
    await collect(engine(FakeChatModel("Grounded [1]."), store), "why?", source_ids=only)

    assert store.searches[0]["notebook_id"] == NOTEBOOK
    # Scoping happens inside Qdrant (D29), so it has to arrive as an argument.
    assert store.searches[0]["source_ids"] == only


async def test_no_sources_selected_returns_nothing_without_searching_at_all():
    store = FakeVectorStore([scored(0)])
    events = await collect(engine(FakeChatModel("x"), store), "why?", source_ids=[])

    assert store.searches == []
    assert [name for name, _ in events] == ["status", "status", "token"]


async def test_the_retrieved_chunks_snapshot_reaches_the_run_and_not_the_wire():
    run = AnswerRun()
    events = await collect(
        engine(FakeChatModel("Grounded [1]."), FakeVectorStore([scored(0), scored(1)])),
        "why?",
        run=run,
    )

    assert run.retrieved_chunks is not None
    assert [entry["chunk_index"] for entry in run.retrieved_chunks] == [0, 1]
    assert run.retrieved_chunks[0]["source_id"] == str(SOURCE)
    # The text is in Qdrant under exactly these ids; copying it into every
    # transcript row would multiply the table by the size of the corpus.
    assert "text" not in run.retrieved_chunks[0]
    assert all(name != "retrieved" for name, _ in events)


async def test_the_conversation_reaches_the_generation_prompt():
    model = FakeChatModel("Grounded [1].")
    await collect(
        engine(model, FakeVectorStore([scored(0)])),
        "and the second one?",
        history=[ChatTurn(role="user", content="what is RRF?")],
    )

    assert any("what is RRF?" in message.text for message in model.prompts[-1])


async def test_the_question_not_a_rewrite_is_what_generation_is_asked():
    """The rewrite is a device for finding chunks; the user asked the question."""
    model = FakeChatModel("Grounded [1].")
    await collect(engine(model, FakeVectorStore([scored(0)])), "why is it slow?")

    assert "why is it slow?" in model.prompts[-1][-1].text


async def test_a_missing_notebook_id_is_refused_rather_than_searched_for():
    answers = engine(FakeChatModel("x"), FakeVectorStore([])).answer("why?")
    with pytest.raises(ValueError, match="notebook_id"):
        await anext(answers)


# ── the retrieval span ───────────────────────────────────────────────────────


def test_the_retrieval_span_reports_the_count_that_explains_an_abstention():
    """Zero chunks is the single most common reason for a wrong-looking answer, and
    without this number it is indistinguishable from a model that declined."""
    from rag.schemas import RetrievalConfig, RetrievalResult, StageTimings
    from services.rag_answers import _retrieval_attributes

    empty = RetrievalResult(
        chunks=[],
        original_query="why?",
        standalone_query="why is it slow?",
        rewritten_query=["a", "b"],
        config=RetrievalConfig(),
        timings=StageTimings(search_ms=12.5),
        candidate_count=0,
    )
    attributes = _retrieval_attributes(empty)

    assert attributes["workbooklm.retrieval.chunk_count"] == 0
    assert attributes["workbooklm.retrieval.candidate_count"] == 0
    assert attributes["workbooklm.retrieval.standalone_query"] == "why is it slow?"
    assert attributes["workbooklm.retrieval.rewrite_count"] == 2
    assert attributes["workbooklm.retrieval.search_ms"] == 12.5
    # Nothing found means no documents to render, not a documents key full of None.
    assert not [key for key in attributes if key.startswith("retrieval.documents")]


def test_retrieved_chunks_are_reported_under_the_openinference_document_convention():
    """Flattened per-document keys are what make Phoenix render a ranked, scored
    list rather than one unreadable blob attribute."""
    from rag.schemas import RetrievalConfig, RetrievalResult, StageTimings
    from services.rag_answers import _retrieval_attributes

    found = RetrievalResult(
        chunks=[scored(0), scored(1)],
        original_query="why?",
        standalone_query="why?",
        rewritten_query=["why?"],
        config=RetrievalConfig(),
        timings=StageTimings(),
        candidate_count=7,
    )
    attributes = _retrieval_attributes(found)

    assert attributes["retrieval.documents.0.document.id"] == str(scored(0).chunk.point_id)
    assert attributes["retrieval.documents.0.document.content"] == "passage 0"
    assert attributes["retrieval.documents.1.document.score"] == scored(1).score
    # The gap between candidates and chunks is what rerank and final_top_k discarded.
    assert attributes["workbooklm.retrieval.candidate_count"] == 7
    assert attributes["workbooklm.retrieval.chunk_count"] == 2


async def test_every_model_call_is_recorded_into_the_run_s_usage():
    """The sink `build_producer` writes to `llm_calls` (§8.3). No history, so no
    condense call; rewrite is off by default — the query embedding, generation and
    the verifier's embedding are the three calls, in that order."""
    run = AnswerRun()
    await collect(
        engine(FakeChatModel("Grounded [1]."), FakeVectorStore([scored(0)])), "why?", run=run
    )

    recorded = [(u.operation, u.notebook_id, u.output_tokens) for u in run.usage.records]
    assert recorded == [
        ("embed_query", NOTEBOOK, 0),
        ("generate", NOTEBOOK, 5),
        ("embed_verify", NOTEBOOK, 0),
    ]


async def test_embedding_calls_are_recorded_under_the_configured_embedder():
    """Provider and model come from `settings.embedding`, not from the chat model —
    the ledger must not price an embedding at the chat model's rate."""
    run = AnswerRun()
    await collect(
        engine(FakeChatModel("Grounded [1]."), FakeVectorStore([scored(0)])), "why?", run=run
    )

    embedding = settings().embedding
    embeds = [u for u in run.usage.records if u.operation.startswith("embed_")]
    assert {(u.provider, u.model) for u in embeds} == {(embedding.provider, embedding.model)}
    assert all(u.input_tokens > 0 and u.status == "ok" for u in embeds)


async def test_concurrent_answers_never_share_an_embedding_sink():
    """The embedding service is shared across answers; the sink must not be."""
    shared = engine(FakeChatModel("Grounded [1]."), FakeVectorStore([scored(0)]))
    first, second = AnswerRun(), AnswerRun()

    await asyncio.gather(
        collect(shared, "why?", run=first), collect(shared, "how?", run=second)
    )

    for run in (first, second):
        assert [u.operation for u in run.usage.records].count("embed_query") == 1


# ── the latency budget ───────────────────────────────────────────────────────


class SlowChatModel(FakeChatModel):
    """A first token after 30 ms, the rest after another 30."""

    async def astream(self, messages, **_):
        self.prompts.append(list(messages))
        await asyncio.sleep(0.03)
        yield AIMessageChunk(content="Grounded ")
        await asyncio.sleep(0.03)
        yield AIMessageChunk(content="[1].")


async def test_retrieval_and_generation_stages_land_in_the_run_s_timings():
    run = AnswerRun()
    await collect(
        engine(SlowChatModel("unused"), FakeVectorStore([scored(0)])), "why?", run=run
    )

    timings = run.timings
    assert timings.retrieve_ms > 0
    assert timings.retrieve_ms >= timings.embed_ms + timings.search_ms
    assert timings.first_token_ms is not None and timings.first_token_ms >= 30
    assert timings.generate_ms >= 60
    # Verification is on by default and the answer cites [1], so there was a
    # verifying stage to time.
    assert timings.verify_ms > 0


async def test_an_abstention_has_a_first_token_and_no_verification():
    run = AnswerRun()
    await collect(engine(FakeChatModel("unused"), FakeVectorStore([])), "why?", run=run)

    assert run.timings.first_token_ms is not None
    assert run.timings.verify_ms == 0.0
