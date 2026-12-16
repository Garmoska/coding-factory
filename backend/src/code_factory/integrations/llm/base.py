"""Provider-neutral LLM types and credential-free failures."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class LlmError(Exception):
    code = "llm_error"
    status_code = 502

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class LlmNotConfigured(LlmError):
    code = "llm_not_configured"
    status_code = 503


class LlmAuthenticationError(LlmError):
    code = "llm_authentication_failed"
    status_code = 401


class LlmRateLimitError(LlmError):
    code = "llm_rate_limited"
    status_code = 429


class LlmTimeoutError(LlmError):
    code = "llm_timeout"
    status_code = 504


class LlmTransportError(LlmError):
    code = "llm_transport_error"
    status_code = 502


class LlmUpstreamError(LlmError):
    code = "llm_upstream_error"
    status_code = 502


class LlmOutputTruncated(LlmError):
    code = "llm_output_truncated"
    status_code = 502


class LlmProtocolError(LlmError):
    code = "llm_protocol_error"
    status_code = 502


@dataclass(frozen=True)
class LlmMessage:
    role: str
    content: str

    def to_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class LlmToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LlmResponse:
    content: str | None
    tool_calls: list[LlmToolCall] = field(default_factory=list)
    model: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Readiness:
    status: str
    reason: str | None = None


class LlmProvider(Protocol):
    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LlmResponse:
        """Return one chat completion."""

    async def check_readiness(self) -> Readiness:
        """Return an accurate, credential-free readiness signal."""
