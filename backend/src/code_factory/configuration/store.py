"""Durable configuration request metadata, behind a storage interface.

The store persists metadata only. Submitted values are written to the Execution
Workspace configuration file and are never included in a stored record.
"""

from __future__ import annotations

import logging
from typing import Protocol

from ..execution.naming import (
    canonical_execution_id,
    configuration_prefix,
    configuration_request_key,
)
from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from .models import ConfigurationRequest, RequestStatus

logger = logging.getLogger(__name__)


class ConfigurationStoreError(Exception):
    """A configuration request could not be read or written."""


class ConfigurationStore(Protocol):
    def save(self, request: ConfigurationRequest) -> None:
        """Persist or replace one configuration request."""

    def get(
        self, *, owner_key: str, execution_id: str, request_id: str
    ) -> ConfigurationRequest | None:
        """Return one request, or ``None``."""

    def list_for_execution(
        self, *, owner_key: str, execution_id: str
    ) -> list[ConfigurationRequest]:
        """Return all requests for one Execution, oldest first."""

    def list_pending(self) -> list[ConfigurationRequest]:
        """Return every pending request across all Executions."""


class JsonConfigurationStore:
    """Filesystem/JSON implementation of ``ConfigurationStore``."""

    def __init__(self, storage: StorageBackend) -> None:
        self._storage = storage

    def save(self, request: ConfigurationRequest) -> None:
        try:
            key = configuration_request_key(
                user_key=request.owner_key,
                execution_id=request.execution_id,
                request_id=request.request_id,
            )
        except ValueError as exc:
            raise ConfigurationStoreError("Invalid configuration request identity.") from exc
        try:
            self._storage.write_json(key, request.to_dict())
        except Exception as exc:
            raise ConfigurationStoreError("Could not persist the configuration request.") from exc

    def get(
        self, *, owner_key: str, execution_id: str, request_id: str
    ) -> ConfigurationRequest | None:
        try:
            key = configuration_request_key(
                user_key=owner_key,
                execution_id=execution_id,
                request_id=request_id,
            )
            canonical = canonical_execution_id(execution_id)
        except ValueError:
            return None
        try:
            raw = self._storage.read_json(key)
        except StorageNotFoundError:
            return None
        except StorageCorruptionError as exc:
            logger.warning(
                "configuration_request_corrupt",
                extra={"context": {"reason": type(exc).__name__}},
            )
            return None
        if not isinstance(raw, dict) or str(raw.get("execution_id")) != canonical:
            return None
        try:
            return ConfigurationRequest.from_dict(raw)
        except ValueError as exc:
            logger.warning(
                "configuration_request_invalid",
                extra={"context": {"reason": type(exc).__name__}},
            )
            return None

    def list_for_execution(
        self, *, owner_key: str, execution_id: str
    ) -> list[ConfigurationRequest]:
        try:
            prefix = configuration_prefix(user_key=owner_key, execution_id=execution_id)
        except ValueError:
            return []
        items: list[ConfigurationRequest] = []
        for key in self._storage.list_keys():
            if not key.startswith(f"{prefix}/"):
                continue
            try:
                raw = self._storage.read_json(key)
                items.append(ConfigurationRequest.from_dict(raw))
            except (StorageNotFoundError, StorageCorruptionError, ValueError) as exc:
                logger.warning(
                    "configuration_request_unreadable",
                    extra={"context": {"reason": type(exc).__name__}},
                )
        items.sort(key=lambda item: (item.created_at, item.request_id))
        return items

    def list_pending(self) -> list[ConfigurationRequest]:
        items: list[ConfigurationRequest] = []
        for key in self._storage.list_keys():
            if not key.startswith("configurations/"):
                continue
            try:
                raw = self._storage.read_json(key)
                request = ConfigurationRequest.from_dict(raw)
            except (StorageNotFoundError, StorageCorruptionError, ValueError) as exc:
                logger.warning(
                    "configuration_request_unreadable",
                    extra={"context": {"reason": type(exc).__name__}},
                )
                continue
            if request.status is RequestStatus.PENDING:
                items.append(request)
        items.sort(key=lambda item: (item.created_at, item.request_id))
        return items


__all__ = [
    "ConfigurationStore",
    "ConfigurationStoreError",
    "JsonConfigurationStore",
]
