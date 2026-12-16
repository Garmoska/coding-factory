"""System-level LLM readiness service tests."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from code_factory.core.config import Settings
from code_factory.integrations.llm.capability import CapabilityCheck, CapabilityReport
from code_factory.integrations.llm.readiness import (
    JsonLlmReadinessStore,
    LlmReadinessService,
    LlmReadinessState,
    llm_configuration_identity,
)
from code_factory.storage.filesystem import JsonFileStorage
from tests.fakes import FakeLlmProvider

FIXED_NOW = datetime(2026, 1, 1, tzinfo=UTC)


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "app_env": "test",
        "llm_base_url": "https://api.deepseek.com",
        "llm_model": "deepseek-chat",
        "llm_api_key": "secret-llm-key",
        "llm_capability_check_enabled": False,
    }
    values.update(overrides)
    return Settings(**values)


def report(status: str = "ok", reason: str | None = None) -> CapabilityReport:
    return CapabilityReport(
        status=status,
        checks={
            "reachability": CapabilityCheck("ok"),
            "tool_calling": CapabilityCheck("ok" if status == "ok" else "failed"),
        },
        reason=reason,
        model="deepseek-chat",
        checked_at="2026-01-01T00:00:00+00:00",
    )


class FakeChecker:
    def __init__(
        self,
        result: CapabilityReport | None = None,
        *,
        error: Exception | None = None,
        event: asyncio.Event | None = None,
    ) -> None:
        self.result = result or report()
        self.error = error
        self.event = event
        self.calls = 0

    async def check(self, provider):
        self.calls += 1
        if self.event is not None:
            self.event.set()
        if self.error is not None:
            raise self.error
        return self.result


def service(
    tmp_path: Path,
    checker: FakeChecker,
    *,
    enabled: bool = True,
    configured: bool = True,
    refresh_seconds: float | None = None,
) -> tuple[LlmReadinessService, JsonFileStorage]:
    storage = JsonFileStorage(tmp_path / "storage")
    config = settings() if configured else settings(llm_base_url="", llm_model="")
    return (
        LlmReadinessService(
            settings=config,
            provider=FakeLlmProvider(),
            checker=checker,  # type: ignore[arg-type]
            store=JsonLlmReadinessStore(storage),
            enabled=enabled,
            refresh_seconds=refresh_seconds,
            now=lambda: FIXED_NOW,
        ),
        storage,
    )


async def test_refresh_persists_system_state_without_credentials(tmp_path: Path) -> None:
    readiness, storage = service(tmp_path, FakeChecker())
    state = await readiness.refresh()

    assert state.status == "ok"
    assert readiness.available is True
    raw = storage.read_json("system/llm_readiness")
    assert raw["status"] == "ok"
    assert raw["available"] is True
    assert raw["checks"]["tool_calling"]["status"] == "ok"
    assert "secret-llm-key" not in json.dumps(raw)


async def test_load_uses_the_persisted_state(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    config = settings()
    JsonLlmReadinessStore(storage).save(
        LlmReadinessState(
            status="ok",
            reason=None,
            checks={"tool_calling": {"status": "ok", "detail": None}},
            model="deepseek-chat",
            checked_at="2026-01-01T00:00:00+00:00",
            configuration_id=llm_configuration_identity(config),
        )
    )
    readiness = LlmReadinessService(
        settings=config,
        provider=FakeLlmProvider(),
        checker=FakeChecker(),  # type: ignore[arg-type]
        store=JsonLlmReadinessStore(storage),
        enabled=True,
        now=lambda: FIXED_NOW,
    )

    state = await readiness.load()

    assert state.status == "ok"
    assert readiness.available is True


async def test_load_discards_persisted_state_after_configuration_change(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    original = settings()
    JsonLlmReadinessStore(storage).save(
        LlmReadinessState(
            status="ok",
            checks={"tool_calling": {"status": "ok"}},
            model="deepseek-chat",
            checked_at="2026-01-01T00:00:00+00:00",
            configuration_id=llm_configuration_identity(original),
        )
    )
    changed = settings(llm_base_url="https://llm.internal.example")
    readiness = LlmReadinessService(
        settings=changed,
        provider=FakeLlmProvider(),
        checker=FakeChecker(),  # type: ignore[arg-type]
        store=JsonLlmReadinessStore(storage),
        enabled=True,
        now=lambda: FIXED_NOW,
    )

    state = await readiness.load()

    assert state.status == "unknown"
    assert readiness.available is False


async def test_load_discards_stale_persisted_state(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    config = settings()
    JsonLlmReadinessStore(storage).save(
        LlmReadinessState(
            status="ok",
            checks={"tool_calling": {"status": "ok"}},
            model="deepseek-chat",
            checked_at="2025-12-31T20:00:00+00:00",
            configuration_id=llm_configuration_identity(config),
        )
    )
    readiness = LlmReadinessService(
        settings=config,
        provider=FakeLlmProvider(),
        checker=FakeChecker(),  # type: ignore[arg-type]
        store=JsonLlmReadinessStore(storage),
        enabled=True,
        refresh_seconds=300,
        now=lambda: FIXED_NOW,
    )

    state = await readiness.load()

    assert state.status == "unknown"
    assert readiness.available is False


async def test_disabled_check_leaves_state_unknown_and_skips_the_endpoint(
    tmp_path: Path,
) -> None:
    checker = FakeChecker()
    readiness, _ = service(tmp_path, checker, enabled=False)

    state = await readiness.refresh()

    assert state.status == "unknown"
    assert state.reason == "The LLM capability check is disabled for this environment."
    assert checker.calls == 0


async def test_not_configured_is_honest(tmp_path: Path) -> None:
    readiness, _ = service(tmp_path, FakeChecker(), configured=False)
    state = await readiness.load()

    assert state.status == "not_configured"
    assert readiness.available is False


async def test_unavailable_report_disables_launch(tmp_path: Path) -> None:
    readiness, _ = service(tmp_path, FakeChecker(report("unavailable", "down")))
    state = await readiness.refresh()

    assert state.status == "unavailable"
    assert readiness.available is False


async def test_refresh_exception_becomes_unavailable(tmp_path: Path) -> None:
    readiness, storage = service(tmp_path, FakeChecker(error=RuntimeError("boom")))
    state = await readiness.refresh()

    assert state.status == "unavailable"
    assert "unexpectedly" in (state.reason or "")
    assert storage.read_json("system/llm_readiness")["status"] == "unavailable"


async def test_background_task_refreshes_and_stops(tmp_path: Path) -> None:
    event = asyncio.Event()
    checker = FakeChecker(event=event)
    readiness, _ = service(tmp_path, checker, enabled=True, refresh_seconds=3600)

    await readiness.start()
    await asyncio.wait_for(event.wait(), timeout=2)
    await readiness.stop()

    assert checker.calls == 1
    assert readiness.state.status == "ok"


async def test_corrupt_persisted_state_falls_back_to_unknown(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    storage.write_json("system/llm_readiness", ["not", "a", "mapping"])
    readiness = LlmReadinessService(
        settings=settings(),
        provider=FakeLlmProvider(),
        checker=FakeChecker(),  # type: ignore[arg-type]
        store=JsonLlmReadinessStore(storage),
        enabled=True,
        now=lambda: FIXED_NOW,
    )

    state = await readiness.load()

    assert state.status == "unknown"
    assert "not completed" in (state.reason or "")
