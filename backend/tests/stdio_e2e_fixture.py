"""Test-only STDIO server wired to the real Code Factory application services.

Uses the same create_app composition with deterministic external doubles so a
local STDIO call exercises ExecutionLaunchService + ExecutionManager.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from code_factory.core.config import Settings
from code_factory.main import create_app
from code_factory.mcp_server.principals import local_principal_resolver
from code_factory.mcp_server.server import build_mcp_server
from tests.fakes import (
    FakeAgentWorkflow,
    FakeCredentialProvider,
    FakeGitRunner,
    FakeJiraIssueDetails,
    FakeJiraIssueStatus,
    FakePlannerService,
    FakeReadiness,
)


async def run() -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=Path(os.environ["CODE_FACTORY_STORAGE_ROOT"]),
        workspace_root=Path(os.environ["CODE_FACTORY_WORKSPACE_ROOT"]),
        secret_key=os.environ.get("CODE_FACTORY_SECRET_KEY", "stdio-e2e-secret"),
        token_encryption_key=os.environ["CODE_FACTORY_TOKEN_ENCRYPTION_KEY"],
        llm_capability_check_enabled=False,
    )
    app = create_app(
        settings,
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
        agent_workflow=FakeAgentWorkflow(),  # type: ignore[arg-type]
        jira_issue_status=FakeJiraIssueStatus(),
        jira_issue_details=FakeJiraIssueDetails(),
    )
    app.state.llm_readiness = FakeReadiness()
    server = build_mcp_server(
        service=app.state.mcp_service,
        resolve_principal=local_principal_resolver(settings, app.state.users),
    )
    async with app.router.lifespan_context(app):
        await server.run_stdio_async()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
