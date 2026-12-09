"""Git publication: one commit, secret exclusions, retries, reconciliation."""

from __future__ import annotations

from pathlib import Path

from code_factory.publication.git_publisher import (
    PUSH_ATTEMPTS,
    GitPublisher,
    build_commit_message,
    classify_push_error,
    parse_status_paths,
)
from code_factory.publication.models import GitPublicationStatus
from code_factory.publication.store import JsonPublicationStore
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.redaction import SecretRedactor
from code_factory.workspace.git import GitError
from tests.fakes import FakeClock, FakeGitRunner

BRANCH = "feature/ABC-1"
COMMIT = "c" * 40
BASE = "a" * 40


class Recorder:
    def __init__(self) -> None:
        self.delays: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def build(
    tmp_path: Path,
    git: FakeGitRunner,
    *,
    redactor: SecretRedactor | None = None,
) -> tuple[GitPublisher, JsonPublicationStore, Recorder]:
    store = JsonPublicationStore(JsonFileStorage(tmp_path / "storage"))
    clock = FakeClock()
    sleeper = Recorder()
    publisher = GitPublisher(
        git,
        store,
        redactor=redactor or SecretRedactor(),
        sleep=sleeper,
        now=clock,
    )
    return publisher, store, sleeper


def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "ws"
    (path / ".git").mkdir(parents=True, exist_ok=True)
    return path


def publish(publisher: GitPublisher, tmp_path: Path, **overrides):
    values = {
        "execution_id": "11111111-1111-1111-1111-111111111111",
        "owner_key": "alice",
        "workspace_path": workspace(tmp_path),
        "clone_url": "https://github.com/org/repo.git",
        "branch": BRANCH,
        "base_commit_sha": BASE,
        "commit_message": "ABC-1: Fix login",
        "token": "token",
    }
    values.update(overrides)
    return publisher.publish(**values)


def test_publish_creates_one_commit_and_pushes(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M app.py\x00",
        staged=("app.py", "CODE_FACTORY.md"),
    )
    publisher, store, _ = build(tmp_path, git)

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.PUBLISHED
    assert record.commit_sha == COMMIT
    assert record.remote_sha == COMMIT
    assert record.branch == BRANCH
    assert git.commits == ["ABC-1: Fix login"]
    assert git.publish_pushes == [BRANCH]
    assert store.get_git(record.execution_id) is not None


def test_secret_file_is_excluded_and_never_staged(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M .env\x00 M app.py\x00",
        staged=("app.py",),
    )
    publisher, _, _ = build(tmp_path, git)

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.PUBLISHED
    assert record.excluded_paths == [".env"]


def test_staged_secret_path_is_unstaged_before_commit(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M .env\x00 M app.py\x00",
        staged=(".env", "app.py"),
        staged_diff_text="+safe\n",
    )
    publisher, _, _ = build(tmp_path, git)

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.PUBLISHED
    assert record.excluded_paths == [".env"]
    assert ".env" not in git.staged
    assert git.commits == ["ABC-1: Fix login"]
    assert git.publish_pushes == [BRANCH]


def test_known_secret_in_staged_diff_fails_closed(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M app.py\x00",
        staged=("app.py",),
        staged_diff_text="+api_key=canary-value\n",
    )
    publisher, _, _ = build(tmp_path, git, redactor=SecretRedactor(["canary-value"]))

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "git_publication_secret_detected"
    assert git.commits == []
    assert git.publish_pushes == []


def test_empty_change_set_fails(tmp_path: Path) -> None:
    git = FakeGitRunner(sha=BASE, status_output="")
    publisher, _, _ = build(tmp_path, git)

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "git_publication_no_changes"
    assert git.commits == []


def test_transient_push_retries_then_succeeds(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M app.py\x00",
        push_errors=[GitError("Git command failed.", stderr="Connection reset by peer")],
    )
    publisher, _, sleeper = build(tmp_path, git)

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.PUBLISHED
    assert len(record.attempts) == 2
    assert record.attempts[0].outcome == "transient_error"
    assert record.attempts[1].outcome == "succeeded"
    assert sleeper.delays == [2.0]
    assert git.publish_pushes == [BRANCH, BRANCH]


def test_auth_failure_is_not_retried(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M app.py\x00",
        push_errors=[GitError("Git command failed.", stderr="Authentication failed")],
    )
    publisher, _, sleeper = build(tmp_path, git)

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "git_push_auth_failed"
    assert len(git.publish_pushes) == 1
    assert sleeper.delays == []


