"""Phase 8 secret-canary tests across every leakage boundary."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import uuid
from pathlib import Path

import pytest

from code_factory.agents.definition import AgentDefinition
from code_factory.configuration.models import (
    ConfigField,
    ConfigurationConflictError,
    ConfigurationFatalError,
)
from code_factory.configuration.service import ConfigurationService
from code_factory.configuration.store import JsonConfigurationStore
from code_factory.configuration.tools import RequestConfigurationTool
from code_factory.execution.models import utc_now
from code_factory.integrations.llm.base import LlmResponse, LlmToolCall
from code_factory.runtime.agent_runtime import AgentRunRequest, AgentRuntime
from code_factory.runtime.context import ContextArtifact, ContextAssembler
from code_factory.runtime.store import JsonAgentRunStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.base import ToolContext
from code_factory.tools.redaction import SecretRedactor
from code_factory.tools.registry import ToolRegistry
from code_factory.workspace.git import GitCliRunner
from tests.fakes import FakeLlmProvider, build_execution_harness, make_execution_record

CANARY = "canary-9d4f2a7c1e8b"
EXECUTION_ID = str(uuid.uuid4())


def git(workspace: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=workspace,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def init_repo(workspace: Path) -> None:
    git(workspace, "init")
    git(workspace, "config", "user.email", "test@example.com")
    git(workspace, "config", "user.name", "Test User")


def storage_text(root: Path) -> str:
    return "\n".join(
        path.read_text(encoding="utf-8", errors="replace") for path in root.rglob("*.json")
    )


def build_service(
    storage_root: Path,
    *,
    redactor: SecretRedactor,
    tracked_checker=None,
) -> ConfigurationService:
    return ConfigurationService(
        JsonConfigurationStore(JsonFileStorage(storage_root)),
        timeout_seconds=5.0,
        redactor=redactor,
        tracked_path_checker=tracked_checker,
    )


async def wait_for_pending(service: ConfigurationService):
    for _ in range(300):
        request = service.pending_request(owner_key="alice", execution_id=EXECUTION_ID)
        if request is not None:
            return request
        await asyncio.sleep(0.01)
    raise AssertionError("Configuration request did not become pending.")


async def test_secret_canary_absent_from_llm_history_and_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    harness = build_execution_harness(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / ".git").mkdir()
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    record = make_execution_record(owner="alice", execution_id=EXECUTION_ID)
    harness.store.create(record)

    redactor = SecretRedactor()
    service = build_service(tmp_path / "storage", redactor=redactor)
    service.attach_observer(harness.manager)

    tools = ToolRegistry(workspace_root=tmp_path, redactor=redactor)
    tools.register(RequestConfigurationTool(service))
    definition = AgentDefinition(
        agent_id="DEVELOPER_AGENT",
        description="Developer",
        instructions="Request required configuration values when they are missing.",
        tools=("request_configuration",),
        model=None,
        source_path=Path("developer.md"),
    )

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
                            "fields": [
                                {
                                    "name": "API_KEY",
                                    "secret": True,
                                    "required": True,
                                }
                            ],
                            "reason": "The tests need an API key.",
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
                    "summary": "Configuration applied.",
                    "report_markdown": "## Report\nThe implementation is complete.",
                    "structured_result": {"role": "developer", "changes": [], "checks": []},
                    "errors": [],
                    "requested_plan_revision": False,
                }
            ),
            tool_calls=[],
        )

    provider = FakeLlmProvider(handler)
    runtime = AgentRuntime(
        provider=provider,
        tools=tools,
        store=JsonAgentRunStore(harness.storage, redactor=redactor),
        assembler=ContextAssembler(max_chars=40000, redactor=redactor),
        max_tool_rounds=8,
        now=utc_now,
    )
    request = AgentRunRequest(
        agent=definition,
        context=ToolContext(
            execution_id=EXECUTION_ID,
            owner_key="alice",
            workspace_path=workspace,
            agent_id="DEVELOPER_AGENT",
        ),
        artifacts=[ContextArtifact("task", "Configure the application.", "runtime")],
        max_attempts=1,
        retry_delays=(),
    )
    task = asyncio.create_task(runtime.run(request))
    pending = await wait_for_pending(service)
    applied = service.submit(
        user_key="alice",
        execution_id=EXECUTION_ID,
        request_id=pending.request_id,
        values={"API_KEY": CANARY},
        workspace_path=workspace,
    )
    result = await task
    assert result.envelope.status == "completed"
    assert applied.status.value == "applied"

    # The model context and tool schemas never contain the value.
    payload = json.dumps([call.messages for call in provider.calls])
    assert CANARY not in payload
    assert CANARY not in json.dumps([call.tools for call in provider.calls])
    # Persisted agent result, workflow-visible report, and History never contain it.
    assert CANARY not in json.dumps(result.record.envelope)
    assert CANARY not in json.dumps(result.envelope.model_dump(mode="json"))
    assert CANARY not in storage_text(tmp_path / "storage")
    events = harness.history.list_events(
        user_key="alice",
        jira_issue_key=record.jira_issue_key,
        execution_id=EXECUTION_ID,
    )
    event_types = {event["event_type"] for event in events}
    assert "configuration_requested" in event_types
    assert "configuration_applied" in event_types
    assert CANARY not in json.dumps(events)
    # Logs never contain the value.
    assert CANARY not in caplog.text
    # The secret value is redacted from later tool output.
    assert CANARY not in redactor.redact_text(f"stdout: {CANARY}")
    assert (workspace / ".env").read_text(encoding="utf-8") == f"API_KEY={CANARY}\n"


async def test_secret_canary_absent_from_git_diff_and_commit_tree(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    init_repo(workspace)
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    (workspace / "config.json").write_text('{"debug": false}\n', encoding="utf-8")
    git(workspace, "add", ".env.example", "config.json")
    git(workspace, "commit", "-m", "initial")

    redactor = SecretRedactor()
    service = build_service(
        tmp_path / "storage",
        redactor=redactor,
        tracked_checker=GitCliRunner().is_tracked,
    )

    secret_task = asyncio.create_task(
        service.request_and_wait(
            execution_id=EXECUTION_ID,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file=".env",
            template_file=None,
            reason="Need a secret.",
            fields=[ConfigField(name="API_KEY", secret=True)],
        )
    )
    secret_request = await wait_for_pending(service)
    service.submit(
        user_key="alice",
        execution_id=EXECUTION_ID,
        request_id=secret_request.request_id,
        values={"API_KEY": CANARY},
        workspace_path=workspace,
    )
    await secret_task

    plain_task = asyncio.create_task(
        service.request_and_wait(
            execution_id=str(uuid.uuid4()),
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file="config.json",
            template_file=None,
            reason="Need a setting.",
            fields=[ConfigField(name="debug", type="boolean")],
        )
    )
    plain_request = service.pending_request(
        owner_key="alice", execution_id=secret_task.result().execution_id
    )
    # The first request is applied, so poll the store for the new execution.
    plain_execution = None
    for _ in range(300):
        pending = service.list_pending()
        candidate = next((item for item in pending if item.target_file == "config.json"), None)
        if candidate is not None:
            plain_request = candidate
            plain_execution = candidate.execution_id
            break
        await asyncio.sleep(0.01)
    assert plain_request is not None and plain_execution is not None
    service.submit(
        user_key="alice",
        execution_id=plain_execution,
        request_id=plain_request.request_id,
        values={"debug": "true"},
        workspace_path=workspace,
    )
    await plain_task

    git(workspace, "add", "-A")
    git(workspace, "commit", "-m", "apply configuration")

    tree = git(workspace, "ls-tree", "-r", "--name-only", "HEAD")
    assert ".env" not in tree.splitlines()
    assert "config.json" in tree.splitlines()
    assert CANARY not in git(workspace, "diff", "HEAD")
    assert CANARY not in git(workspace, "show", "HEAD")
    assert CANARY not in git(workspace, "log", "-p", "-1")
    assert CANARY not in storage_text(tmp_path / "storage")
    # The non-secret change is committed.
    assert '"debug": true' in git(workspace, "show", "HEAD:config.json")
    # The secret file is ignored and remains local.
    git(workspace, "check-ignore", ".env")
    assert (workspace / ".env").read_text(encoding="utf-8") == f"API_KEY={CANARY}\n"


async def test_secret_target_tracked_never_writes_or_commits(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    init_repo(workspace)
    (workspace / "config.json").write_text('{"debug": false}\n', encoding="utf-8")
    git(workspace, "add", "config.json")
    git(workspace, "commit", "-m", "initial")

    service = build_service(
        tmp_path / "storage",
        redactor=SecretRedactor(),
        tracked_checker=GitCliRunner().is_tracked,
    )
    task = asyncio.create_task(
        service.request_and_wait(
            execution_id=EXECUTION_ID,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file="config.json",
            template_file=None,
            reason="Need a secret.",
            fields=[ConfigField(name="password", secret=True)],
        )
    )
    request = await wait_for_pending(service)
    with pytest.raises(ConfigurationConflictError) as error:
        service.submit(
            user_key="alice",
            execution_id=EXECUTION_ID,
            request_id=request.request_id,
            values={"password": CANARY},
            workspace_path=workspace,
        )
    assert error.value.code == "configuration_secret_target_tracked"
    assert CANARY not in str(error.value)
    with pytest.raises(ConfigurationFatalError):
        await task
    assert (workspace / "config.json").read_text(encoding="utf-8") == '{"debug": false}\n'
    assert git(workspace, "diff", "HEAD") == ""
    assert CANARY not in storage_text(tmp_path / "storage")


def test_configuration_details_contain_names_not_values() -> None:
    from code_factory.configuration.models import ConfigurationRequest, RequestStatus
    from code_factory.execution.service import ExecutionManager

    now = utc_now()
    request = ConfigurationRequest(
        request_id=uuid.uuid4().hex,
        execution_id=EXECUTION_ID,
        owner_key="alice",
        target_file=".env",
        template_file=".env.example",
        reason="Need configuration.",
        fields=[ConfigField(name="API_KEY", secret=True)],
        status=RequestStatus.APPLIED,
        created_at=now,
        updated_at=now,
        applied_parameters=["API_KEY"],
        secret_bearing=True,
        excluded_from_git=True,
    )
    details = ExecutionManager._configuration_details(request)
    assert details["parameters"] == ["API_KEY"]
    assert CANARY not in json.dumps(details)
    assert details["excluded_from_git"] is True
    assert details["target_file"] == ".env"
