"""Storage schema migration tests (startup, idempotency, CLI, guards)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from code_factory.core.config import Settings
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.storage.migrations import (
    CURRENT_SCHEMA_VERSION,
    SCHEMA_KEY,
    StorageMigrationError,
    current_version,
    main,
    run_migrations,
)


def test_fresh_storage_is_migrated_and_rerun_is_idempotent(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    assert current_version(storage) == 0

    first = run_migrations(storage, now=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    assert first.from_version == 0
    assert first.to_version == CURRENT_SCHEMA_VERSION
    assert first.applied == (1,)
    document = storage.read_json(SCHEMA_KEY)
    assert document["schema_version"] == CURRENT_SCHEMA_VERSION
    assert document["applied_at"] == "2026-01-01T00:00:00+00:00"

    second = run_migrations(storage)
    assert second.from_version == CURRENT_SCHEMA_VERSION
    assert second.to_version == CURRENT_SCHEMA_VERSION
    assert second.applied == ()


def test_future_schema_version_is_rejected(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    storage.write_json(SCHEMA_KEY, {"schema_version": CURRENT_SCHEMA_VERSION + 5})
    with pytest.raises(StorageMigrationError):
        run_migrations(storage)


def test_corrupt_schema_document_is_rejected(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    storage.write_json(SCHEMA_KEY, ["not", "an", "object"])
    with pytest.raises(StorageMigrationError):
        run_migrations(storage)


def test_cli_reports_migration_result(tmp_path: Path, capsys) -> None:
    root = tmp_path / "storage"
    assert main(["--root", str(root)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "ok": True,
        "from_version": 0,
        "to_version": CURRENT_SCHEMA_VERSION,
        "applied": [1],
    }
    assert main(["--root", str(root)]) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["applied"] == []


def test_application_startup_migrates_storage(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="secret",
        token_encryption_key=TokenCipher.generate_key(),
    )
    app = create_app(settings)
    storage = app.state.storage
    assert current_version(storage) == CURRENT_SCHEMA_VERSION
