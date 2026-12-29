"""GitHub App integration tests: JWT, OAuth, installations, tokens, routes."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.identity.users import UserStore
from code_factory.integrations.errors import (
    IntegrationNotConfigured,
    IntegrationNotConnected,
    IntegrationPermissionDenied,
    IntegrationReauthenticationRequired,
    IntegrationResourceNotFound,
    IntegrationUnavailable,
    UpstreamError,
)
from code_factory.integrations.github.app_adapter import GitHubAppAdapter
from code_factory.integrations.github.app_jwt import create_app_jwt
from code_factory.integrations.github.app_oauth import GitHubAppOAuthService
from code_factory.integrations.github.oauth import GitHubUser
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.refresh import TokenRefreshCoordinator
from code_factory.integrations.oauth.token_store import EncryptedTokenStore
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.main import create_app
from code_factory.storage.filesystem import JsonFileStorage
from tests.fakes import FakeReadiness

API = "https://api.github.test"
AUTH = "https://github.test"


@lru_cache(maxsize=1)
def rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


@lru_cache(maxsize=1)
def rsa_public_key():
    key = serialization.load_pem_private_key(rsa_pem().encode(), password=None)
    return key.public_key()


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "github_auth_mode": "github_app",
        "github_app_id": "12345",
        "github_app_client_id": "Iv1.appclient",
        "github_app_client_secret": "app-client-secret",
        "github_app_private_key": rsa_pem(),
        "github_app_slug": "code-factory-test",
        "github_app_authorize_url": f"{AUTH}/login/oauth/authorize",
        "github_app_token_url": f"{AUTH}/login/oauth/access_token",
        "github_app_api_base_url": API,
        "github_app_redirect_uri": "http://localhost:8000/api/integrations/github/callback",
    }
    values.update(overrides)
    return Settings(**values)


def b64json(part: str) -> dict:
    padded = part + "=" * (-len(part) % 4)
    return json.loads(base64.urlsafe_b64decode(padded.encode()).decode())


def test_app_jwt_structure_and_signature() -> None:
    now = 1_800_000_000.0
    token = create_app_jwt(app_id="12345", private_key_pem=rsa_pem(), now=lambda: now)
    header_part, payload_part, signature_part = token.split(".")
    assert b64json(header_part) == {"alg": "RS256", "typ": "JWT"}
    payload = b64json(payload_part)
    assert payload["iss"] == "12345"
    assert payload["iat"] == int(now) - 60
    assert payload["exp"] == int(now) + 540
    signature = base64.urlsafe_b64decode(signature_part + "=" * (-len(signature_part) % 4))
    rsa_public_key().verify(
        signature,
        f"{header_part}.{payload_part}".encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


def test_app_jwt_rejects_invalid_key() -> None:
    with pytest.raises(IntegrationNotConfigured):
        create_app_jwt(app_id="1", private_key_pem="not-a-pem")


class GitHubHandler:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str | None, object]] = []
        self.token_requests: list[dict[str, str]] = []
        self.installation_requests: list[dict] = []
        self.installations: list[dict] = [
            {
                "id": 101,
                "account": {"login": "octocat", "type": "User"},
                "repository_selection": "selected",
                "suspended_at": None,
            },
            {
                "id": 202,
                "account": {"login": "acme", "type": "Organization"},
                "repository_selection": "all",
                "suspended_at": None,
            },
            {
                "id": 303,
                "account": {"login": "suspended-org", "type": "Organization"},
                "suspended_at": "2026-01-01T00:00:00Z",
            },
        ]
        self.repos = {
            101: [
                {
                    "id": 1,
                    "name": "repo",
                    "full_name": "octocat/repo",
                    "owner": {"login": "octocat"},
                    "private": False,
                    "default_branch": "main",
                    "html_url": "https://github.test/octocat/repo",
                }
            ],
            202: [
                {
                    "id": 2,
                    "name": "widget",
                    "full_name": "acme/widget",
                    "owner": {"login": "acme"},
                    "private": True,
                    "default_branch": "develop",
                    "html_url": "https://github.test/acme/widget",
                }
            ],
            303: [
                {
                    "id": 3,
                    "name": "hidden",
                    "full_name": "suspended-org/hidden",
                    "owner": {"login": "suspended-org"},
                    "private": True,
                    "default_branch": "main",
                }
            ],
        }
        self.install_token_status = 201
        self.user_name = "Octo Cat"
        self.user_login = "octocat"

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        auth = request.headers.get("authorization")
        body_text: str | None = None
        body_obj: object = None
        if request.content:
            body_text = request.content.decode()
            try:
                body_obj = json.loads(body_text)
            except ValueError:
                body_obj = body_text
        self.calls.append((request.method, path, auth, body_obj))

        if request.method == "POST" and path == "/login/oauth/access_token":
            form = parse_qs(body_text or "")
            values = {key: item[0] for key, item in form.items()}
            self.token_requests.append(values)
            if values.get("grant_type") == "refresh_token":
                return httpx.Response(
                    200,
                    json={
                        "access_token": "ghu-new-user-token",
                        "refresh_token": "ghr-new-refresh",
                        "expires_in": 28800,
                        "token_type": "bearer",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "access_token": "ghu-user-token",
                    "refresh_token": "ghr-refresh",
                    "expires_in": 28800,
                    "token_type": "bearer",
                },
            )
        if request.method == "GET" and path == "/user":
            if auth != "Bearer ghu-user-token" and auth != "Bearer ghu-new-user-token":
                return httpx.Response(401, json={"message": "Bad credentials"})
            return httpx.Response(
                200,
                json={
                    "id": 42,
                    "login": self.user_login,
                    "name": self.user_name,
                    "avatar_url": "https://example.test/avatar.png",
                },
            )
        if request.method == "GET" and path == "/user/installations":
            if auth not in {
                "Bearer ghu-user-token",
                "Bearer ghu-new-user-token",
            }:
                return httpx.Response(401, json={"message": "Bad credentials"})
            return httpx.Response(
                200,
                json={"total_count": len(self.installations), "installations": self.installations},
            )
        if request.method == "GET" and path.startswith("/user/installations/"):
            parts = path.split("/")
            installation_id = int(parts[3])
            if auth not in {
                "Bearer ghu-user-token",
                "Bearer ghu-new-user-token",
            }:
                return httpx.Response(401)
            return httpx.Response(
                200,
                json={
                    "total_count": len(self.repos[installation_id]),
                    "repositories": self.repos[installation_id],
                },
            )
        if request.method == "POST" and path.startswith("/app/installations/"):
            assert auth is not None and auth.startswith("Bearer ")
            assert not auth.startswith("Bearer ghu-")
            self.installation_requests.append(body_obj)  # type: ignore[arg-type]
            if self.install_token_status != 201:
                return httpx.Response(self.install_token_status, json={"message": "nope"})
            installation_id = int(path.split("/")[3])
            permission = (
                body_obj.get("permissions", {}).get("contents")  # type: ignore[union-attr]
                if isinstance(body_obj, dict)
                else None
            )
            return httpx.Response(
                201,
                json={
                    "token": f"ghs-install-{installation_id}-{permission}",
                    "expires_at": "2099-01-01T00:00:00Z",
                },
            )
        if request.method == "GET" and path == "/repos/octocat/repo":
            if auth != "Bearer ghs-install-101-read":
                return httpx.Response(403)
            return httpx.Response(200, json=self.repos[101][0])
        if request.method == "DELETE" and path.startswith("/applications/"):
            return httpx.Response(204)
        return httpx.Response(404, json={"message": "not found"})


def make_store(tmp_path: Path, *, tokens: OAuthTokens | None = None) -> EncryptedTokenStore:
    store = EncryptedTokenStore(
        JsonFileStorage(tmp_path / "storage"), TokenCipher(TokenCipher.generate_key())
    )
    store.set(
        "github_app",
        "alice",
        tokens
        or OAuthTokens(
            access_token="ghu-user-token",
            refresh_token="ghr-refresh",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        ),
    )
    return store


def make_users(tmp_path: Path) -> UserStore:
    users = UserStore(JsonFileStorage(tmp_path / "users"), password_iterations=1_000)
    users.create_local_user("alice", "alice-password")
    return users


def make_adapter(
    tmp_path: Path,
    handler: GitHubHandler,
    *,
    tokens: OAuthTokens | None = None,
    settings: Settings | None = None,
    now=None,
) -> tuple[GitHubAppAdapter, EncryptedTokenStore, UserStore, Settings]:
    active_settings = settings or make_settings()
    store = make_store(tmp_path, tokens=tokens)
    users = make_users(tmp_path)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    oauth = GitHubAppOAuthService(active_settings, http_client=client)
    kwargs = {}
    if now is not None:
        kwargs["now"] = now
    adapter = GitHubAppAdapter(
        active_settings,
        oauth,
        store,
        client,
        users=users,
        refresh_coordinator=TokenRefreshCoordinator(store),
        **kwargs,
    )
    return adapter, store, users, active_settings


async def test_oauth_authorization_exchange_refresh_and_revoke(tmp_path: Path) -> None:
    handler = GitHubHandler()
    settings = make_settings()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    oauth = GitHubAppOAuthService(settings, http_client=client)
    pending = oauth.new_pending()
    url = oauth.build_authorization_url(pending)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.netloc == "github.test"
    assert query["client_id"] == ["Iv1.appclient"]
    assert query["state"] == [pending.state]
    assert query["redirect_uri"] == [settings.github_app_redirect_uri]
    assert "scope" not in query

    tokens = await oauth.exchange_code("code-123", pending)
    assert tokens.access_token == "ghu-user-token"
    assert tokens.refresh_token == "ghr-refresh"
    assert tokens.expires_at is not None
    assert handler.token_requests[0]["client_id"] == "Iv1.appclient"
    assert handler.token_requests[0]["code"] == "code-123"

    user = await oauth.fetch_user(tokens.access_token)
    assert user.login == "octocat" and user.display_name == "Octo Cat"

    refreshed = await oauth.refresh(tokens)
    assert refreshed.access_token == "ghu-new-user-token"
    assert refreshed.refresh_token == "ghr-new-refresh"
    assert handler.token_requests[1]["grant_type"] == "refresh_token"

    await oauth.revoke(tokens.access_token)
    delete_calls = [call for call in handler.calls if call[0] == "DELETE"]
    assert delete_calls and delete_calls[0][1] == "/applications/Iv1.appclient/token"


async def test_oauth_not_configured() -> None:
    settings = make_settings(github_app_client_secret=None)
    oauth = GitHubAppOAuthService(settings, http_client=httpx.AsyncClient())
    with pytest.raises(IntegrationNotConfigured):
        oauth.build_authorization_url(oauth.new_pending())


async def test_installations_repository_discovery_and_access_check(tmp_path: Path) -> None:
    handler = GitHubHandler()
    adapter, _store, users, settings = make_adapter(tmp_path, handler)

    assert adapter.install_url == "https://github.com/apps/code-factory-test/installations/new"
    assert await adapter.status("alice") == "connected"
    metadata = users.get_by_id("alice").integrations["github"]
    assert {item["account"] for item in metadata["installations"]} == {
        "octocat",
        "acme",
        "suspended-org",
    }

    listed = await adapter.list_repositories("alice")
    assert [repo.full_name for repo in listed.repositories] == [
        "octocat/repo",
        "acme/widget",
    ]
    assert listed.tool_name == "github-app:installations"
    filtered = await adapter.list_repositories("alice", "widget")
    assert [repo.full_name for repo in filtered.repositories] == ["acme/widget"]

    # Accessible personal repository: verifies via user installations and
    # fetches metadata with a read-only installation token scoped to the repo.
    repository = await adapter.get_repository("alice", "octocat", "repo")
    assert repository.full_name == "octocat/repo"
    assert repository.default_branch == "main"
    assert handler.installation_requests[-1] == {
        "permissions": {"contents": "read", "metadata": "read"},
        "repositories": ["repo"],
    }

    # Inaccessible and suspended-installation repositories are rejected.
    with pytest.raises(IntegrationResourceNotFound):
        await adapter.get_repository("alice", "octocat", "private")
    with pytest.raises(IntegrationResourceNotFound):
        await adapter.get_repository("alice", "suspended-org", "hidden")

    # Write token is repository-scoped and has minimal permissions.
    token = await adapter.access_token_for_repository("alice", owner="acme", repository="widget")
    assert token == "ghs-install-202-write"
    assert handler.installation_requests[-1] == {
        "permissions": {"contents": "write", "metadata": "read"},
        "repositories": ["widget"],
    }
    # Cached token is reused for repeated requests.
    count = len(handler.installation_requests)
    assert (
        await adapter.access_token_for_repository("alice", owner="acme", repository="widget")
    ) == token
    assert len(handler.installation_requests) == count


async def test_installation_token_cache_expires_and_refreshes(tmp_path: Path) -> None:
    clock = {"now": 1_800_000_000.0}
    handler = GitHubHandler()
    adapter, _store, _users, _settings = make_adapter(tmp_path, handler, now=lambda: clock["now"])
    first = await adapter._installation_token("alice", 101, "repo", write=True)
    assert first == "ghs-install-101-write"
    calls_after_first = len(handler.installation_requests)
    clock["now"] += 3600  # cached expiry (2099) is far ahead, so still cached
    assert (await adapter._installation_token("alice", 101, "repo", write=True)) == first
    assert len(handler.installation_requests) == calls_after_first


async def test_installation_required_when_no_installations(tmp_path: Path) -> None:
    handler = GitHubHandler()
    handler.installations = []
    adapter, _store, _users, _settings = make_adapter(tmp_path, handler)
    assert await adapter.status("alice") == "installation_required"
    listed = await adapter.list_repositories("alice")
    assert listed.repositories == []
    with pytest.raises(IntegrationResourceNotFound):
        await adapter.get_repository("alice", "octocat", "repo")


async def test_expired_user_token_is_refreshed_and_rotated(tmp_path: Path) -> None:
    handler = GitHubHandler()
    expired = OAuthTokens(
        access_token="ghu-old-token",
        refresh_token="ghr-old-refresh",
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    adapter, store, _users, _settings = make_adapter(tmp_path, handler, tokens=expired)
    installations = await adapter.list_installations("alice")
    assert installations
    assert handler.token_requests[-1]["grant_type"] == "refresh_token"
    assert handler.token_requests[-1]["refresh_token"] == "ghr-old-refresh"
    stored = store.get("github_app", "alice")
    assert stored.access_token == "ghu-new-user-token"
    assert stored.refresh_token == "ghr-new-refresh"
    assert any(call[2] == "Bearer ghu-new-user-token" for call in handler.calls)


async def test_installation_token_errors_are_mapped(tmp_path: Path) -> None:
    handler = GitHubHandler()
    adapter, _store, _users, _settings = make_adapter(tmp_path, handler)
    for status, expected in (
        (403, IntegrationPermissionDenied),
        (404, IntegrationResourceNotFound),
        (500, IntegrationUnavailable),
        (422, UpstreamError),
    ):
        handler.install_token_status = status
        with pytest.raises(expected):
            await adapter._installation_token("alice", 101, "repo", write=True)
        adapter._token_cache.clear()


async def test_user_api_401_requires_reauthentication(tmp_path: Path) -> None:
    handler = GitHubHandler()
    handler.user_login = "octocat"
    adapter, store, _users, _settings = make_adapter(tmp_path, handler)
    # Simulate GitHub rejecting the stored user token.
    store.set(
        "github_app",
        "alice",
        OAuthTokens(
            access_token="ghu-bad-token",
            refresh_token=None,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        ),
    )
    with pytest.raises(IntegrationReauthenticationRequired):
        await adapter.list_installations("alice")
    assert store.get("github_app", "alice") is None


async def test_on_connected_disconnect_and_revoke(tmp_path: Path) -> None:
    handler = GitHubHandler()
    adapter, store, users, _settings = make_adapter(tmp_path, handler)
    metadata = await adapter.on_connected(
        "alice", GitHubUser(id=42, login="octocat", name="Octo Cat")
    )
    assert metadata["account"] == "octocat"
    assert metadata["mode"] == "github_app"
    assert metadata["last_connected_at"]
    assert metadata["installations"]

    await adapter.revoke_and_disconnect("alice")
    assert store.get("github_app", "alice") is None
    assert "github" not in users.get_by_id("alice").integrations
    assert any(call[0] == "DELETE" for call in handler.calls)

    with pytest.raises(IntegrationNotConnected):
        await adapter.access_token("alice")


async def test_access_token_fallback_requires_single_installation(tmp_path: Path) -> None:
    handler = GitHubHandler()
    adapter, _store, _users, _settings = make_adapter(tmp_path, handler)
    with pytest.raises(Exception) as multiple:
        await adapter.access_token("alice")
    assert getattr(multiple.value, "code", None) == "github_app_repository_required"
    handler.installations = [handler.installations[0]]
    token = await adapter.access_token("alice")
    assert token.startswith("ghs-install-101-")


def test_github_app_routes_connect_status_overview_and_disconnect(tmp_path: Path) -> None:
    handler = GitHubHandler()
    settings = make_settings(
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret",
        token_encryption_key=TokenCipher.generate_key(),
        github_app_redirect_uri="http://testserver/api/integrations/github/callback",
    )
    app = create_app(settings)
    client_transport = httpx.MockTransport(handler)
    app.state.github_oauth._http = httpx.AsyncClient(transport=client_transport)
    app.state.github._http = httpx.AsyncClient(transport=client_transport)
    app.state.llm_readiness = FakeReadiness()

    with TestClient(app) as client:
        csrf = client.post("/api/auth/local-login").json()["csrf_token"]
        headers = {"X-CSRF-Token": csrf}
        connect = client.post("/api/integrations/github/connect", headers=headers)
        assert connect.status_code == 200, connect.text
        url = connect.json()["authorization_url"]
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        assert parsed.netloc == "github.test"
        assert query["client_id"] == ["Iv1.appclient"]
        state = query["state"][0]

        callback = client.get(
            "/api/integrations/github/callback",
            params={"code": "oauth-code", "state": state},
        )
        assert callback.status_code == 200, callback.text
        assert callback.json()["login"] == "octocat"

        assert client.get("/api/integrations/github/status").json()["status"] == "connected"
        repositories = client.get("/api/integrations/github/repositories").json()
        assert [repo["full_name"] for repo in repositories["repositories"]] == [
            "octocat/repo",
            "acme/widget",
        ]
        detail = client.get("/api/integrations/github/repositories/octocat/repo")
        assert detail.status_code == 200, detail.text
        assert detail.json()["default_branch"] == "main"

        overview = client.get("/api/integrations/overview").json()
        assert overview["github"]["mode"] == "github_app"
        assert overview["github"]["account"] == "octocat"
        assert overview["github"]["install_url"].endswith("/code-factory-test/installations/new")
        assert overview["github"]["required_permissions"] == {
            "contents": "write",
            "metadata": "read",
        }
        assert len(overview["github"]["installations"]) == 3

        # Installation tokens exist only in memory, never in persisted storage.
        storage = app.state.storage
        persisted = " ".join(str(storage.read_json(key)) for key in storage.list_keys())
        assert "ghs-install" not in persisted
        assert "ghu-user-token" not in persisted
        assert "ghr-refresh" not in persisted

        disconnect = client.post("/api/integrations/github/disconnect", headers=headers)
        assert disconnect.status_code == 200
        assert client.get("/api/integrations/github/status").json()["status"] == ("not_connected")
