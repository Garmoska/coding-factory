"""Tool Registry tests: allowlists, schemas, context, timeouts, and redaction."""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any

import pytest

from code_factory.execution.cancellation import CancellationController
from code_factory.tools.base import (
    SystemOperation,
    ToolCancelled,
    ToolContext,
    ToolContextError,
    ToolNotAllowedError,
    ToolResult,
    ToolSpec,
    ToolTimeoutError,
    ToolUnavailableError,
    ToolValidationError,
)
from code_factory.tools.probes import probe_tools
from code_factory.tools.redaction import SecretRedactor
from code_factory.tools.registry import ToolRegistry


class EchoTool:
    def __init__(self) -> None:
        self.spec = ToolSpec(
            name="echo",
            description="Echo text.",
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string", "minLength": 1}},
                "required": ["text"],
                "additionalProperties": False,
            },
        )
        self.calls = 0

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        self.calls += 1
        return ToolResult(content=arguments["text"])


class SlowTool:
    def __init__(self) -> None:
        self.spec = ToolSpec(
            name="slow",
            description="Sleep.",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            timeout_seconds=0.02,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        await asyncio.sleep(0.5)
        return ToolResult(content="late")


@pytest.fixture
def workspace(tmp_path: Path) -> tuple[Path, Path]:
    root = (tmp_path / "workspaces").resolve()
    repo = root / "alice" / str(uuid.uuid4()) / "repo"
    repo.mkdir(parents=True)
    return root, repo


def context(repo: Path, **overrides: Any) -> ToolContext:
    values: dict[str, Any] = {
        "execution_id": str(uuid.uuid4()),
        "owner_key": "alice",
        "workspace_path": repo,
        "agent_id": "developer",
    }
    values.update(overrides)
    return ToolContext(**values)


def registry(root: Path, **overrides: Any) -> ToolRegistry:
    values: dict[str, Any] = {
        "workspace_root": root,
        "timeout_seconds": 1.0,
        "max_result_chars": 200,
        "redactor": SecretRedactor(["super-secret-value"]),
    }
    values.update(overrides)
    return ToolRegistry(**values)


async def test_allowlisted_tool_runs_and_exposes_schema(workspace) -> None:
    root, repo = workspace
    tools = registry(root)
    echo = EchoTool()
    tools.register(echo)

    schemas = tools.openai_tools_for("developer", ("echo",))
    assert schemas[0]["function"]["name"] == "echo"
    result = await tools.execute(
        agent_id="developer",
        tool_name="echo",
        arguments={"text": "hello"},
        context=context(repo),
        allowed_names=("echo",),
    )
    assert result.content == "hello"
    assert echo.calls == 1


async def test_tool_not_allowlisted_never_executes(workspace) -> None:
    root, repo = workspace
    tools = registry(root)
    echo = EchoTool()
    tools.register(echo)

    with pytest.raises(ToolNotAllowedError):
        await tools.execute(
            agent_id="developer",
            tool_name="echo",
            arguments={"text": "hello"},
            context=context(repo),
            allowed_names=(),
        )
    assert echo.calls == 0


async def test_unknown_tool_and_system_operation_are_unavailable(workspace) -> None:
    root, repo = workspace
    tools = registry(root)

    with pytest.raises(ToolUnavailableError):
        tools.validate_agent_tools("developer", ("does_not_exist",))

    with pytest.raises(ToolUnavailableError):
        tools.validate_agent_tools("developer", (SystemOperation.GIT_PUSH.value,))

    with pytest.raises(ToolNotAllowedError):
        await tools.execute(
            agent_id="developer",
            tool_name=SystemOperation.GIT_COMMIT.value,
            arguments={},
            context=context(repo),
            allowed_names=(SystemOperation.GIT_COMMIT.value,),
        )


def test_system_operation_names_cannot_be_registered(workspace) -> None:
    root, _ = workspace
    tools = registry(root)

    class CommitTool(EchoTool):
        def __init__(self) -> None:
            super().__init__()
            self.spec = ToolSpec(
                name="git_commit",
                description="Not allowed.",
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            )

    with pytest.raises(ValueError):
        tools.register(CommitTool())


def test_probe_tools_are_not_agent_tools(workspace) -> None:
    root, _ = workspace
    tools = registry(root)
    for probe in probe_tools():
        tools.register(probe, probe=True)

    with pytest.raises(ToolUnavailableError):
        tools.validate_agent_tools("developer", ("cf_probe_echo",))


async def test_invalid_arguments_do_not_execute(workspace) -> None:
    root, repo = workspace
    tools = registry(root)
    echo = EchoTool()
    tools.register(echo)

    with pytest.raises(ToolValidationError) as caught:
        await tools.execute(
            agent_id="developer",
            tool_name="echo",
            arguments={"text": 5},
            context=context(repo),
            allowed_names=("echo",),
        )
    assert "text" in str(caught.value)
    assert echo.calls == 0


async def test_tool_timeout(workspace) -> None:
    root, repo = workspace
    tools = registry(root)
    tools.register(SlowTool())

    with pytest.raises(ToolTimeoutError):
        await tools.execute(
            agent_id="developer",
            tool_name="slow",
            arguments={},
            context=context(repo),
            allowed_names=("slow",),
        )


async def test_result_is_redacted_and_bounded(workspace) -> None:
    root, repo = workspace
    tools = registry(root, max_result_chars=40)
    echo = EchoTool()
    tools.register(echo)

    result = await tools.execute(
        agent_id="developer",
        tool_name="echo",
        arguments={
            "text": ("super-secret-value Authorization: Bearer abcdefgh12345678 " + "x" * 200)
        },
        context=context(repo),
        allowed_names=("echo",),
    )

    assert "super-secret-value" not in result.content
    assert "abcdefgh12345678" not in result.content
    assert "[tool result truncated]" in result.content


async def test_context_is_validated(workspace, tmp_path: Path) -> None:
    root, repo = workspace
    tools = registry(root)
    tools.register(EchoTool())

    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(ToolContextError):
        await tools.execute(
            agent_id="developer",
            tool_name="echo",
            arguments={"text": "x"},
            context=context(outside),
            allowed_names=("echo",),
        )

    controller = CancellationController()
    controller.request_cancel()
    with pytest.raises(ToolCancelled):
        await tools.execute(
            agent_id="developer",
            tool_name="echo",
            arguments={"text": "x"},
            context=context(repo, cancellation=controller),
            allowed_names=("echo",),
        )

    with pytest.raises(ToolNotAllowedError):
        await tools.execute(
            agent_id="other",
            tool_name="echo",
            arguments={"text": "x"},
            context=context(repo),
            allowed_names=("echo",),
        )


async def test_audit_log_has_no_arguments(workspace, caplog) -> None:
    root, repo = workspace
    tools = registry(root)
    tools.register(EchoTool())

    with caplog.at_level(logging.INFO):
        await tools.execute(
            agent_id="developer",
            tool_name="echo",
            arguments={"text": "argument-that-must-not-be-logged"},
            context=context(repo),
            allowed_names=("echo",),
        )

    assert "tool_executed" in caplog.text
    assert "argument-that-must-not-be-logged" not in caplog.text


def test_duplicate_and_invalid_schema_registration(workspace) -> None:
    root, _ = workspace
    tools = registry(root)
    tools.register(EchoTool())
    with pytest.raises(ValueError):
        tools.register(EchoTool())

    class BadSchema(EchoTool):
        def __init__(self) -> None:
            super().__init__()
            self.spec = ToolSpec(
                name="bad",
                description="Bad.",
                input_schema={"type": "not-a-real-type"},
            )

    with pytest.raises(ValueError):
        tools.register(BadSchema())
