"""External integration adapters."""

from .errors import (
    IntegrationError,
    IntegrationNotConfigured,
    IntegrationNotConnected,
    IntegrationPermissionDenied,
    IntegrationRateLimited,
    IntegrationReauthenticationRequired,
    IntegrationResourceNotFound,
    IntegrationUnavailable,
    UnsupportedIntegrationOperation,
    UpstreamError,
    unwrap_integration_error,
)

__all__ = [
    "IntegrationError",
    "IntegrationNotConfigured",
    "IntegrationNotConnected",
    "IntegrationPermissionDenied",
    "IntegrationRateLimited",
    "IntegrationReauthenticationRequired",
    "IntegrationResourceNotFound",
    "IntegrationUnavailable",
    "UpstreamError",
    "UnsupportedIntegrationOperation",
    "unwrap_integration_error",
]
