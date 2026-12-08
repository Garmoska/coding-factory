"""Startup capability probe for the configured OpenAI-compatible endpoint.

The probe verifies native Tool Calling, JSON Schema arguments, structured tool
calls, tool-result follow-up, and a safe end-to-end sample using no-op tools
supplied by the Code Factory Tool Registry. It never sends repository, user, or
credential material beyond the configured authentication header.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

from ...core.config import Settings
from ...execution.models import as_iso, utc_now
from ...tools.base import ToolError
from ...tools.registry import ToolRegistry
from .base import (
    LlmAuthenticationError,
    LlmError,
    LlmNotConfigured,
    LlmProvider,
    LlmResponse,
)

_PROBE_VALUE = "code-factory-probe"
_PROBE_NOTE = "code-factory"
_SYSTEM_PROMPT = (
    "You are a Code Factory capability probe. Follow the instruction exactly. "
    "Do not reveal reasoning, secrets, or credentials."
)


@dataclass(frozen=True)
class CapabilityCheck:
    status: str
    detail: str | None = None


@dataclass(frozen=True)
class CapabilityReport:
    status: str
    checks: dict[str, CapabilityCheck] = field(default_factory=dict)
    reason: str | None = None
    model: str | None = None
    checked_at: str | None = None

    @classmethod
    def unchecked(cls, status: str, reason: str, *, model: str | None = None) -> CapabilityReport:
        return cls(
            status=status,
            reason=reason,
            model=model,
            checked_at=as_iso(utc_now()),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "model": self.model,
            "checked_at": self.checked_at,
            "checks": {
                name: {"status": check.status, "detail": check.detail}
                for name, check in sorted(self.checks.items())
            },
        }


class LlmCapabilityChecker:
    def __init__(
        self,
        settings: Settings,
        tools: ToolRegistry,
        *,
        now: Any = utc_now,
    ) -> None:
        self._settings = settings
        self._tools = tools
        self._now = now

    async def check(self, provider: LlmProvider) -> CapabilityReport:
        checked_at = as_iso(self._now())
        if not self._settings.llm_configured:
            return CapabilityReport(
                status="not_configured",
                reason="The LLM endpoint/model is not configured.",
                model=self._settings.llm_model or None,
                checked_at=checked_at,
            )

        checks: dict[str, CapabilityCheck] = {}
        try:
            readiness = await provider.check_readiness()
        except LlmError as exc:
            return self._report(
                "unavailable",
                checks,
                exc.message,
                checked_at,
                reachability=CapabilityCheck("failed", exc.message),
            )
        except Exception:
            return self._report(
                "unavailable",
                checks,
                "The LLM endpoint could not be reached.",
                checked_at,
                reachability=CapabilityCheck("failed", "The LLM endpoint could not be reached."),
            )
        reachability_status = (
            "ok"
            if readiness.status == "ok"
            else "unknown"
            if readiness.status == "unknown"
            else "failed"
        )
        checks["reachability"] = CapabilityCheck(reachability_status, readiness.reason)
        if readiness.status == "unavailable":
            return self._report(
                "unavailable",
                checks,
                readiness.reason or "The LLM endpoint is unavailable.",
                checked_at,
            )

        try:
            echo_tool = self._tools.openai_probe_tools(("cf_probe_echo",))[0]
        except ToolError:
            return self._report(
                "unavailable",
                checks,
                "The capability probe tool is unavailable.",
                checked_at,
            )

        probe_messages = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "Call the cf_probe_echo tool exactly once with "
                    f'probe="{_PROBE_VALUE}". Do not answer in text.'
                ),
            },
        ]
        try:
            response = await provider.complete(
                probe_messages,
                tools=[echo_tool],
                tool_choice={
                    "type": "function",
                    "function": {"name": "cf_probe_echo"},
                },
            )
        except LlmNotConfigured as exc:
            return self._report("not_configured", checks, exc.message, checked_at)
        except LlmAuthenticationError as exc:
            return self._report("unavailable", checks, exc.message, checked_at)
        except LlmError as exc:
            return self._report("unavailable", checks, exc.message, checked_at)
        except Exception:
            return self._report(
                "unavailable",
                checks,
                "The LLM capability probe failed unexpectedly.",
                checked_at,
            )

        if not response.tool_calls:
            checks["tool_calling"] = CapabilityCheck(
                "failed", "The endpoint returned no structured tool call."
            )
            return self._report(
                "unavailable",
                checks,
                "Native Tool Calling was not observed.",
                checked_at,
                model=response.model,
            )
        call = response.tool_calls[0]
        if call.name != "cf_probe_echo":
            checks["tool_calling"] = CapabilityCheck(
                "failed", "The endpoint called an unexpected tool."
            )
            return self._report(
                "unavailable",
                checks,
                "The endpoint did not follow the supplied tool schema.",
                checked_at,
                model=response.model,
            )
        checks["tool_calling"] = CapabilityCheck("ok")
        checks["structured_tool_calls"] = CapabilityCheck(
            "ok" if call.id else "unknown",
            None if call.id else "The tool call had no provider ID.",
        )
        schema = self._tools.probe_schema("cf_probe_echo")
        try:
            Draft202012Validator(schema).validate(call.arguments)
        except (ValidationError, SchemaError):
            checks["json_schema_arguments"] = CapabilityCheck(
                "failed", "Arguments did not validate against the tool JSON Schema."
            )
            return self._report(
                "unavailable",
                checks,
                "The endpoint did not produce valid JSON Schema arguments.",
                checked_at,
                model=response.model,
            )
        checks["json_schema_arguments"] = CapabilityCheck("ok")

        follow_up_ok = await self._follow_up(provider, probe_messages, response, checks)
        if not follow_up_ok:
            return self._report(
                "unknown",
                checks,
                "Tool-result follow-up was not verified.",
                checked_at,
                model=response.model,
            )
        checks["tool_result_follow_up"] = CapabilityCheck("ok")

        checks["multiple_tool_calls"] = await self._multiple_calls(provider)
        checks["sample_end_to_end"] = CapabilityCheck("ok")

        return self._report(
            "ok",
            checks,
            None,
            checked_at,
            model=response.model,
        )

    async def _follow_up(
        self,
        provider: LlmProvider,
        messages: list[dict[str, Any]],
        response: LlmResponse,
        checks: dict[str, CapabilityCheck],
    ) -> bool:
        call = response.tool_calls[0]
        call_id = call.id or "call_probe_0"
        follow_up_messages = [
            *messages,
            {
                "role": "assistant",
                "content": response.content,
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments, ensure_ascii=False),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps({"probe": _PROBE_VALUE}),
            },
            {
                "role": "user",
                "content": "Reply with a single short sentence acknowledging the tool result.",
            },
        ]
        try:
            follow_up = await provider.complete(follow_up_messages)
        except LlmError as exc:
            checks["tool_result_follow_up"] = CapabilityCheck("unknown", exc.message)
            return False
        except Exception:
            checks["tool_result_follow_up"] = CapabilityCheck(
                "unknown", "The follow-up probe failed unexpectedly."
            )
            return False
        if not (follow_up.content and follow_up.content.strip()):
            checks["tool_result_follow_up"] = CapabilityCheck(
                "failed", "The endpoint returned no follow-up content."
            )
            return False
        return True

    async def _multiple_calls(self, provider: LlmProvider) -> CapabilityCheck:
        try:
            tools = self._tools.openai_probe_tools(("cf_probe_echo", "cf_probe_note"))
            response = await provider.complete(
                [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": (
                            "Call both cf_probe_echo with "
                            f'probe="{_PROBE_VALUE}" and cf_probe_note with '
                            f'note="{_PROBE_NOTE}". Call both tools.'
                        ),
                    },
                ],
                tools=tools,
                tool_choice="auto",
            )
        except LlmError as exc:
            return CapabilityCheck("unknown", exc.message)
        except Exception:
            return CapabilityCheck("unknown", "The parallel-call probe failed unexpectedly.")
        names = {call.name for call in response.tool_calls}
        if {"cf_probe_echo", "cf_probe_note"} <= names:
            return CapabilityCheck("ok")
        if response.tool_calls:
            return CapabilityCheck(
                "unknown", "The endpoint returned only one tool call in this probe."
            )
        return CapabilityCheck("unknown", "No parallel tool calls were observed.")

    def _report(
        self,
        status: str,
        checks: dict[str, CapabilityCheck],
        reason: str | None,
        checked_at: str,
        *,
        reachability: CapabilityCheck | None = None,
        model: str | None = None,
    ) -> CapabilityReport:
        if reachability is not None:
            checks["reachability"] = reachability
        return CapabilityReport(
            status=status,
            checks=dict(checks),
            reason=reason,
            model=model or self._settings.llm_model or None,
            checked_at=checked_at,
        )
