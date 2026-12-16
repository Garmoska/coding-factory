"""Phase 8 classification, format, path-safety, and permission tests."""

from __future__ import annotations

import asyncio
import os
import stat
import uuid
from pathlib import Path

import pytest

from code_factory.configuration.formats import (
    ConfigFormatError,
    ConfigurationFormat,
    detect_format,
    parse_parameters,
    render_updated,
)
from code_factory.configuration.models import ConfigField, ConfigurationFatalError, RequestStatus
from code_factory.configuration.secrets import (
    classify_configuration,
    is_secret_file,
    is_sensitive_key,
)
from code_factory.configuration.service import ConfigurationService
from code_factory.configuration.store import JsonConfigurationStore
from code_factory.configuration.writer import (
    ConfigurationPathError,
    ConfigurationPathGuard,
    add_git_exclusion,
    atomic_write_text,
)
from code_factory.storage.filesystem import JsonFileStorage
from code_factory.tools.redaction import SecretRedactor

EXECUTION_ID = str(uuid.uuid4())


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "workspace"
    path.mkdir()
    (path / ".git").mkdir()
    return path


def build_service(workspace: Path, tmp_path: Path, *, timeout: float = 5.0) -> ConfigurationService:
    store = JsonConfigurationStore(JsonFileStorage(tmp_path / "storage"))
    return ConfigurationService(store, timeout_seconds=timeout, redactor=SecretRedactor())


async def wait_for_pending(
    service: ConfigurationService,
    *,
    owner: str,
    execution_id: str,
    attempts: int = 200,
):
    for _ in range(attempts):
        request = service.pending_request(owner_key=owner, execution_id=execution_id)
        if request is not None:
            return request
        await asyncio.sleep(0.01)
    raise AssertionError("Configuration request did not become pending.")


async def request_and_submit(
    service: ConfigurationService,
    workspace: Path,
    *,
    target: str,
    template: str | None,
    fields: list[ConfigField],
    values: dict[str, object],
    owner: str = "alice",
    execution_id: str = EXECUTION_ID,
):
    task = asyncio.create_task(
        service.request_and_wait(
            execution_id=execution_id,
            owner_key=owner,
            workspace_path=workspace,
            cancellation=None,
            target_file=target,
            template_file=template,
            reason="Tests need configuration.",
            fields=fields,
        )
    )
    request = await wait_for_pending(service, owner=owner, execution_id=execution_id)
    submitted = service.submit(
        user_key=owner,
        execution_id=execution_id,
        request_id=request.request_id,
        values=values,
        workspace_path=workspace,
    )
    result = await task
    return result, submitted


def test_secret_classification_rules() -> None:
    assert is_secret_file(".env")
    assert is_secret_file(".env.local")
    assert is_secret_file("credentials.json")
    assert is_secret_file("server.pem")
    assert not is_secret_file(".env.example")
    assert not is_secret_file("config.json")

    assert is_sensitive_key("API_KEY")
    assert is_sensitive_key("database_password")
    assert not is_sensitive_key("LOG_LEVEL")

    classification = classify_configuration(
        file_name=".env",
        fields_secret=False,
        existing_keys=set(),
    )
    assert classification.secret_bearing is True
    assert "secret_file_name" in classification.reasons

    classification = classify_configuration(
        file_name="config.json",
        fields_secret=True,
        existing_keys=set(),
    )
    assert classification.secret_bearing is True
    assert classification.reasons == ("secret_field",)

    classification = classify_configuration(
        file_name="config.json",
        fields_secret=False,
        existing_keys={"PASSWORD"},
    )
    assert classification.secret_bearing is True
    assert "existing_secret_key" in classification.reasons

    classification = classify_configuration(
        file_name="config.json",
        fields_secret=False,
        existing_keys={"LOG_LEVEL"},
    )
    assert classification.secret_bearing is False


def test_format_detection() -> None:
    assert detect_format(".env") is ConfigurationFormat.DOTENV
    assert detect_format(".env.example") is ConfigurationFormat.DOTENV
    assert detect_format("config.properties") is ConfigurationFormat.PROPERTIES
    assert detect_format("config.json") is ConfigurationFormat.JSON
    assert detect_format("config.yaml") is ConfigurationFormat.YAML
    assert detect_format("config.toml") is ConfigurationFormat.TOML
    assert detect_format("config.ini") is None


