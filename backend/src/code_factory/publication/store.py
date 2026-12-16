"""Publication record storage behind an interface, with a JSON adapter.

Git and Jira publication states are stored separately and independently.
"""

from __future__ import annotations

import logging
from typing import Protocol

from ..execution.naming import git_publication_key, jira_publication_key
from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from .models import (
    GitPublicationRecord,
    JiraPublicationRecord,
    PublicationRecordError,
)

logger = logging.getLogger(__name__)


class PublicationStoreError(Exception):
    """A durable publication record could not be read or written."""


class PublicationStore(Protocol):
    """Business-logic contract independent of the JSON file layout."""

    def get_git(self, execution_id: str) -> GitPublicationRecord | None:
        """Return the Git publication record, if any."""

    def save_git(self, record: GitPublicationRecord) -> None:
        """Atomically persist the Git publication record."""

    def get_jira(self, execution_id: str) -> JiraPublicationRecord | None:
        """Return the Jira publication record, if any."""

    def save_jira(self, record: JiraPublicationRecord) -> None:
        """Atomically persist the Jira publication record."""


class JsonPublicationStore:
    """Filesystem/JSON implementation of ``PublicationStore``."""

    def __init__(self, storage: StorageBackend) -> None:
        self._storage = storage

    def get_git(self, execution_id: str) -> GitPublicationRecord | None:
        try:
            key = git_publication_key(execution_id)
        except ValueError:
            return None
        try:
            raw = self._storage.read_json(key)
        except StorageNotFoundError:
            return None
        except StorageCorruptionError as exc:
            raise PublicationStoreError("The Git publication record is corrupt.") from exc
        try:
            return GitPublicationRecord.from_dict(raw)
        except PublicationRecordError as exc:
            raise PublicationStoreError("The Git publication record is invalid.") from exc

    def save_git(self, record: GitPublicationRecord) -> None:
        self._storage.write_json(git_publication_key(record.execution_id), record.to_dict())

    def get_jira(self, execution_id: str) -> JiraPublicationRecord | None:
        try:
            key = jira_publication_key(execution_id)
        except ValueError:
            return None
        try:
            raw = self._storage.read_json(key)
        except StorageNotFoundError:
            return None
        except StorageCorruptionError as exc:
            raise PublicationStoreError("The Jira publication record is corrupt.") from exc
        try:
            return JiraPublicationRecord.from_dict(raw)
        except PublicationRecordError as exc:
            raise PublicationStoreError("The Jira publication record is invalid.") from exc

    def save_jira(self, record: JiraPublicationRecord) -> None:
        self._storage.write_json(jira_publication_key(record.execution_id), record.to_dict())


__all__ = ["JsonPublicationStore", "PublicationStore", "PublicationStoreError"]
