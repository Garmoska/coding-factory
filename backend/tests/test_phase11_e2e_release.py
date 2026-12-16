"""Phase 11 end-to-end release scenarios.

These tests exercise the real Runtime orchestration and real local Git against a
bare repository. Only external boundaries (the LLM planner/agents and Jira) are
deterministic doubles. No network, Jira, GitHub, or production storage is used.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.execution.models import ExecutionStatus
from code_factory.execution.service import ExecutionServiceError
from code_factory.integrations.mcp.tools import TransitionOption
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from code_factory.publication.git_publisher import GitPublisher
from code_factory.publication.jira_publisher import JiraPublisher
from code_factory.publication.service import PublicationService
from code_factory.publication.store import JsonPublicationStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.redaction import SecretRedactor
from code_factory.workflow.service import WorkflowResult, WorkflowStage
from code_factory.workspace.git import GitCliRunner
from tests.fakes import (
    FakeCredentialProvider,
    FakeJiraAdapter,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
    build_execution_harness,
    launch_execution_with_planning,
)

ISSUE = "ABC-1"
BRANCH = "feature/ABC-1"
REVIEW = TransitionOption(id="31", name="Move to Review", target_status="In Review")


def git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def make_local_remote(tmp_path: Path) -> Path:
    """Create a bare remote at <remotes>/org/repo.git with main and the task branch."""
    remote = tmp_path / "remotes" / "org" / "repo.git"
    remote.mkdir(parents=True)
    git(remote, "init", "--bare")

    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init")
    git(seed, "config", "user.name", "Test User")
    git(seed, "config", "user.email", "test@example.com")
    (seed / "README.md").write_text("# Demo repository\n", encoding="utf-8")
    (seed / "app.txt").write_text("v1\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-m", "initial")
    git(seed, "branch", "-M", "main")
    git(seed, "checkout", "-b", BRANCH)
    (seed / "feature.txt").write_text("base\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-m", "branch base")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "origin", "main", BRANCH)
    git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
    return remote


def completed_stages() -> tuple[WorkflowStage, ...]:
    return (
        WorkflowStage(
            agent_id="TESTER_AGENT",
            order=2,
            run_id="b" * 32,
            status="completed",
            summary="Tests pass.",
            report_markdown="## Tests\nPassed.",
            structured_result={"tests_passed": True},
            tests_passed=True,
        ),
        WorkflowStage(
            agent_id="REVIEWER_AGENT",
            order=3,
            run_id="d" * 32,
            status="completed",
            summary="Approved.",
            report_markdown="## Review\nApproved.",
            structured_result={"verdict": "approved", "blocking_findings": []},
            review_verdict="approved",
        ),
    )


class WritingWorkflow:
    """A workflow double that writes one real change and completes."""

    def __init__(self) -> None:
        self.calls = 0

    async def run(self, context, *, plan, request_revision=None):
        self.calls += 1
        (context.workspace_path / "feature.txt").write_text(
            "implemented by the workflow\n", encoding="utf-8"
        )
        return WorkflowResult(
            status="completed",
            workflow_id="phase11-e2e-workflow",
            stages=completed_stages(),
            review_rounds=1,
            plan=dict(plan.plan),
            plan_revision=plan.revision,
            blocking_findings=(),
            error=None,
        )

    def get(self, *, user_key: str, execution_id: str):
        return None


class BlockingWorkflow:
    """Write an uncommitted change, then wait until cancellation is requested."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.observed_cancel = False

    async def run(self, context, *, plan, request_revision=None):
        (context.workspace_path / "uncommitted.txt").write_text(
            "keep this local change\n", encoding="utf-8"
        )
        self.started.set()
        while not (context.cancellation is not None and context.cancellation.is_cancelled):
            await asyncio.sleep(0.01)
        self.observed_cancel = True
        return WorkflowResult(
            status="cancelled",
            workflow_id="phase11-cancel-workflow",
            stages=(),
            review_rounds=0,
            plan=dict(plan.plan),
            plan_revision=plan.revision,
            blocking_findings=(),
            error={"code": "cancelled", "message": "The Execution was cancelled."},
        )


class LocalRemoteGitRunner(GitCliRunner):
    """Real Git CLI with the GitHub-style clone URL mapped to a local bare remote."""

    def __init__(self, remote: Path) -> None:
        super().__init__("git")
        self._remote = str(remote)

    def ls_remote(self, clone_url, *, env_overrides=None, cancellation=None):
        return super().ls_remote(
            self._remote, env_overrides=env_overrides, cancellation=cancellation
        )

    def clone(self, *, clone_url, branch, destination, env_overrides=None, cancellation=None):
        return super().clone(
            clone_url=self._remote,
            branch=branch,
            destination=destination,
            env_overrides=env_overrides,
            cancellation=cancellation,
        )

    def remote_branch_sha(self, clone_url, branch, *, env_overrides=None, cancellation=None):
        return super().remote_branch_sha(
            self._remote, branch, env_overrides=env_overrides, cancellation=cancellation
        )


def make_publication(
    tmp_path: Path,
    runner: GitCliRunner,
    jira: FakeJiraAdapter,
) -> PublicationService:
    store = JsonPublicationStore(JsonFileStorage(tmp_path / "publications"))
    redactor = SecretRedactor()
    return PublicationService(
        GitPublisher(runner, store, redactor=redactor, sleep=lambda _seconds: None),
        JiraPublisher(jira, store, sleep=lambda _seconds: None),
        store,
        redactor=redactor,
    )


