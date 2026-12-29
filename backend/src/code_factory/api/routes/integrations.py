"""Per-user Atlassian, GitHub, and LLM integration endpoints.

No token or credential is ever returned by these routes. Every route resolves
the stable user key from the authenticated session, never from request input.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, NoReturn

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ...integrations.atlassian.oauth import PendingAuthorization as AtlassianPending
from ...integrations.errors import IntegrationError
from ...integrations.github.oauth import PendingAuthorization as GitHubPending
from ...integrations.oauth.pkce import states_match
from ..errors import AppError
from ..security import check_origin, require_csrf, require_session

router = APIRouter(tags=["integrations"])


def _fail(exc: IntegrationError) -> NoReturn:
    raise AppError(
        exc.message,
        code=exc.code,
        status_code=exc.status_code,
    )


class CommentRequest(BaseModel):
    comment: str


class SelectSiteRequest(BaseModel):
    cloud_id: str = Field(min_length=1, max_length=200)


def _update_integration_metadata(
    request: Request, user_key: str, provider: str, fields: dict[str, Any]
) -> None:
    users = getattr(request.app.state, "users", None)
    if users is None:
        return
    user = users.get_by_id(user_key)
    existing = dict(user.integrations.get(provider, {})) if user else {}
    users.update_integration(user_key, provider, {**existing, **fields})


def _pending_dict(value: Any) -> dict[str, Any]:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, dict):
        return value
    raise AppError("Authorization state is invalid.", code="oauth_state_invalid", status_code=400)


# ---- Atlassian --------------------------------------------------------------


@router.get("/integrations/atlassian/status")
async def atlassian_status(request: Request, attempt: str | None = None) -> dict[str, object]:
    session_id, session = require_session(request)
    status = await request.app.state.atlassian.status(session.user_key)
    payload: dict[str, object] = {"provider": "atlassian", "status": status}
    if attempt:
        payload["attempt_completed"] = request.app.state.sessions.oauth_attempt_completed(
            session_id, "atlassian", attempt
        )
    return payload


@router.post("/integrations/atlassian/connect")
async def atlassian_connect(request: Request) -> dict[str, str]:
    session_id, session = require_session(request)
    require_csrf(request, session)
    settings = request.app.state.settings
    check_origin(request, settings)
    if not settings.atlassian_configured:
        raise AppError(
            "Atlassian is not configured.",
            code="atlassian_not_configured",
            status_code=503,
        )
    oauth = request.app.state.atlassian_oauth
    pending = oauth.new_pending()
    request.app.state.sessions.set_pending(session_id, "atlassian", _pending_dict(pending))
    try:
        url = await oauth.build_authorization_url(pending)
    except IntegrationError as exc:
        _fail(exc)
    return {"authorization_url": url, "attempt": pending.state}


@router.get("/integrations/atlassian/callback")
async def atlassian_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> dict[str, str]:
    session_id, session = require_session(request)
    pending_raw = request.app.state.sessions.take_pending(session_id, "atlassian")
    if error is not None:
        raise AppError(
            "Atlassian returned an authorization error.",
            code="oauth_callback_error",
            status_code=400,
        )
    if pending_raw is None:
        raise AppError(
            "No Atlassian authorization is in progress.",
            code="oauth_state_missing",
            status_code=400,
        )
    oauth = request.app.state.atlassian_oauth
    if hasattr(oauth, "pending_from_dict"):
        pending = oauth.pending_from_dict(pending_raw)
    else:
        pending = AtlassianPending.from_dict(pending_raw)
    if not states_match(pending.state, state):
        raise AppError(
            "OAuth state did not match.",
            code="oauth_state_mismatch",
            status_code=400,
        )
    if not code:
        raise AppError(
            "Atlassian did not return an authorization code.",
            code="oauth_code_missing",
            status_code=400,
        )
    provider_key = getattr(oauth, "provider", "atlassian")
    try:
        tokens = await oauth.exchange_code(code, pending)
        request.app.state.tokens.set(provider_key, session.user_key, tokens)
    except IntegrationError as exc:
        _fail(exc)
    _update_integration_metadata(
        request,
        session.user_key,
        "atlassian",
        {
            "mode": request.app.state.settings.atlassian_auth_mode,
            "last_connected_at": datetime.now(UTC).isoformat(),
        },
    )
    adapter = request.app.state.atlassian
    if hasattr(adapter, "after_connect"):
        try:
            await adapter.after_connect(session.user_key)
        except IntegrationError as exc:
            _fail(exc)
    request.app.state.sessions.mark_oauth_completed(session_id, "atlassian", pending.state)
    return {"provider": "atlassian", "status": "connected"}


@router.post("/integrations/atlassian/disconnect")
async def atlassian_disconnect(request: Request) -> dict[str, str]:
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, request.app.state.settings)
    adapter = request.app.state.atlassian
    if hasattr(adapter, "revoke_and_disconnect"):
        await adapter.revoke_and_disconnect(session.user_key)
    else:
        adapter.disconnect(session.user_key)
    _update_integration_metadata(request, session.user_key, "atlassian", {})
    users = getattr(request.app.state, "users", None)
    if users is not None:
        users.remove_integration(session.user_key, "atlassian")
    return {"provider": "atlassian", "status": "not_connected"}


@router.get("/integrations/atlassian/sites")
async def atlassian_sites(request: Request) -> dict[str, object]:
    _, session = require_session(request)
    adapter = request.app.state.atlassian
    sites: list[dict[str, Any]] = []
    if hasattr(adapter, "list_sites"):
        try:
            sites = [site.to_dict() for site in await adapter.list_sites(session.user_key)]
        except IntegrationError as exc:
            _fail(exc)
    else:
        users = getattr(request.app.state, "users", None)
        user = users.get_by_id(session.user_key) if users else None
        cached = user.integrations.get("atlassian", {}).get("sites") if user else None
        if isinstance(cached, list):
            sites = [item for item in cached if isinstance(item, dict)]
    selected = None
    if hasattr(adapter, "selected_site"):
        selected = adapter.selected_site(session.user_key)
    return {
        "mode": request.app.state.settings.atlassian_auth_mode,
        "sites": sites,
        "selected_site": selected,
    }


@router.post("/integrations/atlassian/sites/select")
async def atlassian_select_site(request: Request, body: SelectSiteRequest) -> dict[str, object]:
    settings = request.app.state.settings
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, settings)
    adapter = request.app.state.atlassian
    if not hasattr(adapter, "select_site"):
        raise AppError(
            "Jira site selection requires the Atlassian 3LO integration mode.",
            code="atlassian_site_selection_unsupported",
            status_code=409,
        )
    try:
        await adapter.select_site(session.user_key, body.cloud_id)
        sites = [site.to_dict() for site in await adapter.list_sites(session.user_key)]
    except IntegrationError as exc:
        _fail(exc)
    return {
        "mode": settings.atlassian_auth_mode,
        "sites": sites,
        "selected_site": adapter.selected_site(session.user_key),
    }


@router.get("/integrations/atlassian/issues/{issue_key}")
async def atlassian_issue(issue_key: str, request: Request) -> dict[str, object]:
    _, session = require_session(request)
    try:
        view = await request.app.state.atlassian.find_issue(session.user_key, issue_key)
    except IntegrationError as exc:
        _fail(exc)
    return {
        "issue_key": issue_key.upper(),
        "fields": [{"label": label, "value": value} for label, value in view.fields],
        "structured": view.structured,
    }


@router.post("/integrations/atlassian/issues/{issue_key}/comments")
async def atlassian_add_comment(
    issue_key: str, payload: CommentRequest, request: Request
) -> dict[str, str]:
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, request.app.state.settings)
    try:
        result = await request.app.state.atlassian.add_comment(
            session.user_key, issue_key, payload.comment
        )
    except IntegrationError as exc:
        _fail(exc)
    return {
        "issue_key": result.issue_key,
        "tool": result.tool_name,
        "raw_text": result.raw_text,
    }


# ---- GitHub -----------------------------------------------------------------


@router.get("/integrations/github/status")
async def github_status(request: Request, attempt: str | None = None) -> dict[str, object]:
    session_id, session = require_session(request)
    status = await request.app.state.github.status(session.user_key)
    payload: dict[str, object] = {"provider": "github", "status": status}
    if attempt:
        payload["attempt_completed"] = request.app.state.sessions.oauth_attempt_completed(
            session_id, "github", attempt
        )
    return payload


@router.post("/integrations/github/connect")
def github_connect(request: Request) -> dict[str, str]:
    session_id, session = require_session(request)
    require_csrf(request, session)
    settings = request.app.state.settings
    check_origin(request, settings)
    if not settings.github_configured:
        raise AppError(
            "GitHub is not configured.",
            code="github_not_configured",
            status_code=503,
        )
    oauth = request.app.state.github_oauth
    pending = oauth.new_pending()
    request.app.state.sessions.set_pending(session_id, "github", _pending_dict(pending))
    try:
        url = oauth.build_authorization_url(pending)
    except IntegrationError as exc:
        _fail(exc)
    return {"authorization_url": url, "attempt": pending.state}


@router.get("/integrations/github/callback")
async def github_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> dict[str, str]:
    session_id, session = require_session(request)
    pending_raw = request.app.state.sessions.take_pending(session_id, "github")
    if error is not None:
        raise AppError(
            "GitHub returned an authorization error.",
            code="oauth_callback_error",
            status_code=400,
        )
    if pending_raw is None:
        raise AppError(
            "No GitHub authorization is in progress.",
            code="oauth_state_missing",
            status_code=400,
        )
    oauth = request.app.state.github_oauth
    if hasattr(oauth, "pending_from_dict"):
        pending = oauth.pending_from_dict(pending_raw)
    else:
        pending = GitHubPending.from_dict(pending_raw)
    if not states_match(pending.state, state):
        raise AppError(
            "OAuth state did not match.",
            code="oauth_state_mismatch",
            status_code=400,
        )
    if not code:
        raise AppError(
            "GitHub did not return an authorization code.",
            code="oauth_code_missing",
            status_code=400,
        )
    provider_key = getattr(oauth, "provider", "github")
    try:
        tokens = await oauth.exchange_code(code, pending)
        user = await oauth.fetch_user(tokens.access_token)
        request.app.state.tokens.set(provider_key, session.user_key, tokens)
    except IntegrationError as exc:
        _fail(exc)
    settings = request.app.state.settings
    _update_integration_metadata(
        request,
        session.user_key,
        "github",
        {
            "mode": settings.github_effective_auth_mode,
            "account": user.login,
            "account_name": user.display_name,
            "last_connected_at": datetime.now(UTC).isoformat(),
        },
    )
    adapter = request.app.state.github
    if hasattr(adapter, "on_connected"):
        try:
            await adapter.on_connected(session.user_key, user)
        except IntegrationError:
            # Authorization is stored; installation discovery can be retried.
            pass
    request.app.state.sessions.mark_oauth_completed(session_id, "github", pending.state)
    return {"provider": "github", "status": "connected", "login": user.login}


@router.post("/integrations/github/disconnect")
async def github_disconnect(request: Request) -> dict[str, str]:
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, request.app.state.settings)
    adapter = request.app.state.github
    if hasattr(adapter, "revoke_and_disconnect"):
        await adapter.revoke_and_disconnect(session.user_key)
    else:
        adapter.disconnect(session.user_key)
    users = getattr(request.app.state, "users", None)
    if users is not None:
        users.remove_integration(session.user_key, "github")
    return {"provider": "github", "status": "not_connected"}


@router.get("/integrations/github/repositories")
async def github_repositories(request: Request, query: str | None = None) -> dict[str, object]:
    _, session = require_session(request)
    try:
        result = await request.app.state.github.list_repositories(session.user_key, query)
    except IntegrationError as exc:
        _fail(exc)
    return {
        "tool": result.tool_name,
        "repositories": [
            {
                "owner": repository.owner,
                "name": repository.name,
                "full_name": repository.full_name,
                "default_branch": repository.default_branch,
                "private": repository.private,
                "url": repository.url,
            }
            for repository in result.repositories
        ],
    }


@router.get("/integrations/github/repositories/{owner}/{repo}")
async def github_repository(owner: str, repo: str, request: Request) -> dict[str, object]:
    _, session = require_session(request)
    try:
        repository = await request.app.state.github.get_repository(session.user_key, owner, repo)
    except IntegrationError as exc:
        _fail(exc)
    return {
        "owner": repository.owner,
        "name": repository.name,
        "full_name": repository.full_name,
        "default_branch": repository.default_branch,
        "private": repository.private,
        "url": repository.url,
    }


@router.get("/integrations/overview")
async def integrations_overview(request: Request) -> dict[str, object]:
    """Safe per-user integration metadata for the unified integrations UI."""
    _, session = require_session(request)
    settings = request.app.state.settings
    users = request.app.state.users
    user = users.get_by_id(session.user_key)
    metadata = dict(user.integrations) if user else {}
    jira_meta = dict(metadata.get("atlassian", {}))
    github_meta = dict(metadata.get("github", {}))
    try:
        jira_status = await request.app.state.atlassian.status(session.user_key)
    except IntegrationError:
        jira_status = "unavailable"
    try:
        github_status = await request.app.state.github.status(session.user_key)
    except IntegrationError:
        github_status = "unavailable"
    github_adapter = request.app.state.github
    install_url = getattr(github_adapter, "install_url", None)
    permissions = github_meta.get("permissions")
    return {
        "jira": {
            "mode": settings.atlassian_auth_mode,
            "status": jira_status,
            "selected_site": jira_meta.get("selected_site"),
            "sites": jira_meta.get("sites") if isinstance(jira_meta.get("sites"), list) else [],
            "account": jira_meta.get("account"),
            "site_url": jira_meta.get("site_url"),
            "last_connected_at": jira_meta.get("last_connected_at"),
            "available": settings.atlassian_configured,
        },
        "github": {
            "mode": settings.github_effective_auth_mode,
            "status": github_status,
            "account": github_meta.get("account"),
            "account_name": github_meta.get("account_name"),
            "installations": (
                github_meta.get("installations")
                if isinstance(github_meta.get("installations"), list)
                else []
            ),
            "install_url": install_url,
            "last_connected_at": github_meta.get("last_connected_at"),
            "available": settings.github_configured,
            "required_permissions": permissions or {"contents": "write", "metadata": "read"},
        },
    }


# ---- LLM --------------------------------------------------------------------


@router.get("/integrations/llm/readiness")
def llm_readiness(request: Request) -> dict[str, object]:
    """Return the persisted system readiness state; never the API key."""
    require_session(request)
    return request.app.state.llm_readiness.state.to_dict()


@router.post("/integrations/llm/readiness/refresh")
async def refresh_llm_readiness(request: Request) -> dict[str, object]:
    """Run the configured LLM capability check now and return the new state."""
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, request.app.state.settings)
    state = await request.app.state.llm_readiness.refresh()
    return state.to_dict()
