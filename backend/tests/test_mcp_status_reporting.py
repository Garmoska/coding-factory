"""MCP status reporting: record-backed failures, stage progress, cancellation."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from code_factory.agents.roles import ANALYST_AGENT_ID, DEVELOPER_AGENT_ID
from code_factory.execution.models import ExecutionStatus
from code_factory.execution.service import ExecutionServiceError
from tests.test_mcp_tool_service import (
    PRINCIPAL,
    FakeExecutions,
    FakeLaunchService,
    make_record,
    make_service,
)
from tests.test_workflow_service import (
    RoleHandler,
    _full_plan,
    _plan_record,
    build_workflow,
)


async def test_failed_execution_returns_durable_record_details() -> None:
    record = make_record(
        status=ExecutionStatus.FAILED,
        phase="agent_workflow",
        error={
            "code": "configuration_unavailable",
            "message": "No working configuration file or template exists for '.env'.",
        },
        jira_publication={"status": "succeeded", "mode": "on_hold", "comment_posted": True},
    )
    executions = FakeExecutions([record])
    launch = FakeLaunchService(
        error=ExecutionServiceError(
            "No working configuration file or template exists for '.env'.",
            code="configuration_unavailable",
            status_code=500,
            details={"execution_id": record.execution_id, "blocking_findings": []},
        )
    )
    service = make_service(launch, executions, poll=0.005)

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
    )

    assert result.ok is False
    assert result.execution_id == record.execution_id
    assert result.status == "Failed"
    assert result.phase == "agent_workflow"
    assert result.branch is not None
    assert result.branch.name == "feature/ABC-1"
    assert result.jira is not None
    assert result.jira["status"] == "succeeded"
    assert result.error is not None
    assert result.error.code == "configuration_unavailable"
    assert "Execution exec-1 is Failed" in result.summary


async def test_pre_record_rejection_stays_rejected() -> None:
    launch = FakeLaunchService(
        error=ExecutionServiceError("The Worker is busy.", code="worker_busy", status_code=409)
    )
    service = make_service(launch)

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
    )

    assert result.ok is False
    assert result.status == "Rejected"
    assert result.execution_id is None
    assert result.error is not None
    assert result.error.code == "worker_busy"


async def test_progress_reports_the_active_workflow_stage() -> None:
    record = make_record(status=ExecutionStatus.RUNNING, phase="agent_workflow")
    executions = FakeExecutions()
    workflow = SimpleNamespace(
        stages=[
            SimpleNamespace(
                agent_id="CODEBASE_ANALYST_AGENT",
                order=1,
                status="completed",
                review_round=None,
            ),
            SimpleNamespace(
                agent_id="DEVELOPER_AGENT",
                order=2,
                status="running",
                review_round=2,
            ),
        ]
    )
    executions.workflow_for_user = lambda _user_key, _execution_id: workflow  # type: ignore[attr-defined]
    launch = FakeLaunchService(record, delay=0.05, executions=executions)
    service = make_service(launch, executions, poll=0.005)
    updates: list[tuple[float, str]] = []

    async def progress(percent: float, message: str) -> None:
        updates.append((percent, message))

    result = await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
        progress=progress,
    )

    stage_message = "Engineering workflow: DEVELOPER_AGENT is running (review round 2)"
    assert (67.0, stage_message) in updates
    assert stage_message in result.progress_messages
    assert result.ok is True


class GracefulExecutions(FakeExecutions):
    def __init__(self, cancel_event: asyncio.Event) -> None:
        super().__init__([])
        self.cancel_event = cancel_event

    def cancel(self, user_key: str, execution_id: str):
        record = super().cancel(user_key, execution_id)
        self.cancel_event.set()
        return record


class CancelAwareLaunch:
    def __init__(self, record, executions: FakeExecutions, cancel_event: asyncio.Event) -> None:
        self.record = record
        self.executions = executions
        self.cancel_event = cancel_event
        self.force_cancelled = False

    async def launch(self, **_kwargs: object):
        self.executions.records.append(self.record)
        try:
            await self.cancel_event.wait()
        except asyncio.CancelledError:
            self.force_cancelled = True
            raise
        raise ExecutionServiceError(
            "The Execution was cancelled.",
            code="execution_cancelled",
            status_code=409,
            details={"execution_id": self.record.execution_id},
        )


async def test_cancellation_lets_the_launch_task_finish_gracefully() -> None:
    record = make_record(status=ExecutionStatus.RUNNING, phase="agent_workflow")
    cancel_event = asyncio.Event()
    executions = GracefulExecutions(cancel_event)
    launch = CancelAwareLaunch(record, executions, cancel_event)
    service = make_service(launch, executions, poll=0.005)  # type: ignore[arg-type]

    task = asyncio.create_task(
        service.create_from_ticket(principal=PRINCIPAL, ticket="ABC-1", repository="org/repo")
    )
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert executions.cancelled == [("alice", record.execution_id)]
    assert record.status is ExecutionStatus.CANCELLED
    assert launch.force_cancelled is False


async def test_hard_cancellation_persists_workflow_and_run_records(tmp_path: Path) -> None:
    developer_started = asyncio.Event()

    async def developer(agent_id: str, call: int, messages, tools):
        developer_started.set()
        await asyncio.Event().wait()

    handler = RoleHandler(overrides={DEVELOPER_AGENT_ID: developer})
    (
        service,
        context,
        _provider,
        storage,
        workflow_store,
        _run_store,
        registry,
        _repo,
        _sleeps,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))
    task = asyncio.create_task(service.run(context, plan=plan))
    try:
        await asyncio.wait_for(developer_started.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()

    final = workflow_store.get(user_key="alice", execution_id=context.execution_id)
    assert final is not None
    assert final.status == "cancelled"
    assert final.finished_at is not None
    assert final.error is not None and final.error["code"] == "cancelled"
    assert [stage.agent_id for stage in final.stages] == [ANALYST_AGENT_ID]

    run_keys = [key for key in storage.list_keys() if key.startswith("runtime/")]
    runs = [storage.read_json(key) for key in run_keys]
    developer_runs = [run for run in runs if run["agent_id"] == DEVELOPER_AGENT_ID]
    assert len(developer_runs) == 1
    assert developer_runs[0]["status"] == "failed"
    assert developer_runs[0]["error"]["code"] == "cancelled"


class PublishingLaunch:
    def __init__(
        self,
        record,
        executions: FakeExecutions,
        finish_event: asyncio.Event,
    ) -> None:
        self.record = record
        self.executions = executions
        self.finish_event = finish_event
        self.force_cancelled = False

    async def launch(self, **_kwargs: object):
        self.executions.records.append(self.record)
        try:
            await self.finish_event.wait()
        except asyncio.CancelledError:
            self.force_cancelled = True
            raise
        return self.record


class RefusingExecutions(FakeExecutions):
    def __init__(self) -> None:
        super().__init__([])
        self.cancel_calls: list[tuple[str, str]] = []

    def cancel(self, user_key: str, execution_id: str):
        self.cancel_calls.append((user_key, execution_id))
        raise ExecutionServiceError(
            "The Execution cannot be cancelled while Git publication is in progress.",
            code="cancellation_unavailable",
            status_code=409,
        )


async def test_cancellation_is_refused_while_git_publication_is_in_progress() -> None:
    record = make_record(status=ExecutionStatus.RUNNING, phase="publishing_git")
    executions = RefusingExecutions()
    finish_event = asyncio.Event()
    launch = PublishingLaunch(record, executions, finish_event)
    service = make_service(launch, executions, poll=0.005)  # type: ignore[arg-type]

    task = asyncio.create_task(
        service.create_from_ticket(principal=PRINCIPAL, ticket="ABC-1", repository="org/repo")
    )
    await asyncio.sleep(0.02)
    try:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert executions.cancel_calls == [("alice", record.execution_id)]
        assert launch.force_cancelled is False
        assert record.status is ExecutionStatus.RUNNING
        assert record.phase == "publishing_git"
    finally:
        finish_event.set()
        await asyncio.sleep(0.01)


async def test_timeout_result_reports_the_current_record_status() -> None:
    record = make_record(status=ExecutionStatus.RUNNING, phase="plan_ready")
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
    assert result.status == "Cancelled"
    assert result.phase == "plan_ready"
    assert result.progress_messages


class _CancellingTool:
    def __init__(self) -> None:
        from code_factory.tools.base import ToolSpec

        self.spec = ToolSpec(
            name="cancel_me",
            description="Raise a tool cancellation.",
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        )

    async def execute(self, _arguments, _context):
        from code_factory.tools.base import ToolCancelled

        raise ToolCancelled("The Execution was cancelled.")


async def test_tool_cancelled_is_recorded_as_cancelled_agent_run(tmp_path: Path) -> None:
    from code_factory.integrations.llm.base import LlmResponse, LlmToolCall
    from code_factory.runtime.agent_runtime import AgentRuntimeError
    from tests.test_agent_runtime import make_agent, request, setup_runtime

    def handler(messages, tools, tool_choice, call_number):
        return LlmResponse(
            content=None,
            tool_calls=[LlmToolCall(id="call-1", name="cancel_me", arguments={})],
            model="fake-model",
        )

    runtime, _provider, storage, repo, _ = setup_runtime(tmp_path, handler, tool=_CancellingTool())

    with pytest.raises(AgentRuntimeError) as error:
        await runtime.run(request(make_agent(tools=("cancel_me",)), repo))

    assert error.value.code == "cancelled"
    keys = storage.list_keys()
    assert keys
    raw = storage.read_json(keys[0])
    assert raw["status"] == "failed"
    assert raw["error"]["code"] == "cancelled"


async def test_runtime_cancellation_interrupts_an_in_flight_llm_call(tmp_path: Path) -> None:
    import uuid

    from code_factory.execution.cancellation import CancellationController
    from code_factory.runtime.agent_runtime import AgentRunRequest, AgentRuntimeError
    from code_factory.tools.base import ToolContext
    from tests.test_agent_runtime import make_agent, setup_runtime

    started = asyncio.Event()

    async def handler(messages, tools, tool_choice, call_number):
        started.set()
        await asyncio.Event().wait()

    runtime, _provider, storage, repo, _ = setup_runtime(tmp_path, handler)
    controller = CancellationController()
    agent = make_agent()
    request = AgentRunRequest(
        agent=agent,
        context=ToolContext(
            execution_id=str(uuid.uuid4()),
            owner_key="alice",
            workspace_path=repo,
            agent_id=agent.agent_id,
            cancellation=controller,
        ),
        artifacts=[],
    )

    task = asyncio.create_task(runtime.run(request))
    await asyncio.wait_for(started.wait(), timeout=2)
    controller.request_cancel()
    with pytest.raises(AgentRuntimeError) as error:
        await asyncio.wait_for(task, timeout=2)

    assert error.value.code == "cancelled"
    runs = [storage.read_json(key) for key in storage.list_keys()]
    assert any(run["error"]["code"] == "cancelled" for run in runs)


class CountingExecutions(FakeExecutions):
    def __init__(self, records=None) -> None:
        super().__init__(records)
        self.list_calls = 0
        self.get_calls = 0

    def list_for_user(self, user_key: str):
        self.list_calls += 1
        return super().list_for_user(user_key)

    def get_for_user(self, user_key: str, execution_id: str):
        self.get_calls += 1
        for record in self.records:
            if record.execution_id == execution_id and record.owner.user_key == user_key:
                return record
        raise ExecutionServiceError(
            "Execution not found.", code="execution_not_found", status_code=404
        )


async def test_polling_reuses_the_known_execution_record() -> None:
    record = make_record(status=ExecutionStatus.RUNNING, phase="agent_workflow")
    executions = CountingExecutions()
    launch = FakeLaunchService(record, delay=0.06, executions=executions)
    service = make_service(launch, executions, poll=0.005)

    await service.create_from_ticket(
        principal=PRINCIPAL,
        ticket="ABC-1",
        repository="org/repo",
    )

    # One list call for the idempotency check and at most one to discover the
    # record; every later poll reads only the cached Execution.
    assert executions.list_calls <= 2
    assert executions.get_calls >= 1
