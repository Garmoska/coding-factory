"""OpenAI-compatible LLM provider tests with mocked HTTP."""

from __future__ import annotations

import httpx
import pytest

from code_factory.core.config import Settings
from code_factory.integrations.llm.base import (
    LlmAuthenticationError,
    LlmNotConfigured,
    LlmOutputTruncated,
    LlmProtocolError,
    LlmTimeoutError,
    LlmUpstreamError,
)
from code_factory.integrations.llm.openai_compatible import OpenAICompatibleProvider


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "llm_base_url": "https://api.deepseek.com",
        "llm_model": "deepseek-chat",
        "llm_api_key": "secret-key",
        "llm_max_retries": 1,
    }
    values.update(overrides)
    return Settings(**values)


def provider_with(handler, settings: Settings) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        settings,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


async def test_chat_completion_uses_configured_endpoint_and_key() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [{"message": {"role": "assistant", "content": "hello"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )

    provider = provider_with(handler, make_settings())
    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "hello"
    assert response.model == "deepseek-chat"
    assert response.usage["prompt_tokens"] == 1
    request = requests[0]
    assert str(request.url) == "https://api.deepseek.com/chat/completions"
    assert request.headers["Authorization"] == "Bearer secret-key"
    assert b'"model":"deepseek-chat"' in request.content


async def test_payload_includes_configured_max_tokens() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}}]},
        )

    provider = provider_with(handler, make_settings(llm_max_tokens=1234))
    await provider.complete([{"role": "user", "content": "hi"}])

    assert b'"max_tokens":1234' in requests[0].content


async def test_length_finish_reason_is_reported_as_truncation() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": '{"schema_version": 1, "agent_id"'},
                    }
                ]
            },
        )

    provider = provider_with(handler, make_settings())

    with pytest.raises(LlmOutputTruncated):
        await provider.complete([{"role": "user", "content": "hi"}])


async def test_custom_base_url_and_model() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://127.0.0.1:8000/v1/chat/completions"
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "local"}}]},
        )

    provider = provider_with(
        handler,
        make_settings(
            llm_base_url="http://127.0.0.1:8000/v1",
            llm_model="local-model",
            llm_api_key=None,
        ),
    )
    response = await provider.complete([{"role": "user", "content": "hi"}])
    assert response.content == "local"


async def test_tool_calls_are_parsed() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": "read_file",
                                        "arguments": '{"path": "a.txt"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    provider = provider_with(handler, make_settings())
    response = await provider.complete(
        [{"role": "user", "content": "read"}],
        tools=[{"type": "function", "function": {"name": "read_file"}}],
    )
    assert response.content is None
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].name == "read_file"
    assert response.tool_calls[0].arguments == {"path": "a.txt"}


async def test_invalid_tool_arguments_are_protocol_error() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "function": {"name": "x", "arguments": "{bad"},
                                }
                            ]
                        }
                    }
                ]
            },
        )

    provider = provider_with(handler, make_settings())
    with pytest.raises(LlmProtocolError):
        await provider.complete([{"role": "user", "content": "x"}])


async def test_authentication_error_does_not_leak_key() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": "invalid key", "api_key": "secret-key"},
        )

    provider = provider_with(handler, make_settings())
    with pytest.raises(LlmAuthenticationError) as caught:
        await provider.complete([{"role": "user", "content": "x"}])
    assert "secret-key" not in str(caught.value)


async def test_retry_on_rate_limit_then_success(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"count": 0}

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("code_factory.integrations.llm.openai_compatible.asyncio.sleep", no_sleep)

    async def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    provider = provider_with(handler, make_settings(llm_max_retries=2))
    response = await provider.complete([{"role": "user", "content": "x"}])
    assert response.content == "ok"
    assert calls["count"] == 2


async def test_exhausted_server_errors_are_upstream_error() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    provider = provider_with(handler, make_settings())
    with pytest.raises(LlmUpstreamError):
        await provider.complete([{"role": "user", "content": "x"}])


async def test_timeout_is_reported() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    provider = provider_with(handler, make_settings())
    with pytest.raises(LlmTimeoutError):
        await provider.complete([{"role": "user", "content": "x"}])


async def test_not_configured() -> None:
    provider = provider_with(
        lambda request: None,  # type: ignore[arg-type]
        make_settings(llm_base_url="", llm_model=""),
    )
    with pytest.raises(LlmNotConfigured):
        await provider.complete([{"role": "user", "content": "x"}])
    readiness = await provider.check_readiness()
    assert readiness.status == "not_configured"


async def test_readiness_states() -> None:
    async def ok_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.deepseek.com/models"
        return httpx.Response(200, json={"data": []})

    async def auth_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={})

    async def missing_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={})

    async def network_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    assert (await provider_with(ok_handler, make_settings()).check_readiness()).status == "ok"
    assert (
        await provider_with(auth_handler, make_settings()).check_readiness()
    ).status == "unavailable"
    assert (
        await provider_with(missing_handler, make_settings()).check_readiness()
    ).status == "unknown"
    assert (
        await provider_with(network_handler, make_settings()).check_readiness()
    ).status == "unavailable"
