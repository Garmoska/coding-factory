"""Agent tools for configuration inspection and user-supplied values.

Neither tool returns a secret value. The request tool blocks until an authorized
user submits values through the Backend; the Backend alone writes them.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from ..tools.base import (
    ToolCancelled,
    ToolContext,
    ToolExecutionError,
    ToolFatalError,
    ToolResult,
    ToolSpec,
    ToolUnavailableError,
)
from .formats import detect_format, parse_parameters
from .models import (
    ConfigField,
    ConfigurationFatalError,
    ConfigurationValidationError,
)
from .secrets import is_secret_file
from .service import ConfigurationService
from .writer import (
    ConfigurationPathError,
    ConfigurationPathGuard,
    discover_template,
    read_utf8_text,
)

MAX_INSPECTED_PARAMETERS = 200


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


class InspectConfigurationTool:
    """Return parameter names/metadata from an existing config or template."""

    spec = ToolSpec(
        name="inspect_configuration",
        description=(
            "Inspect an existing configuration file or template in the Workspace. "
            "Returns parameter names, types, and whether values are present. "
            "Secret-bearing files are allowed, but their values are never returned."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1, "maxLength": 500},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    )

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return await asyncio.to_thread(self._execute, arguments, context)

    def _execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        try:
            guard = ConfigurationPathGuard(context.workspace_path)
            path = guard.resolve(arguments["path"], label="configuration path")
            relative = guard.relative(path)
        except ConfigurationPathError as exc:
            raise ToolExecutionError(exc.message) from exc

        fmt = detect_format(relative)
        file_secret = is_secret_file(Path(relative).name)
        payload: dict[str, Any] = {
            "path": relative,
            "exists": path.is_file(),
            "format": fmt.value if fmt is not None else None,
            "supported": fmt is not None,
            "secret_bearing": file_secret,
            "parameters": [],
            "templates": [],
            "truncated": False,
        }

        if path.is_file():
            if fmt is None:
                payload["notes"] = [
                    "The file exists but its format is not supported for editing. "
                    "Supported formats: dotenv, properties, JSON, YAML, TOML."
                ]
                return ToolResult(content=_json(payload))
            try:
                text = read_utf8_text(path)
                parameters = parse_parameters(
                    text,
                    fmt,
                    include_values=True,
                    file_secret=file_secret,
                )
            except Exception as exc:  # noqa: BLE001 - tool-safe error boundary
                message = getattr(exc, "message", "The configuration file could not be read.")
                raise ToolExecutionError(str(message)) from exc
            payload["parameters"] = [
                parameter.to_dict(include_value=not file_secret)
                for parameter in parameters[:MAX_INSPECTED_PARAMETERS]
            ]
            payload["truncated"] = len(parameters) > MAX_INSPECTED_PARAMETERS
            return ToolResult(content=_json(payload))

        discovered = discover_template(guard, relative)
        if discovered is not None:
            payload["templates"] = [discovered]
        return ToolResult(content=_json(payload))


class RequestConfigurationTool:
    """Block until an authorized user supplies configuration values."""

    def __init__(self, service: ConfigurationService | None) -> None:
        self._service = service
        timeout = service.tool_timeout_seconds if service is not None else 30.0
        self.spec = ToolSpec(
            name="request_configuration",
            description=(
                "Ask Code Factory to obtain required configuration values from the user. "
                "The Runtime writes the values into an existing configuration file or a "
                "template-derived working file. Values are never returned to you. Use "
                "inspect_configuration first to discover parameter names and templates. "
                "Only configuration files are supported (dotenv, properties, JSON, YAML, "
                "TOML). Never use this tool for source, test, or executable files: use "
                "inspect_configuration to inspect them and run_command to run tests."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target_file": {"type": "string", "minLength": 1, "maxLength": 500},
                    "template_file": {
                        "type": ["string", "null"],
                        "maxLength": 500,
                    },
                    "reason": {"type": "string", "maxLength": 500},
                    "fields": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 50,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": 128,
                                },
                                "description": {"type": "string", "maxLength": 300},
                                "secret": {"type": "boolean"},
                                "required": {"type": "boolean"},
                                "type": {
                                    "type": "string",
                                    "enum": ["string", "integer", "boolean"],
                                },
                            },
                            "required": ["name"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["target_file", "fields"],
                "additionalProperties": False,
            },
            timeout_seconds=timeout,
        )

    @staticmethod
    def _require_configuration_target(arguments: dict[str, Any], context: ToolContext) -> None:
        """Reject a non-configuration file before the request becomes fatal.

        Agents occasionally pass a source, test, or executable path by mistake.
        A recoverable tool error lets the agent correct itself instead of
        aborting the Execution with a fatal configuration failure.
        """
        try:
            guard = ConfigurationPathGuard(context.workspace_path)
            target = guard.resolve(arguments["target_file"], label="configuration target")
            target_relative = guard.relative(target)
            template_raw = arguments.get("template_file")
            template = (
                guard.resolve(template_raw, label="configuration template")
                if isinstance(template_raw, str) and template_raw.strip()
                else None
            )
        except ConfigurationPathError as exc:
            raise ToolExecutionError(exc.message) from exc

        unsupported: list[str] = []
        if target.is_file() and detect_format(target_relative) is None:
            unsupported.append(target_relative)
        if template is not None and template.is_file():
            template_relative = guard.relative(template)
            if detect_format(template_relative) is None:
                unsupported.append(template_relative)
        if unsupported:
            raise ToolExecutionError(
                f"{unsupported[0]!r} is not a configuration file. "
                "request_configuration supports dotenv, properties, JSON, YAML, and "
                "TOML only; use inspect_configuration to inspect a file or "
                "run_command to run tests."
            )

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        service = self._service
        if service is None:
            raise ToolUnavailableError("Configuration requests are not enabled for this instance.")
        try:
            fields = [ConfigField.from_payload(raw) for raw in arguments.get("fields", [])]
        except ConfigurationValidationError as exc:
            raise ToolExecutionError(exc.message) from exc

        self._require_configuration_target(arguments, context)

        try:
            request = await service.request_and_wait(
                execution_id=context.execution_id,
                owner_key=context.owner_key,
                workspace_path=context.workspace_path,
                cancellation=context.cancellation,
                target_file=arguments["target_file"],
                template_file=arguments.get("template_file"),
                reason=str(arguments.get("reason") or ""),
                fields=fields,
            )
        except ConfigurationValidationError as exc:
            raise ToolExecutionError(exc.message) from exc
        except ConfigurationFatalError as exc:
            if exc.code == "cancelled":
                raise ToolCancelled(exc.message) from exc
            raise ToolFatalError(exc.message, code=exc.code) from exc

        return ToolResult(
            content=_json(
                {
                    "request_id": request.request_id,
                    "target_file": request.target_file,
                    "template_file": request.template_file,
                    "status": request.status.value,
                    "applied_parameters": list(request.applied_parameters),
                    "secret_bearing": request.secret_bearing,
                    "excluded_from_git": request.excluded_from_git,
                    "classification_reasons": list(request.classification_reasons),
                }
            )
        )


__all__ = ["InspectConfigurationTool", "RequestConfigurationTool"]
