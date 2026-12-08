"""Phase 5 integration tests with isolated local Git fixtures.

Each test builds a real bare repository under ``tmp_path``; no network, real
remote push, Jira, or LLM call is involved.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from code_factory.execution.history import JsonExecutionHistory
from code_factory.execution.models import ExecutionStatus
from code_factory.execution.service import ExecutionManager, ExecutionServiceError
from code_factory.execution.store import JsonExecutionStore
from code_factory.execution.worker_lock import WorkerClaimStore, WorkerGuard, WorkerLock
from code_factory.identity.base import UserIdentity
from code_factory.project_profile.service import InitService
from code_factory.project_profile.store import InitStatus, JsonInitStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.workspace.branches import BranchSelector
from code_factory.workspace.git import GitCliRunner
from code_factory.workspace.manager import WorkspaceManager
from tests.fakes import FakeClock, FakePlannerService

_TASK_BRANCH = "feature/ABC-123-fix-login"


def _git(*args: str, cwd: Path | None = None) -> str:
    command = ["git"]
    if sys.platform == "win32":
        command += ["-c", "core.longpaths=true"]
    completed = subprocess.run(
        [*command, *args],
        cwd=str(cwd) if cwd else None,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout.strip()


def _profile_text(last_updated: str, *, marker: str) -> str:
    return (
        "# Code Factory Repository Profile\n\n"
        f"Last Updated: {last_updated}\n\n"
        "## Repository\n"
        f"- Marker: {marker}\n\n"
        "## Languages\n- Python: 1 files\n\n"
        "## Structure\n- `src/`: 1 files\n\n"
        "## Build and Test\n- Detected manifests:\n  - None detected.\n\n"
        "## Branch Conventions\n- Detected convention: `feature/<JIRA-KEY>-<slug>`\n\n"
        "## Notes\n- existing profile\n"
    )


def _create_remote(
    tmp_path: Path,
    *,
    default: str = "trunk",
) -> tuple[Path, Path]:
    remotes = tmp_path / "remotes" / "org"
    remotes.mkdir(parents=True)
    bare = remotes / "repo.git"
    _git("init", "--bare", str(bare))
    seed = tmp_path / "seed"
    _git("clone", str(bare), str(seed))
    _git("config", "user.email", "t@example.com", cwd=seed)
    _git("config", "user.name", "Tester", cwd=seed)
    _git("config", "commit.gpgsign", "false", cwd=seed)
    _git("checkout", "-b", default, cwd=seed)
    (seed / "README.md").write_text("# repo\n", encoding="utf-8")
    (seed / "pyproject.toml").write_text("[project]\nname='fixture'\n", encoding="utf-8")
    _git("add", ".", cwd=seed)
    _git("commit", "-m", "initial", cwd=seed)
    _git("push", "origin", default, cwd=seed)
    _git("symbolic-ref", "HEAD", f"refs/heads/{default}", cwd=bare)
    return bare, seed


def _commit_and_push(seed: Path, *, filename: str, content: str, branch: str) -> str:
    (seed / filename).write_text(content, encoding="utf-8")
    _git("add", ".", cwd=seed)
    _git("commit", "-m", f"add {filename}", cwd=seed)
    _git("push", "origin", branch, cwd=seed)
    return _git("rev-parse", "HEAD", cwd=seed)


def _create_branch(seed: Path, name: str, *, filename: str, content: str) -> str:
    _git("checkout", "-B", name, "origin/trunk", cwd=seed)
    return _commit_and_push(seed, filename=filename, content=content, branch=name)


def _build_manager(
    tmp_path: Path,
    *,
    git: GitCliRunner | None = None,
    init_service: InitService | None = None,
) -> tuple[ExecutionManager, InitService, FakeClock]:
    storage = JsonFileStorage(tmp_path / "storage")
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    runner = git or GitCliRunner("git", timeout_seconds=120)
    store = JsonExecutionStore(storage)
    history = JsonExecutionHistory(storage)
    workspace = WorkspaceManager(
        storage,
        tmp_path / "workspaces",
        runner,
        now=clock,
    )
    init = init_service or InitService(JsonInitStore(storage), now=clock)
    worker = WorkerGuard(
        WorkerLock(tmp_path / "storage" / "locks" / "worker.lock"),
        WorkerClaimStore(storage),
    )
    manager = ExecutionManager(
        store=store,
        history=history,
        workspace=workspace,
        worker=worker,
        branch_selector=BranchSelector(runner),
        init_service=init,
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        clone_base_url=str(tmp_path / "remotes").replace("\\", "/"),
        now=clock,
    )
    return manager, init, clock


def _launch(manager: ExecutionManager, *, summary: str = "Fix login"):
    return manager.launch(
        owner=UserIdentity(user_key="alice"),
        jira_issue_key="ABC-123",
        repository_owner="org",
        repository_name="repo",
        jira_issue_summary=summary,
        github_token="fake-token",
    )


def test_new_task_branch_is_created_from_the_discovered_default(tmp_path: Path) -> None:
    bare, _ = _create_remote(tmp_path)
    default_sha = _git("rev-parse", "refs/heads/trunk", cwd=bare)
    manager, init, _ = _build_manager(tmp_path)

    record = _launch(manager)

    assert record.status is ExecutionStatus.RUNNING
    assert record.phase == "ticket_execution_ready"
    assert record.default_branch == "trunk"
    assert record.task_branch == _TASK_BRANCH
    assert record.branch_created is True
    assert record.base_branch == "trunk"
    assert record.base_commit_sha == default_sha
    assert _git("rev-parse", "refs/heads/trunk", cwd=bare) == default_sha
    assert _git("rev-parse", f"refs/heads/{_TASK_BRANCH}", cwd=bare) == default_sha

    workspace = Path(record.workspace_path or "")
    assert _git("symbolic-ref", "--short", "HEAD", cwd=workspace) == _TASK_BRANCH
    assert _git("rev-parse", "HEAD", cwd=workspace) == default_sha

    profile = workspace / "CODE_FACTORY.md"
    assert profile.is_file()
    assert "Last Updated: 2026-01-01" in profile.read_text(encoding="utf-8")
    assert "Default branch: trunk" in profile.read_text(encoding="utf-8")
    # INIT never commits: HEAD is unchanged and the profile is uncommitted.
    assert _git("rev-parse", "HEAD", cwd=workspace) == default_sha
    assert "CODE_FACTORY.md" in _git("status", "--porcelain", cwd=workspace)

    init_record = init.get(user_key="alice", execution_id=record.execution_id)
    assert init_record is not None
    assert init_record.status is InitStatus.COMPLETED
    assert Path(init_record.profile_path or "").parent == workspace.resolve()

    manager.cancel("alice", record.execution_id)


def test_existing_task_branch_is_reused_without_moving_the_default(
    tmp_path: Path,
) -> None:
    bare, seed = _create_remote(tmp_path)
    task_sha = _create_branch(
        seed,
        _TASK_BRANCH,
        filename="existing.txt",
        content="existing branch\n",
    )
    default_sha = _git("rev-parse", "refs/heads/trunk", cwd=bare)
    manager, _, _ = _build_manager(tmp_path)

    record = _launch(manager)

    assert record.task_branch == _TASK_BRANCH
    assert record.branch_created is False
    assert record.base_branch == _TASK_BRANCH
    assert record.base_commit_sha == task_sha
    assert _git("rev-parse", f"refs/heads/{_TASK_BRANCH}", cwd=bare) == task_sha
    assert _git("rev-parse", "refs/heads/trunk", cwd=bare) == default_sha
    workspace = Path(record.workspace_path or "")
    assert _git("symbolic-ref", "--short", "HEAD", cwd=workspace) == _TASK_BRANCH
    assert _git("rev-parse", "HEAD", cwd=workspace) == task_sha
    assert (workspace / "existing.txt").is_file()

    manager.cancel("alice", record.execution_id)


def test_branch_creation_race_reuses_the_branch_created_concurrently(
    tmp_path: Path,
) -> None:
    bare, seed = _create_remote(tmp_path)
    race_sha = _create_branch(
        seed,
        "race-source",
        filename="race.txt",
        content="race\n",
    )
    default_sha = _git("rev-parse", "refs/heads/trunk", cwd=bare)

    class RacingGitRunner(GitCliRunner):
        def push_create_branch(self, *, destination, branch, env_overrides=None, cancellation=None):
            # Simulate another Execution creating the task branch between the
            # selector's query and this push.
            _git("update-ref", f"refs/heads/{branch}", race_sha, cwd=bare)
            return super().push_create_branch(
                destination=destination,
                branch=branch,
                env_overrides=env_overrides,
                cancellation=cancellation,
            )

    manager, _, _ = _build_manager(tmp_path, git=RacingGitRunner("git", timeout_seconds=120))

    record = _launch(manager)

    assert record.task_branch == _TASK_BRANCH
    assert record.branch_created is False
    assert record.base_branch == _TASK_BRANCH
    assert record.base_commit_sha == race_sha
    assert _git("rev-parse", f"refs/heads/{_TASK_BRANCH}", cwd=bare) == race_sha
    assert _git("rev-parse", "refs/heads/trunk", cwd=bare) == default_sha
    workspace = Path(record.workspace_path or "")
    assert _git("symbolic-ref", "--short", "HEAD", cwd=workspace) == _TASK_BRANCH
    assert _git("rev-parse", "HEAD", cwd=workspace) == race_sha

    manager.cancel("alice", record.execution_id)


def test_fresh_profile_is_not_regenerated_by_init(tmp_path: Path) -> None:
    bare, seed = _create_remote(tmp_path)
    existing = _profile_text("2026-01-01", marker="KEEP FRESH")
    (seed / "CODE_FACTORY.md").write_text(existing, encoding="utf-8")
    _git("add", ".", cwd=seed)
    _git("commit", "-m", "add profile", cwd=seed)
    _git("push", "origin", "trunk", cwd=seed)
    base_sha = _git("rev-parse", "HEAD", cwd=seed)
    manager, init, _ = _build_manager(tmp_path)

    record = _launch(manager)

    assert record.init_status == "not_required"
    workspace = Path(record.workspace_path or "")
    assert (workspace / "CODE_FACTORY.md").read_text(encoding="utf-8") == existing
    assert _git("rev-parse", "HEAD", cwd=workspace) == base_sha
    init_record = init.get(user_key="alice", execution_id=record.execution_id)
    assert init_record is not None
    assert init_record.status is InitStatus.NOT_REQUIRED

    manager.cancel("alice", record.execution_id)


def test_stale_profile_is_regenerated_without_a_commit(tmp_path: Path) -> None:
    bare, seed = _create_remote(tmp_path)
    (seed / "CODE_FACTORY.md").write_text(
        _profile_text("2025-01-01", marker="OLD PROFILE"),
        encoding="utf-8",
    )
    _git("add", ".", cwd=seed)
    _git("commit", "-m", "add stale profile", cwd=seed)
    _git("push", "origin", "trunk", cwd=seed)
    base_sha = _git("rev-parse", "HEAD", cwd=seed)
    manager, init, _ = _build_manager(tmp_path)

    record = _launch(manager)

    assert record.init_status == "completed"
    workspace = Path(record.workspace_path or "")
    text = (workspace / "CODE_FACTORY.md").read_text(encoding="utf-8")
    assert "OLD PROFILE" not in text
    assert "Last Updated: 2026-01-01" in text
    assert _git("rev-parse", "HEAD", cwd=workspace) == base_sha
    assert "CODE_FACTORY.md" in _git("status", "--porcelain", cwd=workspace)
    init_record = init.get(user_key="alice", execution_id=record.execution_id)
    assert init_record is not None and init_record.status is InitStatus.COMPLETED

    manager.cancel("alice", record.execution_id)


def test_init_failure_prevents_ticket_execution(tmp_path: Path) -> None:
    _create_remote(tmp_path)
    storage = JsonFileStorage(tmp_path / "storage")
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))

    def exploding_analyzer(*args, **kwargs) -> str:
        raise RuntimeError("INIT exploded")

    failing_init = InitService(
        JsonInitStore(storage),
        now=clock,
        analyzer=exploding_analyzer,
    )
    manager, init, _ = _build_manager(tmp_path, init_service=failing_init)

    with pytest.raises(ExecutionServiceError) as exc_info:
        _launch(manager)

    assert exc_info.value.code == "init_failed"
    assert exc_info.value.status_code == 500
    execution_id = exc_info.value.details["execution_id"]
    record = manager.get_for_user("alice", execution_id)
    assert record.status is ExecutionStatus.FAILED
    assert record.phase == "init"
    assert record.error is not None and record.error["code"] == "init_failed"
    assert record.init_status == "failed"
    assert manager.worker_view("alice") == {"status": "idle"}
    init_record = init.get(user_key="alice", execution_id=execution_id)
    assert init_record is not None and init_record.status is InitStatus.FAILED
    workspace = Path(record.workspace_path or "")
    assert workspace.is_dir()
    assert not (workspace / "CODE_FACTORY.md").exists()
    _, events = manager.history_for_user("alice", execution_id)
    event_types = [event["event_type"] for event in events]
    assert "init_started" in event_types
    assert "init_completed" not in event_types
    assert "status_changed" in event_types
