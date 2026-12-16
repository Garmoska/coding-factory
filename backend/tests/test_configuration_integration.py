"""Phase 8 end-to-end integration with the Runtime and engineering workflow."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from code_factory.agents.registry import AgentRegistry
from code_factory.configuration.models import ConfigurationConflictError
from code_factory.configuration.service import ConfigurationService
from code_factory.configuration.store import JsonConfigurationStore
from code_factory.execution.models import ExecutionStatus, utc_now
from code_factory.execution.service import ExecutionServiceError
from code_factory.integrations.llm.base import LlmResponse, LlmToolCall
from code_factory.runtime.agent_runtime import AgentRuntime
from code_factory.runtime.context import ContextAssembler
from code_factory.runtime.store import JsonAgentRunStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.builtin import default_agent_tools
from code_factory.tools.redaction import SecretRedactor
from code_factory.tools.registry import ToolRegistry
from code_factory.workflow.service import AgentWorkflowService
from code_factory.workflow.store import JsonWorkflowStore
from tests.fakes import (
    FakeGitRunner,
    FakeLlmProvider,
    FakePlannerService,
    build_execution_harness,
    launch_execution_with_planning,
)

CANARY = "integration-canary-3b7e"
REPO_ROOT = Path(__file__).resolve().parents[2]
AGENTS_DIR = REPO_ROOT / ".claude" / "agents"

_PLAN = {
    "schema_version": 1,
    "task": {
        "jira_issue_key": "ABC-1",
        "jira_issue_summary": "Fix login",
        "repository": "org/repo",
        "task_branch": "feature/ABC-1",
    },
    "agents": [
        {
            "agent_id": "DEVELOPER_AGENT",
            "order": 1,
            "depends_on": [],
            "tools": ["request_configuration"],
            "inputs": [],
            "outputs": [{"name": "implementation", "kind": "markdown"}],
            "allowed_handoffs": [],
            "quality_gates": [
                {
                    "id": "implementation_complete",
                    "description": "Implementation is complete.",
                    "blocking": True,
                }
            ],
            "retry_policy": {"max_attempts": 1, "delays_seconds": []},
        }
    ],
    "stop_conditions": ["configuration_unavailable"],
    "notes": "Phase 8 integration plan.",
}


class SeedingGitRunner(FakeGitRunner):
    def __init__(self, *, seed: dict[str, str] | None = None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.seed = seed or {}

    def clone(self, **kwargs):
        super().clone(**kwargs)
        destination = Path(kwargs["destination"])
        for name, content in self.seed.items():
            (destination / name).write_text(content, encoding="utf-8")


def handler(messages, tool_schemas, tool_choice, call_number):
    if call_number == 1:
        return LlmResponse(
            content=None,
            tool_calls=[
                LlmToolCall(
                    id="call-1",
                    name="request_configuration",
                    arguments={
                        "target_file": ".env",
                        "fields": [{"name": "API_KEY", "secret": True, "required": True}],
                        "reason": "The implementation needs an API key for tests.",
                    },
                )
            ],
        )
    return LlmResponse(
        content=json.dumps(
            {
                "schema_version": 1,
                "agent_id": "DEVELOPER_AGENT",
                "status": "completed",
                "summary": "Configuration applied; implementation complete.",
                "report_markdown": "## Implementation\nComplete.",
                "structured_result": {
                    "role": "developer",
                    "changes": [],
                    "checks": [],
                },
                "errors": [],
                "requested_plan_revision": False,
            }
        ),
        tool_calls=[],
    )


def build_components(
    tmp_path: Path,
    *,
    timeout: float = 5.0,
    handler_fn=handler,
    tracked_checker=None,
):
    storage_root = tmp_path / "storage"
    storage = JsonFileStorage(storage_root)
    redactor = SecretRedactor()
    service = ConfigurationService(
        JsonConfigurationStore(storage),
        timeout_seconds=timeout,
        redactor=redactor,
        tracked_path_checker=tracked_checker,
    )
    tools = ToolRegistry(
        workspace_root=tmp_path / "workspaces",
        redactor=redactor,
    )
    for tool in default_agent_tools(configuration_service=service):
        tools.register(tool)
    registry = AgentRegistry(AGENTS_DIR, tools=tools, configured_model="deepseek-chat")
    registry.refresh()
    assert registry.errors == ()
    provider = FakeLlmProvider(handler_fn)
    runtime = AgentRuntime(
        provider=provider,
        tools=tools,
        store=JsonAgentRunStore(storage, redactor=redactor),
        assembler=ContextAssembler(max_chars=40000, redactor=redactor),
        max_tool_rounds=8,
        now=utc_now,
    )
    workflow = AgentWorkflowService(
        registry=registry,
        runtime=runtime,
        store=JsonWorkflowStore(storage, redactor=redactor),
        redactor=redactor,
        now=utc_now,
    )
    return service, workflow, provider, redactor


async def submit_when_pending(
    service: ConfigurationService,
    harness,
    *,
    field_name: str = "API_KEY",
    value: str = CANARY,
) -> None:
    for _ in range(1000):
        pending = service.list_pending()
        if pending:
            request = pending[0]
            record = harness.manager.get_for_user("alice", request.execution_id)
            service.submit(
                user_key="alice",
                execution_id=request.execution_id,
                request_id=request.request_id,
                values={field_name: value},
                workspace_path=Path(record.workspace_path),
            )
            return
        await asyncio.sleep(0.01)
    raise AssertionError("The workflow never requested configuration.")


async def test_configuration_request_completes_the_execution(tmp_path: Path) -> None:
    service, workflow, provider, _ = build_components(tmp_path)
    harness = build_execution_harness(
        tmp_path,
        git=SeedingGitRunner(seed={".env.example": "API_KEY=\n"}),
        planner_service=FakePlannerService(plan=_PLAN),
        agent_workflow=workflow,
        configuration=service,
    )
    service.attach_observer(harness.manager)
    submitter = asyncio.create_task(submit_when_pending(service, harness))

    record = await launch_execution_with_planning(harness, summary="Fix login")
    await submitter

    assert record.status is ExecutionStatus.COMPLETED
    assert record.phase == "completed"
    requests = service.requests_for_execution(owner_key="alice", execution_id=record.execution_id)
    assert requests[-1].status.value == "applied"
    assert requests[-1].excluded_from_git is True
    assert (Path(record.workspace_path) / ".env").read_text(
        encoding="utf-8"
    ) == f"API_KEY={CANARY}\n"
    _, events = harness.manager.history_for_user("alice", record.execution_id)
    event_types = {event["event_type"] for event in events}
    assert "configuration_requested" in event_types
    assert "configuration_applied" in event_types
    assert "agent_workflow_completed" in event_types
    assert CANARY not in json.dumps(events)
    assert CANARY not in json.dumps([call.messages for call in provider.calls])
    assert harness.worker.observe() is None


async def test_missing_template_fails_and_notifies(tmp_path: Path) -> None:
    service, workflow, _, _ = build_components(tmp_path)
    notifications: list[dict[str, object]] = []

    def notifier(record, error):
        notifications.append({"execution_id": record.execution_id, **error})

    harness = build_execution_harness(
        tmp_path,
        git=SeedingGitRunner(),
        planner_service=FakePlannerService(plan=_PLAN),
        agent_workflow=workflow,
        configuration=service,
        configuration_failure_notifier=notifier,
    )
    service.attach_observer(harness.manager)

    with pytest.raises(ExecutionServiceError) as error:
        await launch_execution_with_planning(harness, summary="Fix login")
    assert error.value.code == "configuration_unavailable"
    record = harness.manager.get_for_user("alice", error.value.details["execution_id"])
    assert record.status is ExecutionStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "configuration_unavailable"
    assert record.diagnostics
    assert "will not invent" in record.diagnostics[0]
    assert notifications
    assert notifications[0]["code"] == "configuration_unavailable"
    assert CANARY not in json.dumps(notifications)
    assert harness.worker.observe() is None


def tracked_secret_handler(messages, tool_schemas, tool_choice, call_number):
    if call_number == 1:
        return LlmResponse(
            content=None,
            tool_calls=[
                LlmToolCall(
                    id="call-1",
                    name="request_configuration",
                    arguments={
                        "target_file": "config.json",
                        "fields": [{"name": "password", "secret": True, "required": True}],
                        "reason": "The implementation needs a secret.",
                    },
                )
            ],
        )
    return LlmResponse(content=None, tool_calls=[])


async def test_tracked_secret_failure_diagnostics_and_history_exclude_value(
    tmp_path: Path,
) -> None:
    service, workflow, _, _ = build_components(
        tmp_path,
        handler_fn=tracked_secret_handler,
        tracked_checker=lambda _workspace, relative: relative == "config.json",
    )
    notifications: list[dict[str, object]] = []

    def notifier(record, error):
        notifications.append({"execution_id": record.execution_id, **error})

    harness = build_execution_harness(
        tmp_path,
        git=SeedingGitRunner(seed={"config.json": '{"debug": false}\n'}),
        planner_service=FakePlannerService(plan=_PLAN),
        agent_workflow=workflow,
        configuration=service,
        configuration_failure_notifier=notifier,
    )
    service.attach_observer(harness.manager)
    submitter = asyncio.create_task(submit_when_pending(service, harness, field_name="password"))

    with pytest.raises(ExecutionServiceError) as error:
        await launch_execution_with_planning(harness, summary="Fix login")
    assert error.value.code == "configuration_secret_target_tracked"
    with pytest.raises(ConfigurationConflictError):
        await submitter
    record = harness.manager.get_for_user("alice", error.value.details["execution_id"])
    assert record.status is ExecutionStatus.FAILED
    assert record.diagnostics
    assert CANARY not in json.dumps(record.diagnostics)
    assert CANARY not in json.dumps(record.error)
    _, events = harness.manager.history_for_user("alice", record.execution_id)
    assert CANARY not in json.dumps(events)
    assert notifications
    assert notifications[0]["code"] == "configuration_secret_target_tracked"
    assert CANARY not in json.dumps(notifications)
    assert (Path(record.workspace_path) / "config.json").read_text(
        encoding="utf-8"
    ) == '{"debug": false}\n'


async def test_configuration_timeout_fails_the_execution(tmp_path: Path) -> None:
    service, workflow, _, _ = build_components(tmp_path, timeout=0.2)
    notifications: list[dict[str, object]] = []

    def notifier(record, error):
        notifications.append({"execution_id": record.execution_id, **error})

    harness = build_execution_harness(
        tmp_path,
        git=SeedingGitRunner(seed={".env.example": "API_KEY=\n"}),
        planner_service=FakePlannerService(plan=_PLAN),
        agent_workflow=workflow,
        configuration=service,
        configuration_failure_notifier=notifier,
    )
    service.attach_observer(harness.manager)

    with pytest.raises(ExecutionServiceError) as error:
        await launch_execution_with_planning(harness, summary="Fix login")
    assert error.value.code == "configuration_timeout"
    record = harness.manager.get_for_user("alice", error.value.details["execution_id"])
    assert record.status is ExecutionStatus.FAILED
    assert notifications
    assert notifications[0]["code"] == "configuration_timeout"
    assert harness.worker.observe() is None
