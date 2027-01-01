"""Local browser OAuth connect for the MCP tool (loopback listener + exchange)."""

from __future__ import annotations

import asyncio
import json
import socket
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from code_factory.core.config import Settings
from code_factory.integrations.atlassian.oauth import AtlassianOAuthService
from code_factory.integrations.github.oauth import GitHubOAuthService
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.mcp_server.browser_connect import (
    BrowserConnectError,
    LocalBrowserConnector,
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class FakeTokens:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], OAuthTokens] = {}

    def get(self, provider: str, user_key: str) -> OAuthTokens | None:
        return self.data.get((provider, user_key))

    def set(self, provider: str, user_key: str, tokens: OAuthTokens) -> None:
        self.data[(provider, user_key)] = tokens

    def delete(self, provider: str, user_key: str) -> None:
        self.data.pop((provider, user_key), None)

    def exists(self, provider: str, user_key: str) -> bool:
        return (provider, user_key) in self.data


class FakeUsers:
    def __init__(self) -> None:
        self.integrations: dict[str, dict[str, Any]] = {"alice": {}}

    def get_by_id(self, user_key: str) -> Any:
        if user_key not in self.integrations:
            return None
        return SimpleNamespace(integrations=self.integrations[user_key])

    def update_integration(self, user_key: str, provider: str, metadata: dict[str, Any]) -> None:
        self.integrations.setdefault(user_key, {})[provider] = dict(metadata)


class FakeAtlassianAdapter:
    def __init__(self) -> None:
        self.after_connect_calls: list[str] = []

    async def after_connect(self, user_key: str) -> dict[str, Any]:
        self.after_connect_calls.append(user_key)
        return {}


class FakeGitHubAdapter:
    def __init__(self) -> None:
        self.on_connected_calls: list[tuple[str, str]] = []

    async def on_connected(self, user_key: str, user: Any) -> dict[str, Any]:
        self.on_connected_calls.append((user_key, user.login))
        return {}


def atlassian_settings(redirect_uri: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "app_env": "test",
        "atlassian_site_url": "https://example.atlassian.net",
        "atlassian_scopes": "read:jira-work offline_access",
        "atlassian_redirect_uri": redirect_uri,
        "mcp_connect_timeout_seconds": 5.0,
    }
    values.update(overrides)
    return Settings(**values)


def atlassian_http(register_payloads: list[dict[str, Any]]) -> httpx.AsyncClient:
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
            register_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(201, json={"client_id": "dcr-client"})
        if request.url.path == "/v1/token":
            form = parse_qs(request.content.decode("utf-8"))
            assert form["grant_type"] == ["authorization_code"]
            return httpx.Response(
                200,
                json={
                    "access_token": "atlassian-access-secret",
                    "refresh_token": "atlassian-refresh-secret",
                    "expires_in": 3600,
                    "scope": "read:jira-work offline_access",
                    "token_type": "Bearer",
                },
            )
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def github_http(token_requests: list[dict[str, list[str]]]) -> httpx.AsyncClient:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/oauth/access_token":
            token_requests.append(parse_qs(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={"access_token": "github-access-secret", "token_type": "bearer"},
            )
        if request.url.path == "/user":
            return httpx.Response(
                200,
                json={"id": 1, "login": "octocat", "name": "Octo Cat"},
            )
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def make_opener(
    *,
    bad_state_first: bool = False,
    error: str | None = None,
    silent: bool = False,
) -> tuple[Any, list[str], list[asyncio.Task[Any]], list[httpx.Response]]:
    """Fake browser: directly performs the OAuth redirect back to the listener."""
    opened: list[str] = []
    tasks: list[asyncio.Task[Any]] = []
    responses: list[httpx.Response] = []

    def opener(url: str) -> bool:
        opened.append(url)
        if silent:
            return True
        query = parse_qs(urlsplit(url).query)
        state = query["state"][0]
        redirect_uri = query["redirect_uri"][0]

        async def hit(target_state: str, params_code: str | None, params_error: str | None):
            params: dict[str, str] = {"state": target_state}
            if params_error is not None:
                params["error"] = params_error
            else:
                params["code"] = params_code or "auth-code"
            async with httpx.AsyncClient(timeout=5.0) as client:
                return await client.get(redirect_uri, params=params)

        async def simulate() -> None:
            if bad_state_first:
                responses.append(await hit("not-the-state", "auth-code", None))
            responses.append(await hit(state, None if error else "auth-code", error))

        tasks.append(asyncio.get_running_loop().create_task(simulate()))
        return True

    return opener, opened, tasks, responses


def atlassian_state(
    settings: Settings,
    register_payloads: list[dict[str, Any]] | None = None,
) -> tuple[Any, FakeTokens, FakeUsers, FakeAtlassianAdapter]:
    tokens = FakeTokens()
    users = FakeUsers()
    adapter = FakeAtlassianAdapter()
    oauth = AtlassianOAuthService(
        settings,
        http_client=atlassian_http(register_payloads if register_payloads is not None else []),
    )
    state = SimpleNamespace(
        tokens=tokens,
        users=users,
        atlassian_oauth=oauth,
        atlassian=adapter,
        github_oauth=None,
        github=None,
    )
    return state, tokens, users, adapter


async def _drain(tasks: list[asyncio.Task[Any]]) -> None:
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=5.0)


