# /tests/integration/test_health.py
"""FastAPI boot and the dependency-aware /health endpoint.

The interesting cases need a dependency to be *down*, which is arranged by pointing
a client at a closed port rather than by stopping containers — same code path, no
side effects on the dev stack.
"""

import socket
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.dependencies import MANAGED_CLIENTS
from config import Settings, get_settings


def _closed_port() -> int:
    """A port nothing is listening on: bound, read back, released."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _client(settings: Settings) -> Iterator[TestClient]:
    # `with` is what runs lifespan — startup on enter, shutdown on exit.
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.fixture(scope="module")
def settings() -> Settings:
    return get_settings()


@pytest.fixture
def app_client(settings: Settings) -> Iterator[TestClient]:
    yield from _client(settings)


def test_live_ignores_dependencies(settings: Settings) -> None:
    """Liveness must stay green even with every dependency pointed at nothing."""
    port = _closed_port()
    broken = settings.model_copy(
        update={
            "database": settings.database.model_copy(update={"port": port}),
            "qdrant": settings.qdrant.model_copy(update={"port": port}),
            "storage": settings.storage.model_copy(
                update={"endpoint": f"http://127.0.0.1:{port}"}
            ),
        }
    )
    for client in _client(broken):
        response = client.get("/live")
        assert response.status_code == 200
        assert response.json() == {"status": "alive"}


def test_health_reports_every_dependency_by_name(app_client: TestClient) -> None:
    body = app_client.get("/health").json()
    assert set(body["dependencies"]) == set(MANAGED_CLIENTS)


def test_health_is_200_ok_only_when_all_dependencies_answer(
    app_client: TestClient,
) -> None:
    response = app_client.get("/health")
    body = response.json()
    down = [name for name, state in body["dependencies"].items() if state == "down"]
    if down:
        pytest.skip(f"dev stack incomplete, down: {down}")

    assert response.status_code == 200
    assert body["status"] == "ok"


def test_one_dead_dependency_makes_health_503_not_a_blanket_200(
    settings: Settings,
) -> None:
    """The acceptance criterion: a stopped Qdrant shows up as qdrant down, and the
    endpoint goes red — while the other dependencies keep reporting for themselves."""
    dead_qdrant = settings.model_copy(
        update={"qdrant": settings.qdrant.model_copy(update={"port": _closed_port()})}
    )
    for client in _client(dead_qdrant):
        response = client.get("/health")
        body = response.json()

        assert response.status_code == 503
        assert body["status"] == "degraded"
        assert body["dependencies"]["qdrant"] == "down"
        # Postgres and storage are judged on their own, not tarred with Qdrant's brush.
        assert set(body["dependencies"]) == set(MANAGED_CLIENTS)


def test_app_boots_even_when_a_dependency_is_unreachable(settings: Settings) -> None:
    """ObjectStorage.connect() raises when MinIO is gone; lifespan must survive it."""
    dead_storage = settings.model_copy(
        update={
            "storage": settings.storage.model_copy(
                update={"endpoint": f"http://127.0.0.1:{_closed_port()}"}
            )
        }
    )
    for client in _client(dead_storage):
        assert client.get("/live").status_code == 200
        assert client.get("/health").json()["dependencies"]["storage"] == "down"
