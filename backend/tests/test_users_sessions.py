"""User model, local accounts, and session management tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.identity.users import (
    InvalidUserInput,
    UserAlreadyExists,
    UserStore,
    hash_password,
    verify_password,
)
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from code_factory.storage.filesystem import JsonFileStorage


def make_users(tmp_path: Path) -> UserStore:
    return UserStore(JsonFileStorage(tmp_path / "users"), password_iterations=1_000)


def test_password_hashing_is_salted_and_verifiable() -> None:
    first = hash_password("correct horse battery", iterations=1_000)
    second = hash_password("correct horse battery", iterations=1_000)
    assert first != second
    assert "correct horse battery" not in first
    assert verify_password("correct horse battery", first) is True
    assert verify_password("wrong password", first) is False
    assert verify_password("", first) is False
    assert verify_password("anything", None) is False
    assert verify_password("anything", "malformed") is False


def test_user_store_lifecycle_and_isolation(tmp_path: Path) -> None:
    users = make_users(tmp_path)
    alice = users.create_local_user("alice", "alice-password", display_name="Alice")
    bob = users.create_local_user("Bob", "bob-password", display_name="Bob")

    assert alice.user_id == "alice"
    assert bob.user_id == "bob"
    assert alice.status == "active"
    assert alice.created_at is not None
    assert alice.last_login_at is None
    assert users.get_by_identity("local:alice").user_id == "alice"
    assert users.get_by_identity("local:bob").user_id == "bob"

    public = alice.to_public_dict()
    assert "password_hash" not in public
    assert "auth_identity" not in public
    assert "alice-password" not in str(alice.to_dict())

    logged_in = users.authenticate_password("ALICE", "alice-password")
    assert logged_in is not None and logged_in.last_login_at is not None
    assert users.authenticate_password("alice", "wrong") is None
    assert users.authenticate_password("unknown", "whatever") is None

    with pytest.raises(UserAlreadyExists):
        users.create_local_user("alice", "another-password")
    with pytest.raises(InvalidUserInput):
        users.create_local_user("bad name!", "alice-password")
    with pytest.raises(InvalidUserInput):
        users.create_local_user("short", "123")

    users.set_status("bob", "disabled")
    assert users.authenticate_password("bob", "bob-password") is None
    assert [u.user_id for u in users.list_users()] == ["alice", "bob"]


def test_user_store_integration_metadata(tmp_path: Path) -> None:
    users = make_users(tmp_path)
    users.create_local_user("alice", "alice-password")
    users.update_integration("alice", "github", {"mode": "github_app", "account": "octocat"})
    assert users.get_by_id("alice").integrations["github"]["account"] == "octocat"
    users.update_integration("alice", "github", {"account": "renamed"})
    assert users.get_by_id("alice").integrations["github"] == {"account": "renamed"}
    users.remove_integration("alice", "github")
    assert "github" not in users.get_by_id("alice").integrations


def make_settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "storage_root": tmp_path / "storage",
        "workspace_root": tmp_path / "workspaces",
        "secret_key": "test-secret-value",
        "token_encryption_key": TokenCipher.generate_key(),
    }
    values.update(overrides)
    return Settings(**values)


def test_auth_methods_and_account_login_disabled_by_default(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        methods = client.get("/api/auth/methods").json()
        assert methods == {"local_login": True, "local_accounts": False}
        disabled = client.post(
            "/api/auth/account-login",
            json={"username": "alice", "password": "alice-password"},
        )
        assert disabled.status_code == 403
        assert disabled.json()["error"]["code"] == "local_accounts_disabled"


def test_account_login_and_multiuser_sessions(tmp_path: Path) -> None:
    app = create_app(
        make_settings(
            tmp_path,
            local_accounts_enabled=True,
            local_login_one_click_enabled=False,
        )
    )
    app.state.users.create_local_user("alice", "alice-password", display_name="Alice")
    app.state.users.create_local_user("bob", "bob-password", display_name="Bob")

    with TestClient(app) as client:
        methods = client.get("/api/auth/methods").json()
        assert methods == {"local_login": False, "local_accounts": True}
        one_click = client.post("/api/auth/local-login")
        assert one_click.status_code == 403
        assert one_click.json()["error"]["code"] == "local_login_disabled"

        bad = client.post(
            "/api/auth/account-login",
            json={"username": "alice", "password": "wrong-password"},
        )
        assert bad.status_code == 401
        assert bad.json()["error"]["code"] == "invalid_credentials"

        login = client.post(
            "/api/auth/account-login",
            json={"username": "alice", "password": "alice-password"},
        )
        assert login.status_code == 200, login.text
        assert login.json()["user"]["user_key"] == "alice"
        assert login.json()["user"]["display_name"] == "Alice"
        assert "alice-password" not in login.text

        app.state.users.set_status("alice", "disabled")
        blocked = client.post(
            "/api/auth/account-login",
            json={"username": "alice", "password": "alice-password"},
        )
        assert blocked.status_code == 401
        app.state.users.set_status("alice", "active")
        client.cookies.clear()
        # Revoke the initial session so the session list starts clean.
        app.state.sessions.revoke_all_user_sessions("alice")

        # Two independent sessions for Alice, one for Bob (switch cookies on one client).
        def login(username: str, password: str) -> tuple[str, str]:
            client.cookies.clear()
            response = client.post(
                "/api/auth/account-login",
                json={"username": username, "password": password},
            )
            assert response.status_code == 200, response.text
            cookie = client.cookies.get("code_factory_session")
            return cookie, response.json()["csrf_token"]

        def use_cookie(cookie: str) -> None:
            client.cookies.clear()
            client.cookies.set("code_factory_session", cookie)

        alice_one_cookie, alice_one_csrf = login("alice", "alice-password")
        alice_two_cookie, alice_two_csrf = login("alice", "alice-password")
        bob_cookie, bob_csrf = login("bob", "bob-password")

        use_cookie(alice_one_cookie)
        sessions = client.get("/api/auth/sessions").json()["sessions"]
        assert len(sessions) == 2
        current = [row for row in sessions if row["current"]]
        other = [row for row in sessions if not row["current"]]
        assert len(current) == 1 and len(other) == 1
        assert "csrf_token" not in str(sessions)
        other_ref = other[0]["ref"]
        assert other_ref not in alice_one_cookie and other_ref not in alice_two_cookie

        # Bob cannot revoke Alice's session.
        use_cookie(bob_cookie)
        denied = client.post(
            "/api/auth/sessions/revoke",
            json={"ref": other_ref},
            headers={"X-CSRF-Token": bob_csrf},
        )
        assert denied.status_code == 404

        # Alice revokes her other session; that client is now signed out.
        use_cookie(alice_one_cookie)
        revoked = client.post(
            "/api/auth/sessions/revoke",
            json={"ref": other_ref},
            headers={"X-CSRF-Token": alice_one_csrf},
        )
        assert revoked.status_code == 200
        assert revoked.json() == {"revoked": True, "current_revoked": False}
        use_cookie(alice_two_cookie)
        assert client.get("/api/auth/session").status_code == 401

        # Revoke-all keeping the current session.
        third_cookie, third_csrf = login("alice", "alice-password")
        use_cookie(third_cookie)
        keep = client.post(
            "/api/auth/sessions/revoke-all",
            json={"keep_current": True},
            headers={"X-CSRF-Token": third_csrf},
        )
        assert keep.status_code == 200
        assert keep.json()["revoked"] >= 1
        assert client.get("/api/auth/session").status_code == 200

        # Revoking the current session clears the cookie and signs out.
        current_sessions = client.get("/api/auth/sessions").json()["sessions"]
        current_ref = [row["ref"] for row in current_sessions if row["current"]][0]
        current_csrf = client.get("/api/auth/session").json()["csrf_token"]
        self_revoke = client.post(
            "/api/auth/sessions/revoke",
            json={"ref": current_ref},
            headers={"X-CSRF-Token": current_csrf},
        )
        assert self_revoke.status_code == 200
        assert self_revoke.json()["current_revoked"] is True
        assert client.get("/api/auth/session").status_code == 401


def test_session_management_requires_csrf_and_origin(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as client:
        login = client.post("/api/auth/local-login").json()
        ref = client.get("/api/auth/sessions").json()["sessions"][0]["ref"]
        missing = client.post("/api/auth/sessions/revoke", json={"ref": ref})
        assert missing.status_code == 403
        assert missing.json()["error"]["code"] == "csrf_failed"

        bad_origin = client.post(
            "/api/auth/sessions/revoke-all",
            json={"keep_current": True},
            headers={"X-CSRF-Token": login["csrf_token"], "Origin": "https://evil.example"},
        )
        assert bad_origin.status_code == 403
        assert bad_origin.json()["error"]["code"] == "origin_not_allowed"
