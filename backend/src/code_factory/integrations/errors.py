"""Credential-free integration failures."""

from __future__ import annotations


class IntegrationError(Exception):
    """Base class for integration failures."""

    code = "integration_error"
    status_code = 500

    def __init__(
        self, message: str, *, code: str | None = None, status_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code


class IntegrationNotConfigured(IntegrationError):
    code = "integration_not_configured"
    status_code = 503


class IntegrationNotConnected(IntegrationError):
    code = "integration_not_connected"
    status_code = 401


class IntegrationReauthenticationRequired(IntegrationError):
    code = "integration_reauthentication_required"
    status_code = 401


class IntegrationUnavailable(IntegrationError):
    code = "integration_unavailable"
    status_code = 503


class UpstreamError(IntegrationError):
    """An upstream service returned an error; the message must be sanitized."""

    code = "integration_upstream_error"
    status_code = 502


class IntegrationPermissionDenied(IntegrationError):
    code = "integration_permission_denied"
    status_code = 403


class IntegrationResourceNotFound(IntegrationError):
    code = "integration_resource_not_found"
    status_code = 404


class IntegrationRateLimited(IntegrationError):
    code = "integration_rate_limited"
    status_code = 429


class UnsupportedIntegrationOperation(IntegrationError):
    code = "integration_operation_unsupported"
    status_code = 501


class IntegrationSiteSelectionRequired(IntegrationError):
    code = "atlassian_site_selection_required"
    status_code = 409


def unwrap_integration_error(
    exc: BaseException, _seen: set[int] | None = None
) -> IntegrationError | None:
    """Find an ``IntegrationError`` nested in an ExceptionGroup or cause chain.

    MCP SDK async context managers can re-raise body exceptions inside an
    ``ExceptionGroup``. Unwrapping preserves the specific error code/message
    instead of turning it into a generic upstream failure.
    """
    seen = _seen if _seen is not None else set()
    if id(exc) in seen:
        return None
    seen.add(id(exc))
    if isinstance(exc, IntegrationError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for child in exc.exceptions:
            found = unwrap_integration_error(child, seen)
            if found is not None:
                return found
    cause = exc.__cause__
    if cause is not None:
        found = unwrap_integration_error(cause, seen)
        if found is not None:
            return found
    context = exc.__context__
    if context is not None:
        return unwrap_integration_error(context, seen)
    return None
