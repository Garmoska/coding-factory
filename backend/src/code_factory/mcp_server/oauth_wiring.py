"""Wire OAuth-protected MCP Streamable HTTP into the FastAPI application."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Response
from mcp.server.auth.middleware.auth_context import AuthContextMiddleware
from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend
from mcp.server.auth.provider import ProviderTokenVerifier
from mcp.server.auth.routes import build_metadata
from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)
from pydantic import AnyHttpUrl
from starlette.middleware.authentication import AuthenticationMiddleware

from ..core.config import Settings
from ..identity.users import UserStore
from ..integrations.oauth.crypto import TokenCipher, TokenEncryptionUnavailable
from .oauth_provider import CodeFactoryOAuthProvider
from .oauth_store import McpOAuthStore
from .principals import remote_principal_resolver
from .server import build_mcp_server
from .tool_service import McpTicketService

logger = logging.getLogger(__name__)

LifespanFactory = Callable[[], AbstractAsyncContextManager[Any]]


def _transport_host(settings: Settings) -> str:
    base = settings.mcp_public_base_url or ""
    return urlsplit(base).hostname or "127.0.0.1"


def install_oauth_mcp_http(
    app: FastAPI,
    *,
    settings: Settings,
    service: McpTicketService,
    users: UserStore,
) -> LifespanFactory:
    """Create the OAuth AS provider and mount protected ``/mcp`` + routes."""
    base_url = settings.mcp_public_base_url
    resource_url = settings.mcp_resource_url
    if not base_url or not resource_url:
        raise ValueError("OAuth MCP mode requires CODE_FACTORY_MCP_PUBLIC_BASE_URL.")
    scopes = settings.mcp_required_scope_list or ["mcp:tools"]

    try:
        client_secret_cipher: TokenCipher | None = TokenCipher(
            settings.token_encryption_key,
            key_version=settings.token_encryption_key_version,
        )
    except TokenEncryptionUnavailable:
        client_secret_cipher = None
    store = McpOAuthStore(
        app.state.storage,
        access_ttl_seconds=settings.mcp_token_ttl_seconds,
        refresh_ttl_seconds=settings.mcp_refresh_token_ttl_seconds,
        code_ttl_seconds=settings.mcp_authorization_code_ttl_seconds,
        request_ttl_seconds=settings.mcp_authorization_request_ttl_seconds,
        cipher=client_secret_cipher,
    )
    provider = CodeFactoryOAuthProvider(
        store=store,
        users=users,
        issuer_url=base_url,
        resource_url=resource_url,
        required_scopes=scopes,
        access_ttl_seconds=settings.mcp_token_ttl_seconds,
        refresh_ttl_seconds=settings.mcp_refresh_token_ttl_seconds,
    )
    verifier = ProviderTokenVerifier(provider)
    auth_settings = AuthSettings(
        issuer_url=AnyHttpUrl(base_url),
        resource_server_url=AnyHttpUrl(resource_url),
        required_scopes=scopes,
        validate_token_resource=True,
        client_registration_options=ClientRegistrationOptions(
            enabled=settings.mcp_dynamic_client_registration_enabled,
            valid_scopes=scopes,
            default_scopes=scopes,
        ),
        revocation_options=RevocationOptions(enabled=True),
    )
    server = build_mcp_server(
        service=service,
        resolve_principal=remote_principal_resolver(users),
        auth=auth_settings,
        auth_server_provider=provider,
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

    # RFC 9207: advertise and emit the `iss` authorization response parameter.
    # The SDK metadata builder does not set this flag, so serve the equivalent
    # metadata document ourselves ahead of the SDK route.
    metadata = build_metadata(
        auth_settings.issuer_url,
        auth_settings.service_documentation_url,
        auth_settings.client_registration_options or ClientRegistrationOptions(enabled=False),
        auth_settings.revocation_options or RevocationOptions(enabled=False),
    )
    metadata.authorization_response_iss_parameter_supported = True
    metadata_body = metadata.model_dump_json(exclude_none=True)

    def authorization_server_metadata() -> Response:
        return Response(
            content=metadata_body,
            media_type="application/json",
            headers={
                "Cache-Control": "public, max-age=3600",
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, OPTIONS",
            },
        )

    app.add_api_route(
        "/.well-known/oauth-authorization-server",
        authorization_server_metadata,
        methods=["GET", "OPTIONS"],
        include_in_schema=False,
    )

    # Add Starlette auth middleware before the routes are served. add_middleware
    # inserts at the front, so add AuthContext first and Authentication second
    # (Authentication becomes outermost).
    app.add_middleware(AuthContextMiddleware)
    app.add_middleware(
        AuthenticationMiddleware,
        backend=BearerAuthBackend(verifier, resource_server_url=AnyHttpUrl(resource_url)),
    )
    for route in mcp_starlette.routes:
        app.router.routes.append(route)

    app.state.mcp_server = server
    app.state.mcp_service = service
    app.state.mcp_oauth_store = store
    app.state.mcp_oauth_provider = provider
    app.state.mcp_http_mode = "oauth"

    @asynccontextmanager
    async def lifespan() -> AsyncIterator[Any]:
        async with mcp_starlette.router.lifespan_context(mcp_starlette):
            yield

    logger.info(
        "mcp_http_enabled",
        extra={
            "context": {
                "mode": "oauth",
                "path": settings.mcp_http_path,
                "resource": resource_url,
            }
        },
    )
    return lifespan
