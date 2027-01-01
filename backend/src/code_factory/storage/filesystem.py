"""Filesystem JSON storage with atomic writes and path-safety checks."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .base import (
    StorageBackend,
    StorageCorruptionError,
    StorageNotFoundError,
    StoragePathError,
)


def _strip_extended_prefix(path: Path) -> Path:
    r"""Normalize Windows extended-length paths (``\\?\C:\...``).

    ``Path.resolve()`` can return the extended-length form intermittently on
    Windows (for example while another thread replaces the file), which would
    otherwise compare unequal to the storage root and falsely fail the path
    safety check.
    """
    if os.name != "nt":
        return path
    text = str(path)
    if text.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + text[8:])
    if text.startswith("\\\\?\\"):
        return Path(text[4:])
    return path


# Serializes write/delete operations within this process. The supported
# deployment model is a single application process; serializing here avoids
# Windows sharing violations when two threads replace the same file at once.
_WRITE_LOCK = threading.RLock()
_REPLACE_RETRIES = 10
_REPLACE_RETRY_DELAY_SECONDS = 0.01
_WRITE_ATTEMPTS = 3
_WRITE_RETRY_DELAY_SECONDS = 0.05


class JsonFileStorage(StorageBackend):
    """Store JSON documents as files beneath a single root directory."""

    def __init__(self, root: Path | str) -> None:
        self._root = _strip_extended_prefix(Path(root).expanduser().resolve())
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        if not key or not key.strip():
            raise StoragePathError("Storage key must not be empty.")
        if "\x00" in key:
            raise StoragePathError("Storage key must not contain null bytes.")

        key_path = Path(key)
        if key_path.is_absolute():
            raise StoragePathError(f"Storage key must be relative: {key!r}")

        candidate = _strip_extended_prefix((self._root / f"{key}.json").resolve())
        try:
            candidate.relative_to(self._root)
        except ValueError as exc:
            raise StoragePathError(f"Storage key escapes the storage root: {key!r}") from exc
        return candidate

    def read_json(self, key: str) -> Any:
        path = self._path(key)
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise StorageNotFoundError(f"No value stored for key {key!r}.") from exc
        except UnicodeDecodeError as exc:
            raise StorageCorruptionError(f"Value for key {key!r} is not valid UTF-8.") from exc

        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise StorageCorruptionError(f"Value for key {key!r} is not valid JSON.") from exc

    def write_json(self, key: str, value: Any) -> None:
        path = self._path(key)
        with _WRITE_LOCK:
            last_error: OSError | None = None
            for attempt in range(_WRITE_ATTEMPTS):
                try:
                    self._write_once(path, value)
                    return
                except OSError as exc:
                    # Transient OS errors (antivirus, indexer, replacement race)
                    # must not lose a durable state transition; retry the whole
                    # atomic write with a small bounded delay.
                    last_error = exc
                    if attempt == _WRITE_ATTEMPTS - 1:
                        break
                    time.sleep(_WRITE_RETRY_DELAY_SECONDS * (attempt + 1))
            assert last_error is not None
            raise last_error

    @staticmethod
    def _write_once(path: Path, value: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(_REPLACE_RETRIES):
                try:
                    os.replace(temporary_path, path)
                    break
                except PermissionError:
                    # Windows can transiently deny replacing a file that
                    # another process/handle is reading or replacing.
                    if attempt == _REPLACE_RETRIES - 1:
                        raise
                    time.sleep(_REPLACE_RETRY_DELAY_SECONDS)
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise

    def delete(self, key: str) -> None:
        path = self._path(key)
        with _WRITE_LOCK:
            try:
                path.unlink()
            except FileNotFoundError as exc:
                raise StorageNotFoundError(f"No value stored for key {key!r}.") from exc

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def list_keys(self) -> list[str]:
        keys = (
            path.relative_to(self._root).with_suffix("").as_posix()
            for path in self._root.rglob("*.json")
            if path.is_file()
        )
        return sorted(keys)
