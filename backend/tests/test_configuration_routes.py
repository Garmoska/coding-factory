"""Phase 8 configuration API tests: auth, CSRF, ownership, and no value echo."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from code_factory.configuration.models import (
    ConfigField,
    ConfigurationRequest,
    ConfigurationValidationError,
    RequestStatus,
)
from code_factory.core.config import Settings
from code_factory.execution.models import ExecutionStatus
from code_factory.execution.store import JsonExecutionStore
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from tests.fakes import make_execution_record

CANARY = "route-canary-51df"


class FakeConfigurationService:
    def __init__(
        self,
        *,
        requests: list[ConfigurationRequest] | None = None,
        result: ConfigurationRequest | None = None,
        error: Exception | None = None,
    ) -> None:
        self.requests = requests or []
        self.result = result
        self.error = error
        self.submissions: list[dict[str, object]] = []

    def requests_for_execution(self, *, owner_key: str, execution_id: str):
        return self.requests

    def submit(
        self,
        *,
        user_key: str,
        execution_id: str,
        request_id: str,
        values,
        workspace_path: Path,
    ):
        self.submissions.append(
            {
                "user_key": user_key,
                "execution_id": execution_id,
                "request_id": request_id,
                "values": values,
            }
        )
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


def make_request(
    *, execution_id: str, owner: str = "local-user", status: RequestStatus = RequestStatus.PENDING
) -> ConfigurationRequest:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return ConfigurationRequest(
        request_id=uuid.uuid4().hex,
        execution_id=execution_id,
        owner_key=owner,
        target_file=".env",
        template_file=".env.example",
        reason="Tests need values.",
        fields=[
            ConfigField(name="API_KEY", secret=True),
            ConfigField(name="LOG_LEVEL"),
        ],
        status=status,
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def route_app(tmp_path: Path):
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
    )
    app = create_app(settings)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with TestClient(app) as client:
        # Create the record after startup recovery has completed; otherwise the
        # recovery pass correctly marks a pre-existing Running record Interrupted.
        store = JsonExecutionStore(app.state.storage)
        record = make_execution_record(owner="local-user")
        record.workspace_path = str(workspace)
        store.create(record)
        yield client, app, record


def login(client: TestClient) -> str:
    response = client.post("/api/auth/local-login")
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def test_configuration_requires_authentication(route_app) -> None:
    client, _, record = route_app
    response = client.get(f"/api/executions/{record.execution_id}/configuration")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"


def test_submit_requires_csrf(route_app) -> None:
    client, _, record = route_app
    login(client)
    response = client.post(
        f"/api/executions/{record.execution_id}/configuration/{uuid.uuid4().hex}",
        json={"values": {}},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_failed"


def test_list_requests_is_owner_authorized(route_app) -> None:
    client, app, record = route_app
    csrf = login(client)
    request = make_request(execution_id=record.execution_id)
    app.state.configuration = FakeConfigurationService(requests=[request])

    response = client.get(f"/api/executions/{record.execution_id}/configuration")
    assert response.status_code == 200
    body = response.json()
    assert body["requests"][0]["request_id"] == request.request_id
    assert body["requests"][0]["parameters"][0]["input_type"] == "password"

    other = make_execution_record(owner="someone-else")
    JsonExecutionStore(app.state.storage).create(other)
    denied = client.get(f"/api/executions/{other.execution_id}/configuration")
    assert denied.status_code == 404
    assert denied.json()["error"]["code"] == "execution_not_found"
    assert csrf  # CSRF is required only for the state-changing route.


def test_submit_returns_metadata_only(route_app) -> None:
    client, app, record = route_app
    csrf = login(client)
    request = make_request(execution_id=record.execution_id)
    applied = make_request(execution_id=record.execution_id, status=RequestStatus.APPLIED)
    applied.request_id = request.request_id
    applied.applied_parameters = ["API_KEY"]
    applied.secret_bearing = True
    applied.excluded_from_git = True
    service = FakeConfigurationService(result=applied)
    app.state.configuration = service

    response = client.post(
        f"/api/executions/{record.execution_id}/configuration/{request.request_id}",
        json={"values": {"API_KEY": CANARY, "LOG_LEVEL": "INFO"}},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200, response.text
    assert CANARY not in response.text
    body = response.json()
    assert body["status"] == "applied"
    assert body["applied_parameters"] == ["API_KEY"]
    assert body["secret_bearing"] is True
    assert service.submissions[0]["values"]["API_KEY"] == CANARY


def test_submit_validation_error_is_sanitized(route_app) -> None:
    client, app, record = route_app
    csrf = login(client)
    request = make_request(execution_id=record.execution_id)
    app.state.configuration = FakeConfigurationService(
        error=ConfigurationValidationError(
            "Field 'API_KEY' is required.",
            code="missing_configuration_value",
        )
    )
    response = client.post(
        f"/api/executions/{record.execution_id}/configuration/{request.request_id}",
        json={"values": {}},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "missing_configuration_value"
    assert CANARY not in response.text


def test_non_running_execution_rejects_submission(route_app) -> None:
    client, app, record = route_app
    csrf = login(client)
    store = JsonExecutionStore(app.state.storage)
    record.transition(
        ExecutionStatus.FAILED,
        at=datetime(2026, 1, 1, tzinfo=UTC),
        error={"code": "failed", "message": "failed"},
    )
    store.save(record)
    app.state.configuration = FakeConfigurationService()
    response = client.post(
        f"/api/executions/{record.execution_id}/configuration/{uuid.uuid4().hex}",
        json={"values": {}},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "configuration_not_active"
