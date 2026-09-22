# /tests/unit/common/test_tracing.py
"""Turning tracing on, and what happens on every path where it cannot be.

Nothing here exports a span. `configure_tracing` is tested with `phoenix.otel` and
the instrumentor replaced, because what is under test is this module's decisions —
when it registers, what endpoint it derives, and that a broken collector costs the
operator their traces and nothing else — not whether OpenTelemetry works.
"""

import pytest
from opentelemetry import trace

import common.tracing as tracing_module
from common.tracing import (
    TracedEmbeddingService,
    TracedVectorStore,
    _otlp_endpoint,
    add_trace_context,
    configure_tracing,
    current_span,
    operation_span,
    trace_session,
)
from config import AuthSettings, Settings, TracingSettings


@pytest.fixture(autouse=True)
def _unconfigured():
    """Tracing is a process-wide global; a test that flips it must put it back."""
    tracing_module._configured = False
    tracing_module._service = None
    yield
    tracing_module._configured = False
    tracing_module._service = None


def settings(**tracing) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        auth=AuthSettings(enabled=True, provider="dev"),
        tracing=TracingSettings(**tracing),
    )


class FakeInstrumentor:
    instrumented: list[object] = []

    def instrument(self, tracer_provider=None, **_):
        FakeInstrumentor.instrumented.append(tracer_provider)


@pytest.fixture
def phoenix(monkeypatch):
    """Stands in for `phoenix.otel.register` and the LangChain instrumentor."""
    import openinference.instrumentation.langchain as langchain_module
    import phoenix.otel as otel_module

    calls: list[dict] = []
    FakeInstrumentor.instrumented = []

    def fake_register(**kwargs):
        calls.append(kwargs)
        return "provider-sentinel"

    monkeypatch.setattr(otel_module, "register", fake_register)
    monkeypatch.setattr(langchain_module, "LangChainInstrumentor", FakeInstrumentor)
    return calls


# ── the off switch ───────────────────────────────────────────────────────────


def test_tracing_is_off_by_default_and_registers_nothing(phoenix):
    assert configure_tracing(settings(), service="api") is False
    assert phoenix == []


def test_enabling_it_registers_once_however_often_it_is_called(phoenix):
    resolved = settings(enabled=True)

    assert configure_tracing(resolved, service="api") is True
    assert configure_tracing(resolved, service="api") is True

    # A uvicorn reload re-imports main and a test builds a second app; a second
    # provider would double every span.
    assert len(phoenix) == 1


# ── what reaches Phoenix ─────────────────────────────────────────────────────


def test_api_and_worker_share_one_project(phoenix):
    """An answer and the ingest behind its chunks are read side by side."""
    configure_tracing(settings(enabled=True, project_name="wb"), service="worker")
    assert phoenix[0]["project_name"] == "wb"


def test_a_separate_project_is_opt_in(phoenix):
    configure_tracing(
        settings(enabled=True, project_name="wb"), service="eval", separate_project=True
    )
    assert phoenix[0]["project_name"] == "wb-eval"


def test_the_endpoint_and_key_are_passed_never_read_from_the_environment(monkeypatch, phoenix):
    """Enforced constraint 2: `Settings` is the single reader of the environment.

    `phoenix.otel` would happily read PHOENIX_COLLECTOR_ENDPOINT itself, which would
    be a second configuration channel that `Settings` does not know about.
    """
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://not-this-one:6006")
    configure_tracing(
        settings(enabled=True, endpoint="http://phoenix:6006", api_key="k"), service="api"
    )

    assert phoenix[0]["endpoint"] == "http://phoenix:6006/v1/traces"
    assert phoenix[0]["api_key"] == "k"


def test_spans_are_batched_and_auto_instrumentation_stays_off(phoenix):
    configure_tracing(settings(enabled=True), service="api")

    # Batched so the exporter is never in the path of a token.
    assert phoenix[0]["batch"] is True
    # On, it would instrument the OpenAI SDK under LangChain too and every provider
    # call would arrive as two nested spans describing one request.
    assert phoenix[0]["auto_instrument"] is False


