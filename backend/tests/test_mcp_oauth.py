"""OAuth store/provider unit tests and full browser-style MCP OAuth flow."""

from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.provider import (
    AuthorizationParams,
    AuthorizeError,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from code_factory.core.config import Settings
from code_factory.identity.users import UserStore
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.pkce import challenge_s256, new_verifier
from code_factory.main import create_app
from code_factory.mcp_server.oauth_provider import CodeFactoryOAuthProvider
from code_factory.mcp_server.oauth_store import McpOAuthStore, RefreshGrantError
from code_factory.storage.filesystem import JsonFileStorage
from tests.fakes import (
    FakeCredentialProvider,
    FakeGitRunner,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
)
from tests.http_server import RunningServer, free_port

RESOURCE = "http://127.0.0.1:8000/mcp"
ISSUER = "http://127.0.0.1:8000"
REDIRECT = "http://127.0.0.1:9999/callback"


class Clock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_store(tmp_path: Path, clock: Clock | None = None) -> McpOAuthStore:
    return McpOAuthStore(
        JsonFileStorage(tmp_path / "storage"),
        access_ttl_seconds=3600,
        refresh_ttl_seconds=86_400,
        code_ttl_seconds=300,
        request_ttl_seconds=900,
        now=clock or time.time,
    )


def make_users(tmp_path: Path) -> UserStore:
    store = UserStore(JsonFileStorage(tmp_path / "users-storage"), password_iterations=1_000)
    store.create_local_user("alice", "alice-password", display_name="Alice")
    store.create_local_user("bob", "bob-password", display_name="Bob")
    return store


def make_provider(tmp_path: Path, clock: Clock | None = None) -> CodeFactoryOAuthProvider:
    store = make_store(tmp_path, clock)
    users = make_users(tmp_path)
    return CodeFactoryOAuthProvider(
        store=store,
        users=users,
        issuer_url=ISSUER,
        resource_url=RESOURCE,
        required_scopes=["mcp:tools"],
        access_ttl_seconds=3600,
        refresh_ttl_seconds=86_400,
        now=clock or time.time,
    )


def make_client(client_id: str = "client-1") -> OAuthClientInformationFull:
    return OAuthClientInformationFull(
        client_id=client_id,
        client_name="Harness",
        redirect_uris=[AnyUrl(REDIRECT)],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
        scope="mcp:tools",
    )


def make_params(**overrides: object) -> AuthorizationParams:
    values: dict[str, object] = {
        "state": "client-state",
        "scopes": ["mcp:tools"],
        "code_challenge": challenge_s256(new_verifier()),
        "redirect_uri": AnyUrl(REDIRECT),
        "redirect_uri_provided_explicitly": True,
        "resource": RESOURCE,
    }
    values.update(overrides)
    return AuthorizationParams.model_validate(values)


async def approve_and_exchange(
    provider: CodeFactoryOAuthProvider,
    client: OAuthClientInformationFull,
    user_id: str = "alice",
) -> OAuthToken:
    params = make_params()
    url = await provider.authorize(client, params)
    request_id = parse_qs(urlparse(url).query)["request_id"][0]
    approved = provider.approve_request(request_id, user_id)
    assert approved is not None
    code = approved["code"]
    auth_code = await provider.load_authorization_code(client, code)
    assert auth_code is not None
    return await provider.exchange_authorization_code(client, auth_code)


# ---- store / provider unit tests -------------------------------------------


async def test_pkce_and_resource_validation(tmp_path: Path) -> None:
    provider = make_provider(tmp_path)
    client = make_client()
    await provider.register_client(client)

    with pytest.raises(AuthorizeError) as bad_pkce:
        await provider.authorize(client, make_params(code_challenge="short"))
    assert bad_pkce.value.error == "invalid_request"

    with pytest.raises(AuthorizeError) as bad_resource:
        await provider.authorize(client, make_params(resource="https://other.example/mcp"))
    assert bad_resource.value.error == "invalid_target"

    with pytest.raises(AuthorizeError) as bad_scope:
        await provider.authorize(client, make_params(scopes=["admin"]))
    assert bad_scope.value.error == "invalid_scope"


async def test_dcr_redirect_uri_restrictions(tmp_path: Path) -> None:
    provider = make_provider(tmp_path)
    insecure = make_client("client-2").model_copy(
        update={"redirect_uris": [AnyUrl("http://evil.example/callback")]}
    )
    with pytest.raises(RegistrationError) as rejected:
        await provider.register_client(insecure)
    assert rejected.value.error == "invalid_redirect_uri"

    fragment = make_client("client-3").model_copy(
        update={"redirect_uris": [AnyUrl("https://good.example/callback#frag")]}
    )
    with pytest.raises(RegistrationError):
        await provider.register_client(fragment)

    public = make_client("client-4").model_copy(
        update={"redirect_uris": [AnyUrl("https://good.example/callback")]}
    )
    await provider.register_client(public)
    assert await provider.get_client("client-4") is not None


async def test_authorization_code_is_single_use_and_pkce_verified_by_sdk(
    tmp_path: Path,
) -> None:
    provider = make_provider(tmp_path)
    client = make_client()
    await provider.register_client(client)
    url = await provider.authorize(client, make_params())
    request_id = parse_qs(urlparse(url).query)["request_id"][0]
    approved = provider.approve_request(request_id, "alice")
    assert approved is not None
    code = approved["code"]

    auth_code = await provider.load_authorization_code(client, code)
    assert auth_code is not None and auth_code.subject == "alice"
    token = await provider.exchange_authorization_code(client, auth_code)
    assert token.access_token and token.refresh_token
    assert token.scope == "mcp:tools"

    # The code cannot be exchanged twice.
    with pytest.raises(TokenError):
        await provider.exchange_authorization_code(client, auth_code)


async def test_authorization_request_is_single_use_and_expires(tmp_path: Path) -> None:
    clock = Clock()
    provider = make_provider(tmp_path, clock)
    client = make_client()
    await provider.register_client(client)
    url = await provider.authorize(client, make_params())
    request_id = parse_qs(urlparse(url).query)["request_id"][0]
    assert provider.approve_request(request_id, "alice") is not None
    assert provider.approve_request(request_id, "alice") is None

    url2 = await provider.authorize(client, make_params())
    request_id2 = parse_qs(urlparse(url2).query)["request_id"][0]
    clock.advance(901)
    assert provider.get_pending_request(request_id2) is None


async def test_access_token_expiry_revocation_and_audience(tmp_path: Path) -> None:
    clock = Clock()
    provider = make_provider(tmp_path, clock)
    client = make_client()
    await provider.register_client(client)
    token = await approve_and_exchange(provider, client)

    loaded = await provider.load_access_token(token.access_token)
    assert loaded is not None
    assert loaded.subject == "alice"
    assert loaded.resource == RESOURCE
    assert loaded.scopes == ["mcp:tools"]

    # Wrong issuer tokens and unknown tokens are rejected.
    assert await provider.load_access_token("unknown-token") is None

    # Token bound to another resource is rejected.
    other = provider._store.issue_token_pair(  # noqa: SLF001 - targeted unit test
        client_id=client.client_id,
        user_id="alice",
        scopes=["mcp:tools"],
        resource="https://other.example/mcp",
    )
    assert await provider.load_access_token(other["access_token"]) is None

    # Disabled user tokens are rejected and re-enabled tokens work again.
    provider._users.set_status("alice", "disabled")  # noqa: SLF001
    assert await provider.load_access_token(token.access_token) is None
    provider._users.set_status("alice", "active")  # noqa: SLF001

    # Expiry.
    clock.advance(3601)
    assert await provider.load_access_token(token.access_token) is None

    # Revocation.
    token2 = await approve_and_exchange(provider, client)
    assert provider._store.revoke_token(token2.access_token) is True  # noqa: SLF001
    assert await provider.load_access_token(token2.access_token) is None
    assert await provider.load_refresh_token(client, token2.refresh_token or "") is None


async def test_refresh_rotation_and_reuse_detection(tmp_path: Path) -> None:
    clock = Clock()
    provider = make_provider(tmp_path, clock)
    client = make_client()
    await provider.register_client(client)
    token = await approve_and_exchange(provider, client)

    refresh = await provider.load_refresh_token(client, token.refresh_token or "")
    assert refresh is not None
    rotated = await provider.exchange_refresh_token(client, refresh, ["mcp:tools"])
    assert rotated.refresh_token != token.refresh_token
    assert rotated.access_token != token.access_token

    # Old access token is still valid until expiry, new refresh works.
    assert await provider.load_access_token(rotated.access_token) is not None
    rotated_refresh = await provider.load_refresh_token(client, rotated.refresh_token or "")
    assert rotated_refresh is not None
    rotated_again = await provider.exchange_refresh_token(client, rotated_refresh, ["mcp:tools"])
    assert rotated_again.refresh_token != rotated.refresh_token

    # Reusing an already-rotated refresh token is rejected and revokes family.
    reused = await provider.load_refresh_token(client, rotated.refresh_token or "")
    assert reused is not None
    with pytest.raises(TokenError) as caught:
        await provider.exchange_refresh_token(client, reused, ["mcp:tools"])
    assert caught.value.error == "invalid_grant"
    assert await provider.load_access_token(rotated_again.access_token) is None
    latest_refresh = await provider.load_refresh_token(client, rotated_again.refresh_token or "")
    assert latest_refresh is None


async def test_refresh_token_cannot_be_used_by_another_client(tmp_path: Path) -> None:
    provider = make_provider(tmp_path)
    client = make_client("client-a")
    other = make_client("client-b")
    await provider.register_client(client)
    await provider.register_client(other)
    token = await approve_and_exchange(provider, client)
    assert await provider.load_refresh_token(other, token.refresh_token or "") is None


async def test_user_isolation_of_authorizations_and_revocation(tmp_path: Path) -> None:
    provider = make_provider(tmp_path)
    client = make_client()
    await provider.register_client(client)
    alice_token = await approve_and_exchange(provider, client, "alice")
    bob_token = await approve_and_exchange(provider, client, "bob")

    alice_list = provider.list_authorizations("alice")
    bob_list = provider.list_authorizations("bob")
    assert len(alice_list) == 1 and len(bob_list) == 1
    assert alice_list[0]["id"] != bob_list[0]["id"]
    assert "token" not in str(alice_list).lower()

    bob_family = bob_list[0]["id"]
    assert provider.revoke_family_for_user("alice", bob_family) is False
    assert await provider.load_access_token(bob_token.access_token) is not None
    assert provider.revoke_family_for_user("bob", bob_family) is True
    assert await provider.load_access_token(bob_token.access_token) is None
    # Alice's token is unaffected by Bob's revocation.
    assert await provider.load_access_token(alice_token.access_token) is not None


def test_store_hashes_tokens_at_rest(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    store = McpOAuthStore(
        storage,
        access_ttl_seconds=3600,
        refresh_ttl_seconds=86_400,
        code_ttl_seconds=300,
        request_ttl_seconds=900,
    )
    issued = store.issue_token_pair(
        client_id="c", user_id="alice", scopes=["mcp:tools"], resource=RESOURCE
    )
    raw = " ".join(
        str(storage.read_json(key)) for key in storage.list_keys() if key.startswith("mcp_oauth/")
    )
    assert issued["access_token"] not in raw
    assert issued["refresh_token"] not in raw
    assert "mcp_oauth/access/" in " ".join(storage.list_keys())


def test_refresh_grant_error_flags_reuse(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    issued = store.issue_token_pair(
        client_id="c", user_id="alice", scopes=["mcp:tools"], resource=RESOURCE
    )
    store.rotate_refresh(refresh_token=issued["refresh_token"], client_id="c", scopes=None)
    with pytest.raises(RefreshGrantError) as caught:
        store.rotate_refresh(refresh_token=issued["refresh_token"], client_id="c", scopes=None)
    assert caught.value.reuse_detected is True


# ---- full browser flow over real HTTP --------------------------------------


def build_remote_app(tmp_path: Path, port: int):
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
        mcp_public_base_url=f"http://127.0.0.1:{port}",
        mcp_auth_enabled=True,
        local_accounts_enabled=True,
        local_login_one_click_enabled=False,
    )
    app = create_app(
        settings,
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        jira_issue_status=FakeJiraIssueStatus(),
        jira_issue_details=FakeJiraIssueDetails(),
    )
    app.state.llm_readiness = FakeReadiness()
    app.state.users.create_local_user("alice", "alice-password-123", display_name="Alice")
    app.state.users.create_local_user("bob", "bob-password-123", display_name="Bob")
    return app


def _register(client: httpx.Client) -> dict[str, str]:
    response = client.post(
        "/register",
        json={
            "client_name": "Test Harness",
            "redirect_uris": [REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": "mcp:tools",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return {
        "client_id": body["client_id"],
        "client_secret": body["client_secret"],
    }


def _authorize_browser(
    client: httpx.Client,
    *,
    registered: dict[str, str],
    username: str,
    password: str,
    verifier: str | None = None,
) -> tuple[str, str, str]:
    """Run /authorize -> login -> consent and return (code, state, verifier)."""
    code_verifier = verifier or new_verifier()
    state = "client-state-123"
    response = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": registered["client_id"],
            "redirect_uri": REDIRECT,
            "state": state,
            "code_challenge": challenge_s256(code_verifier),
            "code_challenge_method": "S256",
            "scope": "mcp:tools",
            "resource": f"{client.base_url}/mcp",
        },
    )
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert "/oauth/authorize?request_id=" in location
    request_id = parse_qs(urlparse(location).query)["request_id"][0]

    page = client.get(f"/oauth/authorize?request_id={request_id}")
    assert page.status_code == 200
    if "Sign in to authorize" in page.text:
        login = client.post(
            "/oauth/authorize/login",
            data={
                "request_id": request_id,
                "username": username,
                "password": password,
            },
        )
        assert login.status_code == 303, login.text
        consent = client.get(f"/oauth/authorize?request_id={request_id}")
    else:
        consent = page
    assert consent.status_code == 200
    assert "Test Harness" in consent.text
    match = re.search(r'name="csrf_token" value="([^"]+)"', consent.text)
    assert match is not None
    csrf = match.group(1)

    decision = client.post(
        "/oauth/authorize/decision",
        data={"request_id": request_id, "csrf_token": csrf, "decision": "approve"},
    )
    assert decision.status_code == 302, decision.text
    callback = urlparse(decision.headers["location"])
    assert callback.scheme == "http" and callback.netloc == "127.0.0.1:9999"
    callback_query = parse_qs(callback.query)
    assert callback_query["state"] == [state]
    return callback_query["code"][0], state, code_verifier


def _exchange_code(
    client: httpx.Client,
    *,
    registered: dict[str, str],
    code: str,
    verifier: str,
) -> dict[str, object]:
    response = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": registered["client_id"],
            "client_secret": registered.get("client_secret", ""),
            "code_verifier": verifier,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_discovery_metadata_and_401_challenge(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as client:
            prm = client.get("/.well-known/oauth-protected-resource/mcp")
            assert prm.status_code == 200
            assert prm.json()["resource"] == f"{server.base_url}/mcp"
            assert [url.rstrip("/") for url in prm.json()["authorization_servers"]] == [
                server.base_url
            ]
            assert prm.json()["scopes_supported"] == ["mcp:tools"]

            asm = client.get("/.well-known/oauth-authorization-server")
            assert asm.status_code == 200
            body = asm.json()
            assert body["issuer"].rstrip("/") == server.base_url
            assert body["authorization_endpoint"] == f"{server.base_url}/authorize"
            assert body["token_endpoint"] == f"{server.base_url}/token"
            assert body["registration_endpoint"] == f"{server.base_url}/register"
            assert body["revocation_endpoint"] == f"{server.base_url}/revoke"
            assert "S256" in body["code_challenge_methods_supported"]

            challenge = client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "test", "version": "1"},
                    },
                },
                headers={"Accept": "application/json, text/event-stream"},
            )
            assert challenge.status_code == 401
            header = challenge.headers["www-authenticate"]
            assert header.startswith("Bearer ")
            assert (
                f'resource_metadata="{server.base_url}/.well-known/oauth-protected-resource/mcp"'
                in header
            )

            # Invalid bearer token is rejected with a challenge.
            bad = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": "Bearer not-a-real-token",
                },
            )
            assert bad.status_code == 401
            assert "resource_metadata" in bad.headers["www-authenticate"]


