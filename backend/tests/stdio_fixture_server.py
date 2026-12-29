"""Test-only STDIO MCP server with a deterministic in-memory service."""

from __future__ import annotations

import asyncio

from mcp.server.mcpserver import MCPServer

from code_factory.identity.base import UserIdentity
from code_factory.mcp_server.models import McpExecutionResult
from code_factory.mcp_server.server import build_mcp_server


class FixtureService:
    async def create_from_ticket(
        self,
        *,
        principal: UserIdentity,
        ticket: object,
        repository: object,
        progress=None,
        timeout_seconds=None,
    ) -> McpExecutionResult:
        from code_factory.mcp_server.tool_service import parse_repository, parse_ticket

        ticket_key = parse_ticket(ticket)
        parsed = parse_repository(repository)
        if progress is not None:
            await progress(10, "starting")
            await progress(100, "finished")
        return McpExecutionResult(
            ok=True,
            execution_id="fixture-execution",
            ticket=ticket_key,
            repository=parsed.full_name,
            status="Completed",
            summary=f"Fixture execution for {principal.user_key}",
            progress_messages=["starting", "finished"],
        )


def main() -> None:
    server: MCPServer = build_mcp_server(
        service=FixtureService(),  # type: ignore[arg-type]
        resolve_principal=lambda _ctx: UserIdentity(user_key="local-user", provider="local"),
    )
    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":
    main()
