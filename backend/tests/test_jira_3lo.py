"""Atlassian 3LO authentication and Jira REST adapter tests (mocked HTTP)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.identity.users import UserStore
from code_factory.integrations.atlassian.auth3lo import Atlassian3LOAuthService
from code_factory.integrations.atlassian.rest_adapter import JiraRestAdapter
from code_factory.integrations.errors import (
    IntegrationError,
    IntegrationNotConnected,
    IntegrationPermissionDenied,
    IntegrationRateLimited,
    IntegrationReauthenticationRequired,
    IntegrationResourceNotFound,
    IntegrationSiteSelectionRequired,
    IntegrationUnavailable,
    UpstreamError,
)
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.refresh import TokenRefreshCoordinator
from code_factory.integrations.oauth.token_store import EncryptedTokenStore
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.main import create_app
from code_factory.storage.filesystem import JsonFileStorage
from tests.fakes import FakeReadiness

CLOUD_ONE = "cloud-one"
CLOUD_TWO = "cloud-two"


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "atlassian_auth_mode": "3lo",
        "atlassian_3lo_client_id": "jira-client",
        "atlassian_3lo_client_secret": "jira-secret",
        "atlassian_3lo_scopes": "read:jira-work write:jira-work offline_access",
        "atlassian_redirect_uri": "http://localhost:8000/api/integrations/atlassian/callback",
    }
    values.update(overrides)
    return Settings(**values)


def make_token_store(tmp_path: Path, *, tokens: OAuthTokens | None = None) -> EncryptedTokenStore:
    store = EncryptedTokenStore(
        JsonFileStorage(tmp_path / "storage"), TokenCipher(TokenCipher.generate_key())
    )
    store.set(
        "atlassian_3lo",
        "alice",
        tokens
        or OAuthTokens(
            access_token="jira-access",
            refresh_token="jira-refresh",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        ),
    )
    return store


def auth_service(handler) -> Atlassian3LOAuthService:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Atlassian3LOAuthService(make_settings(), http_client=client)


def token_handler(calls: list[dict], *, rotate: bool = True, error: str | None = None):
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            body = json.loads(request.content.decode())
            calls.append(body)
            if error:
                return httpx.Response(400, json={"error": error})
            if body.get("grant_type") == "refresh_token":
                return httpx.Response(
                    200,
                    json={
                        "access_token": "new-access",
                        "refresh_token": "new-refresh" if rotate else body["refresh_token"],
                        "expires_in": 3600,
                        "scope": "read:jira-work write:jira-work offline_access",
                        "token_type": "Bearer",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "access_token": "first-access",
                    "refresh_token": "first-refresh",
                    "expires_in": 3600,
                    "scope": "read:jira-work write:jira-work offline_access",
                    "token_type": "Bearer",
                },
            )
        if request.url.path == "/oauth/token/accessible-resources":
            assert request.headers["Authorization"] in {
                "Bearer jira-access",
                "Bearer first-access",
                "Bearer new-access",
            }
            return httpx.Response(
                200,
                json=[
                    {
                        "id": CLOUD_ONE,
                        "url": "https://one.atlassian.net",
                        "name": "One",
                        "scopes": ["read:jira-work"],
                    },
                    {
                        "id": CLOUD_TWO,
                        "url": "https://two.atlassian.net",
                        "name": "Two",
                        "scopes": ["read:jira-work"],
                    },
                ],
            )
        if request.url.path == "/oauth/token/revoke":
            return httpx.Response(200, json={})
        return httpx.Response(404)

    return handler


def jira_handler(
    calls: list[tuple[str, str, dict | None]],
    *,
    status_code: int = 200,
    description: object = None,
):
    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else None
        calls.append((request.method, request.url.path, body))
        if status_code != 200:
            return httpx.Response(status_code, json={"errorMessages": ["secret detail"]})
        if request.url.path.endswith("/rest/api/3/issue/ABC-1") and request.method == "GET":
            assert request.headers["Authorization"] in {
                "Bearer jira-access",
                "Bearer first-access",
                "Bearer new-access",
            }
            return httpx.Response(
                200,
                json={
                    "key": "ABC-1",
                    "fields": {
                        "summary": "Add feature",
                        "description": description
                        if description is not None
                        else {
                            "type": "doc",
                            "version": 1,
                            "content": [
                                {
                                    "type": "paragraph",
                                    "content": [{"type": "text", "text": "Details here."}],
                                }
                            ],
                        },
                        "status": {"name": "In Progress"},
                        "priority": {"name": "High"},
                        "issuetype": {"name": "Task"},
                        "assignee": {"displayName": "Alice"},
                        "reporter": {"displayName": "Bob"},
                        "created": "2026-01-01T00:00:00.000+0000",
                        "updated": "2026-01-02T00:00:00.000+0000",
                    },
                },
            )
        if request.url.path.endswith("/rest/api/3/issue/ABC-1/comment"):
            return httpx.Response(201, json={"id": "100"})
        if request.url.path.endswith("/rest/api/3/issue/ABC-1/transitions"):
            if request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "transitions": [
                            {
                                "id": "31",
                                "name": "Move to Review",
                                "to": {"name": "In Review"},
                            }
                        ]
                    },
                )
            return httpx.Response(204)
        return httpx.Response(404)

    return handler


def make_users(tmp_path: Path, *, selected: dict | None = None) -> UserStore:
    users = UserStore(JsonFileStorage(tmp_path / "users"), password_iterations=1_000)
    users.create_local_user("alice", "alice-password")
    metadata: dict[str, object] = {}
    if selected:
        metadata["selected_site"] = selected
    users.update_integration("alice", "atlassian", metadata)
    return users


def make_adapter(
    tmp_path: Path,
    handler,
    *,
    users: UserStore | None = None,
    settings: Settings | None = None,
    tokens: OAuthTokens | None = None,
) -> tuple[JiraRestAdapter, EncryptedTokenStore, Atlassian3LOAuthService]:
    active_settings = settings or make_settings()
    store = make_token_store(tmp_path, tokens=tokens)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    oauth = Atlassian3LOAuthService(active_settings, http_client=client)
    adapter = JiraRestAdapter(
        active_settings,
        oauth,
        store,
        client,
        users=users,
        refresh_coordinator=TokenRefreshCoordinator(store),
    )
    return adapter, store, oauth


async def test_authorization_url_and_code_exchange() -> None:
    calls: list[dict] = []
    oauth = auth_service(token_handler(calls))
    pending = oauth.new_pending()
    url = await oauth.build_authorization_url(pending)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)

    assert parsed.netloc == "auth.atlassian.com"
    assert query["audience"] == ["api.atlassian.com"]
    assert query["client_id"] == ["jira-client"]
    assert query["redirect_uri"] == ["http://localhost:8000/api/integrations/atlassian/callback"]
    assert query["state"] == [pending.state]
    assert query["response_type"] == ["code"]
    assert query["prompt"] == ["consent"]
    assert "offline_access" in query["scope"][0]

    tokens = await oauth.exchange_code("auth-code", pending)
    assert tokens.access_token == "first-access"
    assert tokens.refresh_token == "first-refresh"
    assert calls[0]["grant_type"] == "authorization_code"
    assert calls[0]["client_secret"] == "jira-secret"
    assert calls[0]["code"] == "auth-code"

    refreshed = await oauth.refresh(tokens)
    assert refreshed.access_token == "new-access"
    assert refreshed.refresh_token == "new-refresh"
    assert calls[1]["grant_type"] == "refresh_token"
    assert calls[1]["refresh_token"] == "first-refresh"


async def test_refresh_rotation_persists_new_pair_and_invalid_refresh_requires_reauth(
    tmp_path: Path,
) -> None:
    calls: list[dict] = []
    store = make_token_store(
        tmp_path,
        tokens=OAuthTokens(
            access_token="old",
            refresh_token="rotation-refresh",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        ),
    )
    oauth = auth_service(token_handler(calls))
    coordinator = TokenRefreshCoordinator(store)

    async def fetch() -> str:
        return await coordinator.get_access_token("atlassian_3lo", "alice", oauth)

    results = await asyncio.gather(*(fetch() for _ in range(5)))
    assert results == ["new-access"] * 5
    assert len(calls) == 1
    stored = store.get("atlassian_3lo", "alice")
    assert stored.refresh_token == "new-refresh"

    store.set(
        "atlassian_3lo",
        "alice",
        OAuthTokens(
            access_token="old",
            refresh_token="revoked-refresh",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        ),
    )
    failing = auth_service(token_handler([], error="invalid_grant"))
    with pytest.raises(IntegrationReauthenticationRequired):
        await TokenRefreshCoordinator(store).get_access_token("atlassian_3lo", "alice", failing)
    assert store.get("atlassian_3lo", "alice") is None


async def test_accessible_resources_and_revocation(tmp_path: Path) -> None:
    calls: list[dict] = []
    oauth = auth_service(token_handler(calls))
    sites = await oauth.accessible_resources("jira-access")
    assert [site.cloud_id for site in sites] == [CLOUD_ONE, CLOUD_TWO]
    assert sites[0].url == "https://one.atlassian.net"
    assert sites[1].name == "Two"
    await oauth.revoke("jira-access")


async def test_rest_adapter_issue_comment_and_transitions(tmp_path: Path) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    users = make_users(
        tmp_path,
        selected={"cloud_id": CLOUD_ONE, "url": "https://one.atlassian.net", "name": "One"},
    )
    adapter, _store, _oauth = make_adapter(tmp_path, jira_handler(calls), users=users)

    view = await adapter.find_issue("alice", "ABC-1")
    assert view.status == "In Progress"
    fields = dict(view.fields)
    assert fields["Issue Key"] == "ABC-1"
    assert fields["Summary"] == "Add feature"
    assert fields["Description"] == "Details here."
    assert fields["Issue Type"] == "Task"
    assert fields["Priority"] == "High"
    assert fields["Jira URL"] == "https://one.atlassian.net/browse/ABC-1"
    assert await adapter.issue_status("alice", "ABC-1") == "In Progress"
    assert {call[1] for call in calls if call[0] == "GET"} == {
        f"/ex/jira/{CLOUD_ONE}/rest/api/3/issue/ABC-1"
    }

    comment = await adapter.add_comment("alice", "ABC-1", "Implemented in branch.")
    assert comment.issue_key == "ABC-1"
    assert comment.tool_name == "rest:add_comment"
    comment_call = [c for c in calls if c[1].endswith("/comment")][0]
    assert comment_call[2]["body"]["content"][0]["content"][0]["text"] == ("Implemented in branch.")

    options = await adapter.list_transitions("alice", "ABC-1")
    assert [(o.id, o.name, o.target_status) for o in options] == [
        ("31", "Move to Review", "In Review")
    ]
    by_name = await adapter.transition_issue("alice", "ABC-1", transition_name="Move to Review")
    assert by_name.transition_id == "31"
    by_id = await adapter.transition_issue("alice", "ABC-1", transition_id="31")
    assert by_id.transition_id == "31"
    posts = [c for c in calls if c[0] == "POST" and c[1].endswith("/transitions")]
    assert posts[0][2] == {"transition": {"id": "31"}}
    with pytest.raises(IntegrationError) as missing:
        await adapter.transition_issue("alice", "ABC-1", transition_name="Nonexistent")
    assert missing.value.code == "invalid_transition"


async def test_multi_site_selection_flow(tmp_path: Path) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    users = make_users(tmp_path)
    settings = make_settings()
    token_calls: list[dict] = []
    store = make_token_store(tmp_path)
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: _combined_handler(request, token_calls, calls)
        )
    )
    oauth = Atlassian3LOAuthService(settings, http_client=client)
    adapter = JiraRestAdapter(settings, oauth, store, client, users=users)

    with pytest.raises(IntegrationSiteSelectionRequired):
        await adapter.issue_status("alice", "ABC-1")

    sites = await adapter.list_sites("alice")
    assert len(sites) == 2
    with pytest.raises(IntegrationSiteSelectionRequired):
        await adapter.issue_status("alice", "ABC-1")

    selected = await adapter.select_site("alice", CLOUD_TWO)
    assert selected["selected_site"]["cloud_id"] == CLOUD_TWO
    assert (await adapter.issue_status("alice", "ABC-1")) == "In Progress"
    assert calls[-1][1] == f"/ex/jira/{CLOUD_TWO}/rest/api/3/issue/ABC-1"

    with pytest.raises(IntegrationResourceNotFound):
        await adapter.select_site("alice", "unknown-cloud")


async def _combined_handler(request, token_calls, rest_calls):
    if request.url.path.startswith("/oauth/token"):
        return await token_handler(token_calls)(request)
    return await jira_handler(rest_calls)(request)


async def test_after_connect_auto_selects_single_site(tmp_path: Path) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    token_calls: list[dict] = []
    users = make_users(tmp_path)
    settings = make_settings()
    store = make_token_store(tmp_path)

    async def single_resource_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token/accessible-resources":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": CLOUD_ONE,
                        "url": "https://one.atlassian.net",
                        "name": "One",
                        "scopes": ["read:jira-work"],
                    }
                ],
            )
        return await token_handler(token_calls)(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(single_resource_handler))
    oauth = Atlassian3LOAuthService(settings, http_client=client)
    adapter = JiraRestAdapter(settings, oauth, store, client, users=users)

    metadata = await adapter.after_connect("alice")
    assert metadata["selected_site"]["cloud_id"] == CLOUD_ONE
    assert metadata["account"] == "One"
    assert metadata["last_connected_at"]

    token_calls.clear()
    users_two = make_users(tmp_path / "two")
    client_two = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: _combined_handler(request, token_calls, calls)
        )
    )
    oauth_two = Atlassian3LOAuthService(settings, http_client=client_two)
    store_two = make_token_store(tmp_path / "two")
    adapter_two = JiraRestAdapter(settings, oauth_two, store_two, client_two, users=users_two)
    metadata_two = await adapter_two.after_connect("alice")
    assert metadata_two.get("selected_site") is None
    assert len(metadata_two["sites"]) == 2


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, IntegrationReauthenticationRequired),
        (403, IntegrationPermissionDenied),
        (404, IntegrationResourceNotFound),
        (429, IntegrationRateLimited),
        (503, IntegrationUnavailable),
        (400, UpstreamError),
    ],
)
async def test_rest_error_mapping_and_no_body_leak(
    tmp_path: Path, status_code: int, expected: type[Exception]
) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    users = make_users(
        tmp_path,
        selected={"cloud_id": CLOUD_ONE, "url": "https://one.atlassian.net", "name": "One"},
    )
    adapter, store, _oauth = make_adapter(
        tmp_path, jira_handler(calls, status_code=status_code), users=users
    )
    with pytest.raises(expected) as caught:
        await adapter.find_issue("alice", "ABC-1")
    assert "secret detail" not in str(caught.value)
    if status_code == 401:
        assert store.get("atlassian_3lo", "alice") is None


async def test_disconnect_and_revoke(tmp_path: Path) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    users = make_users(
        tmp_path,
        selected={"cloud_id": CLOUD_ONE, "url": "https://one.atlassian.net", "name": "One"},
    )
    adapter, store, _oauth = make_adapter(tmp_path, jira_handler(calls), users=users)
    await adapter.revoke_and_disconnect("alice")
    assert store.get("atlassian_3lo", "alice") is None
    assert "atlassian" not in users.get_by_id("alice").integrations


async def test_not_connected_and_expired_without_refresh(tmp_path: Path) -> None:
    users = make_users(tmp_path)
    adapter, _store, _oauth = make_adapter(tmp_path, jira_handler([]), users=users)
    # Adapter created with a stored token; delete it to test missing state.
    adapter.disconnect("alice")
    with pytest.raises(IntegrationNotConnected):
        await adapter.find_issue("alice", "ABC-1")


def _remote_3lo_app(tmp_path: Path, *, handler):
    settings = make_settings(
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret",
        token_encryption_key=TokenCipher.generate_key(),
        atlassian_3lo_redirect_uri="http://testserver/api/integrations/atlassian/callback",
    )
    app = create_app(settings)
    # Replace the integration HTTP clients with mocked transports.
    oauth_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    rest_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app.state.atlassian_oauth._http = oauth_client
    app.state.atlassian._http = rest_client
    app.state.llm_readiness = FakeReadiness()
    return app


def test_3lo_routes_connect_site_select_and_disconnect(tmp_path: Path) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    token_calls: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/oauth/token"):
            return await token_handler(token_calls)(request)
        if request.url.path == "/oauth/token/accessible-resources":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": CLOUD_ONE,
                        "url": "https://one.atlassian.net",
                        "name": "One",
                        "scopes": ["read:jira-work"],
                    },
                    {
                        "id": CLOUD_TWO,
                        "url": "https://two.atlassian.net",
                        "name": "Two",
                        "scopes": ["read:jira-work"],
                    },
                ],
            )
        if request.url.path == "/oauth/token/revoke":
            return httpx.Response(200, json={})
        return await jira_handler(calls)(request)

    app = _remote_3lo_app(tmp_path, handler=handler)
    with TestClient(app) as client:
        login = client.post("/api/auth/local-login")
        csrf = login.json()["csrf_token"]
        headers = {"X-CSRF-Token": csrf}

        connect = client.post("/api/integrations/atlassian/connect", headers=headers)
        assert connect.status_code == 200, connect.text
        url = connect.json()["authorization_url"]
        assert url.startswith("https://auth.atlassian.com/authorize?")
        state = parse_qs(urlparse(url).query)["state"][0]

        callback = client.get(
            "/api/integrations/atlassian/callback",
            params={"code": "auth-code", "state": state},
        )
        assert callback.status_code == 200, callback.text
        assert callback.json() == {"provider": "atlassian", "status": "connected"}
        assert client.get("/api/integrations/atlassian/status").json()["status"] == "connected"

        sites = client.get("/api/integrations/atlassian/sites").json()
        assert len(sites["sites"]) == 2
        assert sites["selected_site"] is None

        selected = client.post(
            "/api/integrations/atlassian/sites/select",
            json={"cloud_id": CLOUD_TWO},
            headers=headers,
        )
        assert selected.status_code == 200, selected.text
        assert selected.json()["selected_site"]["cloud_id"] == CLOUD_TWO

        overview = client.get("/api/integrations/overview").json()
        assert overview["jira"]["mode"] == "3lo"
        assert overview["jira"]["selected_site"]["name"] == "Two"
        assert overview["jira"]["last_connected_at"]

        # Jira issue read uses the user's selected site and token.
        issue = client.get("/api/integrations/atlassian/issues/ABC-1")
        assert issue.status_code == 200, issue.text
        labels = {item["label"]: item["value"] for item in issue.json()["fields"]}
        assert labels["Summary"] == "Add feature"

        disconnect = client.post("/api/integrations/atlassian/disconnect", headers=headers)
        assert disconnect.status_code == 200
        assert client.get("/api/integrations/atlassian/status").json()["status"] == (
            "not_connected"
        )
        assert token_calls and token_calls[0]["grant_type"] == "authorization_code"