def test_the_instrumentor_is_given_the_registered_provider(phoenix):
    configure_tracing(settings(enabled=True), service="api")
    assert FakeInstrumentor.instrumented == ["provider-sentinel"]


# ── the endpoint an operator writes ──────────────────────────────────────────


def test_the_otlp_path_is_appended_to_the_url_an_operator_knows():
    """Phoenix answers its root with the web app, which does not accept POST — a
    bare base URL exports nothing and 405s on every batch."""
    assert _otlp_endpoint("http://localhost:6006") == "http://localhost:6006/v1/traces"
    assert _otlp_endpoint("http://localhost:6006/") == "http://localhost:6006/v1/traces"


def test_an_endpoint_that_already_names_the_path_is_left_alone():
    explicit = "https://app.phoenix.arize.com/v1/traces"
    assert _otlp_endpoint(explicit) == explicit


# ── failure is never the caller's problem ────────────────────────────────────


def test_a_collector_that_cannot_be_registered_costs_traces_and_nothing_else(monkeypatch):
    import phoenix.otel as otel_module

    def explode(**_):
        raise RuntimeError("collector refused the connection")

    monkeypatch.setattr(otel_module, "register", explode)

    assert configure_tracing(settings(enabled=True), service="api") is False
    # Not configured, so a later call may still try again.
    assert tracing_module._configured is False


# ── log correlation ──────────────────────────────────────────────────────────


def test_a_line_outside_any_span_gains_no_keys():
    """A key that is never set is worse than no key: it reads as a missing value."""
    assert add_trace_context(None, "info", {"event": "x"}) == {"event": "x"}


def test_a_line_inside_a_span_carries_the_ids_as_hex():
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider()
    with provider.get_tracer("t").start_as_current_span("unit") as span:
        stamped = add_trace_context(None, "info", {"event": "x"})
        context = span.get_span_context()

    # Hex and zero-padded to the widths OpenTelemetry defines — the form Phoenix
    # displays and searches by.
    assert stamped["trace_id"] == f"{context.trace_id:032x}"
    assert stamped["span_id"] == f"{context.span_id:016x}"
    assert len(stamped["trace_id"]) == 32
    assert len(stamped["span_id"]) == 16


# ── the span helper ──────────────────────────────────────────────────────────


def test_operation_span_works_with_tracing_off():
    """No provider means a no-op tracer, so the call site needs no `if enabled`."""
    with operation_span("chat.answer", **{"workbooklm.thread_id": "t"}):
        pass


async def test_operation_span_also_works_as_an_async_context_manager():
    """The units of work it wraps are async blocks that enter an async context
    manager on the same line, and Python will not mix the two protocols."""
    async with operation_span("ingest.source", **{"workbooklm.source_id": "s"}):
        assert True


def test_a_none_attribute_is_dropped_rather_than_exported_as_the_string_none():
    span = operation_span("x", present="yes", absent=None)
    assert span._attributes["present"] == "yes"
    assert "absent" not in span._attributes


def test_the_span_is_marked_a_chain_so_phoenix_treats_it_as_a_trace_root():
    span = operation_span("chat.answer")
    assert span._attributes["openinference.span.kind"] == "CHAIN"