async def test_full_browser_oauth_flow_and_mcp_tool_call(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as browser:
            registered = _register(browser)
            code, _state, verifier = _authorize_browser(
                browser,
                registered=registered,
                username="alice",
                password="alice-password-123",
            )
            tokens = _exchange_code(browser, registered=registered, code=code, verifier=verifier)
            assert tokens["token_type"] == "Bearer"
            assert tokens["access_token"]
            assert tokens["refresh_token"]
            assert tokens["scope"] == "mcp:tools"
            assert "test-secret" not in str(tokens)

        # Use the issued token with the official MCP Streamable HTTP client.
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        async with httpx.AsyncClient() as _:
            from mcp.client.streamable_http import create_mcp_http_client

            http_client = create_mcp_http_client(headers=headers)
            async with http_client:
                async with streamable_http_client(
                    f"{server.base_url}/mcp", http_client=http_client
                ) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        init = await session.initialize()
                        assert init.server_info.name == "code-factory"
                        tools = await session.list_tools()
                        assert [tool.name for tool in tools.tools] == ["create_from_ticket"]
                        result = await session.call_tool(
                            "create_from_ticket",
                            {"ticket": "ABC-1", "repository": "org/repo"},
                        )
                        assert result.is_error is False, result.content
                        body = result.structured_content
                        assert body is not None
                        assert body["ok"] is True
                        assert body["execution_id"]
                        execution_id = body["execution_id"]

        # Execution is owned by the authenticated user (alice), not by Bob.
        assert [r.execution_id for r in app.state.executions.list_for_user("alice")] == [
            execution_id
        ]
        assert app.state.executions.list_for_user("bob") == []
        app.state.executions.cancel("alice", execution_id)

        # Bob can also authenticate independently and gets his own execution.
        with httpx.Client(base_url=server.base_url) as browser:
            registered_b = _register(browser)
            code_b, _state_b, verifier_b = _authorize_browser(
                browser,
                registered=registered_b,
                username="bob",
                password="bob-password-123",
            )
            tokens_b = _exchange_code(
                browser, registered=registered_b, code=code_b, verifier=verifier_b
            )
        http_client_b = create_mcp_http_client(
            headers={"Authorization": f"Bearer {tokens_b['access_token']}"}
        )
        async with http_client_b:
            async with streamable_http_client(
                f"{server.base_url}/mcp", http_client=http_client_b
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result_b = await session.call_tool(
                        "create_from_ticket",
                        {"ticket": "ABC-2", "repository": "org/repo"},
                    )
                    assert result_b.is_error is False
                    execution_b = result_b.structured_content["execution_id"]
        assert [r.execution_id for r in app.state.executions.list_for_user("bob")] == [execution_b]
        app.state.executions.cancel("bob", execution_b)


def test_login_consent_csrf_and_deny_paths(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as browser:
            registered = _register(browser)
            verifier = new_verifier()
            response = browser.get(
                "/authorize",
                params={
                    "response_type": "code",
                    "client_id": registered["client_id"],
                    "redirect_uri": REDIRECT,
                    "state": "s1",
                    "code_challenge": challenge_s256(verifier),
                    "code_challenge_method": "S256",
                    "scope": "mcp:tools",
                    "resource": f"{server.base_url}/mcp",
                },
            )
            request_id = parse_qs(urlparse(response.headers["location"]).query)["request_id"][0]

            # Wrong password stays on the login page.
            bad_login = browser.post(
                "/oauth/authorize/login",
                data={
                    "request_id": request_id,
                    "username": "alice",
                    "password": "wrong-password",
                },
            )
            assert bad_login.status_code == 401
            assert "Invalid username or password" in bad_login.text

            login = browser.post(
                "/oauth/authorize/login",
                data={
                    "request_id": request_id,
                    "username": "alice",
                    "password": "alice-password-123",
                },
            )
            assert login.status_code == 303

            # Missing CSRF is rejected.
            missing_csrf = browser.post(
                "/oauth/authorize/decision",
                data={"request_id": request_id, "decision": "approve"},
            )
            assert missing_csrf.status_code == 403
            assert missing_csrf.json()["error"]["code"] == "csrf_failed"

            consent = browser.get(f"/oauth/authorize?request_id={request_id}")
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', consent.text).group(1)
            denied = browser.post(
                "/oauth/authorize/decision",
                data={"request_id": request_id, "csrf_token": csrf, "decision": "deny"},
            )
            assert denied.status_code == 302
            query = parse_qs(urlparse(denied.headers["location"]).query)
            assert query["error"] == ["access_denied"]
            assert query["state"] == ["s1"]
            assert "code" not in query

            # The denied request is consumed and cannot be approved later.
            again = browser.post(
                "/oauth/authorize/decision",
                data={"request_id": request_id, "csrf_token": csrf, "decision": "approve"},
            )
            assert again.status_code == 400


def test_pkce_is_required_when_exchanging_code(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as browser:
            registered = _register(browser)
            code, _state, _verifier = _authorize_browser(
                browser,
                registered=registered,
                username="alice",
                password="alice-password-123",
            )
            # Wrong verifier fails.
            bad = browser.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": REDIRECT,
                    "client_id": registered["client_id"],
                    "client_secret": registered["client_secret"],
                    "code_verifier": new_verifier(),
                },
            )
            assert bad.status_code == 400
            assert bad.json()["error"] == "invalid_grant"


def test_refresh_revocation_and_expired_tokens_over_http(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as browser:
            registered = _register(browser)
            code, _state, verifier = _authorize_browser(
                browser,
                registered=registered,
                username="alice",
                password="alice-password-123",
            )
            tokens = _exchange_code(browser, registered=registered, code=code, verifier=verifier)
            refreshed = browser.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tokens["refresh_token"],
                    "client_id": registered["client_id"],
                    "client_secret": registered["client_secret"],
                },
            )
            assert refreshed.status_code == 200, refreshed.text
            new_tokens = refreshed.json()
            assert new_tokens["refresh_token"] != tokens["refresh_token"]

            # Reusing the old refresh token is rejected and revokes the family.
            reuse = browser.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tokens["refresh_token"],
                    "client_id": registered["client_id"],
                    "client_secret": registered["client_secret"],
                },
            )
            assert reuse.status_code == 400
            assert reuse.json()["error"] == "invalid_grant"

            # Revoked family access token is rejected at /mcp.
            revoked_call = browser.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {new_tokens['access_token']}",
                },
            )
            assert revoked_call.status_code == 401

            # Fresh tokens revoke explicitly via the revocation endpoint.
            code2, _state2, verifier2 = _authorize_browser(
                browser,
                registered=registered,
                username="alice",
                password="alice-password-123",
            )
            tokens2 = _exchange_code(browser, registered=registered, code=code2, verifier=verifier2)
            revoke = browser.post(
                "/revoke",
                data={
                    "token": tokens2["access_token"],
                    "token_type_hint": "access_token",
                    "client_id": registered["client_id"],
                    "client_secret": registered["client_secret"],
                },
            )
            assert revoke.status_code == 200
            after = browser.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {tokens2['access_token']}",
                },
            )
            assert after.status_code == 401

            # Expired access token is rejected.
            code3, _state3, verifier3 = _authorize_browser(
                browser,
                registered=registered,
                username="alice",
                password="alice-password-123",
            )
            tokens3 = _exchange_code(browser, registered=registered, code=code3, verifier=verifier3)
            store = app.state.mcp_oauth_store
            provider = app.state.mcp_oauth_provider
            original_now = store._now
            original_provider_now = provider._now
            store._now = lambda: time.time() + 7200
            provider._now = lambda: time.time() + 7200
            try:
                expired = browser.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={
                        "Accept": "application/json, text/event-stream",
                        "Authorization": f"Bearer {tokens3['access_token']}",
                    },
                )
                assert expired.status_code == 401
            finally:
                store._now = original_now
                provider._now = original_provider_now


