# /src/common/tracing.py
"""Process-wide tracing configuration — the only module that turns tracing on.

The twin of `common/logging.py`, and deliberately the same shape: nothing imports
this in order to *be traced*, `src/rag/` never imports it at all, and calling
`configure_tracing` is the entrypoint's job — the API's `create_app`, the worker's
startup hook, an eval run's `main()`.

**Why `rag/` needs no changes at all.** OpenInference instruments `langchain_core`
by installing a global callback handler, so every chat model call, every embedding
call and every chain step is traced wherever it happens. The engine does not import
an SDK, does not take a tracer argument, and does not know it is being observed —
which is exactly the property the dependency rule exists to protect. Tracing that
required a decorator inside `rag/` would make `eval/` and production diverge the
first time someone forgot one.

**Why the endpoint is passed, never read from the environment.** `phoenix.otel`
happily reads `PHOENIX_COLLECTOR_ENDPOINT` and `PHOENIX_API_KEY` itself, and using
that would be one line shorter and a direct breach of enforced constraint 2:
`Settings` is the single reader of the environment. Every value below therefore
arrives as an argument, and a deployment that sets only the Phoenix variables gets
tracing that is off — which is visible in the startup log, rather than a second
configuration channel nobody knows about.
"""

from types import TracebackType

import structlog
from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes
from opentelemetry import trace
from opentelemetry.util.types import AttributeValue

from config import Settings

log = structlog.get_logger(__name__)

# One tracer name for the spans this codebase opens itself, as opposed to the ones
# OpenInference opens around LangChain. It is what distinguishes "our" spans in a
# backend that groups by instrumentation scope.
_TRACER = "workbooklm"

# Module-level for the same reason `logging._configured` is: "has this process
# registered a tracer provider yet" is a property of the process. Two calls — a
# uvicorn reload re-importing main, a test building a second app — must not stack a
# second provider and double every span.
_configured = False


def configure_tracing(settings: Settings, service: str) -> bool:
    """Point this process's LangChain calls at Phoenix. Returns whether it is on.

    Never raises. Tracing is instrumentation: a collector that is down, a package
    that failed to import or a bad endpoint must cost the operator their traces and
    nothing else. The API that cannot start is the one that cannot tell anyone why.

    Args:
        settings (Settings): The process's settings; `settings.tracing` decides
            everything, and nothing here reads the environment.
        service (str): Which process this is — "api", "worker", "eval". It becomes
            the Phoenix project suffix, so the worker's ingest spans and the API's
            answer spans are two selectable projects rather than one interleaved
            stream from two machines.

    Returns:
        bool: True when spans will be exported from now on.
    """
    global _configured
    if not settings.tracing.enabled:
        return False
    if _configured:
        return True

    tracing = settings.tracing
    project_name = f"{tracing.project_name}-{service}"
    endpoint = _otlp_endpoint(tracing.endpoint)
    try:
        # Imported here rather than at module top so that the import cost — and any
        # breakage in a chain of a dozen OpenTelemetry packages — is paid only by a
        # process that actually asked for tracing.
        from openinference.instrumentation.langchain import LangChainInstrumentor
        from phoenix.otel import register

        provider = register(
            endpoint=endpoint,
            # Stated, not inferred. `register` tries to guess the protocol from the
            # port and gives up on 6006 with a UserWarning, then defaults to HTTP
            # anyway — so the guess is right and the warning is noise. Saying it
            # also documents which of the two ports the endpoint above is.
            protocol="http/protobuf",
            project_name=project_name,
            api_key=tracing.api_key,
            # Batched, so the exporter never sits in the path of a token: spans go
            # out on a background thread, and a collector that is slow or down
            # delays nothing the user is waiting for.
            batch=True,
            # `register` otherwise prints its own banner to stdout, which is the one
            # thing a JSON log stream cannot survive.
            verbose=False,
            # Explicitly off: it would instrument every library it can find,
            # including the OpenAI SDK underneath LangChain, and each provider call
            # would then arrive as two nested spans describing one request.
            auto_instrument=False,
        )
        LangChainInstrumentor().instrument(tracer_provider=provider, skip_dep_check=True)
    except Exception:
        log.warning(
            "tracing.unavailable",
            endpoint=endpoint,
            detail="continuing without traces",
            exc_info=True,
        )
        return False

    _configured = True
    log.info("tracing.enabled", endpoint=endpoint, project=project_name)
    return True


