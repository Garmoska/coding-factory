"""Identity, account login, and session management endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from ...identity.base import IdentityError, UserIdentity
from ...identity.sessions import Session
from ..errors import AppError
from ..security import (
    check_login_allowed,
    check_origin,
    clear_session_cookie,
    record_login_failure,
    record_login_success,
    require_csrf,
    require_session,
    session_id_from_request,
    set_session_cookie,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["auth"])


class AccountLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class RevokeSessionRequest(BaseModel):
    ref: str = Field(min_length=1, max_length=64)


class RevokeAllSessionsRequest(BaseModel):
    keep_current: bool = False


def _session_body(session: Session, *, include_csrf: bool = True) -> dict[str, object]:
    body: dict[str, object] = {
        "authenticated": True,
        "user": {
            "user_key": session.user_key,
            "display_name": session.display_name,
            "provider": session.provider,
        },
        "expires_at": session.expires_at.isoformat(),
    }
    if include_csrf:
        body["csrf_token"] = session.csrf_token
    return body


@router.get("/auth/methods")
def auth_methods(request: Request) -> dict[str, bool]:
    """Report which local sign-in methods are available (no secrets)."""
    settings = request.app.state.settings
    return {
        "local_login": bool(
            settings.local_auth_effective and settings.local_login_one_click_effective
        ),
        "local_accounts": bool(settings.local_accounts_enabled and settings.local_auth_effective),
    }


@router.post("/auth/local-login")
def local_login(request: Request, response: Response) -> dict[str, object]:
    """Create a session for the configured local user (not SSO)."""
    settings = request.app.state.settings
    check_origin(request, settings)
    if not settings.local_auth_effective:
        raise AppError(
            "Local authentication is disabled. Configure OIDC/SSO or enable "
            "CODE_FACTORY_LOCAL_AUTH_ENABLED for local use.",
            code="identity_not_configured",
            status_code=503,
        )
    if not settings.local_login_one_click_effective:
        raise AppError(
            "One-click local login is disabled; sign in with a local account.",
            code="local_login_disabled",
            status_code=403,
        )
    try:
        user_identity = request.app.state.identity.authenticate()
    except IdentityError as exc:
        raise AppError(str(exc), code="identity_unavailable", status_code=503) from exc

    users = request.app.state.users
    user = users.ensure_local_user(
        user_identity.user_key,
        display_name=user_identity.display_name,
        auth_identity=f"{user_identity.provider}:{user_identity.user_key}",
        provider=user_identity.provider,
    )
    if not user.is_active:
        raise AppError(
            "This user account is disabled.",
            code="account_disabled",
            status_code=403,
        )
    users.record_login(user.user_id)
    session_id, session = request.app.state.sessions.create(user_identity)
    set_session_cookie(response, settings, session_id)
    logger.info("auth_login_succeeded", extra={"context": {"user_id": session.user_key}})
    return _session_body(session)


@router.post("/auth/account-login")
def account_login(
    request: Request, response: Response, body: AccountLoginRequest
) -> dict[str, object]:
    """Sign in with a local account username and password."""
    settings = request.app.state.settings
    check_origin(request, settings)
    if not settings.local_auth_effective or not settings.local_accounts_enabled:
        raise AppError(
            "Local accounts are not enabled on this instance.",
            code="local_accounts_disabled",
            status_code=403,
        )
    check_login_allowed(request, body.username)
    user = request.app.state.users.authenticate_password(body.username, body.password)
    if user is None:
        record_login_failure(request, body.username)
        logger.warning(
            "auth_login_failed",
            extra={"context": {"username": body.username.strip().lower()[:64]}},
        )
        raise AppError(
            "Invalid username or password.",
            code="invalid_credentials",
            status_code=401,
        )
    record_login_success(request, body.username)
    identity = UserIdentity(
        user_key=user.user_id,
        display_name=user.display_name,
        provider="local",
    )
    session_id, session = request.app.state.sessions.create(identity)
    set_session_cookie(response, settings, session_id)
    logger.info("auth_login_succeeded", extra={"context": {"user_id": user.user_id}})
    return _session_body(session)


@router.get("/auth/session")
def current_session(request: Request) -> dict[str, object]:
    _, session = require_session(request)
    return _session_body(session)


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    settings = request.app.state.settings
    session_id = session_id_from_request(request, settings)
    user_key = None
    if session_id:
        session = request.app.state.sessions.get(session_id)
        if session is not None:
            require_csrf(request, session)
            user_key = session.user_key
        request.app.state.sessions.delete(session_id)
    clear_session_cookie(response, settings)
    if user_key:
        logger.info("auth_logout", extra={"context": {"user_id": user_key}})
    return {"authenticated": False}


@router.get("/auth/sessions")
def list_sessions(request: Request) -> dict[str, object]:
    session_id, session = require_session(request)
    rows = request.app.state.sessions.list_user_sessions(
        session.user_key, current_session_id=session_id
    )
    return {"sessions": rows}


@router.post("/auth/sessions/revoke")
def revoke_session(
    request: Request, response: Response, body: RevokeSessionRequest
) -> dict[str, object]:
    settings = request.app.state.settings
    session_id, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, settings)
    revoked, was_current = request.app.state.sessions.revoke_user_session(
        session.user_key, body.ref, current_session_id=session_id
    )
    if not revoked:
        raise AppError("Session not found.", code="session_not_found", status_code=404)
    if was_current:
        clear_session_cookie(response, settings)
    logger.info(
        "auth_session_revoked",
        extra={"context": {"user_id": session.user_key, "current": was_current}},
    )
    return {"revoked": True, "current_revoked": was_current}


@router.post("/auth/sessions/revoke-all")
def revoke_all_sessions(
    request: Request, response: Response, body: RevokeAllSessionsRequest
) -> dict[str, object]:
    settings = request.app.state.settings
    session_id, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, settings)
    revoked = request.app.state.sessions.revoke_all_user_sessions(
        session.user_key,
        keep_session_id=session_id if body.keep_current else None,
    )
    if not body.keep_current:
        clear_session_cookie(response, settings)
    logger.info(
        "auth_sessions_revoked",
        extra={"context": {"user_id": session.user_key, "count": revoked}},
    )
    return {"revoked": revoked}
