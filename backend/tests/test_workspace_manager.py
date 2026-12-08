"""Workspace isolation, clone abstraction, and cleanup eligibility tests."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from code_factory.workspace.branches import BranchConvention, BranchPlan
from code_factory.workspace.git import GitError
from code_factory.workspace.manager import WorkspaceProvisionError
from tests.fakes import FakeClock, FakeGitRunner, build_execution_harness


def _existing_plan() -> BranchPlan:
    return BranchPlan(
        default_branch="main",
        task_branch="feature/ABC-1",
        task_exists=True,
        convention=BranchConvention("feature/", "key-first", True, "default"),
        matched_existing=True,
    )


def test_workspace_path_is_isolated_by_owner_and_execution(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    first = str(uuid.uuid4())
    second = str(uuid.uuid4())

    alice = harness.workspace.workspace_path("alice", first)
    bob = harness.workspace.workspace_path("bob", first)
    alice_second = harness.workspace.workspace_path("alice", second)

    assert alice != bob
    assert alice != alice_second
    assert alice.is_relative_to(harness.workspace.root)
    assert alice.parts[-1] == "repo"


def test_invalid_execution_id_is_rejected_by_path(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)

    with pytest.raises(ValueError):
        harness.workspace.workspace_path("alice", "../evil")


def test_provision_records_base_sha_and_ready_metadata(tmp_path: Path) -> None:
    git = FakeGitRunner(sha="c" * 40)
    harness = build_execution_harness(tmp_path, git=git)
    execution_id = str(uuid.uuid4())

    metadata = harness.workspace.provision(
        owner_key="alice",
        execution_id=execution_id,
        clone_url="https://github.com/org/repo.git",
        branch_plan=_existing_plan(),
        token="secret-token",
    )

    assert metadata.state == "ready"
    assert metadata.base_commit_sha == "c" * 40
    assert metadata.task_branch == "feature/ABC-1"
    assert Path(metadata.path).is_dir()
    stored = harness.workspace.get_metadata(execution_id)
    assert stored is not None
    assert stored.to_dict() == metadata.to_dict()
    assert git.tokens == ["secret-token"]


def test_clone_failure_cleans_partial_workspace_and_preserves_diagnostics(
    tmp_path: Path,
) -> None:
    error = GitError(
        "Git command failed.",
        stderr="fatal: https://user:pass@github.com/org/repo.git failed",
    )
    harness = build_execution_harness(tmp_path, git=FakeGitRunner(error=error))
    execution_id = str(uuid.uuid4())

    with pytest.raises(WorkspaceProvisionError) as exc_info:
        harness.workspace.provision(
            owner_key="alice",
            execution_id=execution_id,
            clone_url="https://github.com/org/repo.git",
            branch_plan=_existing_plan(),
        )

    metadata = exc_info.value.metadata
    assert metadata.state == "failed"
    assert metadata.error is not None
    assert metadata.error["code"] == "clone_failed"
    assert "user:pass" not in " ".join(metadata.diagnostics)
    execution_dir = harness.workspace.workspace_path("alice", execution_id).parent
    assert not execution_dir.exists()


def test_cleanup_respects_retention_pending_and_active(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = build_execution_harness(tmp_path, clock=clock)
    old_id = str(uuid.uuid4())
    pending_id = str(uuid.uuid4())
    active_id = str(uuid.uuid4())

    for execution_id in (old_id, pending_id, active_id):
        harness.workspace.provision(
            owner_key="alice",
            execution_id=execution_id,
            clone_url="https://github.com/org/repo.git",
            branch_plan=_existing_plan(),
        )
    harness.workspace.set_pending(pending_id, True)

    clock.advance(days=13)
    assert harness.workspace.cleanup(active_execution_ids={active_id}) == []

    clock.advance(days=1)
    deleted = harness.workspace.cleanup(active_execution_ids={active_id})

    assert deleted == [old_id]
    assert not harness.workspace.workspace_path("alice", old_id).parent.exists()
    assert harness.workspace.workspace_path("alice", pending_id).parent.exists()
    assert harness.workspace.workspace_path("alice", active_id).parent.exists()
    metadata = harness.workspace.get_metadata(old_id)
    assert metadata is not None and metadata.state == "deleted"


def test_corrupt_workspace_metadata_does_not_block_cleanup(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = build_execution_harness(tmp_path, clock=clock)
    corrupt_id = str(uuid.uuid4())
    path = tmp_path / "storage" / "workspaces" / f"{corrupt_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")

    clock.advance(days=30)

    assert harness.workspace.cleanup() == []
    assert path.exists()


def test_metadata_for_unsafe_path_is_never_removed_outside_root(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = build_execution_harness(tmp_path, clock=clock)
    execution_id = str(uuid.uuid4())
    harness.workspace.provision(
        owner_key="alice",
        execution_id=execution_id,
        clone_url="https://github.com/org/repo.git",
        branch_plan=_existing_plan(),
    )
    metadata = harness.workspace.get_metadata(execution_id)
    assert metadata is not None
    metadata.path = str(tmp_path / "outside")
    harness.storage.write_json(f"workspaces/{execution_id}", metadata.to_dict())

    clock.advance(days=30)
    deleted = harness.workspace.cleanup()

    assert deleted == [execution_id]
    assert (tmp_path / "outside").exists() is False
    with pytest.raises(ValueError):
        harness.workspace.workspace_path("alice", "../evil")
