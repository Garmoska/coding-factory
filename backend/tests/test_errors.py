"""Centralized error envelope tests."""

from fastapi.testclient import TestClient

from code_factory.api.errors import AppError
from code_factory.core.config import Settings
from code_factory.main import create_app


def test_app_error_uses_envelope(settings: Settings) -> None:
    app = create_app(settings)

    @app.get("/api/boom")
    def boom() -> None:
        raise AppError("Teapot", code="teapot", status_code=418)

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/boom")

    assert response.status_code == 418
    assert response.json() == {"error": {"code": "teapot", "message": "Teapot", "details": None}}


def test_unhandled_error_does_not_leak_details(settings: Settings) -> None:
    app = create_app(settings)

    @app.get("/api/explode")
    def explode() -> None:
        raise RuntimeError("database password is hunter2")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/explode")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "hunter2" not in response.text
    assert "Traceback" not in response.text
