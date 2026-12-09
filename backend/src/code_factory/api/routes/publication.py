"""Separate Git and Jira publication state, plus the safe Jira retry.

Every route resolves the stable user key from the authenticated session and
enforces ownership server-side. No credential or secret value is returned.
"""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, Request

from ...execution.service import ExecutionManager, ExecutionServiceError
from ..errors import AppError
from ..security import check_origin, require_csrf, require_session

router = APIRouter(tags=["publication"])


def _fail(exc: ExecutionServiceError) -> NoReturn:
    raise AppError(
        exc.message,
        code=exc.code,
        status_code=exc.status_code,
        details=exc.details,
    )


def _manager(request: Request) -> ExecutionManager:
    return request.app.state.executions


@router.get("/executions/{execution_id}/publication")
def get_publication(request: Request, execution_id: str) -> dict[str, object]:
    _, session = require_session(request)
    try:
        return _manager(request).publication_for_user(session.user_key, execution_id)
    except ExecutionServiceError as exc:
        _fail(exc)


@router.post("/executions/{execution_id}/publication/jira/retry")
async def retry_jira_publication(request: Request, execution_id: str) -> dict[str, object]:
    settings = request.app.state.settings
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, settings)
    try:
        return await _manager(request).retry_jira_publication(session.user_key, execution_id)
    except ExecutionServiceError as exc:
        _fail(exc)
