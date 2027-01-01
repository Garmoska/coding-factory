"""Built-in tool tests: path confinement, secret denial, search, and commands."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

from code_factory.execution.cancellation import CancellationController
from code_factory.tools.base import (
    ToolCancelled,
    ToolContext,
    ToolExecutionError,
    ToolNotAllowedError,
    ToolTimeoutError,
)
from code_factory.tools.builtin import (
    DeleteFileTool,
    ListFilesTool,
    ReadFileTool,
    RunCommandTool,
    SearchTextTool,
    WriteFileTool,
    WriteTestFileTool,
    default_agent_tools,
    is_test_path,
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "workspaces" / "alice" / str(uuid.uuid4()) / "repo"
    path.mkdir(parents=True)
    (path / "src").mkdir()
    (path / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (path / ".env").write_text("SECRET=leaked\n", encoding="utf-8")
    (path / ".env.example").write_text("SECRET=placeholder\n", encoding="utf-8")
    (path / "notes.txt").write_text("Alpha\nbeta\nALPHA\n", encoding="utf-8")
    (path / ".git").mkdir()
    (path / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (path / "node_modules").mkdir()
    (path / "node_modules" / "pkg.js").write_text("hidden", encoding="utf-8")
    return path


def context(repo: Path, **overrides: Any) -> ToolContext:
    values: dict[str, Any] = {
        "execution_id": str(uuid.uuid4()),
        "owner_key": "alice",
        "workspace_path": repo,
        "agent_id": "developer",
    }
    values.update(overrides)
    return ToolContext(**values)


async def test_list_files_excludes_vcs_build_and_secret_paths(repo: Path) -> None:
    result = await ListFilesTool().execute({"max_entries": 100}, context(repo))

    assert "src/app.py" in result.content
    assert "notes.txt" in result.content
    assert ".git/config" not in result.content
    assert "node_modules" not in result.content
    assert '".env"' not in result.content
    assert ".env.example" in result.content


async def test_read_file_confines_paths_and_denies_secrets(repo: Path) -> None:
    tool = ReadFileTool()
    result = await tool.execute({"path": "src/app.py"}, context(repo))
    assert "print('hello')" in result.content

    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": ".env"}, context(repo))
    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": ".git/config"}, context(repo))
    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": "../outside.txt"}, context(repo))
    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": "src/missing.py"}, context(repo))

    example = await tool.execute({"path": ".env.example"}, context(repo))
    assert "placeholder" in example.content


async def test_write_file_confines_paths_and_denies_secrets(repo: Path) -> None:
    tool = WriteFileTool()
    result = await tool.execute(
        {"path": "src/new.py", "content": "value = 1\n"},
        context(repo),
    )
    assert "bytes_written" in result.content
    assert (repo / "src" / "new.py").read_text(encoding="utf-8") == "value = 1\n"

    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": ".env", "content": "x"}, context(repo))
    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": "../escape.txt", "content": "x"}, context(repo))


async def test_search_text_is_literal_and_scoped(repo: Path) -> None:
    tool = SearchTextTool()
    insensitive = await tool.execute({"query": "alpha"}, context(repo))
    assert insensitive.content.count("notes.txt") == 2
    assert "app.py" not in insensitive.content
    assert "leaked" not in insensitive.content

    sensitive = await tool.execute({"query": "Alpha", "case_sensitive": True}, context(repo))
    assert sensitive.content.count('"line"') == 1


async def test_search_text_skips_file_symlinks(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("external-canary\n", encoding="utf-8")
    link = repo / "linked.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("File symlinks are unavailable on this platform.")

    result = await SearchTextTool().execute(
        {"query": "external-canary"},
        context(repo),
    )

    assert "external-canary" not in result.content
    assert "linked.txt" not in result.content


async def test_command_requires_allowlist_and_uses_no_shell(repo: Path) -> None:
    disabled = RunCommandTool(allowed_prefixes=())
    with pytest.raises(ToolNotAllowedError):
        await disabled.execute({"command": sys.executable}, context(repo))

    tool = RunCommandTool(allowed_prefixes=(("python",),))
    result = await tool.execute(
        {"command": "python", "args": ["-c", "print('command-ok')"]},
        context(repo),
    )
    assert '"exit_code": 0' in result.content
    assert "command-ok" in result.content
    assert result.is_error is False

    with pytest.raises(ToolNotAllowedError):
        await tool.execute({"command": "pip", "args": ["--version"]}, context(repo))


async def test_command_resolves_through_the_backend_virtualenv(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A server started through a launcher may not have its virtualenv on PATH.
    monkeypatch.setenv("PATH", str(Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32"))
    tool = RunCommandTool(allowed_prefixes=(("python",),))

    result = await tool.execute(
        {"command": "python", "args": ["-c", "print('venv-resolution-ok')"]},
        context(repo),
    )

    assert "venv-resolution-ok" in result.content


def test_command_runs_on_an_event_loop_without_subprocess_support(repo: Path) -> None:
    # uvicorn on Windows serves on a SelectorEventLoop unless --reload or
    # multiple workers are used, and that loop cannot create asyncio
    # subprocess transports. Command execution must not depend on it.
    tool = RunCommandTool(allowed_prefixes=(("python",),))
    loop = asyncio.SelectorEventLoop()
    try:
        result = loop.run_until_complete(
            tool.execute(
                {"command": "python", "args": ["-c", "print('selector-loop-ok')"]},
                context(repo),
            )
        )
    finally:
        loop.close()

    assert '"exit_code": 0' in result.content
    assert "selector-loop-ok" in result.content


async def test_command_environment_excludes_application_secrets(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODE_FACTORY_LLM_API_KEY", "must-not-leak")
    tool = RunCommandTool(allowed_prefixes=(("python",),))
    result = await tool.execute(
        {
            "command": "python",
            "args": [
                "-c",
                "import os; print(os.environ.get('CODE_FACTORY_LLM_API_KEY', 'absent'))",
            ],
        },
        context(repo),
    )
    assert "must-not-leak" not in result.content
    assert "absent" in result.content


async def test_command_timeout_and_cancellation(repo: Path) -> None:
    tool = RunCommandTool(allowed_prefixes=(("python",),), timeout_seconds=0.2)
    with pytest.raises(ToolTimeoutError):
        await tool.execute(
            {"command": "python", "args": ["-c", "import time; time.sleep(5)"]},
            context(repo),
        )

    controller = CancellationController()
    loop = asyncio.get_running_loop()
    loop.call_later(0.2, controller.request_cancel)
    with pytest.raises(ToolCancelled):
        await RunCommandTool(allowed_prefixes=(("python",),), timeout_seconds=10).execute(
            {"command": "python", "args": ["-c", "import time; time.sleep(5)"]},
            context(repo, cancellation=controller),
        )


async def test_command_output_is_bounded_while_streaming(repo: Path) -> None:
    result = await RunCommandTool(allowed_prefixes=(("python",),)).execute(
        {
            "command": "python",
            "args": [
                "-c",
                "import sys; sys.stdout.write('x' * 1000000); sys.stderr.write('y' * 1000000)",
            ],
        },
        context(repo),
    )

    import json

    payload = json.loads(result.content)
    assert payload["truncated"] is True
    assert len(payload["stdout"]) < 61_000
    assert len(payload["stderr"]) < 61_000


@pytest.mark.skipif(os.name != "posix", reason="Process group behavior is POSIX-specific.")
async def test_cancellation_terminates_command_descendants(repo: Path, tmp_path: Path) -> None:
    import time

    pid_file = repo / "child.pid"
    code = (
        "import pathlib, subprocess, sys, time; "
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid)); "
        "time.sleep(30)"
    )
    controller = CancellationController()
    loop = asyncio.get_running_loop()
    loop.call_later(0.3, controller.request_cancel)

    with pytest.raises(ToolCancelled):
        await RunCommandTool(allowed_prefixes=(("python",),), timeout_seconds=10).execute(
            {"command": "python", "args": ["-c", code]},
            context(repo, cancellation=controller),
        )

    child_pid = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        pytest.fail("The command descendant survived cancellation.")


async def test_write_test_file_allows_only_test_code(repo: Path) -> None:
    tool = WriteTestFileTool()

    for relative in (
        "tests/test_app.py",
        "src/__tests__/App.test.ts",
        "spec/models/user_spec.rb",
        "test_api.py",
        "src/app_test.py",
    ):
        assert is_test_path(relative), relative
        result = await tool.execute(
            {"path": relative, "content": "test code\n"},
            context(repo),
        )
        assert "bytes_written" in result.content
        assert (repo / relative).is_file()

    for relative in (
        "src/app.py",
        "README.md",
        "pyproject.toml",
        "CODE_FACTORY.md",
        "tests/../src/escape.py",
    ):
        assert not is_test_path(relative), relative
        with pytest.raises(ToolExecutionError):
            await tool.execute(
                {"path": relative, "content": "not test code\n"},
                context(repo),
            )


async def test_delete_file_respects_workspace_and_test_role_boundaries(repo: Path) -> None:
    tool = DeleteFileTool()
    target = repo / "tests" / "test_temp.py"
    target.parent.mkdir()
    target.write_text("test code\n", encoding="utf-8")
    result = await tool.execute(
        {"path": "tests/test_temp.py"}, context(repo, agent_id="TESTER_AGENT")
    )
    assert '"deleted": true' in result.content
    assert not target.exists()

    (repo / "src" / "temp.py").write_text("value = 1\n", encoding="utf-8")
    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": "src/temp.py"}, context(repo, agent_id="TESTER_AGENT"))
    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": "src/temp.py"}, context(repo, agent_id="E2E_TESTER_AGENT"))
    assert (repo / "src" / "temp.py").is_file()

    developer = await tool.execute({"path": "src/temp.py"}, context(repo))
    assert '"deleted": true' in developer.content
    assert not (repo / "src" / "temp.py").exists()

    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": "src/temp.py"}, context(repo))
    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": ".env"}, context(repo))
    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": ".git/config"}, context(repo))
    with pytest.raises(ToolExecutionError):
        await tool.execute({"path": "../outside.txt"}, context(repo))


async def test_test_roles_cannot_modify_production_files_or_read_backend_data(
    repo: Path, tmp_path: Path
) -> None:
    storage = tmp_path / "storage"
    storage.mkdir()
    canary = "backend-storage-canary-xyz"
    (storage / "tokens.json").write_text(canary, encoding="utf-8")
    tool = RunCommandTool(allowed_prefixes=(("python",),))

    mutate = await tool.execute(
        {
            "command": "python",
            "args": [
                "-c",
                "from pathlib import Path; Path('src/app.py').write_text('tampered')",
            ],
        },
        context(repo, agent_id="TESTER_AGENT"),
    )
    assert mutate.is_error is True
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "print('hello')\n"

    read_target = str(storage / "tokens.json")
    read = await tool.execute(
        {
            "command": "python",
            "args": [
                "-c",
                f"from pathlib import Path; print(Path({read_target!r}).read_text())",
            ],
        },
        context(repo, agent_id="E2E_TESTER_AGENT"),
    )
    assert read.is_error is True
    assert canary not in read.content


async def test_git_invocation_and_sandbox_bypass_flags_are_rejected(repo: Path) -> None:
    tool = RunCommandTool(allowed_prefixes=(("git",), ("python",)))
    with pytest.raises(ToolNotAllowedError):
        await tool.execute({"command": "git", "args": ["status"]}, context(repo))
    with pytest.raises(ToolNotAllowedError):
        await tool.execute(
            {"command": "python", "args": ["-S", "-c", "print('bypass')"]},
            context(repo, agent_id="TESTER_AGENT"),
        )


def _nested_workspace(tmp_path: Path, *, host_pytest_config: bool) -> Path:
    """A workspace nested below a host directory, mirroring var/workspaces/<id>/repo."""
    host = tmp_path / "host"
    workspace = host / "var" / "workspaces" / "alice" / str(uuid.uuid4()) / "repo"
    (workspace / "tests").mkdir(parents=True)
    (workspace / "tests" / "test_ok.py").write_text(
        "def test_ok() -> None:\n    assert True\n", encoding="utf-8"
    )
    if host_pytest_config:
        (host / "pyproject.toml").write_text(
            '[tool.pytest.ini_options]\ntestpaths = ["missing"]\n', encoding="utf-8"
        )
    return workspace


async def test_pytest_rootdir_discovery_stays_inside_the_workspace(tmp_path: Path) -> None:
    workspace = _nested_workspace(tmp_path, host_pytest_config=True)
    tool = RunCommandTool(allowed_prefixes=(("pytest",), ("python",)))

    result = await tool.execute({"command": "pytest", "args": ["tests", "-q"]}, context(workspace))

    payload = json.loads(result.content)
    assert payload["exit_code"] == 0
    assert "1 passed" in payload["stdout"]
    assert "PermissionError" not in payload["stdout"]
    assert "PermissionError" not in payload["stderr"]


async def test_python_m_pytest_uses_the_same_workspace_config_isolation(tmp_path: Path) -> None:
    workspace = _nested_workspace(tmp_path, host_pytest_config=True)
    tool = RunCommandTool(allowed_prefixes=(("pytest",), ("python",)))

    result = await tool.execute(
        {"command": "python", "args": ["-m", "pytest", "tests", "-q"]},
        context(workspace),
    )

    payload = json.loads(result.content)
    assert payload["exit_code"] == 0
    assert "1 passed" in payload["stdout"]
    assert "PermissionError" not in payload["stdout"]


async def test_repository_pytest_config_is_not_shadowed(tmp_path: Path) -> None:
    workspace = _nested_workspace(tmp_path, host_pytest_config=True)
    (workspace / "tests" / "test_other.py").write_text(
        "def test_other() -> None:\n    assert True\n", encoding="utf-8"
    )
    (workspace / "pytest.ini").write_text("[pytest]\naddopts = -k test_ok\n", encoding="utf-8")
    tool = RunCommandTool(allowed_prefixes=(("pytest",),))

    result = await tool.execute({"command": "pytest", "args": ["tests"]}, context(workspace))

    payload = json.loads(result.content)
    assert payload["exit_code"] == 0
    # The repository's own pytest.ini selected only test_ok.
    assert "1 passed" in payload["stdout"]
    assert "1 deselected" in payload["stdout"]


def test_default_tool_set_has_coarse_agent_tools() -> None:
    names = {tool.spec.name for tool in default_agent_tools()}
    assert names == {
        "list_files",
        "read_file",
        "search_text",
        "write_file",
        "write_test_file",
        "delete_file",
        "run_command",
        "inspect_configuration",
        "request_configuration",
    }
