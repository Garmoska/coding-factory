"""Persistent OAuth state for Code Factory's MCP authorization server.

Tokens and authorization codes are opaque random values; only SHA-256 hashes
are persisted. Access tokens are bound to the configured MCP resource and a
user ID, refresh tokens rotate on every use with reuse detection, and
revocation applies to a whole token family.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from mcp.server.auth.provider import AuthorizationParams
from mcp.shared.auth import OAuthClientInformationFull

from ..storage.base import StorageBackend, StorageCorruptionError, StorageNotFoundError


class OAuthStoreError(Exception):
    """Base class for OAuth persistence errors."""


class RefreshGrantError(OAuthStoreError):
    """Refresh token exchange failed (expired, revoked, reused, or invalid)."""

    def __init__(self, message: str, *, reuse_detected: bool = False) -> None:
        super().__init__(message)
        self.reuse_detected = reuse_detected


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _random_token() -> str:
    return secrets.token_urlsafe(32)


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=UTC).isoformat()


def _client_key(client_id: str) -> str:
    return f"mcp_oauth/clients/{_hash(client_id)}"


def _request_key(request_id: str) -> str:
    return f"mcp_oauth/requests/{_hash(request_id)}"


def _code_key(code: str) -> str:
    return f"mcp_oauth/codes/{_hash(code)}"


def _access_key(token: str) -> str:
    return f"mcp_oauth/access/{_hash(token)}"


def _refresh_key(token: str) -> str:
    return f"mcp_oauth/refresh/{_hash(token)}"


class McpOAuthStore:
    """Storage-backed OAuth client, request, code, and token store."""

    def __init__(
        self,
        storage: StorageBackend,
        *,
        access_ttl_seconds: int,
        refresh_ttl_seconds: int,
        code_ttl_seconds: int,
        request_ttl_seconds: int,
        now: Callable[[], float] = time.time,
        cipher: Any | None = None,
    ) -> None:
        self._storage = storage
        # Optional authenticated encryption for dynamically registered client
        # secrets. Public clients (PKCE, token_endpoint_auth_method="none") have
        # no secret; confidential clients require the cipher to be configured.
        self._cipher = cipher
        self._access_ttl = access_ttl_seconds
        self._refresh_ttl = refresh_ttl_seconds
        self._code_ttl = code_ttl_seconds
        self._request_ttl = request_ttl_seconds
        self._now = now
        self._lock = threading.RLock()

    # ---- clients --------------------------------------------------------

    def save_client(self, client: OAuthClientInformationFull) -> None:
        record = client.model_dump(mode="json")
        secret = record.pop("client_secret", None)
        if isinstance(secret, str) and secret:
            if self._cipher is None:
                raise OAuthStoreError(
                    "Client registration with a client_secret requires token encryption "
                    "to be configured."
                )
            record["client_secret_encrypted"] = self._cipher.encrypt(secret.encode("utf-8"))
        with self._lock:
            self._storage.write_json(_client_key(client.client_id), record)

    def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._lock:
            try:
                raw = self._storage.read_json(_client_key(client_id))
            except (StorageNotFoundError, StorageCorruptionError):
                return None
            if not isinstance(raw, dict):
                return None
            encrypted = raw.get("client_secret_encrypted")
            if isinstance(encrypted, dict):
                if self._cipher is None:
                    return None
                try:
                    secret = self._cipher.decrypt(encrypted).decode("utf-8")
                except Exception:  # noqa: BLE001 - undecryptable client fails closed
                    return None
                raw = {key: value for key, value in raw.items() if key != "client_secret_encrypted"}
                raw["client_secret"] = secret
            try:
                return OAuthClientInformationFull.model_validate(raw)
            except Exception:  # noqa: BLE001 - corrupt client fails closed
                return None

    # ---- pending authorization requests ---------------------------------

    def create_request(
        self,
        *,
        client: OAuthClientInformationFull,
        params: AuthorizationParams,
        scopes: list[str],
        resource: str,
    ) -> dict[str, Any]:
        now = self._now()
        request_id = _random_token()
        record: dict[str, Any] = {
            "request_id": request_id,
            "client_id": client.client_id,
            "client_name": client.client_name or client.client_id,
            "redirect_uri": str(params.redirect_uri),
            "state": params.state,
            "scopes": list(scopes),
            "code_challenge": params.code_challenge,
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "resource": resource,
            "created_at": now,
            "expires_at": now + self._request_ttl,
        }
        with self._lock:
            self._storage.write_json(_request_key(request_id), record)
        return record

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        if not request_id:
            return None
        with self._lock:
            try:
                record = self._storage.read_json(_request_key(request_id))
            except (StorageNotFoundError, StorageCorruptionError):
                return None
            if not isinstance(record, dict):
                return None
            if float(record.get("expires_at", 0)) <= self._now():
                self._delete_quietly(_request_key(request_id))
                return None
            return record

    def take_request(self, request_id: str) -> dict[str, Any] | None:
        """Atomically fetch and delete a pending authorization request."""
        with self._lock:
            record = self.get_request(request_id)
            if record is None:
                return None
            self._delete_quietly(_request_key(request_id))
            return record

    def delete_request(self, request_id: str) -> None:
        with self._lock:
            self._delete_quietly(_request_key(request_id))

    # ---- authorization codes -------------------------------------------

    def create_code_for_request(
        self, request_id: str, user_id: str
    ) -> tuple[str, dict[str, Any]] | None:
        """Atomically consume an approved request and mint a one-time code."""
        with self._lock:
            request = self.take_request(request_id)
            if request is None:
                return None
            code = _random_token()
            record = {
                "client_id": request["client_id"],
                "scopes": list(request["scopes"]),
                "expires_at": self._now() + self._code_ttl,
                "code_challenge": request["code_challenge"],
                "redirect_uri": request["redirect_uri"],
                "redirect_uri_provided_explicitly": bool(
                    request.get("redirect_uri_provided_explicitly", True)
                ),
                "resource": request.get("resource"),
                "subject": user_id,
            }
            self._storage.write_json(_code_key(code), record)
            return code, request

    def get_code(self, code: str) -> dict[str, Any] | None:
        with self._lock:
            try:
                record = self._storage.read_json(_code_key(code))
            except (StorageNotFoundError, StorageCorruptionError):
                return None
            if not isinstance(record, dict):
                return None
            if float(record.get("expires_at", 0)) <= self._now():
                self._delete_quietly(_code_key(code))
                return None
            return record

    def consume_code(self, code: str) -> dict[str, Any] | None:
        """Atomically fetch and delete a one-time authorization code."""
        with self._lock:
            record = self.get_code(code)
            if record is None:
                return None
            self._delete_quietly(_code_key(code))
            return record

    # ---- tokens ---------------------------------------------------------

    def _issue_pair(
        self,
        *,
        client_id: str,
        user_id: str,
        scopes: list[str],
        resource: str,
        family_id: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        issued_at = now if now is not None else self._now()
        family = family_id or _random_token()
        access_token = _random_token()
        refresh_token = _random_token()
        access_record = {
            "family_id": family,
            "client_id": client_id,
            "user_id": user_id,
            "scopes": list(scopes),
            "resource": resource,
            "created_at": issued_at,
            "expires_at": issued_at + self._access_ttl,
            "last_used_at": None,
            "revoked": False,
        }
        refresh_record = {
            "family_id": family,
            "client_id": client_id,
            "user_id": user_id,
            "scopes": list(scopes),
            "resource": resource,
            "created_at": issued_at,
            "expires_at": issued_at + self._refresh_ttl,
            "used_at": None,
            "revoked": False,
        }
        self._storage.write_json(_access_key(access_token), access_record)
        self._storage.write_json(_refresh_key(refresh_token), refresh_record)
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "family_id": family,
            "scopes": list(scopes),
            "resource": resource,
            "expires_in": self._access_ttl,
            "access_record": access_record,
            "refresh_record": refresh_record,
        }

    def issue_token_pair(
        self,
        *,
        client_id: str,
        user_id: str,
        scopes: list[str],
        resource: str,
    ) -> dict[str, Any]:
        with self._lock:
            return self._issue_pair(
                client_id=client_id,
                user_id=user_id,
                scopes=scopes,
                resource=resource,
            )

    def get_access_record(self, token: str) -> dict[str, Any] | None:
        with self._lock:
            try:
                record = self._storage.read_json(_access_key(token))
            except (StorageNotFoundError, StorageCorruptionError):
                return None
            return record if isinstance(record, dict) else None

    def touch_access(self, token: str) -> None:
        with self._lock:
            record = self.get_access_record(token)
            if record is None:
                return
            record["last_used_at"] = self._now()
            self._storage.write_json(_access_key(token), record)

    def get_refresh_record(self, token: str) -> dict[str, Any] | None:
        with self._lock:
            try:
                record = self._storage.read_json(_refresh_key(token))
            except (StorageNotFoundError, StorageCorruptionError):
                return None
            return record if isinstance(record, dict) else None

    def rotate_refresh(
        self,
        *,
        refresh_token: str,
        client_id: str,
        scopes: list[str] | None,
    ) -> dict[str, Any]:
        """Atomically rotate a refresh token; detect reuse and revoke family."""
        with self._lock:
            now = self._now()
            record = self.get_refresh_record(refresh_token)
            if record is None or record.get("revoked"):
                raise RefreshGrantError("refresh token is invalid or revoked")
            if record.get("client_id") != client_id:
                raise RefreshGrantError("refresh token does not belong to this client")
            if float(record.get("expires_at", 0)) <= now:
                raise RefreshGrantError("refresh token has expired")
            if record.get("used_at") is not None:
                family_id = str(record.get("family_id", ""))
                if family_id:
                    self.revoke_family(family_id)
                raise RefreshGrantError("refresh token reuse detected", reuse_detected=True)
            granted = list(record.get("scopes") or [])
            requested = list(scopes) if scopes else granted
            if any(scope not in granted for scope in requested):
                raise RefreshGrantError("requested scope was not granted")
            resource = str(record.get("resource") or "")
            if not resource:
                raise RefreshGrantError("refresh token has no resource binding")
            record["used_at"] = now
            self._storage.write_json(_refresh_key(refresh_token), record)
            return self._issue_pair(
                client_id=client_id,
                user_id=str(record.get("user_id")),
                scopes=requested,
                resource=resource,
                family_id=str(record.get("family_id")),
                now=now,
            )

    def revoke_token(self, token: str) -> bool:
        """Revoke the token family containing this access or refresh token."""
        with self._lock:
            for key in (_access_key(token), _refresh_key(token)):
                try:
                    record = self._storage.read_json(key)
                except (StorageNotFoundError, StorageCorruptionError):
                    continue
                if isinstance(record, dict) and record.get("family_id"):
                    self.revoke_family(str(record["family_id"]))
                    return True
            return False

    def revoke_family(self, family_id: str) -> int:
        revoked = 0
        with self._lock:
            for prefix in ("mcp_oauth/access/", "mcp_oauth/refresh/"):
                for key in self._storage.list_keys():
                    if not key.startswith(prefix):
                        continue
                    try:
                        record = self._storage.read_json(key)
                    except (StorageNotFoundError, StorageCorruptionError):
                        continue
                    if not isinstance(record, dict) or record.get("family_id") != family_id:
                        continue
                    if not record.get("revoked"):
                        record["revoked"] = True
                        self._storage.write_json(key, record)
                        revoked += 1
        return revoked

    def list_authorizations(self, user_id: str) -> list[dict[str, Any]]:
        """Safe metadata for a user's MCP OAuth connections (no tokens)."""
        now = self._now()
        families: dict[str, dict[str, Any]] = {}
        with self._lock:
            for prefix, kind in (
                ("mcp_oauth/access/", "access"),
                ("mcp_oauth/refresh/", "refresh"),
            ):
                for key in self._storage.list_keys():
                    if not key.startswith(prefix):
                        continue
                    try:
                        record = self._storage.read_json(key)
                    except (StorageNotFoundError, StorageCorruptionError):
                        continue
                    if not isinstance(record, dict) or record.get("user_id") != user_id:
                        continue
                    family_id = str(record.get("family_id", ""))
                    entry = families.setdefault(
                        family_id,
                        {
                            "id": family_id,
                            "client_id": record.get("client_id"),
                            "scopes": list(record.get("scopes") or []),
                            "created_at": float(record.get("created_at", 0)),
                            "last_used_at": None,
                            "expires_at": float(record.get("expires_at", 0)),
                            "active": False,
                            "revoked": True,
                        },
                    )
                    if record.get("created_at"):
                        entry["created_at"] = min(entry["created_at"], float(record["created_at"]))
                    if record.get("last_used_at"):
                        entry["last_used_at"] = max(
                            float(entry["last_used_at"]),
                            float(record["last_used_at"]),
                        )
                    if not record.get("revoked"):
                        entry["revoked"] = False
                        expires = float(record.get("expires_at", 0))
                        if kind == "refresh" and record.get("used_at") is None:
                            entry["active"] = entry["active"] or expires > now
                        elif kind == "access":
                            entry["active"] = entry["active"] or expires > now
        result: list[dict[str, Any]] = []
        for entry in families.values():
            client = self.get_client(str(entry.get("client_id") or ""))
            result.append(
                {
                    "id": entry["id"],
                    "client_id": entry["client_id"],
                    "client_name": (client.client_name if client else None) or entry["client_id"],
                    "scopes": entry["scopes"],
                    "created_at": _iso(entry["created_at"]),
                    "last_used_at": (
                        _iso(entry["last_used_at"]) if entry["last_used_at"] else None
                    ),
                    "expires_at": _iso(entry["expires_at"]),
                    "active": bool(entry["active"] and not entry["revoked"]),
                    "revoked": bool(entry["revoked"]),
                }
            )
        result.sort(key=lambda item: item["created_at"], reverse=True)
        return result

    def revoke_family_for_user(self, user_id: str, family_id: str) -> bool:
        if not family_id:
            return False
        with self._lock:
            owned = False
            for prefix in ("mcp_oauth/access/", "mcp_oauth/refresh/"):
                for key in self._storage.list_keys():
                    if not key.startswith(prefix):
                        continue
                    try:
                        record = self._storage.read_json(key)
                    except (StorageNotFoundError, StorageCorruptionError):
                        continue
                    if (
                        isinstance(record, dict)
                        and record.get("family_id") == family_id
                        and record.get("user_id") == user_id
                    ):
                        owned = True
                        break
                if owned:
                    break
            if not owned:
                return False
            self.revoke_family(family_id)
            return True

    def prune_expired(self) -> int:
        """Delete expired authorization requests, codes, and stale expired tokens."""
        now = self._now()
        removed = 0
        with self._lock:
            for key in self._storage.list_keys():
                if not key.startswith(("mcp_oauth/requests/", "mcp_oauth/codes/")):
                    continue
                try:
                    record = self._storage.read_json(key)
                except (StorageNotFoundError, StorageCorruptionError):
                    continue
                if isinstance(record, dict) and float(record.get("expires_at", 0)) <= now:
                    self._delete_quietly(key)
                    removed += 1
        return removed

    def _delete_quietly(self, key: str) -> None:
        try:
            self._storage.delete(key)
        except StorageNotFoundError:
            pass

    @staticmethod
    def debug_redacted(record: dict[str, Any]) -> str:
        """Render record metadata without secrets (safe for diagnostics)."""
        safe = {key: value for key, value in record.items() if "token" not in key}
        return json.dumps(safe, sort_keys=True, default=str)
