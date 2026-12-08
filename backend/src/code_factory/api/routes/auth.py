"""Local identity and session endpoints (open-source default)."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from ...identity.base import IdentityError
from ...identity.sessions import Session
from ..errors import AppError
from ..security import (
    check_origin,
    clear_session_cookie,
    require_csrf,
    require_session,
    session_id_from_request,
    set_session_cookie,
)

router = APIRouter(tags=["auth"])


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
    try:
        user = request.app.state.identity.authenticate()
    except IdentityError as exc:
        raise AppError(str(exc), code="identity_unavailable", status_code=503) from exc

    session_id, session = request.app.state.sessions.create(user)
    set_session_cookie(response, settings, session_id)
    return _session_body(session)


@router.get("/auth/session")
def current_session(request: Request) -> dict[str, object]:
    _, session = require_session(request)
    return _session_body(session)


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    settings = request.app.state.settings
    session_id = session_id_from_request(request, settings)
    if session_id:
        session = request.app.state.sessions.get(session_id)
        if session is not None:
            require_csrf(request, session)
        request.app.state.sessions.delete(session_id)
    clear_session_cookie(response, settings)
    return {"authenticated": False}