def add_trace_context(_logger: object, _name: str, event_dict: dict) -> dict:
    """structlog processor: stamp the active span's ids onto the log line.

    This is what makes the two halves one picture. A log line says *what happened*
    and carries `request_id`, `notebook_id`, `source_id`; a span says *how long it
    took* and what the prompt was. Without a shared id, an answer that was slow and
    an answer that was wrong are investigated in two windows that cannot be lined up.

    Added to the chain only when tracing is on (`common/logging.py`), so a process
    with no provider pays nothing and no line carries a field that is always absent.

    Hex, zero-padded to the widths OpenTelemetry defines, because that is the form
    Phoenix and every other backend display and search by — a decimal int here would
    have to be converted by hand at the moment it is least welcome.
    """
    context = trace.get_current_span().get_span_context()
    if context.is_valid:
        event_dict["trace_id"] = f"{context.trace_id:032x}"
        event_dict["span_id"] = f"{context.span_id:016x}"
    return event_dict


def _otlp_endpoint(base: str) -> str:
    """The OTLP/HTTP trace path under the Phoenix base URL.

    Configuration holds the URL an operator knows — the one they open in a browser,
    `http://localhost:6006` — because the self-hosted image serves the UI and the
    collector on one port, and asking someone to write the exporter's path into
    their .env is asking them to get a 405 the day they get it wrong. That is
    exactly the error a bare base URL produces: Phoenix answers the root with the
    web app, which does not accept POST.

    An endpoint that already names the path is passed through, so a hosted Phoenix
    or a separate OTLP collector can be configured exactly as its own docs state.
    """
    trimmed = base.rstrip("/")
    return trimmed if trimmed.endswith("/v1/traces") else f"{trimmed}/v1/traces"


class operation_span:
    """One span around a whole unit of work, so its LLM calls become one trace.

    This is the piece that makes the traces worth opening. OpenInference gives a
    span per LangChain call for free, but on its own an answer arrives as four
    unrelated traces — a condense, a rewrite, an embedding, a generate — with
    nothing saying they were one question. Opened here, those four become children
    of this one (OpenTelemetry parents a span to whatever is current, and contextvars
    carry that across every `await` inside the block), and every log line emitted in
    between is stamped with its trace id by `add_trace_context`.

    Safe to call unconditionally. With no provider registered OpenTelemetry hands
    back a no-op tracer, so a process with tracing off pays an attribute dict and an
    object allocation, and there is no `if enabled` at the call site to get wrong.

    A class, and lowercase like `contextlib.suppress`, because it has to work in
    both `with` and `async with`. A `@contextmanager` generator supports only the
    first, and this codebase's units of work are async blocks that already enter an
    async context manager on the same line — `async with operation_span(...),
    database.session() as session:` is one statement, and Python will not let one
    statement mix the two protocols. Supporting both here is what keeps the span
    from costing a re-indentation of every function it wraps.

    `None` attributes are dropped rather than exported as the string "None", which is
    a value a backend would happily let you filter on.
    """

    def __init__(
        self,
        name: str,
        kind: OpenInferenceSpanKindValues = OpenInferenceSpanKindValues.CHAIN,
        **attributes: AttributeValue | None,
    ) -> None:
        self._name = name
        self._attributes: dict[str, AttributeValue] = {
            key: value for key, value in attributes.items() if value is not None
        }
        # A kind is not optional in practice: without one Phoenix lists the span as
        # "unknown" and renders none of the views that make a trace readable. CHAIN
        # is the default because most units of work are a sequence of steps;
        # RETRIEVER is what turns a search into the panel of scored documents that
        # answers "what did it actually find?".
        self._attributes[SpanAttributes.OPENINFERENCE_SPAN_KIND] = kind.value
        self._span = None
        self._active = None

    def set(self, **attributes: AttributeValue | None) -> None:
        """Record attributes that are only known once the work is done.

        A retrieval span's whole point is the count it comes back with, and that
        cannot be passed to the constructor. `None` is dropped here for the same
        reason it is dropped there.
        """
        for key, value in attributes.items():
            if value is not None and self._active is not None:
                self._active.set_attribute(key, value)

    def __enter__(self) -> "operation_span":
        self._span = trace.get_tracer(_TRACER).start_as_current_span(
            self._name, attributes=self._attributes
        )
        # Returned so the caller can `set()` on the way out. The context manager
        # yields the span itself, which is a no-op span when tracing is off — so
        # `set()` stays safe without the call site checking anything.
        self._active = self._span.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._span is not None:
            self._span.__exit__(exc_type, exc, traceback)
            self._span = None
            self._active = None

    async def __aenter__(self) -> "operation_span":
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.__exit__(exc_type, exc, traceback)
