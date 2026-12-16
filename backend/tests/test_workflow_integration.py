"""Phase 7 integration: launch runs the engineering workflow to a terminal state."""

from __future__ import annotations

from pathlib import Path

import pytest

from code_factory.execution.models import ExecutionStatus
from code_factory.execution.service import ExecutionServiceError
from tests.fakes import (
    FakeAgentWorkflow,
    FakeClock,
    FakeGitRunner,
    build_execution_harness,
    launch_execution_with_planning,
)


async def test_successful_workflow_completes_the_execution(tmp_path: Path) -> None:
    clock = FakeClock()
    workflow = FakeAgentWorkflow(status="completed")
    harness = build_execution_harness(
        tmp_path,
        clock=clock,
        git=FakeGitRunner(),
        agent_workflow=workflow,
    )

    record = await launch_execution_with_planning(harness, summary="Fix login")

    assert record.status is ExecutionStatus.COMPLETED
    assert record.phase == "completed"
    assert workflow.calls
    assert workflow.calls[0].plan.plan["task"]["jira_issue_key"] == "ABC-1"
    assert harness.worker.observe() is None

    _, events = harness.manager.history_for_user("alice", record.execution_id)
    event_types = [event["event_type"] for event in events]
    assert "agent_workflow_started" in event_types
    assert "agent_stage_completed" in event_types
    assert "agent_workflow_completed" in event_types


async def test_failed_workflow_fails_the_execution_and_preserves_findings(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    workflow = FakeAgentWorkflow(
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
    )
    harness = build_execution_harness(
        tmp_path,
        clock=clock,
        git=FakeGitRunner(),
        agent_workflow=workflow,
    )

    with pytest.raises(ExecutionServiceError) as exc_info:
        await launch_execution_with_planning(harness, summary="Fix login")

    assert exc_info.value.code == "review_attempts_exhausted"
    assert exc_info.value.status_code == 500
    execution_id = exc_info.value.details["execution_id"]
    record = harness.manager.get_for_user("alice", execution_id)
    assert record.status is ExecutionStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "review_attempts_exhausted"
    assert record.diagnostics
    assert "src/app.py" in record.diagnostics[0]
    assert harness.worker.observe() is None

    _, events = harness.manager.history_for_user("alice", execution_id)
    event_types = [event["event_type"] for event in events]
    assert "agent_workflow_started" in event_types
    assert "status_changed" in event_types
    assert "agent_workflow_completed" not in event_types


async def test_cancelled_workflow_cancels_the_execution(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = build_execution_harness(
        tmp_path,
        clock=clock,
        git=FakeGitRunner(),
        agent_workflow=FakeAgentWorkflow(status="cancelled"),
    )

    with pytest.raises(ExecutionServiceError) as exc_info:
        await launch_execution_with_planning(harness, summary="Fix login")

    assert exc_info.value.code == "execution_cancelled"
    assert exc_info.value.status_code == 409
    execution_id = exc_info.value.details["execution_id"]
    record = harness.manager.get_for_user("alice", execution_id)
    assert record.status is ExecutionStatus.CANCELLED
    assert harness.worker.observe() is None


async def test_unexpected_workflow_error_fails_the_execution(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = build_execution_harness(
        tmp_path,
        clock=clock,
        git=FakeGitRunner(),
        agent_workflow=FakeAgentWorkflow(run_error=RuntimeError("boom")),
    )

    with pytest.raises(ExecutionServiceError) as exc_info:
        await launch_execution_with_planning(harness, summary="Fix login")

    assert exc_info.value.code == "agent_workflow_error"
    assert exc_info.value.status_code == 500
    execution_id = exc_info.value.details["execution_id"]
    record = harness.manager.get_for_user("alice", execution_id)
    assert record.status is ExecutionStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "agent_workflow_error"
    assert harness.worker.observe() is None
