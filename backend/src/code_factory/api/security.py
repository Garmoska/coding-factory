"""Session cookie, CSRF, and origin helpers for protected routes."""

from __future__ import annotations

import hmac
from urllib.parse import urlsplit

from fastapi import Request, Response

from ..core.config import Settings
from ..identity.sessions import Session
from .errors import AppError


def session_id_from_request(request: Request, settings: Settings) -> str | None:
    return request.cookies.get(settings.session_cookie_name)


def require_session(request: Request) -> tuple[str, Session]:
    settings: Settings = request.app.state.settings
    session_id = session_id_from_request(request, settings)
    if not session_id:
        raise AppError(
            "Authentication required.",
            code="authentication_required",
            status_code=401,
        )
    session = request.app.state.sessions.get(session_id)
    if session is None:
        raise AppError(
            "Your session expired; sign in again.",
            code="session_expired",
            status_code=401,
        )
    return session_id, session


def require_csrf(request: Request, session: Session) -> None:
    token = request.headers.get("X-CSRF-Token")
    if not token or not hmac.compare_digest(token, session.csrf_token):
        raise AppError(
            "Invalid or missing CSRF token.",
            code="csrf_failed",
            status_code=403,
        )


def _identity(value: str, *, default_scheme: str) -> tuple[str, str, int] | None:
    if not value or value == "null":
        return None
    parsed = urlsplit(value if "://" in value else f"//{value}")
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    scheme = (parsed.scheme or default_scheme).lower()
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else 0
    return scheme, host, port


def check_origin(request: Request, settings: Settings) -> None:
    """Allow configured origins and the request's own origin.

    The local-login/test page is served from the same host as the API, so its
    browser ``Origin`` must be accepted even though it is not in the CORS list.
    Cross-origin requests are still rejected. Browserless requests without an
    ``Origin`` header are allowed.
    """
    origin = request.headers.get("origin")
    if not origin:
        return
    if origin in settings.cors_origin_list:
        return

    forwarded_proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    request_scheme = forwarded_proto.split(",")[0].strip().lower() or "http"
    origin_identity = _identity(origin, default_scheme=request_scheme)
    host_identity = _identity(request.headers.get("host", ""), default_scheme=request_scheme)
    if origin_identity and host_identity and origin_identity == host_identity:
        return

    raise AppError(
        "Origin not allowed.",
        code="origin_not_allowed",
        status_code=403,
    )


def set_session_cookie(response: Response, settings: Settings, session_id: str) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_id,
        max_age=settings.session_absolute_timeout_hours * 3600,
        httponly=True,
        secure=settings.session_cookie_secure_effective,
        samesite=settings.session_cookie_samesite,
        path="/",
        domain=settings.session_cookie_domain,
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        domain=settings.session_cookie_domain,
    )
