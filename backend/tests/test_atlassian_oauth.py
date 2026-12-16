"""Atlassian Remote MCP OAuth tests with mocked HTTP."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from code_factory.core.config import Settings
from code_factory.integrations.atlassian.oauth import AtlassianOAuthService
from code_factory.integrations.errors import UpstreamError


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "atlassian_site_url": "https://example.atlassian.net",
        "atlassian_scopes": "read:jira-work offline_access",
    }
    values.update(overrides)
    return Settings(**values)


def handler_factory(register_calls: list[int], token_calls: list[str], issuer: str):
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url) == "https://mcp.atlassian.com/v2/mcp":
            return httpx.Response(
                401,
                headers={
                    "WWW-Authenticate": (
                        'Bearer resource_metadata="https://mcp.atlassian.com/'
                        '.well-known/oauth-protected-resource/v2/mcp"'
                    )
                },
            )
        if request.url.path == "/.well-known/oauth-protected-resource/v2/mcp":
            return httpx.Response(
                200,
                json={
                    "resource": "https://mcp.atlassian.com/v2/mcp",
                    "authorization_servers": ["https://mcp.atlassian.com"],
                },
            )
        if request.url.path == "/.well-known/oauth-authorization-server":
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": "https://mcp.atlassian.com/v1/authorize",
                    "token_endpoint": "https://mcp.atlassian.com/v1/token",
                    "registration_endpoint": "https://mcp.atlassian.com/v1/register",
                },
            )
        if request.url.path == "/v1/register":
            register_calls.append(1)
            return httpx.Response(201, json={"client_id": "dcr-client"})
        if request.url.path == "/v1/token":
            body = request.content.decode()
            token_calls.append(body)
            if "grant_type=refresh_token" in body:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "new-access",
                        "expires_in": 3600,
                        "token_type": "Bearer",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "access_token": "access-token",
                    "refresh_token": "refresh-token",
                    "expires_in": 3600,
                    "scope": "read:jira-work offline_access",
                    "token_type": "Bearer",
                },
            )
        return httpx.Response(404)

    return handler


def service_with(handler, settings: Settings) -> AtlassianOAuthService:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AtlassianOAuthService(settings, http_client=client)


async def test_authorization_url_uses_discovery_and_dcr() -> None:
    register_calls: list[int] = []
    token_calls: list[str] = []
    service = service_with(
        handler_factory(register_calls, token_calls, "https://mcp.atlassian.com"),
        make_settings(),
    )
    pending = service.new_pending()
    url = await service.build_authorization_url(pending)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)

    assert parsed.netloc == "mcp.atlassian.com"
    assert query["client_id"] == ["dcr-client"]
    assert query["state"] == [pending.state]
    assert query["code_challenge_method"] == ["S256"]
    assert query["resource"] == ["https://mcp.atlassian.com/v2/mcp"]
    assert query["scope"] == ["read:jira-work offline_access"]
    assert register_calls == [1]

    tokens = await service.exchange_code("auth-code", pending)
    assert tokens.access_token == "access-token"
    assert tokens.refresh_token == "refresh-token"
    assert len(register_calls) == 1
    assert any("grant_type=authorization_code" in body for body in token_calls)


async def test_refresh_preserves_refresh_token_when_omitted() -> None:
    service = service_with(
        handler_factory([], [], "https://mcp.atlassian.com"),
        make_settings(),
    )
    pending = service.new_pending()
    tokens = await service.exchange_code("auth-code", pending)
    refreshed = await service.refresh(tokens)

    assert refreshed.access_token == "new-access"
    assert refreshed.refresh_token == "refresh-token"


async def test_registered_client_is_used_without_dcr() -> None:
    register_calls: list[int] = []
    service = service_with(
        handler_factory(register_calls, [], "https://mcp.atlassian.com"),
        make_settings(atlassian_client_id="pre-registered"),
    )
    pending = service.new_pending()
    url = await service.build_authorization_url(pending)

    assert "client_id=pre-registered" in url
    assert register_calls == []


async def test_token_error_is_sanitized() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url) == "https://mcp.atlassian.com/v2/mcp":
            return httpx.Response(
                401,
                headers={
                    "WWW-Authenticate": (
                        'Bearer resource_metadata="https://mcp.atlassian.com/'
                        '.well-known/oauth-protected-resource/v2/mcp"'
                    )
                },
            )
        if request.url.path == "/.well-known/oauth-protected-resource/v2/mcp":
            return httpx.Response(
                200,
                json={
                    "resource": "https://mcp.atlassian.com/v2/mcp",
                    "authorization_servers": ["https://mcp.atlassian.com"],
                },
            )
        if request.url.path == "/.well-known/oauth-authorization-server":
            return httpx.Response(
                200,
                json={
                    "issuer": "https://mcp.atlassian.com",
                    "authorization_endpoint": "https://mcp.atlassian.com/v1/authorize",
                    "token_endpoint": "https://mcp.atlassian.com/v1/token",
                    "registration_endpoint": "https://mcp.atlassian.com/v1/register",
                },
            )
        if request.url.path == "/v1/register":
            return httpx.Response(201, json={"client_id": "dcr-client"})
        if request.url.path == "/v1/token":
            return httpx.Response(
                400,
                json={"error": "invalid_grant", "error_description": "bad code"},
            )
        return httpx.Response(404)

    service = service_with(handler, make_settings())
    pending = service.new_pending()
    with pytest.raises(UpstreamError) as caught:
        await service.exchange_code("auth-code", pending)
    assert "invalid_grant" in str(caught.value)
    assert "access-token" not in str(caught.value)


async def test_issuer_mismatch_is_rejected_except_atlassian_workers_dev() -> None:
    service = service_with(
        handler_factory([], [], "https://evil.example"),
        make_settings(),
    )
    with pytest.raises(UpstreamError):
        await service.discover()

    allowed = service_with(
        handler_factory([], [], "https://tenant.workers.dev"),
        make_settings(),
    )
    assert await allowed.discover() is not None


async def test_protected_resource_mismatch_is_rejected() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                401,
                headers={
                    "WWW-Authenticate": (
                        'Bearer resource_metadata="https://mcp.atlassian.com/'
                        '.well-known/oauth-protected-resource/v2/mcp"'
                    )
                },
            )
        if request.url.path == "/.well-known/oauth-protected-resource/v2/mcp":
            return httpx.Response(
                200,
                json={
                    "resource": "https://mcp.atlassian.com/other",
                    "authorization_servers": ["https://mcp.atlassian.com"],
                },
            )
        return httpx.Response(404)

    service = service_with(handler, make_settings())
    with pytest.raises(UpstreamError):
        await service.discover()
