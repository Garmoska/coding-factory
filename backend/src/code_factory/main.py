"""FastAPI application factory for the Code Factory foundation."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import __version__
from .agents.registry import AgentRegistry
from .api.errors import install_error_handlers
from .api.routes.auth import router as auth_router
from .api.routes.configuration import router as configuration_router
from .api.routes.executions import router as executions_router
from .api.routes.health import router as health_router
from .api.routes.integrations import router as integrations_router
from .api.routes.publication import router as publication_router
from .api.routes.test_page import router as test_page_router
from .configuration.service import ConfigurationService
from .configuration.store import JsonConfigurationStore
from .core.config import Settings, load_settings
from .core.logging import configure_logging
from .execution.history import JsonExecutionHistory
from .execution.models import utc_now
from .execution.service import ExecutionManager, JiraIssueDetails
from .execution.store import JsonExecutionStore
from .execution.worker_lock import WorkerClaimStore, WorkerGuard, WorkerLock
from .identity.local import LocalIdentityProvider
from .identity.sessions import SessionStore
from .integrations.atlassian.adapter import AtlassianJiraAdapter
from .integrations.atlassian.oauth import AtlassianOAuthService
from .integrations.github.adapter import GitHubMcpAdapter
from .integrations.github.oauth import GitHubOAuthService
from .integrations.github.rest_adapter import GitHubRestAdapter
from .integrations.llm.capability import LlmCapabilityChecker
from .integrations.llm.openai_compatible import OpenAICompatibleProvider
from .integrations.llm.readiness import JsonLlmReadinessStore, LlmReadinessService
from .integrations.mcp.client import sdk_mcp_client_factory
from .integrations.oauth.crypto import TokenCipher, TokenEncryptionUnavailable
from .integrations.oauth.token_store import DisabledTokenStore, EncryptedTokenStore
from .planner.service import PlannerService
from .planner.store import JsonPlanStore
from .project_profile.service import InitService
from .project_profile.store import JsonInitStore
from .publication.git_publisher import GitPublisher
from .publication.jira_publisher import JiraPublisher
from .publication.service import PublicationService
from .publication.store import JsonPublicationStore
from .runtime.agent_runtime import AgentRuntime
from .runtime.context import ContextAssembler
from .runtime.store import JsonAgentRunStore
from .storage.filesystem import JsonFileStorage
from .tools.builtin import default_agent_tools
from .tools.probes import probe_tools
from .tools.redaction import SecretRedactor
from .tools.registry import ToolRegistry
from .workflow.service import AgentWorkflowService
from .workflow.store import JsonWorkflowStore
from .workspace.branches import BranchSelector
from .workspace.credentials import GitCredentialProvider, GitHubCredentialProvider
from .workspace.git import GitCliRunner
from .workspace.manager import WorkspaceManager

logger = logging.getLogger(__name__)

_UNSET = object()


def create_app(
    settings: Settings | None = None,
    *,
    git_runner: GitCliRunner | None = None,
    git_credentials: GitCredentialProvider | None = None,
    planner_service: PlannerService | None = None,
    agent_workflow: AgentWorkflowService | None | object = _UNSET,
    publication: PublicationService | None | object = _UNSET,
    jira_issue_status: Callable[[str, str], Awaitable[str | None]] | None = None,
    jira_issue_details: (Callable[[str, str], Awaitable[JiraIssueDetails]] | None) = None,
) -> FastAPI:
    """Build the application; kept as a factory to avoid import-time side effects.

    ``git_runner``, ``git_credentials``, ``planner_service``, and
    ``agent_workflow`` are injectable test seams. Production uses the real Git
    CLI, the connected GitHub adapter, the Planner backed by the configured LLM
    provider, and the Runtime-owned engineering workflow.
    """
    settings = settings or load_settings()
    secret_values = [
        value.get_secret_value()
        for value in (
            settings.secret_key,
            settings.token_encryption_key,
            settings.llm_api_key,
            settings.atlassian_client_secret,
            settings.github_client_secret,
        )
        if value is not None
    ]
    redactor = SecretRedactor(secret_values)
    configure_logging(settings, redactor=redactor)

    storage = JsonFileStorage(settings.storage_root)
    sessions = SessionStore(
        storage,
        idle_timeout=timedelta(minutes=settings.session_idle_timeout_minutes),
        absolute_timeout=timedelta(hours=settings.session_absolute_timeout_hours),
    )

    try:
        cipher = TokenCipher(
            settings.token_encryption_key,
            key_version=settings.token_encryption_key_version,
        )
        token_store = EncryptedTokenStore(storage, cipher)
    except TokenEncryptionUnavailable as exc:
        token_store = DisabledTokenStore(str(exc))
        logger.warning(
            "token_encryption_disabled",
            extra={"context": {"reason": str(exc)}},
        )

    atlassian_http = httpx.AsyncClient(
        timeout=settings.atlassian_request_timeout_seconds,
        follow_redirects=False,
    )
    github_http = httpx.AsyncClient(
        timeout=settings.github_request_timeout_seconds,
        follow_redirects=False,
    )
    llm_http = httpx.AsyncClient(
        timeout=settings.llm_timeout_seconds,
        verify=settings.llm_tls_verify,
    )
    clients = (atlassian_http, github_http, llm_http)

    atlassian_oauth = AtlassianOAuthService(settings, http_client=atlassian_http)
    github_oauth = GitHubOAuthService(settings, http_client=github_http)
    llm = OpenAICompatibleProvider(settings, http_client=llm_http)
    atlassian_adapter = AtlassianJiraAdapter(
        settings, atlassian_oauth, token_store, sdk_mcp_client_factory
    )

    execution_store = JsonExecutionStore(storage)
    execution_history = JsonExecutionHistory(storage)
    active_git = git_runner or GitCliRunner(
        settings.git_executable,
        timeout_seconds=settings.git_clone_timeout_seconds,
    )
    workspace_manager = WorkspaceManager(
        storage,
        settings.workspace_root,
        active_git,
        retention_days=settings.workspace_retention_days,
    )
    branch_selector = BranchSelector(active_git)
    init_service = InitService(JsonInitStore(storage), now=utc_now)
    worker_guard = WorkerGuard(
        WorkerLock(Path(settings.storage_root) / "locks" / "worker.lock"),
        WorkerClaimStore(storage),
    )

    configuration_store = JsonConfigurationStore(storage)
    configuration_service = ConfigurationService(
        configuration_store,
        timeout_seconds=settings.configuration_request_timeout_seconds,
        max_value_chars=settings.configuration_max_value_chars,
        max_fields=settings.configuration_max_fields,
        redactor=redactor,
        tracked_path_checker=active_git.is_tracked,
        now=utc_now,
    )
    tool_registry = ToolRegistry(
        workspace_root=settings.workspace_root,
        timeout_seconds=settings.agent_tool_timeout_seconds,
        max_result_chars=settings.agent_tool_max_result_chars,
        redactor=redactor,
        allowed_command_prefixes=settings.tool_command_prefixes,
    )
    for tool in default_agent_tools(
        allowed_command_prefixes=settings.tool_command_prefixes,
        command_timeout_seconds=settings.agent_tool_timeout_seconds,
        configuration_service=configuration_service,
    ):
        tool_registry.register(tool)
    for probe in probe_tools():
        tool_registry.register(probe, probe=True)

    agent_registry = AgentRegistry(
        settings.agents_root,
        tools=tool_registry,
        configured_model=settings.llm_model,
    )
    agent_registry.refresh()

    runtime = AgentRuntime(
        provider=llm,
        tools=tool_registry,
        store=JsonAgentRunStore(storage, redactor=redactor),
        assembler=ContextAssembler(
            max_chars=settings.agent_context_max_chars,
            redactor=redactor,
        ),
        max_tool_rounds=settings.agent_runtime_max_tool_rounds,
        now=utc_now,
    )
    plan_store = JsonPlanStore(storage, redactor=redactor)
    planner = planner_service or PlannerService(
        provider=llm,
        registry=agent_registry,
        store=plan_store,
        max_context_chars=settings.planner_context_max_chars,
        redactor=redactor,
        now=utc_now,
    )
    workflow_store = JsonWorkflowStore(storage, redactor=redactor)
    if agent_workflow is _UNSET:
        # A custom Planner injection is a Phase 6 test seam; keep the workflow
        # disabled unless the caller also injects one explicitly.
        workflow: AgentWorkflowService | None = (
            None
            if planner_service is not None
            else AgentWorkflowService(
                registry=agent_registry,
                runtime=runtime,
                store=workflow_store,
                redactor=redactor,
                now=utc_now,
                max_review_attempts=settings.agent_workflow_max_review_attempts,
                max_plan_revisions=settings.agent_workflow_max_plan_revisions,
            )
        )
    else:
        workflow = agent_workflow  # type: ignore[assignment]

    publication_store = JsonPublicationStore(storage)
    publication_service = PublicationService(
        GitPublisher(
            active_git,
            publication_store,
            redactor=redactor,
            author_name=settings.git_commit_author_name,
            author_email=settings.git_commit_author_email,
        ),
        JiraPublisher(
            atlassian_adapter,
            publication_store,
            max_attempts=settings.jira_publication_max_attempts,
            retry_delays=settings.jira_publication_delays,
        ),
        publication_store,
        configuration=configuration_service,
        redactor=redactor,
    )
    if publication is _UNSET:
        # The real publication path is enabled for the production workflow.
        # Injected Planner/Workflow seams (tests) keep their historical
        # behavior unless they inject a publication service explicitly.
        publication_for_manager = (
            publication_service if planner_service is None and agent_workflow is _UNSET else None
        )
    else:
        publication_for_manager = publication  # type: ignore[assignment]

    async def _jira_issue_details(user_key: str, issue_key: str) -> JiraIssueDetails:
        """Ticket summary/description used when a launch supplies no task text."""
        view = await atlassian_adapter.find_issue(user_key, issue_key)
        fields = dict(view.fields)
        return JiraIssueDetails(
            summary=fields.get("Summary"),
            description=fields.get("Description"),
            issue_type=fields.get("Issue Type"),
            priority=fields.get("Priority"),
            status=fields.get("Status"),
        )

    executions = ExecutionManager(
        store=execution_store,
        history=execution_history,
        workspace=workspace_manager,
        worker=worker_guard,
        branch_selector=branch_selector,
        init_service=init_service,
        planner_service=planner,
        clone_base_url=settings.github_clone_base_url,
        agent_workflow=workflow,
        configuration=configuration_service,
        publication=publication_for_manager,  # type: ignore[arg-type]
        jira_issue_status=jira_issue_status or atlassian_adapter.issue_status,
        jira_issue_details=jira_issue_details or _jira_issue_details,
        blocked_jira_statuses=settings.jira_non_launchable_status_names,
    )
    configuration_service.attach_observer(executions)
    readiness = LlmReadinessService(
        settings=settings,
        provider=llm,
        checker=LlmCapabilityChecker(settings, tool_registry),
        store=JsonLlmReadinessStore(storage),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        executions.recover()
        await readiness.start()
        yield
        await readiness.stop()
        executions.shutdown()
        for client in clients:
            await client.aclose()

    app = FastAPI(title=settings.app_name, version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.storage = storage
    app.state.sessions = sessions
    app.state.identity = LocalIdentityProvider(settings)
    app.state.tokens = token_store
    app.state.atlassian_oauth = atlassian_oauth
    app.state.atlassian = atlassian_adapter
    app.state.github_oauth = github_oauth
    app.state.github = (
        GitHubMcpAdapter(settings, github_oauth, token_store, sdk_mcp_client_factory)
        if settings.github_metadata_mode == "mcp"
        else GitHubRestAdapter(settings, github_oauth, token_store, github_http)
    )
    app.state.llm = llm
    app.state.llm_readiness = readiness
    app.state.tools = tool_registry
    app.state.agents = agent_registry
    app.state.runtime = runtime
    app.state.redactor = redactor
    app.state.executions = executions
    app.state.init_service = init_service
    app.state.planner = planner
    app.state.plans = plan_store
    app.state.workflow = workflow
    app.state.workflows = workflow_store
    app.state.configuration = configuration_service
    app.state.configurations = configuration_store
    app.state.publication = publication_service
    app.state.publications = publication_store
    app.state.git_credentials = git_credentials or GitHubCredentialProvider(app.state.github)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    install_error_handlers(app)
    app.include_router(health_router, prefix=settings.api_prefix)
    app.include_router(auth_router, prefix=settings.api_prefix)
    app.include_router(integrations_router, prefix=settings.api_prefix)
    app.include_router(executions_router, prefix=settings.api_prefix)
    app.include_router(configuration_router, prefix=settings.api_prefix)
    app.include_router(publication_router, prefix=settings.api_prefix)
    if settings.app_env != "production":
        app.include_router(test_page_router)

    if settings.app_env == "production" and settings.local_auth_enabled is True:
        logger.warning("local_identity_enabled_in_production")
    if not settings.local_auth_effective:
        logger.info("identity_provider_not_configured")

    logger.info(
        "application_configured",
        extra={
            "context": {
                "environment": settings.app_env,
                "api_prefix": settings.api_prefix,
                "identity_mode": "local" if settings.local_auth_effective else "sso",
            }
        },
    )
    return app
