"""Token encryption, storage, and PKCE tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from code_factory.integrations.oauth.crypto import (
    TokenCipher,
    TokenDecryptionError,
    TokenEncryptionUnavailable,
)
from code_factory.integrations.oauth.pkce import (
    challenge_s256,
    new_state,
    new_verifier,
    states_match,
)
from code_factory.integrations.oauth.token_store import DisabledTokenStore, EncryptedTokenStore
from code_factory.integrations.oauth.tokens import OAuthTokens
from code_factory.storage.filesystem import JsonFileStorage


def tokens() -> OAuthTokens:
    return OAuthTokens(
        access_token="access-secret",
        refresh_token="refresh-secret",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        scope="read:user",
    )


def test_pkce_and_state_helpers() -> None:
    verifier = new_verifier()
    assert len(verifier) == 43
    assert challenge_s256(verifier) != verifier
    assert challenge_s256(verifier) == challenge_s256(verifier)
    assert new_state() != new_state()
    assert states_match("abc", "abc")
    assert not states_match("abc", "abd")
    assert not states_match(None, "abc")


def test_token_round_trip_is_encrypted(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    cipher = TokenCipher(TokenCipher.generate_key())
    store = EncryptedTokenStore(storage, cipher)

    store.set("github", "alice", tokens())
    loaded = store.get("github", "alice")

    assert loaded is not None
    assert loaded.access_token == "access-secret"
    assert loaded.refresh_token == "refresh-secret"
    stored = storage.read_json(storage.list_keys()[0])
    assert "access-secret" not in str(stored)
    assert "refresh-secret" not in str(stored)


def test_cross_user_isolation(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    store = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    store.set("github", "alice", tokens())

    assert store.get("github", "bob") is None
    store.delete("github", "alice")
    assert store.get("github", "alice") is None


def test_wrong_key_cannot_decrypt(tmp_path: Path) -> None:
    storage = JsonFileStorage(tmp_path / "storage")
    EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key())).set(
        "github", "alice", tokens()
    )
    other = EncryptedTokenStore(storage, TokenCipher(TokenCipher.generate_key()))
    with pytest.raises(TokenDecryptionError):
        other.get("github", "alice")


def test_missing_key_refuses_token_persistence(tmp_path: Path) -> None:
    with pytest.raises(TokenEncryptionUnavailable):
        TokenCipher(None)
    store = DisabledTokenStore("no key")
    with pytest.raises(TokenEncryptionUnavailable):
        store.get("github", "alice")
    with pytest.raises(TokenEncryptionUnavailable):
        store.set("github", "alice", tokens())


def test_token_repr_is_redacted() -> None:
    rendered = repr(tokens())
    assert "access-secret" not in rendered
    assert "refresh-secret" not in rendered
    assert "<redacted>" in rendered
