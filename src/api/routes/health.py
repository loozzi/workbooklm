# /src/api/routes/health.py

import asyncio
from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel

from api.dependencies import ManagedClient, managed_clients

router = APIRouter(tags=["health"])

PROBE_TIMEOUT_SECONDS = 5.0


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    dependencies: dict[str, Literal["up", "down"]]


class LivenessResponse(BaseModel):
    status: Literal["alive"]


async def _probe(client: ManagedClient) -> bool:
    """True if the dependency answers right now."""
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
    """Report each dependency separately, and 503 as soon as one of them is down."""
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
    """Touches nothing."""
    return LivenessResponse(status="alive")
