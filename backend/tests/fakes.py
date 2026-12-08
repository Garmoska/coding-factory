"""Test doubles for MCP clients, execution infrastructure, and providers."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from code_factory.execution.cancellation import CancellationController
from code_factory.execution.history import JsonExecutionHistory
from code_factory.execution.models import (
    ExecutionOwner,
    ExecutionRecord,
    ExecutionStatus,
    RepositoryRef,
)
from code_factory.execution.service import ExecutionManager
from code_factory.execution.store import JsonExecutionStore
from code_factory.execution.worker_lock import WorkerClaimStore, WorkerGuard, WorkerLock
from code_factory.identity.base import UserIdentity
from code_factory.integrations.llm.base import (
    LlmResponse,
    LlmToolCall,
    Readiness,
)
from code_factory.integrations.llm.readiness import LlmReadinessState
from code_factory.integrations.mcp.client import McpTool, McpToolResult
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.workspace.git import GitError, auth_env
from code_factory.workspace.manager import WorkspaceManager


def tool(name: str, description: str, schema: dict[str, Any]) -> McpTool:
    return McpTool(name=name, description=description, input_schema=schema)


def result(
    tool_name: str,
    *,
    structured: Any = None,
    text: str = "",
    is_error: bool = False,
) -> McpToolResult:
    return McpToolResult(
        tool_name=tool_name,
        structured_content=structured,
        text=text,
        is_error=is_error,
    )


class FakeMcpClient:
    def __init__(
        self,
        tools: list[McpTool],
        responses: dict[str, McpToolResult] | None = None,
    ) -> None:
        self.tools = tools
        self.responses = responses or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self) -> list[McpTool]:
        return self.tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> McpToolResult:
        self.calls.append((name, arguments))
        return self.responses.get(
            name,
            result(name, structured={}),
        )


class FakeMcpFactory:
    def __init__(self, client: FakeMcpClient) -> None:
        self.client = client
        self.requests: list[tuple[str, dict[str, str]]] = []

    @asynccontextmanager
    async def __call__(self, url: str, headers: dict[str, str]) -> AsyncIterator[FakeMcpClient]:
        self.requests.append((url, dict(headers)))
        yield self.client


class FakeClock:
    """Deterministic clock for Execution and Workspace tests."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: int) -> None:
        self.now += timedelta(**kwargs)