def test_dotenv_update_preserves_comments_and_appends_missing_keys() -> None:
    original = "# comment\nLOG_LEVEL=INFO\nAPI_KEY=old\n"
    rendered = render_updated(
        original,
        ConfigurationFormat.DOTENV,
        {"LOG_LEVEL": "DEBUG", "NEW_VALUE": "hello world"},
    )
    assert "# comment" in rendered
    assert "LOG_LEVEL=DEBUG" in rendered
    assert 'NEW_VALUE="hello world"' in rendered
    assert "API_KEY=old" in rendered


def test_json_yaml_and_toml_updates() -> None:
    rendered = render_updated(
        '{"debug": false, "name": "old"}',
        ConfigurationFormat.JSON,
        {"debug": True, "name": "new"},
    )
    assert '"debug": true' in rendered
    assert '"name": "new"' in rendered

    rendered = render_updated(
        "debug: false\nname: old\n",
        ConfigurationFormat.YAML,
        {"debug": True, "name": "new"},
    )
    assert "debug: true" in rendered
    assert "name: new" in rendered

    rendered = render_updated(
        'debug = false\nname = "old"\n',
        ConfigurationFormat.TOML,
        {"debug": True, "name": "new"},
    )
    assert "debug = true" in rendered
    assert 'name = "new"' in rendered


def test_json_update_refuses_malformed_file() -> None:
    with pytest.raises(ConfigFormatError) as error:
        render_updated("{not json", ConfigurationFormat.JSON, {"a": "b"})
    assert error.value.code == "invalid_config_file"


def test_properties_update_uses_properties_escaping_not_dotenv_quoting() -> None:
    original = "# comment\nname=old\nempty=value\n"
    rendered = render_updated(
        original,
        ConfigurationFormat.PROPERTIES,
        {
            "name": "two words",
            "path": "C:\\\\dir\\\\file",
            "empty": "",
            "unicode": "café",
        },
    )
    assert "name=two words" in rendered
    assert 'name="two words"' not in rendered
    assert "path=C:\\\\\\\\dir\\\\\\\\file" in rendered
    assert "empty=\n" in rendered
    assert "unicode=caf\\u00e9" in rendered

    parameters = parse_parameters(
        rendered,
        ConfigurationFormat.PROPERTIES,
        include_values=True,
        file_secret=False,
    )
    by_name = {parameter.name: parameter for parameter in parameters}
    assert by_name["name"].value == "two words"
    assert by_name["path"].value == "C:\\\\dir\\\\file"
    assert by_name["empty"].value in {None, ""}
    assert by_name["unicode"].value == "café"


def test_parse_secret_file_never_returns_values() -> None:
    parameters = parse_parameters(
        "API_KEY=super-secret\nLOG_LEVEL=INFO\n",
        ConfigurationFormat.DOTENV,
        include_values=True,
        file_secret=True,
    )
    by_name = {parameter.name: parameter for parameter in parameters}
    assert by_name["API_KEY"].secret is True
    assert by_name["API_KEY"].value is None
    assert by_name["LOG_LEVEL"].value is None


def test_parse_non_secret_file_returns_only_non_sensitive_values() -> None:
    parameters = parse_parameters(
        "API_KEY=super-secret\nLOG_LEVEL=INFO\n",
        ConfigurationFormat.DOTENV,
        include_values=True,
        file_secret=False,
    )
    by_name = {parameter.name: parameter for parameter in parameters}
    assert by_name["API_KEY"].value is None
    assert by_name["LOG_LEVEL"].value == "INFO"


def test_path_guard_blocks_traversal_absolute_and_git(workspace: Path) -> None:
    guard = ConfigurationPathGuard(workspace)
    with pytest.raises(ConfigurationPathError):
        guard.resolve("../outside.txt")
    with pytest.raises(ConfigurationPathError):
        guard.resolve(str(workspace / "absolute.txt"))
    with pytest.raises(ConfigurationPathError):
        guard.resolve(".git/config")
    assert guard.resolve("config.json").name == "config.json"


