"""Execution state machine, schema, and launch validation tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from code_factory.execution.models import (
    ExecutionOwner,
    ExecutionRecord,
    ExecutionRecordError,
    ExecutionStatus,
    InvalidExecutionTransition,
    InvalidLaunchRequest,
    RepositoryRef,
    validate_launch_input,
)
from tests.fakes import make_execution_record


def test_exactly_five_states_and_no_queued() -> None:
    assert {status.value for status in ExecutionStatus} == {
        "Running",
        "Completed",
        "Failed",
        "Cancelled",
        "Interrupted",
    }
    assert "Queued" not in {status.value for status in ExecutionStatus}


@pytest.mark.parametrize(
    "target",
    [
        ExecutionStatus.COMPLETED,
        ExecutionStatus.FAILED,
        ExecutionStatus.CANCELLED,
        ExecutionStatus.INTERRUPTED,
    ],
)
def test_running_can_reach_each_terminal_state(target: ExecutionStatus) -> None:
    record = make_execution_record()
    at = datetime(2026, 1, 2, tzinfo=UTC)

    assert record.transition(target, at=at) is True
    assert record.status is target
    assert record.finished_at == at


def test_terminal_state_cannot_transition() -> None:
    record = make_execution_record(status=ExecutionStatus.COMPLETED)

    with pytest.raises(InvalidExecutionTransition):
        record.transition(ExecutionStatus.CANCELLED, at=datetime(2026, 1, 2, tzinfo=UTC))


def test_repeated_cancel_is_idempotent() -> None:
    record = make_execution_record()
    at = datetime(2026, 1, 2, tzinfo=UTC)
    record.transition(ExecutionStatus.CANCELLED, at=at)

    assert record.transition(ExecutionStatus.CANCELLED, at=at) is False
    assert record.status is ExecutionStatus.CANCELLED


def test_record_round_trip() -> None:
    record = make_execution_record()
    restored = ExecutionRecord.from_dict(record.to_dict())

    assert restored.to_dict() == record.to_dict()


def test_unknown_schema_version_is_rejected() -> None:
    payload = make_execution_record().to_dict()
    payload["schema_version"] = 99

    with pytest.raises(ExecutionRecordError):
        ExecutionRecord.from_dict(payload)


def test_invalid_status_is_rejected() -> None:
    payload = make_execution_record().to_dict()
    payload["status"] = "Queued"

    with pytest.raises(ExecutionRecordError):
        ExecutionRecord.from_dict(payload)


def test_public_dict_contains_no_secret_fields() -> None:
    record = make_execution_record()
    record.owner = ExecutionOwner(user_key="alice")
    record.repository = RepositoryRef(
        owner="org", name="repo", clone_url="https://github.com/org/repo.git"
    )

    body = record.to_public_dict()

    assert "token" not in str(body).lower()
    assert "authorization" not in str(body).lower()
    assert body["status"] == "Running"


@pytest.mark.parametrize(
    ("issue", "owner", "name", "branch"),
    [
        ("abc-1", "org", "repo", "feature/ABC-1"),
        ("ABC-1", "../org", "repo", "feature/ABC-1"),
        ("ABC-1", "org", "..", "feature/ABC-1"),
        ("ABC-1", "org", "repo", "bad branch"),
        ("ABC-1", "org", "repo", "-danger"),
        ("ABC-1", "org", "repo", "feature/../main"),
    ],
)
def test_invalid_launch_input_is_rejected(issue: str, owner: str, name: str, branch: str) -> None:
    with pytest.raises(InvalidLaunchRequest):
        validate_launch_input(
            jira_issue_key=issue,
            repository_owner=owner,
            repository_name=name,
            source_branch=branch,
        )


def test_valid_launch_input_is_accepted() -> None:
    validate_launch_input(
        jira_issue_key="ABC-123",
        repository_owner="my-org",
        repository_name="my.repo_name",
        source_branch="feature/ABC-123",
    )
