"""Health and readiness endpoint tests."""

from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.main import create_app
from tests.fakes import FakeReadiness


def test_health_reports_liveness(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "code-factory-backend"
    assert body["build"]
    assert body["environment"] == "test"


def test_readiness_reports_storage_and_unverified_llm(client: TestClient) -> None:
    response = client.get("/api/readiness")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"]["storage"]["status"] == "ok"
    assert body["identity"] == {"mode": "local", "status": "ok"}
    assert body["integrations"]["atlassian"]["status"] == "configured"
    assert body["integrations"]["github"]["status"] == "not_configured"
    assert body["integrations"]["llm"]["status"] == "unknown"
    assert body["execution_launch"]["status"] == "disabled"


def test_readiness_reports_verified_llm_and_launch_enabled(app) -> None:
    app.state.llm_readiness = FakeReadiness()
    with TestClient(app) as client:
        response = client.get("/api/readiness")

    assert response.status_code == 200
    body = response.json()
    assert body["integrations"]["llm"]["status"] == "ok"
    assert body["execution_launch"]["status"] == "enabled"


def test_readiness_is_unavailable_when_storage_fails(settings: Settings) -> None:
    app = create_app(settings)

    class BrokenStorage:
        def list_keys(self) -> list[str]:
            raise OSError("disk unavailable")

    with TestClient(app) as client:
        app.state.storage = BrokenStorage()
        response = client.get("/api/readiness")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["checks"]["storage"]["status"] == "unavailable"


def test_unknown_route_uses_error_envelope(client: TestClient) -> None:
    response = client.get("/api/does-not-exist")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "http_error"
