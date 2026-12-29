"""Schema migrations for the storage adapter.

The MVP persists JSON documents through ``StorageBackend``. A database adapter
can replace the JSON files later; this module keeps the same contract: a
versioned ``meta/storage_schema`` document and ordered, idempotent migrations.
Business logic never reads the schema document directly.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from .filesystem import JsonFileStorage

SCHEMA_KEY = "meta/storage_schema"
CURRENT_SCHEMA_VERSION = 1


class StorageMigrationError(Exception):
    """A migration cannot be applied safely."""


@dataclass(frozen=True)
class MigrationResult:
    """Outcome of running migrations."""

    from_version: int
    to_version: int
    applied: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_version": self.from_version,
            "to_version": self.to_version,
            "applied": list(self.applied),
        }


@dataclass(frozen=True)
class Migration:
    version: int
    description: str
    apply: Callable[[StorageBackend], None]


def _migrate_to_1(_storage: StorageBackend) -> None:
    """Baseline schema: user, session, MCP OAuth, and integration collections.

    This version does not rewrite existing documents. It establishes the
    version marker so later migrations have a deterministic starting point.
    """


MIGRATIONS: tuple[Migration, ...] = (Migration(1, "baseline storage schema", _migrate_to_1),)


def current_version(storage: StorageBackend) -> int:
    """Return the stored schema version, or 0 for an unversioned storage."""
    try:
        raw = storage.read_json(SCHEMA_KEY)
    except StorageNotFoundError:
        return 0
    except StorageCorruptionError as exc:
        raise StorageMigrationError("Storage schema document is corrupt.") from exc
    if not isinstance(raw, dict):
        raise StorageMigrationError("Storage schema document is not an object.")
    try:
        version = int(raw.get("schema_version", 0))
    except (TypeError, ValueError) as exc:
        raise StorageMigrationError("Storage schema version is invalid.") from exc
    if version < 0:
        raise StorageMigrationError("Storage schema version must not be negative.")
    return version


def run_migrations(
    storage: StorageBackend,
    *,
    now: Callable[[], datetime] | None = None,
) -> MigrationResult:
    """Apply pending migrations in order. Safe to call on every startup."""
    clock = now or (lambda: datetime.now(UTC))
    from_version = current_version(storage)
    if from_version > CURRENT_SCHEMA_VERSION:
        raise StorageMigrationError(
            f"Storage schema version {from_version} is newer than this build "
            f"supports ({CURRENT_SCHEMA_VERSION})."
        )
    applied: list[int] = []
    for migration in MIGRATIONS:
        if migration.version <= from_version:
            continue
        migration.apply(storage)
        storage.write_json(
            SCHEMA_KEY,
            {
                "schema_version": migration.version,
                "description": migration.description,
                "applied_at": clock().astimezone(UTC).isoformat(),
            },
        )
        applied.append(migration.version)
    to_version = max(from_version, CURRENT_SCHEMA_VERSION) if applied else from_version
    if from_version == 0 and not applied:
        # Empty migration list edge case; still record the baseline.
        storage.write_json(
            SCHEMA_KEY,
            {
                "schema_version": CURRENT_SCHEMA_VERSION,
                "description": "baseline storage schema",
                "applied_at": clock().astimezone(UTC).isoformat(),
            },
        )
        to_version = CURRENT_SCHEMA_VERSION
    return MigrationResult(
        from_version=from_version,
        to_version=to_version,
        applied=tuple(applied),
    )


def main(argv: list[str] | None = None) -> int:
    """CLI: ``python -m code_factory.storage.migrations --root var/storage``."""
    parser = argparse.ArgumentParser(description="Run Code Factory storage migrations.")
    parser.add_argument("--root", default="var/storage", help="Storage root directory.")
    args = parser.parse_args(argv)
    storage = JsonFileStorage(args.root)
    try:
        result = run_migrations(storage)
    except StorageMigrationError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, **result.to_dict()}))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
