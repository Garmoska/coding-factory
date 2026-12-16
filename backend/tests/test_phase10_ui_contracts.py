"""Phase 10 UI-facing API contracts.

These tests pin the response shapes and authorization behavior the React UI
depends on. They reuse the Phase 1-9 endpoints; no backend feature is added.
"""

from __future__ import annotations

import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from code_factory.configuration.models import (
    ConfigField,
    ConfigurationRequest,
    RequestStatus,
)
from code_factory.core.config import Settings
from code_factory.execution.history import JsonExecutionHistory
from code_factory.execution.models import ExecutionStatus
from code_factory.execution.store import JsonExecutionStore
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from tests.fakes import (
    FakeCredentialProvider,
    FakeGitRunner,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
    make_execution_record,
)

CANARY = "phase10-secret-canary-7f3d"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
    )


def _app(tmp_path: Path, *, planner: bool = True):
    kwargs: dict[str, object] = {
        "git_runner": FakeGitRunner(),
        "git_credentials": FakeCredentialProvider(),
        "jira_issue_status": FakeJiraIssueStatus(),
        "jira_issue_details": FakeJiraIssueDetails(),
    }
    if planner:
        kwargs["planner_service"] = FakePlannerService()
    app = create_app(_settings(tmp_path), **kwargs)  # type: ignore[arg-type]
    app.state.llm_readiness = FakeReadiness()
    return app


def _login(client: TestClient) -> str:
    response = client.post("/api/auth/local-login")
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _launch_payload(issue: str = "ABC-1") -> dict[str, object]:
    return {
        "jira_issue_key": issue,
        "repository": {"owner": "org", "name": "repo"},
        "source_branch": f"feature/{issue}",
    }


