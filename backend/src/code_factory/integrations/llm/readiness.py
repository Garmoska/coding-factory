"""System-level LLM readiness: persisted, periodic, and honest."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from ...core.config import Settings
from ...execution.models import as_iso, utc_now
from ...storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError
from .base import LlmProvider
from .capability import CapabilityReport, LlmCapabilityChecker

logger = logging.getLogger(__name__)

_READINESS_KEY = "system/llm_readiness"


@dataclass(frozen=True)
class LlmReadinessState:
    status: str
    reason: str | None = None
    checks: dict[str, dict[str, str | None]] = field(default_factory=dict)
    model: str | None = None
    checked_at: str | None = None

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
        )

    @classmethod
    def from_report(cls, report: CapabilityReport) -> LlmReadinessState:
        return cls(
            status=report.status,
            reason=report.reason,
            checks={
                name: {"status": check.status, "detail": check.detail}
                for name, check in report.checks.items()
            },
            model=report.model,
            checked_at=report.checked_at,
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
            )
            return self._state
        if not self._enabled:
            # A disabled check cannot honestly certify current capability.
            self._state = self._default_state()
            return self._state
        raw = self._store.load()
        if raw is not None:
            try:
                self._state = LlmReadinessState.from_dict(raw)
            except (TypeError, ValueError):
                logger.warning("llm_readiness_state_corrupt", extra={"context": {}})
                self._state = self._default_state()
        return self._state

    async def refresh(self) -> LlmReadinessState:
        if not self._settings.llm_configured:
            self._state = LlmReadinessState(
                status="not_configured",
                reason="The LLM endpoint/model is not configured.",
                model=self._settings.llm_model or None,
                checked_at=as_iso(self._now()),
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
                )
            else:
                self._state = LlmReadinessState.from_report(report)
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
            )
        if not self._enabled:
            return LlmReadinessState(
                status="unknown",
                reason="The LLM capability check is disabled for this environment.",
                model=self._settings.llm_model or None,
            )
        return LlmReadinessState(
            status="unknown",
            reason="The LLM capability check has not completed yet.",
            model=self._settings.llm_model or None,
        )
