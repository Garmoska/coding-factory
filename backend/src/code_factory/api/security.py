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
    # A disabled or removed account must lose existing Web sessions too, not
    # just be blocked from new sign-ins.
    users = getattr(request.app.state, "users", None)
    if users is not None:
        try:
            user = users.get_by_id(session.user_key)
        except Exception:  # noqa: BLE001 - fail closed on unusable user storage
            user = None
        if user is None or not user.is_active:
            request.app.state.sessions.delete(session_id)
            raise AppError(
                "This account is disabled or unavailable.",
                code="account_disabled",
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


def _parse_origin_or_host(value: str, *, require_scheme: bool) -> tuple[str, int | None] | None:
    if not value or value == "null":
        return None
    if "://" in value:
        parsed = urlsplit(value)
        if parsed.username or parsed.password or parsed.fragment:
            return None
        if parsed.query or parsed.path not in {"", "/"}:
            return None
        if parsed.scheme.lower() not in {"http", "https"}:
            return None
    elif require_scheme:
        return None
    else:
        parsed = urlsplit(f"//{value}")
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    return host, port


def check_origin(request: Request, settings: Settings) -> None:
    """Allow configured origins and same-host browser origins.

    Browser requests include an ``Origin`` header for cross-site form/fetch
    requests. The local-login/test page is served from the same host as the
    API, so its ``Origin`` is accepted even though it is not in the CORS list.
    Forwarded headers (``X-Forwarded-Proto``/``Host``) are never consulted, so
    a client cannot spoof the scheme to change the decision; scheme/port
    differences introduced by a TLS-terminating proxy are tolerated when both
    sides identify the same host without pinned ports.
    """
    origin = request.headers.get("origin")
    if not origin:
        return
    if origin in settings.cors_origin_list:
        return

    origin_identity = _parse_origin_or_host(origin, require_scheme=True)
    host_identity = _parse_origin_or_host(request.headers.get("host", ""), require_scheme=False)
    if origin_identity and host_identity:
        origin_host, origin_port = origin_identity
        host_host, host_port = host_identity
        if origin_host == host_host:
            if origin_port is None and host_port is None:
                return
            if origin_port is not None and host_port is not None and origin_port == host_port:
                return

    raise AppError(
        "Origin not allowed.",
        code="origin_not_allowed",
        status_code=403,
    )


def client_address(request: Request) -> str:
    """Return the connecting peer address (never a client-supplied header)."""
    client = request.client
    return (client.host if client and client.host else "") or "unknown"


def _throttle(request: Request) -> object | None:
    return getattr(request.app.state, "login_throttle", None)


def check_login_allowed(request: Request, username: str) -> None:
    """Reject a sign-in attempt while the account or client is throttled."""
    throttle = _throttle(request)
    retry_after = getattr(throttle, "retry_after", None)
    if not callable(retry_after):
        return
    wait = int(retry_after(username=username, client=client_address(request)))
    if wait > 0:
        raise AppError(
            "Too many failed sign-in attempts. Try again later.",
            code="login_rate_limited",
            status_code=429,
            details={"retry_after_seconds": wait},
            headers={"Retry-After": str(wait)},
        )


def record_login_failure(request: Request, username: str) -> None:
    record = getattr(_throttle(request), "record_failure", None)
    if callable(record):
        record(username=username, client=client_address(request))


def record_login_success(request: Request, username: str) -> None:
    record = getattr(_throttle(request), "record_success", None)
    if callable(record):
        record(username=username, client=client_address(request))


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
