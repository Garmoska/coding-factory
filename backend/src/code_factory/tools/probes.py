"""Registry-supplied no-op tools used only by the LLM capability probe.

These tools never touch the repository, Workspace, or external systems. They
let the capability check verify native Tool Calling and JSON Schema handling
without granting the model a real operation.
"""

from __future__ import annotations

import json
from typing import Any

from .base import ToolContext, ToolResult, ToolSpec


class _ProbeTool:
    spec: ToolSpec

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return ToolResult(content=json.dumps({"probe": arguments}, sort_keys=True))


class ProbeEchoTool(_ProbeTool):
    spec = ToolSpec(
        name="cf_probe_echo",
        description=(
            "Capability probe only. Echo the supplied probe value. "
            "This tool has no repository or external effect."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "probe": {"type": "string", "minLength": 1, "maxLength": 100},
            },
            "required": ["probe"],
            "additionalProperties": False,
        },
        timeout_seconds=5.0,
        probe_only=True,
    )


class ProbeNoteTool(_ProbeTool):
    spec = ToolSpec(
        name="cf_probe_note",
        description=(
            "Capability probe only. Record a short note. "
            "This tool has no repository or external effect."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "note": {"type": "string", "minLength": 1, "maxLength": 100},
            },
            "required": ["note"],
            "additionalProperties": False,
        },
        timeout_seconds=5.0,
        probe_only=True,
    )


def probe_tools() -> list[_ProbeTool]:
    return [ProbeEchoTool(), ProbeNoteTool()]
