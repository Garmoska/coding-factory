"""System-level LLM readiness: persisted, periodic, and honest."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from ...core.config import Settings
from ...execution.models import as_iso, utc_now
from ...storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from .base import LlmProvider
from .capability import CapabilityReport, LlmCapabilityChecker

logger = logging.getLogger(__name__)

_READINESS_KEY = "system/llm_readiness"


def llm_configuration_identity(settings: Settings) -> str:
    """Fingerprint the non-secret LLM configuration without persisting credentials."""
    api_key = settings.llm_api_key.get_secret_value() if settings.llm_api_key else None
    payload = {
        "base_url": settings.llm_base_url,
        "chat_path": settings.llm_chat_path,
        "model": settings.llm_model,
        "auth_header": settings.llm_auth_header,
        "auth_scheme": settings.llm_auth_scheme,
        "verify_tls": settings.llm_verify_tls,
        "ca_bundle": settings.llm_ca_bundle,
        "api_key_sha256": (
            hashlib.sha256(api_key.encode("utf-8")).hexdigest() if api_key else None
        ),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class LlmReadinessState:
    status: str
    reason: str | None = None
    checks: dict[str, dict[str, str | None]] = field(default_factory=dict)
    model: str | None = None
    checked_at: str | None = None
    configuration_id: str | None = None

    @property
    def available(self) -> bool:
        return self.status == "ok"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "available": self.available,
            "reason": self.reason,
            "checks": self.checks,
            "model": self.model,
            "checked_at": self.checked_at,
            "configuration_id": self.configuration_id,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> LlmReadinessState:
        checks: dict[str, dict[str, str | None]] = {}
        raw_checks = raw.get("checks")
        if isinstance(raw_checks, dict):
            for name, value in raw_checks.items():
                if isinstance(value, dict):
                    checks[str(name)] = {
                        "status": str(value.get("status", "unknown")),
                        "detail": (
                            str(value["detail"]) if value.get("detail") is not None else None
                        ),
                    }
        return cls(
            status=str(raw.get("status", "unknown")),
            reason=str(raw["reason"]) if raw.get("reason") is not None else None,
            checks=checks,
            model=str(raw["model"]) if raw.get("model") is not None else None,
            checked_at=(str(raw["checked_at"]) if raw.get("checked_at") is not None else None),
            configuration_id=(
                str(raw["configuration_id"]) if raw.get("configuration_id") is not None else None
            ),
        )

    @classmethod
    def from_report(
        cls,
        report: CapabilityReport,
        *,
        configuration_id: str | None = None,
    ) -> LlmReadinessState:
        return cls(
            status=report.status,
            reason=report.reason,
            checks={
                name: {"status": check.status, "detail": check.detail}
                for name, check in report.checks.items()
            },
            model=report.model,
            checked_at=report.checked_at,
            configuration_id=configuration_id,
        )


class LlmReadinessStore(Protocol):
    def load(self) -> dict[str, Any] | None:
        """Return the persisted state or ``None``."""

    def save(self, state: LlmReadinessState) -> None:
        """Persist the system state (never credentials)."""


class JsonLlmReadinessStore:
    def __init__(self, storage: StorageBackend) -> None:
        self._storage = storage

    def load(self) -> dict[str, Any] | None:
        try:
            raw = self._storage.read_json(_READINESS_KEY)
        except (StorageNotFoundError, StorageCorruptionError):
            return None
        return raw if isinstance(raw, dict) else None

    def save(self, state: LlmReadinessState) -> None:
        self._storage.write_json(_READINESS_KEY, state.to_dict())


class LlmReadinessService:
    """Owns the system readiness state and a periodic refresh task."""

    def __init__(
        self,
        *,
        settings: Settings,
        provider: LlmProvider,
        checker: LlmCapabilityChecker,
        store: LlmReadinessStore,
        enabled: bool | None = None,
        refresh_seconds: float | None = None,
        now: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._provider = provider
        self._checker = checker
        self._store = store
        self._enabled = settings.llm_capability_check_effective if enabled is None else enabled
        self._refresh_seconds = refresh_seconds or settings.llm_readiness_refresh_seconds
        self._now = now
        self._sleep = sleep
        self._configuration_id = llm_configuration_identity(settings)
        self._state = self._default_state()
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    @property
    def state(self) -> LlmReadinessState:
        return self._state

    @property
    def available(self) -> bool:
        return self._state.available

    async def start(self) -> None:
        await self.load()
        if self._enabled and self._task is None:
            self._task = asyncio.create_task(self._loop(), name="llm-readiness")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def load(self) -> LlmReadinessState:
        if not self._settings.llm_configured:
            self._state = LlmReadinessState(
                status="not_configured",
                reason="The LLM endpoint/model is not configured.",
                model=self._settings.llm_model or None,
                checked_at=as_iso(self._now()),
                configuration_id=self._configuration_id,
            )
            return self._state
        if not self._enabled:
            # A disabled check cannot honestly certify current capability.
            self._state = self._default_state()
            return self._state
        raw = self._store.load()
        if raw is not None:
            try:
                persisted = LlmReadinessState.from_dict(raw)
            except (TypeError, ValueError):
                logger.warning("llm_readiness_state_corrupt", extra={"context": {}})
                self._state = self._default_state()
            else:
                if self._is_reusable(persisted):
                    self._state = persisted
                else:
                    logger.info(
                        "llm_readiness_state_discarded",
                        extra={"context": {"reason": "configuration_or_freshness_mismatch"}},
                    )
                    self._state = self._default_state()
        return self._state

    def _is_reusable(self, state: LlmReadinessState) -> bool:
        """Reuse persisted evidence only when it matches this configuration and is fresh."""
        if state.configuration_id != self._configuration_id:
            return False
        if not state.checked_at:
            return False
        try:
            checked = datetime.fromisoformat(state.checked_at)
        except ValueError:
            return False
        if checked.tzinfo is None:
            checked = checked.replace(tzinfo=UTC)
        else:
            checked = checked.astimezone(UTC)
        now = self._now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        else:
            now = now.astimezone(UTC)
        age = (now - checked).total_seconds()
        return 0 <= age <= self._refresh_seconds

    async def refresh(self) -> LlmReadinessState:
        if not self._settings.llm_configured:
            self._state = LlmReadinessState(
                status="not_configured",
                reason="The LLM endpoint/model is not configured.",
                model=self._settings.llm_model or None,
                checked_at=as_iso(self._now()),
                configuration_id=self._configuration_id,
            )
            return self._state
        if not self._enabled:
            return self._state

        async with self._lock:
            try:
                report = await self._checker.check(self._provider)
            except Exception:
                logger.exception("llm_capability_check_failed", extra={"context": {}})
                self._state = LlmReadinessState(
                    status="unavailable",
                    reason="The LLM capability check failed unexpectedly.",
                    model=self._settings.llm_model or None,
                    checked_at=as_iso(self._now()),
                    configuration_id=self._configuration_id,
                )
            else:
                self._state = LlmReadinessState.from_report(
                    report, configuration_id=self._configuration_id
                )
            try:
                self._store.save(self._state)
            except Exception:
                logger.exception("llm_readiness_persist_failed", extra={"context": {}})
            return self._state

    async def _loop(self) -> None:
        while True:
            await self.refresh()
            await self._sleep(self._refresh_seconds)

    def _default_state(self) -> LlmReadinessState:
        if not self._settings.llm_configured:
            return LlmReadinessState(
                status="not_configured",
                reason="The LLM endpoint/model is not configured.",
                model=self._settings.llm_model or None,
                configuration_id=self._configuration_id,
            )
        if not self._enabled:
            return LlmReadinessState(
                status="unknown",
                reason="The LLM capability check is disabled for this environment.",
                model=self._settings.llm_model or None,
                configuration_id=self._configuration_id,
            )
        return LlmReadinessState(
            status="unknown",
            reason="The LLM capability check has not completed yet.",
            model=self._settings.llm_model or None,
            configuration_id=self._configuration_id,
        )
