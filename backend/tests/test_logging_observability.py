"""Observability: structured logs, correlation, file rotation, lifecycle events."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from pydantic import ValidationError

from code_factory.agents.roles import (
    ANALYST_AGENT_ID,
    DEVELOPER_AGENT_ID,
    REVIEWER_AGENT_ID,
    TESTER_AGENT_ID,
)
from code_factory.core.config import Settings
from code_factory.core.logging import (
    JsonFormatter,
    configure_logging,
    request_context,
)
from code_factory.execution.models import ExecutionStatus
from code_factory.execution.service import ExecutionServiceError
from code_factory.mcp_server.server import (
    McpAuthenticationError,
    StrictToolArgumentsMiddleware,
    build_mcp_server,
)
from code_factory.tools.redaction import SecretRedactor
from tests.fakes import build_execution_harness, launch_execution
from tests.test_mcp_tool_service import (
    PRINCIPAL,
    FakeExecutions,
    FakeLaunchService,
    make_record,
    make_service,
)
from tests.test_planner_service import (
    Sequence,
    invalid_plan,
    make_context,
    make_registry,
    valid_plan,
)
from tests.test_planner_service import (
    make_service as make_planner_service,
)
from tests.test_workflow_service import (
    RoleHandler,
    _full_plan,
    _plan_record,
    build_workflow,
)


class ListHandler(logging.Handler):
    """Capture formatted JSON payloads for assertions."""

    def __init__(self, formatter: JsonFormatter) -> None:
        super().__init__()
        self.setFormatter(formatter)
        self.payloads: list[dict[str, Any]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.payloads.append(json.loads(self.format(record)))


def test_json_formatter_adds_request_id_and_redacts_all_fields() -> None:
    formatter = JsonFormatter(
        secrets=["super-secret"],
        redactor=SecretRedactor(["hidden-canary"]),
    )
    try:
        raise RuntimeError("boom hidden-canary")
    except RuntimeError:
        record = logging.LogRecord(
            "observability.test",
            logging.INFO,
            __file__,
            1,
            "value super-secret",
            None,
            sys.exc_info(),
        )
    record.context = {"token": "abc", "note": "hidden-canary", "safe": "ok"}

    with request_context() as request_id:
        payload = json.loads(formatter.format(record))

    assert payload["request_id"] == request_id
    assert payload["message"] == "value ***REDACTED***"
    assert payload["context"] == {
        "token": "***REDACTED***",
        "note": "***REDACTED***",
        "safe": "ok",
    }
    assert "hidden-canary" not in payload["exception"]
    assert "super-secret" not in json.dumps(payload)


def test_request_context_reuses_the_bound_identifier() -> None:
    with request_context("req-abcdefgh1234") as outer:
        assert outer == "req-abcdefgh1234"
        with request_context() as inner:
            assert inner == outer
        with request_context("not a valid id!") as fallback:
            assert fallback == outer


def test_configure_logging_writes_rotating_redacted_json_file(tmp_path: Path) -> None:
    root = logging.getLogger()
    storage = tmp_path / "storage"
    settings = Settings(
        _env_file=None,
        app_env="test",
        storage_root=storage,
        secret_key="configured-secret",
        log_level="INFO",
        log_file_max_bytes=400,
        log_file_backup_count=2,
    )
    configure_logging(settings, redactor=SecretRedactor(["hidden-canary"]))
    try:
        log_path = storage / "logs" / "code-factory.log"
        file_handlers = [
            handler
            for handler in root.handlers
            if getattr(handler, "_code_factory_file_handler", False)
        ]
        assert len(file_handlers) == 1
        logger = logging.getLogger("observability.rotation")
        for index in range(60):
            logger.info(
                "rotating event %d hidden-canary",
                index,
                extra={"context": {"index": index, "token": "secret-token-value"}},
            )
        assert log_path.exists()
        assert list((storage / "logs").glob("code-factory.log.*"))
        last_line = log_path.read_text(encoding="utf-8").splitlines()[-1]
        payload = json.loads(last_line)
        assert payload["message"].startswith("rotating event ")
        assert payload["message"].endswith("***REDACTED***")
        assert payload["context"]["token"] == "***REDACTED***"
        combined = "\n".join(
            path.read_text(encoding="utf-8") for path in (storage / "logs").glob("*")
        )
        assert "hidden-canary" not in combined
        assert "secret-token-value" not in combined
        assert "configured-secret" not in combined
    finally:
        configure_logging(
            Settings(
                _env_file=None,
                app_env="test",
                storage_root=tmp_path / "cleanup",
                log_file_enabled=False,
            )
        )


def test_log_file_settings_default_override_and_disable(tmp_path: Path) -> None:
    default = Settings(_env_file=None, app_env="test", storage_root=tmp_path / "storage")
    assert default.log_file_path == tmp_path / "storage" / "logs" / "code-factory.log"

    custom = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        log_file=tmp_path / "custom" / "app.log",
    )
    assert custom.log_file_path == tmp_path / "custom" / "app.log"

    disabled = Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        log_file_enabled=False,
    )
    assert disabled.log_file_path is None


def test_log_file_limits_are_validated() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="test", log_file_max_bytes=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="test", log_file_backup_count=-1)


def test_http_request_id_header_and_json_log(client) -> None:
    capture = ListHandler(JsonFormatter(redactor=SecretRedactor(["hidden-canary"])))
    root = logging.getLogger()
    root.addHandler(capture)
    try:
        response = client.get("/api/health", headers={"X-Request-ID": "req-12345678abcd"})
        invalid = client.get("/api/health", headers={"X-Request-ID": "bad id with spaces"})
    finally:
        root.removeHandler(capture)

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "req-12345678abcd"
    generated = invalid.headers["X-Request-ID"]
    assert generated != "bad id with spaces"
    assert len(generated) == 32

    health_payloads = [
        payload
        for payload in capture.payloads
        if payload["message"] == "http_request_completed"
        and payload["context"]["path"] == "/api/health"
    ]
    assert [payload["request_id"] for payload in health_payloads] == [
        "req-12345678abcd",
        generated,
    ]
    assert all(isinstance(payload["context"]["duration_ms"], int) for payload in health_payloads)


async def test_mcp_tool_lifecycle_events_include_phase_and_duration(caplog) -> None:
    record = make_record(status=ExecutionStatus.RUNNING, phase="agent_workflow")
    executions = FakeExecutions()
    launch = FakeLaunchService(record, delay=0.05, executions=executions)
    service = make_service(launch, executions, poll=0.005)

    with caplog.at_level(logging.INFO, logger="code_factory.mcp_server.tool_service"):
        result = await service.create_from_ticket(
            principal=PRINCIPAL,
            ticket="ABC-1",
            repository="org/repo",
        )

    assert result.ok is True
    names = [item.getMessage() for item in caplog.records]
    assert "mcp_tool_invocation_started" in names
    assert "mcp_tool_phase_changed" in names
    assert "mcp_tool_invocation_completed" in names
    phase = next(item for item in caplog.records if item.getMessage() == "mcp_tool_phase_changed")
    assert phase.context["execution_id"] == record.execution_id
    assert phase.context["phase"] == "agent_workflow"
    completed = next(
        item for item in caplog.records if item.getMessage() == "mcp_tool_invocation_completed"
    )
    assert completed.context["execution_id"] == record.execution_id
    assert isinstance(completed.context["duration_ms"], int)


async def test_mcp_tool_validation_rejection_is_logged_without_raw_input(caplog) -> None:
    service = make_service(FakeLaunchService())

    with caplog.at_level(logging.INFO, logger="code_factory.mcp_server.tool_service"):
        result = await service.create_from_ticket(
            principal=PRINCIPAL,
            ticket="not a valid ticket value",
            repository="org/repo",
        )

    assert result.error is not None
    assert result.error.code == "invalid_ticket"
    records = [
        item for item in caplog.records if item.getMessage() == "mcp_tool_validation_rejected"
    ]
    assert records and records[0].context["code"] == "invalid_ticket"
    assert "not a valid ticket value" not in caplog.text


async def test_mcp_tool_lifecycle_records_correlation_id(caplog) -> None:
    record = make_record(status=ExecutionStatus.COMPLETED, phase="completed")
    executions = FakeExecutions()
    launch = FakeLaunchService(record, executions=executions)
    service = make_service(launch, executions, poll=0.005)
    capture = ListHandler(JsonFormatter())
    root = logging.getLogger()
    old_level = logging.getLogger("code_factory.mcp_server.tool_service").level
    logging.getLogger("code_factory.mcp_server.tool_service").setLevel(logging.INFO)
    root.addHandler(capture)
    try:
        await service.create_from_ticket(
            principal=PRINCIPAL,
            ticket="ABC-1",
            repository="org/repo",
        )
    finally:
        root.removeHandler(capture)
        logging.getLogger("code_factory.mcp_server.tool_service").setLevel(old_level)

    payloads = [
        payload
        for payload in capture.payloads
        if payload["message"].startswith("mcp_tool_") and "request_id" in payload
    ]
    assert payloads
    ids = {payload["request_id"] for payload in payloads}
    assert len(ids) == 1


async def test_mcp_tool_timeout_and_rejection_log_duration(caplog) -> None:
    record = make_record()
    executions = FakeExecutions()
    launch = FakeLaunchService(record, delay=5.0, executions=executions)
    service = make_service(launch, executions, poll=0.005)

    with caplog.at_level(logging.WARNING, logger="code_factory.mcp_server.tool_service"):
        timeout_result = await service.create_from_ticket(
            principal=PRINCIPAL,
            ticket="ABC-1",
            repository="org/repo",
            timeout_seconds=0.05,
        )
    assert timeout_result.error is not None
    assert timeout_result.error.code == "mcp_tool_timeout"
    timeouts = [item for item in caplog.records if item.getMessage() == "mcp_tool_timeout"]
    assert timeouts and isinstance(timeouts[0].context["duration_ms"], int)

    caplog.clear()
    rejected_launch = FakeLaunchService(
        error=ExecutionServiceError("Busy.", code="worker_busy", status_code=409)
    )
    rejected_service = make_service(rejected_launch)
    with caplog.at_level(logging.INFO, logger="code_factory.mcp_server.tool_service"):
        rejected_result = await rejected_service.create_from_ticket(
            principal=PRINCIPAL,
            ticket="ABC-1",
            repository="org/repo",
        )
    assert rejected_result.error is not None
    assert rejected_result.error.code == "worker_busy"
    rejected = [item for item in caplog.records if item.getMessage() == "mcp_tool_rejected"]
    assert rejected and rejected[0].context["code"] == "worker_busy"
    assert isinstance(rejected[0].context["duration_ms"], int)


async def test_mcp_arguments_rejection_logs_only_argument_names(caplog) -> None:
    middleware = StrictToolArgumentsMiddleware()
    ctx = SimpleNamespace(
        method="tools/call",
        params={
            "name": "create_from_ticket",
            "arguments": {
                "ticket": "ABC-1",
                "repository": "org/repo",
                "github_token": "ghp_secret_value",
            },
        },
    )

    async def call_next(_ctx: Any) -> str:
        raise AssertionError("The tool must not be reached.")

    with caplog.at_level(logging.WARNING, logger="code_factory.mcp_server.server"):
        with pytest.raises(MCPError):
            await middleware(ctx, call_next)
    records = [
        item for item in caplog.records if item.getMessage() == "mcp_tool_arguments_rejected"
    ]
    assert records
    assert records[0].context["unexpected_arguments"] == ["github_token"]
    assert "ghp_secret_value" not in caplog.text


async def test_mcp_authentication_failure_is_logged(caplog) -> None:
    class _UnusedService:
        async def create_from_ticket(self, **_kwargs: Any) -> Any:
            raise AssertionError("The service must not be reached.")

    def resolver(_ctx: Any) -> Any:
        raise McpAuthenticationError("Authentication required.")

    server = build_mcp_server(
        service=_UnusedService(),  # type: ignore[arg-type]
        resolve_principal=resolver,
    )
    with caplog.at_level(logging.WARNING, logger="code_factory.mcp_server.server"):
        try:
            await server.call_tool(
                "create_from_ticket",
                {"ticket": "ABC-1", "repository": "org/repo"},
            )
        except ToolError:
            pass
    records = [
        item for item in caplog.records if item.getMessage() == "mcp_tool_authentication_failed"
    ]
    assert records
    assert records[0].context["reason"] == "missing_principal"


def test_execution_lifecycle_logs_are_emitted(tmp_path: Path, caplog) -> None:
    harness = build_execution_harness(tmp_path)
    with caplog.at_level(logging.INFO, logger="code_factory.execution.service"):
        record = launch_execution(harness)
        harness.manager.cancel("alice", record.execution_id)

    names = [item.getMessage() for item in caplog.records]
    assert "execution_launch_accepted" in names
    phase_events = [
        item for item in caplog.records if item.getMessage() == "execution_phase_changed"
    ]
    assert [(item.context["from_phase"], item.context["to_phase"]) for item in phase_events] == [
        ("provisioning", "branch_selected"),
        ("branch_selected", "workspace_ready"),
        ("workspace_ready", "init"),
        ("init", "ticket_execution_ready"),
    ]
    finished = [item for item in caplog.records if item.getMessage() == "execution_finished"]
    assert finished
    assert finished[0].context["execution_id"] == record.execution_id
    assert finished[0].context["status"] == "Cancelled"
    assert finished[0].context["error_code"] == "cancelled"
    assert "duration_ms" in finished[0].context


async def test_planner_logs_rejected_attempts_and_success(tmp_path: Path, caplog) -> None:
    registry = make_registry(tmp_path)
    context = make_context(tmp_path)
    sequence = Sequence([invalid_plan(context), valid_plan(context)])
    service, _store, _provider, sleeps = make_planner_service(tmp_path, registry, sequence)

    with caplog.at_level(logging.INFO, logger="code_factory.planner.service"):
        record = await service.create_plan(context)

    assert record.attempts == 2
    assert sleeps == [2]
    rejected = [item for item in caplog.records if item.getMessage() == "planner_attempt_rejected"]
    assert len(rejected) == 1
    assert rejected[0].context["attempt"] == 1
    assert rejected[0].context["issue_codes"]
    succeeded = [item for item in caplog.records if item.getMessage() == "planner_succeeded"]
    assert succeeded
    assert succeeded[0].context["attempt"] == 2
    assert succeeded[0].context["agents"] == len(record.plan.get("agents", []))


async def test_workflow_and_agent_runtime_emit_stage_events(tmp_path: Path, caplog) -> None:
    handler = RoleHandler()
    (
        service,
        context,
        _provider,
        _storage,
        _workflow_store,
        _run_store,
        registry,
        _repo,
        sleeps,
    ) = build_workflow(tmp_path, handler=handler)
    plan = _plan_record(registry, context, _full_plan(context))

    with caplog.at_level(logging.INFO):
        result = await service.run(context, plan=plan)

    assert result.status == "completed"
    assert sleeps == []
    names = [item.getMessage() for item in caplog.records]
    assert "workflow_started" in names
    assert names.count("workflow_stage_started") == 4
    assert names.count("workflow_stage_completed") == 4
    assert "workflow_finished" in names
    assert "agent_run_started" in names
    assert "agent_run_finished" in names

    started_agents = [
        item.context["agent_id"]
        for item in caplog.records
        if item.getMessage() == "workflow_stage_started"
    ]
    assert started_agents == [
        ANALYST_AGENT_ID,
        DEVELOPER_AGENT_ID,
        TESTER_AGENT_ID,
        REVIEWER_AGENT_ID,
    ]
    completed = [item for item in caplog.records if item.getMessage() == "workflow_stage_completed"]
    reviewer = next(item for item in completed if item.context["agent_id"] == REVIEWER_AGENT_ID)
    assert reviewer.context["review_verdict"] == "approved"
    assert isinstance(reviewer.context["duration_ms"], int)
    tester = next(item for item in completed if item.context["agent_id"] == TESTER_AGENT_ID)
    assert tester.context["tests_passed"] is True
    finished = next(item for item in caplog.records if item.getMessage() == "workflow_finished")
    assert finished.context["status"] == "completed"
    assert finished.context["stages"] == 4