def test_monitor_contract_shapes_and_cancel_state(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        csrf = _login(client)
        launched = client.post(
            "/api/executions",
            json=_launch_payload(),
            headers={"X-CSRF-Token": csrf},
        )
        assert launched.status_code == 201, launched.text
        body = launched.json()
        execution_id = body["execution_id"]

        for key in (
            "execution_id",
            "owner",
            "jira_issue_key",
            "repository",
            "source_branch",
            "base_commit_sha",
            "status",
            "phase",
            "created_at",
            "started_at",
            "finished_at",
            "last_used_at",
            "workspace_path",
            "task_branch",
            "base_branch",
            "init_status",
            "plan_status",
            "git_publication",
            "jira_publication",
            "error",
            "diagnostics",
        ):
            assert key in body

        worker = client.get("/api/worker")
        assert worker.status_code == 200
        worker_body = worker.json()
        assert worker_body["status"] == "busy"
        assert worker_body["execution"]["execution_id"] == execution_id
        assert worker_body["execution"]["jira_issue_key"] == "ABC-1"
        assert worker_body["execution"]["phase"]

        listing = client.get("/api/executions")
        assert listing.status_code == 200
        assert [item["execution_id"] for item in listing.json()["executions"]] == [execution_id]

        detail = client.get(f"/api/executions/{execution_id}")
        assert detail.status_code == 200
        assert detail.json()["execution_id"] == execution_id

        init = client.get(f"/api/executions/{execution_id}/init")
        assert init.status_code == 200, init.text
        for key in (
            "init_id",
            "status",
            "trigger",
            "started_at",
            "finished_at",
            "profile_last_updated",
            "profile_bytes",
            "error",
            "diagnostics",
        ):
            assert key in init.json()

        plan = client.get(f"/api/executions/{execution_id}/plan")
        assert plan.status_code == 200, plan.text
        plan_body = plan.json()
        for key in ("plan_id", "revision", "status", "plan", "attempts", "model", "generated_by"):
            assert key in plan_body
        assert isinstance(plan_body["plan"]["agents"], list)

        publication = client.get(f"/api/executions/{execution_id}/publication")
        assert publication.status_code == 200, publication.text
        assert set(publication.json()) == {"execution_id", "git", "jira"}

        configuration = client.get(f"/api/executions/{execution_id}/configuration")
        assert configuration.status_code == 200, configuration.text
        configuration_body = configuration.json()
        assert set(configuration_body) >= {"execution_id", "status", "phase", "requests"}
        assert isinstance(configuration_body["requests"], list)

        history = client.get(f"/api/executions/{execution_id}/history")
        assert history.status_code == 200, history.text
        assert set(history.json()) >= {"execution", "events"}
        assert isinstance(history.json()["events"], list)

        cancelled = client.post(
            f"/api/executions/{execution_id}/cancel",
            headers={"X-CSRF-Token": csrf},
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "Cancelled"

        repeated = client.post(
            f"/api/executions/{execution_id}/cancel",
            headers={"X-CSRF-Token": csrf},
        )
        assert repeated.status_code == 200
        assert repeated.json()["status"] == "Cancelled"
        assert client.get("/api/worker").json() == {"status": "idle"}


def test_busy_worker_response_exposes_current_issue_and_phase(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        csrf = _login(client)
        headers = {"X-CSRF-Token": csrf}

        first = client.post("/api/executions", json=_launch_payload("ABC-1"), headers=headers)
        assert first.status_code == 201, first.text

        busy = client.post("/api/executions", json=_launch_payload("ABC-2"), headers=headers)
        assert busy.status_code == 409
        error = busy.json()["error"]
        assert error["code"] == "worker_busy"
        assert error["details"]["jira_issue_key"] == "ABC-1"
        assert error["details"]["phase"]

        # A busy launch is rejected; no queued Execution record is created.
        listing = client.get("/api/executions")
        assert len(listing.json()["executions"]) == 1

        worker = client.get("/api/worker").json()
        assert worker["status"] == "busy"
        assert worker["execution"]["jira_issue_key"] == "ABC-1"

        client.post(
            f"/api/executions/{first.json()['execution_id']}/cancel",
            headers=headers,
        )


def test_monitor_data_is_owner_authorized(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        _login(client)
        other = make_execution_record(owner="bob")
        JsonExecutionStore(app.state.storage).create(other)

        paths = (
            f"/api/executions/{other.execution_id}",
            f"/api/executions/{other.execution_id}/history",
            f"/api/executions/{other.execution_id}/init",
            f"/api/executions/{other.execution_id}/plan",
            f"/api/executions/{other.execution_id}/publication",
            f"/api/executions/{other.execution_id}/configuration",
        )
        for path in paths:
            response = client.get(path)
            assert response.status_code == 404, (path, response.text)
            assert response.json()["error"]["code"] == "execution_not_found"

        assert client.get("/api/executions").json()["executions"] == []


def test_unavailable_llm_disables_launch_but_history_remains_readable(
    tmp_path: Path,
) -> None:
    app = create_app(
        _settings(tmp_path),
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(),
    )
    app.state.llm_readiness = FakeReadiness("unavailable", "The LLM endpoint is unreachable.")

    with TestClient(app) as client:
        readiness = client.get("/api/readiness")
        assert readiness.status_code == 200
        readiness_body = readiness.json()
        assert readiness_body["execution_launch"]["status"] == "disabled"
        assert readiness_body["integrations"]["llm"]["status"] == "unavailable"
        assert "unreachable" in readiness_body["integrations"]["llm"]["reason"]

        csrf = _login(client)
        launched = client.post(
            "/api/executions",
            json=_launch_payload(),
            headers={"X-CSRF-Token": csrf},
        )
        assert launched.status_code == 409
        assert launched.json()["error"]["code"] == "llm_unavailable"

        # History and reports remain readable while new launches are disabled.
        record = make_execution_record(owner="local-user", status=ExecutionStatus.COMPLETED)
        JsonExecutionStore(app.state.storage).create(record)
        JsonExecutionHistory(app.state.storage).append(record, "status_changed")

        listing = client.get("/api/executions")
        assert listing.status_code == 200
        assert [item["execution_id"] for item in listing.json()["executions"]] == [
            record.execution_id
        ]
        history = client.get(f"/api/executions/{record.execution_id}/history")
        assert history.status_code == 200
        assert history.json()["events"]


def test_history_survives_workspace_cleanup(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        _login(client)
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        record = make_execution_record(owner="local-user", status=ExecutionStatus.COMPLETED)
        record.workspace_path = str(workspace)
        record.task_branch = "feature/ABC-1"
        record.base_commit_sha = "a" * 40
        JsonExecutionStore(app.state.storage).create(record)
        JsonExecutionHistory(app.state.storage).append(record, "status_changed")

        shutil.rmtree(workspace)
        assert not workspace.exists()

        listing = client.get("/api/executions")
        assert listing.status_code == 200
        assert [item["execution_id"] for item in listing.json()["executions"]] == [
            record.execution_id
        ]

        detail = client.get(f"/api/executions/{record.execution_id}")
        assert detail.status_code == 200
        assert detail.json()["workspace_path"] == str(workspace)

        history = client.get(f"/api/executions/{record.execution_id}/history")
        assert history.status_code == 200
        assert history.json()["events"]


class _FakeConfigurationService:
    def __init__(self, request: ConfigurationRequest) -> None:
        self.request = request

    def requests_for_execution(self, *, owner_key: str, execution_id: str):
        return [self.request]

    def submit(self, **_: object) -> ConfigurationRequest:
        raise AssertionError("The UI contract test must not submit values.")


def test_configuration_secret_contract_is_metadata_only(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        _login(client)
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        record = make_execution_record(owner="local-user")
        record.workspace_path = str(workspace)
        JsonExecutionStore(app.state.storage).create(record)

        now = datetime(2026, 1, 1, tzinfo=UTC)
        request = ConfigurationRequest(
            request_id=uuid.uuid4().hex,
            execution_id=record.execution_id,
            owner_key="local-user",
            target_file=".env",
            template_file=".env.example",
            reason="The workflow needs credentials.",
            fields=[
                ConfigField(name="API_KEY", secret=True, has_value=True),
                ConfigField(name="LOG_LEVEL", required=False),
            ],
            status=RequestStatus.PENDING,
            created_at=now,
            updated_at=now,
            secret_bearing=True,
        )
        app.state.configuration = _FakeConfigurationService(request)

        response = client.get(f"/api/executions/{record.execution_id}/configuration")
        assert response.status_code == 200, response.text
        parameters = response.json()["requests"][0]["parameters"]
        secret = parameters[0]
        assert secret["name"] == "API_KEY"
        assert secret["secret"] is True
        assert secret["input_type"] == "password"
        assert secret["has_value"] is True
        assert "value" not in secret
        assert CANARY not in response.text