async def test_connect_atlassian_opens_browser_stores_tokens_and_reports_progress() -> None:
    redirect_uri = f"http://127.0.0.1:{_free_port()}/api/integrations/atlassian/callback"
    settings = atlassian_settings(redirect_uri)
    registers: list[dict[str, Any]] = []
    state, tokens, users, adapter = atlassian_state(settings, registers)
    opener, opened, tasks, responses = make_opener()
    connector = LocalBrowserConnector(settings=settings, app_state=state, open_browser=opener)
    progress: list[tuple[float, str]] = []

    async def report(percent: float, message: str) -> None:
        progress.append((percent, message))

    assert connector.supports("atlassian") is True
    assert connector.supports("github") is False
    assert connector.supports("bitbucket") is False

    outcome = await connector.connect("atlassian", user_key="alice", progress=report)
    await _drain(tasks)

    assert outcome.provider == "atlassian"
    assert outcome.connected is True
    assert len(opened) == 1
    query = parse_qs(urlsplit(opened[0]).query)
    assert query["redirect_uri"] == [redirect_uri]
    assert query["code_challenge_method"] == ["S256"]
    assert registers[0]["redirect_uris"] == [redirect_uri]
    stored = tokens.get("atlassian", "alice")
    assert stored is not None
    assert stored.access_token == "atlassian-access-secret"
    assert stored.refresh_token == "atlassian-refresh-secret"
    assert adapter.after_connect_calls == ["alice"]
    metadata = users.integrations["alice"]["atlassian"]
    assert metadata["mode"] == "mcp"
    assert metadata["last_connected_at"]
    messages = [message for _, message in progress]
    assert any("Opening the browser to connect Atlassian" in message for message in messages)
    assert any("Waiting for Atlassian authorization" in message for message in messages)
    assert messages[-1] == "Atlassian connected; continuing launch"
    assert all("atlassian-access-secret" not in message for message in messages)
    assert all("atlassian-refresh-secret" not in message for message in messages)
    assert all("auth-code" not in message for message in messages)
    assert [response.status_code for response in responses] == [200]
    assert "Atlassian connected" in responses[0].text


async def test_connect_atlassian_ignores_wrong_state_then_completes() -> None:
    redirect_uri = f"http://127.0.0.1:{_free_port()}/api/integrations/atlassian/callback"
    settings = atlassian_settings(redirect_uri)
    state, tokens, _, _ = atlassian_state(settings)
    opener, _, tasks, responses = make_opener(bad_state_first=True)
    connector = LocalBrowserConnector(settings=settings, app_state=state, open_browser=opener)

    outcome = await connector.connect("atlassian", user_key="alice")
    await _drain(tasks)

    assert outcome.connected is True
    assert tokens.get("atlassian", "alice") is not None
    assert [response.status_code for response in responses] == [400, 200]
    assert "could not be verified" in responses[0].text


async def test_connect_atlassian_denied_callback_stores_nothing() -> None:
    redirect_uri = f"http://127.0.0.1:{_free_port()}/api/integrations/atlassian/callback"
    settings = atlassian_settings(redirect_uri)
    state, tokens, _, adapter = atlassian_state(settings)
    opener, _, tasks, responses = make_opener(error="access_denied")
    connector = LocalBrowserConnector(settings=settings, app_state=state, open_browser=opener)

    with pytest.raises(BrowserConnectError) as caught:
        await connector.connect("atlassian", user_key="alice")
    await _drain(tasks)

    assert caught.value.code == "oauth_denied"
    assert "denied or cancelled" in caught.value.message
    assert tokens.data == {}
    assert adapter.after_connect_calls == []
    assert responses[0].status_code == 200
    assert "was not connected" in responses[0].text


async def test_connect_times_out_without_callback() -> None:
    redirect_uri = f"http://127.0.0.1:{_free_port()}/api/integrations/atlassian/callback"
    settings = atlassian_settings(redirect_uri)
    state, tokens, _, _ = atlassian_state(settings)
    opener, opened, tasks, _ = make_opener(silent=True)
    connector = LocalBrowserConnector(
        settings=settings,
        app_state=state,
        open_browser=opener,
        timeout_seconds=0.2,
    )

    with pytest.raises(BrowserConnectError) as caught:
        await connector.connect("atlassian", user_key="alice")

    assert caught.value.code == "oauth_connect_timeout"
    assert tokens.data == {}
    assert len(opened) == 1
    assert tasks == []


