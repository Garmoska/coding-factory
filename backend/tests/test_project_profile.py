"""Project profile format, freshness, regeneration, and INIT result tests."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from code_factory.execution.cancellation import CancellationController
from code_factory.project_profile.analyzer import analyze_repository, scan_repository
from code_factory.project_profile.profile import (
    PROFILE_TITLE,
    ProfileFormatError,
    decide_init,
    parse_last_updated,
    profile_path,
    validate_profile,
)
from code_factory.project_profile.service import InitFailure, InitService
from code_factory.project_profile.store import InitStatus, JsonInitStore
from code_factory.storage.filesystem import JsonFileStorage
from tests.fakes import FakeClock

_TODAY = date(2026, 1, 1)


def _profile_text(last_updated: str, *, marker: str = "PROFILE") -> str:
    return (
        f"{PROFILE_TITLE}\n\n"
        f"Last Updated: {last_updated}\n\n"
        "## Repository\n"
        f"- Marker: {marker}\n\n"
        "## Languages\n- Python: 1 files\n\n"
        "## Structure\n- `src/`: 1 files\n\n"
        "## Build and Test\n- Detected manifests:\n  - None detected.\n\n"
        "## Branch Conventions\n- Detected convention: `feature/<JIRA-KEY>-<slug>`\n\n"
        "## Notes\n- generated\n"
    )


def _service(
    tmp_path: Path,
    *,
    clock: FakeClock | None = None,
    analyzer=analyze_repository,
) -> tuple[InitService, JsonInitStore, FakeClock]:
    storage = JsonFileStorage(tmp_path / "storage")
    store = JsonInitStore(storage)
    test_clock = clock or FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    return InitService(store, now=test_clock, analyzer=analyzer), store, test_clock


def _run(service: InitService, workspace: Path, execution_id: str | None = None):
    return service.run_if_needed(
        workspace_path=workspace,
        owner_key="alice",
        execution_id=execution_id or str(uuid.uuid4()),
        repository_full_name="org/repo",
        issue_key="ABC-123",
        default_branch="trunk",
        task_branch="feature/ABC-123-fix-login",
        branch_created=False,
        convention_description="`feature/<JIRA-KEY>-<slug>`",
        convention_source="detected",
    )


def test_missing_profile_requires_init(tmp_path: Path) -> None:
    decision = decide_init(tmp_path / "CODE_FACTORY.md", today=_TODAY)

    assert decision.required is True
    assert decision.reason == "missing"


def test_exactly_fourteen_days_old_is_fresh(tmp_path: Path) -> None:
    target = tmp_path / "CODE_FACTORY.md"
    target.write_text(_profile_text("2025-12-18"), encoding="utf-8")

    decision = decide_init(target, today=_TODAY)

    assert decision.required is False
    assert decision.reason == "fresh"
    assert decision.last_updated == date(2025, 12, 18)
    assert parse_last_updated(target.read_text(encoding="utf-8")) == date(2025, 12, 18)


def test_fifteen_days_old_is_stale(tmp_path: Path) -> None:
    target = tmp_path / "CODE_FACTORY.md"
    target.write_text(_profile_text("2025-12-17"), encoding="utf-8")

    decision = decide_init(target, today=_TODAY)

    assert decision.required is True
    assert decision.reason == "stale"


@pytest.mark.parametrize(
    "value",
    ["not-a-date", "2026-13-01", "01-01-2026", "2026/01/01"],
)
def test_invalid_date_requires_init(tmp_path: Path, value: str) -> None:
    target = tmp_path / "CODE_FACTORY.md"
    target.write_text(_profile_text(value), encoding="utf-8")

    decision = decide_init(target, today=_TODAY)

    assert decision.required is True
    assert decision.reason == "invalid_date"


def test_future_date_requires_init(tmp_path: Path) -> None:
    target = tmp_path / "CODE_FACTORY.md"
    target.write_text(_profile_text("2026-01-02"), encoding="utf-8")

    decision = decide_init(target, today=_TODAY)

    assert decision.required is True
    assert decision.reason == "future_date"


def test_multiple_last_updated_lines_are_invalid(tmp_path: Path) -> None:
    target = tmp_path / "CODE_FACTORY.md"
    target.write_text(
        _profile_text("2026-01-01") + "\nLast Updated: 2026-01-02\n",
        encoding="utf-8",
    )

    assert decide_init(target, today=_TODAY).reason == "invalid_date"


def test_validate_profile_accepts_the_required_format() -> None:
    validate_profile(_profile_text("2026-01-01"))


@pytest.mark.parametrize(
    "text",
    [
        "not a profile\n",
        _profile_text("not-a-date"),
        _profile_text("2026-01-01").replace("## Branch Conventions", "## Other"),
        _profile_text("2026-01-01").rstrip("\n"),
    ],
)
def test_validate_profile_rejects_bad_format(text: str) -> None:
    with pytest.raises(ProfileFormatError):
        validate_profile(text)


def test_init_generates_profile_and_records_its_own_status(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "src").mkdir()
    (workspace / "src" / "main.py").write_text("print('x')\n", encoding="utf-8")
    (workspace / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    service, store, _ = _service(tmp_path)
    execution_id = str(uuid.uuid4())

    record = _run(service, workspace, execution_id)

    assert record.status is InitStatus.COMPLETED
    assert record.trigger == "missing"
    assert record.profile_last_updated == "2026-01-01"
    assert record.profile_sha256
    profile = profile_path(workspace)
    text = profile.read_text(encoding="utf-8")
    assert text.startswith(PROFILE_TITLE)
    assert "Last Updated: 2026-01-01" in text
    assert "`pyproject.toml`" in text
    assert "uv run pytest" in text
    assert "Default branch: trunk" in text
    assert "Task branch: feature/ABC-123-fix-login" in text
    assert store.get(user_key="alice", execution_id=execution_id) == record


def test_fresh_profile_is_not_regenerated(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    existing = _profile_text("2026-01-01", marker="KEEP ME")
    (workspace / "CODE_FACTORY.md").write_text(existing, encoding="utf-8")
    service, _, _ = _service(tmp_path)

    record = _run(service, workspace)

    assert record.status is InitStatus.NOT_REQUIRED
    assert record.trigger == "fresh"
    assert (workspace / "CODE_FACTORY.md").read_text(encoding="utf-8") == existing
    assert record.profile_sha256


def test_stale_profile_is_fully_regenerated(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "CODE_FACTORY.md").write_text(
        _profile_text("2025-01-01", marker="OLD MANUAL EDIT"),
        encoding="utf-8",
    )
    service, _, _ = _service(tmp_path)

    record = _run(service, workspace)

    assert record.status is InitStatus.COMPLETED
    assert record.trigger == "stale"
    text = (workspace / "CODE_FACTORY.md").read_text(encoding="utf-8")
    assert "OLD MANUAL EDIT" not in text
    assert "Last Updated: 2026-01-01" in text


def test_invalid_date_profile_is_regenerated(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "CODE_FACTORY.md").write_text(
        _profile_text("not-a-date", marker="OLD"),
        encoding="utf-8",
    )
    service, _, _ = _service(tmp_path)

    record = _run(service, workspace)

    assert record.status is InitStatus.COMPLETED
    assert record.trigger == "invalid_date"


def test_validation_failure_preserves_old_profile(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    existing = _profile_text("2025-01-01", marker="KEEP ON FAILURE")
    (workspace / "CODE_FACTORY.md").write_text(existing, encoding="utf-8")

    def invalid_analyzer(*args, **kwargs) -> str:
        return "not a valid profile\n"

    service, store, _ = _service(tmp_path, analyzer=invalid_analyzer)
    execution_id = str(uuid.uuid4())

    with pytest.raises(InitFailure) as exc_info:
        _run(service, workspace, execution_id)

    assert exc_info.value.cancelled is False
    assert exc_info.value.record.status is InitStatus.FAILED
    assert exc_info.value.record.error is not None
    assert exc_info.value.record.error["code"] == "invalid_profile"
    assert (workspace / "CODE_FACTORY.md").read_text(encoding="utf-8") == existing
    stored = store.get(user_key="alice", execution_id=execution_id)
    assert stored is not None and stored.status is InitStatus.FAILED


def test_analyzer_failure_marks_init_failed(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    def exploding_analyzer(*args, **kwargs) -> str:
        raise RuntimeError("analysis exploded")

    service, _, _ = _service(tmp_path, analyzer=exploding_analyzer)

    with pytest.raises(InitFailure) as exc_info:
        _run(service, workspace)

    record = exc_info.value.record
    assert record.status is InitStatus.FAILED
    assert record.error is not None
    assert record.error["code"] == "init_failed"
    assert "analysis exploded" in record.error["message"]
    assert not (workspace / "CODE_FACTORY.md").exists()


def test_cancellation_marks_init_cancelled(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    controller = CancellationController()
    controller.request_cancel()
    service, _, _ = _service(tmp_path)

    with pytest.raises(InitFailure) as exc_info:
        service.run_if_needed(
            workspace_path=workspace,
            owner_key="alice",
            execution_id=str(uuid.uuid4()),
            repository_full_name="org/repo",
            issue_key="ABC-123",
            default_branch="trunk",
            task_branch="feature/ABC-123",
            branch_created=False,
            convention_description="`feature/<JIRA-KEY>`",
            convention_source="default",
            cancellation=controller,
        )

    assert exc_info.value.cancelled is True
    assert exc_info.value.record.status is InitStatus.CANCELLED
    assert not (workspace / "CODE_FACTORY.md").exists()


def test_cancellation_after_analysis_prevents_the_write(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    controller = CancellationController()

    def cancelling_analyzer(*args, **kwargs) -> str:
        controller.request_cancel()
        return _profile_text("2026-01-01")

    service, _, _ = _service(tmp_path, analyzer=cancelling_analyzer)

    with pytest.raises(InitFailure) as exc_info:
        service.run_if_needed(
            workspace_path=workspace,
            owner_key="alice",
            execution_id=str(uuid.uuid4()),
            repository_full_name="org/repo",
            issue_key="ABC-123",
            default_branch="trunk",
            task_branch="feature/ABC-123",
            branch_created=False,
            convention_description="`feature/<JIRA-KEY>`",
            convention_source="default",
            cancellation=controller,
        )

    assert exc_info.value.cancelled is True
    assert not (workspace / "CODE_FACTORY.md").exists()


def test_write_failure_preserves_the_old_profile(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    # A directory at the profile path makes the atomic replace fail.
    (workspace / "CODE_FACTORY.md").mkdir()
    service, _, _ = _service(tmp_path)

    with pytest.raises(InitFailure) as exc_info:
        _run(service, workspace)

    assert exc_info.value.record.status is InitStatus.FAILED
    assert (workspace / "CODE_FACTORY.md").is_dir()


def test_scan_skips_dependencies_and_never_includes_secret_contents(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    (workspace / "src").mkdir(parents=True)
    (workspace / "src" / "main.py").write_text("print('x')\n", encoding="utf-8")
    (workspace / "src" / "util.py").write_text("x = 1\n", encoding="utf-8")
    (workspace / "node_modules" / "pkg").mkdir(parents=True)
    (workspace / "node_modules" / "pkg" / "index.js").write_text("x", encoding="utf-8")
    (workspace / ".env").write_text("SECRET_VALUE=super-secret\n", encoding="utf-8")
    (workspace / "secret.pem").write_text("PRIVATE KEY", encoding="utf-8")
    (workspace / "README.md").write_text("# readme\n", encoding="utf-8")
    (workspace / "docs").mkdir()
    (workspace / "docs" / "guide.md").write_text("# guide\n", encoding="utf-8")
    (workspace / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")

    analysis = scan_repository(workspace)
    profile = analyze_repository(
        workspace,
        repository_full_name="org/repo",
        issue_key="ABC-123",
        default_branch="trunk",
        task_branch="feature/ABC-123",
        branch_created=False,
        convention_description="`feature/<JIRA-KEY>`",
        convention_source="default",
        updated=_TODAY,
    )

    assert dict(analysis.languages)["Python"] == 2
    assert "pyproject.toml" in analysis.manifests
    assert "super-secret" not in profile
    assert "SECRET_VALUE" not in profile
    assert ".env" not in profile
    assert "secret.pem" not in profile
    assert "node_modules" not in profile
    assert "uv run pytest" in profile


def test_init_store_is_separate_from_execution_storage(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    store = JsonInitStore(storage)
    service = InitService(store, now=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    execution_id = str(uuid.uuid4())

    record = _run(service, workspace, execution_id)

    owner_hash = hashlib.sha256(b"alice").hexdigest()[:24]
    assert storage.exists(f"init/{owner_hash}/{execution_id}.json")
    assert store.get(user_key="alice", execution_id=execution_id) == record
    assert store.get(user_key="bob", execution_id=execution_id) is None
