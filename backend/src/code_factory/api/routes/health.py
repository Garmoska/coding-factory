"""Liveness and readiness endpoints for the application foundation."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ... import __version__

router = APIRouter(tags=["health"])


@router.get("/health")
def health(request: Request) -> dict[str, str]:
    """Report process liveness only."""
    settings = request.app.state.settings
    return {
        "status": "ok",
        "service": "code-factory-backend",
        "version": __version__,
        "environment": settings.app_env,
    }


@router.get("/readiness")
def readiness(request: Request) -> JSONResponse:
    """Report foundation readiness without claiming unimplemented integrations."""
    storage = request.app.state.storage
    checks: dict[str, dict[str, str]] = {}

    try:
        storage.list_keys()
        checks["storage"] = {"status": "ok"}
    except Exception:
        checks["storage"] = {"status": "unavailable"}

    ready = all(check["status"] == "ok" for check in checks.values())
    body: dict[str, Any] = {
        "status": "ready" if ready else "not_ready",
        "checks": checks,
        "integrations": {"status": "not_configured"},
    }
    return JSONResponse(status_code=200 if ready else 503, content=body)
