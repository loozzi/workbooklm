# /tests/unit/api/test_errors.py
"""The error envelope every client branches on.

The codes matter more than the status: 401 AUTH_TOKEN_EXPIRED means refresh and
retry, 401 AUTH_INVALID_TOKEN means sign out. A client cannot tell them apart from
the status alone, which is why the body carries a code at a fixed path.
"""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from api.errors import ApiError, register_error_handlers


@pytest.fixture
async def client() -> AsyncClient:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        raise ApiError(418, "TEAPOT", "short and stout")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_an_api_error_becomes_its_status_and_envelope(client: AsyncClient) -> None:
    response = await client.get("/boom")
    assert response.status_code == 418
    assert response.json() == {"error": {"code": "TEAPOT", "message": "short and stout"}}
