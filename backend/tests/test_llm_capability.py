"""LLM capability probe tests with a fully mocked provider."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from code_factory.core.config import Settings
from code_factory.integrations.llm.base import (
    LlmAuthenticationError,
    LlmResponse,
    Readiness,
)
from code_factory.integrations.llm.capability import LlmCapabilityChecker
from code_factory.tools.probes import probe_tools
from code_factory.tools.registry import ToolRegistry
from tests.fakes import FakeLlmProvider, llm_tool_call

FIXED_NOW = datetime(2026, 1, 1, tzinfo=UTC)


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "app_env": "test",
        "llm_base_url": "https://api.deepseek.com",
        "llm_model": "deepseek-chat",
        "llm_api_key": "secret-llm-key",
        "llm_max_retries": 1,
    }
    values.update(overrides)
    return Settings(**values)


def tools(tmp_path: Path, *, register_probes: bool = True) -> ToolRegistry:
    registry = ToolRegistry(workspace_root=tmp_path / "workspaces")
    if register_probes:
        for probe in probe_tools():
            registry.register(probe, probe=True)
    return registry


def checker(tmp_path: Path, *, register_probes: bool = True) -> LlmCapabilityChecker:
    return LlmCapabilityChecker(
        settings(), tools(tmp_path, register_probes=register_probes), now=lambda: FIXED_NOW
    )


async def test_full_capability_sequence_is_ok_and_credential_free(tmp_path: Path) -> None:
    def handler(messages, registered_tools, tool_choice, call_number):
        if call_number == 1:
            assert registered_tools[0]["function"]["name"] == "cf_probe_echo"
            assert tool_choice == {
                "type": "function",
                "function": {"name": "cf_probe_echo"},
            }
            return LlmResponse(
                content=None,
                model="deepseek-chat",
                tool_calls=[
                    llm_tool_call("cf_probe_echo", {"probe": "code-factory-probe"}, "call-1")
                ],
            )
        if call_number == 2:
            return LlmResponse(content="Tool result received.", model="deepseek-chat")
        return LlmResponse(
            content=None,
            model="deepseek-chat",
            tool_calls=[
                llm_tool_call("cf_probe_echo", {"probe": "code-factory-probe"}, "call-1"),
                llm_tool_call("cf_probe_note", {"note": "code-factory"}, "call-2"),
            ],
        )

    provider = FakeLlmProvider(handler)
    report = await checker(tmp_path).check(provider)

    assert report.status == "ok"
    assert report.checked_at == "2026-01-01T00:00:00+00:00"
    assert report.model == "deepseek-chat"
    assert {name: check.status for name, check in report.checks.items()} == {
        "reachability": "ok",
        "tool_calling": "ok",
        "structured_tool_calls": "ok",
        "json_schema_arguments": "ok",
        "tool_result_follow_up": "ok",
        "multiple_tool_calls": "ok",
        "sample_end_to_end": "ok",
    }
    serialized = json.dumps(report.to_dict())
    assert "secret-llm-key" not in serialized
    assert "repository" not in serialized.lower()


async def test_no_tool_call_marks_native_tool_calling_unavailable(tmp_path: Path) -> None:
    provider = FakeLlmProvider(
        lambda *_: LlmResponse(content="I will answer without tools.", model="deepseek-chat")
    )
    report = await checker(tmp_path).check(provider)

    assert report.status == "unavailable"
    assert report.checks["tool_calling"].status == "failed"
    assert "Tool Calling" in (report.reason or "")


async def test_authentication_failure_is_unavailable_and_sanitized(tmp_path: Path) -> None:
    provider = FakeLlmProvider(lambda *_: LlmAuthenticationError("bad key"))
    report = await checker(tmp_path).check(provider)

    assert report.status == "unavailable"
    assert "secret-llm-key" not in json.dumps(report.to_dict())


async def test_unreachable_endpoint_skips_chat_probe(tmp_path: Path) -> None:
    def handler(*_args):
        raise AssertionError("Chat must not be called when reachability fails.")

    provider = FakeLlmProvider(handler, readiness=Readiness("unavailable", "down"))
    report = await checker(tmp_path).check(provider)

    assert report.status == "unavailable"
    assert report.checks["reachability"].status == "failed"
    assert provider.calls == []


async def test_not_configured_makes_no_call(tmp_path: Path) -> None:
    def handler(*_args):
        raise AssertionError("The provider must not be called.")

    provider = FakeLlmProvider(handler)
    report = await LlmCapabilityChecker(
        settings(llm_base_url="", llm_model=""), tools(tmp_path), now=lambda: FIXED_NOW
    ).check(provider)

    assert report.status == "not_configured"
    assert provider.calls == []


async def test_invalid_json_schema_arguments_are_unavailable(tmp_path: Path) -> None:
    provider = FakeLlmProvider(
        lambda *_: LlmResponse(
            content=None,
            tool_calls=[llm_tool_call("cf_probe_echo", {"probe": 5}, "call-1")],
        )
    )
    report = await checker(tmp_path).check(provider)

    assert report.status == "unavailable"
    assert report.checks["json_schema_arguments"].status == "failed"


async def test_empty_follow_up_is_unknown(tmp_path: Path) -> None:
    def handler(messages, registered_tools, tool_choice, call_number):
        if call_number == 1:
            return LlmResponse(
                content=None,
                tool_calls=[
                    llm_tool_call("cf_probe_echo", {"probe": "code-factory-probe"}, "call-1")
                ],
            )
        return LlmResponse(content="", model="deepseek-chat")

    report = await checker(tmp_path).check(FakeLlmProvider(handler))

    assert report.status == "unknown"
    assert report.checks["tool_result_follow_up"].status == "failed"


async def test_missing_parallel_calls_is_reported_unknown_not_fabricated(
    tmp_path: Path,
) -> None:
    def handler(messages, registered_tools, tool_choice, call_number):
        if call_number == 1:
            return LlmResponse(
                content=None,
                tool_calls=[
                    llm_tool_call("cf_probe_echo", {"probe": "code-factory-probe"}, "call-1")
                ],
            )
        if call_number == 2:
            return LlmResponse(content="Tool result received.", model="deepseek-chat")
        return LlmResponse(
            content=None,
            tool_calls=[llm_tool_call("cf_probe_echo", {"probe": "code-factory-probe"}, "call-1")],
        )

    report = await checker(tmp_path).check(FakeLlmProvider(handler))

    assert report.status == "ok"
    assert report.checks["multiple_tool_calls"].status == "unknown"


async def test_missing_probe_tool_is_unavailable(tmp_path: Path) -> None:
    provider = FakeLlmProvider(lambda *_: LlmResponse(content="unused"))
    report = await LlmCapabilityChecker(
        settings(), tools(tmp_path, register_probes=False), now=lambda: FIXED_NOW
    ).check(provider)

    assert report.status == "unavailable"
    assert "probe tool" in (report.reason or "")
