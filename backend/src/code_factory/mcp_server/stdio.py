"""Local MCP STDIO entry point.

Run with ``python -m code_factory.mcp_server.stdio``. Standard output is
reserved for MCP protocol messages; logging goes to stderr and no secret is
ever written to stdout.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from ..core.config import Settings, load_settings


async def run_stdio(settings: Settings | None = None) -> None:
    """Build the local Code Factory services and serve MCP over STDIO."""
    # Import lazily so the module can be discovered without side effects.
    from ..main import create_app
    from .principals import local_principal_resolver
    from .server import build_mcp_server

    active_settings = settings or load_settings()
    app = create_app(active_settings)
    server = build_mcp_server(
        service=app.state.mcp_service,
        resolve_principal=local_principal_resolver(active_settings, app.state.users),
    )
    async with app.router.lifespan_context(app):
        await server.run_stdio_async()


def main() -> int:
    logging.getLogger(__name__).info("mcp_stdio_starting")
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
