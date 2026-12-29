"""GitHub repository metadata through a backend-only MCP server."""

from __future__ import annotations

import logging

from ...core.config import Settings
from ..errors import IntegrationError, UpstreamError, unwrap_integration_error
from ..mcp.client import McpClientFactory
from ..mcp.tools import (
    McpToolSelectionError,
    build_repository_arguments,
    build_repository_query_arguments,
    map_repository,
    map_repository_list,
    payload_from_result,
    select_repository_list_tool,
    select_repository_tool,
    tool_names,
)
from ..models import RepositoryInfo, RepositoryListResult
from ..oauth.refresh import TokenRefreshCoordinator
from ..oauth.token_store import TokenStore
from .base import GitHubAdapterBase
from .oauth import GitHubOAuthService

logger = logging.getLogger(__name__)

__all__ = ["GitHubMcpAdapter", "RepositoryInfo", "RepositoryListResult"]


class GitHubMcpAdapter(GitHubAdapterBase):
    """Read repository metadata through a self-hosted GitHub MCP server.

    MCP is an optional mode; direct REST is the open-source default.
    """

    def __init__(
        self,
        settings: Settings,
        oauth: GitHubOAuthService,
        tokens: TokenStore,
        mcp_factory: McpClientFactory,
        *,
        refresh_coordinator: TokenRefreshCoordinator | None = None,
    ) -> None:
        super().__init__(settings, oauth, tokens, refresh_coordinator=refresh_coordinator)
        self._mcp_factory = mcp_factory

    def is_configured(self) -> bool:
        return (
            super().is_configured()
            and self._settings.github_metadata_mode == "mcp"
            and bool(self._settings.github_mcp_url)
        )

    async def list_repositories(
        self, user_key: str, query: str | None = None
    ) -> RepositoryListResult:
        token = await self._access_token(user_key)
        try:
            async with self._mcp_factory(
                self._settings.github_mcp_url or "",
                self._headers(token),
            ) as client:
                tools = await client.list_tools()
                tool = select_repository_list_tool(tools)
                effective_query = query
                if effective_query is None and "query" in _properties(tool.input_schema):
                    user = await self._oauth.fetch_user(token)
                    effective_query = f"user:{user.login}"
                arguments = build_repository_query_arguments(tool, query=effective_query or "")
                result = await client.call_tool(tool.name, arguments)
                payload = payload_from_result(result)
                logger.info(
                    "github_repositories_read",
                    extra={"context": {"tool": tool.name, "available_tools": tool_names(tools)}},
                )
                return RepositoryListResult(
                    repositories=map_repository_list(payload),
                    tool_name=tool.name,
                )
        except IntegrationError:
            raise
        except Exception as exc:
            nested = unwrap_integration_error(exc)
            if nested is not None:
                raise nested from exc
            raise UpstreamError(
                f"GitHub MCP repository request failed ({type(exc).__name__})."
            ) from exc

    async def get_repository(self, user_key: str, owner: str, repo: str) -> RepositoryInfo:
        token = await self._access_token(user_key)
        try:
            async with self._mcp_factory(
                self._settings.github_mcp_url or "",
                self._headers(token),
            ) as client:
                tools = await client.list_tools()
                try:
                    tool = select_repository_tool(tools)
                    arguments = build_repository_arguments(tool, owner=owner, repo=repo)
                    result = await client.call_tool(tool.name, arguments)
                    payload = payload_from_result(result)
                    repository = map_repository(payload)
                except McpToolSelectionError:
                    # The official server may expose only repository search.
                    tool = select_repository_list_tool(tools)
                    arguments = build_repository_query_arguments(tool, query=f"repo:{owner}/{repo}")
                    result = await client.call_tool(tool.name, arguments)
                    payload = payload_from_result(result)
                    repositories = map_repository_list(payload)
                    if not repositories:
                        raise
                    repository = repositories[0]
                logger.info(
                    "github_repository_read",
                    extra={"context": {"tool": tool.name, "available_tools": tool_names(tools)}},
                )
                return repository
        except IntegrationError:
            raise
        except Exception as exc:
            nested = unwrap_integration_error(exc)
            if nested is not None:
                raise nested from exc
            raise UpstreamError(
                f"GitHub MCP repository request failed ({type(exc).__name__})."
            ) from exc

    def _headers(self, token: str) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {token}"}
        if self._settings.github_mcp_read_only:
            headers["X-MCP-Readonly"] = "true"
        return headers


def _properties(schema: dict[str, object]) -> dict[str, object]:
    properties = schema.get("properties") if isinstance(schema, dict) else None
    return properties if isinstance(properties, dict) else {}
