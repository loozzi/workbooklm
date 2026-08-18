# /src/api/routes/health.py

import asyncio
from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from api.dependencies import ManagedClient, managed_clients

router = APIRouter(tags=["health"])

# A stopped container refuses connections immediately, but an unreachable network
# hangs instead. Bound every probe so /health answers in bounded time either way.
PROBE_TIMEOUT_SECONDS = 5.0


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    dependencies: dict[str, Literal["up", "down"]]


class LivenessResponse(BaseModel):
    status: Literal["alive"]


async def _probe(client: ManagedClient) -> bool:
    """True if the dependency answers right now.

    connect() first: it is a no-op on an already-connected client, and it is what
    lets a dependency that was down at startup come back without restarting the API
    — otherwise its client would still be None and it would read as down forever.
    """
    try:
        async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
            await client.connect()
            return await client.ping()
    except Exception:
        return False


@router.get(
    "/health",
    response_model=HealthResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthResponse}},
    summary="Per-dependency health",
)
async def health(request: Request, response: Response) -> HealthResponse:
    """Report each dependency separately, and 503 as soon as one of them is down.

    Not a liveness probe: it answers "can this API do its job", which is why a
    stopped Qdrant turns it red. Use /live for "is the process running".
    """
    clients = managed_clients(request.app)
    results = await asyncio.gather(*(_probe(client) for client in clients.values()))
    dependencies: dict[str, Literal["up", "down"]] = {
        name: "up" if ok else "down"
        for name, ok in zip(clients, results, strict=True)
    }

    healthy = all(state == "up" for state in dependencies.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(status="ok" if healthy else "degraded", dependencies=dependencies)


@router.get("/live", response_model=LivenessResponse, summary="Liveness")
async def live() -> LivenessResponse:
    """Touches nothing. A liveness probe that checked dependencies would have the
    orchestrator restart a perfectly healthy API every time Qdrant hiccuped."""
    return LivenessResponse(status="alive")
