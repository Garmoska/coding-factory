"""Filesystem JSON storage tests."""

from pathlib import Path

import pytest

from code_factory.storage.base import (
    StorageCorruptionError,
    StorageNotFoundError,
    StoragePathError,
)
from code_factory.storage.filesystem import JsonFileStorage


def test_round_trip(tmp_path: Path) -> None:
    store = JsonFileStorage(tmp_path)

    store.write_json("executions/one", {"id": "one", "state": "Running"})

    assert store.exists("executions/one")
    assert store.read_json("executions/one") == {"id": "one", "state": "Running"}
    assert store.list_keys() == ["executions/one"]


def test_missing_key_raises(tmp_path: Path) -> None:
    store = JsonFileStorage(tmp_path)

    with pytest.raises(StorageNotFoundError):
        store.read_json("missing")


def test_corrupt_json_raises(tmp_path: Path) -> None:
    store = JsonFileStorage(tmp_path)
    (tmp_path / "broken.json").write_text("{not-json", encoding="utf-8")

    with pytest.raises(StorageCorruptionError):
        store.read_json("broken")


def test_invalid_utf8_is_reported_as_corruption(tmp_path: Path) -> None:
    store = JsonFileStorage(tmp_path)
    (tmp_path / "invalid.json").write_bytes(b"\xff\xfe\x00")

    with pytest.raises(StorageCorruptionError):
        store.read_json("invalid")


@pytest.mark.parametrize("key", ["../escape", "nested/../../escape"])
def test_path_traversal_is_rejected(tmp_path: Path, key: str) -> None:
    store = JsonFileStorage(tmp_path / "root")

    with pytest.raises(StoragePathError):
        store.write_json(key, {})


def test_absolute_key_is_rejected(tmp_path: Path) -> None:
    store = JsonFileStorage(tmp_path)

    with pytest.raises(StoragePathError):
        store.write_json(str(tmp_path / "absolute"), {})


def test_delete_removes_value(tmp_path: Path) -> None:
    store = JsonFileStorage(tmp_path)
    store.write_json("item", {"value": 1})

    store.delete("item")

    assert not store.exists("item")
    with pytest.raises(StorageNotFoundError):
        store.delete("item")


def test_no_temporary_files_are_left(tmp_path: Path) -> None:
    store = JsonFileStorage(tmp_path)

    store.write_json("item", {"value": 1})

    assert list(tmp_path.rglob("*.tmp")) == []


def test_write_json_retries_transient_os_errors(tmp_path: Path, monkeypatch) -> None:
    import code_factory.storage.filesystem as filesystem

    store = filesystem.JsonFileStorage(tmp_path)
    original_fsync = filesystem.os.fsync
    calls = {"count": 0}

    def flaky_fsync(descriptor):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError("transient disk error")
        return original_fsync(descriptor)

    monkeypatch.setattr(filesystem.os, "fsync", flaky_fsync)

    store.write_json("item", {"value": 7})

    assert calls["count"] == 2
    assert store.read_json("item") == {"value": 7}
    assert not list((tmp_path).rglob("*.tmp"))
