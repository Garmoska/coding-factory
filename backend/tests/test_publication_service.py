"""Publication service and Runtime integration: Git first, Jira separately."""

from __future__ import annotations

from pathlib import Path

import pytest

from code_factory.execution.models import ExecutionStatus
from code_factory.execution.service import ExecutionServiceError
from code_factory.integrations.errors import IntegrationNotConnected
from code_factory.integrations.mcp.tools import TransitionOption
from code_factory.publication.git_publisher import GitPublisher
from code_factory.publication.jira_publisher import JiraPublisher
from code_factory.publication.service import (
    ExecutionPublicationContext,
    PublicationService,
)
from code_factory.publication.store import JsonPublicationStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.redaction import SecretRedactor
from code_factory.workflow.service import WorkflowStage
from code_factory.workspace.git import GitError
from tests.fakes import (
    FakeAgentWorkflow,
    FakeGitRunner,
    FakeJiraAdapter,
    FakeJiraIssueDetails,
    FakePlannerService,
    build_execution_harness,
    launch_execution_with_planning,
)

REVIEW = TransitionOption(id="31", name="Move to Review", target_status="In Review")
ON_HOLD = TransitionOption(id="41", name="Set On Hold", target_status="On Hold")


def stages() -> list[WorkflowStage]:
    return [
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
    ]


def make_publication(
    tmp_path: Path,
    git: FakeGitRunner,
    jira: FakeJiraAdapter,
) -> PublicationService:
    store = JsonPublicationStore(JsonFileStorage(tmp_path / "publications"))
    redactor = SecretRedactor()
    return PublicationService(
        GitPublisher(
            git,
            store,
            redactor=redactor,
            sleep=lambda _seconds: None,
        ),
        JiraPublisher(
            jira,
            store,
            sleep=lambda _seconds: None,
        ),
        store,
        redactor=redactor,
    )


def harness(
    tmp_path: Path,
    *,
    git: FakeGitRunner,
    jira: FakeJiraAdapter,
    workflow: FakeAgentWorkflow,
    jira_issue_details=None,
):
    publication = make_publication(tmp_path, git, jira)
    return build_execution_harness(
        tmp_path,
        git=git,
        planner_service=FakePlannerService(),
        agent_workflow=workflow,
        publication=publication,
        jira_issue_details=jira_issue_details,
    )


async def test_success_publishes_git_then_jira(tmp_path: Path) -> None:
    git = FakeGitRunner(
        status_output=" M app.py\x00",
        staged=("app.py", "CODE_FACTORY.md"),
        staged_diff_text="+done\n",
    )
    jira = FakeJiraAdapter(transitions=[REVIEW])
    manager_harness = harness(
        tmp_path,
        git=git,
        jira=jira,
        workflow=FakeAgentWorkflow(status="completed", stages=stages()),
    )

    record = await launch_execution_with_planning(manager_harness)

    assert record.status is ExecutionStatus.COMPLETED
    assert record.phase == "completed"
    assert record.git_publication is not None
    assert record.git_publication["status"] == "published"
    assert record.git_publication["commit_sha"] == "c" * 40
    assert record.jira_publication is not None
    assert record.jira_publication["status"] == "succeeded"
    assert len(git.commits) == 1
    assert git.publish_pushes == ["feature/ABC-1"]
    assert len(jira.comments) == 1
    assert "feature/ABC-1" in jira.comments[0][2]
    assert "cccccccc" in jira.comments[0][2]
    assert "Tests: passed" in jira.comments[0][2]
    assert jira.transition_calls[0][2] == "31"
    assert manager_harness.worker.observe() is None

    separate = manager_harness.manager.publication_for_user("alice", record.execution_id)
    assert set(separate) == {"execution_id", "git", "jira"}
    assert separate["git"]["status"] == "published"


async def test_git_failure_blocks_jira_publication(tmp_path: Path) -> None:
    git = FakeGitRunner(
        status_output=" M app.py\x00",
        push_errors=[GitError("Git command failed.", stderr="Authentication failed")],
    )
    jira = FakeJiraAdapter(transitions=[REVIEW])
    manager_harness = harness(
        tmp_path,
        git=git,
        jira=jira,
        workflow=FakeAgentWorkflow(status="completed", stages=stages()),
    )

    with pytest.raises(ExecutionServiceError) as error:
        await launch_execution_with_planning(manager_harness)

    assert error.value.code == "git_push_auth_failed"
    record = manager_harness.manager.get_for_user("alice", error.value.details["execution_id"])
    assert record.status is ExecutionStatus.FAILED
    assert record.git_publication is not None
    assert record.git_publication["status"] == "failed"
    assert record.jira_publication is None
    assert jira.comments == []
    assert manager_harness.worker.observe() is None


