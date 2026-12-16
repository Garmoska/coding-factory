"""Phase 6 integration: planning after INIT and runtime revision entry point."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from code_factory.agents.registry import AgentRegistry
from code_factory.execution.models import ExecutionStatus
from code_factory.execution.service import ExecutionServiceError
from code_factory.integrations.llm.base import LlmResponse
from code_factory.planner.service import PlannerService, PlanningError
from code_factory.planner.store import JsonPlanStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.builtin import default_agent_tools
from code_factory.tools.redaction import SecretRedactor
from code_factory.tools.registry import ToolRegistry
from tests.fakes import (
    FakeClock,
    FakeGitRunner,
    FakeLlmProvider,
    FakePlannerService,
    build_execution_harness,
    launch_execution_with_planning,
)

_TASK = {
    "jira_issue_key": "ABC-1",
    "jira_issue_summary": "Fix login",
    "repository": "org/repo",
    "task_branch": "feature/ABC-1",
}
_RETRY = {"max_attempts": 5, "delays_seconds": [2, 4, 8, 16]}


def _write_agent(
    directory: Path,
    filename: str,
    name: str,
    *,
    tools: str | None = None,
) -> None:
    lines = [
        "---",
        f"name: {name}",
        "description: Test agent for Phase 6 integration.",
        "schema_version: 1",
    ]
    if tools is not None:
        lines.append(f"tools: {tools}")
    lines.extend(["---", "", "Follow the Execution Plan.", ""])
    (directory / filename).write_text("\n".join(lines), encoding="utf-8")


def make_registry(tmp_path: Path, *, agents: bool = True) -> AgentRegistry:
    directory = tmp_path / "agents"
    directory.mkdir()
    _write_agent(directory, "planner.md", "PLANNER_AGENT")
    if agents:
        _write_agent(
            directory,
            "analyst.md",
            "ANALYST_AGENT",
            tools="read_file, search_text",
        )
        _write_agent(
            directory,
            "developer.md",
            "DEVELOPER_AGENT",
            tools="read_file, write_file, search_text",
        )
    tools = ToolRegistry(workspace_root=tmp_path / "workspaces")
    for tool in default_agent_tools():
        tools.register(tool)
    registry = AgentRegistry(directory, tools=tools, configured_model="deepseek-chat")
    registry.refresh()
    assert registry.errors == ()
    return registry


def make_plan(*, notes: str = "Initial plan.") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "task": dict(_TASK),
        "agents": [
            {
                "agent_id": "ANALYST_AGENT",
                "order": 1,
                "depends_on": [],
                "tools": ["read_file", "search_text"],
                "inputs": [{"name": "profile", "source": "runtime:code_factory_profile"}],
                "outputs": [{"name": "specification", "kind": "markdown"}],
                "allowed_handoffs": ["DEVELOPER_AGENT"],
                "quality_gates": [
                    {
                        "id": "spec_complete",
                        "description": "The specification is complete.",
                        "blocking": True,
                    }
                ],
                "retry_policy": dict(_RETRY),
            },
            {
                "agent_id": "DEVELOPER_AGENT",
                "order": 2,
                "depends_on": ["ANALYST_AGENT"],
                "tools": ["read_file", "write_file"],
                "inputs": [
                    {
                        "name": "spec",
                        "source": "agent:ANALYST_AGENT:specification",
                    }
                ],
                "outputs": [{"name": "implementation", "kind": "markdown"}],
                "allowed_handoffs": [],
                "quality_gates": [
                    {
                        "id": "tests_pass",
                        "description": "Local tests pass.",
                        "blocking": True,
                    }
                ],
                "retry_policy": dict(_RETRY),
            },
        ],
        "stop_conditions": ["requirements_contradictory"],
        "notes": notes,
    }


def invalid_plan() -> dict[str, Any]:
    return {"schema_version": 1, "task": dict(_TASK)}


class Sequence:
    def __init__(self, values: list[Any]) -> None:
        self.values = list(values)
        self.calls = 0

    def __call__(self, messages, tools, tool_choice, call_number):
        self.calls += 1
        value = self.values[min(call_number - 1, len(self.values) - 1)]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, LlmResponse):
            return value
        if isinstance(value, dict):
            return LlmResponse(
                content=json.dumps(value),
                model="fake-planner",
                usage={"total_tokens": 2},
            )
        return LlmResponse(content=value, model="fake-planner")


def make_service(
    tmp_path: Path,
    registry: AgentRegistry,
    sequence: Sequence,
    clock: FakeClock,
) -> tuple[PlannerService, JsonPlanStore, list[float]]:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    store = JsonPlanStore(JsonFileStorage(tmp_path / "storage"))
    service = PlannerService(
        provider=FakeLlmProvider(sequence),
        registry=registry,
        store=store,
        redactor=SecretRedactor(["super-secret"]),
        now=clock,
        sleep=fake_sleep,
    )
    return service, store, sleeps


async def test_launch_plans_after_init_and_hands_off(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    registry = make_registry(tmp_path)
    sequence = Sequence([make_plan()])
    service, store, sleeps = make_service(tmp_path, registry, sequence, clock)
    harness = build_execution_harness(
        tmp_path,
        clock=clock,
        git=FakeGitRunner(),
        planner_service=service,  # type: ignore[arg-type]
    )

    record = await launch_execution_with_planning(harness, summary="Fix login")

    assert record.status is ExecutionStatus.RUNNING
    assert record.phase == "plan_ready"
    assert record.plan_status == "valid"
    assert record.plan_revision == 1
    assert record.plan_id
    assert record.init_status == "completed"
    assert record.workspace_path is not None
    assert harness.worker.current() is not None
    assert harness.worker.current().phase == "plan_ready"
    plan = store.get(user_key="alice", execution_id=record.execution_id)
    assert plan is not None
    assert plan.plan["task"] == _TASK
    assert plan.revision == 1
    assert plan.attempts == 1
    assert sequence.calls == 1
    assert sleeps == []
    events = harness.history.list_events(
        user_key="alice",
        jira_issue_key=record.jira_issue_key,
        execution_id=record.execution_id,
    )
    event_types = [event["event_type"] for event in events]
    assert "planning_started" in event_types
    assert "plan_ready" in event_types
    harness.manager.cancel("alice", record.execution_id)


async def test_planning_failure_fails_the_execution(tmp_path: Path) -> None:
    clock = FakeClock()
    registry = make_registry(tmp_path)
    sequence = Sequence([invalid_plan()])
    service, store, sleeps = make_service(tmp_path, registry, sequence, clock)
    harness = build_execution_harness(
        tmp_path,
        clock=clock,
        git=FakeGitRunner(),
        planner_service=service,  # type: ignore[arg-type]
    )

    with pytest.raises(ExecutionServiceError) as exc_info:
        await launch_execution_with_planning(harness, summary="Fix login")

    assert exc_info.value.code == "plan_invalid"
    assert exc_info.value.status_code == 500
    execution_id = exc_info.value.details["execution_id"]
    record = harness.manager.get_for_user("alice", execution_id)
    assert record.status is ExecutionStatus.FAILED
    assert record.error is not None and record.error["code"] == "plan_invalid"
    assert record.plan_status == "failed"
    assert harness.worker.observe() is None
    assert store.get(user_key="alice", execution_id=execution_id) is None
    assert sequence.calls == 5
    assert sleeps == [2, 4, 8, 16]
    assert record.workspace_path is not None
    assert Path(record.workspace_path).is_dir()
    _, events = harness.manager.history_for_user("alice", execution_id)
    event_types = [event["event_type"] for event in events]
    assert "planning_started" in event_types
    assert "plan_ready" not in event_types


async def test_no_executable_agents_fails_fast(tmp_path: Path) -> None:
    clock = FakeClock()
    registry = make_registry(tmp_path, agents=False)
    sequence = Sequence([make_plan()])
    service, _, _ = make_service(tmp_path, registry, sequence, clock)
    harness = build_execution_harness(
        tmp_path,
        clock=clock,
        git=FakeGitRunner(),
        planner_service=service,  # type: ignore[arg-type]
    )

    with pytest.raises(ExecutionServiceError) as exc_info:
        await launch_execution_with_planning(harness, summary="Fix login")

    assert exc_info.value.code == "no_plan_agents"
    assert sequence.calls == 0
    execution_id = exc_info.value.details["execution_id"]
    record = harness.manager.get_for_user("alice", execution_id)
    assert record.status is ExecutionStatus.FAILED
    assert harness.worker.observe() is None


async def test_cancelled_planning_marks_the_execution_cancelled(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    planner = FakePlannerService(
        error=PlanningError(
            "cancelled",
            code="execution_cancelled",
            cancelled=True,
        )
    )
    harness = build_execution_harness(
        tmp_path,
        clock=clock,
        git=FakeGitRunner(),
        planner_service=planner,  # type: ignore[arg-type]
    )

    with pytest.raises(ExecutionServiceError) as exc_info:
        await launch_execution_with_planning(harness, summary="Fix login")

    assert exc_info.value.code == "execution_cancelled"
    assert exc_info.value.status_code == 409
    execution_id = exc_info.value.details["execution_id"]
    record = harness.manager.get_for_user("alice", execution_id)
    assert record.status is ExecutionStatus.CANCELLED
    assert harness.worker.observe() is None


async def test_runtime_revision_entry_point_updates_the_execution(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    registry = make_registry(tmp_path)
    sequence = Sequence([make_plan(), make_plan(notes="Revised plan.")])
    service, store, _ = make_service(tmp_path, registry, sequence, clock)
    harness = build_execution_harness(
        tmp_path,
        clock=clock,
        git=FakeGitRunner(),
        planner_service=service,  # type: ignore[arg-type]
    )
    record = await launch_execution_with_planning(harness, summary="Fix login")

    revised = await harness.manager.request_plan_revision(
        user_key="alice",
        execution_id=record.execution_id,
        requester_agent_id="ANALYST_AGENT",
        reason="Add a separate review step.",
    )

    assert revised.revision == 2
    assert revised.plan["notes"] == "Revised plan."
    stored = store.get(user_key="alice", execution_id=record.execution_id)
    assert stored is not None and stored.revision == 2
    updated = harness.manager.get_for_user("alice", record.execution_id)
    assert updated.plan_revision == 2
    assert updated.plan_status == "valid"
    _, events = harness.manager.history_for_user("alice", record.execution_id)
    assert "plan_revised" in [event["event_type"] for event in events]
    harness.manager.cancel("alice", record.execution_id)
