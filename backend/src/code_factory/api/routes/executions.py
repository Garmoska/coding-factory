"""Ticket Execution launch, status, cancellation, worker, and History routes.

Every route resolves the stable user key from the authenticated session and
enforces ownership server-side. No credential is ever returned.
"""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ...execution.models import InvalidLaunchRequest
from ...execution.service import ExecutionManager, ExecutionServiceError
from ...identity.base import UserIdentity
from ...integrations.errors import IntegrationError
from ..errors import AppError
from ..security import check_origin, require_csrf, require_session

router = APIRouter(tags=["executions"])


class RepositoryRequest(BaseModel):
    owner: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=100)


class LaunchRequest(BaseModel):
    jira_issue_key: str = Field(min_length=1, max_length=80)
    repository: RepositoryRequest
    # Optional explicit operator override; normal clients omit it and let
    # Code Factory derive the task branch from the Jira issue and conventions.
    source_branch: str | None = Field(default=None, max_length=255)
    # Accepted for compatibility only. The Jira ticket is authoritative: the
    # Runtime reads its summary/description itself and ignores this value.
    jira_issue_summary: str | None = Field(default=None, max_length=500)


def _fail(exc: ExecutionServiceError) -> NoReturn:
    raise AppError(
        exc.message,
        code=exc.code,
        status_code=exc.status_code,
        details=exc.details,
    )


def _manager(request: Request) -> ExecutionManager:
    return request.app.state.executions


@router.get("/worker")
def worker_status(request: Request) -> dict[str, object]:
    _, session = require_session(request)
    return _manager(request).worker_view(session.user_key)


@router.post("/executions", status_code=201)
async def launch_execution(request: Request, body: LaunchRequest) -> dict[str, object]:
    settings = request.app.state.settings
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, settings)

    try:
        token = await request.app.state.git_credentials.access_token(session.user_key)
    except IntegrationError as exc:
        raise AppError(
            "GitHub is not connected for this user.",
            code="github_not_connected",
            status_code=409,
        ) from exc

    llm_readiness = request.app.state.llm_readiness
    if not llm_readiness.available:
        state = llm_readiness.state
        raise AppError(
            "The LLM endpoint is not available; new Executions are disabled.",
            code="llm_unavailable",
            status_code=409,
            details={"status": state.status, "reason": state.reason},
        )

    try:
        record = await _manager(request).launch_with_planning(
            owner=UserIdentity(
                user_key=session.user_key,
                display_name=session.display_name,
                provider=session.provider,
            ),
            jira_issue_key=body.jira_issue_key,
            repository_owner=body.repository.owner,
            repository_name=body.repository.name,
            source_branch=body.source_branch,
            jira_issue_summary=body.jira_issue_summary,
            github_token=token,
        )
    except InvalidLaunchRequest as exc:
        raise AppError(
            str(exc),
            code="invalid_launch_request",
            status_code=422,
        ) from exc
    except ExecutionServiceError as exc:
        _fail(exc)
    return record.to_public_dict()


@router.get("/executions")
def list_executions(request: Request) -> dict[str, object]:
    _, session = require_session(request)
    records = _manager(request).list_for_user(session.user_key)
    return {"executions": [record.to_public_dict() for record in records]}


@router.get("/executions/{execution_id}")
def get_execution(request: Request, execution_id: str) -> dict[str, object]:
    _, session = require_session(request)
    try:
        record = _manager(request).get_for_user(session.user_key, execution_id)
    except ExecutionServiceError as exc:
        _fail(exc)
    return record.to_public_dict()


@router.get("/executions/{execution_id}/history")
def get_execution_history(request: Request, execution_id: str) -> dict[str, object]:
    _, session = require_session(request)
    try:
        record, events = _manager(request).history_for_user(session.user_key, execution_id)
    except ExecutionServiceError as exc:
        _fail(exc)
    return {"execution": record.to_public_dict(), "events": events}


@router.get("/executions/{execution_id}/init")
def get_execution_init(request: Request, execution_id: str) -> dict[str, object]:
    """Return the separate INIT operation status/result for an owned Execution."""
    _, session = require_session(request)
    try:
        init_record = _manager(request).init_for_user(session.user_key, execution_id)
    except ExecutionServiceError as exc:
        _fail(exc)
    return init_record.to_public_dict()


@router.get("/executions/{execution_id}/plan")
def get_execution_plan(request: Request, execution_id: str) -> dict[str, object]:
    """Return the current validated Execution Plan for an owned Execution."""
    _, session = require_session(request)
    try:
        plan = _manager(request).plan_for_user(session.user_key, execution_id)
    except ExecutionServiceError as exc:
        _fail(exc)
    return plan.to_public_dict()


@router.get("/executions/{execution_id}/workflow")
def get_execution_workflow(request: Request, execution_id: str) -> dict[str, object]:
    """Return the engineering workflow result for an owned Execution."""
    _, session = require_session(request)
    try:
        workflow = _manager(request).workflow_for_user(session.user_key, execution_id)
    except ExecutionServiceError as exc:
        _fail(exc)
    return workflow.to_public_dict()


@router.post("/executions/{execution_id}/cancel")
def cancel_execution(request: Request, execution_id: str) -> dict[str, object]:
    settings = request.app.state.settings
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, settings)
    try:
        record = _manager(request).cancel(session.user_key, execution_id)
    except ExecutionServiceError as exc:
        _fail(exc)
    return record.to_public_dict()
