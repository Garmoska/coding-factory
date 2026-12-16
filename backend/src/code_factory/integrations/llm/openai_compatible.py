"""Thin OpenAI-compatible Chat Completions adapter."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from ...core.config import Settings
from .base import (
    LlmAuthenticationError,
    LlmError,
    LlmNotConfigured,
    LlmOutputTruncated,
    LlmProtocolError,
    LlmRateLimitError,
    LlmResponse,
    LlmTimeoutError,
    LlmToolCall,
    LlmTransportError,
    LlmUpstreamError,
    Readiness,
)


class OpenAICompatibleProvider:
    """Call one configured OpenAI-compatible endpoint.

    DeepSeek is the development default. The base URL, chat path, model, auth
    header/scheme, and key are configuration so a self-hosted endpoint works
    without code changes.
    """

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._http = http_client or httpx.AsyncClient(
            timeout=settings.llm_timeout_seconds,
            verify=settings.llm_verify_tls,
        )

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LlmResponse:
        if not self._settings.llm_configured:
            raise LlmNotConfigured("The LLM endpoint/model is not configured.")

        payload: dict[str, Any] = {
            "model": self._settings.llm_model,
            "messages": messages,
            "max_tokens": self._settings.llm_max_tokens,
        }
        if tools is not None:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice

        attempts = max(1, self._settings.llm_max_retries)
        last_error: LlmError | None = None
        for attempt in range(attempts):
            try:
                response = await self._http.post(
                    self._settings.llm_chat_url,
                    json=payload,
                    headers=self._headers(),
                )
            except httpx.TimeoutException as exc:
                last_error = LlmTimeoutError("The configured LLM endpoint timed out.")
                if attempt + 1 < attempts:
                    await asyncio.sleep(min(2**attempt, 8))
                    continue
                raise last_error from exc
            except httpx.TransportError as exc:
                last_error = LlmTransportError("Could not reach the configured LLM endpoint.")
                if attempt + 1 < attempts:
                    await asyncio.sleep(min(2**attempt, 8))
                    continue
                raise last_error from exc

            status = response.status_code
            if status in (401, 403):
                raise LlmAuthenticationError(
                    "The configured LLM endpoint rejected the credentials."
                )
            if status == 429 or status >= 500:
                last_error = (
                    LlmRateLimitError("The configured LLM endpoint is rate limited.")
                    if status == 429
                    else LlmUpstreamError(f"The configured LLM endpoint returned HTTP {status}.")
                )
                if attempt + 1 < attempts:
                    await asyncio.sleep(min(2**attempt, 8))
                    continue
                raise last_error
            if status // 100 != 2:
                raise LlmUpstreamError(f"The configured LLM endpoint returned HTTP {status}.")
            return self._parse_response(response)

        raise last_error or LlmUpstreamError("The LLM request failed.")

    async def check_readiness(self) -> Readiness:
        if not self._settings.llm_configured:
            return Readiness("not_configured", "The LLM endpoint/model is not configured.")
        url = f"{self._settings.llm_base_url.rstrip('/')}/models"
        try:
            response = await self._http.get(
                url,
                headers=self._headers(),
                timeout=self._settings.llm_readiness_timeout_seconds,
            )
        except httpx.TimeoutException:
            return Readiness("unavailable", "The LLM endpoint timed out.")
        except httpx.TransportError:
            return Readiness("unavailable", "The LLM endpoint could not be reached.")
        if response.status_code // 100 == 2:
            return Readiness("ok")
        if response.status_code in (401, 403):
            return Readiness("unavailable", "The LLM endpoint rejected the credentials.")
        if response.status_code in (404, 405):
            return Readiness(
                "unknown",
                "The endpoint does not expose a models listing; capability is unverified.",
            )
        return Readiness("unavailable", f"The LLM endpoint returned HTTP {response.status_code}.")

    # ---- internals -----------------------------------------------------

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        api_key = self._settings.llm_api_key
        if api_key is not None:
            scheme = self._settings.llm_auth_scheme.strip()
            value = api_key.get_secret_value()
            headers[self._settings.llm_auth_header] = f"{scheme} {value}".strip()
        return headers

    def _parse_response(self, response: httpx.Response) -> LlmResponse:
        try:
            body = response.json()
        except ValueError as exc:
            raise LlmProtocolError("The LLM response was not valid JSON.") from exc
        if not isinstance(body, dict):
            raise LlmProtocolError("The LLM response was not a JSON object.")
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LlmProtocolError("The LLM response contained no choices.")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise LlmProtocolError("The LLM response contained no assistant message.")
        if isinstance(first, dict) and first.get("finish_reason") == "length":
            raise LlmOutputTruncated(
                "The LLM response was truncated at the completion limit; raise "
                "CODE_FACTORY_LLM_MAX_TOKENS or make the agent output more concise."
            )

        content = message.get("content")
        tool_calls: list[LlmToolCall] = []
        raw_calls = message.get("tool_calls")
        if isinstance(raw_calls, list):
            for raw in raw_calls:
                if not isinstance(raw, dict):
                    continue
                function = raw.get("function")
                if not isinstance(function, dict):
                    continue
                name = function.get("name")
                if not isinstance(name, str) or not name:
                    continue
                arguments = function.get("arguments")
                if isinstance(arguments, str):
                    try:
                        parsed = json.loads(arguments) if arguments.strip() else {}
                    except json.JSONDecodeError as exc:
                        raise LlmProtocolError(
                            "The LLM returned invalid tool-call arguments."
                        ) from exc
                elif isinstance(arguments, dict):
                    parsed = arguments
                else:
                    parsed = {}
                tool_calls.append(
                    LlmToolCall(
                        id=str(raw.get("id") or ""),
                        name=name,
                        arguments=parsed if isinstance(parsed, dict) else {},
                    )
                )

        usage = body.get("usage")
        return LlmResponse(
            content=content if isinstance(content, str) else None,
            tool_calls=tool_calls,
            model=body.get("model") if isinstance(body.get("model"), str) else None,
            usage=usage if isinstance(usage, dict) else {},
        )
