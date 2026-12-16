"""Jira operations through Atlassian Remote MCP."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from ...core.config import Settings
from ..errors import (
    IntegrationError,
    IntegrationNotConnected,
    IntegrationReauthenticationRequired,
    IntegrationUnavailable,
    UnsupportedIntegrationOperation,
    UpstreamError,
    unwrap_integration_error,
)
from ..mcp.client import McpClient, McpClientFactory, McpTool
from ..mcp.tools import (
    IssueView,
    McpInvalidInputError,
    McpToolSelectionError,
    TransitionOption,
    build_comment_arguments,
    build_discover_arguments,
    build_discovered_transition_list_arguments,
    build_issue_arguments,
    build_transition_execute_arguments,
    build_transition_list_arguments,
    find_transition_id_property,
    find_transition_list_operation,
    map_accessible_resources,
    map_issue_result,
    map_transition_options,
    payload_from_result,
    select_accessible_resources_tool,
    select_comment_tool,
    select_discover_tool,
    select_execute_read_tool,
    select_issue_tool,
    select_transition_execute_tool,
    select_transition_list_tool,
    tool_names,
    tool_requires_cloud_id,
    validate_comment,
    validate_issue_key,
)
from ..oauth.token_store import TokenStore
from .oauth import AtlassianOAuthService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CommentResult:
    issue_key: str
    tool_name: str
    raw_text: str


@dataclass(frozen=True)
class TransitionResult:
    issue_key: str
    tool_name: str
    transition_id: str
    transition_name: str | None
    raw_text: str


class AtlassianJiraAdapter:
    """Per-user Jira reads and comments over the Atlassian MCP server."""

    provider = "atlassian"

    def __init__(
        self,
        settings: Settings,
        oauth: AtlassianOAuthService,
        tokens: TokenStore,
        mcp_factory: McpClientFactory,
    ) -> None:
        self._settings = settings
        self._oauth = oauth
        self._tokens = tokens
        self._mcp_factory = mcp_factory

    async def status(self, user_key: str) -> str:
        try:
            tokens = self._tokens.get(self.provider, user_key)
        except IntegrationError:
            return "unavailable"
        if tokens is None:
            return "not_connected"
        if tokens.is_expired() and not tokens.refresh_token:
            return "reauth_required"
        return "connected"

    def disconnect(self, user_key: str) -> None:
        self._tokens.delete(self.provider, user_key)

    async def find_issue(self, user_key: str, raw_key: str) -> IssueView:
        issue_key = validate_issue_key(raw_key)
        token = await self._access_token(user_key)
        try:
            async with self._mcp_factory(
                self._settings.atlassian_mcp_url,
                {"Authorization": f"Bearer {token}"},
            ) as client:
                tools = await client.list_tools()
                tool, key_property = select_issue_tool(tools)
                cloud_id = self._settings.atlassian_cloud_id
                if cloud_id is None and tool_requires_cloud_id(tool):
                    cloud_id = await self._resolve_cloud_id(client, tools)
                arguments = build_issue_arguments(tool, key_property, issue_key, cloud_id)
                result = await client.call_tool(tool.name, arguments)
                logger.info(
                    "atlassian_issue_read",
                    extra={"context": {"tool": tool.name, "available_tools": tool_names(tools)}},
                )
                return map_issue_result(result)
        except IntegrationError:
            raise
        except Exception as exc:
            nested = unwrap_integration_error(exc)
            if nested is not None:
                raise nested from exc
            logger.warning(
                "atlassian_mcp_request_failed",
                extra={
                    "context": {
                        "operation": "find_issue",
                        "exception_type": type(exc).__name__,
                    }
                },
            )
            raise UpstreamError(
                f"Atlassian MCP issue request failed ({type(exc).__name__})."
            ) from exc

    async def issue_status(self, user_key: str, raw_key: str) -> str | None:
        """Return the issue's current status name, or None when unavailable."""
        view = await self.find_issue(user_key, raw_key)
        return view.status

    async def add_comment(self, user_key: str, raw_key: str, raw_comment: str) -> CommentResult:
        issue_key = validate_issue_key(raw_key)
        comment = validate_comment(raw_comment)
        token = await self._access_token(user_key)
        try:
            async with self._mcp_factory(
                self._settings.atlassian_mcp_url,
                {"Authorization": f"Bearer {token}"},
            ) as client:
                tools = await client.list_tools()
                tool, key_property, body_property = select_comment_tool(tools)
                cloud_id = self._settings.atlassian_cloud_id
                if cloud_id is None and tool_requires_cloud_id(tool):
                    cloud_id = await self._resolve_cloud_id(client, tools)
                arguments = build_comment_arguments(
                    tool,
                    key_property,
                    body_property,
                    issue_key,
                    comment,
                    cloud_id,
                )
                result = await client.call_tool(tool.name, arguments)
                payload_from_result(result)
                logger.info(
                    "atlassian_comment_added",
                    extra={"context": {"tool": tool.name, "issue_key": issue_key}},
                )
                return CommentResult(
                    issue_key=issue_key,
                    tool_name=tool.name,
                    raw_text=result.text,
                )
        except IntegrationError:
            raise
        except Exception as exc:
            nested = unwrap_integration_error(exc)
            if nested is not None:
                raise nested from exc
            logger.warning(
                "atlassian_mcp_request_failed",
                extra={
                    "context": {
                        "operation": "add_comment",
                        "exception_type": type(exc).__name__,
                    }
                },
            )
            raise UpstreamError(
                f"Atlassian MCP comment request failed ({type(exc).__name__})."
            ) from exc

    async def list_comments(self, user_key: str, raw_key: str) -> None:
        raise UnsupportedIntegrationOperation(
            "Jira comment listing is not implemented until the live MCP tool "
            "contract and scopes are verified."
        )

    async def list_transitions(self, user_key: str, raw_key: str) -> list[TransitionOption]:
        """Discover the transitions the issue currently permits.

        The listing tool is selected from the tool names/descriptions/schemas
        the MCP server advertises; no tool name or transition ID is assumed.
        """
        issue_key = validate_issue_key(raw_key)
        token = await self._access_token(user_key)
        try:
            async with self._mcp_factory(
                self._settings.atlassian_mcp_url,
                {"Authorization": f"Bearer {token}"},
            ) as client:
                tools = await client.list_tools()
                try:
                    tool, key_property = select_transition_list_tool(tools)
                except McpToolSelectionError:
                    return await self._list_transitions_via_discovery(client, tools, issue_key)
                cloud_id = self._settings.atlassian_cloud_id
                if cloud_id is None and tool_requires_cloud_id(tool):
                    cloud_id = await self._resolve_cloud_id(client, tools)
                arguments = build_transition_list_arguments(tool, key_property, issue_key, cloud_id)
                result = await client.call_tool(tool.name, arguments)
                options = map_transition_options(payload_from_result(result))
                logger.info(
                    "atlassian_transitions_listed",
                    extra={
                        "context": {
                            "tool": tool.name,
                            "issue_key": issue_key,
                            "count": len(options),
                        }
                    },
                )
                return options
        except IntegrationError:
            raise
        except Exception as exc:
            nested = unwrap_integration_error(exc)
            if nested is not None:
                raise nested from exc
            logger.warning(
                "atlassian_mcp_request_failed",
                extra={
                    "context": {
                        "operation": "list_transitions",
                        "exception_type": type(exc).__name__,
                    }
                },
            )
            raise UpstreamError(
                f"Atlassian MCP transition listing failed ({type(exc).__name__})."
            ) from exc

    async def _list_transitions_via_discovery(
        self,
        client: McpClient,
        tools: list[McpTool],
        issue_key: str,
    ) -> list[TransitionOption]:
        """List transitions through the MCP discover/executeRead operations.

        The live Atlassian server exposes ``listJiraIssueTransitions`` as a
        discoverable operation rather than a primary tool. This fallback keeps
        discovery dynamic: it asks the server for the operation, then runs it
        through the read-operation runner. No status or transition ID is
        assumed.
        """
        discover_tool = select_discover_tool(tools)
        execute_tool = select_execute_read_tool(tools)
        cloud_id = await self._resolve_cloud_id(client, tools)
        discovered = await client.call_tool(
            discover_tool.name,
            build_discover_arguments("list available workflow transitions for a jira issue"),
        )
        operation = find_transition_list_operation(payload_from_result(discovered))
        if operation is None:
            raise McpToolSelectionError("No transition-listing operation was discovered.")
        arguments = build_discovered_transition_list_arguments(operation, issue_key, cloud_id)
        result = await client.call_tool(execute_tool.name, arguments)
        options = map_transition_options(payload_from_result(result))
        logger.info(
            "atlassian_transitions_listed",
            extra={
                "context": {
                    "tool": execute_tool.name,
                    "operation": operation.name,
                    "issue_key": issue_key,
                    "count": len(options),
                }
            },
        )
        return options

    @staticmethod
    def _object_transition_candidates(
        key_property: str,
        issue_key: str,
        transition_id: str | None,
        transition_name: str | None,
        cloud_id: str | None,
        error_message: str,
    ) -> list[dict[str, Any]]:
        """Build object-shaped transition arguments for a contract mismatch.

        Some live MCP server versions advertise string ``transitionId`` /
        ``transitionName`` inputs but validate the handler against object
        ``transition`` / ``targetStatus`` fields. Only retry when the error is
        that specific object/string validation failure.
        """
        text = error_message.casefold()
        if "expected object, received string at" not in text:
            return []
        base: dict[str, Any] = {key_property: issue_key}
        if cloud_id is not None:
            base["cloudId"] = cloud_id
        shapes: list[tuple[str, dict[str, str]]] = []
        if "at targetstatus" in text and transition_name:
            shapes.append(("targetStatus", {"name": transition_name}))
        if "at transition" in text and transition_id:
            shapes.append(("transition", {"id": transition_id}))
        if transition_name:
            shapes.append(("targetStatus", {"name": transition_name}))
            shapes.append(("transition", {"name": transition_name}))
        if transition_id:
            shapes.append(("transition", {"id": transition_id}))
            shapes.append(("targetStatus", {"id": transition_id}))
        candidates: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for field, value in shapes:
            marker = (field, repr(value))
            if marker in seen:
                continue
            seen.add(marker)
            candidates.append({**base, field: value})
        return candidates

    async def transition_issue(
        self,
        user_key: str,
        raw_key: str,
        *,
        transition_id: str | None = None,
        transition_name: str | None = None,
    ) -> TransitionResult:
        """Apply a transition discovered by ``list_transitions``."""
        issue_key = validate_issue_key(raw_key)
        if not transition_id and not transition_name:
            raise McpInvalidInputError("A discovered transition id or name is required.")
        token = await self._access_token(user_key)
        try:
            async with self._mcp_factory(
                self._settings.atlassian_mcp_url,
                {"Authorization": f"Bearer {token}"},
            ) as client:
                tools = await client.list_tools()
                tool, key_property, transition_property, kind = select_transition_execute_tool(
                    tools
                )
                cloud_id = self._settings.atlassian_cloud_id
                if cloud_id is None and tool_requires_cloud_id(tool):
                    cloud_id = await self._resolve_cloud_id(client, tools)
                value = transition_id if kind == "id" else transition_name
                if not value and kind == "name" and transition_id is not None:
                    # The tool supports a name but the caller supplied only an id.
                    id_property = find_transition_id_property(tool.input_schema)
                    if id_property is not None:
                        transition_property = id_property
                        value = transition_id
                if not value:
                    raise McpToolSelectionError(
                        "The discovered transition tool requires a value this integration "
                        "cannot supply."
                    )
                arguments = build_transition_execute_arguments(
                    tool,
                    key_property,
                    transition_property,
                    issue_key,
                    value,
                    cloud_id,
                )
                result = await client.call_tool(tool.name, arguments)
                try:
                    payload_from_result(result)
                except UpstreamError as exc:
                    candidates = self._object_transition_candidates(
                        key_property,
                        issue_key,
                        transition_id,
                        transition_name,
                        cloud_id,
                        str(exc),
                    )
                    if not candidates:
                        raise
                    last_error = exc
                    for candidate in candidates:
                        result = await client.call_tool(tool.name, candidate)
                        try:
                            payload_from_result(result)
                        except UpstreamError as retry_exc:
                            last_error = retry_exc
                            continue
                        break
                    else:
                        raise last_error
                logger.info(
                    "atlassian_transition_applied",
                    extra={
                        "context": {
                            "tool": tool.name,
                            "issue_key": issue_key,
                            "transition_id": transition_id,
                        }
                    },
                )
                return TransitionResult(
                    issue_key=issue_key,
                    tool_name=tool.name,
                    transition_id=transition_id or value,
                    transition_name=transition_name,
                    raw_text=result.text,
                )
        except IntegrationError:
            raise
        except Exception as exc:
            nested = unwrap_integration_error(exc)
            if nested is not None:
                raise nested from exc
            logger.warning(
                "atlassian_mcp_request_failed",
                extra={
                    "context": {
                        "operation": "transition_issue",
                        "exception_type": type(exc).__name__,
                    }
                },
            )
            raise UpstreamError(
                f"Atlassian MCP transition request failed ({type(exc).__name__})."
            ) from exc

    async def _resolve_cloud_id(self, client: McpClient, tools: list[McpTool]) -> str:
        """Resolve the Atlassian cloudId from the MCP server or configured site."""
        configured = self._settings.atlassian_cloud_id
        if configured:
            return configured

        site = (self._settings.atlassian_site_url or "").rstrip("/").lower()
        try:
            resource_tool = select_accessible_resources_tool(tools)
            result = await client.call_tool(resource_tool.name, {})
            resources = map_accessible_resources(payload_from_result(result))
        except Exception as exc:
            nested = unwrap_integration_error(exc)
            logger.warning(
                "atlassian_cloud_id_resolution_failed",
                extra={"context": {"exception_type": type(nested or exc).__name__}},
            )
            if site:
                logger.info(
                    "atlassian_cloud_id_resolved",
                    extra={"context": {"source": "site_url"}},
                )
                return site
            if nested is not None:
                raise nested from exc
            raise UpstreamError(
                "Could not resolve the Atlassian cloudId; set CODE_FACTORY_ATLASSIAN_CLOUD_ID."
            ) from exc

        if resources and site:
            for resource in resources:
                if resource.url and resource.url.rstrip("/").lower() == site:
                    logger.info(
                        "atlassian_cloud_id_resolved",
                        extra={"context": {"source": "resource"}},
                    )
                    return resource.cloud_id
        if len(resources) == 1:
            logger.info(
                "atlassian_cloud_id_resolved",
                extra={"context": {"source": "single_resource"}},
            )
            return resources[0].cloud_id
        if site:
            logger.info(
                "atlassian_cloud_id_resolved",
                extra={"context": {"source": "site_url"}},
            )
            return site
        raise McpToolSelectionError(
            "Could not resolve the Atlassian cloudId; set CODE_FACTORY_ATLASSIAN_CLOUD_ID."
        )

    async def _access_token(self, user_key: str) -> str:
        try:
            tokens = self._tokens.get(self.provider, user_key)
        except IntegrationError as exc:
            raise IntegrationUnavailable(
                "Atlassian credentials are unavailable; reconnect to Atlassian."
            ) from exc
        if tokens is None:
            raise IntegrationNotConnected("Not connected to Atlassian. Connect first.")
        if not tokens.is_expired():
            return tokens.access_token
        if not tokens.refresh_token:
            raise IntegrationReauthenticationRequired(
                "The Atlassian token expired; reconnect to Atlassian."
            )
        try:
            refreshed = await self._oauth.refresh(tokens)
        except IntegrationReauthenticationRequired:
            self._tokens.delete(self.provider, user_key)
            raise
        except IntegrationError as exc:
            raise IntegrationUnavailable(
                "Atlassian token refresh failed temporarily; try again later."
            ) from exc
        self._tokens.set(self.provider, user_key, refreshed)
        return refreshed.access_token
