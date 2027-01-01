MCP


uv run python -m code_factory.mcp_server.stdio



game backend

uv run uvicorn --factory code_factory.main:create_app --reload --reload-dir src --port 8000


game frontend

npm run dev



