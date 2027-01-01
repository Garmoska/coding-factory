"""MCP server construction: one tool, strict arguments, verified principals."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from mcp.server.auth.provider import OAuthAuthorizationServerProvider, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.context import ServerMiddleware
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, ToolAnnotations

from ..build_info import build_version
from ..identity.base import UserIdentity
from .browser_connect import IntegrationConnector
from .models import McpExecutionResult
from .tool_service import McpTicketService

logger = logging.getLogger(__name__)

TOOL_NAME = "create_from_ticket"
ALLOWED_TOOL_ARGUMENTS: dict[str, frozenset[str]] = {
    TOOL_NAME: frozenset({"ticket", "repository"}),
}

PrincipalResolver = Callable[[Context[Any, Any]], UserIdentity]


class McpAuthenticationError(Exception):
    """The request has no valid authenticated Code Factory user."""


class StrictToolArgumentsMiddleware(ServerMiddleware[Any]):
    """Reject unknown tool arguments before schema validation.

    The only business inputs are ``ticket`` and ``repository``. Any attempt to
    pass credentials, tokens, user identifiers, or configuration fails.
    """

    async def __call__(self, ctx: Any, call_next: Any) -> Any:
        if ctx.method == "tools/call" and isinstance(ctx.params, Mapping):
            name = ctx.params.get("name")
            arguments = ctx.params.get("arguments")
            allowed = ALLOWED_TOOL_ARGUMENTS.get(name) if isinstance(name, str) else None
            if allowed is not None and isinstance(arguments, Mapping):
                unexpected = sorted(str(key) for key in arguments if key not in allowed)
                if unexpected:
                    logger.warning(
                        "mcp_tool_arguments_rejected",
                        extra={
                            "context": {
                                "tool": name,
                                "unexpected_arguments": unexpected,
                                "unexpected_count": len(unexpected),
                            }
                        },
                    )
                    raise MCPError(
                        INVALID_PARAMS,
                        "Unexpected tool arguments: "
                        + ", ".join(unexpected)
                        + ". Only 'ticket' and 'repository' are accepted.",
                    )
        return await call_next(ctx)


def build_mcp_server(
    *,
    service: McpTicketService,
    resolve_principal: PrincipalResolver,
    auth: AuthSettings | None = None,
    token_verifier: TokenVerifier | None = None,
    auth_server_provider: OAuthAuthorizationServerProvider[Any, Any, Any] | None = None,
    browser_connector: IntegrationConnector | None = None,
) -> MCPServer:
    """Create the Code Factory MCP server with the single business tool."""
    build = build_version()
    server = MCPServer(
        name="code-factory",
        title=f"Code Factory ({build})",
        description=(
            "Launch Code Factory Ticket Executions from a Jira ticket and GitHub repository. "
            f"Build {build}."
        ),
        instructions=(
            "Use create_from_ticket with a Jira issue key (PROJECT-123) and a GitHub "
            "repository (owner/name). Credentials and user identity are resolved by "
            "Code Factory; do not pass tokens, user IDs, or configuration. "
            f"Server build: {build}."
        ),
        version=build,
        auth=auth,
        token_verifier=token_verifier,
        auth_server_provider=auth_server_provider,
        middleware=[StrictToolArgumentsMiddleware()],
    )

    @server.tool(
        name=TOOL_NAME,
        title="Create from ticket",
        description=(
            "Create and run a Code Factory Ticket Execution for a Jira ticket in a "
            "GitHub repository. Identity and per-user Jira/GitHub credentials are "
            "resolved internally. Returns a structured Execution result. "
            f"Build {build}."
        ),
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    )
    async def create_from_ticket(
        ticket: str, repository: str, ctx: Context[Any, Any]
    ) -> McpExecutionResult:
        try:
            principal = resolve_principal(ctx)
        except McpAuthenticationError as exc:
            logger.warning(
                "mcp_tool_authentication_failed",
                extra={"context": {"reason": "missing_principal"}},
            )
            raise ToolError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - fail closed on identity errors
            logger.warning(
                "mcp_tool_authentication_failed",
                extra={
                    "context": {
                        "reason": "identity_error",
                        "exception_type": type(exc).__name__,
                    }
                },
            )
            raise ToolError("Authentication required.") from exc

        async def report_progress(progress: float, message: str) -> None:
            total = 100.0
            try:
                await ctx.report_progress(progress, total, message)
            except Exception:  # noqa: BLE001 - progress is advisory
                pass

        arguments: dict[str, Any] = {
            "principal": principal,
            "ticket": ticket,
            "repository": repository,
            "progress": report_progress,
        }
        if browser_connector is not None:
            arguments["connector"] = browser_connector
        return await service.create_from_ticket(**arguments)

    return server
