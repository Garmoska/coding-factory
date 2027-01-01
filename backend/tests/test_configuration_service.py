"""Phase 8 service tests: validation, classification, tracking, and lifecycle."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest

from code_factory.configuration.models import (
    ConfigField,
    ConfigurationConflictError,
    ConfigurationFatalError,
    ConfigurationValidationError,
    ConfigurationWriteError,
    RequestStatus,
)
from code_factory.configuration.service import ConfigurationService
from code_factory.configuration.store import JsonConfigurationStore
from code_factory.execution.cancellation import CancellationController
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.redaction import REDACTED, SecretRedactor

CANARY = "canary-secret-value-9f3a"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "workspace"
    path.mkdir()
    (path / ".git").mkdir()
    (path / ".git" / "info").mkdir(parents=True)
    return path


def build_service(
    workspace: Path,
    tmp_path: Path,
    *,
    timeout: float = 5.0,
    tracked: bool = False,
    max_value_chars: int = 4096,
    redactor: SecretRedactor | None = None,
) -> ConfigurationService:
    store = JsonConfigurationStore(JsonFileStorage(tmp_path / "storage"))
    return ConfigurationService(
        store,
        timeout_seconds=timeout,
        max_value_chars=max_value_chars,
        redactor=redactor or SecretRedactor(),
        tracked_path_checker=lambda _workspace, _relative: tracked,
    )


async def wait_for_pending(
    service: ConfigurationService,
    *,
    owner: str = "alice",
    execution_id: str,
):
    for _ in range(300):
        request = service.pending_request(owner_key=owner, execution_id=execution_id)
        if request is not None:
            return request
        await asyncio.sleep(0.01)
    raise AssertionError("Configuration request did not become pending.")


async def start_request(
    service: ConfigurationService,
    workspace: Path,
    *,
    target: str,
    template: str | None,
    fields: list[ConfigField],
    execution_id: str,
    cancellation=None,
):
    task = asyncio.create_task(
        service.request_and_wait(
            execution_id=execution_id,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=cancellation,
            target_file=target,
            template_file=template,
            reason="Need configuration.",
            fields=fields,
        )
    )
    request = await wait_for_pending(service, execution_id=execution_id)
    return task, request


def storage_text(tmp_path: Path) -> str:
    storage = tmp_path / "storage"
    parts = []
    for path in storage.rglob("*.json"):
        parts.append(path.read_text(encoding="utf-8"))
    return "\n".join(parts)


async def test_request_metadata_never_contains_values(tmp_path: Path, workspace: Path) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    execution_id = str(uuid.uuid4())
    task, request = await start_request(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[ConfigField(name="API_KEY", secret=False)],
        execution_id=execution_id,
    )
    applied = service.submit(
        user_key="alice",
        execution_id=execution_id,
        request_id=request.request_id,
        values={"API_KEY": CANARY},
        workspace_path=workspace,
    )
    assert await task == applied
    assert CANARY not in storage_text(tmp_path)
    public = applied.to_public_dict()
    assert CANARY not in str(public)
    assert public["applied_parameters"] == ["API_KEY"]


async def test_validation_errors_are_sanitized_and_keep_request_pending(
    tmp_path: Path, workspace: Path
) -> None:
    (workspace / ".env.example").write_text("API_KEY=\nPORT=8080\n", encoding="utf-8")
    service = build_service(workspace, tmp_path, max_value_chars=32)
    execution_id = str(uuid.uuid4())
    task, request = await start_request(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[
            ConfigField(name="API_KEY", secret=True),
            ConfigField(name="PORT", type="integer"),
        ],
        execution_id=execution_id,
    )

    def submit(values):
        return service.submit(
            user_key="alice",
            execution_id=execution_id,
            request_id=request.request_id,
            values=values,
            workspace_path=workspace,
        )

    with pytest.raises(ConfigurationValidationError) as error:
        submit({"API_KEY": CANARY, "PORT": "8080", "EXTRA_FIELD": "x"})
    assert error.value.code == "unknown_configuration_fields"
    assert "EXTRA_FIELD" not in error.value.message
    assert CANARY not in error.value.message

    # Even a secret placed in an unknown key position is not echoed.
    with pytest.raises(ConfigurationValidationError) as error:
        submit({CANARY: "x", "API_KEY": CANARY, "PORT": "8080"})
    assert CANARY not in error.value.message

    with pytest.raises(ConfigurationValidationError) as error:
        submit({"PORT": "8080"})
    assert "API_KEY" in error.value.message
    assert CANARY not in error.value.message

    with pytest.raises(ConfigurationValidationError) as error:
        submit({"API_KEY": CANARY * 10, "PORT": "8080"})
    assert CANARY not in error.value.message

    with pytest.raises(ConfigurationValidationError) as error:
        submit({"API_KEY": 12345, "PORT": "8080"})
    assert CANARY not in error.value.message

    with pytest.raises(ConfigurationValidationError) as error:
        submit({"API_KEY": CANARY, "PORT": "not-an-integer"})
    assert "PORT" in error.value.message
    assert "not-an-integer" not in error.value.message

    with pytest.raises(ConfigurationValidationError) as error:
        submit({"API_KEY": CANARY + "\nmore", "PORT": "8080"})
    assert CANARY not in error.value.message

    applied = submit({"API_KEY": CANARY, "PORT": "9090"})
    assert applied.status is RequestStatus.APPLIED
    assert await task == applied
    assert "API_KEY=" + CANARY in (workspace / ".env").read_text(encoding="utf-8")


async def test_secret_target_tracked_is_rejected_before_write(
    tmp_path: Path, workspace: Path
) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    service = build_service(workspace, tmp_path, tracked=True)
    execution_id = str(uuid.uuid4())
    task, request = await start_request(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[ConfigField(name="API_KEY", secret=True)],
        execution_id=execution_id,
    )
    with pytest.raises(ConfigurationConflictError) as error:
        service.submit(
            user_key="alice",
            execution_id=execution_id,
            request_id=request.request_id,
            values={"API_KEY": CANARY},
            workspace_path=workspace,
        )
    assert error.value.code == "configuration_secret_target_tracked"
    assert CANARY not in str(error.value)
    with pytest.raises(ConfigurationFatalError) as fatal:
        await task
    assert fatal.value.code == "configuration_secret_target_tracked"
    assert not (workspace / ".env").exists()
    assert CANARY not in storage_text(tmp_path)


async def test_secret_target_without_git_is_rejected(tmp_path: Path, workspace: Path) -> None:
    (workspace / ".git" / "info").rmdir()
    (workspace / ".git").rmdir()
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    execution_id = str(uuid.uuid4())
    task, request = await start_request(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[ConfigField(name="API_KEY", secret=True)],
        execution_id=execution_id,
    )
    with pytest.raises(ConfigurationWriteError) as error:
        service.submit(
            user_key="alice",
            execution_id=execution_id,
            request_id=request.request_id,
            values={"API_KEY": CANARY},
            workspace_path=workspace,
        )
    assert error.value.code == "git_exclusion_unavailable"
    with pytest.raises(ConfigurationFatalError):
        await task
    assert not (workspace / ".env").exists()


async def test_non_secret_tracked_target_is_allowed(tmp_path: Path, workspace: Path) -> None:
    target = workspace / "config.json"
    target.write_text('{"debug": false}\n', encoding="utf-8")
    service = build_service(workspace, tmp_path, tracked=True)
    execution_id = str(uuid.uuid4())
    task, request = await start_request(
        service,
        workspace,
        target="config.json",
        template=None,
        fields=[ConfigField(name="debug", type="boolean")],
        execution_id=execution_id,
    )
    applied = service.submit(
        user_key="alice",
        execution_id=execution_id,
        request_id=request.request_id,
        values={"debug": "true"},
        workspace_path=workspace,
    )
    assert await task == applied
    assert applied.excluded_from_git is False
    assert target.read_text(encoding="utf-8") == '{\n  "debug": true\n}\n'


async def test_submitted_secret_is_registered_with_redactor(
    tmp_path: Path, workspace: Path
) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    redactor = SecretRedactor()
    service = build_service(workspace, tmp_path, redactor=redactor)
    execution_id = str(uuid.uuid4())
    task, request = await start_request(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[ConfigField(name="API_KEY", secret=True)],
        execution_id=execution_id,
    )
    service.submit(
        user_key="alice",
        execution_id=execution_id,
        request_id=request.request_id,
        values={"API_KEY": CANARY},
        workspace_path=workspace,
    )
    await task
    assert request.secret_bearing is True
    assert redactor.redact_text(f"before {CANARY} after") == f"before {REDACTED} after"


async def test_cancel_pending_wakes_tool(tmp_path: Path, workspace: Path) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    execution_id = str(uuid.uuid4())
    task, request = await start_request(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[ConfigField(name="API_KEY", secret=True)],
        execution_id=execution_id,
    )
    service.cancel_pending(execution_id)
    with pytest.raises(ConfigurationFatalError) as error:
        await task
    assert error.value.code == "cancelled"
    stored = service.requests_for_execution(owner_key="alice", execution_id=execution_id)
    assert stored[-1].request_id == request.request_id
    assert stored[-1].status is RequestStatus.CANCELLED


async def test_cancellation_controller_wakes_tool(tmp_path: Path, workspace: Path) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    controller = CancellationController()
    execution_id = str(uuid.uuid4())
    task, _ = await start_request(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[ConfigField(name="API_KEY", secret=True)],
        execution_id=execution_id,
        cancellation=controller,
    )
    controller.request_cancel()
    with pytest.raises(ConfigurationFatalError) as error:
        await task
    assert error.value.code == "cancelled"


async def test_expire_all_pending(tmp_path: Path, workspace: Path) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    execution_id = str(uuid.uuid4())
    task, _ = await start_request(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[ConfigField(name="API_KEY", secret=True)],
        execution_id=execution_id,
    )
    service.expire_all_pending()
    with pytest.raises(ConfigurationFatalError) as error:
        await task
    assert error.value.code == "configuration_expired"
    stored = service.requests_for_execution(owner_key="alice", execution_id=execution_id)
    assert stored[-1].status is RequestStatus.EXPIRED


async def test_newer_request_supersedes_pending(tmp_path: Path, workspace: Path) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    execution_id = str(uuid.uuid4())
    first_task, first = await start_request(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[ConfigField(name="API_KEY", secret=True)],
        execution_id=execution_id,
    )
    second_task = asyncio.create_task(
        service.request_and_wait(
            execution_id=execution_id,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file=".env",
            template_file=None,
            reason="Second request.",
            fields=[ConfigField(name="API_KEY", secret=True)],
        )
    )
    second = None
    for _ in range(300):
        candidate = service.pending_request(owner_key="alice", execution_id=execution_id)
        if candidate is not None and candidate.request_id != first.request_id:
            second = candidate
            break
        await asyncio.sleep(0.01)
    assert second is not None
    with pytest.raises(ConfigurationFatalError) as first_error:
        await first_task
    assert first_error.value.code == "configuration_superseded"
    service.cancel_pending(execution_id)
    with pytest.raises(ConfigurationFatalError):
        await second_task
    first_stored = [
        item
        for item in service.requests_for_execution(owner_key="alice", execution_id=execution_id)
        if item.request_id == first.request_id
    ][0]
    assert first_stored.status is RequestStatus.EXPIRED
    assert second.request_id != first.request_id


async def test_template_format_mismatch_and_secret_template(
    tmp_path: Path, workspace: Path
) -> None:
    (workspace / "config.json").write_text('{"debug": false}\n', encoding="utf-8")
    (workspace / "config.example.yaml").write_text("debug: false\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    execution_id = str(uuid.uuid4())
    with pytest.raises(ConfigurationFatalError) as error:
        await service.request_and_wait(
            execution_id=execution_id,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file="config.json",
            template_file="config.example.yaml",
            reason="Need config",
            fields=[ConfigField(name="debug", type="boolean")],
        )
    assert error.value.code == "template_format_mismatch"

    (workspace / ".env").write_text("API_KEY=existing\n", encoding="utf-8")
    with pytest.raises(ConfigurationFatalError) as error:
        await service.request_and_wait(
            execution_id=execution_id,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file=".env",
            template_file=".env",
            reason="Need config",
            fields=[ConfigField(name="API_KEY", secret=True)],
        )
    assert error.value.code == "secret_template"


async def test_type_mismatch_and_non_scalar_key_are_rejected(
    tmp_path: Path, workspace: Path
) -> None:
    (workspace / "config.json").write_text('{"port": 8080, "nested": {"a": 1}}\n', encoding="utf-8")
    service = build_service(workspace, tmp_path)
    execution_id = str(uuid.uuid4())
    with pytest.raises(ConfigurationFatalError) as error:
        await service.request_and_wait(
            execution_id=execution_id,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file="config.json",
            template_file=None,
            reason="Need config",
            fields=[ConfigField(name="port", type="string")],
        )
    assert error.value.code == "field_type_mismatch"

    with pytest.raises(ConfigurationFatalError) as error:
        await service.request_and_wait(
            execution_id=execution_id,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file="config.json",
            template_file=None,
            reason="Need config",
            fields=[ConfigField(name="nested")],
        )
    assert error.value.code == "non_scalar_config_key"


async def test_hard_cancelled_wait_marks_request_cancelled(tmp_path: Path, workspace: Path) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    execution_id = str(uuid.uuid4())
    task, request = await start_request(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[ConfigField(name="API_KEY", secret=True)],
        execution_id=execution_id,
    )
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    stored = service.requests_for_execution(owner_key="alice", execution_id=execution_id)
    assert stored[-1].request_id == request.request_id
    assert stored[-1].status is RequestStatus.CANCELLED
    assert stored[-1].error is not None and stored[-1].error["code"] == "cancelled"
    assert service.pending_request(owner_key="alice", execution_id=execution_id) is None
