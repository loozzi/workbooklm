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
    _otlp_endpoint,
    add_trace_context,
    configure_tracing,
    operation_span,
)
from config import AuthSettings, Settings, TracingSettings


@pytest.fixture(autouse=True)
def _unconfigured():
    """Tracing is a process-wide global; a test that flips it must put it back."""
    tracing_module._configured = False
    yield
    tracing_module._configured = False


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


def test_the_process_role_becomes_the_project_so_two_processes_stay_apart(phoenix):
    configure_tracing(settings(enabled=True, project_name="wb"), service="worker")
    assert phoenix[0]["project_name"] == "wb-worker"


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