def test_conflict_is_not_retried(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M app.py\x00",
        push_errors=[GitError("Git command failed.", stderr="! [rejected] non-fast-forward")],
    )
    publisher, _, sleeper = build(tmp_path, git)

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "git_push_conflict"
    assert len(git.publish_pushes) == 1
    assert sleeper.delays == []


def test_uncertain_push_reconciled_by_remote_sha(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M app.py\x00",
        push_errors=[GitError("Git command timed out.")],
        remote_sha=COMMIT,
    )
    publisher, _, sleeper = build(tmp_path, git)

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.PUBLISHED
    assert record.remote_sha == COMMIT
    assert record.attempts[-1].outcome in {"reconciled", "transient_error"}
    assert len(git.publish_pushes) == 1
    assert sleeper.delays == []


def test_uncertain_push_reconciled_by_ancestry(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M app.py\x00",
        push_errors=[GitError("Git command timed out.")],
        remote_sha="d" * 40,
        ancestor=True,
    )
    publisher, _, _ = build(tmp_path, git)

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.PUBLISHED
    assert record.remote_sha == "d" * 40
    assert record.attempts[-1].outcome == "reconciled"
    assert len(git.publish_pushes) == 1


def test_retry_exhaustion_preserves_the_local_commit(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M app.py\x00",
        push_errors=[GitError("Git command timed out.") for _ in range(PUSH_ATTEMPTS)],
    )
    publisher, _, sleeper = build(tmp_path, git)

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "git_push_exhausted"
    assert record.commit_sha == COMMIT
    assert len(git.commits) == 1
    assert len(git.publish_pushes) == PUSH_ATTEMPTS
    assert sleeper.delays == [2.0, 4.0, 8.0, 16.0]


def test_already_published_is_idempotent(tmp_path: Path) -> None:
    git = FakeGitRunner(sha=BASE, status_output=" M app.py\x00")
    publisher, _, _ = build(tmp_path, git)

    first = publish(publisher, tmp_path)
    second = publish(publisher, tmp_path)

    assert first.commit_sha == second.commit_sha
    assert len(git.commits) == 1
    assert len(git.publish_pushes) == 1


def test_a_local_commit_from_a_failed_push_is_reused(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from code_factory.publication.models import GitPublicationRecord

    git = FakeGitRunner(sha=COMMIT, status_output=" M app.py\x00")
    publisher, store, _ = build(tmp_path, git)
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    store.save_git(
        GitPublicationRecord(
            execution_id="11111111-1111-1111-1111-111111111111",
            owner_key="alice",
            status=GitPublicationStatus.FAILED,
            branch=BRANCH,
            commit_sha=COMMIT,
            created_at=timestamp,
            updated_at=timestamp,
        )
    )

    record = publish(publisher, tmp_path)

    assert record.status is GitPublicationStatus.PUBLISHED
    assert git.commits == []
    assert git.publish_pushes == [BRANCH]


def test_secret_path_argument_is_excluded(tmp_path: Path) -> None:
    git = FakeGitRunner(
        sha=BASE,
        status_output=" M config/local.yml\x00 M app.py\x00",
        staged=("app.py",),
    )
    publisher, _, _ = build(tmp_path, git)

    record = publish(publisher, tmp_path, secret_paths=["config/local.yml"])

    assert record.status is GitPublicationStatus.PUBLISHED
    assert record.excluded_paths == ["config/local.yml"]


def test_parse_status_paths_handles_renames() -> None:
    output = "R  new.txt\x00old.txt\x00 M app.py\x00"
    assert parse_status_paths(output) == ["new.txt", "app.py"]


def test_classify_push_error_categories() -> None:
    assert classify_push_error(GitError("x", stderr="Could not resolve host")) == (
        True,
        "git_push_transient",
    )
    assert classify_push_error(GitError("x", stderr="Authentication failed")) == (
        False,
        "git_push_auth_failed",
    )
    assert classify_push_error(GitError("x", stderr="! [rejected]")) == (
        False,
        "git_push_conflict",
    )


def test_build_commit_message_is_single_line() -> None:
    assert build_commit_message("ABC-1", "Fix\nlogin") == "ABC-1: Fix login"
    assert build_commit_message("ABC-1", None) == "ABC-1: Code Factory task changes"
