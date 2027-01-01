"""Execution lifecycle tests: launch, busy rejection, cancel, recovery, cleanup."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest

from code_factory.execution.models import (
    ExecutionStatus,
    InvalidLaunchRequest,
)
from code_factory.execution.service import (
    MAX_JIRA_TASK_TEXT_CHARS,
    TASK_TEXT_TRUNCATION_MARKER,
    ExecutionManager,
    ExecutionServiceError,
    JiraIssueDetails,
)
from code_factory.execution.store import ExecutionStoreError
from code_factory.execution.worker_lock import WorkerLock
from code_factory.integrations.errors import IntegrationNotConnected, UpstreamError
from code_factory.workspace.branches import BranchSelectionError
from code_factory.workspace.git import GitError
from tests.fakes import (
    FakeBranchSelector,
    FakeClock,
    FakeGitRunner,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    build_execution_harness,
    launch_execution,
    launch_execution_with_planning,
    make_execution_record,
)


def _json_text(root: Path) -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in root.rglob("*.json"))


def test_launch_creates_running_execution_and_workspace(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)

    record = launch_execution(harness, token="s3cr3t-token")

    assert record.status is ExecutionStatus.RUNNING
    assert record.phase == "ticket_execution_ready"
    assert record.base_commit_sha == "a" * 40
    assert record.task_branch == "feature/ABC-1"
    assert record.init_status == "completed"
    assert record.workspace_path is not None
    assert Path(record.workspace_path).is_dir()
    assert harness.worker.current() is not None
    assert harness.worker.current().phase == "ticket_execution_ready"
    events = harness.history.list_events(
        user_key="alice",
        jira_issue_key=record.jira_issue_key,
        execution_id=record.execution_id,
    )
    assert {event["event_type"] for event in events} == {
        "execution_created",
        "branch_selected",
        "workspace_provisioned",
        "init_started",
        "init_completed",
    }
    assert len(events) == 5
    assert "s3cr3t-token" not in _json_text(tmp_path / "storage")
    assert "s3cr3t-token" not in str(events)
    assert harness.git.last_env["GIT_CONFIG_VALUE_0"]

    harness.manager.cancel("alice", record.execution_id)


def test_busy_and_duplicate_launches_are_rejected_without_new_record(
    tmp_path: Path,
) -> None:
    harness = build_execution_harness(tmp_path)
    first = launch_execution(harness)

    with pytest.raises(ExecutionServiceError) as busy:
        launch_execution(harness, issue="ABC-2")
    assert busy.value.code == "worker_busy"
    assert busy.value.status_code == 409
    assert busy.value.details is not None
    assert busy.value.details["jira_issue_key"] == "ABC-1"
    assert busy.value.details["phase"] == "ticket_execution_ready"

    with pytest.raises(ExecutionServiceError) as duplicate:
        launch_execution(harness)
    assert duplicate.value.code == "duplicate_execution"
    assert duplicate.value.details is not None
    assert duplicate.value.details["execution_id"] == first.execution_id

    with pytest.raises(ExecutionServiceError) as other_user:
        launch_execution(harness, owner="bob", issue="ABC-3")
    assert other_user.value.code == "worker_busy"
    assert other_user.value.details is None

    assert len(harness.store.list_all()) == 1
    harness.manager.cancel("alice", first.execution_id)


def test_rejected_launch_creates_no_execution(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)

    with pytest.raises(InvalidLaunchRequest):
        launch_execution(harness, issue="not-a-jira-key")
    with pytest.raises(ExecutionServiceError) as no_token:
        launch_execution(harness, token="")
    assert no_token.value.code == "github_not_connected"

    assert harness.store.list_all() == []
    assert harness.worker.observe() is None


@pytest.mark.parametrize("status", ["In Review", "in review", "Done", "donE"])
async def test_launch_rejects_issues_in_non_launchable_states(tmp_path: Path, status: str) -> None:
    provider = FakeJiraIssueStatus(status)
    harness = build_execution_harness(tmp_path, jira_issue_status=provider)

    with pytest.raises(ExecutionServiceError) as excinfo:
        await launch_execution_with_planning(harness, issue="ABC-7")

    error = excinfo.value
    assert error.code == "jira_status_not_launchable"
    assert error.status_code == 409
    assert error.details == {
        "status": status,
        "blocked_statuses": ["Done", "In Review"],
    }
    assert provider.calls == [("alice", "ABC-7")]
    assert harness.store.list_for_owner("alice") == []
    assert harness.worker.current() is None


async def test_launch_proceeds_when_the_issue_status_is_allowed(tmp_path: Path) -> None:
    harness = build_execution_harness(
        tmp_path,
        jira_issue_status=FakeJiraIssueStatus("In Progress"),
    )

    record = await launch_execution_with_planning(harness)

    assert record.status is ExecutionStatus.RUNNING
    assert record.phase == "plan_ready"
    assert harness.worker.current() is not None


async def test_launch_is_blocked_when_atlassian_is_not_connected(tmp_path: Path) -> None:
    harness = build_execution_harness(
        tmp_path,
        jira_issue_status=FakeJiraIssueStatus(error=IntegrationNotConnected("Not connected.")),
    )

    with pytest.raises(ExecutionServiceError) as excinfo:
        await launch_execution_with_planning(harness)

    assert excinfo.value.code == "jira_not_connected"
    assert excinfo.value.status_code == 409
    assert harness.store.list_for_owner("alice") == []
    assert harness.worker.current() is None


@pytest.mark.parametrize(
    "provider",
    [
        FakeJiraIssueStatus(error=UpstreamError("MCP failed.")),
        FakeJiraIssueStatus(status=None),
        FakeJiraIssueStatus(status="   "),
    ],
)
async def test_launch_is_blocked_when_the_status_cannot_be_read(
    tmp_path: Path, provider: FakeJiraIssueStatus
) -> None:
    harness = build_execution_harness(tmp_path, jira_issue_status=provider)

    with pytest.raises(ExecutionServiceError) as excinfo:
        await launch_execution_with_planning(harness)

    assert excinfo.value.code == "jira_status_unavailable"
    assert excinfo.value.status_code == 503
    assert harness.store.list_for_owner("alice") == []
    assert harness.worker.current() is None


async def test_invalid_input_is_rejected_before_the_status_check(tmp_path: Path) -> None:
    provider = FakeJiraIssueStatus()
    harness = build_execution_harness(tmp_path, jira_issue_status=provider)

    with pytest.raises(InvalidLaunchRequest):
        await launch_execution_with_planning(harness, issue="not-a-jira-key")

    assert provider.calls == []
    assert harness.store.list_for_owner("alice") == []


JIRA_TASK_TEXT = (
    "Implement addition\n\n"
    "Issue type: Task · Priority: Medium · Status: In Progress\n\n"
    "## Description\nAdd + and = with operand state."
)


async def test_launch_uses_the_jira_ticket_text(tmp_path: Path) -> None:
    details = FakeJiraIssueDetails()
    harness = build_execution_harness(
        tmp_path,
        jira_issue_status=FakeJiraIssueStatus("In Progress"),
        jira_issue_details=details,
    )

    record = await launch_execution_with_planning(harness)

    assert record.jira_issue_summary == JIRA_TASK_TEXT
    assert record.jira_issue_title == "Implement addition"
    assert details.calls == [("alice", "ABC-1")]
    assert harness.store.list_for_owner("alice") != []


async def test_long_ticket_text_is_cut_at_a_paragraph_boundary_with_a_marker(
    tmp_path: Path,
) -> None:
    sections = [f"## Section {index}\n" + "Grounding fact sentence. " * 40 for index in range(20)]
    description = "\n\n".join(sections)
    assert len(description) > MAX_JIRA_TASK_TEXT_CHARS
    details = FakeJiraIssueDetails(
        summary="Long grounded ticket",
        description=description,
        issue_type="Task",
        priority="Medium",
        status="In Progress",
    )
    harness = build_execution_harness(
        tmp_path,
        jira_issue_status=FakeJiraIssueStatus("In Progress"),
        jira_issue_details=details,
    )

    record = await launch_execution_with_planning(harness)

    text = record.jira_issue_summary
    assert text is not None
    assert len(text) <= MAX_JIRA_TASK_TEXT_CHARS
    assert text.endswith(TASK_TEXT_TRUNCATION_MARKER)
    body = text[: -len(TASK_TEXT_TRUNCATION_MARKER)]
    # The cut lands on a section boundary, never mid-sentence.
    assert body.endswith("Grounding fact sentence.")
    assert "## Section 0" in body


def test_task_text_without_paragraphs_is_cut_at_a_word_boundary() -> None:
    details = JiraIssueDetails(
        summary="Big ticket",
        description="word " * (MAX_JIRA_TASK_TEXT_CHARS // 2),
        issue_type="Task",
        priority="Medium",
        status="To Do",
    )

    text = ExecutionManager._compose_jira_task_text(details)

    assert text is not None
    assert len(text) <= MAX_JIRA_TASK_TEXT_CHARS
    assert text.endswith(TASK_TEXT_TRUNCATION_MARKER)
    body = text[: -len(TASK_TEXT_TRUNCATION_MARKER)]
    assert body.endswith("word")
    assert details.description.startswith(body.rsplit("\n\n", 1)[-1])


async def test_launch_ignores_the_request_summary_and_uses_the_jira_ticket(
    tmp_path: Path,
) -> None:
    details = FakeJiraIssueDetails()
    harness = build_execution_harness(
        tmp_path,
        jira_issue_status=FakeJiraIssueStatus("In Progress"),
        jira_issue_details=details,
    )

    record = await launch_execution_with_planning(harness, summary="WRONG TICKET TEXT")

    assert record.jira_issue_summary == JIRA_TASK_TEXT
    assert details.calls == [("alice", "ABC-1")]


async def test_launch_rejects_an_issue_with_no_summary_or_description(tmp_path: Path) -> None:
    harness = build_execution_harness(
        tmp_path,
        jira_issue_status=FakeJiraIssueStatus("In Progress"),
        jira_issue_details=FakeJiraIssueDetails(
            summary=None,
            description=None,
            issue_type=None,
            priority=None,
            status=None,
        ),
    )

    with pytest.raises(ExecutionServiceError) as excinfo:
        await launch_execution_with_planning(harness)

    assert excinfo.value.code == "jira_issue_text_unavailable"
    assert excinfo.value.status_code == 422
    assert harness.store.list_for_owner("alice") == []
    assert harness.worker.current() is None


async def test_launch_fails_closed_when_ticket_text_cannot_be_read(tmp_path: Path) -> None:
    harness = build_execution_harness(
        tmp_path,
        jira_issue_status=FakeJiraIssueStatus("In Progress"),
        jira_issue_details=FakeJiraIssueDetails(error=UpstreamError("MCP failed.")),
    )

    with pytest.raises(ExecutionServiceError) as excinfo:
        await launch_execution_with_planning(harness)

    assert excinfo.value.code == "jira_issue_text_unavailable"
    assert excinfo.value.status_code == 503
    assert harness.store.list_for_owner("alice") == []
    assert harness.worker.current() is None


def test_new_attempt_gets_new_id_and_fresh_workspace(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    first = launch_execution(harness)
    first_path = first.workspace_path
    harness.manager.cancel("alice", first.execution_id)

    harness.clock.advance(hours=1)
    second = launch_execution(harness)

    assert second.execution_id != first.execution_id
    assert second.workspace_path != first_path
    assert Path(second.workspace_path).is_dir()
    assert len(harness.store.list_all()) == 2
    harness.manager.cancel("alice", second.execution_id)


def test_cancel_is_idempotent(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    record = launch_execution(harness)

    cancelled = harness.manager.cancel("alice", record.execution_id)
    again = harness.manager.cancel("alice", record.execution_id)

    assert cancelled.status is ExecutionStatus.CANCELLED
    assert again.status is ExecutionStatus.CANCELLED
    assert cancelled.finished_at is not None
    assert cancel_events(harness, record) == 1
    assert harness.worker.observe() is None


async def test_cancel_keeps_worker_claim_until_async_launch_unwinds(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    record = launch_execution(harness)
    task = asyncio.current_task()
    assert task is not None
    harness.manager._launch_tasks[record.execution_id] = task

    harness.manager.cancel("alice", record.execution_id)

    assert harness.worker.observe() is not None
    harness.manager._finish_launch_task(task)
    assert harness.worker.observe() is None


def test_cancel_is_rejected_during_git_publication(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    record = launch_execution(harness)
    record.phase = "publishing_git"
    harness.store.save(record)
    controller = harness.manager._controller_for(record.execution_id)
    assert controller is not None

    with pytest.raises(ExecutionServiceError) as error:
        harness.manager.cancel("alice", record.execution_id)

    assert error.value.code == "cancellation_unavailable"
    assert error.value.status_code == 409
    assert controller.is_cancelled is False
    assert harness.worker.observe() is not None
    record.phase = "ticket_execution_ready"
    harness.store.save(record)
    harness.manager.cancel("alice", record.execution_id)


def cancel_events(harness, record) -> int:
    events = harness.history.list_events(
        user_key="alice",
        jira_issue_key=record.jira_issue_key,
        execution_id=record.execution_id,
    )
    return sum(1 for event in events if event["event_type"] == "status_changed")


def test_terminal_execution_cannot_be_cancelled(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    record = make_execution_record(status=ExecutionStatus.FAILED)
    harness.store.create(record)

    with pytest.raises(ExecutionServiceError) as exc_info:
        harness.manager.cancel("alice", record.execution_id)

    assert exc_info.value.code == "invalid_transition"
    assert exc_info.value.status_code == 409


def test_cross_user_access_is_denied(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    record = make_execution_record()
    harness.store.create(record)

    with pytest.raises(ExecutionServiceError) as get_error:
        harness.manager.get_for_user("bob", record.execution_id)
    assert get_error.value.status_code == 404

    with pytest.raises(ExecutionServiceError) as cancel_error:
        harness.manager.cancel("bob", record.execution_id)
    assert cancel_error.value.status_code == 404

    assert harness.manager.list_for_user("bob") == []


def test_recovery_marks_running_interrupted_and_skips_corrupt_records(
    tmp_path: Path,
) -> None:
    harness = build_execution_harness(tmp_path)
    running = make_execution_record(owner="alice")
    completed = make_execution_record(owner="carol", status=ExecutionStatus.COMPLETED)
    harness.store.create(running)
    harness.store.create(completed)

    corrupt_id = str(uuid.uuid4())
    corrupt_path = tmp_path / "storage" / "executions" / f"{corrupt_id}.json"
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("{broken", encoding="utf-8")

    harness.manager.recover()

    recovered = harness.store.get(running.execution_id)
    assert recovered is not None
    assert recovered.status is ExecutionStatus.INTERRUPTED
    assert recovered.error is not None
    assert recovered.error["code"] == "server_restart"
    assert harness.store.get(completed.execution_id).status is ExecutionStatus.COMPLETED
    assert corrupt_path.exists()
    with pytest.raises(ExecutionStoreError):
        harness.store.get(corrupt_id)

    events = harness.history.list_events(
        user_key="alice",
        jira_issue_key=running.jira_issue_key,
        execution_id=running.execution_id,
    )
    assert events[-1]["details"]["reason"] == "server_restart"
    assert harness.manager.worker_view("alice") == {"status": "idle"}


def test_recovery_skips_when_another_instance_holds_the_lock(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    running = make_execution_record()
    harness.store.create(running)
    blocker = WorkerLock(harness.worker.lock_path)
    assert blocker.try_acquire() is True

    try:
        harness.manager.recover()

        assert harness.manager.worker_available is False
        assert harness.manager.worker_view("alice") == {"status": "unavailable"}
        assert harness.store.get(running.execution_id).status is ExecutionStatus.RUNNING
        with pytest.raises(ExecutionServiceError) as exc_info:
            launch_execution(harness, issue="ABC-9")
        assert exc_info.value.code == "worker_unavailable"
    finally:
        blocker.release()


def test_cleanup_preserves_active_workspace_and_history(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = build_execution_harness(tmp_path, clock=clock)
    record = launch_execution(harness)

    clock.advance(days=30)
    assert harness.manager.cleanup_workspaces() == []

    harness.manager.cancel("alice", record.execution_id)
    clock.advance(days=13)
    assert harness.manager.cleanup_workspaces() == []

    clock.advance(days=1)
    assert harness.manager.cleanup_workspaces() == [record.execution_id]
    assert not Path(record.workspace_path).parent.exists()
    assert harness.store.get(record.execution_id) is not None
    assert cancel_events(harness, record) == 1


def test_cleanup_preserves_pending_workspace(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = build_execution_harness(tmp_path, clock=clock)
    record = launch_execution(harness)
    harness.manager.cancel("alice", record.execution_id)
    harness.workspace.set_pending(record.execution_id, True)

    clock.advance(days=30)
    assert harness.manager.cleanup_workspaces() == []
    assert Path(record.workspace_path).parent.exists()

    harness.workspace.set_pending(record.execution_id, False)
    assert harness.manager.cleanup_workspaces() == [record.execution_id]


def test_clone_failure_marks_failed_and_preserves_sanitized_diagnostics(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    error = GitError(
        "Git command failed.",
        stderr=("fatal: https://user:pass@github.com/org/repo.git Authorization: Basic abc123"),
    )
    harness = build_execution_harness(tmp_path, git=FakeGitRunner(error=error))

    with pytest.raises(ExecutionServiceError) as exc_info:
        launch_execution(harness, token="raw-secret-token")

    assert exc_info.value.code == "workspace_provision_failed"
    [record] = harness.store.list_all()
    assert record.status is ExecutionStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "clone_failed"
    diagnostics = " ".join(record.diagnostics)
    assert "user:pass" not in diagnostics
    assert "abc123" not in diagnostics
    assert "raw-secret-token" not in _json_text(tmp_path / "storage")
    assert "raw-secret-token" not in caplog.text
    assert harness.worker.observe() is None
    assert not Path(record.workspace_path or "").parent.exists()


def test_unexpected_provisioning_error_still_releases_the_worker(tmp_path: Path) -> None:
    def explode(_controller) -> None:
        raise RuntimeError("unexpected")

    harness = build_execution_harness(tmp_path, git=FakeGitRunner(on_clone=explode))

    with pytest.raises(ExecutionServiceError) as exc_info:
        launch_execution(harness)

    assert exc_info.value.code == "workspace_provision_failed"
    [record] = harness.store.list_all()
    assert record.status is ExecutionStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "workspace_provision_error"
    assert harness.worker.observe() is None


def test_cancellation_during_provisioning_marks_cancelled(tmp_path: Path) -> None:
    def cancel_then_fail(controller) -> None:
        controller.request_cancel()
        raise GitError("Git command failed.", stderr="terminated", cancelled=True)

    harness = build_execution_harness(tmp_path, git=FakeGitRunner(on_clone=cancel_then_fail))

    with pytest.raises(ExecutionServiceError) as exc_info:
        launch_execution(harness)

    assert exc_info.value.code == "execution_cancelled"
    [record] = harness.store.list_all()
    assert record.status is ExecutionStatus.CANCELLED
    assert harness.worker.observe() is None


def test_branch_selection_failure_fails_the_execution_without_a_clone(
    tmp_path: Path,
) -> None:
    selector = FakeBranchSelector(
        error=BranchSelectionError(
            "ambiguous_task_branch",
            "Multiple branches contain the key.",
            details={"candidates": ["feature/ABC-1-one", "feature/ABC-1-two"]},
        )
    )
    harness = build_execution_harness(tmp_path, branch_selector=selector)

    with pytest.raises(ExecutionServiceError) as exc_info:
        launch_execution(harness)

    assert exc_info.value.code == "ambiguous_task_branch"
    assert exc_info.value.status_code == 500
    [record] = harness.store.list_all()
    assert record.status is ExecutionStatus.FAILED
    assert record.error is not None and record.error["code"] == "ambiguous_task_branch"
    assert harness.git.clones == []
    assert harness.worker.observe() is None
    events = harness.history.list_events(
        user_key="alice",
        jira_issue_key=record.jira_issue_key,
        execution_id=record.execution_id,
    )
    assert "branch_selected" not in {event["event_type"] for event in events}


def test_worker_view_hides_other_users_issue_details(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    assert harness.manager.worker_view("alice") == {"status": "idle"}

    record = launch_execution(harness)

    own = harness.manager.worker_view("alice")
    assert own["status"] == "busy"
    assert own["execution"]["jira_issue_key"] == "ABC-1"
    assert own["execution"]["phase"] == "ticket_execution_ready"
    assert harness.manager.worker_view("bob") == {"status": "busy"}

    harness.manager.cancel("alice", record.execution_id)


def test_shutdown_releases_lock_and_restart_marks_interrupted(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    record = launch_execution(harness)

    harness.manager.shutdown()
    assert harness.worker.observe() is None
    assert harness.store.get(record.execution_id).status is ExecutionStatus.RUNNING

    harness.manager.recover()
    assert harness.store.get(record.execution_id).status is ExecutionStatus.INTERRUPTED


def _stale_workflow_record(execution_id, *, running_stage: bool = True):
    from datetime import UTC, datetime

    from code_factory.workflow.store import WorkflowRecord, WorkflowStageRecord

    started = datetime(2026, 1, 1, tzinfo=UTC)
    stages = [
        WorkflowStageRecord(
            agent_id="ANALYST_AGENT",
            order=1,
            run_id="run-1",
            status="completed",
            summary="Done.",
            report_markdown="## Report",
            structured_result={},
            plan_revision=1,
        )
    ]
    if running_stage:
        stages.append(
            WorkflowStageRecord(
                agent_id="DEVELOPER_AGENT",
                order=2,
                run_id=None,
                status="running",
                summary="",
                report_markdown="",
                structured_result={},
                plan_revision=1,
            )
        )
    return WorkflowRecord(
        workflow_id=uuid.uuid4().hex,
        execution_id=execution_id,
        owner_key="alice",
        plan_id="plan-1",
        plan_revision=1,
        status="running",
        started_at=started,
        finished_at=None,
        review_rounds=0,
        stages=stages,
    )


def test_recovery_finalizes_workflow_records_left_running(tmp_path: Path) -> None:
    from code_factory.storage.filesystem import JsonFileStorage
    from code_factory.workflow.store import JsonWorkflowStore
    from tests.test_workflow_service import RoleHandler, build_workflow

    workflow_service, context, *_rest = build_workflow(tmp_path, handler=RoleHandler())
    harness = build_execution_harness(tmp_path, agent_workflow=workflow_service)
    workflow_store = JsonWorkflowStore(JsonFileStorage(tmp_path / "storage"))

    interrupted_record = make_execution_record(execution_id=context.execution_id)
    harness.store.create(interrupted_record)
    workflow_store.save(_stale_workflow_record(context.execution_id))

    cancelled_id = str(uuid.uuid4())
    cancelled_record = make_execution_record(
        execution_id=cancelled_id, status=ExecutionStatus.CANCELLED
    )
    cancelled_record.error = {"code": "cancelled", "message": "Cancelled by the user."}
    harness.store.create(cancelled_record)
    workflow_store.save(_stale_workflow_record(cancelled_id))

    harness.manager.recover()

    assert harness.store.get(context.execution_id).status is ExecutionStatus.INTERRUPTED
    interrupted_workflow = workflow_store.get(user_key="alice", execution_id=context.execution_id)
    assert interrupted_workflow is not None
    assert interrupted_workflow.status == "failed"
    assert interrupted_workflow.finished_at is not None
    assert interrupted_workflow.error is not None
    assert interrupted_workflow.error["code"] == "execution_interrupted"
    assert interrupted_workflow.stages[1].status == "failed"
    assert "execution_interrupted" in interrupted_workflow.stages[1].errors

    cancelled_workflow = workflow_store.get(user_key="alice", execution_id=cancelled_id)
    assert cancelled_workflow is not None
    assert cancelled_workflow.status == "cancelled"
    assert cancelled_workflow.finished_at is not None
    assert cancelled_workflow.error is not None
    assert cancelled_workflow.error["code"] == "cancelled"


def test_worker_unavailable_recovers_when_lock_is_released(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    running = make_execution_record()
    harness.store.create(running)
    blocker = WorkerLock(harness.worker.lock_path)
    assert blocker.try_acquire() is True
    try:
        harness.manager.recover()
        assert harness.manager.worker_available is False
        assert harness.manager.worker_view("alice") == {"status": "unavailable"}
    finally:
        blocker.release()

    harness.manager._worker_retry_after = 0.0
    assert harness.manager.worker_view("alice") == {"status": "idle"}
    assert harness.manager.worker_available is True
    assert harness.store.get(running.execution_id).status is ExecutionStatus.INTERRUPTED


@pytest.mark.parametrize("phase", ["git_published", "publishing_jira"])
def test_cancel_is_rejected_during_publication_window(tmp_path: Path, phase: str) -> None:
    harness = build_execution_harness(tmp_path)
    record = launch_execution(harness)
    record.phase = phase
    harness.store.save(record)

    with pytest.raises(ExecutionServiceError) as error:
        harness.manager.cancel("alice", record.execution_id)
    assert error.value.code == "cancellation_unavailable"
    record.phase = "ticket_execution_ready"
    harness.store.save(record)
    harness.manager.cancel("alice", record.execution_id)
