"""Wire the MCP Streamable HTTP endpoint into the FastAPI application."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI

from ..core.config import Settings
from ..identity.users import UserStore
from .browser_connect import LocalBrowserConnector
from .principals import local_principal_resolver
from .server import build_mcp_server
from .tool_service import McpTicketService

logger = logging.getLogger(__name__)

LifespanFactory = Callable[[], AbstractAsyncContextManager[Any]]


def _transport_host(settings: Settings) -> str:
    if settings.mcp_public_base_url:
        return urlsplit(settings.mcp_public_base_url).hostname or "127.0.0.1"
    return "127.0.0.1"


def install_mcp_http(
    app: FastAPI,
    *,
    settings: Settings,
    service: McpTicketService,
    users: UserStore,
) -> LifespanFactory | None:
    """Register ``/mcp`` (and OAuth routes when configured) on the FastAPI app.

    Returns a lifespan factory that must be entered while the app runs so the
    SDK Streamable HTTP session manager is active. Returns ``None`` when HTTP
    MCP is disabled.
    """
    mode = settings.mcp_http_mode
    if mode == "disabled":
        app.state.mcp_http_mode = "disabled"
        logger.info("mcp_http_disabled", extra={"context": {"reason": "configuration"}})
        return None

    if mode == "misconfigured":
        app.state.mcp_http_mode = "misconfigured"
        logger.warning(
            "mcp_http_misconfigured",
            extra={"context": {"reason": "mcp_public_base_url_missing"}},
        )
        return None

    if mode == "oauth":
        # OAuth wiring is installed by code_factory.mcp_server.oauth_wiring.
        from .oauth_wiring import install_oauth_mcp_http

        return install_oauth_mcp_http(app, settings=settings, service=service, users=users)

    # Local non-production mode: no remote OAuth; loopback-restricted transport.
    connector = (
        LocalBrowserConnector(settings=settings, app_state=app.state)
        if settings.mcp_browser_connect_enabled
        else None
    )
    server = build_mcp_server(
        service=service,
        resolve_principal=local_principal_resolver(settings, users),
        browser_connector=connector,
    )
    mcp_starlette = server.streamable_http_app(
        streamable_http_path=settings.mcp_http_path,
        json_response=False,
        stateless_http=False,
        max_request_body_size=settings.mcp_max_request_body_bytes,
        session_idle_timeout=settings.mcp_session_idle_timeout_seconds,
        max_sessions=settings.mcp_max_sessions,
        host=_transport_host(settings),
    )
    for route in mcp_starlette.routes:
        app.router.routes.append(route)
    app.state.mcp_server = server
    app.state.mcp_service = service
    app.state.mcp_http_mode = "local"

    def lifespan() -> AbstractAsyncContextManager[Any]:
        return mcp_starlette.router.lifespan_context(mcp_starlette)

    logger.info(
        "mcp_http_enabled",
        extra={"context": {"mode": "local", "path": settings.mcp_http_path}},
    )
    return lifespan