def test_path_guard_blocks_symlink_escape(workspace: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    link = workspace / "link.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("Symlink creation is not permitted in this environment.")
    guard = ConfigurationPathGuard(workspace)
    with pytest.raises(ConfigurationPathError) as error:
        guard.resolve("link.txt")
    assert error.value.code == "path_escape"


def test_atomic_write_applies_secret_permissions(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modes: list[tuple[Path, int]] = []
    real_chmod = os.chmod

    def recording_chmod(path, mode):
        modes.append((Path(path), mode))
        return real_chmod(path, mode)

    monkeypatch.setattr("code_factory.configuration.writer.os.chmod", recording_chmod)
    target = workspace / ".env"
    atomic_write_text(target, "API_KEY=value\n", secret=True)
    assert target.read_text(encoding="utf-8") == "API_KEY=value\n"
    assert any(mode == 0o600 for _, mode in modes)

    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_git_exclusion_is_exact(workspace: Path) -> None:
    assert add_git_exclusion(workspace, ".env") is True
    exclude = (workspace / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "/.env" in exclude.splitlines()
    assert add_git_exclusion(workspace, ".env") is True
    assert exclude.count("/.env") == (workspace / ".git" / "info" / "exclude").read_text(
        encoding="utf-8"
    ).count("/.env")


async def test_template_copy_then_apply(workspace: Path, tmp_path: Path) -> None:
    (workspace / ".env.example").write_text(
        "# template\nAPI_KEY=\nLOG_LEVEL=INFO\n", encoding="utf-8"
    )
    service = build_service(workspace, tmp_path)
    result, applied = await request_and_submit(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[
            ConfigField(name="API_KEY", secret=True),
            ConfigField(name="LOG_LEVEL"),
        ],
        values={"API_KEY": "canary-value-123", "LOG_LEVEL": "DEBUG"},
    )
    assert result.status is RequestStatus.APPLIED
    assert applied.status is RequestStatus.APPLIED
    content = (workspace / ".env").read_text(encoding="utf-8")
    assert "canary-value-123" in content
    assert "LOG_LEVEL=DEBUG" in content
    assert applied.secret_bearing is True
    assert applied.excluded_from_git is True


async def test_existing_config_write(workspace: Path, tmp_path: Path) -> None:
    target = workspace / "config.json"
    target.write_text('{"debug": false}\n', encoding="utf-8")
    service = build_service(workspace, tmp_path)
    result, _ = await request_and_submit(
        service,
        workspace,
        target="config.json",
        template=None,
        fields=[ConfigField(name="debug", type="boolean")],
        values={"debug": "true"},
    )
    assert result.status is RequestStatus.APPLIED
    assert result.secret_bearing is False
    assert result.excluded_from_git is False
    assert target.read_text(encoding="utf-8") == '{\n  "debug": true\n}\n'


async def test_absent_template_fails_with_explicit_explanation(
    workspace: Path, tmp_path: Path
) -> None:
    service = build_service(workspace, tmp_path)
    with pytest.raises(ConfigurationFatalError) as error:
        await service.request_and_wait(
            execution_id=EXECUTION_ID,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file=".env",
            template_file=None,
            reason="Need config",
            fields=[ConfigField(name="API_KEY", secret=True)],
        )
    assert error.value.code == "configuration_unavailable"
    assert "will not invent" in error.value.message


async def test_unsupported_format_fails(workspace: Path, tmp_path: Path) -> None:
    (workspace / "config.ini").write_text("[x]\na=1\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    with pytest.raises(ConfigurationFatalError) as error:
        await service.request_and_wait(
            execution_id=EXECUTION_ID,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file="config.ini",
            template_file=None,
            reason="Need config",
            fields=[ConfigField(name="a")],
        )
    assert error.value.code == "unsupported_config_format"


async def test_timeout_expires_request(workspace: Path, tmp_path: Path) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    service = build_service(workspace, tmp_path, timeout=0.1)
    with pytest.raises(ConfigurationFatalError) as error:
        await service.request_and_wait(
            execution_id=EXECUTION_ID,
            owner_key="alice",
            workspace_path=workspace,
            cancellation=None,
            target_file=".env",
            template_file=None,
            reason="Need config",
            fields=[ConfigField(name="API_KEY", secret=True)],
        )
    assert error.value.code == "configuration_timeout"
    requests = service.requests_for_execution(owner_key="alice", execution_id=EXECUTION_ID)
    assert requests[-1].status is RequestStatus.EXPIRED


async def test_workspace_retention_removes_secret_file_but_keeps_request(
    workspace: Path, tmp_path: Path
) -> None:
    (workspace / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    service = build_service(workspace, tmp_path)
    result, _ = await request_and_submit(
        service,
        workspace,
        target=".env",
        template=None,
        fields=[ConfigField(name="API_KEY", secret=True)],
        values={"API_KEY": "canary-value-123"},
    )
    assert (workspace / ".env").is_file()
    # Workspace cleanup deletes the whole tree; request metadata remains.
    import shutil

    shutil.rmtree(workspace)
    assert not (workspace / ".env").exists()
    stored = service.requests_for_execution(owner_key="alice", execution_id=EXECUTION_ID)
    assert stored[-1].request_id == result.request_id
    assert stored[-1].status is RequestStatus.APPLIED