def test_authorization_management_api_cross_user_isolation(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as alice:
            registered = _register(alice)
            code, _state, verifier = _authorize_browser(
                alice,
                registered=registered,
                username="alice",
                password="alice-password-123",
            )
            _exchange_code(alice, registered=registered, code=code, verifier=verifier)
            session = alice.get("/api/auth/session").json()
            csrf = session["csrf_token"]
            auths = alice.get("/api/mcp/authorizations").json()
            assert auths["oauth_enabled"] is True
            assert len(auths["authorizations"]) == 1
            family_id = auths["authorizations"][0]["id"]
            assert "access_token" not in str(auths)

        with httpx.Client(base_url=server.base_url) as bob:
            code_b, _state_b, verifier_b = _authorize_browser(
                bob,
                registered=registered,
                username="bob",
                password="bob-password-123",
            )
            _exchange_code(bob, registered=registered, code=code_b, verifier=verifier_b)
            bob_list = bob.get("/api/mcp/authorizations").json()["authorizations"]
            assert len(bob_list) == 1
            assert bob_list[0]["id"] != family_id
            bob_csrf = bob.get("/api/auth/session").json()["csrf_token"]
            # Bob cannot revoke Alice's connection.
            denied = bob.post(
                f"/api/mcp/authorizations/{family_id}/revoke",
                headers={"X-CSRF-Token": bob_csrf},
            )
            assert denied.status_code == 404

        with httpx.Client(base_url=server.base_url) as alice:
            # Fresh login session for CSRF-protected management call.
            login = alice.post(
                "/api/auth/account-login",
                json={"username": "alice", "password": "alice-password-123"},
            )
            assert login.status_code == 200, login.text
            csrf = login.json()["csrf_token"]
            revoked = alice.post(
                f"/api/mcp/authorizations/{family_id}/revoke",
                headers={"X-CSRF-Token": csrf},
            )
            assert revoked.status_code == 200
            assert revoked.json()["revoked"] is True
