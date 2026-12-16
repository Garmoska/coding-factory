"""Publication API: auth, CSRF, separate states, and the safe Jira retry."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.integrations.errors import IntegrationNotConnected
from code_factory.integrations.mcp.tools import TransitionOption
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from code_factory.publication.git_publisher import GitPublisher
from code_factory.publication.jira_publisher import JiraPublisher
from code_factory.publication.service import PublicationService
from code_factory.publication.store import JsonPublicationStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.redaction import SecretRedactor
from code_factory.workflow.service import WorkflowStage
from tests.fakes import (
    FakeAgentWorkflow,
    FakeCredentialProvider,
    FakeGitRunner,
    FakeJiraAdapter,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
)

REVIEW = TransitionOption(id="31", name="Move to Review", target_status="In Review")


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
    )


def _publication(tmp_path: Path, git, jira) -> PublicationService:
    store = JsonPublicationStore(JsonFileStorage(tmp_path / "publications"))
    redactor = SecretRedactor()
    return PublicationService(
        GitPublisher(git, store, redactor=redactor, sleep=lambda _s: None),
        JiraPublisher(jira, store, sleep=lambda _s: None),
        store,
        redactor=redactor,
    )


def _stages() -> list[WorkflowStage]:
    return [
        WorkflowStage(
            agent_id="TESTER_AGENT",
            order=1,
            run_id="b" * 32,
            status="completed",
            summary="Tests pass.",
            report_markdown="## Tests\nPassed.",
            structured_result={"tests_passed": True},
            tests_passed=True,
        )
    ]


def _login(client: TestClient) -> str:
    response = client.post("/api/auth/local-login")
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


@pytest.fixture
def publication_app(tmp_path: Path):
    git = FakeGitRunner(status_output=" M app.py\x00")
    jira = FakeJiraAdapter(
        transitions=[REVIEW],
        comment_error=IntegrationNotConnected("Not connected."),
    )
    publication = _publication(tmp_path, git, jira)
    app = create_app(
        _settings(tmp_path),
        git_runner=git,
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        agent_workflow=FakeAgentWorkflow(status="completed", stages=_stages(), store_record=True),  # type: ignore[arg-type]
        publication=publication,
        jira_issue_status=FakeJiraIssueStatus(),
        jira_issue_details=FakeJiraIssueDetails(),
    )
    app.state.llm_readiness = FakeReadiness()
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, app=app, git=git, jira=jira, publication=publication)


def test_publication_requires_authentication(publication_app) -> None:
    response = publication_app.client.get(
        "/api/executions/11111111-1111-1111-1111-111111111111/publication"
    )

    assert response.status_code == 401


def test_jira_retry_requires_csrf(publication_app) -> None:
    csrf = _login(publication_app.client)
    launched = publication_app.client.post(
        "/api/executions",
        json={
            "jira_issue_key": "ABC-1",
            "repository": {"owner": "org", "name": "repo"},
            "source_branch": "feature/ABC-1",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert launched.status_code == 201, launched.text
    execution_id = launched.json()["execution_id"]

    response = publication_app.client.post(f"/api/executions/{execution_id}/publication/jira/retry")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_failed"


def test_publication_states_and_safe_retry(publication_app) -> None:
    csrf = _login(publication_app.client)
    launched = publication_app.client.post(
        "/api/executions",
        json={
            "jira_issue_key": "ABC-1",
            "repository": {"owner": "org", "name": "repo"},
            "source_branch": "feature/ABC-1",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert launched.status_code == 201, launched.text
    body = launched.json()
    execution_id = body["execution_id"]
    assert body["status"] == "Completed"
    assert body["git_publication"]["status"] == "published"
    assert body["jira_publication"]["status"] == "failed"

    publication = publication_app.client.get(f"/api/executions/{execution_id}/publication")
    assert publication.status_code == 200, publication.text
    states = publication.json()
    assert states["git"]["status"] == "published"
    assert states["jira"]["status"] == "failed"
    assert "comment_body" not in states["jira"]

    retried = publication_app.client.post(
        f"/api/executions/{execution_id}/publication/jira/retry",
        headers={"X-CSRF-Token": csrf},
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["jira"]["status"] == "succeeded"
    assert len(publication_app.jira.comments) == 2
    assert len(publication_app.git.publish_pushes) == 1
