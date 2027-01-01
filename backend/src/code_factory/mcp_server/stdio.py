"""Local MCP STDIO entry point.

Run with ``python -m code_factory.mcp_server.stdio``. Standard output is
reserved for MCP protocol messages; logging goes to stderr and the configured
JSON log file, and no secret is ever written to stdout.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from ..build_info import build_version
from ..core.config import Settings, load_settings

logger = logging.getLogger(__name__)


async def run_stdio(settings: Settings | None = None) -> None:
    """Build the local Code Factory services and serve MCP over STDIO."""
    # Import lazily so the module can be discovered without side effects.
    from ..main import create_app
    from .browser_connect import LocalBrowserConnector
    from .principals import local_principal_resolver
    from .server import build_mcp_server

    active_settings = settings or load_settings()
    # ``create_app`` configures logging (stderr + JSON file) before any event is
    # emitted; HTTP MCP is not installed because this process is STDIO-only.
    app = create_app(active_settings, serve_mcp_http=False)
    logger.info(
        "mcp_stdio_started",
        extra={"context": {"transport": "stdio", "build": build_version()}},
    )
    connector = (
        LocalBrowserConnector(settings=active_settings, app_state=app.state)
        if active_settings.mcp_browser_connect_enabled
        else None
    )
    server = build_mcp_server(
        service=app.state.mcp_service,
        resolve_principal=local_principal_resolver(active_settings, app.state.users),
        browser_connector=connector,
    )
    async with app.router.lifespan_context(app):
        await server.run_stdio_async()
    logger.info("mcp_stdio_stopped", extra={"context": {"transport": "stdio"}})


def main() -> int:
    try:
        asyncio.run(run_stdio())
    except KeyboardInterrupt:  # pragma: no cover
        return 130
    except Exception as exc:  # pragma: no cover - startup failure
        print(f"mcp_stdio_failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
