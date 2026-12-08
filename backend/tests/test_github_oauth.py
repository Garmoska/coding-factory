"""GitHub OAuth tests with mocked HTTP."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from code_factory.core.config import Settings
from code_factory.integrations.errors import (
    IntegrationNotConfigured,
    IntegrationReauthenticationRequired,
    IntegrationUnavailable,
    UpstreamError,
)
from code_factory.integrations.github.oauth import GitHubOAuthService
from code_factory.integrations.oauth.tokens import OAuthTokens


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "github_client_id": "client-id",
        "github_client_secret": "client-secret",
        "github_scopes": "read:user public_repo",
    }
    values.update(overrides)
    return Settings(**values)


def token_handler(token_calls: list[str], error: bool = False):
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/oauth/access_token":
            token_calls.append(request.content.decode())
            if error:
                return httpx.Response(
                    200,
                    json={
                        "error": "bad_verification_code",
                        "error_description": "The code passed is incorrect.",
                    },
                )
            if "grant_type=refresh_token" in request.content.decode():
                return httpx.Response(
                    200,
                    json={"access_token": "new-token", "token_type": "bearer"},
                )
            return httpx.Response(
                200,
                json={
                    "access_token": "github-token",
                    "token_type": "bearer",
                    "scope": "read:user public_repo",
                    "refresh_token": "refresh-token",
                    "expires_in": 28800,
                },
            )
        if request.url.path == "/user":
            assert request.headers["Authorization"] == "Bearer github-token"
            return httpx.Response(
                200,
                json={
                    "id": 42,
                    "login": "octocat",
                    "name": "Octo Cat",
                    "avatar_url": "https://example.test/avatar.png",
                },
            )
        return httpx.Response(404)

    return handler


def service_with(handler, settings: Settings) -> GitHubOAuthService:
    return GitHubOAuthService(
        settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


def test_authorization_url_contains_pkce_and_scope() -> None:
    service = service_with(token_handler([]), make_settings())
    pending = service.new_pending()
    parsed = urlparse(service.build_authorization_url(pending))
    query = parse_qs(parsed.query)

    assert parsed.netloc == "github.com"
    assert query["client_id"] == ["client-id"]
    assert query["state"] == [pending.state]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["read:user public_repo"]


async def test_exchange_and_user_lookup() -> None:
    calls: list[str] = []
    service = service_with(token_handler(calls), make_settings())
    pending = service.new_pending()
    tokens = await service.exchange_code("code", pending)
    user = await service.fetch_user(tokens.access_token)

    assert tokens.access_token == "github-token"
    assert tokens.refresh_token == "refresh-token"
    assert tokens.expires_at is not None
    assert user.login == "octocat"
    assert user.display_name == "Octo Cat"
    assert user.no_reply_email == "42+octocat@users.noreply.github.com"
    assert calls and "code_verifier=" in calls[0]


async def test_refresh_preserves_refresh_token() -> None:
    service = service_with(token_handler([]), make_settings())
    current = OAuthTokens(access_token="old", refresh_token="refresh-token")
    refreshed = await service.refresh(current)
    assert refreshed.access_token == "new-token"
    assert refreshed.refresh_token == "refresh-token"


async def test_refresh_without_token_requires_reauth() -> None:
    service = service_with(token_handler([]), make_settings())
    with pytest.raises(IntegrationReauthenticationRequired):
        await service.refresh(OAuthTokens(access_token="old"))


async def test_200_body_error_is_reported_safely() -> None:
    service = service_with(token_handler([], error=True), make_settings())
    pending = service.new_pending()
    with pytest.raises(UpstreamError) as caught:
        await service.exchange_code("code", pending)
    assert "bad_verification_code" in str(caught.value)
    assert "github-token" not in str(caught.value)


async def test_missing_configuration_is_reported() -> None:
    service = service_with(token_handler([]), make_settings(github_client_id=None))
    with pytest.raises(IntegrationNotConfigured):
        service.build_authorization_url(service.new_pending())


async def test_network_error_is_reported() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    service = service_with(handler, make_settings())
    with pytest.raises(IntegrationUnavailable):
        await service.exchange_code("code", service.new_pending())
