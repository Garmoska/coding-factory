"""Tool Registry: coarse agent tools and the closed System Operations boundary."""

from .base import (
    SystemOperation,
    Tool,
    ToolCancelled,
    ToolContext,
    ToolContextError,
    ToolError,
    ToolExecutionError,
    ToolFatalError,
    ToolKind,
    ToolNotAllowedError,
    ToolResult,
    ToolSpec,
    ToolTimeoutError,
    ToolUnavailableError,
    ToolValidationError,
)
from .redaction import SecretRedactor

_LAZY_EXPORTS = {
    "WriteTestFileTool": (".builtin", "WriteTestFileTool"),
    "default_agent_tools": (".builtin", "default_agent_tools"),
    "is_test_path": (".builtin", "is_test_path"),
    "probe_tools": (".probes", "probe_tools"),
    "ToolRegistry": (".registry", "ToolRegistry"),
}


def __getattr__(name: str):
    """Load heavier tool modules lazily to avoid configuration/tools import cycles."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    module = import_module(target[0], __name__)
    return getattr(module, target[1])


__all__ = [
    "SecretRedactor",
    "SystemOperation",
    "Tool",
    "ToolCancelled",
    "ToolContext",
    "ToolContextError",
    "ToolError",
    "ToolExecutionError",
    "ToolFatalError",
    "ToolKind",
    "ToolNotAllowedError",
    "ToolRegistry",
    "ToolResult",
    "ToolSpec",
    "ToolTimeoutError",
    "ToolUnavailableError",
    "ToolValidationError",
    "WriteTestFileTool",
    "default_agent_tools",
    "is_test_path",
    "probe_tools",
]
