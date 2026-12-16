"""Provider-neutral tool contracts and the System Operations boundary."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


class ToolKind(StrEnum):
    """Agent tools are the only tools the model may see."""

    AGENT = "agent"


class SystemOperation(StrEnum):
    """Closed set of privileged Runtime-only operations.

    No Tool Registry entry, agent allowlist, or model-visible schema may use
    these names or aliases. Agents never receive a tool that performs them.
    """

    WORKER_LIFECYCLE = "worker.lifecycle"
    WORKSPACE_CREATE = "workspace.create"
    WORKSPACE_DELETE = "workspace.delete"
    SECRETS_WRITE = "secrets.write"
    GIT_COMMIT = "git.commit"
    GIT_PUSH = "git.push"
    JIRA_PUBLISH = "jira.publish"
    JIRA_TRANSITION = "jira.transition"
    PERSISTENCE_PRIVILEGED = "persistence.privileged"


SYSTEM_OPERATION_NAMES: frozenset[str] = frozenset(
    {operation.value for operation in SystemOperation}
) | frozenset(
    {
        "worker_lifecycle",
        "workspace_create",
        "workspace_delete",
        "secrets_write",
        "git_commit",
        "git_push",
        "jira_publish",
        "jira_transition",
        "commit",
        "push",
        "create_pr",
        "merge",
        "transition_jira",
    }
)


class ToolError(Exception):
    """Base class for audit-safe tool failures (never includes arguments)."""

    code = "tool_error"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class ToolValidationError(ToolError):
    code = "tool_invalid_arguments"


class ToolNotAllowedError(ToolError):
    code = "tool_not_allowed"


class ToolUnavailableError(ToolError):
    code = "tool_unavailable"


class ToolContextError(ToolError):
    code = "tool_invalid_context"


class ToolExecutionError(ToolError):
    code = "tool_execution_failed"


class ToolTimeoutError(ToolError):
    code = "tool_timeout"


class ToolCancelled(ToolError):
    code = "tool_cancelled"


class ToolFatalError(ToolError):
    """A tool outcome that must fail the Execution rather than the model turn.

    Used for configuration outcomes that require the Execution to stop with an
    actionable error (missing template, timeout, unsafe secret target).
    """

    code = "tool_fatal"


@dataclass(frozen=True)
class ToolSpec:
    """One coarse-grained tool exposed to a specific agent allowlist."""

    name: str
    description: str
    input_schema: dict[str, Any]
    kind: ToolKind = ToolKind.AGENT
    timeout_seconds: float | None = None
    probe_only: bool = False

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema,
            },
        }


@dataclass(frozen=True)
class ToolResult:
    content: str
    is_error: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolContext:
    """Explicit execution context validated before any tool runs."""

    execution_id: str
    owner_key: str
    workspace_path: Path
    agent_id: str
    cancellation: Any | None = None

    @property
    def is_cancelled(self) -> bool:
        return bool(self.cancellation is not None and self.cancellation.is_cancelled)

    def validate(self, workspace_root: Path) -> None:
        if not self.execution_id.strip():
            raise ToolContextError("The tool context has no Execution ID.")
        if not self.owner_key.strip():
            raise ToolContextError("The tool context has no owner key.")
        if not self.agent_id.strip():
            raise ToolContextError("The tool context has no agent ID.")
        if self.is_cancelled:
            raise ToolCancelled("The Execution was cancelled.")

        root = workspace_root.expanduser().resolve()
        workspace = self.workspace_path.expanduser().resolve()
        if not workspace.is_dir():
            raise ToolContextError("The Execution workspace does not exist.")
        try:
            workspace.relative_to(root)
        except ValueError as exc:
            raise ToolContextError(
                "The Execution workspace is outside the configured workspace root."
            ) from exc


class Tool(Protocol):
    @property
    def spec(self) -> ToolSpec:
        """Tool metadata and JSON Schema."""

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        """Execute with already-schema-validated arguments."""
