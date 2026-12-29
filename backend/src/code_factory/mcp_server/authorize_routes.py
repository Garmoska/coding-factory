"""Human login/consent pages for remote MCP OAuth and connection management API.

The pages reuse Code Factory's server-side session cookie. No token or secret
is rendered into HTML. Forms are plain urlencoded forms (no multipart), and the
consent page carries CSP/no-store headers.
"""

from __future__ import annotations

import hmac
import html
import logging
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import AnyHttpUrl

from ..api.errors import AppError
from ..api.security import (
    check_login_allowed,
    check_origin,
    record_login_failure,
    record_login_success,
    require_csrf,
    require_session,
    set_session_cookie,
)
from ..identity.base import UserIdentity

logger = logging.getLogger(__name__)

router = APIRouter(tags=["mcp-oauth"])

_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


def _page(title: str, body: str, *, status_code: int = 200) -> HTMLResponse:
    document = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
body{{font-family:system-ui,sans-serif;background:#f4f6f4;color:#1d2b1f;
margin:0;padding:2rem}}
main{{max-width:30rem;margin:0 auto;background:#fff;border:1px solid #d5ddd6;
border-radius:12px;padding:1.5rem}}
h1{{font-size:1.25rem;margin-top:0}}
label{{display:block;margin:.75rem 0 .25rem}}
input[type=text],input[type=password]{{width:100%;padding:.5rem;
border:1px solid #b8c4ba;border-radius:6px}}
button{{margin-top:1rem;padding:.55rem 1rem;border-radius:6px;
border:1px solid #2c5d36;background:#2c5d36;color:#fff;cursor:pointer}}
button.deny{{background:#fff;color:#7a1f1f;border-color:#7a1f1f;margin-left:.5rem}}
.error{{background:#fdecec;border:1px solid #e3a5a5;padding:.6rem;
border-radius:6px;margin:.75rem 0}}
.hint{{color:#5c6b5e;font-size:.9rem}}
code{{background:#eef2ee;padding:.1rem .3rem;border-radius:4px}}
</style></head>
<body><main><p class="hint">Code Factory</p>{body}</main></body>
</html>"""
    return HTMLResponse(document, status_code=status_code, headers=_SECURITY_HEADERS)


async def _parse_form(request: Request) -> dict[str, str]:
    """Parse a urlencoded form body without a multipart dependency."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {"", "application/x-www-form-urlencoded"}:
        return {}
    body = await request.body()
    if len(body) > 64 * 1024:
        return {}
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return {}
    parsed = parse_qsl(text, keep_blank_values=True, max_num_fields=40)
    return {key: value for key, value in parsed}


def _append_query(uri: str, params: dict[str, str | None]) -> str:
    parsed = urlsplit(uri)
    query = parse_qsl(parsed.query, keep_blank_values=True)
    query.extend((key, value) for key, value in params.items() if value is not None)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ""))


def _provider(request: Request) -> Any | None:
    return getattr(request.app.state, "mcp_oauth_provider", None)


def _current_session(request: Request):
    settings = request.app.state.settings
    session_id = request.cookies.get(settings.session_cookie_name)
    if not session_id:
        return None, None
    session = request.app.state.sessions.get(session_id)
    if session is None:
        return None, None
    user = request.app.state.users.get_by_id(session.user_key)
    if user is None or not user.is_active:
        return None, None
    return session_id, session


def _login_page(
    request_id: str, *, error: str | None = None, status_code: int = 200
) -> HTMLResponse:
    error_html = f'<p class="error">{html.escape(error)}</p>' if error else ""
    body = f"""
<h1>Sign in to authorize Code Factory MCP</h1>
<p class="hint">Use your Code Factory local account. This request is short-lived and single-use.</p>
{error_html}
<form method="post" action="/oauth/authorize/login">
  <input type="hidden" name="request_id" value="{html.escape(request_id)}">
  <label for="username">Username</label>
  <input id="username" name="username" type="text" autocomplete="username" required>
  <label for="password">Password</label>
  <input id="password" name="password" type="password" autocomplete="current-password" required>
  <button type="submit">Sign in</button>
</form>"""
    return _page("Authorize Code Factory MCP", body, status_code=status_code)


def _consent_page(
    request_id: str,
    *,
    client_name: str,
    scopes: list[str],
    resource: str,
    user_id: str,
    csrf_token: str,
) -> HTMLResponse:
    scope_items = "".join(f"<li><code>{html.escape(scope)}</code></li>" for scope in scopes)
    body = f"""
<h1>Authorize {html.escape(client_name)}</h1>
<p><strong>{html.escape(client_name)}</strong> is requesting access to the Code Factory MCP
endpoint for user <code>{html.escape(user_id)}</code>.</p>
<p class="hint">Resource: <code>{html.escape(resource)}</code></p>
<p>Requested scopes:</p>
<ul>{scope_items}</ul>
<form method="post" action="/oauth/authorize/decision">
  <input type="hidden" name="request_id" value="{html.escape(request_id)}">
  <input type="hidden" name="csrf_token" value="{html.escape(csrf_token)}">
  <button type="submit" name="decision" value="approve">Approve</button>
  <button type="submit" name="decision" value="deny" class="deny">Deny</button>
</form>"""
    return _page("Authorize Code Factory MCP", body)


@router.get("/oauth/authorize")
async def authorize_page(request: Request, request_id: str = "") -> Response:
    provider = _provider(request)
    if provider is None:
        return _page(
            "Authorization unavailable",
            "<h1>Authorization unavailable</h1><p>Remote MCP OAuth is not configured.</p>",
            status_code=404,
        )
    pending = provider.get_pending_request(request_id)
    if pending is None:
        return _page(
            "Authorization request expired",
            "<h1>Authorization request expired</h1>"
            "<p>Return to your MCP client and start authorization again.</p>",
            status_code=400,
        )
    _session_id, session = _current_session(request)
    if session is None:
        return _login_page(request_id)
    return _consent_page(
        request_id,
        client_name=str(pending.get("client_name") or pending.get("client_id")),
        scopes=list(pending.get("scopes") or []),
        resource=str(pending.get("resource") or ""),
        user_id=session.user_key,
        csrf_token=session.csrf_token,
    )


@router.post("/oauth/authorize/login")
async def authorize_login(request: Request) -> Response:
    settings = request.app.state.settings
    check_origin(request, settings)
    provider = _provider(request)
    if provider is None:
        return _page("Authorization unavailable", "<h1>OAuth is not configured.</h1>", 404)
    form = await _parse_form(request)
    request_id = form.get("request_id", "")
    pending = provider.get_pending_request(request_id)
    if pending is None:
        return _page(
            "Authorization request expired",
            "<h1>Authorization request expired</h1>"
            "<p>Return to your MCP client and start authorization again.</p>",
            status_code=400,
        )
    if not (settings.local_auth_effective and settings.local_accounts_enabled):
        logger.warning("mcp_oauth_login_unavailable", extra={"context": {}})
        return _login_page(
            request_id,
            error="Local account sign-in is not enabled on this instance.",
        )
    username = form.get("username", "")
    password = form.get("password", "")
    try:
        check_login_allowed(request, username)
    except AppError as exc:
        response = _login_page(
            request_id,
            error="Too many failed sign-in attempts. Try again later.",
            status_code=exc.status_code,
        )
        for header, value in exc.headers.items():
            response.headers[header] = value
        return response
    user = request.app.state.users.authenticate_password(username, password)
    if user is None:
        record_login_failure(request, username)
        logger.warning(
            "mcp_oauth_login_failed",
            extra={"context": {"username": username.strip().lower()[:64]}},
        )
        return _login_page(
            request_id,
            error="Invalid username or password.",
            status_code=401,
        )
    record_login_success(request, username)
    session_id, _session = request.app.state.sessions.create(
        UserIdentity(
            user_key=user.user_id,
            display_name=user.display_name,
            provider="local",
        )
    )
    logger.info(
        "mcp_oauth_login_succeeded",
        extra={"context": {"user_id": user.user_id}},
    )
    response = RedirectResponse(url=f"/oauth/authorize?request_id={request_id}", status_code=303)
    set_session_cookie(response, settings, session_id)
    return response


@router.post("/oauth/authorize/decision")
async def authorize_decision(request: Request) -> Response:
    settings = request.app.state.settings
    check_origin(request, settings)
    provider = _provider(request)
    if provider is None:
        return _page("Authorization unavailable", "<h1>OAuth is not configured.</h1>", 404)
    form = await _parse_form(request)
    request_id = form.get("request_id", "")
    pending = provider.get_pending_request(request_id)
    if pending is None:
        return _page(
            "Authorization request expired",
            "<h1>Authorization request expired</h1>"
            "<p>Return to your MCP client and start authorization again.</p>",
            status_code=400,
        )
    session_id, session = _current_session(request)
    if session is None:
        return RedirectResponse(url=f"/oauth/authorize?request_id={request_id}", status_code=303)
    csrf = form.get("csrf_token", "")
    if not csrf or not hmac.compare_digest(csrf, session.csrf_token):
        raise AppError("Invalid or missing CSRF token.", code="csrf_failed", status_code=403)
    decision = form.get("decision", "")
    redirect_uri = str(pending["redirect_uri"])
    state = pending.get("state")
    # RFC 9207: identify the issuer in authorization responses (advertised in
    # AS metadata as authorization_response_iss_parameter_supported). The
    # value must match the AS metadata ``issuer`` string byte-for-byte, which
    # the URL model serializes with a trailing slash for an origin-only URL.
    issuer = str(AnyHttpUrl(settings.mcp_public_base_url)) if settings.mcp_public_base_url else None
    if decision == "deny":
        provider.deny_request(request_id)
        response = RedirectResponse(
            url=_append_query(
                redirect_uri,
                {"error": "access_denied", "state": state, "iss": issuer},
            ),
            status_code=302,
        )
        response.headers["Cache-Control"] = "no-store"
        return response
    if decision != "approve":
        return _page("Invalid decision", "<h1>Invalid authorization decision.</h1>", 400)
    approved = provider.approve_request(request_id, session.user_key)
    if approved is None:
        return _page(
            "Authorization failed",
            "<h1>Authorization failed</h1><p>The request expired or the user is inactive.</p>",
            status_code=400,
        )
    response = RedirectResponse(
        url=_append_query(
            str(approved["redirect_uri"]),
            {"code": approved["code"], "state": approved.get("state"), "iss": issuer},
        ),
        status_code=302,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


# ---- Web UI API for MCP authorization management ----------------------


@router.get("/api/mcp/authorizations")
def list_mcp_authorizations(request: Request) -> dict[str, Any]:
    _, session = require_session(request)
    provider = _provider(request)
    if provider is None:
        return {"oauth_enabled": False, "authorizations": []}
    return {
        "oauth_enabled": True,
        "authorizations": provider.list_authorizations(session.user_key),
    }


@router.post("/api/mcp/authorizations/{family_id}/revoke")
def revoke_mcp_authorization(family_id: str, request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, settings)
    provider = _provider(request)
    if provider is None:
        raise AppError(
            "Remote MCP OAuth is not configured.",
            code="mcp_oauth_not_configured",
            status_code=404,
        )
    if not provider.revoke_family_for_user(session.user_key, family_id):
        raise AppError(
            "Authorization not found.",
            code="mcp_authorization_not_found",
            status_code=404,
        )
    return {
        "revoked": True,
        "authorizations": provider.list_authorizations(session.user_key),
    }
