"""Sequential Agent Runtime: context, tools, retries, and validated output."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..agents.definition import AgentDefinition
from ..execution.cancellation import WaitCancelled, await_cancellable
from ..integrations.llm.base import (
    LlmAuthenticationError,
    LlmError,
    LlmNotConfigured,
    LlmProvider,
    LlmResponse,
)
from ..tools.base import ToolCancelled, ToolContext, ToolError, ToolFatalError
from ..tools.registry import ToolRegistry
from .context import ContextArtifact, ContextAssembler, ContextAssemblyError
from .envelope import AgentOutputEnvelope, AgentOutputError, parse_agent_envelope
from .store import AgentRunRecord, AgentRunStore

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
RETRY_DELAYS_SECONDS = (2, 4, 8, 16)
CLEANUP_TOOL_NAMES = frozenset({"delete_file"})
MAX_CLEANUP_CALLS_AFTER_BUDGET = 4


class AgentRuntimeError(Exception):
    """A safe, structured Runtime failure."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        retryable: bool = False,
        attempts: int = 0,
    ) -> None:
        self.message = message
        self.code = code
        self.retryable = retryable
        self.attempts = attempts
        super().__init__(message)


@dataclass(frozen=True)
class AgentRunRequest:
    agent: AgentDefinition
    context: ToolContext
    artifacts: Sequence[ContextArtifact]
    max_attempts: int = MAX_ATTEMPTS
    retry_delays: tuple[int, ...] = RETRY_DELAYS_SECONDS

    def __post_init__(self) -> None:
        if not 1 <= self.max_attempts <= MAX_ATTEMPTS:
            raise ValueError(f"max_attempts must be between 1 and {MAX_ATTEMPTS}.")
        if len(self.retry_delays) < self.max_attempts - 1:
            raise ValueError("retry_delays does not cover max_attempts.")


@dataclass(frozen=True)
class AgentRunResult:
    record: AgentRunRecord
    envelope: AgentOutputEnvelope


