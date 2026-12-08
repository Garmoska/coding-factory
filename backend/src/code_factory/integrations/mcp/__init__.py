"""MCP client abstraction and tool-selection helpers."""

from .client import (
    McpClient,
    McpClientFactory,
    McpTool,
    McpToolResult,
    SdkMcpClient,
    sdk_mcp_client_factory,
)
from .tools import (
    AtlassianResource,
    McpToolSelectionError,
    build_comment_arguments,
    build_issue_arguments,
    map_accessible_resources,
    select_accessible_resources_tool,
    select_comment_tool,
    select_issue_tool,
    select_repository_list_tool,
    select_repository_tool,
    tool_requires_cloud_id,
)

__all__ = [
    "AtlassianResource",
    "McpClient",
    "McpClientFactory",
    "McpTool",
    "McpToolResult",
    "SdkMcpClient",
    "sdk_mcp_client_factory",
    "McpToolSelectionError",
    "build_comment_arguments",
    "build_issue_arguments",
    "map_accessible_resources",
    "select_accessible_resources_tool",
    "select_comment_tool",
    "select_issue_tool",
    "select_repository_list_tool",
    "select_repository_tool",
    "tool_requires_cloud_id",
]
