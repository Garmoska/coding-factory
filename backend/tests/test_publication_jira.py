"""Jira publication: dynamic transitions, retries, idempotency, On Hold."""

from __future__ import annotations

import threading
from pathlib import Path

from code_factory.integrations.errors import (
    IntegrationNotConnected,
    IntegrationPermissionDenied,
    IntegrationUnavailable,
)
from code_factory.integrations.mcp.tools import McpToolSelectionError, TransitionOption
from code_factory.publication.jira_publisher import (
    MODE_COMMENT_ONLY,
    MODE_ON_HOLD,
    MODE_REVIEW,
    RETRY_ACTION,
    JiraPublisher,
    classify_jira_error,
)
from code_factory.publication.models import JiraPublicationStatus
from code_factory.publication.store import JsonPublicationStore
from code_factory.storage.filesystem import JsonFileStorage
from tests.fakes import FakeClock, FakeJiraAdapter

EXECUTION = "11111111-1111-1111-1111-111111111111"
REVIEW = TransitionOption(id="31", name="Move to Review", target_status="In Review")
ON_HOLD = TransitionOption(id="41", name="Set On Hold", target_status="On Hold")
DONE = TransitionOption(id="51", name="Done", target_status="Done")
IN_PROGRESS = TransitionOption(id="21", name="In Progress", target_status="In Progress")
IN_QA = TransitionOption(id="61", name="In QA", target_status="In QA")


class Recorder:
    def __init__(self) -> None:
        self.delays: list[float] = []
        self.thread_ids: list[int] = []

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        self.thread_ids.append(threading.get_ident())


def build(adapter: FakeJiraAdapter, tmp_path: Path) -> tuple[JiraPublisher, Recorder]:
    store = JsonPublicationStore(JsonFileStorage(tmp_path / "storage"))
    sleeper = Recorder()
    publisher = JiraPublisher(
        adapter,
        store,
        sleep=sleeper,
        now=FakeClock(),
    )
    return publisher, sleeper


async def publish(publisher: JiraPublisher, *, mode: str = MODE_REVIEW):
    return await publisher.publish(
        execution_id=EXECUTION,
        owner_key="alice",
        issue_key="ABC-1",
        mode=mode,
        comment_body="Code Factory completed this task.\n\nCommit: cccccccc",
    )


async def test_review_comment_and_transition(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(transitions=[REVIEW, DONE])
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.status is JiraPublicationStatus.SUCCEEDED
    assert record.comment_posted is True
    assert record.transition_status == "applied"
    assert record.transition_id == "31"
    assert record.transition_name == "Move to Review -> In Review"
    assert adapter.transition_calls == [("alice", "ABC-1", "31", "Move to Review")]
    assert len(adapter.comments) == 1


async def test_on_hold_mode_selects_on_hold_transition(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(transitions=[REVIEW, ON_HOLD])
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher, mode=MODE_ON_HOLD)

    assert record.status is JiraPublicationStatus.SUCCEEDED
    assert record.transition_name == "Set On Hold -> On Hold"
    assert adapter.transition_calls[0][2] == "41"


async def test_comment_only_mode_posts_comment_without_any_transition(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(transitions=[REVIEW, ON_HOLD])
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher, mode=MODE_COMMENT_ONLY)

    assert record.status is JiraPublicationStatus.SUCCEEDED
    assert record.comment_posted is True
    assert record.transition_status == "not_requested"
    assert len(adapter.comments) == 1
    assert adapter.list_calls == []
    assert adapter.transition_calls == []


async def test_blocked_destination_is_never_selected(tmp_path: Path) -> None:
    blocked = TransitionOption(id="99", name="Blocked", target_status="Blocked")
    adapter = FakeJiraAdapter(transitions=[blocked])
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher, mode=MODE_ON_HOLD)

    assert record.status is JiraPublicationStatus.SUCCEEDED
    assert record.transition_status == "unavailable"
    assert adapter.transition_calls == []


async def test_done_transition_is_used_when_no_review_transition(tmp_path: Path) -> None:
    """Product decision: In Review first, then Done."""
    adapter = FakeJiraAdapter(transitions=[DONE])
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.status is JiraPublicationStatus.SUCCEEDED
    assert record.transition_status == "applied"
    assert record.transition_id == "51"
    assert record.transition_name == "Done"
    assert adapter.transition_calls == [("alice", "ABC-1", "51", "Done")]


async def test_retry_re_evaluates_a_previously_unavailable_transition(
    tmp_path: Path,
) -> None:
    adapter = FakeJiraAdapter(transitions=[IN_PROGRESS])
    publisher, _ = build(adapter, tmp_path)

    first = await publish(publisher)
    assert first.status is JiraPublicationStatus.SUCCEEDED
    assert first.transition_status == "unavailable"
    assert len(adapter.comments) == 1

    adapter.transitions = [REVIEW]
    retried = await publisher.retry(user_key="alice", execution_id=EXECUTION)

    assert retried.status is JiraPublicationStatus.SUCCEEDED
    assert retried.transition_status == "applied"
    assert retried.transition_id == "31"
    assert retried.transition_name == "Move to Review -> In Review"
    assert len(adapter.comments) == 1
    assert adapter.transition_calls == [("alice", "ABC-1", "31", "Move to Review")]


