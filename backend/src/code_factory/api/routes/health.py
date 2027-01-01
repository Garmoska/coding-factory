"""Liveness and readiness endpoints for the application foundation."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ... import __version__
from ...build_info import build_version

router = APIRouter(tags=["health"])


@router.get("/health")
def health(request: Request) -> dict[str, str]:
    """Report process liveness only."""
    settings = request.app.state.settings
    return {
        "status": "ok",
        "service": "code-factory-backend",
        "version": __version__,
        "build": build_version(),
        "environment": settings.app_env,
    }


@router.get("/readiness")
def readiness(request: Request) -> JSONResponse:
    """Report foundation readiness without claiming live integration success."""
    settings = request.app.state.settings
    storage = request.app.state.storage
    checks: dict[str, dict[str, str]] = {}
    # Note: mcp_http is added below when the configured MCP mode is invalid.

    try:
        storage.list_keys()
        checks["storage"] = {"status": "ok"}
    except Exception:
        checks["storage"] = {"status": "unavailable"}

    identity_configured = settings.local_auth_effective
    if identity_configured:
        identity = {"mode": "local", "status": "ok"}
    elif settings.local_accounts_enabled:
        # Local accounts are configured but local authentication is disabled;
        # this deployment cannot sign anyone in and must not report ready.
        identity = {"mode": "local", "status": "misconfigured"}
    else:
        identity = {"mode": "sso", "status": "not_configured"}
    readiness_service = getattr(request.app.state, "llm_readiness", None)
    if readiness_service is not None:
        llm_state = readiness_service.state
        llm = {
            "status": llm_state.status,
            "reason": llm_state.reason,
            "checked_at": llm_state.checked_at,
        }
    else:
        llm = {
            "status": "configured" if settings.llm_configured else "not_configured",
            "reason": None,
            "checked_at": None,
        }
    integrations = {
        "atlassian": {
            "status": "configured" if settings.atlassian_configured else "not_configured"
        },
        "github": {"status": "configured" if settings.github_configured else "not_configured"},
        "llm": llm,
    }
    launch_enabled = llm["status"] == "ok"
    execution_launch = {
        "status": "enabled" if launch_enabled else "disabled",
        "reason": None
        if launch_enabled
        else "New Executions require a verified LLM capability check.",
    }

    mcp_mode = settings.mcp_http_mode
    if mcp_mode == "misconfigured":
        # Production/MCP auth requested without a public base URL is an
        # operator error, not a ready deployment.
        checks["mcp_http"] = {"status": "not_configured"}
    ready = all(check["status"] == "ok" for check in checks.values()) and identity_configured
    mcp_http_status = {
        "oauth": "configured",
        "local": "local_only",
        "disabled": "disabled",
        "misconfigured": "not_configured",
    }[mcp_mode]
    mcp_info = {
        "http": {
            "status": mcp_http_status,
            "endpoint": settings.mcp_resource_url if mcp_mode == "oauth" else None,
            "local_endpoint": "/mcp" if mcp_mode == "local" else None,
            "auth": "oauth" if mcp_mode == "oauth" else "local" if mcp_mode == "local" else None,
        },
        "stdio": {"status": "available"},
    }
    body: dict[str, Any] = {
        "status": "ready" if ready else "not_ready",
        "checks": checks,
        "identity": identity,
        "integrations": integrations,
        "execution_launch": execution_launch,
        "mcp": mcp_info,
    }
    return JSONResponse(status_code=200 if ready else 503, content=body)
