# /src/common/logging.py


import logging
import sys

import structlog
from structlog.typing import Processor

from common.tracing import add_trace_context
from config import Settings

_configured = False

_TIMESTAMPER = structlog.processors.TimeStamper(fmt="iso", utc=True)


def _shared_processors(settings: Settings) -> list[Processor]:
    """Everything that happens to a log line before a renderer sees it."""
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        _TIMESTAMPER,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        *([add_trace_context] if settings.tracing.enabled else []),
    ]


def _drop_uvicorn_color_message(_logger: object, _name: str, event_dict: dict) -> dict:
    """uvicorn attaches an ANSI-coloured duplicate of its own message as `extra`."""
    event_dict.pop("color_message", None)
    return event_dict


def _renderer(settings: Settings) -> Processor:
    """Resolve `format` — including "auto", which is the only value that needs to read
    `environment`, and the reason this lives here instead of on LoggingSettings.
    """
    chosen = settings.logging.format
    if chosen == "auto":
        chosen = "json" if settings.environment == "prod" else "console"

    if chosen == "json":
        return structlog.processors.JSONRenderer()
    return structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty())


def configure_logging(settings: Settings, *, force: bool = False) -> None:
    """Point every logger in this process — ours and third-party — at one handler."""
    global _configured
    if _configured and not force:
        return

    shared = _shared_processors(settings)

    structlog.configure(
        processors=[
            *shared,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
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
    for existing in root.handlers[:]:
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(settings.logging.level)

    for name, level in settings.logging.library_levels.items():
        logging.getLogger(name).setLevel(level)

    logging.captureWarnings(True)

    _configured = True
