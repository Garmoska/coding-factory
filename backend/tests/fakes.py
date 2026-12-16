"""Test doubles for MCP clients, execution infrastructure, and providers."""

from __future__ import annotations

import copy
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from code_factory.configuration.service import ConfigurationService
from code_factory.execution.cancellation import CancellationController
from code_factory.execution.history import JsonExecutionHistory
from code_factory.execution.models import (
    ExecutionOwner,
    ExecutionRecord,
    ExecutionStatus,
    RepositoryRef,
    utc_now,
)
from code_factory.execution.service import ExecutionManager, JiraIssueDetails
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
from code_factory.planner.service import PlannerContext
from code_factory.planner.store import PlanRecord
from code_factory.project_profile.service import InitService
from code_factory.project_profile.store import JsonInitStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.workflow.contracts import safe_findings
from code_factory.workflow.service import (
    WorkflowContext,
    WorkflowResult,
    WorkflowStage,
)
from code_factory.workflow.store import WorkflowRecord, WorkflowStageRecord
from code_factory.workspace.branches import BranchConvention, BranchPlan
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
        remote_default: str = "main",
        remote_heads: tuple[str, ...] = ("main",),
        push_error: GitError | None = None,
        tracked_paths: set[str] | None = None,
        status_output: str = "",
        staged: tuple[str, ...] = ("file.txt",),
        staged_diff_text: str = "+safe change\n",
        commit_sha: str = "c" * 40,
        push_errors: list[GitError] | None = None,
        remote_sha: str | None = None,
        ancestor: bool = False,
    ) -> None:
        self.sha = sha
        self.error = error
        self.on_clone = on_clone
        self.remote_default = remote_default
        self.remote_heads = tuple(remote_heads)
        self.push_error = push_error
        self.tracked_paths = set(tracked_paths or ())
        self.status_output = status_output
        self.staged = tuple(staged)
        self.staged_diff_text = staged_diff_text
        self.commit_sha = commit_sha
        self.push_errors = list(push_errors or ())
        self.remote_sha = remote_sha
        self.ancestor = ancestor
        self.clones: list[SimpleNamespace] = []
        self.tokens: list[str] = []
        self.last_env: dict[str, str] = {}
        self.current_branch_name = remote_default
        self.pushes: list[str] = []
        self.publish_pushes: list[str] = []
        self.commits: list[str] = []
        self.staged_calls = 0
        self.fetches: list[str] = []
        self.checkouts: list[str] = []

    def auth_env(self, token: str) -> dict[str, str]:
        self.tokens.append(token)
        return auth_env(token)

    def ls_remote(
        self,
        clone_url: str,
        *,
        env_overrides: dict[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> str:
        lines = [
            f"ref: refs/heads/{self.remote_default}\tHEAD",
            f"{'0' * 40}\tHEAD",
        ]
        lines.extend(f"{'0' * 40}\trefs/heads/{head}" for head in self.remote_heads)
        return "\n".join(lines) + "\n"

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
        self.current_branch_name = branch
        if self.on_clone is not None:
            self.on_clone(cancellation)
        if self.error is not None:
            raise self.error
        destination.mkdir(parents=True, exist_ok=True)
        (destination / ".git").mkdir(exist_ok=True)

    def current_branch(self, destination: Path) -> str:
        return self.current_branch_name

    def push_create_branch(
        self,
        *,
        destination: Path,
        branch: str,
        env_overrides: dict[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> None:
        self.pushes.append(branch)
        if self.push_error is not None:
            raise self.push_error
        self.remote_heads = tuple(sorted(set(self.remote_heads) | {branch}))

    def fetch_branch(
        self,
        *,
        destination: Path,
        branch: str,
        env_overrides: dict[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> None:
        self.fetches.append(branch)

    def checkout_tracking_branch(
        self,
        *,
        destination: Path,
        branch: str,
        env_overrides: dict[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> None:
        self.checkouts.append(branch)
        self.current_branch_name = branch

    def head_sha(self, destination: Path) -> str:
        return self.sha

    def is_tracked(self, destination: Path, relative_path: str) -> bool:
        return relative_path in self.tracked_paths

    def workspace_status(self, destination: Path) -> str:
        return self.status_output

    def stage_all(self, destination: Path) -> None:
        self.staged_calls += 1

    def staged_paths(self, destination: Path) -> list[str]:
        return list(self.staged)

    def unstage_paths(self, destination: Path, paths: list[str]) -> None:
        removed = set(paths)
        self.staged = tuple(path for path in self.staged if path not in removed)

    def staged_diff(self, destination: Path) -> str:
        return self.staged_diff_text

    def commit(
        self,
        destination: Path,
        *,
        message: str,
        author_name: str,
        author_email: str,
    ) -> str:
        self.commits.append(message)
        self.sha = self.commit_sha
        return self.sha

    def push_branch(
        self,
        *,
        destination: Path,
        branch: str,
        env_overrides: dict[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> None:
        self.publish_pushes.append(branch)
        if self.push_errors:
            raise self.push_errors.pop(0)
        self.remote_heads = tuple(sorted(set(self.remote_heads) | {branch}))
        self.remote_sha = self.sha

    def remote_branch_sha(
        self,
        clone_url: str,
        branch: str,
        *,
        env_overrides: dict[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> str | None:
        return self.remote_sha

    def is_ancestor(self, destination: Path, ancestor: str, descendant: str) -> bool:
        return self.ancestor


class FakeBranchSelector:
    """Return a fixed or caller-derived branch plan."""

    def __init__(
        self,
        *,
        default_branch: str = "main",
        task_branch: str | None = None,
        task_exists: bool = True,
        error: Exception | None = None,
        convention: BranchConvention | None = None,
    ) -> None:
        self.default_branch = default_branch
        self.task_branch = task_branch
        self.task_exists = task_exists
        self.error = error
        self.convention = convention or BranchConvention("feature/", "key-first", True, "default")
        self.calls: list[SimpleNamespace] = []

    def resolve(
        self,
        *,
        clone_url: str,
        token: str | None,
        issue_key: str,
        summary: str | None,
        explicit_branch: str | None = None,
        cancellation: CancellationController | None = None,
    ) -> BranchPlan:
        self.calls.append(
            SimpleNamespace(
                clone_url=clone_url,
                token=token,
                issue_key=issue_key,
                summary=summary,
                explicit_branch=explicit_branch,
            )
        )
        if self.error is not None:
            raise self.error
        task = explicit_branch or self.task_branch or f"feature/{issue_key}"
        return BranchPlan(
            default_branch=self.default_branch,
            task_branch=task,
            task_exists=self.task_exists,
            convention=self.convention,
            matched_existing=self.task_exists,
        )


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


class FakeJiraAdapter:
    """Async Jira double for publication tests; records operations."""

    def __init__(
        self,
        *,
        transitions: list | None = None,
        comment_error: Exception | list[Exception] | None = None,
        list_error: Exception | list[Exception] | None = None,
        transition_error: Exception | list[Exception] | None = None,
        comment_tool: str = "add_comment_to_issue",
        transition_tool: str = "transition_issue",
    ) -> None:
        self.transitions = list(transitions or [])
        self.comment_errors = _error_sequence(comment_error)
        self.list_errors = _error_sequence(list_error)
        self.transition_errors = _error_sequence(transition_error)
        self.comment_tool = comment_tool
        self.transition_tool = transition_tool
        self.comments: list[tuple[str, str, str]] = []
        self.list_calls: list[tuple[str, str]] = []
        self.transition_calls: list[tuple[str, str, str | None, str | None]] = []

    async def add_comment(self, user_key: str, raw_key: str, raw_comment: str):
        self.comments.append((user_key, raw_key, raw_comment))
        _raise_next(self.comment_errors)
        return SimpleNamespace(tool_name=self.comment_tool, raw_text="added")

    async def list_transitions(self, user_key: str, raw_key: str):
        self.list_calls.append((user_key, raw_key))
        _raise_next(self.list_errors)
        return list(self.transitions)

    async def transition_issue(
        self,
        user_key: str,
        raw_key: str,
        *,
        transition_id: str | None = None,
        transition_name: str | None = None,
    ):
        self.transition_calls.append((user_key, raw_key, transition_id, transition_name))
        _raise_next(self.transition_errors)
        return SimpleNamespace(tool_name=self.transition_tool, raw_text="moved")


def _error_sequence(value):
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    return [value]


def _raise_next(errors: list) -> None:
    if errors:
        raise errors.pop(0)


class FakePlannerService:
    """Return a valid plan record without calling an LLM."""

    def __init__(
        self,
        *,
        plan: dict[str, Any] | None = None,
        error: Exception | None = None,
        revision_error: Exception | None = None,
    ) -> None:
        self.plan = plan
        self.error = error
        self.revision_error = revision_error
        self.records: dict[tuple[str, str], PlanRecord] = {}
        self.create_calls: list[PlannerContext] = []
        self.revision_calls: list[SimpleNamespace] = []

    async def create_plan(self, context: PlannerContext) -> PlanRecord:
        self.create_calls.append(context)
        if self.error is not None:
            raise self.error
        now = utc_now()
        record = PlanRecord(
            plan_id=str(uuid.uuid4()),
            execution_id=context.execution_id,
            owner_key=context.owner_key,
            revision=1,
            plan=copy.deepcopy(self.plan or self._build_plan(context)),
            status="valid",
            created_at=now,
            updated_at=now,
            change_note="Initial plan.",
            attempts=1,
            model="fake-planner",
            usage={"total_tokens": 1},
        )
        self.records[(context.owner_key, context.execution_id)] = record
        return record

    async def request_revision(
        self,
        context: PlannerContext,
        *,
        current: PlanRecord,
        requester_agent_id: str,
        reason: str,
    ) -> PlanRecord:
        self.revision_calls.append(
            SimpleNamespace(
                context=context,
                current=current,
                requester_agent_id=requester_agent_id,
                reason=reason,
            )
        )
        if self.revision_error is not None:
            raise self.revision_error
        now = utc_now()
        revised = PlanRecord(
            plan_id=current.plan_id,
            execution_id=current.execution_id,
            owner_key=current.owner_key,
            revision=current.revision + 1,
            plan=copy.deepcopy(self.plan or current.plan),
            status="valid",
            created_at=current.created_at,
            updated_at=now,
            change_note=f"Revision requested by {requester_agent_id}: {reason}",
            attempts=1,
            model="fake-planner",
            usage={},
        )
        self.records[(current.owner_key, current.execution_id)] = revised
        return revised

    def get(self, *, user_key: str, execution_id: str) -> PlanRecord | None:
        return self.records.get((user_key, execution_id))

    @staticmethod
    def _build_plan(context: PlannerContext) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "task": context.task,
            "agents": [
                {
                    "agent_id": "ANALYST_AGENT",
                    "order": 1,
                    "depends_on": [],
                    "tools": [],
                    "inputs": [{"name": "profile", "source": "runtime:code_factory_profile"}],
                    "outputs": [{"name": "specification", "kind": "markdown"}],
                    "allowed_handoffs": [],
                    "quality_gates": [
                        {
                            "id": "spec_complete",
                            "description": "The specification is complete.",
                            "blocking": True,
                        }
                    ],
                    "retry_policy": {
                        "max_attempts": 5,
                        "delays_seconds": [2, 4, 8, 16],
                    },
                }
            ],
            "stop_conditions": ["requirements_contradictory"],
            "notes": "Fake plan.",
        }


class FakeAgentWorkflow:
    """Return a configured workflow result without invoking agents."""

    def __init__(
        self,
        *,
        status: str = "completed",
        error: dict[str, Any] | None = None,
        stages: list[WorkflowStage] | None = None,
        blocking_findings: list[dict[str, Any]] | None = None,
        review_rounds: int = 1,
        plan_revision: int = 1,
        run_error: Exception | None = None,
        records: dict[tuple[str, str], WorkflowRecord] | None = None,
        store_record: bool = False,
    ) -> None:
        self.status = status
        self.error = error
        self.plan_revision = plan_revision
        self.store_record = store_record
        self.stages = stages or [
            WorkflowStage(
                agent_id="ANALYST_AGENT",
                order=1,
                run_id="a" * 32,
                status="completed",
                summary="Analysis complete.",
                report_markdown="## Analysis\nComplete.",
                structured_result={"role": "analyst"},
            )
        ]
        self.blocking_findings = safe_findings(blocking_findings or [])
        self.review_rounds = review_rounds
        self.run_error = run_error
        self.records = records or {}
        self.calls: list[SimpleNamespace] = []

    async def run(
        self,
        context: WorkflowContext,
        *,
        plan: PlanRecord,
        request_revision=None,
    ) -> WorkflowResult:
        self.calls.append(
            SimpleNamespace(
                context=context,
                plan=plan,
                request_revision=request_revision,
            )
        )
        if self.run_error is not None:
            raise self.run_error
        if self.store_record:
            self.records[(context.owner_key, context.execution_id)] = make_workflow_record(
                execution_id=context.execution_id,
                owner=context.owner_key,
                status=self.status,
            )
        return WorkflowResult(
            status=self.status,
            workflow_id="fake-workflow",
            stages=tuple(self.stages),
            review_rounds=self.review_rounds,
            plan=dict(plan.plan),
            plan_revision=self.plan_revision or plan.revision,
            blocking_findings=tuple(self.blocking_findings),
            error=self.error,
        )

    def get(self, *, user_key: str, execution_id: str) -> WorkflowRecord | None:
        return self.records.get((user_key, execution_id))


def make_workflow_record(
    *,
    execution_id: str,
    owner: str = "alice",
    status: str = "completed",
    plan_id: str = "plan-1",
    stages: list[WorkflowStageRecord] | None = None,
) -> WorkflowRecord:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return WorkflowRecord(
        workflow_id="fake-workflow",
        execution_id=execution_id,
        owner_key=owner,
        plan_id=plan_id,
        plan_revision=1,
        status=status,
        started_at=now,
        finished_at=now,
        review_rounds=1,
        stages=stages
        or [
            WorkflowStageRecord(
                agent_id="ANALYST_AGENT",
                order=1,
                run_id="a" * 32,
                status="completed",
                summary="Analysis complete.",
                report_markdown="## Analysis\nComplete.",
                structured_result={"role": "analyst"},
            )
        ],
    )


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
    branch_selector: FakeBranchSelector
    init_service: InitService
    planner: FakePlannerService
    agent_workflow: FakeAgentWorkflow | None
    publication: Any = None


class FakeJiraIssueStatus:
    """Callable Jira status provider for launch-gate tests."""

    def __init__(
        self,
        status: str | None = "In Progress",
        error: Exception | None = None,
    ) -> None:
        self.status = status
        self.error = error
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, user_key: str, issue_key: str) -> str | None:
        self.calls.append((user_key, issue_key))
        if self.error is not None:
            raise self.error
        return self.status


class FakeJiraIssueDetails:
    """Callable Jira ticket provider for launch-gate tests."""

    def __init__(
        self,
        summary: str | None = "Implement addition",
        description: str | None = "## Description\nAdd + and = with operand state.",
        issue_type: str | None = "Task",
        priority: str | None = "Medium",
        status: str | None = "In Progress",
        error: Exception | None = None,
    ) -> None:
        self.summary = summary
        self.description = description
        self.issue_type = issue_type
        self.priority = priority
        self.status = status
        self.error = error
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, user_key: str, issue_key: str) -> JiraIssueDetails:
        self.calls.append((user_key, issue_key))
        if self.error is not None:
            raise self.error
        return JiraIssueDetails(
            summary=self.summary,
            description=self.description,
            issue_type=self.issue_type,
            priority=self.priority,
            status=self.status,
        )


def build_execution_harness(
    tmp_path: Path,
    *,
    git: FakeGitRunner | None = None,
    clock: FakeClock | None = None,
    retention_days: int = 14,
    branch_selector: FakeBranchSelector | None = None,
    init_service: InitService | None = None,
    planner_service: FakePlannerService | None = None,
    agent_workflow: FakeAgentWorkflow | None = None,
    configuration: ConfigurationService | None = None,
    configuration_failure_notifier: Callable | None = None,
    publication: Any = None,
    clone_base_url: str = "https://github.com",
    jira_issue_status: FakeJiraIssueStatus | None = None,
    jira_issue_details: FakeJiraIssueDetails | None = None,
    blocked_jira_statuses: frozenset[str] = frozenset({"In Review", "Done"}),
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
    selector = branch_selector or FakeBranchSelector()
    init = init_service or InitService(JsonInitStore(storage), now=test_clock)
    planner = planner_service or FakePlannerService()
    worker = WorkerGuard(
        WorkerLock(tmp_path / "storage" / "locks" / "worker.lock"),
        WorkerClaimStore(storage),
    )
    manager = ExecutionManager(
        store=store,
        history=history,
        workspace=workspace,
        worker=worker,
        branch_selector=selector,  # type: ignore[arg-type]
        init_service=init,
        planner_service=planner,  # type: ignore[arg-type]
        clone_base_url=clone_base_url,
        agent_workflow=agent_workflow,  # type: ignore[arg-type]
        configuration=configuration,
        configuration_failure_notifier=configuration_failure_notifier,
        publication=publication,
        jira_issue_status=jira_issue_status,
        jira_issue_details=jira_issue_details,
        blocked_jira_statuses=blocked_jira_statuses,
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
        branch_selector=selector,
        init_service=init,
        planner=planner,
        agent_workflow=agent_workflow,
        publication=publication,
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
    summary: str | None = None,
    token: str = "fake-github-token",
) -> ExecutionRecord:
    return harness.manager.launch(
        owner=UserIdentity(user_key=owner),
        jira_issue_key=issue,
        repository_owner=repo_owner,
        repository_name=repo_name,
        source_branch=branch,
        jira_issue_summary=summary,
        github_token=token,
    )


async def launch_execution_with_planning(
    harness: ExecutionHarness,
    *,
    owner: str = "alice",
    issue: str = "ABC-1",
    repo_owner: str = "org",
    repo_name: str = "repo",
    branch: str | None = None,
    summary: str | None = None,
    token: str = "fake-github-token",
) -> ExecutionRecord:
    return await harness.manager.launch_with_planning(
        owner=UserIdentity(user_key=owner),
        jira_issue_key=issue,
        repository_owner=repo_owner,
        repository_name=repo_name,
        source_branch=branch,
        jira_issue_summary=summary,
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
        self.refresh_calls = 0

    @property
    def available(self) -> bool:
        return self.state.available

    async def refresh(self) -> LlmReadinessState:
        self.refresh_calls += 1
        return self.state