async def test_other_review_completion_status_is_used_after_done(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(transitions=[IN_QA])
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.status is JiraPublicationStatus.SUCCEEDED
    assert record.transition_status == "applied"
    assert record.transition_id == "61"


async def test_missing_suitable_transition_is_recorded_not_guessed(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(transitions=[IN_PROGRESS])
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.status is JiraPublicationStatus.SUCCEEDED
    assert record.transition_status == "unavailable"
    assert record.transition_reason == "no_suitable_transition"
    assert adapter.transition_calls == []


async def test_transition_label_cannot_override_a_different_destination(
    tmp_path: Path,
) -> None:
    wrong_direction = TransitionOption(
        id="22",
        name="Exit Review",
        target_status="In Progress",
    )
    adapter = FakeJiraAdapter(transitions=[wrong_direction])
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.transition_status == "unavailable"
    assert adapter.transition_calls == []


async def test_on_hold_label_cannot_override_a_different_destination(
    tmp_path: Path,
) -> None:
    wrong_direction = TransitionOption(
        id="42",
        name="Release Hold",
        target_status="In Progress",
    )
    adapter = FakeJiraAdapter(transitions=[wrong_direction])
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher, mode=MODE_ON_HOLD)

    assert record.transition_status == "unavailable"
    assert adapter.transition_calls == []


async def test_missing_transition_tool_is_recorded_as_unavailable(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(
        list_error=McpToolSelectionError("No discovered transition listing tool.")
    )
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.status is JiraPublicationStatus.SUCCEEDED
    assert record.transition_status == "unavailable"
    assert record.transition_reason == "transition_tool_unavailable"


async def test_comment_transient_failure_is_retried(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(
        transitions=[REVIEW],
        comment_error=[IntegrationUnavailable("temporary outage")],
    )
    publisher, sleeper = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.status is JiraPublicationStatus.SUCCEEDED
    assert len(adapter.comments) == 2
    assert record.attempts[0].outcome == "transient_error"
    assert sleeper.delays == [2.0]
    assert sleeper.thread_ids[0] != threading.get_ident()


async def test_comment_auth_failure_is_not_retried(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(
        transitions=[REVIEW],
        comment_error=IntegrationNotConnected("Not connected."),
    )
    publisher, sleeper = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.status is JiraPublicationStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "jira_not_connected"
    assert record.next_action == RETRY_ACTION
    assert len(adapter.comments) == 1
    assert sleeper.delays == []


async def test_transition_transient_failure_retries_without_reposting(
    tmp_path: Path,
) -> None:
    adapter = FakeJiraAdapter(
        transitions=[REVIEW],
        transition_error=[IntegrationUnavailable("temporary")],
    )
    publisher, sleeper = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.status is JiraPublicationStatus.SUCCEEDED
    assert record.comment_posted is True
    assert len(adapter.comments) == 1
    assert len(adapter.transition_calls) == 2
    assert sleeper.delays == [2.0]


async def test_transition_permanent_failure_is_partial(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(
        transitions=[REVIEW],
        transition_error=IntegrationPermissionDenied("denied"),
    )
    publisher, _ = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.status is JiraPublicationStatus.PARTIAL
    assert record.comment_posted is True
    assert record.transition_status == "failed"
    assert record.next_action == RETRY_ACTION


async def test_retry_skips_the_posted_comment(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(
        transitions=[REVIEW],
        transition_error=[IntegrationPermissionDenied("denied")],
    )
    publisher, _ = build(adapter, tmp_path)

    first = await publish(publisher)
    assert first.status is JiraPublicationStatus.PARTIAL

    second = await publisher.retry(user_key="alice", execution_id=EXECUTION)

    assert second.status is JiraPublicationStatus.SUCCEEDED
    assert len(adapter.comments) == 1
    assert len(adapter.transition_calls) == 2


async def test_retry_of_a_succeeded_publication_is_idempotent(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(transitions=[REVIEW])
    publisher, _ = build(adapter, tmp_path)

    first = await publish(publisher)
    second = await publisher.retry(user_key="alice", execution_id=EXECUTION)

    assert first.status is JiraPublicationStatus.SUCCEEDED
    assert second.status is JiraPublicationStatus.SUCCEEDED
    assert len(adapter.comments) == 1
    assert len(adapter.transition_calls) == 1


async def test_retry_rejects_another_owner(tmp_path: Path) -> None:
    import pytest

    from code_factory.publication.jira_publisher import JiraPublicationError

    adapter = FakeJiraAdapter(transitions=[REVIEW])
    publisher, _ = build(adapter, tmp_path)
    await publish(publisher)

    with pytest.raises(JiraPublicationError):
        await publisher.retry(user_key="bob", execution_id=EXECUTION)


def test_classify_jira_errors() -> None:
    assert classify_jira_error(IntegrationUnavailable("x")) == (True, "jira_unavailable")
    assert classify_jira_error(IntegrationNotConnected("x")) == (
        False,
        "jira_not_connected",
    )
    assert classify_jira_error(TimeoutError()) == (True, "jira_timeout")


async def test_comment_retry_exhaustion_fails(tmp_path: Path) -> None:
    adapter = FakeJiraAdapter(
        transitions=[REVIEW],
        comment_error=[IntegrationUnavailable("outage") for _ in range(3)],
    )
    publisher, sleeper = build(adapter, tmp_path)

    record = await publish(publisher)

    assert record.status is JiraPublicationStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "jira_unavailable"
    assert len(adapter.comments) == 3
    assert len(record.attempts) == 3
    assert sleeper.delays == [2.0, 4.0]
