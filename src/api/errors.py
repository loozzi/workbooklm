# /src/api/errors.py

from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

log = structlog.get_logger(__name__)

# Auth error codes. A client branches on these, not on the status: 401 with
# AUTH_TOKEN_EXPIRED means refresh the token and retry once, 401 with
# AUTH_INVALID_TOKEN means sign out. Collapsing the two produces an application
# that logs its users out every hour.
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
# Its own code rather than a generic conflict: the client's move is to wait for the
# thread it is already reading to end, not to retry this request.
CHAT_SESSION_BUSY = "CHAT_SESSION_BUSY"
SOURCE_TOO_LARGE = "SOURCE_TOO_LARGE"
SOURCE_UNSUPPORTED_TYPE = "SOURCE_UNSUPPORTED_TYPE"
SOURCE_LIMIT_REACHED = "SOURCE_LIMIT_REACHED"
SOURCE_DUPLICATE = "SOURCE_DUPLICATE"
SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
SOURCE_LENGTH_REQUIRED = "SOURCE_LENGTH_REQUIRED"
SOURCE_UPLOAD_FAILED = "SOURCE_UPLOAD_FAILED"
SOURCE_INVALID_URL = "SOURCE_INVALID_URL"
# Re-ingest is allowed from any terminal state, so the 409 is about a job already
# in flight rather than about the source "not being failed" — a client branches on
# this code to disable its button, and the old name described the wrong rule.
SOURCE_IN_PROGRESS = "SOURCE_IN_PROGRESS"
USAGE_INVALID_WINDOW = "USAGE_INVALID_WINDOW"


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] | None = None 


class ErrorResponse(BaseModel):
    """The shape of every 4xx this API returns. Declared as a model so it appears in
    the OpenAPI schema rather than only in a handler."""

    error: ErrorDetail


class ApiError(Exception):
    """An error with a machine-readable code, raised anywhere and rendered once.

    Raised instead of HTTPException because HTTPException's body is `{"detail": ...}`
    — a human-readable string with no stable code for a client to branch on.
    """

    def __init__(
            self, 
            status_code: int, 
            code: str, 
            message: str, 
            details: dict[str, Any] | None = None
        ) -> None:
        super().__init__(f"{code}: {message}")
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


async def api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    # info, not warning: a 404 or a 401 is the API working as designed, and a level
    # that shouts about ordinary client mistakes trains people to filter it out. The
    # code is a key rather than prose so "how often is AUTH_TOKEN_EXPIRED raised" is
    # a query. request_id, method and path come from the request-context middleware.
    log.info("api.error", code=exc.code, status_code=exc.status_code)
    return JSONResponse(
        status_code=exc.status_code,
        # exclude_none so the envelope stays `{"code", "message"}` unless there is
        # something in `details` to say. A key that is always present and almost
        # always null teaches clients to ignore it, which is the opposite of why it
        # exists.
        content=ErrorResponse(
            error=ErrorDetail(code=exc.code, message=exc.message, details=exc.details)
        ).model_dump(exclude_none=True),
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, api_error_handler)
