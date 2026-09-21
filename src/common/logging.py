# /src/common/logging.py

"""Process-wide logging configuration — the only module in the codebase that
configures logging.

Nothing imports this in order to *log*, and `src/rag/` never imports it at all.
Every module here — `api/`, `services/`, `workers/` and `rag/` alike — gets its
logger from `structlog.get_logger(__name__)` directly. structlog is a third-party
import like pydantic, so the dependency rule ("rag/ imports nothing else in the
project") holds with no shim, and there is one idiom for logging rather than one
for `rag/` and a different one for everybody else.

Calling `configure_logging` is the *entrypoint's* job — the API lifespan, the
worker's startup hook, an eval or script's `main()`. A module that configures
logging on import steals a decision from the process that owns it, and the process
is the only thing that knows whether its output is going to a terminal or to an
aggregator.

Contextual keys (`notebook_id`, `source_id`, `job_id`) are bound with structlog's
own `structlog.contextvars.bind_contextvars` / `bound_contextvars`; there is no
wrapper here for that, because a wrapper in `common/` would be unusable from
`rag/` and would produce two idioms for one act.
"""

import logging
import sys

import structlog
from structlog.typing import Processor

from common.tracing import add_trace_context
from config import Settings

# Module-level rather than a parameter: "has this process configured logging yet"
# is a property of the process, and the whole point of the guard is that two
# unrelated callers (a lifespan and a worker hook in the same interpreter, or a
# uvicorn reload re-importing main) do not stack a second handler on the root.
_configured = False

# Built once. TimeStamper is stateless, and the same instance ends up in both the
# structlog chain and ProcessorFormatter's foreign chain.
_TIMESTAMPER = structlog.processors.TimeStamper(fmt="iso", utc=True)


def _shared_processors(settings: Settings) -> list[Processor]:
    """Everything that happens to a log line before a renderer sees it.

    Used twice — as structlog's own chain and as `ProcessorFormatter`'s
    `foreign_pre_chain` — which is what makes a record from uvicorn, SQLAlchemy,
    arq or boto3 reach the renderer carrying the same keys as one of ours. Without
    that second use the aggregator sees two shapes of line and can only parse one.
    """
    return [
        # First, so that a key bound with bind_contextvars() is present for every
        # processor that follows and cannot be dropped by one of them.
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        _TIMESTAMPER,
        structlog.processors.StackInfoRenderer(),
        # Renders exc_info into a traceback string here rather than leaving it to
        # the renderer: ConsoleRenderer would handle it either way, JSONRenderer
        # would not, and a JSON line whose "exception" is the repr of a traceback
        # object is worse than no line at all.
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        # Last of the shared chain and only when tracing is on: a line stamped with
        # the span it happened inside is what joins "this answer was wrong" to "this
        # is the prompt it was generated from". A process with no tracer provider
        # would only gain a key that is never set, so it does not get the processor.
        *([add_trace_context] if settings.tracing.enabled else []),
    ]


def _drop_uvicorn_color_message(_logger: object, _name: str, event_dict: dict) -> dict:
    """uvicorn attaches an ANSI-coloured duplicate of its own message as `extra`.

    ExtraAdder faithfully surfaces it, so every uvicorn startup line ends up carrying
    a second copy of itself full of escape codes. Dropped here rather than by
    dropping ExtraAdder, which is how a library's *genuine* context reaches the log.
    """
    event_dict.pop("color_message", None)
    return event_dict


def _renderer(settings: Settings) -> Processor:
    """Resolve `format` — including "auto", which is the only value that needs to
    read `environment`, and the reason this lives here instead of on LoggingSettings.
    """
    chosen = settings.logging.format
    if chosen == "auto":
        chosen = "json" if settings.environment == "prod" else "console"

    if chosen == "json":
        return structlog.processors.JSONRenderer()
    # Colours only for a real terminal: redirected into a file or captured by a
    # supervisor, ANSI escapes are noise wrapped around every field.
    return structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty())


def configure_logging(settings: Settings, *, force: bool = False) -> None:
    """Point every logger in this process — ours and third-party — at one handler.

    Idempotent. `create_app()` runs once per test and uvicorn's reloader re-imports
    the module, so a second call has to be a no-op instead of a second handler
    printing every line twice. `force` re-applies the configuration anyway, which is
    for a caller that deliberately wants a different renderer; note that
    `cache_logger_on_first_use` means loggers already bound keep the old chain.
    """
    global _configured
    if _configured and not force:
        return

    shared = _shared_processors(settings)

    structlog.configure(
        processors=[
            *shared,
            # %s-style args, for a call written in stdlib's idiom against a
            # structlog logger. Harmless when there are none.
            structlog.stdlib.PositionalArgumentsFormatter(),
            # Terminal: hands the event dict to the stdlib handler below instead of
            # rendering it, so ours and foreign records share one renderer.
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        # ExtraAdder surfaces logger.info(..., extra={...}) from a library as real
        # keys; without it that context is silently discarded at the renderer.
        foreign_pre_chain=[
            structlog.stdlib.ExtraAdder(),
            _drop_uvicorn_color_message,
            *shared,
        ],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            _renderer(settings),
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    # Replace rather than append. uvicorn installs its own handlers through
    # dictConfig, and leaving them attached prints every line twice in two different
    # formats. An entrypoint that starts uvicorn should also pass log_config=None so
    # uvicorn does not put them back after this runs.
    for existing in root.handlers[:]:
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(settings.logging.level)

    for name, level in settings.logging.library_levels.items():
        logging.getLogger(name).setLevel(level)

    # warnings.warn() writes to stderr on its own, outside logging entirely — a
    # qdrant version-mismatch warning would be the one unstructured line in an
    # otherwise JSON stream. This routes them through the py.warnings logger instead.
    logging.captureWarnings(True)

    _configured = True