class FakeGitRunner:
    """Duck-typed ``GitCliRunner`` that never invokes Git."""

    def __init__(
        self,
        *,
        sha: str = "a" * 40,
        error: GitError | None = None,
        on_clone: Callable[[CancellationController | None], None] | None = None,
    ) -> None:
        self.sha = sha
        self.error = error
        self.on_clone = on_clone
        self.clones: list[SimpleNamespace] = []
        self.tokens: list[str] = []
        self.last_env: dict[str, str] = {}

    def auth_env(self, token: str) -> dict[str, str]:
        self.tokens.append(token)
        return auth_env(token)

    def clone(
        self,
        *,
        clone_url: str,
        branch: str,
        destination: Path,
        env_overrides: dict[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> None:
        self.clones.append(
            SimpleNamespace(
                clone_url=clone_url,
                branch=branch,
                destination=Path(destination),
                env=dict(env_overrides or {}),
            )
        )
        self.last_env = dict(env_overrides or {})
        if self.on_clone is not None:
            self.on_clone(cancellation)
        if self.error is not None:
            raise self.error
        destination.mkdir(parents=True, exist_ok=True)
        (destination / ".git").mkdir(exist_ok=True)

    def head_sha(self, destination: Path) -> str:
        return self.sha


class FakeCredentialProvider:
    """Return a fixed token, or raise a configured integration error."""

    def __init__(self, token: str = "fake-github-token", error: Exception | None = None) -> None:
        self.token = token
        self.error = error
        self.calls: list[str] = []

    async def access_token(self, user_key: str) -> str:
        self.calls.append(user_key)
        if self.error is not None:
            raise self.error
        return self.token


@dataclass
class ExecutionHarness:
    storage: JsonFileStorage
    store: JsonExecutionStore
    history: JsonExecutionHistory
    workspace: WorkspaceManager
    worker: WorkerGuard
    manager: ExecutionManager
    git: FakeGitRunner
    clock: FakeClock


def build_execution_harness(
    tmp_path: Path,
    *,
    git: FakeGitRunner | None = None,
    clock: FakeClock | None = None,
    retention_days: int = 14,
) -> ExecutionHarness:
    storage = JsonFileStorage(tmp_path / "storage")
    runner = git or FakeGitRunner()
    test_clock = clock or FakeClock()
    store = JsonExecutionStore(storage)
    history = JsonExecutionHistory(storage)
    workspace = WorkspaceManager(
        storage,
        tmp_path / "workspaces",
        runner,  # type: ignore[arg-type]
        retention_days=retention_days,
        now=test_clock,
    )
    worker = WorkerGuard(
        WorkerLock(tmp_path / "storage" / "locks" / "worker.lock"),
        WorkerClaimStore(storage),
    )
    manager = ExecutionManager(
        store=store,
        history=history,
        workspace=workspace,
        worker=worker,
        clone_base_url="https://github.com",
        now=test_clock,
    )
    return ExecutionHarness(
        storage=storage,
        store=store,
        history=history,
        workspace=workspace,
        worker=worker,
        manager=manager,
        git=runner,
        clock=test_clock,
    )


def make_execution_record(
    *,
    execution_id: str | None = None,
    owner: str = "alice",
    issue: str = "ABC-1",
    status: ExecutionStatus = ExecutionStatus.RUNNING,
    now: datetime | None = None,
) -> ExecutionRecord:
    timestamp = now or datetime(2026, 1, 1, tzinfo=UTC)
    return ExecutionRecord(
        execution_id=execution_id or str(uuid.uuid4()),
        owner=ExecutionOwner(user_key=owner),
        jira_issue_key=issue,
        repository=RepositoryRef(
            owner="org", name="repo", clone_url="https://github.com/org/repo.git"
        ),
        source_branch=f"feature/{issue}",
        status=status,
        phase="workspace_ready" if status is ExecutionStatus.RUNNING else None,
        created_at=timestamp,
        started_at=timestamp,
        finished_at=None if status is ExecutionStatus.RUNNING else timestamp,
        last_used_at=timestamp,
    )


def launch_execution(
    harness: ExecutionHarness,
    *,
    owner: str = "alice",
    issue: str = "ABC-1",
    repo_owner: str = "org",
    repo_name: str = "repo",
    branch: str | None = None,
    token: str = "fake-github-token",
) -> ExecutionRecord:
    return harness.manager.launch(
        owner=UserIdentity(user_key=owner),
        jira_issue_key=issue,
        repository_owner=repo_owner,
        repository_name=repo_name,
        source_branch=branch or f"feature/{issue}",
        github_token=token,
    )


class FakeLlmProvider:
    """LLM provider double driven by a synchronous or async handler.

    The handler receives ``(messages, tools, tool_choice, call_number)`` and
    returns an ``LlmResponse`` or an exception instance.
    """

    def __init__(
        self,
        handler: Callable[..., Any] | None = None,
        *,
        readiness: Readiness | None = None,
    ) -> None:
        self.calls: list[SimpleNamespace] = []
        self.handler = handler
        self.readiness = readiness or Readiness("ok")

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LlmResponse:
        self.calls.append(
            SimpleNamespace(messages=list(messages), tools=tools, tool_choice=tool_choice)
        )
        if self.handler is None:
            raise AssertionError("FakeLlmProvider has no handler.")
        result = self.handler(messages, tools, tool_choice, len(self.calls))
        if hasattr(result, "__await__"):
            result = await result
        if isinstance(result, Exception):
            raise result
        return result

    async def check_readiness(self) -> Readiness:
        return self.readiness


def llm_tool_call(name: str, arguments: dict[str, Any], call_id: str = "call-1") -> LlmToolCall:
    return LlmToolCall(id=call_id, name=name, arguments=arguments)


class FakeReadiness:
    """Minimal readiness service surface used by API routes."""

    def __init__(
        self,
        status: str = "ok",
        reason: str | None = None,
        *,
        checks: dict[str, dict[str, str | None]] | None = None,
        checked_at: str | None = "2026-01-01T00:00:00+00:00",
        model: str | None = "deepseek-chat",
    ) -> None:
        self.state = LlmReadinessState(
            status=status,
            reason=reason,
            checks=checks or {},
            model=model,
            checked_at=checked_at,
        )

    @property
    def available(self) -> bool:
        return self.state.available
