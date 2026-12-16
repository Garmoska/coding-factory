"""Tool Registry: allowlists, JSON Schema validation, timeouts, and redaction."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from .base import (
    SYSTEM_OPERATION_NAMES,
    TOOL_NAME_PATTERN,
    Tool,
    ToolContext,
    ToolError,
    ToolExecutionError,
    ToolNotAllowedError,
    ToolResult,
    ToolSpec,
    ToolTimeoutError,
    ToolUnavailableError,
    ToolValidationError,
)
from .redaction import SecretRedactor

logger = logging.getLogger(__name__)


class ToolRegistry:
    """Runtime-owned registry of agent tools.

    The model never executes a tool. Runtime validates the execution context,
    the per-agent allowlist, and the JSON Schema arguments, then invokes the
    tool with a timeout and redacts the result before it reaches the model.
    """

    def __init__(
        self,
        *,
        workspace_root: Path,
        timeout_seconds: float = 30.0,
        max_result_chars: int = 20000,
        redactor: SecretRedactor | None = None,
        allowed_command_prefixes: tuple[tuple[str, ...], ...] = (),
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        if max_result_chars <= 0:
            raise ValueError("max_result_chars must be positive.")
        self._workspace_root = workspace_root.expanduser().resolve()
        self._timeout = timeout_seconds
        self._max_result_chars = max_result_chars
        self._redactor = redactor or SecretRedactor()
        self._allowed_command_prefixes = allowed_command_prefixes
        self._tools: dict[str, Tool] = {}
        self._probe_tools: set[str] = set()

    # ---- registration ---------------------------------------------------

    def register(self, tool: Tool, *, probe: bool = False) -> None:
        spec = tool.spec
        if not TOOL_NAME_PATTERN.fullmatch(spec.name):
            raise ValueError(f"Invalid tool name: {spec.name!r}.")
        if spec.name in SYSTEM_OPERATION_NAMES:
            raise ValueError(
                f"Tool name {spec.name!r} is a System Operation and cannot be exposed to agents."
            )
        if spec.name in self._tools:
            raise ValueError(f"Duplicate tool name: {spec.name!r}.")
        try:
            Draft202012Validator.check_schema(spec.input_schema)
        except SchemaError as exc:
            raise ValueError(f"Invalid JSON Schema for tool {spec.name!r}: {exc.message}") from exc
        if probe != spec.probe_only:
            raise ValueError(f"Tool {spec.name!r} probe flag does not match its specification.")
        self._tools[spec.name] = tool
        if probe:
            self._probe_tools.add(spec.name)

    @property
    def registered_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools))

    @property
    def allowed_command_prefixes(self) -> tuple[tuple[str, ...], ...]:
        return self._allowed_command_prefixes

    # ---- per-agent allowlists ------------------------------------------

    def validate_agent_tools(self, agent_id: str, names: tuple[str, ...]) -> tuple[str, ...]:
        """Return the validated allowlist or raise an audit-safe error."""
        validated: list[str] = []
        for name in names:
            if name in SYSTEM_OPERATION_NAMES:
                raise ToolUnavailableError(
                    f"Agent {agent_id!r} lists System Operation {name!r}; "
                    "System Operations are not agent tools."
                )
            tool = self._tools.get(name)
            if tool is None:
                raise ToolUnavailableError(f"Agent {agent_id!r} lists unavailable tool {name!r}.")
            if name in self._probe_tools:
                raise ToolUnavailableError(f"Agent {agent_id!r} lists probe-only tool {name!r}.")
            if name not in validated:
                validated.append(name)
        return tuple(validated)

    def openai_tools_for(self, agent_id: str, names: tuple[str, ...]) -> list[dict[str, Any]]:
        validated = self.validate_agent_tools(agent_id, names)
        return [self._tools[name].spec.openai_schema() for name in validated]

    def openai_probe_tools(self, names: tuple[str, ...]) -> list[dict[str, Any]]:
        """Schemas for capability-probe tools supplied by this registry."""
        schemas: list[dict[str, Any]] = []
        for name in names:
            tool = self._tools.get(name)
            if tool is None or name not in self._probe_tools:
                raise ToolUnavailableError(f"Probe tool {name!r} is not registered.")
            schemas.append(tool.spec.openai_schema())
        return schemas

    def probe_schema(self, name: str) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None or name not in self._probe_tools:
            raise ToolUnavailableError(f"Probe tool {name!r} is not registered.")
        return tool.spec.input_schema

    # ---- execution ------------------------------------------------------

    async def execute(
        self,
        *,
        agent_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        context: ToolContext,
        allowed_names: tuple[str, ...],
    ) -> ToolResult:
        started = time.monotonic()
        context.validate(self._workspace_root)
        if agent_id != context.agent_id:
            raise ToolNotAllowedError("The tool context belongs to a different agent.")
        if tool_name in SYSTEM_OPERATION_NAMES:
            raise ToolNotAllowedError("System Operations cannot be invoked by agents.")
        if tool_name not in allowed_names:
            raise ToolNotAllowedError(
                f"Tool {tool_name!r} is not in the allowlist for agent {agent_id!r}."
            )
        tool = self._tools.get(tool_name)
        if tool is None:
            raise ToolUnavailableError(f"Tool {tool_name!r} is not registered.")
        if tool_name in self._probe_tools:
            raise ToolNotAllowedError(f"Tool {tool_name!r} is a probe-only tool.")

        self._validate_arguments(tool.spec, arguments)
        timeout = tool.spec.timeout_seconds or self._timeout
        try:
            result = await asyncio.wait_for(tool.execute(arguments, context), timeout=timeout)
        except TimeoutError as exc:
            self._audit(agent_id, context, tool_name, "timeout", started)
            raise ToolTimeoutError(f"Tool {tool_name!r} timed out.") from exc
        except ToolError as exc:
            self._audit(agent_id, context, tool_name, exc.code, started)
            raise
        except Exception as exc:  # noqa: BLE001 - audit-safe generic failure
            logger.exception(
                "tool_execution_error",
                extra={
                    "context": {
                        "agent_id": agent_id,
                        "execution_id": context.execution_id,
                        "tool": tool_name,
                    }
                },
            )
            self._audit(agent_id, context, tool_name, "tool_execution_failed", started)
            raise ToolExecutionError(f"Tool {tool_name!r} failed.") from exc

        content, truncated = self._bound(self._redactor.redact_text(result.content))
        metadata = self._redactor.redact(result.metadata)
        self._audit(agent_id, context, tool_name, "ok", started)
        return ToolResult(
            content=content,
            is_error=result.is_error,
            metadata=metadata if isinstance(metadata, dict) else {},
        )

    # ---- internals ------------------------------------------------------

    def _validate_arguments(self, spec: ToolSpec, arguments: dict[str, Any]) -> None:
        if not isinstance(arguments, dict):
            raise ToolValidationError(f"Arguments for tool {spec.name!r} must be an object.")
        validator = Draft202012Validator(spec.input_schema)
        errors = sorted(validator.iter_errors(arguments), key=lambda item: list(item.path))
        if not errors:
            return
        first = errors[0]
        path = ".".join(str(part) for part in first.absolute_path) or "$"
        raise ToolValidationError(
            f"Invalid arguments for tool {spec.name!r} at {path}: "
            f"{first.validator!r} constraint failed."
        )

    def _bound(self, content: str) -> tuple[str, bool]:
        if len(content) <= self._max_result_chars:
            return content, False
        marker = "\n... [tool result truncated]"
        return content[: self._max_result_chars] + marker, True

    def _audit(
        self,
        agent_id: str,
        context: ToolContext,
        tool_name: str,
        outcome: str,
        started: float,
    ) -> None:
        logger.info(
            "tool_executed",
            extra={
                "context": {
                    "agent_id": agent_id,
                    "execution_id": context.execution_id,
                    "tool": tool_name,
                    "outcome": outcome,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                }
            },
        )
