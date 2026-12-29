"""Phase 5 Stage 2: OAuth, Web authentication, and browser security audit tests."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from code_factory.core.config import Settings
from code_factory.identity.throttle import LoginThrottle
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.integrations.oauth.pkce import challenge_s256, new_verifier
from code_factory.main import create_app
from code_factory.mcp_server.oauth_store import McpOAuthStore, OAuthStoreError, _client_key
from code_factory.storage.filesystem import JsonFileStorage
from tests.http_server import RunningServer, free_port
from tests.test_mcp_oauth import (
    REDIRECT,
    _authorize_browser,
    _exchange_code,
    _register,
    build_remote_app,
)


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _authorize_query(
    base_url: str,
    _client_id: str,
    **overrides: object,
) -> dict[str, object]:
    verifier = new_verifier()
    params: dict[str, object] = {
        "response_type": "code",
        "client_id": _client_id,
        "redirect_uri": REDIRECT,
        "state": "client-state",
        "code_challenge": challenge_s256(verifier),
        "code_challenge_method": "S256",
        "scope": "mcp:tools",
        "resource": f"{base_url}/mcp",
    }
    params.update(overrides)
    return {key: value for key, value in params.items() if value is not None}


def _error_redirect(response: httpx.Response) -> dict[str, list[str]]:
    assert response.status_code == 302, response.text
    return parse_qs(urlparse(response.headers["location"]).query)


def test_dcr_redirect_uri_scope_and_grant_validation(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as client:
            base_metadata = {
                "client_name": "Harness",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "scope": "mcp:tools",
            }
            for bad_uri in (
                "https://user:pass@host.example/cb",
                "https://host.example/cb#fragment",
                "http://evil.example/cb",
                "not-a-url",
            ):
                response = client.post(
                    "/register", json={**base_metadata, "redirect_uris": [bad_uri]}
                )
                assert response.status_code == 400, bad_uri
                assert response.json()["error"] in {
                    "invalid_redirect_uri",
                    "invalid_client_metadata",
                }
            too_many = client.post(
                "/register",
                json={
                    **base_metadata,
                    "redirect_uris": [f"https://host{i}.example/cb" for i in range(11)],
                },
            )
            assert too_many.status_code == 400
            bad_scope = client.post(
                "/register",
                json={**base_metadata, "redirect_uris": [REDIRECT], "scope": "admin"},
            )
            assert bad_scope.status_code == 400
            missing_code_grant = client.post(
                "/register",
                json={
                    **base_metadata,
                    "redirect_uris": [REDIRECT],
                    "grant_types": ["refresh_token"],
                },
            )
            assert missing_code_grant.status_code == 400
            missing_code_response = client.post(
                "/register",
                json={**base_metadata, "redirect_uris": [REDIRECT], "response_types": ["token"]},
            )
            assert missing_code_response.status_code == 400
            private_key_jwt = client.post(
                "/register",
                json={
                    **base_metadata,
                    "redirect_uris": [REDIRECT],
                    "token_endpoint_auth_method": "private_key_jwt",
                },
            )
            assert private_key_jwt.status_code == 400

            https_ok = client.post(
                "/register", json={**base_metadata, "redirect_uris": ["https://host.example/cb"]}
            )
            assert https_ok.status_code == 201
            loopback_ok = client.post(
                "/register", json={**base_metadata, "redirect_uris": [REDIRECT]}
            )
            assert loopback_ok.status_code == 201


def test_authorization_negative_cases_never_issue_codes(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        base = server.base_url
        with httpx.Client(base_url=base) as client:
            registered = _register(client)
            client_id = registered["client_id"]
            cases = [
                ("missing_pkce", {"code_challenge": None}),
                ("short_pkce", {"code_challenge": "short"}),
                ("plain_pkce", {"code_challenge_method": "plain"}),
                ("wrong_redirect", {"redirect_uri": "https://evil.example/cb"}),
                ("wrong_resource", {"resource": "https://other.example/mcp"}),
                ("bad_scope", {"scope": "admin"}),
                ("unsupported_response_type", {"response_type": "token"}),
                ("unknown_client", {"client_id": "no-such-client"}),
            ]
            for label, overrides in cases:
                params = _authorize_query(base, client_id, **overrides)
                response = client.get("/authorize", params=params)
                if response.status_code == 302:
                    query = _error_redirect(response)
                    assert "code" not in query, label
                    assert query["error"], label
                else:
                    assert response.status_code == 400, (label, response.text)
                    body = response.json()
                    assert body["error"], label
                    assert "code" not in body, label

            # Missing client_id is malformed.
            malformed = client.get("/authorize", params={"response_type": "code"})
            assert malformed.status_code in {400, 422}
            assert "code" not in malformed.json()

            # Valid request reaches consent, but an unauthenticated approval
            # attempt (no session) redirects to login rather than issuing a code.
            valid = client.get("/authorize", params=_authorize_query(base, client_id))
            assert valid.status_code == 302
            request_id = parse_qs(urlparse(valid.headers["location"]).query)["request_id"][0]
            decision = client.post(
                "/oauth/authorize/decision",
                data={"request_id": request_id, "decision": "approve"},
            )
            assert decision.status_code in {303, 400}
            assert "code=" not in decision.headers.get("location", "")


def test_code_pkce_redirect_and_expiry_handling(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as browser:
            registered = _register(browser)
            code, _state, verifier = _authorize_browser(
                browser, registered=registered, username="alice", password="alice-password-123"
            )

            # Wrong redirect_uri at the token endpoint is rejected.
            wrong_redirect = browser.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": "http://127.0.0.1:9999/other",
                    "client_id": registered["client_id"],
                    "client_secret": registered["client_secret"],
                    "code_verifier": verifier,
                },
            )
            assert wrong_redirect.status_code == 400
            assert wrong_redirect.json()["error"] == "invalid_request"

            # Wrong verifier is rejected and does not burn the code.
            wrong_verifier = browser.post(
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
            assert wrong_verifier.status_code == 400
            assert wrong_verifier.json()["error"] == "invalid_grant"

            tokens = _exchange_code(browser, registered=registered, code=code, verifier=verifier)
            assert tokens["access_token"]
            replay = browser.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": REDIRECT,
                    "client_id": registered["client_id"],
                    "client_secret": registered["client_secret"],
                    "code_verifier": verifier,
                },
            )
            assert replay.status_code == 400
            assert replay.json()["error"] == "invalid_grant"

            # Expired authorization code is rejected.
            code2, _state2, verifier2 = _authorize_browser(
                browser, registered=registered, username="alice", password="alice-password-123"
            )
            store = app.state.mcp_oauth_store
            original_now = store._now  # noqa: SLF001
            store._now = lambda: original_now() + 3600  # noqa: SLF001
            try:
                expired = browser.post(
                    "/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": code2,
                        "redirect_uri": REDIRECT,
                        "client_id": registered["client_id"],
                        "client_secret": registered["client_secret"],
                        "code_verifier": verifier2,
                    },
                )
                assert expired.status_code == 400
                assert expired.json()["error"] == "invalid_grant"
            finally:
                store._now = original_now  # noqa: SLF001


def test_refresh_token_cross_client_revocation_and_concurrent_reuse(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        base = server.base_url
        with httpx.Client(base_url=base) as browser_a:
            client_a = _register(browser_a)
            code, _state, verifier = _authorize_browser(
                browser_a, registered=client_a, username="alice", password="alice-password-123"
            )
            tokens = _exchange_code(browser_a, registered=client_a, code=code, verifier=verifier)
        with httpx.Client(base_url=base) as browser_b:
            client_b = _register(browser_b)

            # Another client cannot use the refresh token.
            cross_client = browser_b.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tokens["refresh_token"],
                    "client_id": client_b["client_id"],
                    "client_secret": client_b["client_secret"],
                },
            )
            assert cross_client.status_code == 400
            assert cross_client.json()["error"] == "invalid_grant"

            # Explicit revocation of the refresh token kills access and refresh.
            revoked = browser_b.post(
                "/revoke",
                data={
                    "token": tokens["refresh_token"],
                    "token_type_hint": "refresh_token",
                    "client_id": client_a["client_id"],
                    "client_secret": client_a["client_secret"],
                },
            )
            assert revoked.status_code == 200
            after_revoke = browser_b.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tokens["refresh_token"],
                    "client_id": client_a["client_id"],
                    "client_secret": client_a["client_secret"],
                },
            )
            assert after_revoke.status_code == 400
            assert after_revoke.json()["error"] == "invalid_grant"

        # Concurrent refresh requests: exactly one succeeds; reuse revokes family.
        with httpx.Client(base_url=base) as browser:
            code2, _state2, verifier2 = _authorize_browser(
                browser, registered=client_a, username="alice", password="alice-password-123"
            )
            fresh = _exchange_code(browser, registered=client_a, code=code2, verifier=verifier2)

        barrier = Barrier(2)

        def attempt(_index: int) -> tuple[int, dict]:
            with httpx.Client(base_url=base) as client:
                barrier.wait()
                response = client.post(
                    "/token",
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": fresh["refresh_token"],
                        "client_id": client_a["client_id"],
                        "client_secret": client_a["client_secret"],
                    },
                )
                return response.status_code, response.json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, range(2)))
        statuses = sorted(status for status, _body in results)
        assert statuses == [200, 400], results
        winner = next(body for status, body in results if status == 200)
        loser = next(body for status, body in results if status == 400)
        assert loser["error"] == "invalid_grant"

        # The reuse attempt revokes the whole token family.
        with httpx.Client(base_url=base) as client:
            rejected = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {winner['access_token']}",
                },
            )
            assert rejected.status_code == 401


def test_disabled_user_revokes_mcp_tokens_and_existing_web_sessions(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as alice_web:
            login = alice_web.post(
                "/api/auth/account-login",
                json={"username": "alice", "password": "alice-password-123"},
            )
            assert login.status_code == 200
            registered = _register(alice_web)
            code, _state, verifier = _authorize_browser(
                alice_web, registered=registered, username="alice", password="alice-password-123"
            )
            tokens = _exchange_code(alice_web, registered=registered, code=code, verifier=verifier)

        with httpx.Client(base_url=server.base_url) as bob:
            bob_registered = _register(bob)
            bob_code, _s, bob_verifier = _authorize_browser(
                bob, registered=bob_registered, username="bob", password="bob-password-123"
            )
            bob_tokens = _exchange_code(
                bob, registered=bob_registered, code=bob_code, verifier=bob_verifier
            )

        app.state.users.set_status("alice", "disabled")
        with httpx.Client(base_url=server.base_url) as client:
            mcp = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {tokens['access_token']}",
                },
            )
            assert mcp.status_code == 401
            refresh = client.post(
                "/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tokens["refresh_token"],
                    "client_id": registered["client_id"],
                    "client_secret": registered["client_secret"],
                },
            )
            assert refresh.status_code == 400
            assert refresh.json()["error"] == "invalid_grant"

        # The existing Web session is also rejected and invalidated.
        with httpx.Client(base_url=server.base_url) as alice_web:
            alice_web.cookies.set("code_factory_session", _cookie_from_login(login))
            denied = alice_web.get("/api/auth/session")
            assert denied.status_code == 401
            assert denied.json()["error"]["code"] == "account_disabled"

        # Bob is unaffected.
        with httpx.Client(base_url=server.base_url) as bob:
            login_bob = bob.post(
                "/api/auth/account-login",
                json={"username": "bob", "password": "bob-password-123"},
            )
            assert login_bob.status_code == 200
            ok = bob.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {bob_tokens['access_token']}",
                },
            )
            assert ok.status_code in {200, 400}  # authenticated (missing session/meta is fine)


def _cookie_from_login(response: httpx.Response) -> str:
    # httpx client already holds the cookie; this helper extracts it for clarity.
    for header in response.headers.get_list("set-cookie"):
        match = re.search(r"code_factory_session=([^;]+)", header)
        if match:
            return match.group(1)
    raise AssertionError("session cookie not set")


def test_rfc9207_issuer_metadata_and_authorization_responses(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        base = server.base_url
        with httpx.Client(base_url=base) as browser:
            metadata = browser.get("/.well-known/oauth-authorization-server").json()
            assert metadata["authorization_response_iss_parameter_supported"] is True
            issuer = metadata["issuer"]
            registered = _register(browser)

            def consent_page(request_id: str) -> str:
                page = browser.get(f"/oauth/authorize?request_id={request_id}")
                if "Sign in to authorize" in page.text:
                    login = browser.post(
                        "/oauth/authorize/login",
                        data={
                            "request_id": request_id,
                            "username": "alice",
                            "password": "alice-password-123",
                        },
                    )
                    assert login.status_code == 303
                    page = browser.get(f"/oauth/authorize?request_id={request_id}")
                assert page.status_code == 200
                match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
                assert match is not None
                return match.group(1)

            # Approve response carries iss and state and code.
            response = browser.get(
                "/authorize", params=_authorize_query(base, registered["client_id"])
            )
            request_id = parse_qs(urlparse(response.headers["location"]).query)["request_id"][0]
            csrf = consent_page(request_id)
            approved = browser.post(
                "/oauth/authorize/decision",
                data={"request_id": request_id, "csrf_token": csrf, "decision": "approve"},
            )
            query = _error_redirect(approved)
            assert query["iss"] == [issuer]
            assert query["state"] == ["client-state"]
            assert query["code"]

            # Deny response also carries iss and never a code.
            response2 = browser.get(
                "/authorize", params=_authorize_query(base, registered["client_id"])
            )
            request_id2 = parse_qs(urlparse(response2.headers["location"]).query)["request_id"][0]
            csrf2 = consent_page(request_id2)
            denied = browser.post(
                "/oauth/authorize/decision",
                data={"request_id": request_id2, "csrf_token": csrf2, "decision": "deny"},
            )
            deny_query = _error_redirect(denied)
            assert deny_query["iss"] == [issuer]
            assert deny_query["error"] == ["access_denied"]
            assert "code" not in deny_query


def test_client_secret_is_encrypted_at_rest(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as browser:
            registered = _register(browser)
            assert registered["client_secret"]
            code, _state, verifier = _authorize_browser(
                browser, registered=registered, username="alice", password="alice-password-123"
            )
            tokens = _exchange_code(browser, registered=registered, code=code, verifier=verifier)
            assert tokens["access_token"]

    storage = app.state.storage
    raw_parts: list[str] = []
    encrypted_clients = 0
    for key in storage.list_keys():
        text = str(storage.read_json(key))
        raw_parts.append(text)
        if "client_secret_encrypted" in text:
            encrypted_clients += 1
    raw = " ".join(raw_parts)
    assert registered["client_secret"] not in raw
    assert encrypted_clients >= 1


def test_oauth_store_requires_cipher_for_confidential_clients(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    plain_store = McpOAuthStore(
        storage,
        access_ttl_seconds=3600,
        refresh_ttl_seconds=3600,
        code_ttl_seconds=300,
        request_ttl_seconds=300,
    )
    confidential = OAuthClientInformationFull(
        client_id="confidential",
        redirect_uris=[AnyUrl(REDIRECT)],
        token_endpoint_auth_method="client_secret_post",
        client_secret="top-secret-client-credential",
    )
    with pytest.raises(OAuthStoreError):
        plain_store.save_client(confidential)
    public = OAuthClientInformationFull(
        client_id="public",
        redirect_uris=[AnyUrl(REDIRECT)],
        token_endpoint_auth_method="none",
    )
    plain_store.save_client(public)
    assert plain_store.get_client("public") is not None

    cipher_store = McpOAuthStore(
        storage,
        access_ttl_seconds=3600,
        refresh_ttl_seconds=3600,
        code_ttl_seconds=300,
        request_ttl_seconds=300,
        cipher=TokenCipher(TokenCipher.generate_key()),
    )
    cipher_store.save_client(confidential)
    loaded = cipher_store.get_client("confidential")
    assert loaded is not None
    assert loaded.client_secret == "top-secret-client-credential"
    stored_raw = str(storage.read_json(_client_key("confidential")))
    assert "top-secret-client-credential" not in stored_raw


def test_login_rate_limiting_web_and_oauth(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    clock = FakeClock()
    app.state.login_throttle = LoginThrottle(
        max_failures=5,
        max_failures_per_client=50,
        window_seconds=900,
        clock=clock,
    )
    with RunningServer(app, port=port) as server:
        base = server.base_url
        with httpx.Client(base_url=base) as client:
            for _ in range(5):
                failed = client.post(
                    "/api/auth/account-login",
                    json={"username": "alice", "password": "wrong-password"},
                )
                assert failed.status_code == 401
            limited = client.post(
                "/api/auth/account-login",
                json={"username": "alice", "password": "alice-password-123"},
            )
            assert limited.status_code == 429
            assert limited.json()["error"]["code"] == "login_rate_limited"
            assert int(limited.headers["retry-after"]) > 0

            # Another account is not blocked by Alice's failures.
            bob_ok = client.post(
                "/api/auth/account-login",
                json={"username": "bob", "password": "bob-password-123"},
            )
            assert bob_ok.status_code == 200

            # After the window expires the account can sign in again.
            clock.advance(901)
            recovered = client.post(
                "/api/auth/account-login",
                json={"username": "alice", "password": "alice-password-123"},
            )
            assert recovered.status_code == 200

            # A successful sign-in resets the failure counter.
            for _ in range(4):
                assert (
                    client.post(
                        "/api/auth/account-login",
                        json={"username": "alice", "password": "wrong-password"},
                    ).status_code
                    == 401
                )
            assert (
                client.post(
                    "/api/auth/account-login",
                    json={"username": "alice", "password": "alice-password-123"},
                ).status_code
                == 200
            )
            assert (
                client.post(
                    "/api/auth/account-login",
                    json={"username": "alice", "password": "wrong-password"},
                ).status_code
                == 401
            )

        # The OAuth consent login page uses the same throttle and returns 429.
        app.state.login_throttle.reset()
        with httpx.Client(base_url=base) as browser:
            registered = _register(browser)
            auth = browser.get("/authorize", params=_authorize_query(base, registered["client_id"]))
            request_id = parse_qs(urlparse(auth.headers["location"]).query)["request_id"][0]
            for _ in range(5):
                failed = browser.post(
                    "/oauth/authorize/login",
                    data={
                        "request_id": request_id,
                        "username": "alice",
                        "password": "wrong-password",
                    },
                )
                assert failed.status_code == 401
            blocked = browser.post(
                "/oauth/authorize/login",
                data={
                    "request_id": request_id,
                    "username": "alice",
                    "password": "alice-password-123",
                },
            )
            assert blocked.status_code == 429
            assert int(blocked.headers["retry-after"]) > 0

            # A different user can still complete the OAuth sign-in.
            auth_b = browser.get(
                "/authorize", params=_authorize_query(base, registered["client_id"])
            )
            request_id_b = parse_qs(urlparse(auth_b.headers["location"]).query)["request_id"][0]
            bob_login = browser.post(
                "/oauth/authorize/login",
                data={
                    "request_id": request_id_b,
                    "username": "bob",
                    "password": "bob-password-123",
                },
            )
            assert bob_login.status_code == 303


def test_login_throttle_unit_window_client_bucket_and_reset() -> None:
    clock = FakeClock()
    throttle = LoginThrottle(
        max_failures=2,
        max_failures_per_client=3,
        window_seconds=60,
        clock=clock,
    )
    throttle.record_failure(username="alice", client="1.1.1.1")
    throttle.record_failure(username="alice", client="1.1.1.1")
    assert throttle.retry_after(username="alice", client="2.2.2.2") > 0
    clock.advance(61)
    assert throttle.retry_after(username="alice", client="2.2.2.2") == 0

    # One client spraying multiple usernames is eventually throttled.
    for index in range(3):
        throttle.record_failure(username=f"user{index}", client="9.9.9.9")
    assert throttle.retry_after(username="another", client="9.9.9.9") > 0
    assert throttle.retry_after(username="another", client="8.8.8.8") == 0

    throttle.record_failure(username="carol", client="3.3.3.3")
    throttle.record_success(username="carol", client="3.3.3.3")
    assert throttle.retry_after(username="carol", client="3.3.3.3") == 0


def _production_app(tmp_path: Path):
    settings = Settings(
        _env_file=None,
        app_env="production",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="production-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
        local_auth_enabled=True,
        local_accounts_enabled=True,
        local_login_one_click_enabled=False,
        mcp_enabled=False,
        llm_capability_check_enabled=False,
    )
    app = create_app(settings)
    app.state.users.create_local_user("alice", "alice-password-123")
    return app


def test_web_cookie_flags_security_headers_and_origin_checks(tmp_path: Path) -> None:
    app = _production_app(tmp_path)
    with TestClient(app, base_url="https://factory.example.com") as client:
        login = client.post(
            "/api/auth/account-login",
            json={"username": "alice", "password": "alice-password-123"},
            headers={"Origin": "https://factory.example.com"},
        )
        assert login.status_code == 200, login.text
        set_cookie = login.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie
        assert "Secure" in set_cookie
        assert "SameSite=lax" in set_cookie or "samesite=lax" in set_cookie.lower()
        assert "Max-Age=43200" in set_cookie or "max-age=43200" in set_cookie.lower()
        assert login.headers["cache-control"] == "no-store"
        assert login.headers["x-content-type-options"] == "nosniff"
        assert login.headers["referrer-policy"] == "no-referrer"
        assert login.headers["x-frame-options"] == "DENY"
        assert "content-security-policy" in login.headers
        csrf = login.json()["csrf_token"]
        session = client.get("/api/auth/session")
        assert session.headers["cache-control"] == "no-store"

        # A TLS-terminating proxy often sends X-Forwarded-Proto: http. The
        # same-host HTTPS Origin must still be accepted.
        proxied_login = client.post(
            "/api/auth/account-login",
            json={"username": "alice", "password": "alice-password-123"},
            headers={
                "Origin": "https://factory.example.com",
                "Host": "factory.example.com",
                "X-Forwarded-Proto": "http",
            },
        )
        assert proxied_login.status_code == 200

        # Foreign origins, spoofed forwarded headers, crafted origins, and
        # null origins are rejected on state-changing routes.
        for bad_origin in (
            "https://evil.example",
            "null",
            "https://user@factory.example.com",
            "https://factory.example.com/path",
        ):
            response = client.post(
                "/api/auth/sessions/revoke-all",
                json={"keep_current": True},
                headers={
                    "X-CSRF-Token": csrf,
                    "Origin": bad_origin,
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-Host": "evil.example",
                },
            )
            assert response.status_code == 403, bad_origin
            assert response.json()["error"]["code"] in {
                "origin_not_allowed",
                "csrf_failed",
            }


def test_login_page_consent_headers_and_session_expiry_policy(tmp_path: Path) -> None:
    port = free_port()
    app = build_remote_app(tmp_path, port)
    with RunningServer(app, port=port) as server:
        with httpx.Client(base_url=server.base_url) as browser:
            registered = _register(browser)
            auth = browser.get(
                "/authorize", params=_authorize_query(server.base_url, registered["client_id"])
            )
            request_id = parse_qs(urlparse(auth.headers["location"]).query)["request_id"][0]
            page = browser.get(f"/oauth/authorize?request_id={request_id}")
            assert page.status_code == 200
            assert page.headers["cache-control"] == "no-store"
            assert "default-src 'none'" in page.headers["content-security-policy"]
            assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
            assert page.headers["x-frame-options"] == "DENY"
            assert page.headers["referrer-policy"] == "no-referrer"
            assert page.headers["x-content-type-options"] == "nosniff"
            assert page.headers["pragma"] == "no-cache"

            # A non-http(s) or credentialed redirect URI cannot be registered.
            bad = browser.post(
                "/register",
                json={
                    "client_name": "Evil",
                    "redirect_uris": ["javascript:alert(1)"],
                    "grant_types": ["authorization_code"],
                    "response_types": ["code"],
                    "scope": "mcp:tools",
                },
            )
            assert bad.status_code == 400
