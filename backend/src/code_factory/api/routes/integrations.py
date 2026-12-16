"""Per-user Atlassian, GitHub, and LLM integration endpoints.

No token or credential is ever returned by these routes. Every route resolves
the stable user key from the authenticated session, never from request input.
"""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, Request
from pydantic import BaseModel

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
    request.app.state.sessions.set_pending(session_id, "atlassian", pending.to_dict())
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
    try:
        tokens = await request.app.state.atlassian_oauth.exchange_code(code, pending)
        request.app.state.tokens.set("atlassian", session.user_key, tokens)
    except IntegrationError as exc:
        _fail(exc)
    request.app.state.sessions.mark_oauth_completed(session_id, "atlassian", pending.state)
    return {"provider": "atlassian", "status": "connected"}


@router.post("/integrations/atlassian/disconnect")
def atlassian_disconnect(request: Request) -> dict[str, str]:
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, request.app.state.settings)
    request.app.state.atlassian.disconnect(session.user_key)
    return {"provider": "atlassian", "status": "not_connected"}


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
    if not settings.github_client_id or settings.github_client_secret is None:
        raise AppError(
            "GitHub OAuth is not configured.",
            code="github_not_configured",
            status_code=503,
        )
    oauth = request.app.state.github_oauth
    pending = oauth.new_pending()
    request.app.state.sessions.set_pending(session_id, "github", pending.to_dict())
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
    oauth = request.app.state.github_oauth
    try:
        tokens = await oauth.exchange_code(code, pending)
        user = await oauth.fetch_user(tokens.access_token)
        request.app.state.tokens.set("github", session.user_key, tokens)
    except IntegrationError as exc:
        _fail(exc)
    request.app.state.sessions.mark_oauth_completed(session_id, "github", pending.state)
    return {"provider": "github", "status": "connected", "login": user.login}


@router.post("/integrations/github/disconnect")
def github_disconnect(request: Request) -> dict[str, str]:
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, request.app.state.settings)
    request.app.state.github.disconnect(session.user_key)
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
