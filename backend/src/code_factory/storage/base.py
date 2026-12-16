"""Storage interfaces independent of the JSON filesystem layout."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class StorageError(Exception):
    """Base class for storage failures."""


class StorageNotFoundError(StorageError):
    """Raised when a requested key does not exist."""


class StorageCorruptionError(StorageError):
    """Raised when persisted data cannot be decoded."""


class StoragePathError(StorageError):
    """Raised when a key would escape the storage root."""


class StorageBackend(ABC):
    """Minimal persistence contract used by business logic.

    The MVP implementation stores JSON on the local filesystem, but callers must
    depend only on this interface so a database adapter can replace it later.
    """

    @abstractmethod
    def read_json(self, key: str) -> Any:
        """Return the decoded value stored under ``key``."""

    @abstractmethod
    def write_json(self, key: str, value: Any) -> None:
        """Persist ``value`` under ``key`` atomically."""

    @abstractmethod
    def delete(self, key: str) -> None:
        """Delete the value stored under ``key``."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Return whether a value exists under ``key``."""

    @abstractmethod
    def list_keys(self) -> list[str]:
        """Return all stored keys in deterministic order."""
