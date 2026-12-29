"""Structured MCP tool result models."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class McpErrorDetail(BaseModel):
    """Credential-free error description."""

    code: str
    message: str
    details: dict[str, Any] | None = None


class McpBranchInfo(BaseModel):
    name: str | None = None
    base_branch: str | None = None
    default_branch: str | None = None
    created: bool = False


class McpCommitInfo(BaseModel):
    sha: str | None = None
    remote_sha: str | None = None
    branch: str | None = None
    published: bool = False


class McpPullRequestInfo(BaseModel):
    """PR references are never produced in the MVP (no PR creation)."""

    url: str | None = None
    number: int | None = None


class McpExecutionResult(BaseModel):
    """Structured result returned by ``create_from_ticket``.

    ``status`` is the Execution state when an Execution exists
    (Running/Completed/Failed/Cancelled/Interrupted), or ``Rejected`` /
    ``TimedOut`` when the request did not produce a live Execution.
    """

    ok: bool
    execution_id: str | None = None
    ticket: str
    repository: str
    status: str
    phase: str | None = None
    summary: str
    branch: McpBranchInfo | None = None
    commit: McpCommitInfo | None = None
    pull_request: McpPullRequestInfo | None = None
    jira: dict[str, Any] | None = None
    error: McpErrorDetail | None = None
    idempotent_replay: bool = False
    progress_messages: list[str] = Field(default_factory=list)
