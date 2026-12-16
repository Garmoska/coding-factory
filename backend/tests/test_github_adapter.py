"""GitHub MCP repository adapter tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from code_factory.core.config import Settings
from code_factory.integrations.errors import (
    IntegrationNotConfigured,
    IntegrationReauthenticationRequired,
    IntegrationUnavailable,
)
from code_factory.integrations.github.adapter import GitHubMcpAdapter
from code_factory.integrations.github.oauth import GitHubUser
from code_factory.integrations.mcp.tools import McpToolSelectionError
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.token_store import EncryptedTokenStore
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.storage.filesystem import JsonFileStorage
from tests.fakes import FakeMcpClient, FakeMcpFactory, result, tool

LIST_SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
}
REPO_SCHEMA = {
    "type": "object",
    "properties": {"owner": {"type": "string"}, "repo": {"type": "string"}},
    "required": ["owner", "repo"],
}


class DummyOAuth:
    def __init__(self) -> None:
        self.user_calls = 0

    async def fetch_user(self, token: str) -> GitHubUser:
        self.user_calls += 1
        return GitHubUser(id=7, login="octocat")

    async def refresh(self, tokens: OAuthTokens) -> OAuthTokens:
        raise IntegrationReauthenticationRequired("refresh failed")


class RefreshingOAuth(DummyOAuth):
    async def refresh(self, tokens: OAuthTokens) -> OAuthTokens:
        return OAuthTokens(
            access_token="new-github",
            refresh_token=tokens.refresh_token,
            expires_at=None,
        )


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "github_client_id": "client-id",
        "github_client_secret": "client-secret",
        "github_metadata_mode": "mcp",
        "github_mcp_url": "http://127.0.0.1:8082/mcp",
    }
    values.update(overrides)
    return Settings(**values)


def make_adapter(
    tmp_path: Path,
    *,
    tools: list,
    responses: dict,
    settings_obj: Settings | None = None,
) -> tuple[GitHubMcpAdapter, FakeMcpFactory, EncryptedTokenStore, DummyOAuth]:
    storage = JsonFileStorage(tmp_path / "storage")
    store = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    store.set("github", "alice", OAuthTokens(access_token="github-token", expires_at=None))
    factory = FakeMcpFactory(FakeMcpClient(tools, responses))
    oauth = DummyOAuth()
    adapter = GitHubMcpAdapter(
        settings_obj or settings(),
        oauth,  # type: ignore[arg-type]
        store,
        factory,
    )
    return adapter, factory, store, oauth


async def test_list_repositories_uses_user_query(tmp_path: Path) -> None:
    adapter, factory, _, oauth = make_adapter(
        tmp_path,
        tools=[tool("search_repositories", "Search repositories", LIST_SCHEMA)],
        responses={
            "search_repositories": result(
                "search_repositories",
                structured={
                    "items": [
                        {
                            "full_name": "octo/repo",
                            "default_branch": "main",
                            "private": False,
                        }
                    ]
                },
            )
        },
    )

    listed = await adapter.list_repositories("alice")

    assert oauth.user_calls == 1
    assert factory.client.calls == [("search_repositories", {"query": "user:octocat"})]
    assert listed.repositories[0].full_name == "octo/repo"
    assert listed.repositories[0].default_branch == "main"
    url, headers = factory.requests[0]
    assert url == "http://127.0.0.1:8082/mcp"
    assert headers == {
        "Authorization": "Bearer github-token",
        "X-MCP-Readonly": "true",
    }


async def test_explicit_query_skips_user_lookup(tmp_path: Path) -> None:
    adapter, factory, _, oauth = make_adapter(
        tmp_path,
        tools=[tool("search_repositories", "Search repositories", LIST_SCHEMA)],
        responses={"search_repositories": result("search_repositories", structured={"items": []})},
    )
    await adapter.list_repositories("alice", "org:octo")
    assert oauth.user_calls == 0
    assert factory.client.calls == [("search_repositories", {"query": "org:octo"})]


async def test_get_repository_maps_default_branch(tmp_path: Path) -> None:
    adapter, factory, _, _ = make_adapter(
        tmp_path,
        tools=[tool("get_repository", "Get repository metadata", REPO_SCHEMA)],
        responses={
            "get_repository": result(
                "get_repository",
                structured={
                    "owner": {"login": "octo"},
                    "name": "repo",
                    "default_branch": "develop",
                    "private": True,
                    "html_url": "https://github.com/octo/repo",
                },
            )
        },
    )

    repository = await adapter.get_repository("alice", "octo", "repo")

    assert factory.client.calls == [("get_repository", {"owner": "octo", "repo": "repo"})]
    assert repository.full_name == "octo/repo"
    assert repository.default_branch == "develop"
    assert repository.private is True


async def test_get_repository_falls_back_to_search(tmp_path: Path) -> None:
    adapter, factory, _, _ = make_adapter(
        tmp_path,
        tools=[tool("search_repositories", "Search repositories", LIST_SCHEMA)],
        responses={
            "search_repositories": result(
                "search_repositories",
                structured={
                    "items": [
                        {
                            "full_name": "octo/repo",
                            "default_branch": "main",
                            "private": False,
                        }
                    ]
                },
            )
        },
    )

    repository = await adapter.get_repository("alice", "octo", "repo")

    assert factory.client.calls == [("search_repositories", {"query": "repo:octo/repo"})]
    assert repository.full_name == "octo/repo"


async def test_list_repositories_does_not_use_get_tool(tmp_path: Path) -> None:
    adapter, _, _, _ = make_adapter(
        tmp_path,
        tools=[tool("get_repository", "Get repository metadata", REPO_SCHEMA)],
        responses={},
    )
    with pytest.raises(McpToolSelectionError):
        await adapter.list_repositories("alice", "org:octo")


async def test_list_repositories_parses_text_json(tmp_path: Path) -> None:
    adapter, _, _, _ = make_adapter(
        tmp_path,
        tools=[tool("search_repositories", "Search repositories", LIST_SCHEMA)],
        responses={
            "search_repositories": result(
                "search_repositories",
                text='{"items": [{"full_name": "octo/repo", "default_branch": "main"}]}',
            )
        },
    )
    listed = await adapter.list_repositories("alice", "org:octo")
    assert listed.repositories[0].full_name == "octo/repo"
    assert listed.repositories[0].default_branch == "main"


async def test_no_repository_tool_is_rejected(tmp_path: Path) -> None:
    adapter, _, _, _ = make_adapter(
        tmp_path,
        tools=[tool("create_branch", "Create a branch", REPO_SCHEMA)],
        responses={},
    )
    with pytest.raises(McpToolSelectionError):
        await adapter.get_repository("alice", "octo", "repo")


async def test_status_not_connected_and_configured(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    store = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    adapter = GitHubMcpAdapter(
        settings(),
        DummyOAuth(),  # type: ignore[arg-type]
        store,
        FakeMcpFactory(FakeMcpClient([], {})),
    )
    assert await adapter.status("alice") == "not_connected"
    store.set("github", "alice", OAuthTokens(access_token="token", expires_at=None))
    assert await adapter.status("alice") == "connected"


async def test_missing_configuration_is_reported(tmp_path: Path) -> None:
    adapter, _, _, _ = make_adapter(
        tmp_path,
        tools=[],
        responses={},
        settings_obj=settings(github_mcp_url=None),
    )
    assert await adapter.status("alice") == "not_configured"
    with pytest.raises(IntegrationNotConfigured):
        await adapter.list_repositories("alice")


async def test_expired_token_refreshes_and_uses_new_token(tmp_path: Path) -> None:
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
    factory = FakeMcpFactory(
        FakeMcpClient(
            [tool("search_repositories", "Search repositories", LIST_SCHEMA)],
            {"search_repositories": result("search_repositories", structured={"items": []})},
        )
    )
    adapter = GitHubMcpAdapter(
        settings(),
        RefreshingOAuth(),  # type: ignore[arg-type]
        store,
        factory,
    )

    await adapter.list_repositories("alice", "org:octo")

    stored = store.get("github", "alice")
    assert stored is not None
    assert stored.access_token == "new-github"
    assert factory.requests[0][1]["Authorization"] == "Bearer new-github"


async def test_expired_token_with_failed_refresh_requires_reauth(tmp_path: Path) -> None:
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
    adapter = GitHubMcpAdapter(
        settings(),
        DummyOAuth(),  # type: ignore[arg-type]
        store,
        FakeMcpFactory(FakeMcpClient([], {})),
    )
    with pytest.raises(IntegrationReauthenticationRequired):
        await adapter.list_repositories("alice")
    assert store.get("github", "alice") is None


class RetryableOAuth(DummyOAuth):
    async def refresh(self, tokens: OAuthTokens) -> OAuthTokens:
        raise IntegrationUnavailable("temporary outage")


async def test_expired_token_preserves_bundle_after_retryable_refresh_failure(
    tmp_path: Path,
) -> None:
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
    adapter = GitHubMcpAdapter(
        settings(),
        RetryableOAuth(),  # type: ignore[arg-type]
        store,
        FakeMcpFactory(FakeMcpClient([], {})),
    )

    with pytest.raises(IntegrationUnavailable):
        await adapter.list_repositories("alice")
    stored = store.get("github", "alice")
    assert stored is not None
    assert stored.refresh_token == "refresh"
