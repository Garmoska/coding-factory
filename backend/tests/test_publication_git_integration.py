"""Real Git integration: local bare remote, one commit, secret exclusion."""

from __future__ import annotations

import subprocess
from pathlib import Path

from code_factory.publication.git_publisher import GitPublisher
from code_factory.publication.models import GitPublicationStatus
from code_factory.publication.store import JsonPublicationStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.redaction import SecretRedactor
from code_factory.workspace.git import GitCliRunner

BRANCH = "feature/ABC-1"
CANARY = "publication-canary-9f2a"


def git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def make_remote(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "--bare")

    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init")
    git(seed, "config", "user.name", "Test User")
    git(seed, "config", "user.email", "test@example.com")
    (seed / "app.txt").write_text("v1\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-m", "initial")
    git(seed, "branch", "-M", "main")
    git(seed, "checkout", "-b", BRANCH)
    (seed / "feature.txt").write_text("base\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-m", "branch base")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "origin", "main", BRANCH)
    return remote


def workspace(tmp_path: Path, remote: Path) -> tuple[Path, GitCliRunner, str]:
    runner = GitCliRunner("git")
    destination = tmp_path / "workspace"
    runner.clone(clone_url=str(remote), branch=BRANCH, destination=destination)
    return destination, runner, runner.head_sha(destination)


def publisher(tmp_path: Path, runner: GitCliRunner, redactor: SecretRedactor) -> GitPublisher:
    store = JsonPublicationStore(JsonFileStorage(tmp_path / "publications"))
    return GitPublisher(
        runner,
        store,
        redactor=redactor,
        sleep=lambda _seconds: None,
    )


def test_real_commit_and_push_to_a_local_bare_remote(tmp_path: Path) -> None:
    remote = make_remote(tmp_path)
    destination, runner, base = workspace(tmp_path, remote)
    (destination / "app.txt").write_text("v2\n", encoding="utf-8")
    (destination / "CODE_FACTORY.md").write_text("# Profile\n", encoding="utf-8")
    (destination / ".env").write_text("SECRET=value\n", encoding="utf-8")
    git_publisher = publisher(
        tmp_path,
        runner,
        SecretRedactor(["publication-token"]),
    )

    record = git_publisher.publish(
        execution_id="11111111-1111-1111-1111-111111111111",
        owner_key="alice",
        workspace_path=destination,
        clone_url=str(remote),
        branch=BRANCH,
        base_commit_sha=base,
        commit_message="ABC-1: Update app",
        token=None,
    )

    assert record.status is GitPublicationStatus.PUBLISHED
    assert record.commit_sha
    assert git(remote, "rev-parse", f"refs/heads/{BRANCH}").strip() == record.commit_sha
    assert ".env" in record.excluded_paths

    verify = tmp_path / "verify"
    runner.clone(clone_url=str(remote), branch=BRANCH, destination=verify)
    assert (verify / "app.txt").read_text(encoding="utf-8") == "v2\n"
    assert (verify / "CODE_FACTORY.md").read_text(encoding="utf-8") == "# Profile\n"
    assert not (verify / ".env").exists()


def test_staged_known_secret_is_refused_before_commit(tmp_path: Path) -> None:
    remote = make_remote(tmp_path)
    destination, runner, base = workspace(tmp_path, remote)
    (destination / "app.txt").write_text(f"token={CANARY}\n", encoding="utf-8")
    git_publisher = publisher(tmp_path, runner, SecretRedactor([CANARY]))

    record = git_publisher.publish(
        execution_id="22222222-2222-2222-2222-222222222222",
        owner_key="alice",
        workspace_path=destination,
        clone_url=str(remote),
        branch=BRANCH,
        base_commit_sha=base,
        commit_message="ABC-1: leak",
        token=None,
    )

    assert record.status is GitPublicationStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "git_publication_secret_detected"
    assert git(destination, "rev-parse", "HEAD").strip() == base
    assert git(remote, "rev-parse", f"refs/heads/{BRANCH}").strip() == base
