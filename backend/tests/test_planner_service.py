"""Planner service: bounded attempts, validation feedback, and revision."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from code_factory.agents.registry import AgentRegistry
from code_factory.execution.cancellation import CancellationController
from code_factory.integrations.llm.base import (
    LlmAuthenticationError,
    LlmResponse,
    LlmTimeoutError,
    LlmToolCall,
)
from code_factory.planner.service import (
    PLANNER_CONTRACT,
    PlannerContext,
    PlannerService,
    PlanningError,
)
from code_factory.planner.store import JsonPlanStore, PlanRecord
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.builtin import default_agent_tools
from code_factory.tools.redaction import SecretRedactor
from code_factory.tools.registry import ToolRegistry
from tests.fakes import FakeLlmProvider

_STORAGE_RETRY = {"max_attempts": 5, "delays_seconds": [2, 4, 8, 16]}


def test_planner_contract_documents_exact_shapes_and_role_outputs() -> None:
    """The live DeepSeek Planner misread these shapes; the contract must be explicit."""
    assert "N=1 -> []" in PLANNER_CONTRACT
    assert "N=3 -> [2, 4]" in PLANNER_CONTRACT
    assert "N=5 -> [2, 4, 8, 16]" in PLANNER_CONTRACT
    assert "runtime:<artifact>" in PLANNER_CONTRACT
    assert "agent:<AGENT_ID>:<output_name>" in PLANNER_CONTRACT
    assert "Runtime result contracts" in PLANNER_CONTRACT
    assert 'kind "markdown"' in PLANNER_CONTRACT
    assert "do not invent JSON output schemas" in PLANNER_CONTRACT
    assert "for every agent" in PLANNER_CONTRACT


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
        "description: Test agent for planner service.",
        "schema_version: 1",
    ]
    if tools is not None:
        lines.append(f"tools: {tools}")
    lines.extend(["---", "", "Follow the Execution Plan.", ""])
    (directory / filename).write_text("\n".join(lines), encoding="utf-8")


def make_registry(
    tmp_path: Path,
    *,
    planner: bool = True,
    agents: bool = True,
) -> AgentRegistry:
    directory = tmp_path / "agents"
    directory.mkdir()
    if planner:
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
    return registry


def make_context(
    tmp_path: Path,
    *,
    summary: str | None = "Fix login",
    cancelled: bool = False,
    profile: str | None = "Repository profile.\n",
) -> PlannerContext:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    if profile is not None:
        (workspace / "CODE_FACTORY.md").write_text(profile, encoding="utf-8")
    controller = CancellationController()
    if cancelled:
        controller.request_cancel()
    return PlannerContext(
        execution_id=str(uuid.uuid4()),
        owner_key="alice",
        jira_issue_key="ABC-123",
        jira_issue_summary=summary,
        repository_full_name="org/repo",
        task_branch="feature/ABC-123-fix-login",
        workspace_path=workspace,
        cancellation=controller,
    )


def valid_plan(context: PlannerContext, *, notes: str = "Initial plan.") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "task": context.task,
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
                "retry_policy": dict(_STORAGE_RETRY),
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
                "retry_policy": dict(_STORAGE_RETRY),
            },
        ],
        "stop_conditions": ["requirements_contradictory"],
        "notes": notes,
    }


def invalid_plan(context: PlannerContext) -> dict[str, Any]:
    return {"schema_version": 1, "task": context.task}


class Sequence:
    """Return the next response or raise the next exception."""

    def __init__(self, values: list[Any]) -> None:
        self.values = list(values)
        self.calls = 0
        self.messages: list[list[dict[str, Any]]] = []
        self.tools: list[Any] = []

    def __call__(self, messages, tools, tool_choice, call_number):
        self.calls += 1
        self.messages.append(list(messages))
        self.tools.append(tools)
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
    *,
    max_attempts: int = 5,
) -> tuple[PlannerService, JsonPlanStore, FakeLlmProvider, list[float]]:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    storage = JsonFileStorage(tmp_path / "storage")
    store = JsonPlanStore(storage)
    provider = FakeLlmProvider(sequence)
    service = PlannerService(
        provider=provider,
        registry=registry,
        store=store,
        max_context_chars=120_000,
        redactor=SecretRedactor(["super-secret"]),
        now=lambda: datetime(2026, 1, 1, tzinfo=UTC),
        sleep=fake_sleep,
        max_attempts=max_attempts,
    )
    return service, store, provider, sleeps


async def test_valid_plan_is_persisted_with_metadata(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    sequence = Sequence([valid_plan(context)])
    service, store, provider, sleeps = make_service(tmp_path, registry, sequence)

    record = await service.create_plan(context)

    assert record.revision == 1
    assert record.status == "valid"
    assert record.attempts == 1
    assert record.model == "fake-planner"
    assert record.plan["task"] == context.task
    assert store.get(user_key="alice", execution_id=context.execution_id) == record
    assert service.get(user_key="alice", execution_id=context.execution_id) == record
    assert len(provider.calls) == 1
    assert sleeps == []
    assert sequence.tools == [None]


async def test_invalid_plan_is_retried_with_feedback(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    sequence = Sequence([invalid_plan(context), valid_plan(context)])
    service, _, provider, sleeps = make_service(tmp_path, registry, sequence)

    record = await service.create_plan(context)

    assert record.attempts == 2
    assert len(provider.calls) == 2
    assert sleeps == [2]
    feedback = sequence.messages[1][-1]["content"]
    assert "VALIDATION ERRORS" in feedback
    assert "schema_violation" in feedback


async def test_five_invalid_plans_exhaust_with_standard_delays(
    tmp_path: Path,
) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    sequence = Sequence([invalid_plan(context)])
    service, store, provider, sleeps = make_service(tmp_path, registry, sequence)

    with pytest.raises(PlanningError) as exc_info:
        await service.create_plan(context)

    assert exc_info.value.code == "plan_invalid"
    assert exc_info.value.attempts == 5
    assert exc_info.value.issues
    assert len(provider.calls) == 5
    assert sleeps == [2, 4, 8, 16]
    assert store.get(user_key="alice", execution_id=context.execution_id) is None


async def test_authentication_failure_is_not_retried(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    sequence = Sequence([LlmAuthenticationError("bad credentials")])
    service, _, provider, sleeps = make_service(tmp_path, registry, sequence)

    with pytest.raises(PlanningError) as exc_info:
        await service.create_plan(context)

    assert exc_info.value.code == "llm_authentication_failed"
    assert len(provider.calls) == 1
    assert sleeps == []


async def test_transient_llm_error_is_retried(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    sequence = Sequence([LlmTimeoutError("timeout"), valid_plan(context)])
    service, _, provider, sleeps = make_service(tmp_path, registry, sequence)

    record = await service.create_plan(context)

    assert record.attempts == 2
    assert len(provider.calls) == 2
    assert sleeps == [2]


async def test_tool_calls_are_rejected_and_retried(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    tool_response = LlmResponse(
        content=None,
        tool_calls=[LlmToolCall(id="1", name="read_file", arguments={})],
        model="fake-planner",
    )
    sequence = Sequence([tool_response, valid_plan(context)])
    service, _, provider, sleeps = make_service(tmp_path, registry, sequence)

    record = await service.create_plan(context)

    assert record.attempts == 2
    assert len(provider.calls) == 2
    assert sleeps == [2]
    assert "plan_tool_calls_not_allowed" in sequence.messages[1][-1]["content"]


async def test_malformed_json_is_retried(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    sequence = Sequence(["not json", valid_plan(context)])
    service, _, provider, _ = make_service(tmp_path, registry, sequence)

    record = await service.create_plan(context)

    assert record.attempts == 2
    assert len(provider.calls) == 2


async def test_cancellation_before_the_first_call(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path, cancelled=True)
    sequence = Sequence([valid_plan(context)])
    service, store, provider, _ = make_service(tmp_path, registry, sequence)

    with pytest.raises(PlanningError) as exc_info:
        await service.create_plan(context)

    assert exc_info.value.code == "execution_cancelled"
    assert exc_info.value.cancelled is True
    assert len(provider.calls) == 0
    assert store.get(user_key="alice", execution_id=context.execution_id) is None


async def test_no_selectable_agents_fails_fast(tmp_path: Path) -> None:
    registry = make_registry(tmp_path, planner=True, agents=False)
    context = make_context(tmp_path)
    sequence = Sequence([valid_plan(context)])
    service, _, provider, sleeps = make_service(tmp_path, registry, sequence)

    with pytest.raises(PlanningError) as exc_info:
        await service.create_plan(context)

    assert exc_info.value.code == "no_plan_agents"
    assert len(provider.calls) == 0
    assert sleeps == []


async def test_missing_planner_definition_fails_fast(tmp_path: Path) -> None:
    registry = make_registry(tmp_path, planner=False, agents=True)
    context = make_context(tmp_path)
    sequence = Sequence([valid_plan(context)])
    service, _, provider, _ = make_service(tmp_path, registry, sequence)

    with pytest.raises(PlanningError) as exc_info:
        await service.create_plan(context)

    assert exc_info.value.code == "planner_not_registered"
    assert len(provider.calls) == 0


async def test_missing_profile_fails_fast(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path, profile=None)
    sequence = Sequence([valid_plan(context)])
    service, _, provider, _ = make_service(tmp_path, registry, sequence)

    with pytest.raises(PlanningError) as exc_info:
        await service.create_plan(context)

    assert exc_info.value.code == "profile_missing"
    assert len(provider.calls) == 0


async def test_prompt_contains_task_profile_catalog_and_schema(
    tmp_path: Path,
) -> None:
    registry = make_registry(tmp_path)
    context = make_context(
        tmp_path,
        profile="Profile marker.\nsecret=super-secret\n",
    )
    sequence = Sequence([valid_plan(context)])
    service, _, provider, _ = make_service(tmp_path, registry, sequence)

    await service.create_plan(context)

    request = provider.calls[0]
    system = request.messages[0]["content"]
    user = request.messages[1]["content"]
    assert "Runtime planning contract" in system
    assert "ABC-123" in user
    assert "Profile marker." in user
    assert "ANALYST_AGENT" in user
    assert "EXECUTION PLAN JSON SCHEMA" in user
    assert "super-secret" not in system + user


async def test_authorized_agent_can_request_a_revision(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    initial = valid_plan(context)
    revised = valid_plan(context, notes="Revised after review.")
    sequence = Sequence([initial, revised])
    service, store, provider, _ = make_service(tmp_path, registry, sequence)
    current = await service.create_plan(context)

    updated = await service.request_revision(
        context,
        current=current,
        requester_agent_id="ANALYST_AGENT",
        reason="Reviewer needs a separate review step.",
    )

    assert updated.plan_id == current.plan_id
    assert updated.revision == 2
    assert updated.change_note is not None
    assert "ANALYST_AGENT" in updated.change_note
    assert updated.plan["notes"] == "Revised after review."
    assert store.get(user_key="alice", execution_id=context.execution_id) == updated
    assert len(provider.calls) == 2
    revision_prompt = sequence.messages[1][1]["content"]
    assert "REVISION REQUEST" in revision_prompt
    assert "CURRENT PLAN" in revision_prompt


async def test_unplanned_agent_cannot_request_a_revision(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    sequence = Sequence([valid_plan(context)])
    service, _, provider, _ = make_service(tmp_path, registry, sequence)
    current = await service.create_plan(context)

    with pytest.raises(PlanningError) as exc_info:
        await service.request_revision(
            context,
            current=current,
            requester_agent_id="UNKNOWN_AGENT",
            reason="Please add me.",
        )

    assert exc_info.value.code == "revision_not_authorized"
    assert len(provider.calls) == 1


async def test_invalid_revision_keeps_the_current_plan(tmp_path: Path) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    sequence = Sequence([valid_plan(context), invalid_plan(context)])
    service, store, provider, _ = make_service(tmp_path, registry, sequence)
    current = await service.create_plan(context)

    with pytest.raises(PlanningError) as exc_info:
        await service.request_revision(
            context,
            current=current,
            requester_agent_id="ANALYST_AGENT",
            reason="Try a different plan.",
        )

    assert exc_info.value.code == "plan_invalid"
    assert len(provider.calls) == 6
    assert store.get(user_key="alice", execution_id=context.execution_id) == current


def test_plan_store_redacts_content_and_preserves_numeric_usage(
    tmp_path: Path,
) -> None:
    store = JsonPlanStore(
        JsonFileStorage(tmp_path / "storage"),
        redactor=SecretRedactor(["super-secret"]),
    )
    now = datetime(2026, 1, 1, tzinfo=UTC)
    record = PlanRecord(
        plan_id=str(uuid.uuid4()),
        execution_id=str(uuid.uuid4()),
        owner_key="alice",
        revision=1,
        plan={"schema_version": 1, "notes": "super-secret"},
        status="valid",
        created_at=now,
        updated_at=now,
        change_note="note",
        attempts=1,
        model="fake-planner",
        usage={"total_tokens": 7, "prompt_tokens": 3},
    )

    store.save(record)
    loaded = store.get(user_key="alice", execution_id=record.execution_id)

    assert loaded is not None
    assert loaded.usage == {"total_tokens": 7, "prompt_tokens": 3}
    assert "super-secret" not in json.dumps(loaded.plan)
    assert "***REDACTED***" in json.dumps(loaded.plan)


async def test_planner_cancellation_interrupts_an_in_flight_llm_call(tmp_path: Path) -> None:
    import asyncio

    started = asyncio.Event()

    async def handler(messages, tools, tool_choice, call_number):
        started.set()
        await asyncio.Event().wait()

    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    service, _store, _provider, _sleeps = make_service(
        tmp_path,
        registry,
        handler,  # type: ignore[arg-type]
    )
    task = asyncio.create_task(service.create_plan(context))
    await asyncio.wait_for(started.wait(), timeout=2)
    assert context.cancellation is not None
    context.cancellation.request_cancel()
    with pytest.raises(PlanningError) as error:
        await asyncio.wait_for(task, timeout=2)
    assert error.value.cancelled is True
    assert error.value.code == "execution_cancelled"
