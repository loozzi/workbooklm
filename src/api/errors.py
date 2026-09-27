# /src/api/errors.py

from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

log = structlog.get_logger(__name__)

AUTH_MISSING_TOKEN = "AUTH_MISSING_TOKEN"
AUTH_INVALID_TOKEN = "AUTH_INVALID_TOKEN"
AUTH_TOKEN_EXPIRED = "AUTH_TOKEN_EXPIRED"
AUTH_ACCOUNT_DISABLED = "AUTH_ACCOUNT_DISABLED"
AUTH_FORBIDDEN = "AUTH_FORBIDDEN"

USER_NOT_FOUND = "USER_NOT_FOUND"
ADMIN_SELF_MODIFICATION = "ADMIN_SELF_MODIFICATION"
ADMIN_LAST_ACTIVE = "ADMIN_LAST_ACTIVE"

NOTEBOOK_NOT_FOUND = "NOTEBOOK_NOT_FOUND"

SOURCE_NOT_FOUND = "SOURCE_NOT_FOUND"
CHAT_SESSION_NOT_FOUND = "CHAT_SESSION_NOT_FOUND"
CHAT_THREAD_NOT_FOUND = "CHAT_THREAD_NOT_FOUND"
CHAT_MESSAGE_NOT_FOUND = "CHAT_MESSAGE_NOT_FOUND"
CHAT_ANSWER_NOT_FOUND = "CHAT_ANSWER_NOT_FOUND"
CHAT_SESSION_BUSY = "CHAT_SESSION_BUSY"
SOURCE_TOO_LARGE = "SOURCE_TOO_LARGE"
SOURCE_UNSUPPORTED_TYPE = "SOURCE_UNSUPPORTED_TYPE"
SOURCE_LIMIT_REACHED = "SOURCE_LIMIT_REACHED"
SOURCE_DUPLICATE = "SOURCE_DUPLICATE"
SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
SOURCE_UPLOAD_FAILED = "SOURCE_UPLOAD_FAILED"
SOURCE_INVALID_URL = "SOURCE_INVALID_URL"
SOURCE_IN_PROGRESS = "SOURCE_IN_PROGRESS"
USAGE_INVALID_WINDOW = "USAGE_INVALID_WINDOW"


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    """The shape of every 4xx this API returns."""

    error: ErrorDetail


def error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    """OpenAPI `responses` documenting these statuses as `ErrorResponse`."""
    return {code: {"model": ErrorResponse} for code in status_codes}


class ApiError(Exception):
    """An error with a machine-readable code, raised anywhere and rendered once."""

    def __init__(
        self, status_code: int, code: str, message: str, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


def not_found(code: str, what: str) -> ApiError:
    """The 404 for something that is not there, or that the caller may not see."""
    return ApiError(404, code, f"The requested {what} could not be found.")


async def api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    log.info("api.error", code=exc.code, status_code=exc.status_code)
    return JSONResponse(
        status_code=exc.status_code,
        content=ErrorResponse(
            error=ErrorDetail(code=exc.code, message=exc.message, details=exc.details)
        ).model_dump(exclude_none=True),
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, api_error_handler)