async def test_connect_falls_back_to_ephemeral_redirect_when_port_is_busy() -> None:
    busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    busy_port = busy.getsockname()[1]
    try:
        settings = atlassian_settings(
            f"http://127.0.0.1:{busy_port}/api/integrations/atlassian/callback"
        )
        registers: list[dict[str, Any]] = []
        state, tokens, _, _ = atlassian_state(settings, registers)
        opener, opened, tasks, responses = make_opener()
        connector = LocalBrowserConnector(settings=settings, app_state=state, open_browser=opener)

        outcome = await connector.connect("atlassian", user_key="alice")
        await _drain(tasks)
    finally:
        busy.close()

    assert outcome.connected is True
    assert tokens.get("atlassian", "alice") is not None
    query = parse_qs(urlsplit(opened[0]).query)
    callback_url = query["redirect_uri"][0]
    assert callback_url.startswith("http://127.0.0.1:")
    assert callback_url.endswith("/api/integrations/atlassian/callback")
    assert f":{busy_port}/" not in callback_url
    assert registers[0]["redirect_uris"] == [callback_url]
    assert responses[0].status_code == 200


async def test_connect_reports_busy_port_for_fixed_redirect_client() -> None:
    busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    busy_port = busy.getsockname()[1]
    try:
        settings = atlassian_settings(
            f"http://127.0.0.1:{busy_port}/api/integrations/atlassian/callback",
            atlassian_client_id="pre-registered",
        )
        state, tokens, _, _ = atlassian_state(settings)
        opener, opened, _, _ = make_opener()
        connector = LocalBrowserConnector(settings=settings, app_state=state, open_browser=opener)

        with pytest.raises(BrowserConnectError) as caught:
            await connector.connect("atlassian", user_key="alice")
    finally:
        busy.close()

    assert caught.value.code == "oauth_redirect_port_unavailable"
    assert str(busy_port) in caught.value.message
    assert opened == []
    assert tokens.data == {}


async def test_connect_rejects_non_loopback_redirect_uri() -> None:
    settings = atlassian_settings("https://factory.example.com/api/integrations/callback")
    state, tokens, _, _ = atlassian_state(settings)
    opener, opened, _, _ = make_opener()
    connector = LocalBrowserConnector(settings=settings, app_state=state, open_browser=opener)

    with pytest.raises(BrowserConnectError) as caught:
        await connector.connect("atlassian", user_key="alice")

    assert caught.value.code == "oauth_connect_unavailable"
    assert "loopback" in caught.value.message
    assert opened == []
    assert tokens.data == {}


async def test_connect_github_stores_tokens_metadata_and_runs_on_connected() -> None:
    redirect_uri = f"http://127.0.0.1:{_free_port()}/api/integrations/github/callback"
    settings = Settings(
        _env_file=None,
        app_env="test",
        github_client_id="gh-client",
        github_client_secret="gh-secret",
        github_redirect_uri=redirect_uri,
        mcp_connect_timeout_seconds=5.0,
    )
    tokens = FakeTokens()
    users = FakeUsers()
    adapter = FakeGitHubAdapter()
    token_requests: list[dict[str, list[str]]] = []
    state = SimpleNamespace(
        tokens=tokens,
        users=users,
        atlassian_oauth=None,
        atlassian=None,
        github_oauth=GitHubOAuthService(settings, http_client=github_http(token_requests)),
        github=adapter,
    )
    opener, opened, tasks, responses = make_opener()
    connector = LocalBrowserConnector(settings=settings, app_state=state, open_browser=opener)

    assert connector.supports("github") is True
    outcome = await connector.connect("github", user_key="alice")
    await _drain(tasks)

    assert outcome.account == "octocat"
    stored = tokens.get("github", "alice")
    assert stored is not None
    assert stored.access_token == "github-access-secret"
    assert token_requests[0]["code"] == ["auth-code"]
    assert token_requests[0]["redirect_uri"] == [redirect_uri]
    assert token_requests[0]["code_verifier"]
    assert adapter.on_connected_calls == [("alice", "octocat")]
    metadata = users.integrations["alice"]["github"]
    assert metadata["mode"] == "oauth_app"
    assert metadata["account"] == "octocat"
    assert metadata["account_name"] == "Octo Cat"
    assert metadata["last_connected_at"]
    assert parse_qs(urlsplit(opened[0]).query)["redirect_uri"] == [redirect_uri]
    assert responses[0].status_code == 200
    assert "GitHub connected" in responses[0].text
