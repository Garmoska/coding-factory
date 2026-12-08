"""GitHub REST repository adapter tests with mocked HTTP."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from code_factory.core.config import Settings
from code_factory.integrations.errors import (
    IntegrationPermissionDenied,
    IntegrationRateLimited,
    IntegrationReauthenticationRequired,
    IntegrationResourceNotFound,
    IntegrationUnavailable,
)
from code_factory.integrations.github.rest_adapter import GitHubRestAdapter
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.token_store import EncryptedTokenStore
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.storage.filesystem import JsonFileStorage


class DummyOAuth:
    async def refresh(self, tokens: OAuthTokens) -> OAuthTokens:
        raise IntegrationReauthenticationRequired("refresh failed")


class RefreshingOAuth(DummyOAuth):
    async def refresh(self, tokens: OAuthTokens) -> OAuthTokens:
        return OAuthTokens(
            access_token="new-token",
            refresh_token=tokens.refresh_token,
            expires_at=None,
        )


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "github_client_id": "client-id",
        "github_client_secret": "client-secret",
        "github_metadata_mode": "rest",
    }
    values.update(overrides)
    return Settings(**values)


def make_adapter(
    tmp_path: Path,
    handler,
    *,
    settings_obj: Settings | None = None,
    oauth=None,
) -> tuple[GitHubRestAdapter, EncryptedTokenStore]:
    storage = JsonFileStorage(tmp_path / "storage")
    store = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    store.set("github", "alice", OAuthTokens(access_token="github-token", expires_at=None))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = GitHubRestAdapter(
        settings_obj or settings(),
        oauth or DummyOAuth(),  # type: ignore[arg-type]
        store,
        client,
    )
    return adapter, store


async def test_list_repositories_follows_pagination(tmp_path: Path) -> None:
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["Authorization"] == "Bearer github-token"
        assert request.headers["Accept"] == "application/vnd.github+json"
        assert request.headers["X-GitHub-Api-Version"] == "2022-11-28"
        if "page=2" in str(request.url):
            return httpx.Response(
                200,
                json=[
                    {
                        "owner": {"login": "octo"},
                        "name": "second",
                        "default_branch": "main",
                        "private": False,
                        "html_url": "https://github.com/octo/second",
                    }
                ],
            )
        return httpx.Response(
            200,
            json=[
                {
                    "owner": {"login": "octo"},
                    "name": "first",
                    "default_branch": "develop",
                    "private": True,
                    "html_url": "https://github.com/octo/first",
                }
            ],
            headers={"Link": '<https://api.github.com/user/repos?page=2>; rel="next"'},
        )

    adapter, _ = make_adapter(tmp_path, handler)
    listed = await adapter.list_repositories("alice")

    assert len(listed.repositories) == 2
    assert listed.repositories[0].full_name == "octo/first"
    assert listed.repositories[0].default_branch == "develop"
    assert listed.repositories[1].full_name == "octo/second"
    assert "affiliation=owner" in seen[0]
    assert "page=2" in seen[1]
    assert listed.tool_name == "rest:/user/repos"


async def test_search_repositories_uses_query(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/search/repositories"
        assert request.url.params["q"] == "org:octo"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "full_name": "octo/repo",
                        "default_branch": "main",
                        "private": False,
                    }
                ]
            },
        )

    adapter, _ = make_adapter(tmp_path, handler)
    listed = await adapter.list_repositories("alice", "org:octo")

    assert listed.repositories[0].full_name == "octo/repo"
    assert listed.tool_name == "rest:search/repositories"


async def test_get_repository_returns_default_branch(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/octo/repo"
        return httpx.Response(
            200,
            json={
                "owner": {"login": "octo"},
                "name": "repo",
                "default_branch": "trunk",
                "private": True,
                "html_url": "https://github.com/octo/repo",
            },
        )

    adapter, _ = make_adapter(tmp_path, handler)
    repository = await adapter.get_repository("alice", "octo", "repo")

    assert repository.full_name == "octo/repo"
    assert repository.default_branch == "trunk"
    assert repository.private is True


async def test_unauthorized_token_is_deleted(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "Bad credentials"})

    adapter, store = make_adapter(tmp_path, handler)
    with pytest.raises(IntegrationReauthenticationRequired):
        await adapter.list_repositories("alice")
    assert store.get("github", "alice") is None


async def test_rate_limit_and_permission_are_distinguished(tmp_path: Path) -> None:
    async def rate_limited(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"X-RateLimit-Remaining": "0"},
            json={"message": "rate limited"},
        )

    async def forbidden(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "forbidden"})

    async def throttled(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"message": "slow down"})

    async def unavailable(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "boom"})

    adapter, _ = make_adapter(tmp_path, rate_limited)
    with pytest.raises(IntegrationRateLimited):
        await adapter.list_repositories("alice")

    adapter, _ = make_adapter(tmp_path, forbidden)
    with pytest.raises(IntegrationPermissionDenied):
        await adapter.list_repositories("alice")

    adapter, _ = make_adapter(tmp_path, throttled)
    with pytest.raises(IntegrationRateLimited):
        await adapter.list_repositories("alice")

    adapter, _ = make_adapter(tmp_path, unavailable)
    with pytest.raises(IntegrationUnavailable):
        await adapter.list_repositories("alice")


async def test_missing_repository_is_not_found(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    adapter, _ = make_adapter(tmp_path, handler)
    with pytest.raises(IntegrationResourceNotFound):
        await adapter.get_repository("alice", "octo", "missing")


async def test_status_and_configuration(tmp_path: Path) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    adapter, store = make_adapter(tmp_path, handler)
    assert await adapter.status("alice") == "connected"
    store.delete("github", "alice")
    assert await adapter.status("alice") == "not_connected"

    mcp_mode = make_adapter(
        tmp_path,
        handler,
        settings_obj=settings(github_metadata_mode="mcp", github_mcp_url="http://x/mcp"),
    )[0]
    assert await mcp_mode.status("alice") == "not_configured"


async def test_expired_token_refreshes_before_request(tmp_path: Path) -> None:
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        return httpx.Response(200, json=[])

    storage = JsonFileStorage(tmp_path / "storage")
    store = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    store.set(
        "github",
        "alice",
        OAuthTokens(
            access_token="expired",
            refresh_token="refresh",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        ),
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = GitHubRestAdapter(settings(), RefreshingOAuth(), store, client)  # type: ignore[arg-type]

    await adapter.list_repositories("alice")

    assert seen == ["Bearer new-token"]
    stored = store.get("github", "alice")
    assert stored is not None
    assert stored.access_token == "new-token"
