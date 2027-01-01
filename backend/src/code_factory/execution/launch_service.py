"""Shared launch application service used by both the Web UI API and MCP.

The service owns the per-user credential resolution, optional GitHub
repository access verification, LLM readiness check, and the call into the
existing ``ExecutionManager``. Neither interface duplicates that sequence.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from ..identity.base import UserIdentity
from ..integrations.errors import (
    IntegrationError,
    IntegrationNotConnected,
    IntegrationPermissionDenied,
    IntegrationReauthenticationRequired,
    IntegrationResourceNotFound,
)
from .models import ExecutionRecord, InvalidLaunchRequest
from .service import ExecutionManager, ExecutionServiceError

logger = logging.getLogger(__name__)


class ExecutionLaunchService:
    """Single launch path for the Web UI and the MCP tool."""

    def __init__(
        self,
        *,
        executions: ExecutionManager,
        git_credentials: Any,
        llm_readiness: Any,
        github: Any | None = None,
        repository_access_check_enabled: bool = False,
    ) -> None:
        self._executions = executions
        self._git_credentials = git_credentials
        self._llm_readiness = llm_readiness
        self._llm_readiness_getter: Any | None = None
        self._github = github
        self._repository_access_check_enabled = repository_access_check_enabled

    def set_llm_readiness_getter(self, getter: Any) -> None:
        """Read readiness from application state on each launch (test seam)."""
        self._llm_readiness_getter = getter

    async def launch(
        self,
        *,
        owner: UserIdentity,
        jira_issue_key: str,
        repository_owner: str,
        repository_name: str,
        source_branch: str | None = None,
        jira_issue_summary: str | None = None,
    ) -> ExecutionRecord:
        """Resolve credentials, verify access/readiness, and launch one Execution."""
        started = time.monotonic()
        try:
            token = await self._resolve_github_token(
                owner.user_key,
                owner=repository_owner,
                repository=repository_name,
            )
            await self._verify_repository_access(
                owner.user_key,
                repository_owner=repository_owner,
                repository_name=repository_name,
            )
            self._require_llm_ready()
            return await self._executions.launch_with_planning(
                owner=owner,
                jira_issue_key=jira_issue_key,
                repository_owner=repository_owner,
                repository_name=repository_name,
                source_branch=source_branch,
                jira_issue_summary=jira_issue_summary,
                github_token=token,
            )
        except InvalidLaunchRequest as exc:
            error = ExecutionServiceError(str(exc), code="invalid_launch_request", status_code=422)
            self._log_launch_rejected(
                owner_key=owner.user_key,
                jira_issue_key=jira_issue_key,
                repository=f"{repository_owner}/{repository_name}",
                code=error.code,
                started=started,
            )
            raise error from exc
        except ExecutionServiceError as exc:
            self._log_launch_rejected(
                owner_key=owner.user_key,
                jira_issue_key=jira_issue_key,
                repository=f"{repository_owner}/{repository_name}",
                code=exc.code,
                started=started,
            )
            raise

    @staticmethod
    def _log_launch_rejected(
        *,
        owner_key: str,
        jira_issue_key: str,
        repository: str,
        code: str,
        started: float,
    ) -> None:
        logger.info(
            "execution_launch_rejected",
            extra={
                "context": {
                    "user_key": owner_key,
                    "ticket": jira_issue_key,
                    "repository": repository,
                    "code": code,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                }
            },
        )

    async def _resolve_github_token(self, user_key: str, *, owner: str, repository: str) -> str:
        try:
            resolver = getattr(self._git_credentials, "access_token_for_repository", None)
            if callable(resolver):
                return await resolver(user_key, owner=owner, repository=repository)
            return await self._git_credentials.access_token(user_key)
        except IntegrationNotConnected as exc:
            raise ExecutionServiceError(
                "GitHub is not connected for this user.",
                code="github_not_connected",
                status_code=409,
            ) from exc
        except IntegrationReauthenticationRequired as exc:
            raise ExecutionServiceError(
                "GitHub reauthorization is required; reconnect GitHub and try again.",
                code="github_reauth_required",
                status_code=409,
            ) from exc
        except (IntegrationResourceNotFound, IntegrationPermissionDenied) as exc:
            # GitHub App repository-scoped token resolution verifies that the
            # repository belongs to one of this user's installations. Report
            # the permission failure accurately instead of "not connected".
            raise ExecutionServiceError(
                "The requested GitHub repository is not accessible to the connected "
                "GitHub account or installation.",
                code="github_repository_not_accessible",
                status_code=403,
            ) from exc
        except IntegrationError as exc:
            raise ExecutionServiceError(
                "GitHub is not connected for this user.",
                code="github_not_connected",
                status_code=409,
            ) from exc

    async def _verify_repository_access(
        self, user_key: str, *, repository_owner: str, repository_name: str
    ) -> None:
        if not self._repository_access_check_enabled or self._github is None:
            return
        try:
            await self._github.get_repository(user_key, repository_owner, repository_name)
        except (IntegrationResourceNotFound, IntegrationPermissionDenied) as exc:
            raise ExecutionServiceError(
                "The requested GitHub repository is not accessible to the connected "
                "GitHub account or installation.",
                code="github_repository_not_accessible",
                status_code=403,
            ) from exc
        except IntegrationNotConnected as exc:
            raise ExecutionServiceError(
                "GitHub is not connected for this user.",
                code="github_not_connected",
                status_code=409,
            ) from exc
        except IntegrationReauthenticationRequired as exc:
            raise ExecutionServiceError(
                "GitHub reauthorization is required; reconnect GitHub and try again.",
                code="github_reauth_required",
                status_code=409,
            ) from exc
        except IntegrationError as exc:
            logger.warning(
                "github_repository_access_check_failed",
                extra={"context": {"reason": exc.code}},
            )
            raise ExecutionServiceError(
                "The requested GitHub repository could not be verified; try again later.",
                code="github_unavailable",
                status_code=503,
            ) from exc

    def _require_llm_ready(self) -> None:
        readiness = (
            self._llm_readiness_getter()
            if self._llm_readiness_getter is not None
            else self._llm_readiness
        )
        if readiness is None or readiness.available:
            return
        state = readiness.state
        raise ExecutionServiceError(
            "The LLM endpoint is not available; new Executions are disabled.",
            code="llm_unavailable",
            status_code=409,
            details={"status": state.status, "reason": state.reason},
        )