async def test_jira_failure_after_push_keeps_git_published(tmp_path: Path) -> None:
    git = FakeGitRunner(status_output=" M app.py\x00")
    jira = FakeJiraAdapter(
        transitions=[REVIEW],
        comment_error=IntegrationNotConnected("Not connected."),
    )
    manager_harness = harness(
        tmp_path,
        git=git,
        jira=jira,
        workflow=FakeAgentWorkflow(status="completed", stages=stages()),
    )

    record = await launch_execution_with_planning(manager_harness)

    assert record.status is ExecutionStatus.COMPLETED
    assert record.git_publication is not None
    assert record.git_publication["status"] == "published"
    assert record.jira_publication is not None
    assert record.jira_publication["status"] == "failed"
    assert record.jira_publication["next_action"] == "retry_jira_publication"
    assert git.publish_pushes == ["feature/ABC-1"]

    retried = await manager_harness.manager.retry_jira_publication("alice", record.execution_id)

    assert retried["jira"]["status"] == "succeeded"
    assert len(git.publish_pushes) == 1
    assert len(jira.comments) == 2


async def test_configuration_failure_posts_on_hold(tmp_path: Path) -> None:
    git = FakeGitRunner()
    jira = FakeJiraAdapter(transitions=[ON_HOLD])
    manager_harness = harness(
        tmp_path,
        git=git,
        jira=jira,
        workflow=FakeAgentWorkflow(
            status="failed",
            error={
                "code": "configuration_unavailable",
                "message": "No configuration template exists.",
            },
        ),
    )

    with pytest.raises(ExecutionServiceError) as error:
        await launch_execution_with_planning(manager_harness)

    assert error.value.code == "configuration_unavailable"
    assert len(jira.comments) == 1
    assert "could not complete" in jira.comments[0][2]
    assert jira.transition_calls[0][2] == "41"
    record = manager_harness.manager.get_for_user("alice", error.value.details["execution_id"])
    assert record.status is ExecutionStatus.FAILED
    assert record.jira_publication is not None
    assert record.jira_publication["status"] == "succeeded"
    assert record.git_publication is None


async def test_workflow_failure_posts_comment_only_failure_report(tmp_path: Path) -> None:
    git = FakeGitRunner()
    jira = FakeJiraAdapter(transitions=[ON_HOLD])
    manager_harness = harness(
        tmp_path,
        git=git,
        jira=jira,
        workflow=FakeAgentWorkflow(
            status="failed",
            error={
                "code": "review_attempts_exhausted",
                "message": "The Reviewer rejected the implementation after 5 attempts.",
            },
            blocking_findings=[
                {
                    "severity": "high",
                    "location": "src/app.py",
                    "issue": "The value is wrong.",
                    "correction": "Fix it.",
                }
            ],
            review_rounds=5,
        ),
    )

    with pytest.raises(ExecutionServiceError) as error:
        await launch_execution_with_planning(manager_harness)

    execution_id = error.value.details["execution_id"]
    assert len(jira.comments) == 1
    comment = jira.comments[0][2]
    assert "Code Factory attempt failed." in comment
    assert "review_attempts_exhausted" in comment
    assert "The Reviewer rejected the implementation after 5 attempts." in comment
    assert execution_id in comment
    assert "The value is wrong." in comment
    assert jira.list_calls == []
    assert jira.transition_calls == []
    record = manager_harness.manager.get_for_user("alice", execution_id)
    assert record.status is ExecutionStatus.FAILED
    assert record.jira_publication is not None
    assert record.jira_publication["status"] == "succeeded"
    assert record.jira_publication["mode"] == "comment_only"


async def test_cancelled_workflow_posts_no_jira_comment(tmp_path: Path) -> None:
    git = FakeGitRunner()
    jira = FakeJiraAdapter(transitions=[ON_HOLD])
    manager_harness = harness(
        tmp_path,
        git=git,
        jira=jira,
        workflow=FakeAgentWorkflow(status="cancelled"),
    )

    with pytest.raises(ExecutionServiceError) as error:
        await launch_execution_with_planning(manager_harness)

    execution_id = error.value.details["execution_id"]
    assert jira.comments == []
    record = manager_harness.manager.get_for_user("alice", execution_id)
    assert record.status is ExecutionStatus.CANCELLED
    assert record.jira_publication is None


