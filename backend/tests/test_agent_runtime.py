"""Agent Runtime tests: sequencing, context, retries, tools, and persistence."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from code_factory.agents.definition import AgentDefinition
from code_factory.execution.models import utc_now
from code_factory.integrations.llm.base import (
    LlmAuthenticationError,
    LlmResponse,
    LlmTimeoutError,
    LlmToolCall,
)
from code_factory.runtime.agent_runtime import (
    AgentRunRequest,
    AgentRuntime,
    AgentRuntimeError,
)
from code_factory.runtime.context import (
    ContextArtifact,
    ContextAssembler,
    ContextAssemblyError,
)
from code_factory.runtime.store import JsonAgentRunStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.base import ToolContext, ToolResult, ToolSpec
from code_factory.tools.redaction import SecretRedactor
from code_factory.tools.registry import ToolRegistry
from tests.fakes import FakeLlmProvider


class EchoTool:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.spec = ToolSpec(
            name="echo",
            description="Echo.",
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
                "additionalProperties": False,
            },
        )

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        self.calls.append(dict(arguments))
        return ToolResult(content=arguments["text"])


class ResponseSequence:
    """Return the next response or raise the next exception."""

    def __init__(self, values: list[Any]) -> None:
        self._values = list(values)
        self.calls = 0

    def __call__(self, messages, tools, tool_choice, call_number):
        self.calls += 1
        value = self._values[min(call_number - 1, len(self._values) - 1)]
        if isinstance(value, Exception):
            raise value
        return value


def envelope(agent_id: str, **overrides: Any) -> LlmResponse:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "agent_id": agent_id,
        "status": "completed",
        "summary": "Done.",
        "report_markdown": "## Result\nOK",
        "structured_result": {"ok": True},
        "errors": [],
        "requested_plan_revision": False,
    }
    payload.update(overrides)
    return LlmResponse(content=json.dumps(payload), model="deepseek-chat")


def make_agent(agent_id: str = "TESTER_AGENT", *, tools: tuple[str, ...] = ()) -> AgentDefinition:
    return AgentDefinition(
        agent_id=agent_id,
        description="Test agent.",
        instructions=f"Agent {agent_id} instructions.",
        tools=tools,
        model=None,
        source_path=Path(f"{agent_id}.md"),
    )


def setup_runtime(
    tmp_path: Path,
    handler,
    *,
    tool: Any | None = None,
    tools: list[Any] | None = None,
    tool_timeout_seconds: float = 1.0,
    max_chars: int = 10000,
    sleeps: list[float] | None = None,
    max_tool_rounds: int = 8,
    max_tool_calls: int = 32,
    max_tool_calls_per_round: int = 8,
):
    root = tmp_path / "workspaces"
    repo = root / "alice" / str(uuid.uuid4()) / "repo"
    repo.mkdir(parents=True)
    storage = JsonFileStorage(tmp_path / "storage")
    redactor = SecretRedactor(["super-secret-value"])
    registry = ToolRegistry(
        workspace_root=root,
        timeout_seconds=tool_timeout_seconds,
        max_result_chars=5000,
        redactor=redactor,
    )
    if tool is not None:
        registry.register(tool)
    for extra_tool in tools or []:
        registry.register(extra_tool)
    provider = FakeLlmProvider(handler)
    store = JsonAgentRunStore(storage, redactor=redactor)
    delays = sleeps if sleeps is not None else []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    runtime = AgentRuntime(
        provider=provider,
        tools=registry,
        store=store,
        assembler=ContextAssembler(max_chars=max_chars, redactor=redactor),
        max_tool_rounds=max_tool_rounds,
        max_tool_calls=max_tool_calls,
        max_tool_calls_per_round=max_tool_calls_per_round,
        now=utc_now,
        sleep=fake_sleep,
    )
    return runtime, provider, storage, repo, delays


def request(agent: AgentDefinition, repo: Path, artifacts: list[ContextArtifact] | None = None):
    context = ToolContext(
        execution_id=str(uuid.uuid4()),
        owner_key="alice",
        workspace_path=repo,
        agent_id=agent.agent_id,
    )
    return AgentRunRequest(
        agent=agent,
        context=context,
        artifacts=artifacts or [],
    )


async def test_valid_envelope_is_returned_and_persisted_minimally(tmp_path: Path) -> None:
    runtime, provider, storage, repo, _ = setup_runtime(
        tmp_path, lambda *_: envelope("TESTER_AGENT")
    )

    result = await runtime.run(request(make_agent(), repo, [ContextArtifact("spec", "Build it.")]))

    assert result.envelope.status == "completed"
    assert provider.calls[0].tools is None
    keys = storage.list_keys()
    assert len(keys) == 1
    raw = storage.read_json(keys[0])
    assert raw["status"] == "completed"
    assert raw["attempts"] == 1
    assert raw["envelope"]["agent_id"] == "TESTER_AGENT"
    serialized = json.dumps(raw)
    assert "messages" not in serialized
    assert "tool_calls" not in serialized
    assert "Build it." not in serialized
    assert "Agent TESTER_AGENT instructions." not in serialized


async def test_context_is_explicit_minimal_and_redacted(tmp_path: Path) -> None:
    captured: list[list[dict[str, Any]]] = []

    def handler(messages, tools, tool_choice, call_number):
        captured.append(messages)
        return envelope("TESTER_AGENT")

    runtime, _, _, repo, _ = setup_runtime(tmp_path, handler)
    await runtime.run(
        request(
            make_agent(),
            repo,
            [
                ContextArtifact("spec", "Use super-secret-value carefully."),
                ContextArtifact("profile", "Repository profile."),
            ],
        )
    )

    messages = captured[0]
    assert [message["role"] for message in messages] == ["system", "user"]
    assert "Agent TESTER_AGENT instructions." in messages[0]["content"]
    assert "## ARTIFACT: spec" in messages[1]["content"]
    assert "Repository profile." in messages[1]["content"]
    assert "super-secret-value" not in messages[1]["content"]
    assert "assistant" not in {message["role"] for message in messages}
    assert "tool" not in {message["role"] for message in messages}


async def test_tool_call_is_validated_executed_and_followed_up(tmp_path: Path) -> None:
    echo = EchoTool()
    calls: list[list[dict[str, Any]]] = []

    def handler(messages, tools, tool_choice, call_number):
        calls.append(messages)
        if call_number == 1:
            return LlmResponse(
                content=None,
                tool_calls=[LlmToolCall(id="call-1", name="echo", arguments={"text": "hello"})],
            )
        return envelope("TESTER_AGENT")

    runtime, provider, storage, repo, _ = setup_runtime(tmp_path, handler, tool=echo)
    result = await runtime.run(request(make_agent(tools=("echo",)), repo))

    assert result.envelope.status == "completed"
    assert echo.calls == [{"text": "hello"}]
    assert provider.calls[0].tools is not None
    follow_up = calls[1]
    assert follow_up[-2]["role"] == "assistant"
    assert follow_up[-2]["tool_calls"][0]["function"]["name"] == "echo"
    assert follow_up[-1] == {"role": "tool", "tool_call_id": "call-1", "content": "hello"}
    raw = storage.read_json(storage.list_keys()[0])
    assert "tool_calls" not in json.dumps(raw)


async def test_repeated_calls_are_bounded_and_investigation_is_nudged(tmp_path: Path) -> None:
    echo = EchoTool()
    calls: list[list[dict[str, Any]]] = []

    def handler(messages, tools, tool_choice, call_number):
        calls.append(messages)
        if call_number <= 6:
            return LlmResponse(
                content=None,
                tool_calls=[LlmToolCall(id="call-1", name="echo", arguments={"text": "same"})],
            )
        return envelope("TESTER_AGENT")

    runtime, _provider, _storage, repo, _ = setup_runtime(tmp_path, handler, tool=echo)
    result = await runtime.run(request(make_agent(tools=("echo",)), repo))

    assert result.envelope.status == "completed"
    assert echo.calls == [{"text": "same"}, {"text": "same"}]
    delivered = json.dumps(calls[-1])
    assert "repeated_tool_call" in delivered
    assert "Stop investigating" in delivered


async def test_investigation_is_nudged_at_half_the_tool_call_budget(tmp_path: Path) -> None:
    echo = EchoTool()
    calls: list[list[dict[str, Any]]] = []

    def handler(messages, tools, tool_choice, call_number):
        calls.append(messages)
        if call_number <= 4:
            return LlmResponse(
                content=None,
                tool_calls=[
                    LlmToolCall(
                        id=f"call-{call_number}",
                        name="echo",
                        arguments={"text": f"probe-{call_number}"},
                    )
                ],
            )
        return envelope("TESTER_AGENT")

    # A round budget high enough that the round-based nudge can never fire:
    # the call budget is the binding limit, so the nudge must follow it.
    runtime, _provider, _storage, repo, _ = setup_runtime(
        tmp_path,
        handler,
        tool=echo,
        max_tool_rounds=200,
        max_tool_calls=8,
    )
    result = await runtime.run(request(make_agent(tools=("echo",)), repo))

    assert result.envelope.status == "completed"
    assert len(echo.calls) == 4
    nudges = [
        message["content"]
        for message in calls[4]
        if message.get("role") == "user" and "Stop investigating" in message["content"]
    ]
    assert len(nudges) == 1
    assert "4 of 8 tool calls" in nudges[0]


async def test_disallowed_tool_is_not_executed_and_error_is_fed_back(tmp_path: Path) -> None:
    echo = EchoTool()
    calls: list[list[dict[str, Any]]] = []

    def handler(messages, tools, tool_choice, call_number):
        calls.append(messages)
        if call_number == 1:
            return LlmResponse(
                content=None,
                tool_calls=[LlmToolCall(id="call-1", name="echo", arguments={"text": "x"})],
            )
        return envelope("TESTER_AGENT")

    runtime, _, _, repo, _ = setup_runtime(tmp_path, handler, tool=echo)
    result = await runtime.run(request(make_agent(tools=()), repo))

    assert result.envelope.status == "completed"
    assert echo.calls == []
    assert "tool_not_allowed" in calls[1][-1]["content"]


async def test_invalid_tool_arguments_are_not_executed(tmp_path: Path) -> None:
    echo = EchoTool()
    calls: list[list[dict[str, Any]]] = []

    def handler(messages, tools, tool_choice, call_number):
        calls.append(messages)
        if call_number == 1:
            return LlmResponse(
                content=None,
                tool_calls=[LlmToolCall(id="call-1", name="echo", arguments={"text": 5})],
            )
        return envelope("TESTER_AGENT")

    runtime, _, _, repo, _ = setup_runtime(tmp_path, handler, tool=echo)
    await runtime.run(request(make_agent(tools=("echo",)), repo))

    assert echo.calls == []
    assert "tool_invalid_arguments" in calls[1][-1]["content"]


async def test_malformed_output_retries_with_2_and_4_second_delays(tmp_path: Path) -> None:
    sequence = ResponseSequence(
        [
            LlmResponse(content="not json"),
            LlmResponse(content="still not json"),
            envelope("TESTER_AGENT"),
        ]
    )
    runtime, provider, storage, repo, delays = setup_runtime(tmp_path, sequence)
    result = await runtime.run(request(make_agent(), repo))

    assert result.record.attempts == 3
    assert delays == [2, 4]
    assert len(provider.calls) == 3
    assert storage.read_json(storage.list_keys()[0])["attempts"] == 3


async def test_malformed_output_retry_preserves_tool_results_without_repeating_calls(
    tmp_path: Path,
) -> None:
    echo = EchoTool()
    calls: list[list[dict[str, Any]]] = []

    def handler(messages, tools, tool_choice, call_number):
        calls.append(messages)
        if call_number == 1:
            return LlmResponse(
                content=None,
                tool_calls=[LlmToolCall(id="call-1", name="echo", arguments={"text": "hello"})],
            )
        if call_number in {2, 3}:
            return LlmResponse(content="I finished the work.")
        return envelope("TESTER_AGENT")

    runtime, provider, storage, repo, delays = setup_runtime(tmp_path, handler, tool=echo)
    result = await runtime.run(request(make_agent(tools=("echo",)), repo))

    assert result.envelope.status == "completed"
    assert result.record.attempts == 3
    assert delays == [2, 4]
    assert echo.calls == [{"text": "hello"}]
    retry_messages = calls[3]
    assert any(
        message.get("role") == "tool" and message["content"] == "hello"
        for message in retry_messages
    )
    assert "Your previous response could not be accepted" in retry_messages[-1]["content"]


async def test_malformed_output_exhaustion_does_not_repeat_tool_exploration(
    tmp_path: Path,
) -> None:
    echo = EchoTool()

    def handler(messages, tools, tool_choice, call_number):
        if call_number == 1:
            return LlmResponse(
                content=None,
                tool_calls=[LlmToolCall(id="call-1", name="echo", arguments={"text": "hello"})],
            )
        return LlmResponse(content="not json")

    runtime, provider, _, repo, delays = setup_runtime(tmp_path, handler, tool=echo)
    with pytest.raises(AgentRuntimeError) as caught:
        await runtime.run(request(make_agent(tools=("echo",)), repo))

    assert caught.value.code == "agent_retry_exhausted"
    assert caught.value.attempts == 5
    assert len(provider.calls) == 6
    assert echo.calls == [{"text": "hello"}]
    assert delays == [2, 4, 8, 16]


async def test_envelope_wrapped_in_prose_is_accepted(tmp_path: Path) -> None:
    payload = json.loads(envelope("TESTER_AGENT").content or "{}")
    runtime, provider, _, repo, _ = setup_runtime(
        tmp_path,
        lambda *_: LlmResponse(content=f"Here is the final result:\n{json.dumps(payload)}"),
    )
    result = await runtime.run(request(make_agent(), repo))

    assert result.envelope.status == "completed"
    assert len(provider.calls) == 1


async def test_parallel_tool_calls_are_capped_per_round(tmp_path: Path) -> None:
    echo = EchoTool()
    calls: list[list[dict[str, Any]]] = []

    def handler(messages, tools, tool_choice, call_number):
        calls.append(messages)
        if call_number == 1:
            return LlmResponse(
                content=None,
                tool_calls=[
                    LlmToolCall(id=f"call-{index}", name="echo", arguments={"text": f"x{index}"})
                    for index in range(5)
                ],
            )
        return envelope("TESTER_AGENT")

    runtime, _, _, repo, _ = setup_runtime(tmp_path, handler, tool=echo, max_tool_calls_per_round=2)
    result = await runtime.run(request(make_agent(tools=("echo",)), repo))

    assert result.envelope.status == "completed"
    assert echo.calls == [{"text": "x0"}, {"text": "x1"}]
    delivered = calls[1]
    tool_messages = [message for message in delivered if message.get("role") == "tool"]
    assert len(tool_messages) == 5
    assert "tool_batch_limit_exceeded" in tool_messages[-1]["content"]


async def test_total_tool_call_budget_stops_runaway_exploration(tmp_path: Path) -> None:
    echo = EchoTool()

    def handler(messages, tools, tool_choice, call_number):
        return LlmResponse(
            content=None,
            tool_calls=[
                LlmToolCall(id=f"call-{call_number}", name="echo", arguments={"text": "same"})
            ],
        )

    runtime, provider, _, repo, _ = setup_runtime(tmp_path, handler, tool=echo, max_tool_calls=3)
    with pytest.raises(AgentRuntimeError) as caught:
        await runtime.run(request(make_agent(tools=("echo",)), repo))

    assert caught.value.code == "agent_retry_exhausted"
    assert len(echo.calls) == 2
    assert len(provider.calls) >= 1


async def test_delete_file_cleanup_is_allowed_after_tool_budget_is_exhausted(
    tmp_path: Path,
) -> None:
    echo = EchoTool()
    cleanup = EchoTool()
    cleanup.spec = ToolSpec(
        name="delete_file",
        description="Delete.",
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
    )
    calls: list[list[dict[str, Any]]] = []

    def handler(messages, tools, tool_choice, call_number):
        calls.append(messages)
        if call_number == 1:
            return LlmResponse(
                content=None,
                tool_calls=[LlmToolCall(id="call-1", name="echo", arguments={"text": "work"})],
            )
        if call_number == 2:
            return LlmResponse(
                content=None,
                tool_calls=[
                    LlmToolCall(id="call-2", name="delete_file", arguments={"text": "tmp.py"})
                ],
            )
        return envelope("TESTER_AGENT")

    runtime, _, _, repo, _ = setup_runtime(
        tmp_path,
        handler,
        tools=[echo, cleanup],
        max_tool_calls=1,
    )
    result = await runtime.run(request(make_agent(tools=("echo", "delete_file")), repo))

    assert result.envelope.status == "completed"
    assert echo.calls == [{"text": "work"}]
    assert cleanup.calls == [{"text": "tmp.py"}]


async def test_usage_counters_survive_redaction_while_secrets_do_not(tmp_path: Path) -> None:
    base = envelope("TESTER_AGENT", structured_result={"api_key": "sk-hidden-value"})

    def handler(messages, tools, tool_choice, call_number):
        return LlmResponse(
            content=base.content,
            model="deepseek-flash",
            usage={
                "prompt_tokens": 120,
                "completion_tokens": 30,
                "total_tokens": 150,
                "prompt_cache_hit_tokens": 80,
                "prompt_cache_miss_tokens": 40,
            },
        )

    runtime, _, storage, repo, _ = setup_runtime(tmp_path, handler)
    await runtime.run(request(make_agent(), repo))

    raw = storage.read_json(storage.list_keys()[0])
    assert raw["usage"] == {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "total_tokens": 150,
        "prompt_cache_hit_tokens": 80,
        "prompt_cache_miss_tokens": 40,
    }
    assert raw["envelope"]["structured_result"]["api_key"] == "***REDACTED***"


async def test_retry_exhaustion_persists_failure_and_stops_at_five(tmp_path: Path) -> None:
    runtime, provider, storage, repo, delays = setup_runtime(
        tmp_path, lambda *_: LlmResponse(content="not json")
    )

    with pytest.raises(AgentRuntimeError) as caught:
        await runtime.run(request(make_agent(), repo))

    assert caught.value.code == "agent_retry_exhausted"
    assert caught.value.attempts == 5
    assert delays == [2, 4, 8, 16]
    assert len(provider.calls) == 5
    raw = storage.read_json(storage.list_keys()[0])
    assert raw["status"] == "failed"
    assert raw["attempts"] == 5
    assert raw["error"]["code"] == "agent_output_invalid"


async def test_authentication_error_is_not_retried(tmp_path: Path) -> None:
    runtime, provider, storage, repo, delays = setup_runtime(
        tmp_path, lambda *_: LlmAuthenticationError("bad credentials")
    )

    with pytest.raises(AgentRuntimeError) as caught:
        await runtime.run(request(make_agent(), repo))

    assert caught.value.code == "llm_authentication_failed"
    assert caught.value.attempts == 1
    assert delays == []
    assert len(provider.calls) == 1
    assert storage.read_json(storage.list_keys()[0])["status"] == "failed"


async def test_transient_error_is_retried(tmp_path: Path) -> None:
    sequence = ResponseSequence([LlmTimeoutError("timeout"), envelope("TESTER_AGENT")])
    runtime, provider, _, repo, delays = setup_runtime(tmp_path, sequence)
    result = await runtime.run(request(make_agent(), repo))

    assert result.record.attempts == 2
    assert delays == [2]
    assert len(provider.calls) == 2


async def test_runtime_invokes_one_agent_at_a_time(tmp_path: Path) -> None:
    active = 0
    max_active = 0

    async def handler(messages, tools, tool_choice, call_number):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.02)
        active -= 1
        agent_id = (
            "A_AGENT" if "Agent A_AGENT instructions." in messages[0]["content"] else "B_AGENT"
        )
        return envelope(agent_id)

    runtime, _, _, repo, _ = setup_runtime(tmp_path, handler)
    first = request(make_agent("A_AGENT"), repo)
    second = request(make_agent("B_AGENT"), repo)

    results = await asyncio.gather(runtime.run(first), runtime.run(second))

    assert [result.envelope.agent_id for result in results] == ["A_AGENT", "B_AGENT"]
    assert max_active == 1


async def test_oversized_context_is_rejected_without_a_model_call(tmp_path: Path) -> None:
    runtime, provider, storage, repo, _ = setup_runtime(tmp_path, lambda *_: envelope("X"))
    with pytest.raises(AgentRuntimeError) as caught:
        await runtime.run(
            request(
                make_agent(),
                repo,
                [ContextArtifact("large", "x" * 20000)],
            )
        )

    assert caught.value.code == "context_assembly_failed"
    assert provider.calls == []
    assert storage.read_json(storage.list_keys()[0])["status"] == "failed"


def test_context_assembler_reports_the_exceeded_size() -> None:
    assembler = ContextAssembler(max_chars=100, redactor=SecretRedactor())

    with pytest.raises(ContextAssemblyError) as caught:
        assembler.assemble(make_agent(), [ContextArtifact("large", "x" * 500)])

    assert "exceeding the configured limit of 100" in str(caught.value)


async def test_context_agent_mismatch_is_rejected(tmp_path: Path) -> None:
    runtime, provider, _, repo, _ = setup_runtime(tmp_path, lambda *_: envelope("OTHER"))
    agent = make_agent("TESTER_AGENT")
    bad_context = ToolContext(
        execution_id=str(uuid.uuid4()),
        owner_key="alice",
        workspace_path=repo,
        agent_id="OTHER",
    )
    with pytest.raises(AgentRuntimeError) as caught:
        await runtime.run(AgentRunRequest(agent=agent, context=bad_context, artifacts=[]))

    assert caught.value.code == "agent_context_mismatch"
    assert provider.calls == []


async def test_persisted_results_redact_secrets(tmp_path: Path) -> None:
    def handler(messages, tools, tool_choice, call_number):
        return envelope(
            "TESTER_AGENT",
            structured_result={
                "api_key": "sk-hidden-value",
                "note": "super-secret-value",
            },
            report_markdown="Use super-secret-value.",
        )

    runtime, _, storage, repo, _ = setup_runtime(tmp_path, handler)
    await runtime.run(request(make_agent(), repo))

    raw = storage.read_json(storage.list_keys()[0])
    serialized = json.dumps(raw)
    assert "sk-hidden-value" not in serialized
    assert "super-secret-value" not in serialized
    assert raw["envelope"]["structured_result"]["api_key"] == "***REDACTED***"
