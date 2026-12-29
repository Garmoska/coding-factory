# Harness Configuration Examples

## 1. STDIO-compatible harness (local)

Use the official MCP SDK stdio transport or any harness supporting command-based
MCP servers over STDIO. Example (Python SDK):

```python
import asyncio
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

async def main() -> None:
    params = StdioServerParameters(
        command="uv",
        args=["run", "python", "-m", "code_factory.mcp_server.stdio"],
        cwd=r"C:\Leonov\coding-factory\backend",
        env={
            # Optional overrides; normally backend/.env is used:
            # "CODE_FACTORY_APP_ENV": "development",
            # "CODE_FACTORY_STORAGE_ROOT": "var/storage",
            # "CODE_FACTORY_TOKEN_ENCRYPTION_KEY": "<fernet-key>",
        },
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            print([tool.name for tool in tools.tools])  # ['create_from_ticket']
            result = await session.call_tool(
                "create_from_ticket",
                {"ticket": "PROJECT-123", "repository": "company/project"},
            )
            print(result.structured_content)

asyncio.run(main())
```

Generic JSON configuration for a command-based harness:

```json
{
  "mcpServers": {
    "code-factory": {
      "command": "uv",
      "args": ["run", "--directory", "C:/Leonov/coding-factory/backend", "python", "-m", "code_factory.mcp_server.stdio"],
      "env": {
        "CODE_FACTORY_APP_ENV": "development"
      }
    }
  }
}
```

The harness supplies **no** Jira/GitHub credentials, tokens, user IDs, or
configuration. Stdout is protocol-only; logs go to stderr.

## 2. Remote HTTP-compatible harness (OAuth-capable)

Point the harness at:

```text
https://factory.example.com/mcp
```

Modern MCP clients perform discovery automatically:

1. `POST https://factory.example.com/mcp` → `401` with
   `WWW-Authenticate: Bearer ... resource_metadata="https://factory.example.com/.well-known/oauth-protected-resource/mcp"`.
2. Fetch PRM and AS metadata:
   - `/.well-known/oauth-protected-resource/mcp`
   - `/.well-known/oauth-authorization-server`
3. Register dynamically (`POST /register`) unless the harness pre-registers a
   client (DCR is enabled by default; CIMD is not advertised, so clients use
   DCR).
4. Open the authorization URL in a browser: sign in with the Code Factory local
   account, review scopes (`mcp:tools`), approve.
5. Exchange the code with the PKCE verifier at `/token` (client credentials as
   registered); receive `access_token`, `refresh_token`, `expires_in`.
6. Call `POST /mcp` with `Authorization: Bearer <access_token>` and MCP
   Streamable HTTP headers (`Accept: application/json, text/event-stream`,
   `MCP-Protocol-Version` as negotiated by the client).

Official Python SDK example (manual discovery is handled by the SDK's OAuth
client provider in interactive harnesses; the minimal call pattern is):

```python
from mcp.client.session import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

http_client = create_mcp_http_client(
    headers={"Authorization": f"Bearer {access_token}"}
)
async with http_client:
    async with streamable_http_client(
        "https://factory.example.com/mcp", http_client=http_client
    ) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool(
                "create_from_ticket",
                {"ticket": "PROJECT-123", "repository": "company/project"},
            )
            print(result.structured_content)
```

Example static-header JSON (only after obtaining a token via the OAuth flow):

```json
{
  "mcpServers": {
    "code-factory-remote": {
      "type": "streamable-http",
      "url": "https://factory.example.com/mcp",
      "headers": { "Authorization": "Bearer <access-token>" }
    }
  }
}
```

Never place credentials or tokens in tool arguments. The tool accepts only
`ticket` and `repository`.

## 3. Tool contract

```json
{
  "name": "create_from_ticket",
  "arguments": {
    "ticket": "PROJECT-123",
    "repository": "company/project"
  }
}
```

Response `structuredContent` fields: `ok`, `execution_id`, `ticket`,
`repository`, `status`, `phase`, `summary`, `branch`, `commit`,
`pull_request`, `jira`, `error`, `idempotent_replay`, `progress_messages`.
`status` is an Execution state (`Running`, `Completed`, `Failed`, `Cancelled`,
`Interrupted`) or `Rejected` / `TimedOut` when no live Execution exists.
