# /src/common/tracing.py

from collections.abc import Sequence
from contextlib import AbstractContextManager, nullcontext
from types import TracebackType
from typing import Any

import structlog
from openinference.instrumentation import get_attributes_from_context, using_attributes
from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes
from opentelemetry import trace
from opentelemetry.util.types import AttributeValue

from config import Settings

log = structlog.get_logger(__name__)

_TRACER = "workbooklm"

_configured = False

_service: str | None = None


def configure_tracing(
    settings: Settings, service: str, *, separate_project: bool = False
) -> bool:
    """Point this process's LangChain calls at Phoenix."""
    global _configured, _service
    if not settings.tracing.enabled:
        return False
    if _configured:
        return True

    tracing = settings.tracing
    project_name = (
        f"{tracing.project_name}-{service}" if separate_project else tracing.project_name
    )
    endpoint = _otlp_endpoint(tracing.endpoint)
    try:
        from openinference.instrumentation.langchain import LangChainInstrumentor
        from phoenix.otel import register

        provider = register(
            endpoint=endpoint,
            protocol="http/protobuf",
            project_name=project_name,
            api_key=tracing.api_key,
            batch=True,
            verbose=False,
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
    _service = service
    log.info("tracing.enabled", endpoint=endpoint, project=project_name)
    return True


def add_trace_context(_logger: object, _name: str, event_dict: dict) -> dict:
    """structlog processor: stamp the active span's ids onto the log line."""
    context = trace.get_current_span().get_span_context()
    if context.is_valid:
        event_dict["trace_id"] = f"{context.trace_id:032x}"
        event_dict["span_id"] = f"{context.span_id:016x}"
    return event_dict


def _otlp_endpoint(base: str) -> str:
    """The OTLP/HTTP trace path under the Phoenix base URL."""
    trimmed = base.rstrip("/")
    return trimmed if trimmed.endswith("/v1/traces") else f"{trimmed}/v1/traces"


class operation_span:
    """One span around a whole unit of work, so its LLM calls become one trace."""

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
        self._attributes[SpanAttributes.OPENINFERENCE_SPAN_KIND] = kind.value
        if _service is not None:
            self._attributes.setdefault("workbooklm.service", _service)
        self._span = None
        self._active = None

    def _context_attributes(self) -> dict[str, AttributeValue]:
        """`session.id` / `user.id` set by an enclosing `trace_session`."""
        return {key: value for key, value in get_attributes_from_context() if value}

    def set(self, **attributes: AttributeValue | None) -> None:
        """Record attributes that are only known once the work is done."""
        for key, value in attributes.items():
            if value is not None and self._active is not None:
                self._active.set_attribute(key, value)

    def __enter__(self) -> "operation_span":
        self._span = trace.get_tracer(_TRACER).start_as_current_span(
            self._name, attributes={**self._context_attributes(), **self._attributes}
        )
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


def trace_session(
    session_id: object | None, user_id: object | None = None
) -> AbstractContextManager[object]:
    """Stamp every span opened inside with `session.id` (and `user.id`)."""
    if session_id is None and user_id is None:
        return nullcontext()
    return using_attributes(
        session_id=str(session_id) if session_id is not None else "",
        user_id=str(user_id) if user_id is not None else "",
    )


class SpanHandle:
    """A span to annotate later, from code that did not open it."""

    def __init__(self, span: trace.Span) -> None:
        self._span = span

    def set(self, **attributes: AttributeValue | None) -> None:
        """Set attributes, dropping `None` like `operation_span` does."""
        for key, value in attributes.items():
            if value is not None:
                self._span.set_attribute(key, value)


def current_span() -> SpanHandle:
    """The span current right now, as a handle. A no-op span when tracing is off."""
    return SpanHandle(trace.get_current_span())


class TracedEmbeddingService:
    """An `EmbeddingService` whose calls each become an EMBEDDING span."""

    def __init__(self, inner: Any, model_name: str, span_name: str = "embed") -> None:
        self._inner = inner
        self._model_name = model_name
        self._span_name = span_name

    async def aembed(self, text: str, dimension: int) -> list[float]:
        with operation_span(
            self._span_name,
            kind=OpenInferenceSpanKindValues.EMBEDDING,
            **{
                SpanAttributes.EMBEDDING_MODEL_NAME: self._model_name,
                f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.0.embedding.text": text,
            },
        ):
            return await self._inner.aembed(text, dimension)

    async def abatch_embed(self, texts: Sequence[str], dimension: int) -> list[list[float]]:
        with operation_span(
            f"{self._span_name}.batch",
            kind=OpenInferenceSpanKindValues.EMBEDDING,
            **{
                SpanAttributes.EMBEDDING_MODEL_NAME: self._model_name,
                "workbooklm.embedding.text_count": len(texts),
                **(
                    {
                        f"{SpanAttributes.EMBEDDING_EMBEDDINGS}.{i}.embedding.text": text
                        for i, text in enumerate(texts)
                    }
                    if len(texts) <= 8
                    else {}
                ),
            },
        ):
            return await self._inner.abatch_embed(list(texts), dimension)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class TracedVectorStore:
    """A `VectorStore` whose searches and writes each become a span."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def search(self, notebook_id: object, **kwargs: Any) -> Any:
        legs = [
            leg
            for leg, key in (("dense", "query_vector"), ("sparse", "query_sparse_vector"))
            if kwargs.get(key) is not None
        ]
        with operation_span(
            "qdrant.search",
            **{
                "workbooklm.qdrant.collection": self._inner.collection_name(notebook_id),
                "workbooklm.qdrant.legs": ",".join(legs),
                "workbooklm.qdrant.limit": kwargs.get("limit"),
            },
        ) as span:
            results = await self._inner.search(notebook_id, **kwargs)
            span.set(**{"workbooklm.qdrant.result_count": len(results)})
            return results

    async def upsert_chunks(self, notebook_id: object, chunks: Sequence[Any], *args: Any,
                            **kwargs: Any) -> None:
        with operation_span(
            "qdrant.upsert",
            **{
                "workbooklm.qdrant.collection": self._inner.collection_name(notebook_id),
                "workbooklm.qdrant.point_count": len(chunks),
            },
        ):
            await self._inner.upsert_chunks(notebook_id, chunks, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)
