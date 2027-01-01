MCP


uv run python -m code_factory.mcp_server.stdio



game backend

uv run uvicorn --factory code_factory.main:create_app --reload --reload-dir src --port 8000


game frontend

npm run dev

версия MCP

1. Версия кода на диске (то, что подхватит новый процесс после reconnect):

cd C:\Leonov\coding-factory\backend
uv run python -c "from code_factory.build_info import build_version; print(build_version())"

Сейчас она должна вывести что-то вроде:

0.1.0+33b42f9.dirty.66a195

2. Версия, которую реально отдаёт MCP-сервер (то же, что видит клиент при /mcp) — отправить ему initialize и посмотреть serverInfo.version:

cd C:\Leonov\coding-factory\backend
'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"version-check","version":"1"}}}' | uv run python -m code_factory.mcp_server.stdio

В ответе смотри на поле:

"serverInfo": {
  "name": "code-factory",
  "title": "Code Factory (0.1.0+33b42f9.dirty.66a195)",
  "version": "0.1.0+33b42f9.dirty.66a195"
}

Также эта строка есть в описании инструмента create_from_ticket (Build ...) и в instructions. Сервер печатает её один раз при старте — так что если в /mcp после reconnect видишь тот же fingerprint, что выдаёт команда 1, значит подхватился новый код; если другой — процесс старый.

