"""Execution API tests: auth, CSRF, ownership, busy responses, and History."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.execution.store import JsonExecutionStore
from code_factory.integrations.errors import IntegrationNotConnected
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from tests.fakes import (
    FakeAgentWorkflow,
    FakeCredentialProvider,
    FakeGitRunner,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
    make_execution_record,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
    )


@pytest.fixture
def execution_app(tmp_path: Path):
    app = create_app(
        _settings(tmp_path),
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        jira_issue_status=FakeJiraIssueStatus(),
        jira_issue_details=FakeJiraIssueDetails(),
    )
    app.state.llm_readiness = FakeReadiness()
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, app=app)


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


def test_worker_requires_authentication(execution_app) -> None:
    response = execution_app.client.get("/api/worker")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"


def test_launch_requires_csrf(execution_app) -> None:
    _login(execution_app.client)

    response = execution_app.client.post("/api/executions", json=_launch_payload())

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_failed"


def test_launch_status_history_and_cancel(execution_app) -> None:
    client = execution_app.client
    csrf = _login(client)

    launched = client.post(
        "/api/executions",
        json=_launch_payload(),
        headers={"X-CSRF-Token": csrf},
    )
    assert launched.status_code == 201, launched.text
    body = launched.json()
    execution_id = body["execution_id"]
    assert body["status"] == "Running"
    assert body["phase"] == "plan_ready"
    assert body["task_branch"] == "feature/ABC-1"
    assert body["init_status"] == "completed"
    assert body["plan_status"] == "valid"
    assert body["plan_revision"] == 1
    assert body["plan_id"]
    assert body["base_commit_sha"] == "a" * 40
    assert "fake-github-token" not in launched.text

    worker = client.get("/api/worker")
    assert worker.status_code == 200
    assert worker.json()["status"] == "busy"
    assert worker.json()["execution"]["jira_issue_key"] == "ABC-1"

    listing = client.get("/api/executions")
    assert listing.status_code == 200
    assert [item["execution_id"] for item in listing.json()["executions"]] == [execution_id]

    detail = client.get(f"/api/executions/{execution_id}")
    assert detail.status_code == 200
    assert detail.json()["execution_id"] == execution_id

    history = client.get(f"/api/executions/{execution_id}/history")
    assert history.status_code == 200
    event_types = {event["event_type"] for event in history.json()["events"]}
    assert {
        "execution_created",
        "branch_selected",
        "workspace_provisioned",
        "init_started",
        "init_completed",
        "planning_started",
        "plan_ready",
    } <= event_types

    init = client.get(f"/api/executions/{execution_id}/init")
    assert init.status_code == 200, init.text
    assert init.json()["execution_id"] == execution_id
    assert init.json()["status"] == "completed"
    assert init.json()["profile_last_updated"] is not None

    plan = client.get(f"/api/executions/{execution_id}/plan")
    assert plan.status_code == 200, plan.text
    assert plan.json()["execution_id"] == execution_id
    assert plan.json()["revision"] == 1
    assert plan.json()["status"] == "valid"
    assert plan.json()["plan"]["task"]["jira_issue_key"] == "ABC-1"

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


def test_busy_and_duplicate_launches_return_409(execution_app) -> None:
    client = execution_app.client
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf}

    first = client.post("/api/executions", json=_launch_payload(), headers=headers)
    assert first.status_code == 201
    execution_id = first.json()["execution_id"]

    busy = client.post("/api/executions", json=_launch_payload("ABC-2"), headers=headers)
    assert busy.status_code == 409
    assert busy.json()["error"]["code"] == "worker_busy"
    assert busy.json()["error"]["details"]["jira_issue_key"] == "ABC-1"

    duplicate = client.post("/api/executions", json=_launch_payload(), headers=headers)
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "duplicate_execution"

    assert len(client.get("/api/executions").json()["executions"]) == 1
    client.post(f"/api/executions/{execution_id}/cancel", headers=headers)


def test_cross_user_execution_access_is_denied(execution_app) -> None:
    client = execution_app.client
    csrf = _login(client)
    store = JsonExecutionStore(execution_app.app.state.storage)
    bob_record = make_execution_record(owner="bob", now=datetime(2026, 1, 1, tzinfo=UTC))
    store.create(bob_record)

    detail = client.get(f"/api/executions/{bob_record.execution_id}")
    assert detail.status_code == 404

    init = client.get(f"/api/executions/{bob_record.execution_id}/init")
    assert init.status_code == 404

    plan = client.get(f"/api/executions/{bob_record.execution_id}/plan")
    assert plan.status_code == 404

    workflow = client.get(f"/api/executions/{bob_record.execution_id}/workflow")
    assert workflow.status_code == 404

    cancelled = client.post(
        f"/api/executions/{bob_record.execution_id}/cancel",
        headers={"X-CSRF-Token": csrf},
    )
    assert cancelled.status_code == 404

    history = client.get(f"/api/executions/{bob_record.execution_id}/history")
    assert history.status_code == 404

    assert client.get("/api/executions").json()["executions"] == []


def test_workflow_result_route_is_owner_authorized(tmp_path: Path) -> None:
    app = create_app(
        _settings(tmp_path),
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        agent_workflow=FakeAgentWorkflow(store_record=True),  # type: ignore[arg-type]
        jira_issue_status=FakeJiraIssueStatus(),
        jira_issue_details=FakeJiraIssueDetails(),
    )
    app.state.llm_readiness = FakeReadiness()
    with TestClient(app) as client:
        csrf = _login(client)
        launched = client.post(
            "/api/executions",
            json=_launch_payload(),
            headers={"X-CSRF-Token": csrf},
        )
        assert launched.status_code == 201, launched.text
        execution_id = launched.json()["execution_id"]
        assert launched.json()["status"] == "Completed"
        assert launched.json()["phase"] == "completed"

        workflow = client.get(f"/api/executions/{execution_id}/workflow")
        assert workflow.status_code == 200, workflow.text
        body = workflow.json()
        assert body["execution_id"] == execution_id
        assert body["status"] == "completed"
        assert body["stages"]

        assert client.get("/api/worker").json() == {"status": "idle"}


def test_workflow_result_is_not_found_before_a_workflow_runs(
    execution_app,
) -> None:
    client = execution_app.client
    csrf = _login(client)
    launched = client.post(
        "/api/executions",
        json=_launch_payload(),
        headers={"X-CSRF-Token": csrf},
    )
    assert launched.status_code == 201, launched.text
    execution_id = launched.json()["execution_id"]
    assert launched.json()["phase"] == "plan_ready"

    workflow = client.get(f"/api/executions/{execution_id}/workflow")
    assert workflow.status_code == 404
    assert workflow.json()["error"]["code"] == "workflow_not_found"

    client.post(
        f"/api/executions/{execution_id}/cancel",
        headers={"X-CSRF-Token": csrf},
    )


def test_invalid_launch_input_returns_422(execution_app) -> None:
    client = execution_app.client
    csrf = _login(client)

    response = client.post(
        "/api/executions",
        json=_launch_payload("not-a-key"),
        headers={"X-CSRF-Token": csrf},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_launch_request"
    assert client.get("/api/executions").json()["executions"] == []


def test_unconnected_github_prevents_launch(tmp_path: Path) -> None:
    app = create_app(
        _settings(tmp_path),
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(error=IntegrationNotConnected("Not connected.")),
    )
    with TestClient(app) as client:
        csrf = _login(client)
        response = client.post(
            "/api/executions",
            json=_launch_payload(),
            headers={"X-CSRF-Token": csrf},
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "github_not_connected"


def test_launch_is_rejected_when_the_jira_issue_is_in_review(tmp_path: Path) -> None:
    app = create_app(
        _settings(tmp_path),
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        jira_issue_status=FakeJiraIssueStatus("In Review"),
    )
    app.state.llm_readiness = FakeReadiness()
    with TestClient(app) as client:
        csrf = _login(client)
        response = client.post(
            "/api/executions",
            json=_launch_payload(),
            headers={"X-CSRF-Token": csrf},
        )

        assert response.status_code == 409
        error = response.json()["error"]
        assert error["code"] == "jira_status_not_launchable"
        assert error["details"]["status"] == "In Review"
        assert error["details"]["blocked_statuses"] == ["Done", "In Review"]
        assert client.get("/api/executions").json()["executions"] == []
        assert client.get("/api/worker").json() == {"status": "idle"}


def test_launch_uses_the_jira_ticket_text_not_the_request_summary(tmp_path: Path) -> None:
    app = create_app(
        _settings(tmp_path),
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        jira_issue_status=FakeJiraIssueStatus("In Progress"),
        jira_issue_details=FakeJiraIssueDetails(),
    )
    app.state.llm_readiness = FakeReadiness()
    with TestClient(app) as client:
        csrf = _login(client)
        response = client.post(
            "/api/executions",
            json={
                "jira_issue_key": "CALC-6",
                "repository": {"owner": "org", "name": "repo"},
                "jira_issue_summary": "WRONG TICKET TEXT",
            },
            headers={"X-CSRF-Token": csrf},
        )

    assert response.status_code == 201, response.text
    body = response.json()
    summary = body["jira_issue_summary"]
    assert summary.startswith("Implement addition")
    assert "Add + and = with operand state." in summary
    assert "WRONG TICKET TEXT" not in summary
    assert body["jira_issue_title"] == "Implement addition"


def test_unavailable_llm_prevents_launch(execution_app) -> None:
    client = execution_app.client
    csrf = _login(client)
    execution_app.app.state.llm_readiness = FakeReadiness(
        "unknown", "The capability check has not completed."
    )

    response = client.post(
        "/api/executions",
        json=_launch_payload(),
        headers={"X-CSRF-Token": csrf},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "llm_unavailable"
    assert response.json()["error"]["details"]["status"] == "unknown"
    assert client.get("/api/executions").json()["executions"] == []
    assert client.get("/api/worker").json() == {"status": "idle"}