def test_the_span_is_current_inside_the_block_and_gone_after(monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider

    monkeypatch.setattr(trace, "get_tracer", lambda _name: TracerProvider().get_tracer("t"))
    with operation_span("chat.answer"):
        assert trace.get_current_span().get_span_context().is_valid
    assert not trace.get_current_span().get_span_context().is_valid


# ── one trace per unit of work: the root's input/output and the wrapped calls ──


@pytest.fixture
def spans(monkeypatch):
    """Finished spans, recorded in memory by a real SDK provider."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", lambda _name: provider.get_tracer("t"))
    return exporter


def by_name(exporter) -> dict:
    return {span.name: span for span in exporter.get_finished_spans()}


def test_a_captured_root_is_annotated_even_after_a_child_became_current(spans):
    """The output is known at the end, when a child span may be the current one."""
    with operation_span("chat.answer"):
        root = current_span()
        root.set(**{"input.value": "why?", "absent": None})
        with operation_span("retrieve"):
            root.set(**{"output.value": "because"})

    finished = by_name(spans)
    assert finished["chat.answer"].attributes["input.value"] == "why?"
    assert finished["chat.answer"].attributes["output.value"] == "because"
    assert "absent" not in finished["chat.answer"].attributes
    assert "output.value" not in finished["retrieve"].attributes


class FakeEmbeddings:
    def __init__(self) -> None:
        self.synced = False

    async def aembed(self, text, dimension):
        return [0.0] * dimension

    async def abatch_embed(self, texts, dimension):
        return [[0.0] * dimension for _ in texts]

    def embed(self, text, dimension):
        self.synced = True
        return [0.0] * dimension


async def test_embedding_calls_become_child_embedding_spans(spans):
    embedder = TracedEmbeddingService(FakeEmbeddings(), model_name="bge-m3")

    with operation_span("chat.answer"):
        assert await embedder.aembed("q", dimension=2) == [0.0, 0.0]
        assert len(await embedder.abatch_embed(["a", "b"], dimension=2)) == 2

    finished = by_name(spans)
    root = finished["chat.answer"]
    for name in ("embed", "embed.batch"):
        span = finished[name]
        assert span.parent.span_id == root.context.span_id
        assert span.attributes["openinference.span.kind"] == "EMBEDDING"
        assert span.attributes["embedding.model_name"] == "bge-m3"
    assert finished["embed"].attributes["embedding.embeddings.0.embedding.text"] == "q"
    assert finished["embed.batch"].attributes["workbooklm.embedding.text_count"] == 2


async def test_an_ingest_sized_batch_is_counted_not_exported(spans):
    embedder = TracedEmbeddingService(FakeEmbeddings(), model_name="m")

    await embedder.abatch_embed([f"chunk {i}" for i in range(50)], dimension=2)

    attributes = by_name(spans)["embed.batch"].attributes
    assert attributes["workbooklm.embedding.text_count"] == 50
    assert not any(key.endswith("embedding.text") for key in attributes)


def test_untraced_methods_pass_straight_through():
    inner = FakeEmbeddings()
    TracedEmbeddingService(inner, model_name="m").embed("x", 2)
    assert inner.synced


class FakeStore:
    def collection_name(self, notebook_id):
        return f"notebook_{notebook_id}__tag"

    async def search(self, notebook_id, **kwargs):
        return ["hit", "hit"]

    async def upsert_chunks(self, notebook_id, chunks, vectors, sparse_vectors=None):
        self.upserted = len(chunks)

    async def ping(self):
        return True


async def test_vector_store_calls_become_spans_and_the_rest_passes_through(spans):
    inner = FakeStore()
    store = TracedVectorStore(inner)

    results = await store.search(notebook_id="n", query_vector=[1.0], limit=5)
    await store.upsert_chunks(notebook_id="n", chunks=[1, 2, 3], vectors=[[0.0]] * 3)

    assert results == ["hit", "hit"]
    assert inner.upserted == 3
    assert await store.ping() is True
    finished = by_name(spans)
    search = finished["qdrant.search"].attributes
    assert search["workbooklm.qdrant.legs"] == "dense"
    assert search["workbooklm.qdrant.result_count"] == 2
    assert search["workbooklm.qdrant.collection"] == "notebook_n__tag"
    assert finished["qdrant.upsert"].attributes["workbooklm.qdrant.point_count"] == 3


def test_a_session_stamps_the_root_and_every_span_under_it(spans):
    """`session.id` is what Phoenix's Sessions view groups one chat's traces by."""
    with (
        trace_session("sess-1", "user-1"),
        operation_span("chat.answer"),
        operation_span("retrieve"),
    ):
        pass

    for span in spans.get_finished_spans():
        assert span.attributes["session.id"] == "sess-1"
        assert span.attributes["user.id"] == "user-1"


def test_no_session_means_no_session_attributes(spans):
    with trace_session(None), operation_span("ingest.source"):
        pass
    with operation_span("after"):
        pass

    for span in spans.get_finished_spans():
        assert "session.id" not in span.attributes
        assert "user.id" not in span.attributes