def settings_for(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
    )


async def test_full_ticket_to_publication_end_to_end(tmp_path: Path) -> None:
    remote = make_local_remote(tmp_path)
    runner = GitCliRunner("git")
    jira = FakeJiraAdapter(transitions=[REVIEW])
    workflow = WritingWorkflow()
    publication = make_publication(tmp_path, runner, jira)
    harness = build_execution_harness(
        tmp_path,
        git=runner,  # type: ignore[arg-type]
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        agent_workflow=workflow,  # type: ignore[arg-type]
        publication=publication,
        clone_base_url=(tmp_path / "remotes").as_posix(),
    )

    record = await launch_execution_with_planning(harness)

    assert record.status is ExecutionStatus.COMPLETED
    assert record.phase == "completed"
    assert record.git_publication is not None
    assert record.git_publication["status"] == "published"
    assert record.jira_publication is not None
    assert record.jira_publication["status"] == "succeeded"
    assert record.base_commit_sha
    assert record.git_publication["base_commit_sha"] == record.base_commit_sha

    commit_sha = record.git_publication["commit_sha"]
    assert commit_sha
    assert git(remote, "rev-parse", BRANCH).strip() == commit_sha
    # Two seeded commits plus exactly one Runtime commit.
    assert git(remote, "rev-list", "--count", BRANCH).strip() == "3"
    assert git(remote, "show", f"{BRANCH}:feature.txt") == "implemented by the workflow\n"
    assert "Last Updated" in git(remote, "show", f"{BRANCH}:CODE_FACTORY.md")

    # Jira received one comment and one Review transition, as the user.
    assert len(jira.comments) == 1
    comment = jira.comments[0][2]
    assert BRANCH in comment
    assert commit_sha in comment
    assert "Tests: passed" in comment
    assert jira.transition_calls and jira.transition_calls[0][:3] == ("alice", ISSUE, "31")

    # The Worker is released and History survives for the owner.
    assert harness.worker.observe() is None
    history_record, events = harness.manager.history_for_user("alice", record.execution_id)
    event_types = [event["event_type"] for event in events]
    assert "workspace_provisioned" in event_types
    assert "init_completed" in event_types
    assert "agent_workflow_completed" in event_types
    assert "git_published" in event_types


async def test_api_launch_reaches_publication_and_monitor(tmp_path: Path) -> None:
    remote = make_local_remote(tmp_path)
    runner = LocalRemoteGitRunner(remote)
    jira = FakeJiraAdapter(transitions=[REVIEW])
    publication = make_publication(tmp_path, runner, jira)
    app = create_app(
        settings_for(tmp_path),
        git_runner=runner,
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        agent_workflow=WritingWorkflow(),  # type: ignore[arg-type]
        publication=publication,
        jira_issue_status=FakeJiraIssueStatus(),
        jira_issue_details=FakeJiraIssueDetails(),
    )
    app.state.llm_readiness = FakeReadiness()

    with TestClient(app) as client:
        login = client.post("/api/auth/local-login")
        assert login.status_code == 200, login.text
        csrf = login.json()["csrf_token"]

        launched = client.post(
            "/api/executions",
            headers={"X-CSRF-Token": csrf},
            json={
                "jira_issue_key": ISSUE,
                "repository": {"owner": "org", "name": "repo"},
                "source_branch": BRANCH,
            },
        )
        assert launched.status_code == 201, launched.text
        body = launched.json()
        execution_id = body["execution_id"]
        assert body["status"] == "Completed"
        assert body["phase"] == "completed"

        detail = client.get(f"/api/executions/{execution_id}")
        assert detail.status_code == 200
        assert detail.json()["status"] == "Completed"

        publication_view = client.get(f"/api/executions/{execution_id}/publication")
        assert publication_view.status_code == 200
        published = publication_view.json()
        assert published["git"]["status"] == "published"
        assert published["jira"]["status"] == "succeeded"

        history = client.get(f"/api/executions/{execution_id}/history")
        assert history.status_code == 200
        event_types = {event["event_type"] for event in history.json()["events"]}
        assert "git_published" in event_types
        assert "jira_publication_succeeded" in event_types

        assert client.get("/api/worker").json() == {"status": "idle"}
        assert len(jira.comments) == 1


async def test_cancellation_during_development_preserves_uncommitted_changes(
    tmp_path: Path,
) -> None:
    workflow = BlockingWorkflow()
    harness = build_execution_harness(
        tmp_path,
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        agent_workflow=workflow,  # type: ignore[arg-type]
    )

    launch = asyncio.create_task(launch_execution_with_planning(harness))
    await asyncio.wait_for(workflow.started.wait(), timeout=10)
    record = harness.store.list_all()[0]
    harness.manager.cancel("alice", record.execution_id)

    with pytest.raises(ExecutionServiceError) as error:
        await launch
    assert error.value.code == "execution_cancelled"
    assert workflow.observed_cancel

    cancelled = harness.manager.get_for_user("alice", record.execution_id)
    assert cancelled.status is ExecutionStatus.CANCELLED
    workspace = harness.workspace.workspace_path("alice", record.execution_id)
    assert (workspace / "uncommitted.txt").read_text(encoding="utf-8") == (
        "keep this local change\n"
    )
    # Cancellation never commits or publishes.
    assert harness.git.commits == []
    assert harness.git.publish_pushes == []
    assert cancelled.git_publication is None
    assert harness.worker.observe() is None