async def test_blocked_comment_uses_the_issue_title_not_the_description(tmp_path: Path) -> None:
    git = FakeGitRunner()
    jira = FakeJiraAdapter(transitions=[ON_HOLD])
    manager_harness = harness(
        tmp_path,
        git=git,
        jira=jira,
        workflow=FakeAgentWorkflow(
            status="failed",
            error={
                "code": "configuration_unavailable",
                "message": "No configuration template exists.",
            },
        ),
        jira_issue_details=FakeJiraIssueDetails(),
    )

    with pytest.raises(ExecutionServiceError):
        await launch_execution_with_planning(manager_harness)

    comment = jira.comments[0][2]
    assert "Summary: Implement addition" in comment
    assert "Add + and = with operand state." not in comment


async def test_blocked_publication_exception_is_recorded(tmp_path: Path) -> None:
    git = FakeGitRunner()
    jira = FakeJiraAdapter(transitions=[ON_HOLD])

    async def boom(*_args, **_kwargs):
        raise RuntimeError("MCP transport exploded.")

    jira.add_comment = boom  # type: ignore[method-assign]
    manager_harness = harness(
        tmp_path,
        git=git,
        jira=jira,
        workflow=FakeAgentWorkflow(
            status="failed",
            error={
                "code": "unsupported_config_format",
                "message": "The configuration file 'tests/test_app.py' uses an unsupported format.",
            },
        ),
    )

    with pytest.raises(ExecutionServiceError) as error:
        await launch_execution_with_planning(manager_harness)

    record = manager_harness.manager.get_for_user("alice", error.value.details["execution_id"])
    assert record.status is ExecutionStatus.FAILED
    assert record.jira_publication is not None
    assert record.jira_publication["status"] == "failed"
    assert record.jira_publication["next_action"] == "retry_jira_publication"

    store = JsonPublicationStore(JsonFileStorage(tmp_path / "publications"))
    stored = store.get_jira(record.execution_id)
    assert stored is not None
    assert stored.status.value == "failed"


def test_blocked_publication_fallback_record_is_persisted(tmp_path: Path) -> None:
    git = FakeGitRunner()
    jira = FakeJiraAdapter(transitions=[ON_HOLD])
    publication = make_publication(tmp_path, git, jira)
    store = JsonPublicationStore(JsonFileStorage(tmp_path / "publications"))
    context = ExecutionPublicationContext(
        execution_id="e" * 32,
        owner_key="alice",
        jira_issue_key="ABC-1",
        jira_issue_summary="Fix it",
        branch="feature/ABC-1",
        clone_url="https://github.com/org/repo.git",
        workspace_path=tmp_path,
        base_commit_sha="a" * 40,
    )

    record = publication.record_blocked_failure(
        context=context,
        error_code="unsupported_config_format",
        error_message="The Jira call raised unexpectedly.",
    )

    assert record.status.value == "failed"
    assert record.next_action == "retry_jira_publication"
    assert record.error is not None
    assert record.error["code"] == "jira_publication_error"
    assert record.error["blocked_error_code"] == "unsupported_config_format"
    stored = store.get_jira(context.execution_id)
    assert stored is not None
    assert stored.status.value == "failed"
    assert stored.error is not None
    assert stored.error["blocked_error_code"] == "unsupported_config_format"


async def test_retry_requires_git_publication(tmp_path: Path) -> None:
    git = FakeGitRunner()
    jira = FakeJiraAdapter(transitions=[REVIEW])
    manager_harness = harness(
        tmp_path,
        git=git,
        jira=jira,
        workflow=FakeAgentWorkflow(
            status="failed",
            error={"code": "agent_workflow_failed", "message": "boom"},
        ),
    )

    with pytest.raises(ExecutionServiceError):
        await launch_execution_with_planning(manager_harness)
    record = manager_harness.manager.list_for_user("alice")[0]

    with pytest.raises(ExecutionServiceError) as error:
        await manager_harness.manager.retry_jira_publication("alice", record.execution_id)
    assert error.value.code == "git_not_published"
