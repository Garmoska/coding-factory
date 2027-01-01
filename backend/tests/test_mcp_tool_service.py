"""MCP tool service tests: validation, idempotency, timeout, cancellation, results."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from code_factory.core.config import Settings
from code_factory.execution.models import (
    ExecutionOwner,
    ExecutionRecord,
    ExecutionStatus,
    RepositoryRef,
)
from code_factory.execution.service import ExecutionServiceError
from code_factory.identity.base import UserIdentity
from code_factory.mcp_server.models import McpExecutionResult
from code_factory.mcp_server.tool_service import (
    McpTicketService,
    parse_repository,
    parse_ticket,
)

PRINCIPAL = UserIdentity(user_key="alice", provider="local")


def make_record(
    *,
    execution_id: str = "exec-1",
    owner: str = "alice",
    ticket: str = "ABC-1",
    repository: str = "org/repo",
    status: ExecutionStatus = ExecutionStatus.RUNNING,
    phase: str | None = "plan_ready",
    error: dict | None = None,
    git_publication: dict | None = None,
    jira_publication: dict | None = None,
) -> ExecutionRecord:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    owner_name, repo_name = repository.split("/")
    return ExecutionRecord(
        execution_id=execution_id,
        owner=ExecutionOwner(user_key=owner),
        jira_issue_key=ticket,
        repository=RepositoryRef(owner=owner_name, name=repo_name, clone_url="https://x/y.git"),
        source_branch="feature/ABC-1",
        status=status,
        phase=phase,
        created_at=now,
        started_at=now,
        finished_at=None,
        last_used_at=now,
        task_branch="feature/ABC-1",
        base_branch="main",
        default_branch="main",
        branch_created=False,
        git_publication=git_publication,
        jira_publication=jira_publication,
        error=error,
    )


class FakeExecutions:
    def __init__(self, records: list[ExecutionRecord] | None = None) -> None:
        self.records = list(records or [])
        self.cancelled: list[tuple[str, str]] = []

    def list_for_user(self, user_key: str) -> list[ExecutionRecord]:
        return [record for record in self.records if record.owner.user_key == user_key]

    def cancel(self, user_key: str, execution_id: str) -> ExecutionRecord:
        self.cancelled.append((user_key, execution_id))
        for record in self.records:
            if record.execution_id == execution_id:
                record.status = ExecutionStatus.CANCELLED
                return record
        raise AssertionError("unknown execution")


class FakeLaunchService:
    def __init__(
        self,
        record: ExecutionRecord | None = None,
        *,
        error: Exception | None = None,
        responses: list[ExecutionRecord | Exception] | None = None,
        delay: float = 0.0,
        on_start: asyncio.Event | None = None,
        executions: FakeExecutions | None = None,
    ) -> None:
        self.record = record or make_record()
        self.error = error
        self.responses = list(responses or [])
        self.delay = delay
        self.on_start = on_start
        self.executions = executions
        self.calls: list[dict[str, object]] = []

    async def launch(self, **kwargs: object) -> ExecutionRecord:
        self.calls.append(kwargs)
        if self.responses:
            outcome = self.responses.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            if self.executions is not None:
                self.executions.records.append(outcome)
            return outcome
        if self.executions is not None and self.error is None:
            self.executions.records.append(self.record)
        if self.on_start is not None:
            self.on_start.set()
            await asyncio.Event().wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.record


class FakeConnector:
    def __init__(
        self,
        supported: set[str],
        *,
        error: Exception | None = None,
    ) -> None:
        self.supported = set(supported)
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def supports(self, provider: str) -> bool:
        return provider in self.supported

    async def connect(
        self,
        provider: str,
        *,
        user_key: str,
        progress=None,
    ):
        from code_factory.mcp_server.browser_connect import ConnectOutcome

        self.calls.append((provider, user_key))
        if progress is not None:
            await progress(8, f"Opening the browser to connect {provider}")
        if self.error is not None:
            raise self.error
        if progress is not None:
            await progress(14, f"{provider} connected; continuing launch")
        return ConnectOutcome(provider=provider, connected=True)


def make_service(
    launch: FakeLaunchService,
    executions: FakeExecutions | None = None,
    *,
    poll: float = 0.01,
) -> McpTicketService:
    return McpTicketService(
        launch_service=launch,  # type: ignore[arg-type]
        executions=executions or FakeExecutions(),  # type: ignore[arg-type]
        settings=Settings(_env_file=None, app_env="test"),
        poll_interval_seconds=poll,
    )


def test_parse_ticket_is_strict() -> None:
    assert parse_ticket("PROJECT-123") == "PROJECT-123"
    for bad in (
        "",
        "project-123",
        " PROJECT-123",
        "PROJECT-123 ",
        "../PROJECT-1",
        "PROJECT-1; rm -rf /",
        "https://example.test/ABC-1",
        "ABC",
        "A" * 70 + "-1",
    ):
        with pytest.raises(ValueError):
            parse_ticket(bad)


def test_parse_repository_rejects_paths_urls_and_injection() -> None:
    parsed = parse_repository("company/project")
    assert parsed.owner == "company"
    assert parsed.name == "project"
    assert parsed.full_name == "company/project"
    for bad in (
        "",
        "company",
        "company/project/extra",
        "../etc/passwd",
        "owner/repo?x=1",
        "https://github.com/owner/repo",
        "git@github.com:owner/repo",
        "owner\\repo",
        "owner/repo name",
        "owner/.",
        "owner/..",
        " -owner/repo",
    ):
        with pytest.raises(ValueError):
            parse_repository(bad)


async def test_invalid_inputs_return_structured_rejections_without_launching() -> None:
    launch = FakeLaunchService()
    service = make_service(launch)

    bad_ticket = await service.create_from_ticket(
        principal=PRINCIPAL, ticket="not-a-key", repository="org/repo"
    )
    assert bad_ticket.ok is False
    assert bad_ticket.status == "Rejected"
    assert bad_ticket.error is not None
    assert bad_ticket.error.code == "invalid_ticket"

    bad_repo = await service.create_from_ticket(
        principal=PRINCIPAL, ticket="ABC-1", repository="https://evil.example/x"
    )
    assert bad_repo.ok is False
    assert bad_repo.error is not None
    assert bad_repo.error.code == "invalid_repository"
    assert launch.calls == []


async def test_successful_launch_returns_structured_result_and_calls_service() -> None:
    record = make_record(
        status=ExecutionStatus.COMPLETED,
        phase="completed",
        git_publication={
            "status": "published",
            "branch": "feature/ABC-1",
            "commit_sha": "c" * 40,
            "remote_sha": "c" * 40,
        },
        jira_publication={"status": "succeeded"},
    )
    launch = FakeLaunchService(record)
    service = make_service(launch)
    seen: list[tuple[float, str]] = []

    async def progress(percent: float, message: str) -> None:
        seen.append((percent, message))

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        progress=progress,
    )

    assert result.ok is True
    assert result.execution_id == record.execution_id
    assert result.ticket == "ABC-1"
    assert result.repository == "org/repo"
    assert result.status == "Completed"
    assert result.branch is not None and result.branch.name == "feature/ABC-1"
    assert result.commit is not None and result.commit.sha == "c" * 40
    assert result.commit.published is True
    assert result.pull_request is not None and result.pull_request.url is None
    assert result.jira == {"status": "succeeded"}
    assert result.idempotent_replay is False
    assert seen[0][0] == 5 and seen[-1][0] == 100
    assert launch.calls == [
        {
            "owner": PRINCIPAL,
            "jira_issue_key": "ABC-1",
            "repository_owner": "org",
            "repository_name": "repo",
        }
    ]


async def test_failed_execution_result_contains_error_details() -> None:
    record = make_record(
        status=ExecutionStatus.FAILED,
        phase="completed",
        error={"code": "review_attempts_exhausted", "message": "Review failed."},
    )
    service = make_service(FakeLaunchService(record))

    result = await service.create_from_ticket(
        principal=PRINCIPAL, ticket="ABC-1", repository="org/repo"
    )

    assert result.ok is False
    assert result.status == "Failed"
    assert result.error is not None
    assert result.error.code == "review_attempts_exhausted"


async def test_launch_rejection_is_returned_as_structured_error() -> None:
    error = ExecutionServiceError(
        "The Worker is busy.",
        code="worker_busy",
        status_code=409,
        details={"jira_issue_key": "OTHER-1"},
    )
    service = make_service(FakeLaunchService(error=error))

    result = await service.create_from_ticket(
        principal=PRINCIPAL, ticket="ABC-1", repository="org/repo"
    )

    assert result.ok is False
    assert result.status == "Rejected"
    assert result.error is not None
    assert result.error.code == "worker_busy"
    assert result.error.details == {"jira_issue_key": "OTHER-1"}


async def test_idempotent_replay_returns_active_execution_without_relaunching() -> None:
    active = make_record()
    executions = FakeExecutions([active])
    launch = FakeLaunchService()
    service = make_service(launch, executions)

    result = await service.create_from_ticket(
        principal=PRINCIPAL, ticket="ABC-1", repository="org/repo"
    )

    assert result.ok is True
    assert result.execution_id == active.execution_id
    assert result.idempotent_replay is True
    assert launch.calls == []


async def test_other_users_active_execution_does_not_satisfy_replay() -> None:
    bob_active = make_record(execution_id="exec-bob", owner="bob")
    executions = FakeExecutions([bob_active])
    launch = FakeLaunchService(make_record(execution_id="exec-alice", owner="alice"))
    service = make_service(launch, executions)

    result = await service.create_from_ticket(
        principal=PRINCIPAL, ticket="ABC-1", repository="org/repo"
    )

    assert result.execution_id == "exec-alice"
    assert result.idempotent_replay is False
    assert len(launch.calls) == 1


async def test_progress_reports_phase_changes_while_launch_is_running() -> None:
    record = make_record(status=ExecutionStatus.RUNNING, phase="agent_workflow")
    executions = FakeExecutions()
    launch = FakeLaunchService(record, delay=0.05, executions=executions)
    service = make_service(launch, executions, poll=0.005)
    messages: list[str] = []

    async def progress(percent: float, message: str) -> None:
        messages.append(message)

    await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        progress=progress,
    )

    assert any("Engineering workflow running" in message for message in messages)
    assert messages[-1] == "Execution request finished"


async def test_timeout_cancels_owned_execution_and_returns_timeout_result() -> None:
    record = make_record()
    executions = FakeExecutions()
    launch = FakeLaunchService(record, delay=5.0, executions=executions)
    service = make_service(launch, executions, poll=0.005)

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        timeout_seconds=0.05,
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "mcp_tool_timeout"
    assert result.execution_id == record.execution_id
    assert executions.cancelled == [("alice", record.execution_id)]


async def test_cancellation_propagates_and_cancels_owned_execution() -> None:
    record = make_record()
    executions = FakeExecutions()
    started = asyncio.Event()
    launch = FakeLaunchService(record, on_start=started, executions=executions)
    service = make_service(launch, executions, poll=0.005)

    task = asyncio.create_task(
        service.create_from_ticket(principal=PRINCIPAL, ticket="ABC-1", repository="org/repo")
    )
    await asyncio.wait_for(started.wait(), timeout=2)
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert executions.cancelled == [("alice", record.execution_id)]


def _connection_error(code: str, *, details: dict | None = None) -> ExecutionServiceError:
    return ExecutionServiceError(
        "Integration is not connected for this user.",
        code=code,
        status_code=409,
        details=details,
    )


async def test_missing_jira_connection_triggers_browser_connect_and_retries_launch() -> None:
    launched = make_record(status=ExecutionStatus.COMPLETED, phase="completed")
    launch = FakeLaunchService(responses=[_connection_error("jira_not_connected"), launched])
    connector = FakeConnector({"atlassian"})
    service = make_service(launch)

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        connector=connector,  # type: ignore[arg-type]
    )

    assert result.ok is True
    assert result.execution_id == "exec-1"
    assert len(launch.calls) == 2
    assert connector.calls == [("atlassian", "alice")]
    assert any("Opening the browser" in message for message in result.progress_messages)
    assert any("connected; continuing launch" in message for message in result.progress_messages)


async def test_both_missing_integrations_connect_in_launch_order_then_succeed() -> None:
    candidate = make_record(status=ExecutionStatus.RUNNING, phase="plan_ready")
    launch = FakeLaunchService(
        responses=[
            _connection_error("github_not_connected"),
            _connection_error("jira_not_connected"),
            candidate,
        ]
    )
    connector = FakeConnector({"atlassian", "github"})
    service = make_service(launch)

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        connector=connector,  # type: ignore[arg-type]
    )

    assert result.ok is True
    assert len(launch.calls) == 3
    assert connector.calls == [("github", "alice"), ("atlassian", "alice")]


async def test_github_reauth_and_jira_reauth_codes_trigger_connect() -> None:
    candidate = make_record()
    launch = FakeLaunchService(
        responses=[
            _connection_error("github_reauth_required"),
            _connection_error(
                "jira_status_unavailable",
                details={"reason": "integration_reauthentication_required"},
            ),
            candidate,
        ]
    )
    connector = FakeConnector({"atlassian", "github"})
    service = make_service(launch)

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        connector=connector,  # type: ignore[arg-type]
    )

    assert result.ok is True
    assert connector.calls == [("github", "alice"), ("atlassian", "alice")]


async def test_jira_status_failure_without_connection_reason_does_not_connect() -> None:
    launch = FakeLaunchService(
        responses=[
            _connection_error(
                "jira_status_unavailable",
                details={"reason": "integration_permission_denied"},
            )
        ]
    )
    connector = FakeConnector({"atlassian", "github"})
    service = make_service(launch)

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        connector=connector,  # type: ignore[arg-type]
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "jira_status_unavailable"
    assert connector.calls == []


async def test_connect_is_attempted_only_once_per_provider() -> None:
    launch = FakeLaunchService(
        responses=[
            _connection_error("jira_not_connected"),
            _connection_error("jira_not_connected"),
        ]
    )
    connector = FakeConnector({"atlassian"})
    service = make_service(launch)

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        connector=connector,  # type: ignore[arg-type]
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "jira_not_connected"
    assert len(launch.calls) == 2
    assert connector.calls == [("atlassian", "alice")]


async def test_connect_failure_returns_structured_rejection_without_retrying_launch() -> None:
    from code_factory.mcp_server.browser_connect import BrowserConnectError

    launch = FakeLaunchService(responses=[_connection_error("jira_not_connected")])
    connector = FakeConnector(
        {"atlassian"},
        error=BrowserConnectError(
            "oauth_connect_timeout",
            "Timed out waiting for Atlassian authorization in the browser.",
        ),
    )
    service = make_service(launch)

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        connector=connector,  # type: ignore[arg-type]
    )

    assert result.ok is False
    assert result.status == "Rejected"
    assert result.error is not None
    assert result.error.code == "oauth_connect_timeout"
    assert "Timed out" in result.error.message
    assert len(launch.calls) == 1
    assert any("Opening the browser" in message for message in result.progress_messages)


async def test_unsupported_provider_or_absent_connector_keeps_original_rejection() -> None:
    connector = FakeConnector({"atlassian"})
    service = make_service(FakeLaunchService(responses=[_connection_error("github_not_connected")]))

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        connector=connector,  # type: ignore[arg-type]
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "github_not_connected"
    assert connector.calls == []

    plain = make_service(FakeLaunchService(responses=[_connection_error("jira_not_connected")]))
    original = await plain.create_from_ticket(
        principal=PRINCIPAL, ticket="ABC-1", repository="org/repo"
    )
    assert original.error is not None
    assert original.error.code == "jira_not_connected"


async def test_result_model_is_json_serializable() -> None:
    result = McpExecutionResult(
        ok=True,
        ticket="ABC-1",
        repository="org/repo",
        status="Completed",
        summary="done",
    )
    payload = result.model_dump(mode="json")
    assert payload["ticket"] == "ABC-1"
    assert payload["pull_request"] is None
