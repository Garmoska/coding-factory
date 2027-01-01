"""Phase 7 engineering workflow tests: roles, review-fix, gates, and context."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from pathlib import Path
from typing import Any

from code_factory.agents.registry import AgentRegistry
from code_factory.agents.roles import (
    ANALYST_AGENT_ID,
    CODEBASE_ANALYST_AGENT_ID,
    DEVELOPER_AGENT_ID,
    E2E_TESTER_AGENT_ID,
    REVIEWER_AGENT_ID,
    TESTER_AGENT_ID,
)
from code_factory.execution.cancellation import CancellationController
from code_factory.execution.models import utc_now
from code_factory.integrations.llm.base import LlmResponse, LlmToolCall
from code_factory.planner.schema import validate_plan
from code_factory.planner.store import PlanRecord
from code_factory.runtime.agent_runtime import AgentRuntime
from code_factory.runtime.context import ContextAssembler
from code_factory.runtime.store import JsonAgentRunStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.builtin import default_agent_tools
from code_factory.tools.redaction import SecretRedactor
from code_factory.tools.registry import ToolRegistry
from code_factory.workflow.service import (
    AgentWorkflowService,
    WorkflowContext,
)
from code_factory.workflow.store import JsonWorkflowStore
from tests.fakes import FakeLlmProvider

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENTS_DIR = REPO_ROOT / ".claude" / "agents"
_RETRY = {"max_attempts": 5, "delays_seconds": [2, 4, 8, 16]}
_SECRET = "super-secret-value"


def _agent(
    agent_id: str,
    order: int,
    *,
    tools: list[str],
    depends_on: list[str] | None = None,
    inputs: list[dict[str, str]] | None = None,
    outputs: list[dict[str, Any]] | None = None,
    handoffs: list[str] | None = None,
    gates: list[dict[str, Any]] | None = None,
    retry_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "agent_id": agent_id,
        "order": order,
        "depends_on": list(depends_on or []),
        "tools": list(tools),
        "inputs": list(inputs or []),
        "outputs": list(outputs or [{"name": "result", "kind": "markdown"}]),
        "allowed_handoffs": list(handoffs or []),
        "quality_gates": list(gates or [{"id": "gate", "description": "Gate.", "blocking": True}]),
        "retry_policy": dict(retry_policy or _RETRY),
    }


def _task(context: WorkflowContext) -> dict[str, Any]:
    return {
        "jira_issue_key": context.jira_issue_key,
        "jira_issue_summary": context.jira_issue_summary,
        "repository": context.repository_full_name,
        "task_branch": context.task_branch,
    }


def _full_plan(context: WorkflowContext, *, include_e2e: bool = False) -> dict[str, Any]:
    agents = [
        _agent(
            ANALYST_AGENT_ID,
            1,
            tools=["read_file", "search_text"],
            inputs=[{"name": "profile", "source": "runtime:code_factory_profile"}],
            outputs=[{"name": "specification", "kind": "markdown"}],
            handoffs=[DEVELOPER_AGENT_ID],
            gates=[
                {
                    "id": "spec_complete",
                    "description": "Acceptance criteria are explicit.",
                    "blocking": True,
                }
            ],
        ),
        _agent(
            DEVELOPER_AGENT_ID,
            2,
            tools=["read_file", "write_file", "search_text"],
            depends_on=[ANALYST_AGENT_ID],
            inputs=[{"name": "spec", "source": f"agent:{ANALYST_AGENT_ID}:specification"}],
            outputs=[{"name": "implementation", "kind": "markdown"}],
            handoffs=[TESTER_AGENT_ID],
            gates=[
                {
                    "id": "tests_pass",
                    "description": "Local tests pass.",
                    "blocking": True,
                }
            ],
        ),
        _agent(
            TESTER_AGENT_ID,
            3,
            tools=["read_file", "search_text", "write_test_file"],
            depends_on=[DEVELOPER_AGENT_ID],
            inputs=[
                {
                    "name": "implementation",
                    "source": f"agent:{DEVELOPER_AGENT_ID}:implementation",
                }
            ],
            outputs=[{"name": "test_report", "kind": "markdown"}],
            handoffs=[DEVELOPER_AGENT_ID],
            gates=[
                {
                    "id": "tests_executed",
                    "description": "Required tests were executed.",
                    "blocking": True,
                }
            ],
        ),
    ]
    if include_e2e:
        agents.append(
            _agent(
                E2E_TESTER_AGENT_ID,
                4,
                tools=["read_file", "search_text", "write_test_file"],
                depends_on=[DEVELOPER_AGENT_ID, TESTER_AGENT_ID],
                inputs=[
                    {
                        "name": "implementation",
                        "source": f"agent:{DEVELOPER_AGENT_ID}:implementation",
                    },
                    {
                        "name": "test_report",
                        "source": f"agent:{TESTER_AGENT_ID}:test_report",
                    },
                ],
                outputs=[{"name": "e2e_report", "kind": "markdown"}],
                handoffs=[DEVELOPER_AGENT_ID],
                gates=[
                    {
                        "id": "e2e_passed",
                        "description": "End-to-end scenarios pass.",
                        "blocking": True,
                    }
                ],
            )
        )
    agents.append(
        _agent(
            REVIEWER_AGENT_ID,
            5 if include_e2e else 4,
            tools=["read_file", "search_text"],
            depends_on=[TESTER_AGENT_ID],
            inputs=[
                {
                    "name": "implementation",
                    "source": f"agent:{DEVELOPER_AGENT_ID}:implementation",
                },
                {
                    "name": "test_report",
                    "source": f"agent:{TESTER_AGENT_ID}:test_report",
                },
            ],
            outputs=[{"name": "review_report", "kind": "markdown"}],
            handoffs=[DEVELOPER_AGENT_ID],
            gates=[
                {
                    "id": "review_approved",
                    "description": "The independent review is approved.",
                    "blocking": True,
                }
            ],
        )
    )
    return {
        "schema_version": 1,
        "task": _task(context),
        "agents": agents,
        "stop_conditions": ["requirements_contradictory"],
        "notes": "Workflow test plan.",
    }


def _analyst_only_plan(context: WorkflowContext) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "task": _task(context),
        "agents": [
            _agent(
                ANALYST_AGENT_ID,
                1,
                tools=["read_file", "search_text"],
                inputs=[{"name": "profile", "source": "runtime:code_factory_profile"}],
                outputs=[{"name": "specification", "kind": "markdown"}],
                gates=[
                    {
                        "id": "spec_complete",
                        "description": "Acceptance criteria are explicit.",
                        "blocking": True,
                    }
                ],
            )
        ],
        "stop_conditions": ["requirements_contradictory"],
    }


def _plan_record(
    registry: AgentRegistry,
    context: WorkflowContext,
    plan: dict[str, Any],
    *,
    revision: int = 1,
) -> PlanRecord:
    normalized = validate_plan(plan, expected_task=_task(context), registry=registry)
    now = utc_now()
    return PlanRecord(
        plan_id=f"plan-{context.execution_id}",
        execution_id=context.execution_id,
        owner_key=context.owner_key,
        revision=revision,
        plan=normalized,
        status="valid",
        created_at=now,
        updated_at=now,
        change_note="Initial plan." if revision == 1 else "Revised plan.",
        attempts=1,
        model="fake-model",
    )


def default_structured(agent_id: str) -> dict[str, Any]:
    if agent_id == ANALYST_AGENT_ID:
        return {
            "role": "analyst",
            "problem_statement": "Implement the ticket.",
            "requirements": ["The change works."],
            "acceptance_criteria": ["Tests pass."],
        }
    if agent_id == DEVELOPER_AGENT_ID:
        return {
            "role": "developer",
            "changes": [{"path": "src/app.py", "summary": "Changed."}],
            "checks": [{"command": "pytest", "passed": True}],
        }
    if agent_id == TESTER_AGENT_ID:
        return {
            "role": "tester",
            "tests_passed": True,
            "retest_scope": ["unit"],
            "commands": [{"command": "pytest", "passed": True}],
            "defects": [],
        }
    if agent_id == E2E_TESTER_AGENT_ID:
        return {
            "role": "e2e_tester",
            "passed": True,
            "scenarios": [{"id": "S1", "status": "passed"}],
        }
    if agent_id == REVIEWER_AGENT_ID:
        return {
            "role": "reviewer",
            "verdict": "approved",
            "blocking_findings": [],
            "non_blocking_findings": [],
        }
    return {"role": "agent"}


def envelope(
    agent_id: str,
    *,
    status: str = "completed",
    structured: dict[str, Any] | None = None,
    report: str = "## Report\nDone.",
    errors: list[str] | None = None,
    requested_plan_revision: bool = False,
) -> LlmResponse:
    payload = {
        "schema_version": 1,
        "agent_id": agent_id,
        "status": status,
        "summary": f"{agent_id} finished.",
        "report_markdown": report,
        "structured_result": structured if structured is not None else default_structured(agent_id),
        "errors": list(errors or []),
        "requested_plan_revision": requested_plan_revision,
    }
    return LlmResponse(content=json.dumps(payload), model="fake-model")


def agent_id_from_messages(messages: list[dict[str, Any]]) -> str:
    match = re.search(r'"agent_id": "([^"]+)"', messages[0]["content"])
    assert match is not None
    return match.group(1)


class RoleHandler:
    """Dispatch a deterministic envelope per agent, with optional overrides."""

    def __init__(self, overrides: dict[str, Any] | None = None) -> None:
        self.overrides = overrides or {}
        self.calls: list[dict[str, Any]] = []
        self.counts: dict[str, int] = {}

    def __call__(self, messages, tools, tool_choice, call_number):
        agent_id = agent_id_from_messages(messages)
        self.counts[agent_id] = self.counts.get(agent_id, 0) + 1
        self.calls.append(
            {
                "agent_id": agent_id,
                "messages": messages,
                "tools": tools,
                "call": self.counts[agent_id],
            }
        )
        override = self.overrides.get(agent_id)
        if override is not None:
            return override(
                agent_id,
                self.counts[agent_id],
                messages,
                tools,
            )
        return envelope(agent_id)


def build_workflow(
    tmp_path: Path,
    *,
    handler: Any,
    max_review_attempts: int = 5,
    max_plan_revisions: int = 2,
    registry: AgentRegistry | None = None,
    profile_extra: str = "",
):
    root = tmp_path / "workspaces"
    repo = root / "alice" / str(uuid.uuid4()) / "repo"
    repo.mkdir(parents=True)
    (repo / "CODE_FACTORY.md").write_text(
        "# Code Factory Repository Profile\n\n"
        "Last Updated: 2026-01-01\n\n"
        "## Repository\n- Test repository.\n" + profile_extra,
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("value = 1\n", encoding="utf-8")

    storage = JsonFileStorage(tmp_path / "storage")
    redactor = SecretRedactor([_SECRET])
    tools = ToolRegistry(
        workspace_root=root,
        redactor=redactor,
        max_result_chars=5000,
    )
    for tool in default_agent_tools():
        tools.register(tool)
    if registry is None:
        registry = AgentRegistry(AGENTS_DIR, tools=tools, configured_model="deepseek-chat")
        registry.refresh()
        assert registry.errors == ()

    provider = FakeLlmProvider(handler)
    run_store = JsonAgentRunStore(storage, redactor=redactor)
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    runtime = AgentRuntime(
        provider=provider,
        tools=tools,
        store=run_store,
        assembler=ContextAssembler(max_chars=40000, redactor=redactor),
        now=utc_now,
        sleep=fake_sleep,
    )
    workflow_store = JsonWorkflowStore(storage, redactor=redactor)
    service = AgentWorkflowService(
        registry=registry,
        runtime=runtime,
        store=workflow_store,
        redactor=redactor,
        now=utc_now,
        max_review_attempts=max_review_attempts,
        max_plan_revisions=max_plan_revisions,
    )
    context = WorkflowContext(
        execution_id=str(uuid.uuid4()),
        owner_key="alice",
        jira_issue_key="ABC-7",
        jira_issue_summary="Implement the ticket",
        repository_full_name="org/repo",
        task_branch="feature/ABC-7-implement",
        default_branch="main",
        base_commit_sha="a" * 40,
        workspace_path=repo,
        cancellation=CancellationController(),
    )
    return (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        sleeps,
    )


async def test_workflow_runs_plan_in_order_and_persists_reports(
    tmp_path: Path,
) -> None:
    handler = RoleHandler()
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        sleeps,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))

    result = await service.run(context, plan=plan)

    assert result.status == "completed"
    assert [stage.agent_id for stage in result.stages] == [
        ANALYST_AGENT_ID,
        DEVELOPER_AGENT_ID,
        TESTER_AGENT_ID,
        REVIEWER_AGENT_ID,
    ]
    assert result.review_rounds == 1
    assert [call["agent_id"] for call in handler.calls] == [
        ANALYST_AGENT_ID,
        DEVELOPER_AGENT_ID,
        TESTER_AGENT_ID,
        REVIEWER_AGENT_ID,
    ]
    assert sleeps == []
    assert all(stage.run_id for stage in result.stages)

    run_keys = [key for key in storage.list_keys() if key.startswith("runtime/")]
    assert len(run_keys) == 4
    for key in run_keys:
        raw = storage.read_json(key)
        assert raw["status"] == "completed"
        assert raw["envelope"]["report_markdown"]

    record = workflow_store.get(user_key="alice", execution_id=context.execution_id)
    assert record is not None
    assert record.status == "completed"
    assert len(record.stages) == 4
    assert record.stages[0].report_markdown.startswith("## Report")


async def test_workflow_persists_live_progress_while_running(tmp_path: Path) -> None:
    developer_started = asyncio.Event()
    release_developer = asyncio.Event()

    async def developer(agent_id: str, call: int, messages, tools) -> LlmResponse:
        developer_started.set()
        await release_developer.wait()
        return envelope(agent_id)

    handler = RoleHandler(overrides={DEVELOPER_AGENT_ID: developer})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        sleeps,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))

    run_task = asyncio.create_task(service.run(context, plan=plan))
    try:
        await asyncio.wait_for(developer_started.wait(), timeout=5)
        live = workflow_store.get(user_key="alice", execution_id=context.execution_id)
        assert live is not None
        assert live.status == "running"
        assert live.finished_at is None
        assert [stage.agent_id for stage in live.stages] == [
            ANALYST_AGENT_ID,
            DEVELOPER_AGENT_ID,
        ]
        assert live.stages[0].status == "completed"
        assert live.stages[1].status == "running"
    finally:
        release_developer.set()
    result = await asyncio.wait_for(run_task, timeout=5)
    assert result.status == "completed"
    final = workflow_store.get(user_key="alice", execution_id=context.execution_id)
    assert final is not None
    assert final.status == "completed"
    assert final.finished_at is not None
    assert [stage.status for stage in final.stages] == ["completed"] * 4


async def test_review_fix_loop_runs_fix_retest_and_recheck(
    tmp_path: Path,
) -> None:
    verdicts = ["changes_required", "approved"]
    finding = {
        "severity": "high",
        "location": "src/app.py",
        "issue": "The value is wrong.",
        "why": "It violates the specification.",
        "correction": "Use the correct value.",
    }

    def reviewer(agent_id: str, call: int, messages, tools) -> LlmResponse:
        verdict = verdicts[min(call - 1, len(verdicts) - 1)]
        return envelope(
            agent_id,
            structured={
                "role": "reviewer",
                "verdict": verdict,
                "blocking_findings": [] if verdict == "approved" else [finding],
                "non_blocking_findings": [],
            },
        )

    handler = RoleHandler({REVIEWER_AGENT_ID: reviewer})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))

    result = await service.run(context, plan=plan)

    assert result.status == "completed"
    assert result.review_rounds == 2
    assert handler.counts[REVIEWER_AGENT_ID] == 2
    assert handler.counts[DEVELOPER_AGENT_ID] == 2
    assert handler.counts[TESTER_AGENT_ID] == 2
    assert [stage.agent_id for stage in result.stages][-3:] == [
        DEVELOPER_AGENT_ID,
        TESTER_AGENT_ID,
        REVIEWER_AGENT_ID,
    ]
    assert result.stages[-3].review_round == 2

    fix_call = next(
        call
        for call in handler.calls
        if call["agent_id"] == DEVELOPER_AGENT_ID and call["call"] == 2
    )
    user_content = fix_call["messages"][1]["content"]
    assert "## ARTIFACT: review_findings" in user_content
    assert "The value is wrong." in user_content

    record = workflow_store.get(user_key="alice", execution_id=context.execution_id)
    assert record is not None and record.review_rounds == 2


async def test_review_fix_exhaustion_fails_after_five_attempts(
    tmp_path: Path,
) -> None:
    finding = {
        "severity": "high",
        "location": "src/app.py",
        "issue": "Still wrong.",
        "why": "Violates the specification.",
        "correction": "Fix it.",
    }

    def reviewer(agent_id: str, call: int, messages, tools) -> LlmResponse:
        return envelope(
            agent_id,
            structured={
                "role": "reviewer",
                "verdict": "changes_required",
                "blocking_findings": [finding],
                "non_blocking_findings": [],
            },
        )

    handler = RoleHandler({REVIEWER_AGENT_ID: reviewer})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))

    result = await service.run(context, plan=plan)

    assert result.status == "failed"
    assert result.error is not None
    assert result.error["code"] == "review_attempts_exhausted"
    assert result.review_rounds == 5
    assert handler.counts[REVIEWER_AGENT_ID] == 5
    assert handler.counts[DEVELOPER_AGENT_ID] == 5
    assert handler.counts[TESTER_AGENT_ID] == 5
    assert result.blocking_findings

    record = workflow_store.get(user_key="alice", execution_id=context.execution_id)
    assert record is not None
    assert record.status == "failed"
    assert record.error is not None
    assert record.error["code"] == "review_attempts_exhausted"
    assert record.blocking_findings


async def test_e2e_tester_runs_only_when_planned(tmp_path: Path) -> None:
    handler = RoleHandler()
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))

    result = await service.run(context, plan=plan)
    assert result.status == "completed"
    assert handler.counts.get(E2E_TESTER_AGENT_ID, 0) == 0

    handler = RoleHandler()
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path / "with-e2e", handler=handler)
    plan = _plan_record(registry, context, _full_plan(context, include_e2e=True))

    result = await service.run(context, plan=plan)
    assert result.status == "completed"
    assert handler.counts[E2E_TESTER_AGENT_ID] == 1
    assert E2E_TESTER_AGENT_ID in [stage.agent_id for stage in result.stages]


async def test_e2e_tester_reruns_during_review_fix(tmp_path: Path) -> None:
    verdicts = ["changes_required", "approved"]
    finding = {
        "severity": "high",
        "location": "src/app.py",
        "issue": "The workflow is wrong.",
        "correction": "Fix it.",
    }

    def reviewer(agent_id: str, call: int, messages, tools) -> LlmResponse:
        verdict = verdicts[min(call - 1, len(verdicts) - 1)]
        return envelope(
            agent_id,
            structured={
                "role": "reviewer",
                "verdict": verdict,
                "blocking_findings": [] if verdict == "approved" else [finding],
                "non_blocking_findings": [],
            },
        )

    handler = RoleHandler({REVIEWER_AGENT_ID: reviewer})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context, include_e2e=True))

    result = await service.run(context, plan=plan)

    assert result.status == "completed"
    assert handler.counts[E2E_TESTER_AGENT_ID] == 2
    assert handler.counts[REVIEWER_AGENT_ID] == 2
    reviewer_recheck = next(
        call
        for call in handler.calls
        if call["agent_id"] == REVIEWER_AGENT_ID and call["call"] == 2
    )
    assert "## ARTIFACT: latest_e2e_report" in reviewer_recheck["messages"][1]["content"]


async def test_context_is_explicit_minimal_and_redacted(tmp_path: Path) -> None:
    def analyst(agent_id: str, call: int, messages, tools) -> LlmResponse:
        return envelope(
            agent_id,
            report=f"## Specification\nUse {_SECRET} carefully.",
            structured={
                "role": "analyst",
                "problem_statement": f"Secret {_SECRET}",
                "requirements": ["The change works."],
                "acceptance_criteria": ["Tests pass."],
            },
        )

    handler = RoleHandler({ANALYST_AGENT_ID: analyst})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler, profile_extra=f"- Note: {_SECRET}\n")
    plan = _plan_record(registry, context, _full_plan(context))

    result = await service.run(context, plan=plan)

    assert result.status == "completed"
    for call in handler.calls:
        for message in call["messages"]:
            assert _SECRET not in message["content"]
        assert [message["role"] for message in call["messages"]] == [
            "system",
            "user",
        ]

    developer_call = next(call for call in handler.calls if call["agent_id"] == DEVELOPER_AGENT_ID)
    developer_user = developer_call["messages"][1]["content"]
    assert "## ARTIFACT: spec" in developer_user
    assert "## ARTIFACT: repository_profile" in developer_user
    assert "## ARTIFACT: workspace_inventory" in developer_user
    assert "src/app.py" in developer_user
    assert '"requirements"' not in developer_user
    assert _SECRET not in developer_user

    record = workflow_store.get(user_key="alice", execution_id=context.execution_id)
    assert record is not None
    assert _SECRET not in json.dumps(record.to_dict())


async def test_plan_tool_narrowing_is_enforced(tmp_path: Path) -> None:
    def developer(agent_id: str, call: int, messages, tools) -> LlmResponse:
        if call == 1:
            return LlmResponse(
                content=None,
                tool_calls=[
                    LlmToolCall(
                        id="call-1",
                        name="write_file",
                        arguments={
                            "path": "src/app.py",
                            "content": "hacked = True\n",
                        },
                    )
                ],
            )
        return envelope(agent_id)

    handler = RoleHandler({DEVELOPER_AGENT_ID: developer})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _full_plan(context)
    plan["agents"][1]["tools"] = ["read_file"]
    record = _plan_record(registry, context, plan)

    result = await service.run(context, plan=record)

    assert result.status == "completed"
    developer_call = next(call for call in handler.calls if call["agent_id"] == DEVELOPER_AGENT_ID)
    tool_names = {schema["function"]["name"] for schema in (developer_call["tools"] or [])}
    assert tool_names == {"read_file"}
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "value = 1\n"

    developer_run = next(
        storage.read_json(key)
        for key in storage.list_keys()
        if key.startswith("runtime/") and storage.read_json(key)["agent_id"] == DEVELOPER_AGENT_ID
    )
    assert developer_run["status"] == "completed"


def _write_agent(directory: Path, filename: str, name: str, *, tools: str | None = None) -> None:
    lines = [
        "---",
        f"name: {name}",
        "description: Test role.",
        "schema_version: 1",
    ]
    if tools is not None:
        lines.append(f"tools: {tools}")
    lines.extend(["---", "", "Follow the plan.", ""])
    (directory / filename).write_text("\n".join(lines), encoding="utf-8")


def _temp_registry(tmp_path: Path, *, role_id: str, tools: str) -> AgentRegistry:
    directory = tmp_path / "agents"
    directory.mkdir(parents=True)
    _write_agent(directory, "planner.md", "PLANNER_AGENT")
    _write_agent(directory, "role.md", role_id, tools=tools)
    tools_registry = ToolRegistry(workspace_root=tmp_path / "workspaces")
    for tool in default_agent_tools():
        tools_registry.register(tool)
    registry = AgentRegistry(
        directory,
        tools=tools_registry,
        configured_model="deepseek-chat",
    )
    registry.refresh()
    assert registry.errors == ()
    return registry


async def test_role_boundaries_are_enforced_before_any_model_call(
    tmp_path: Path,
) -> None:
    reviewer_registry = _temp_registry(
        tmp_path / "reviewer",
        role_id=REVIEWER_AGENT_ID,
        tools="read_file, write_file",
    )
    handler = RoleHandler()
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path / "reviewer-work", handler=handler, registry=reviewer_registry)
    plan = {
        "schema_version": 1,
        "task": _task(context),
        "agents": [
            _agent(
                REVIEWER_AGENT_ID,
                1,
                tools=["read_file", "write_file"],
                outputs=[{"name": "review_report", "kind": "markdown"}],
                gates=[
                    {
                        "id": "review_approved",
                        "description": "Review.",
                        "blocking": True,
                    }
                ],
            )
        ],
        "stop_conditions": ["requirements_contradictory"],
    }
    record = _plan_record(reviewer_registry, context, plan)

    result = await service.run(context, plan=record)

    assert result.status == "failed"
    assert result.error is not None
    assert result.error["code"] == "role_policy_violation"
    assert handler.calls == []

    tester_registry = _temp_registry(
        tmp_path / "tester",
        role_id=TESTER_AGENT_ID,
        tools="read_file, write_file",
    )
    handler = RoleHandler()
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path / "tester-work", handler=handler, registry=tester_registry)
    plan = {
        "schema_version": 1,
        "task": _task(context),
        "agents": [
            _agent(
                TESTER_AGENT_ID,
                1,
                tools=["read_file", "write_file"],
                outputs=[{"name": "test_report", "kind": "markdown"}],
                gates=[
                    {
                        "id": "tests_executed",
                        "description": "Tests.",
                        "blocking": True,
                    }
                ],
            )
        ],
        "stop_conditions": ["requirements_contradictory"],
    }
    record = _plan_record(tester_registry, context, plan)

    result = await service.run(context, plan=record)
    assert result.status == "failed"
    assert result.error is not None
    assert result.error["code"] == "role_policy_violation"
    assert handler.calls == []


async def test_declared_output_schema_is_validated(tmp_path: Path) -> None:
    def analyst(agent_id: str, call: int, messages, tools) -> LlmResponse:
        return envelope(
            agent_id,
            structured={"problem_statement": 42},
        )

    handler = RoleHandler({ANALYST_AGENT_ID: analyst})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _analyst_only_plan(context)
    plan["agents"][0]["outputs"] = [
        {
            "name": "analysis",
            "kind": "json",
            "schema": {
                "type": "object",
                "properties": {"problem_statement": {"type": "string"}},
                "required": ["problem_statement"],
                "additionalProperties": False,
            },
        }
    ]
    record = _plan_record(registry, context, plan)

    invalid = await service.run(context, plan=record)
    assert invalid.status == "failed"
    assert invalid.error is not None
    assert invalid.error["code"] == "agent_output_schema_invalid"

    handler = RoleHandler(
        {
            ANALYST_AGENT_ID: lambda agent_id, call, messages, tools: envelope(
                agent_id,
                structured={"problem_statement": "Implement the ticket."},
            )
        }
    )
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path / "valid", handler=handler)
    record = _plan_record(registry, context, plan)
    valid = await service.run(context, plan=record)
    assert valid.status == "completed"


async def test_developer_requirement_change_escalation_requests_revision(
    tmp_path: Path,
) -> None:
    def developer(agent_id: str, call: int, messages, tools) -> LlmResponse:
        return envelope(
            agent_id,
            status="needs_input",
            structured={
                "role": "developer",
                "changes": [],
                "checks": [],
                "escalation": {
                    "type": "requirement_change",
                    "reason": "The ticket does not define the expected value.",
                    "recommended_agent": ANALYST_AGENT_ID,
                },
            },
            requested_plan_revision=True,
        )

    handler = RoleHandler({DEVELOPER_AGENT_ID: developer})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan_with_developer = {
        "schema_version": 1,
        "task": _task(context),
        "agents": [
            _agent(
                ANALYST_AGENT_ID,
                1,
                tools=["read_file", "search_text"],
                outputs=[{"name": "specification", "kind": "markdown"}],
                handoffs=[DEVELOPER_AGENT_ID],
            ),
            _agent(
                DEVELOPER_AGENT_ID,
                2,
                tools=["read_file", "write_file"],
                depends_on=[ANALYST_AGENT_ID],
                inputs=[
                    {
                        "name": "spec",
                        "source": f"agent:{ANALYST_AGENT_ID}:specification",
                    }
                ],
                outputs=[{"name": "implementation", "kind": "markdown"}],
                gates=[
                    {
                        "id": "tests_pass",
                        "description": "Tests.",
                        "blocking": True,
                    }
                ],
            ),
        ],
        "stop_conditions": ["requirements_contradictory"],
    }
    record = _plan_record(registry, context, plan_with_developer)

    revision_calls: list[tuple[str, str]] = []

    async def request_revision(requester: str, reason: str) -> PlanRecord:
        revision_calls.append((requester, reason))
        return _plan_record(
            registry,
            context,
            _analyst_only_plan(context),
            revision=2,
        )

    result = await service.run(context, plan=record, request_revision=request_revision)

    assert result.status == "completed"
    assert result.plan_revision == 2
    assert revision_calls == [
        (DEVELOPER_AGENT_ID, "The ticket does not define the expected value.")
    ]
    assert result.plan["task"] == _task(context)
    # The completed Analyst report is reused by the revised plan instead of
    # re-running the same analysis.
    analyst_stages = [stage for stage in result.stages if stage.agent_id == ANALYST_AGENT_ID]
    assert len(analyst_stages) == 1
    assert analyst_stages[0].plan_revision == 1
    assert handler.counts[DEVELOPER_AGENT_ID] == 1


async def test_contract_violation_is_repaired_once(tmp_path: Path) -> None:
    def tester(agent_id: str, call: int, messages, tools) -> LlmResponse:
        if call == 1:
            return envelope(agent_id, structured={})
        return envelope(agent_id)

    handler = RoleHandler({TESTER_AGENT_ID: tester})
    (
        service,
        context,
        _provider,
        _storage,
        _workflow_store,
        _run_store,
        registry,
        _repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))

    result = await service.run(context, plan=plan)

    assert result.status == "completed"
    assert handler.counts[TESTER_AGENT_ID] == 2
    second = next(
        call for call in handler.calls if call["agent_id"] == TESTER_AGENT_ID and call["call"] == 2
    )
    assert "## ARTIFACT: contract_correction" in second["messages"][1]["content"]


async def test_plan_revision_reuses_completed_analysis_reports(tmp_path: Path) -> None:
    def developer(agent_id: str, call: int, messages, tools) -> LlmResponse:
        if call == 1:
            return envelope(
                agent_id,
                status="needs_input",
                structured={
                    "role": "developer",
                    "changes": [],
                    "checks": [],
                    "escalation": {
                        "type": "missing_information",
                        "reason": "Tool budget exhausted; re-dispatch with a fresh budget.",
                    },
                },
                requested_plan_revision=True,
            )
        return envelope(agent_id)

    handler = RoleHandler({DEVELOPER_AGENT_ID: developer})
    (
        service,
        context,
        _provider,
        _storage,
        _workflow_store,
        _run_store,
        registry,
        _repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    analysis_plan = {
        "schema_version": 1,
        "task": _task(context),
        "agents": [
            _agent(
                CODEBASE_ANALYST_AGENT_ID,
                1,
                tools=["read_file", "search_text"],
                outputs=[{"name": "codebase", "kind": "markdown"}],
                handoffs=[ANALYST_AGENT_ID],
            ),
            _agent(
                ANALYST_AGENT_ID,
                2,
                tools=["read_file", "search_text"],
                depends_on=[CODEBASE_ANALYST_AGENT_ID],
                inputs=[
                    {
                        "name": "codebase",
                        "source": f"agent:{CODEBASE_ANALYST_AGENT_ID}:codebase",
                    }
                ],
                outputs=[{"name": "specification", "kind": "markdown"}],
                handoffs=[DEVELOPER_AGENT_ID],
            ),
            _agent(
                DEVELOPER_AGENT_ID,
                3,
                tools=["read_file", "write_file"],
                depends_on=[ANALYST_AGENT_ID],
                inputs=[
                    {
                        "name": "spec",
                        "source": f"agent:{ANALYST_AGENT_ID}:specification",
                    }
                ],
                outputs=[{"name": "implementation", "kind": "markdown"}],
            ),
        ],
        "stop_conditions": ["Done."],
    }
    record = _plan_record(registry, context, analysis_plan)

    async def request_revision(_requester: str, _reason: str) -> PlanRecord:
        return _plan_record(
            registry,
            context,
            {**analysis_plan, "stop_conditions": ["Done.", "Revision two."]},
            revision=2,
        )

    result = await service.run(context, plan=record, request_revision=request_revision)

    assert result.status == "completed"
    assert handler.counts[CODEBASE_ANALYST_AGENT_ID] == 1
    assert handler.counts[ANALYST_AGENT_ID] == 1
    assert handler.counts[DEVELOPER_AGENT_ID] == 2
    developer_call = next(
        call
        for call in handler.calls
        if call["agent_id"] == DEVELOPER_AGENT_ID and call["call"] == 2
    )
    assert "## ARTIFACT: spec" in developer_call["messages"][1]["content"]


async def test_plan_revision_limit_reports_the_blocking_reason(tmp_path: Path) -> None:
    reason = (
        "CALC-6 has no requirement text in any supplied artifact. "
        + "Missing drawing rule detail. " * 20
        + "END-OF-REASON-MARKER"
    )
    assert len(reason) > 500

    def developer(agent_id: str, call: int, messages, tools) -> LlmResponse:
        return envelope(
            agent_id,
            status="needs_input",
            structured={
                "role": "developer",
                "changes": [],
                "checks": [],
                "escalation": {
                    "type": "missing_information",
                    "reason": reason,
                },
            },
            requested_plan_revision=True,
        )

    handler = RoleHandler({DEVELOPER_AGENT_ID: developer})
    (
        service,
        context,
        _provider,
        _storage,
        _workflow_store,
        _run_store,
        registry,
        _repo,
        _,
    ) = build_workflow(tmp_path, handler=handler, max_plan_revisions=1)
    plan_with_developer = {
        "schema_version": 1,
        "task": _task(context),
        "agents": [
            _agent(
                ANALYST_AGENT_ID,
                1,
                tools=["read_file", "search_text"],
                outputs=[{"name": "specification", "kind": "markdown"}],
                handoffs=[DEVELOPER_AGENT_ID],
            ),
            _agent(
                DEVELOPER_AGENT_ID,
                2,
                tools=["read_file", "write_file"],
                depends_on=[ANALYST_AGENT_ID],
                inputs=[
                    {
                        "name": "spec",
                        "source": f"agent:{ANALYST_AGENT_ID}:specification",
                    }
                ],
                outputs=[{"name": "implementation", "kind": "markdown"}],
                gates=[
                    {
                        "id": "tests_pass",
                        "description": "Tests.",
                        "blocking": True,
                    }
                ],
            ),
        ],
        "stop_conditions": ["missing_information"],
    }
    record = _plan_record(registry, context, plan_with_developer)
    revised_plan = {
        **plan_with_developer,
        "stop_conditions": ["missing_information", "Revision two."],
    }

    async def request_revision(_requester: str, _reason: str) -> PlanRecord:
        return _plan_record(registry, context, revised_plan, revision=2)

    result = await service.run(context, plan=record, request_revision=request_revision)

    assert result.status == "failed"
    assert result.error is not None
    assert result.error["code"] == "plan_revision_limit"
    assert reason in result.error["message"]
    assert "END-OF-REASON-MARKER" in result.error["message"]


async def test_plan_revision_must_change_the_plan(tmp_path: Path) -> None:
    def developer(agent_id: str, call: int, messages, tools) -> LlmResponse:
        return envelope(
            agent_id,
            status="needs_input",
            structured={
                "role": "developer",
                "escalation": {
                    "type": "requirement_change",
                    "reason": "Missing value.",
                },
            },
            requested_plan_revision=True,
        )

    handler = RoleHandler({DEVELOPER_AGENT_ID: developer})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = {
        "schema_version": 1,
        "task": _task(context),
        "agents": [
            _agent(
                ANALYST_AGENT_ID,
                1,
                tools=["read_file"],
                outputs=[{"name": "specification", "kind": "markdown"}],
                handoffs=[DEVELOPER_AGENT_ID],
            ),
            _agent(
                DEVELOPER_AGENT_ID,
                2,
                tools=["read_file"],
                depends_on=[ANALYST_AGENT_ID],
                inputs=[
                    {
                        "name": "spec",
                        "source": f"agent:{ANALYST_AGENT_ID}:specification",
                    }
                ],
                outputs=[{"name": "implementation", "kind": "markdown"}],
            ),
        ],
        "stop_conditions": ["requirements_contradictory"],
    }
    record = _plan_record(registry, context, plan)

    async def request_revision(requester: str, reason: str) -> PlanRecord:
        return _plan_record(registry, context, plan, revision=2)

    result = await service.run(context, plan=record, request_revision=request_revision)

    assert result.status == "failed"
    assert result.error is not None
    assert result.error["code"] == "plan_revision_unresolved"


async def test_cancellation_stops_the_workflow(tmp_path: Path) -> None:
    controller = CancellationController()
    controller.request_cancel()
    handler = RoleHandler()
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    context = WorkflowContext(
        execution_id=context.execution_id,
        owner_key=context.owner_key,
        jira_issue_key=context.jira_issue_key,
        jira_issue_summary=context.jira_issue_summary,
        repository_full_name=context.repository_full_name,
        task_branch=context.task_branch,
        default_branch=context.default_branch,
        base_commit_sha=context.base_commit_sha,
        workspace_path=context.workspace_path,
        cancellation=controller,
    )
    plan = _plan_record(registry, context, _full_plan(context))

    result = await service.run(context, plan=plan)

    assert result.status == "cancelled"
    assert handler.calls == []
    assert result.stages == ()


async def test_mandatory_test_failure_returns_to_developer_then_passes(
    tmp_path: Path,
) -> None:
    def tester(agent_id: str, call: int, messages, tools) -> LlmResponse:
        if call == 1:
            return envelope(
                agent_id,
                structured={
                    "role": "tester",
                    "tests_passed": False,
                    "retest_scope": ["unit"],
                    "defects": [
                        {
                            "severity": "high",
                            "location": "src/app.py",
                            "issue": "The new test fails.",
                            "why": "The implementation is incomplete.",
                            "correction": "Fix the implementation and rerun the test.",
                        }
                    ],
                },
            )
        return envelope(agent_id)

    handler = RoleHandler({TESTER_AGENT_ID: tester})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))

    result = await service.run(context, plan=plan)

    assert result.status == "completed"
    assert result.review_rounds == 2
    assert handler.counts[DEVELOPER_AGENT_ID] == 2
    assert handler.counts[TESTER_AGENT_ID] == 2
    assert handler.counts[REVIEWER_AGENT_ID] == 2
    tester_stages = [stage for stage in result.stages if stage.agent_id == TESTER_AGENT_ID]
    assert [stage.tests_passed for stage in tester_stages] == [False, True]
    assert [stage.agent_id for stage in result.stages][-3:] == [
        DEVELOPER_AGENT_ID,
        TESTER_AGENT_ID,
        REVIEWER_AGENT_ID,
    ]

    fix_call = next(
        call
        for call in handler.calls
        if call["agent_id"] == DEVELOPER_AGENT_ID and call["call"] == 2
    )
    user_content = fix_call["messages"][1]["content"]
    assert "## ARTIFACT: review_findings" in user_content
    assert "The new test fails." in user_content


async def test_failed_tester_envelope_with_defects_is_routed_to_developer(
    tmp_path: Path,
) -> None:
    def tester(agent_id: str, call: int, messages, tools) -> LlmResponse:
        if call == 1:
            return envelope(
                agent_id,
                status="failed",
                errors=["Acceptance criterion unmet: launcher exits 1."],
                structured={
                    "role": "tester",
                    "tests_passed": False,
                    "retest_scope": ["launcher"],
                    "commands": [{"command": "cmd /c run_game.bat --diagnostics", "passed": False}],
                    "defects": [
                        {
                            "severity": "critical",
                            "location": "run_game.bat",
                            "issue": "The interpreter probe captures no output.",
                            "why": "The launcher exits 1 instead of 0.",
                            "correction": "Fix the quoted probe command and rerun.",
                        }
                    ],
                },
            )
        return envelope(agent_id)

    handler = RoleHandler({TESTER_AGENT_ID: tester})
    (
        service,
        context,
        _provider,
        _storage,
        _workflow_store,
        _run_store,
        registry,
        _repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan_payload = _full_plan(context)
    developer = next(
        agent for agent in plan_payload["agents"] if agent["agent_id"] == DEVELOPER_AGENT_ID
    )
    developer["quality_gates"] = [
        {
            "id": "launcher_contract_implemented",
            "description": "The launcher follows the contract.",
            "blocking": True,
        }
    ]
    plan_tester = next(
        agent for agent in plan_payload["agents"] if agent["agent_id"] == TESTER_AGENT_ID
    )
    plan_tester["quality_gates"] = [
        {
            "id": "cmd_execution_evidence",
            "description": "Real command execution evidence is recorded.",
            "blocking": True,
        }
    ]
    plan = _plan_record(registry, context, plan_payload)

    result = await service.run(context, plan=plan)

    assert result.status == "completed"
    assert handler.counts[DEVELOPER_AGENT_ID] == 2
    assert handler.counts[TESTER_AGENT_ID] == 2
    assert handler.counts[REVIEWER_AGENT_ID] == 2
    tester_stages = [stage for stage in result.stages if stage.agent_id == TESTER_AGENT_ID]
    assert [stage.status for stage in tester_stages] == ["completed", "completed"]
    assert [stage.tests_passed for stage in tester_stages] == [False, True]
    fix_call = next(
        call
        for call in handler.calls
        if call["agent_id"] == DEVELOPER_AGENT_ID and call["call"] == 2
    )
    assert "The interpreter probe captures no output." in fix_call["messages"][1]["content"]


async def test_mandatory_test_failure_without_reviewer_repairs_and_completes(
    tmp_path: Path,
) -> None:
    def tester(agent_id: str, call: int, messages, tools) -> LlmResponse:
        if call == 1:
            return envelope(
                agent_id,
                structured={
                    "role": "tester",
                    "tests_passed": False,
                    "retest_scope": ["unit"],
                    "defects": [
                        {
                            "severity": "high",
                            "location": "src/app.py",
                            "issue": "Regression test fails.",
                        }
                    ],
                },
            )
        return envelope(agent_id)

    handler = RoleHandler({TESTER_AGENT_ID: tester})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan_without_reviewer = _full_plan(context)
    plan_without_reviewer["agents"] = [
        agent for agent in plan_without_reviewer["agents"] if agent["agent_id"] != REVIEWER_AGENT_ID
    ]
    plan = _plan_record(registry, context, plan_without_reviewer)

    result = await service.run(context, plan=plan)

    assert result.status == "completed"
    assert handler.counts[DEVELOPER_AGENT_ID] == 2
    assert handler.counts[TESTER_AGENT_ID] == 2
    assert handler.counts.get(REVIEWER_AGENT_ID, 0) == 0


async def test_passing_e2e_does_not_override_a_failed_planned_tester(
    tmp_path: Path,
) -> None:
    def failed_tester(agent_id: str, call: int, messages, tools) -> LlmResponse:
        return envelope(
            agent_id,
            structured={
                "role": "tester",
                "tests_passed": False,
                "retest_scope": ["unit"],
                "commands": [{"command": "pytest", "passed": False}],
                "defects": [],
            },
        )

    handler = RoleHandler({TESTER_AGENT_ID: failed_tester})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context, include_e2e=True))

    result = await service.run(context, plan=plan)

    assert result.status == "failed"
    assert handler.counts[E2E_TESTER_AGENT_ID] >= 1
    assert handler.counts[DEVELOPER_AGENT_ID] > 1


async def test_explicitly_empty_plan_tools_stay_empty(tmp_path: Path) -> None:
    handler = RoleHandler()
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan_payload = _full_plan(context)
    developer = next(
        agent for agent in plan_payload["agents"] if agent["agent_id"] == DEVELOPER_AGENT_ID
    )
    developer["tools"] = []
    plan = _plan_record(registry, context, plan_payload)

    result = await service.run(context, plan=plan)

    assert result.status == "completed"
    developer_call = next(call for call in handler.calls if call["agent_id"] == DEVELOPER_AGENT_ID)
    assert not developer_call["tools"]


async def test_exhausted_mandatory_test_repairs_fail_the_workflow(
    tmp_path: Path,
) -> None:
    def tester(agent_id: str, call: int, messages, tools) -> LlmResponse:
        return envelope(
            agent_id,
            structured={
                "role": "tester",
                "tests_passed": False,
                "retest_scope": [],
                "defects": [
                    {
                        "severity": "high",
                        "location": "src/app.py",
                        "issue": "Test failed.",
                    }
                ],
            },
        )

    handler = RoleHandler({TESTER_AGENT_ID: tester})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))

    result = await service.run(context, plan=plan)

    assert result.status == "failed"
    assert result.error is not None
    assert result.error["code"] == "review_attempts_exhausted"
    assert result.error["details"]["blocking_findings"][0]["issue"] == "Test failed."
    assert result.review_rounds == 5
    assert handler.counts[DEVELOPER_AGENT_ID] == 5
    assert handler.counts[TESTER_AGENT_ID] == 5


async def test_failed_agent_fails_the_workflow(tmp_path: Path) -> None:
    def failing_analyst(agent_id: str, call: int, messages, tools) -> LlmResponse:
        return envelope(agent_id, status="failed", errors=[])

    handler = RoleHandler({ANALYST_AGENT_ID: failing_analyst})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        _,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))
    failed = await service.run(context, plan=plan)
    assert failed.status == "failed"
    assert failed.error is not None
    assert failed.error["code"] == "agent_failed"


async def test_plan_retry_policy_is_applied(tmp_path: Path) -> None:
    def developer(agent_id: str, call: int, messages, tools) -> LlmResponse:
        return LlmResponse(content="not a valid envelope")

    handler = RoleHandler({DEVELOPER_AGENT_ID: developer})
    (
        service,
        context,
        provider,
        storage,
        workflow_store,
        run_store,
        registry,
        repo,
        sleeps,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _full_plan(context)
    plan["agents"][1]["retry_policy"] = {
        "max_attempts": 2,
        "delays_seconds": [2],
    }
    record = _plan_record(registry, context, plan)

    result = await service.run(context, plan=record)

    assert result.status == "failed"
    assert result.error is not None
    assert result.error["code"] == "agent_retry_exhausted"
    assert handler.counts[DEVELOPER_AGENT_ID] == 2
    assert sleeps == [2]