class AgentRuntime:
    """Invoke one agent at a time with explicit context and validated output.

    The Runtime owns tool execution. The model only requests a tool and supplies
    arguments; the Tool Registry validates the allowlist, schema, context, and
    timeout before anything runs.
    """

    def __init__(
        self,
        *,
        provider: LlmProvider,
        tools: ToolRegistry,
        store: AgentRunStore,
        assembler: ContextAssembler,
        max_tool_rounds: int = 8,
        max_tool_calls: int = 48,
        max_tool_calls_per_round: int = 8,
        now: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        run_id_factory: Callable[[], str] | None = None,
    ) -> None:
        if max_tool_rounds <= 0:
            raise ValueError("max_tool_rounds must be positive.")
        if max_tool_calls <= 0:
            raise ValueError("max_tool_calls must be positive.")
        if max_tool_calls_per_round <= 0:
            raise ValueError("max_tool_calls_per_round must be positive.")
        self._provider = provider
        self._tools = tools
        self._store = store
        self._assembler = assembler
        self._max_tool_rounds = max_tool_rounds
        self._max_tool_calls = max_tool_calls
        self._max_tool_calls_per_round = max_tool_calls_per_round
        self._now = now
        self._sleep = sleep
        self._new_run_id = run_id_factory or (lambda: uuid.uuid4().hex)
        self._lock = asyncio.Lock()

    async def run(self, request: AgentRunRequest) -> AgentRunResult:
        async with self._lock:
            return await self._run_locked(request)

    async def run_sequence(self, requests: Sequence[AgentRunRequest]) -> list[AgentRunResult]:
        """Invoke agents strictly one after another, in order."""
        results: list[AgentRunResult] = []
        async with self._lock:
            for request in requests:
                results.append(await self._run_locked(request))
        return results

    # ---- internals ------------------------------------------------------

    async def _run_locked(self, request: AgentRunRequest) -> AgentRunResult:
        agent = request.agent
        context = request.context
        started = self._now()
        attempts = 0
        usage: dict[str, int] = {}
        model: str | None = None
        last_error: dict[str, str] | None = None
        logger.info(
            "agent_run_started",
            extra={
                "context": {
                    "execution_id": context.execution_id,
                    "agent_id": agent.agent_id,
                    "max_attempts": request.max_attempts,
                }
            },
        )

        if context.agent_id.casefold() != agent.agent_id.casefold():
            return self._fail(
                request,
                started,
                attempts,
                {
                    "code": "agent_context_mismatch",
                    "message": "The tool context belongs to a different agent.",
                },
                retryable=False,
            )

        try:
            base_messages = self._assembler.assemble(agent, request.artifacts)
            tool_schemas = self._tools.openai_tools_for(agent.agent_id, agent.tools)
        except ContextAssemblyError as exc:
            return self._fail(
                request,
                started,
                attempts,
                {"code": exc.code, "message": exc.message},
                retryable=False,
            )
        except ToolError as exc:
            return self._fail(
                request,
                started,
                attempts,
                {"code": exc.code, "message": exc.message},
                retryable=False,
            )

        last_error_kind: str | None = None
        messages = list(base_messages)
        tool_rounds = 0
        tool_calls_used = 0
        cleanup_calls_after_budget = 0
        repeated_calls: dict[tuple[str, str], int] = {}
        wrote_files = False
        nudged = False
        try:
            for attempt in range(1, request.max_attempts + 1):
                attempts = attempt
                if attempt > 1 and last_error is not None and last_error_kind == "output":
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Your previous response could not be accepted: "
                                f"{last_error['message']} Return exactly one JSON object "
                                "matching the Runtime contract. Do not repeat completed "
                                "tool calls; use the results already in this conversation. "
                                "Once the tool budget is exhausted, only delete_file cleanup "
                                "calls are allowed before the final JSON."
                            ),
                        }
                    )
                try:
                    while True:
                        if context.is_cancelled:
                            raise AgentRuntimeError(
                                "The Execution was cancelled.",
                                code="cancelled",
                                retryable=False,
                                attempts=attempt,
                            )
                        try:
                            response = await await_cancellable(
                                self._provider.complete(
                                    messages,
                                    tools=tool_schemas or None,
                                    tool_choice="auto" if tool_schemas else None,
                                ),
                                getattr(context, "cancellation", None),
                            )
                        except WaitCancelled as exc:
                            raise AgentRuntimeError(
                                "The Execution was cancelled.",
                                code="cancelled",
                                retryable=False,
                                attempts=attempt,
                            ) from exc
                        self._merge_usage(usage, response)
                        if response.model:
                            model = response.model

                        if response.tool_calls:
                            only_cleanup = all(
                                call.name in CLEANUP_TOOL_NAMES for call in response.tool_calls
                            )
                            cleanup_available = (
                                only_cleanup
                                and cleanup_calls_after_budget < MAX_CLEANUP_CALLS_AFTER_BUDGET
                            )
                            if tool_rounds >= self._max_tool_rounds and not cleanup_available:
                                raise AgentOutputError(
                                    "The agent exceeded the bounded tool-call loop."
                                )
                            if tool_calls_used >= self._max_tool_calls and not cleanup_available:
                                raise AgentOutputError(
                                    "The agent exceeded the bounded tool-call budget."
                                )
                            if tool_rounds < self._max_tool_rounds:
                                tool_rounds += 1
                            calls = self._normalize_tool_calls(response, attempt, tool_rounds)
                            messages.append(self._assistant_message(response, calls))
                            round_calls = 0
                            for call_id, call in calls:
                                if context.is_cancelled:
                                    raise AgentRuntimeError(
                                        "The Execution was cancelled.",
                                        code="cancelled",
                                        retryable=False,
                                        attempts=attempt,
                                    )
                                budget_exhausted = tool_calls_used >= self._max_tool_calls
                                is_cleanup = call.name in CLEANUP_TOOL_NAMES
                                if (
                                    budget_exhausted
                                    and is_cleanup
                                    and cleanup_calls_after_budget < MAX_CLEANUP_CALLS_AFTER_BUDGET
                                ):
                                    cleanup_calls_after_budget += 1
                                elif (
                                    round_calls >= self._max_tool_calls_per_round
                                    or budget_exhausted
                                ):
                                    cleanup_done = (
                                        budget_exhausted
                                        and is_cleanup
                                        and cleanup_calls_after_budget
                                        >= MAX_CLEANUP_CALLS_AFTER_BUDGET
                                    )
                                    messages.append(
                                        {
                                            "role": "tool",
                                            "tool_call_id": call_id,
                                            "content": json.dumps(
                                                {
                                                    "error": (
                                                        "tool_budget_exhausted"
                                                        if budget_exhausted
                                                        else "tool_batch_limit_exceeded"
                                                    ),
                                                    "message": (
                                                        "The tool-call budget and cleanup "
                                                        "allowance are exhausted. Return the "
                                                        "final JSON object now."
                                                        if cleanup_done
                                                        else "The tool-call budget is "
                                                        "exhausted. You may only call "
                                                        "delete_file to clean up files you "
                                                        "created, then return the final JSON "
                                                        "object."
                                                        if budget_exhausted
                                                        else "Only "
                                                        f"{self._max_tool_calls_per_round} "
                                                        "tool calls are allowed per response. "
                                                        "Use the results already returned and "
                                                        "proceed."
                                                    ),
                                                },
                                                sort_keys=True,
                                            ),
                                        }
                                    )
                                    continue
                                else:
                                    round_calls += 1
                                    tool_calls_used += 1
                                signature = (
                                    call.name,
                                    json.dumps(call.arguments, sort_keys=True, ensure_ascii=False),
                                )
                                repeated_calls[signature] = repeated_calls.get(signature, 0) + 1
                                if repeated_calls[signature] > 2:
                                    messages.append(
                                        {
                                            "role": "tool",
                                            "tool_call_id": call_id,
                                            "content": json.dumps(
                                                {
                                                    "error": "repeated_tool_call",
                                                    "message": (
                                                        "You already made this exact call; "
                                                        "its result is above. Do not repeat "
                                                        "it. Proceed with the task or report "
                                                        "a blocker."
                                                    ),
                                                },
                                                sort_keys=True,
                                            ),
                                        }
                                    )
                                    continue
                                try:
                                    result = await self._tools.execute(
                                        agent_id=agent.agent_id,
                                        tool_name=call.name,
                                        arguments=call.arguments,
                                        context=context,
                                        allowed_names=agent.tools,
                                    )
                                    content = result.content
                                    if (
                                        call.name
                                        in {
                                            "write_file",
                                            "write_test_file",
                                            "delete_file",
                                        }
                                        and not result.is_error
                                    ):
                                        wrote_files = True
                                except ToolCancelled as exc:
                                    # A cancelled tool always means the Execution
                                    # was cancelled; keep one cancellation code
                                    # so the workflow records ``cancelled``.
                                    raise AgentRuntimeError(
                                        exc.message,
                                        code="cancelled",
                                        retryable=False,
                                        attempts=attempt,
                                    ) from exc
                                except ToolFatalError as exc:
                                    raise AgentRuntimeError(
                                        exc.message,
                                        code=exc.code,
                                        retryable=False,
                                        attempts=attempt,
                                    ) from exc
                                except ToolError as exc:
                                    content = json.dumps(
                                        {"error": exc.code, "message": exc.message},
                                        sort_keys=True,
                                    )
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": call_id,
                                        "content": content,
                                    }
                                )
                            # The call budget, not the round budget, is the hard
                            # bound in most deployments: when half of the
                            # rounds or half of the calls are spent without a
                            # single file write, the agent is exploring instead
                            # of implementing and gets one explicit nudge.
                            rounds_spent = tool_rounds >= max(4, self._max_tool_rounds // 2)
                            calls_spent = tool_calls_used >= max(4, self._max_tool_calls // 2)
                            if not nudged and not wrote_files and (rounds_spent or calls_spent):
                                nudged = True
                                messages.append(
                                    {
                                        "role": "user",
                                        "content": (
                                            f"You have used {tool_calls_used} of "
                                            f"{self._max_tool_calls} tool calls "
                                            f"({tool_rounds} tool rounds) without writing any "
                                            "file. Stop investigating and make the required "
                                            "edits now, then run the tests once and return "
                                            "the JSON result."
                                        ),
                                    }
                                )
                            continue

                        envelope = parse_agent_envelope(
                            response.content, expected_agent_id=agent.agent_id
                        )
                        record = AgentRunRecord(
                            run_id=self._new_run_id(),
                            execution_id=context.execution_id,
                            owner_key=context.owner_key,
                            agent_id=agent.agent_id,
                            status="completed",
                            started_at=started,
                            finished_at=self._now(),
                            attempts=attempts,
                            envelope=envelope.model_dump(mode="json"),
                            usage=dict(usage),
                            model=model or agent.model,
                        )
                        self._store.save(record)
                        logger.info(
                            "agent_run_finished",
                            extra={
                                "context": {
                                    "execution_id": record.execution_id,
                                    "agent_id": record.agent_id,
                                    "run_id": record.run_id,
                                    "status": "completed",
                                    "attempts": record.attempts,
                                    "model": record.model,
                                    "duration_ms": max(
                                        0,
                                        int(
                                            (record.finished_at - record.started_at).total_seconds()
                                            * 1000
                                        ),
                                    ),
                                }
                            },
                        )
                        return AgentRunResult(record=record, envelope=envelope)

                except AgentRuntimeError as exc:
                    self._persist_failure(
                        request,
                        started,
                        attempts,
                        {"code": exc.code, "message": exc.message},
                        usage,
                        model,
                    )
                    raise
                except AgentOutputError as exc:
                    last_error = {"code": exc.code, "message": exc.message}
                    last_error_kind = "output"
                except LlmNotConfigured as exc:
                    return self._fail(
                        request,
                        started,
                        attempts,
                        {"code": exc.code, "message": exc.message},
                        retryable=False,
                        usage=usage,
                        model=model,
                    )
                except LlmAuthenticationError as exc:
                    return self._fail(
                        request,
                        started,
                        attempts,
                        {"code": exc.code, "message": exc.message},
                        retryable=False,
                        usage=usage,
                        model=model,
                    )
                except LlmError as exc:
                    last_error = {"code": exc.code, "message": exc.message}
                    last_error_kind = "llm"
                except Exception:
                    logger.exception(
                        "agent_runtime_error",
                        extra={
                            "context": {
                                "execution_id": context.execution_id,
                                "agent_id": agent.agent_id,
                            }
                        },
                    )
                    return self._fail(
                        request,
                        started,
                        attempts,
                        {
                            "code": "agent_runtime_error",
                            "message": "The Runtime encountered an unexpected error.",
                        },
                        retryable=False,
                        usage=usage,
                        model=model,
                    )

                if attempt < request.max_attempts:
                    await self._sleep(request.retry_delays[attempt - 1])

        except asyncio.CancelledError:
            self._persist_failure(
                request,
                started,
                attempts,
                {"code": "cancelled", "message": "The Execution was cancelled."},
                usage,
                model,
            )
            raise

        error = last_error or {
            "code": "agent_retry_exhausted",
            "message": "The agent did not produce a valid result.",
        }
        self._persist_failure(request, started, attempts, error, usage, model)
        raise AgentRuntimeError(
            f"Agent {agent.agent_id!r} failed after {attempts} attempts.",
            code="agent_retry_exhausted",
            retryable=False,
            attempts=attempts,
        )

    def _fail(
        self,
        request: AgentRunRequest,
        started: datetime,
        attempts: int,
        error: dict[str, str],
        *,
        retryable: bool,
        usage: dict[str, int] | None = None,
        model: str | None = None,
    ) -> AgentRunResult:
        self._persist_failure(
            request,
            started,
            attempts,
            error,
            usage or {},
            model,
        )
        raise AgentRuntimeError(
            error["message"],
            code=error["code"],
            retryable=retryable,
            attempts=attempts,
        )

    def _persist_failure(
        self,
        request: AgentRunRequest,
        started: datetime,
        attempts: int,
        error: dict[str, str],
        usage: dict[str, int],
        model: str | None,
    ) -> None:
        record = AgentRunRecord(
            run_id=self._new_run_id(),
            execution_id=request.context.execution_id,
            owner_key=request.context.owner_key,
            agent_id=request.agent.agent_id,
            status="failed",
            started_at=started,
            finished_at=self._now(),
            attempts=attempts,
            error={"code": error.get("code"), "message": error.get("message")},
            usage=dict(usage),
            model=model or request.agent.model,
        )
        logger.info(
            "agent_run_finished",
            extra={
                "context": {
                    "execution_id": record.execution_id,
                    "agent_id": record.agent_id,
                    "run_id": record.run_id,
                    "status": "failed",
                    "attempts": record.attempts,
                    "model": record.model,
                    "duration_ms": max(
                        0,
                        int((record.finished_at - record.started_at).total_seconds() * 1000),
                    ),
                    "error_code": error.get("code"),
                }
            },
        )
        try:
            self._store.save(record)
        except Exception:
            logger.exception(
                "agent_result_persist_failed",
                extra={
                    "context": {
                        "execution_id": request.context.execution_id,
                        "agent_id": request.agent.agent_id,
                    }
                },
            )

    @staticmethod
    def _merge_usage(usage: dict[str, int], response: LlmResponse) -> None:
        for key, value in (response.usage or {}).items():
            if isinstance(value, int) and not isinstance(value, bool):
                usage[key] = usage.get(key, 0) + value

    @staticmethod
    def _normalize_tool_calls(
        response: LlmResponse, attempt: int, tool_round: int
    ) -> list[tuple[str, Any]]:
        calls: list[tuple[str, Any]] = []
        seen: set[str] = set()
        for index, call in enumerate(response.tool_calls):
            call_id = call.id or f"call_{attempt}_{tool_round}_{index}"
            if call_id in seen:
                call_id = f"{call_id}_{index}"
            seen.add(call_id)
            calls.append((call_id, call))
        return calls

    @staticmethod
    def _assistant_message(
        response: LlmResponse, calls: Sequence[tuple[str, Any]]
    ) -> dict[str, Any]:
        return {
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
                for call_id, call in calls
            ],
        }
