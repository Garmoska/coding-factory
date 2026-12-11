"""Phase 8 agent tool tests: metadata-only inspection and fatal outcomes."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

import pytest

from code_factory.configuration.service import ConfigurationService
from code_factory.configuration.store import JsonConfigurationStore
from code_factory.configuration.tools import (
    InspectConfigurationTool,
    RequestConfigurationTool,
)
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.base import (
    ToolContext,
    ToolExecutionError,
    ToolFatalError,
    ToolResult,
    ToolSpec,
    ToolUnavailableError,
)
from code_factory.tools.redaction import REDACTED, SecretRedactor
from code_factory.tools.registry import ToolRegistry

CANARY = "tool-canary-7c2b"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "workspace"
    path.mkdir()
    (path / ".git").mkdir()
    (path / ".env").write_text(f"API_KEY={CANARY}\nLOG_LEVEL=INFO\n", encoding="utf-8")
    (path / ".env.example").write_text("API_KEY=\nLOG_LEVEL=INFO\n", encoding="utf-8")
    (path / "config.ini").write_text("[section]\nkey=value\n", encoding="utf-8")
    return path


def context(workspace: Path) -> ToolContext:
    return ToolContext(
        execution_id=str(uuid.uuid4()),
        owner_key="alice",
        workspace_path=workspace,
        agent_id="DEVELOPER_AGENT",
    )


def build_service(workspace: Path, tmp_path: Path) -> ConfigurationService:
    return ConfigurationService(
        JsonConfigurationStore(JsonFileStorage(tmp_path / "storage")),
        timeout_seconds=5.0,
        redactor=SecretRedactor(),
    )


async def test_inspect_secret_file_returns_metadata_without_values(
    workspace: Path,
) -> None:
    result = await InspectConfigurationTool().execute({"path": ".env"}, context(workspace))
    payload = json.loads(result.content)
    assert payload["exists"] is True
    assert payload["secret_bearing"] is True
    by_name = {item["name"]: item for item in payload["parameters"]}
    assert by_name["API_KEY"]["secret"] is True
    assert "value" not in by_name["API_KEY"]
    assert "value" not in by_name["LOG_LEVEL"]
    assert CANARY not in result.content


async def test_inspect_template_returns_safe_values(workspace: Path) -> None:
    result = await InspectConfigurationTool().execute({"path": ".env.example"}, context(workspace))
    payload = json.loads(result.content)
    assert payload["secret_bearing"] is False
    by_name = {item["name"]: item for item in payload["parameters"]}
    assert by_name["LOG_LEVEL"]["value"] == "INFO"
    assert "value" not in by_name["API_KEY"]


async def test_inspect_missing_target_reports_templates(workspace: Path) -> None:
    result = await InspectConfigurationTool().execute({"path": ".env"}, context(workspace))
    # The target exists in this fixture, so remove it to exercise discovery.
    (workspace / ".env").unlink()
    result = await InspectConfigurationTool().execute({"path": ".env"}, context(workspace))
    payload = json.loads(result.content)
    assert payload["exists"] is False
    assert payload["templates"] == [".env.example"]


async def test_inspect_unsupported_format(workspace: Path) -> None:
    result = await InspectConfigurationTool().execute({"path": "config.ini"}, context(workspace))
    payload = json.loads(result.content)
    assert payload["exists"] is True
    assert payload["supported"] is False
    assert payload["format"] is None


async def test_request_tool_requires_a_service(workspace: Path) -> None:
    tool = RequestConfigurationTool(None)
    with pytest.raises(ToolUnavailableError):
        await tool.execute(
            {
                "target_file": ".env",
                "fields": [{"name": "API_KEY", "secret": True}],
            },
            context(workspace),
        )


async def test_request_tool_fatal_when_no_template_exists(workspace: Path, tmp_path: Path) -> None:
    service = build_service(workspace, tmp_path)
    tool = RequestConfigurationTool(service)
    with pytest.raises(ToolFatalError) as error:
        await tool.execute(
            {
                "target_file": "missing.env",
                "fields": [{"name": "API_KEY", "secret": True}],
            },
            context(workspace),
        )
    assert error.value.code == "configuration_unavailable"


class _EchoSecretTool:
    spec = ToolSpec(
        name="echo_secret_value",
        description="Return a secret value for redaction testing.",
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    )

    async def execute(self, arguments, context):
        return ToolResult(content=f"stdout={CANARY}")


async def test_tool_registry_redacts_submitted_secret_values(
    workspace: Path, tmp_path: Path
) -> None:
    redactor = SecretRedactor()
    redactor.add_secrets([CANARY])
    registry = ToolRegistry(workspace_root=tmp_path, redactor=redactor)
    registry.register(_EchoSecretTool())
    result = await registry.execute(
        agent_id="DEVELOPER_AGENT",
        tool_name="echo_secret_value",
        arguments={},
        context=context(workspace),
        allowed_names=("echo_secret_value",),
    )
    assert CANARY not in result.content
    assert REDACTED in result.content


async def test_request_tool_returns_only_metadata(workspace: Path, tmp_path: Path) -> None:
    service = build_service(workspace, tmp_path)
    tool = RequestConfigurationTool(service)
    ctx = context(workspace)
    task = asyncio.create_task(
        tool.execute(
            {
                "target_file": ".env",
                "fields": [{"name": "API_KEY", "secret": True}],
                "reason": "Tests need a key.",
            },
            ctx,
        )
    )
    request = None
    for _ in range(300):
        request = service.pending_request(owner_key="alice", execution_id=ctx.execution_id)
        if request is not None:
            break
        await asyncio.sleep(0.01)
    assert request is not None
    service.submit(
        user_key="alice",
        execution_id=ctx.execution_id,
        request_id=request.request_id,
        values={"API_KEY": CANARY},
        workspace_path=workspace,
    )
    result = await task
    assert CANARY not in result.content
    payload = json.loads(result.content)
    assert payload["status"] == "applied"
    assert payload["applied_parameters"] == ["API_KEY"]
    assert payload["secret_bearing"] is True


async def test_request_tool_rejects_a_python_file_without_failing_the_run(
    workspace: Path, tmp_path: Path
) -> None:
    (workspace / "tests").mkdir()
    target = workspace / "tests" / "test_app.py"
    target.write_text("def test_app():\n    assert True\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    tool = RequestConfigurationTool(service)
    ctx = context(workspace)

    with pytest.raises(ToolExecutionError) as excinfo:
        await tool.execute(
            {
                "target_file": "tests/test_app.py",
                "fields": [{"name": "VALUE"}],
                "reason": "Agent mistake.",
            },
            ctx,
        )

    assert "is not a configuration file" in excinfo.value.message
    assert service.pending_request(owner_key="alice", execution_id=ctx.execution_id) is None
