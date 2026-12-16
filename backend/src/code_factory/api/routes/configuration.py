"""Configuration request API: owner-authorized metadata and value submission.

The submit endpoint accepts values but never echoes them. Ownership is checked
server-side; CSRF and origin checks apply to the state-changing endpoint.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, NoReturn

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ...configuration.models import ConfigurationError
from ...execution.models import ExecutionStatus
from ...execution.service import ExecutionManager, ExecutionServiceError
from ..errors import AppError
from ..security import check_origin, require_csrf, require_session

router = APIRouter(tags=["configuration"])


class SubmitConfigurationBody(BaseModel):
    # Deliberately untyped: the service validates and sanitizes every value so
    # a FastAPI validation payload can never echo a secret-valued input.
    values: Any = None


def _fail(exc: ExecutionServiceError) -> NoReturn:
    raise AppError(
        exc.message,
        code=exc.code,
        status_code=exc.status_code,
        details=exc.details,
    )


def _manager(request: Request) -> ExecutionManager:
    return request.app.state.executions


def _owned_record(request: Request, user_key: str, execution_id: str):
    try:
        return _manager(request).get_for_user(user_key, execution_id)
    except ExecutionServiceError as exc:
        _fail(exc)


@router.get("/executions/{execution_id}/configuration")
def list_configuration_requests(
    request: Request,
    execution_id: str,
) -> dict[str, object]:
    """Return configuration request metadata for an owned Execution."""
    _, session = require_session(request)
    record = _owned_record(request, session.user_key, execution_id)
    service = getattr(request.app.state, "configuration", None)
    if service is None:
        raise AppError(
            "Configuration requests are not available.",
            code="configuration_not_available",
            status_code=503,
        )
    requests = service.requests_for_execution(
        owner_key=record.owner.user_key,
        execution_id=record.execution_id,
    )
    return {
        "execution_id": record.execution_id,
        "status": record.status.value,
        "phase": record.phase,
        "requests": [item.to_public_dict() for item in requests],
    }


@router.post("/executions/{execution_id}/configuration/{request_id}")
def submit_configuration(
    request: Request,
    execution_id: str,
    request_id: str,
    body: SubmitConfigurationBody,
) -> dict[str, object]:
    """Submit values for one pending request. Values are written, never echoed."""
    settings = request.app.state.settings
    _, session = require_session(request)
    require_csrf(request, session)
    check_origin(request, settings)

    record = _owned_record(request, session.user_key, execution_id)
    if record.status is not ExecutionStatus.RUNNING:
        raise AppError(
            f"A {record.status.value} Execution cannot accept configuration values.",
            code="configuration_not_active",
            status_code=409,
        )
    if not record.workspace_path:
        raise AppError(
            "The Execution Workspace is not available.",
            code="configuration_not_active",
            status_code=409,
        )
    service = getattr(request.app.state, "configuration", None)
    if service is None:
        raise AppError(
            "Configuration requests are not available.",
            code="configuration_not_available",
            status_code=503,
        )

    try:
        resolved = service.submit(
            user_key=record.owner.user_key,
            execution_id=record.execution_id,
            request_id=request_id,
            values=body.values,
            workspace_path=Path(record.workspace_path),
        )
    except ConfigurationError as exc:
        raise AppError(
            exc.message,
            code=exc.code,
            status_code=exc.status_code,
        ) from exc

    # Metadata only. The submitted values are deliberately absent.
    return {
        "request_id": resolved.request_id,
        "execution_id": resolved.execution_id,
        "status": resolved.status.value,
        "target_file": resolved.target_file,
        "template_file": resolved.template_file,
        "applied_parameters": list(resolved.applied_parameters),
        "secret_bearing": resolved.secret_bearing,
        "excluded_from_git": resolved.excluded_from_git,
    }
