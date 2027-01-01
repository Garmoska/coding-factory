"""Coarse-grained repository tools with strict workspace confinement."""

from __future__ import annotations

import asyncio
import configparser
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from pathlib import Path
from typing import Any

from ..configuration.secrets import is_secret_file
from ..configuration.service import ConfigurationService
from ..configuration.tools import (
    InspectConfigurationTool,
    RequestConfigurationTool,
)
from ..execution.cancellation import terminate_process_tree
from .base import (
    TOOL_NAME_PATTERN,
    Tool,
    ToolCancelled,
    ToolContext,
    ToolExecutionError,
    ToolNotAllowedError,
    ToolResult,
    ToolSpec,
    ToolTimeoutError,
)
from .sandbox import CommandSandbox, prepare_command_sandbox

IGNORED_DIRECTORIES = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "dist",
        "build",
        "coverage",
    }
)

_MAX_TEXT_BYTES = 1_000_000
_MAX_COMMAND_OUTPUT_CHARS = 60_000
_MAX_WRITE_CHARS = 500_000
_MAX_SEARCH_FILE_BYTES = 512_000

# Test-authoring roles may only create or modify files that are unambiguously
# test code. The heuristic is deliberately conservative and technology-neutral:
# a conventional test directory or a conventional test filename.
_TEST_DIRECTORY_NAMES = frozenset(
    {"test", "tests", "__tests__", "spec", "specs", "e2e", "integration_tests"}
)
_TEST_WRITE_AGENT_IDS = frozenset({"tester_agent", "e2e_tester_agent"})
_TEST_FILE_PATTERNS = (
    re.compile(r"^test_.+\.py$", re.IGNORECASE),
    re.compile(r"^.+_test\.py$", re.IGNORECASE),
    re.compile(r"^conftest\.py$", re.IGNORECASE),
    re.compile(r"^.+\.(test|spec)\.[A-Za-z0-9]+$", re.IGNORECASE),
    re.compile(r"^.+Tests?\.(java|kt|cs)$", re.IGNORECASE),
    re.compile(r"^.+_test\.go$", re.IGNORECASE),
)


def is_test_path(relative: str) -> bool:
    """Return whether a workspace-relative path is unambiguously test code."""
    normalized = posixpath.normpath(str(relative).replace("\\", "/"))
    if normalized in {"", "."} or normalized.startswith("../") or normalized == "..":
        return False
    if posixpath.isabs(normalized):
        return False
    parts = tuple(part for part in normalized.split("/") if part)
    if not parts:
        return False
    if any(part.casefold() in _TEST_DIRECTORY_NAMES for part in parts[:-1]):
        return True
    return any(pattern.fullmatch(parts[-1]) for pattern in _TEST_FILE_PATTERNS)


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


class _WorkspaceGuard:
    def __init__(self, context: ToolContext) -> None:
        self._base = context.workspace_path.expanduser().resolve()
        if not self._base.is_dir():
            raise ToolExecutionError("The Execution workspace does not exist.")

    def resolve(self, relative: str) -> Path:
        if not isinstance(relative, str):
            raise ToolExecutionError("The path must be a string.")
        if "\x00" in relative:
            raise ToolExecutionError("The path is invalid.")
        candidate = Path(relative)
        if candidate.is_absolute():
            raise ToolExecutionError("Absolute paths are not allowed.")
        resolved = (self._base / candidate).resolve()
        try:
            relative_parts = resolved.relative_to(self._base).parts
        except ValueError as exc:
            raise ToolExecutionError("The path escapes the Execution workspace.") from exc
        if any(part == ".git" for part in relative_parts):
            raise ToolExecutionError("The .git directory is not available to agents.")
        if is_secret_file(resolved.name):
            raise ToolExecutionError("Secret-bearing files are not available to agents.")
        return resolved

    def files(self) -> list[Path]:
        results: list[Path] = []
        for candidate in self._base.rglob("*"):
            try:
                relative = candidate.relative_to(self._base)
            except ValueError:
                continue
            if any(part in IGNORED_DIRECTORIES for part in relative.parts):
                continue
            if candidate.is_symlink():
                continue
            if candidate.is_file() and not is_secret_file(candidate.name):
                results.append(candidate)
        results.sort()
        return results


def _read_text(path: Path, max_bytes: int) -> tuple[str, bool]:
    try:
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError as exc:
        raise ToolExecutionError("The file could not be read.") from exc
    truncated = len(data) > max_bytes
    data = data[:max_bytes]
    if b"\x00" in data:
        raise ToolExecutionError("The file does not appear to be UTF-8 text.")
    try:
        return data.decode("utf-8"), truncated
    except UnicodeDecodeError as exc:
        raise ToolExecutionError("The file does not appear to be UTF-8 text.") from exc


class ListFilesTool:
    spec = ToolSpec(
        name="list_files",
        description=(
            "List repository files beneath the Workspace. Returns relative paths. "
            "Secret-bearing files and ignored build/VCS directories are excluded."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "maxLength": 500, "default": "."},
                "max_entries": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1000,
                    "default": 200,
                },
            },
            "additionalProperties": False,
        },
    )

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return await asyncio.to_thread(self._execute, arguments, context)

    def _execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        guard = _WorkspaceGuard(context)
        base = guard.resolve(arguments.get("path", "."))
        if base != guard._base and not base.is_dir():
            raise ToolExecutionError("The requested path is not a directory.")
        limit = int(arguments.get("max_entries", 200))
        entries: list[str] = []
        truncated = False
        candidates = guard.files() if base == guard._base else sorted(base.rglob("*"))
        for candidate in candidates:
            if candidate.is_dir():
                continue
            if base != guard._base:
                try:
                    relative = candidate.relative_to(guard._base)
                except ValueError:
                    continue
                if candidate.is_file() and is_secret_file(candidate.name):
                    continue
                if any(part in IGNORED_DIRECTORIES for part in relative.parts):
                    continue
                if not candidate.is_relative_to(base):
                    continue
            entries.append(candidate.relative_to(guard._base).as_posix())
            if len(entries) >= limit:
                truncated = True
                break
        return ToolResult(content=_json({"entries": entries, "truncated": truncated}))


class ReadFileTool:
    spec = ToolSpec(
        name="read_file",
        description=(
            "Read a UTF-8 repository file inside the Workspace. Secret-bearing files "
            "and the .git directory are denied. Output may be truncated."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1, "maxLength": 500},
                "max_bytes": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": _MAX_TEXT_BYTES,
                    "default": 100_000,
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    )

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return await asyncio.to_thread(self._execute, arguments, context)

    def _execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        guard = _WorkspaceGuard(context)
        path = guard.resolve(arguments["path"])
        if not path.is_file():
            raise ToolExecutionError("The requested file does not exist.")
        text, truncated = _read_text(path, int(arguments.get("max_bytes", 100_000)))
        if truncated:
            text += "\n... [file truncated]"
        return ToolResult(content=text, metadata={"path": arguments["path"]})


class SearchTextTool:
    spec = ToolSpec(
        name="search_text",
        description=(
            "Search repository text files for a literal substring. Returns matching "
            "relative paths, line numbers, and truncated lines."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 200},
                "path": {"type": "string", "maxLength": 500, "default": "."},
                "case_sensitive": {"type": "boolean", "default": False},
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    )

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return await asyncio.to_thread(self._execute, arguments, context)

    def _execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        guard = _WorkspaceGuard(context)
        base = guard.resolve(arguments.get("path", "."))
        query = arguments["query"]
        needle = query if arguments.get("case_sensitive", False) else query.lower()
        limit = int(arguments.get("max_results", 50))
        matches: list[dict[str, Any]] = []
        for path in guard.files():
            if not path.is_relative_to(base):
                continue
            try:
                if path.stat().st_size > _MAX_SEARCH_FILE_BYTES:
                    continue
                text, _ = _read_text(path, _MAX_SEARCH_FILE_BYTES)
            except ToolExecutionError:
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                haystack = line if arguments.get("case_sensitive", False) else line.lower()
                if needle in haystack:
                    matches.append(
                        {
                            "path": path.relative_to(guard._base).as_posix(),
                            "line": number,
                            "text": line.strip()[:300],
                        }
                    )
                    if len(matches) >= limit:
                        return ToolResult(content=_json({"matches": matches, "truncated": True}))
        return ToolResult(content=_json({"matches": matches, "truncated": False}))


class WriteFileTool:
    spec = ToolSpec(
        name="write_file",
        description=(
            "Create or replace a UTF-8 file inside the Workspace. Secret-bearing "
            "paths and the .git directory are denied."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1, "maxLength": 500},
                "content": {"type": "string", "maxLength": _MAX_WRITE_CHARS},
                "create_parents": {"type": "boolean", "default": True},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    )

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return await asyncio.to_thread(self._execute, arguments, context)

    def _execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        guard = _WorkspaceGuard(context)
        path = guard.resolve(arguments["path"])
        content = arguments["content"]
        if len(content) > _MAX_WRITE_CHARS:
            raise ToolExecutionError("The file content exceeds the allowed size.")
        if arguments.get("create_parents", True):
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.parent.is_dir():
            raise ToolExecutionError("The parent directory does not exist.")
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, path)
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise
        return ToolResult(
            content=_json(
                {
                    "path": path.relative_to(guard._base).as_posix(),
                    "bytes_written": len(content.encode("utf-8")),
                }
            )
        )


class WriteTestFileTool(WriteFileTool):
    """Write only test code; production application files are denied."""

    spec = ToolSpec(
        name="write_test_file",
        description=(
            "Create or replace a UTF-8 test file inside the Workspace. Only paths "
            "that are unambiguously test code (conventional test directories or "
            "test filenames) are allowed. Production application files, "
            "configuration, documentation, and secret-bearing paths are denied."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1, "maxLength": 500},
                "content": {"type": "string", "maxLength": _MAX_WRITE_CHARS},
                "create_parents": {"type": "boolean", "default": True},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    )

    def _execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        guard = _WorkspaceGuard(context)
        resolved = guard.resolve(arguments["path"])
        resolved_relative = resolved.relative_to(guard._base).as_posix()
        if not is_test_path(resolved_relative):
            raise ToolExecutionError(
                "Test agents may only create or modify test files; "
                "production application code is not writable."
            )
        return super()._execute(arguments, context)


class DeleteFileTool:
    spec = ToolSpec(
        name="delete_file",
        description=(
            "Delete one file inside the Workspace. Test-authoring roles may delete "
            "only conventional test files; secret-bearing paths and the .git "
            "directory are denied. Use this instead of leaving empty placeholders."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "minLength": 1, "maxLength": 500},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    )

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return await asyncio.to_thread(self._execute, arguments, context)

    def _execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        guard = _WorkspaceGuard(context)
        path = guard.resolve(arguments["path"])
        relative = path.relative_to(guard._base).as_posix()
        if context.agent_id.casefold() in _TEST_WRITE_AGENT_IDS and not is_test_path(relative):
            raise ToolExecutionError(
                "Test agents may only delete test files; "
                "production application files cannot be deleted."
            )
        if not path.exists():
            raise ToolExecutionError("The requested file does not exist.")
        if path.is_dir():
            raise ToolExecutionError("Directories cannot be deleted; specify a file.")
        if not path.is_file():
            raise ToolExecutionError("The requested path is not a file.")
        try:
            path.unlink()
        except OSError as exc:
            raise ToolExecutionError("The file could not be deleted.") from exc
        return ToolResult(content=_json({"path": relative, "deleted": True}))


_PYTEST_CONFIG_NAMES = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
)
_PYTEST_DEDICATED_CONFIG_NAMES = frozenset(
    {"pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini"}
)


def _pytest_arguments(command: str, args: list[str]) -> list[str] | None:
    """Return the pytest arguments when argv runs pytest, otherwise None."""
    name = Path(command).stem.casefold()
    if name == "pytest":
        return list(args)
    if name.startswith("python") and len(args) >= 2 and args[:2] == ["-m", "pytest"]:
        return list(args[2:])
    return None


def _has_pytest_config_option(pytest_args: list[str]) -> bool:
    return any(
        arg in {"-c", "--config-file"}
        or arg.startswith("--config-file=")
        or (arg.startswith("-c") and not arg.startswith("--"))
        for arg in pytest_args
    )


def _pytest_config_is_effective(path: Path) -> bool:
    """Whether pytest would stop at this config file during discovery."""
    if path.name.casefold() in _PYTEST_DEDICATED_CONFIG_NAMES:
        return True
    try:
        if path.name.casefold() == "pyproject.toml":
            document = tomllib.loads(path.read_text(encoding="utf-8"))
            tool = document.get("tool")
            table = tool.get("pytest") if isinstance(tool, dict) else None
            if not isinstance(table, dict):
                return False
            return "ini_options" in table or any(key != "ini_options" for key in table)
        parser = configparser.RawConfigParser(strict=False)
        parser.read(path, encoding="utf-8")
        sections = {section.casefold() for section in parser.sections()}
        return "pytest" in sections or "tool:pytest" in sections
    except (OSError, ValueError, configparser.Error):
        # A workspace config pytest cannot parse is reported by pytest itself;
        # never shadow it with the injected empty config.
        return True


def _workspace_has_pytest_config(workspace: Path, pytest_args: list[str]) -> bool:
    """Whether pytest finds an effective config file inside the workspace.

    Mirrors pytest's discovery walk from each path argument up to the workspace
    root, so a repository's own configuration is never shadowed.
    """
    workspace = workspace.resolve()
    starts = [workspace]
    for arg in pytest_args:
        if not arg or arg.startswith("-"):
            continue
        candidate = (workspace / arg).resolve()
        try:
            candidate.relative_to(workspace)
        except ValueError:
            continue
        if candidate.is_dir():
            starts.append(candidate)
        elif candidate.is_file():
            starts.append(candidate.parent)
    for start in starts:
        current = start
        while True:
            for name in _PYTEST_CONFIG_NAMES:
                path = current / name
                if path.is_file() and _pytest_config_is_effective(path):
                    return True
            if current == workspace:
                break
            current = current.parent
    return False


def _sandbox_command_argv(
    executable: str, command: str, args: list[str], sandbox: CommandSandbox
) -> list[str]:
    """Build argv while keeping pytest config discovery inside the workspace.

    pytest walks from its path arguments up through every parent directory
    until it finds a config file. A workspace nested below the Code Factory
    checkout therefore reaches the backend's pyproject.toml, which the command
    sandbox denies (PermissionError during rootdir detection). When the
    workspace has no pytest configuration of its own, pass an empty config
    and the workspace as rootdir so discovery never leaves the workspace.
    """
    base = [executable, *args]
    pytest_args = _pytest_arguments(command, args)
    if pytest_args is None or _has_pytest_config_option(pytest_args):
        return base
    workspace = sandbox.workspace
    if _workspace_has_pytest_config(workspace, pytest_args):
        return base
    isolation = ["-c", str(sandbox.pytest_config_path)]
    if not any(arg == "--rootdir" or arg.startswith("--rootdir=") for arg in pytest_args):
        isolation += ["--rootdir", str(workspace)]
    if Path(command).stem.casefold() == "pytest":
        return [executable, *isolation, *args]
    return [executable, *args[:2], *isolation, *args[2:]]


class RunCommandTool:
    """Run an allowlisted argv prefix without a shell.

    The allowlist is empty by default. Prefix matching is exact and
    order-sensitive; arbitrary extra arguments are permitted only after an
    explicitly configured prefix.
    """

    def __init__(
        self,
        *,
        allowed_prefixes: tuple[tuple[str, ...], ...] = (),
        timeout_seconds: float = 30.0,
    ) -> None:
        self._allowed_prefixes = allowed_prefixes
        self._timeout = timeout_seconds
        self.spec = ToolSpec(
            name="run_command",
            description=(
                "Run a previously approved test, lint, or build command inside the "
                "Workspace. No shell is used. Returns exit code, stdout, and stderr."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "minLength": 1, "maxLength": 100},
                    "args": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 500},
                        "maxItems": 32,
                        "default": [],
                    },
                    "timeout_seconds": {
                        "type": "number",
                        "minimum": 1,
                        "maximum": 300,
                    },
                },
                "required": ["command"],
                "additionalProperties": False,
            },
            timeout_seconds=timeout_seconds + 5.0,
        )

    async def execute(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        command = arguments["command"]
        args = list(arguments.get("args", []))
        if not self._allowed_prefixes:
            raise ToolNotAllowedError("Command execution is disabled for this instance.")
        if not TOOL_NAME_PATTERN.fullmatch(command.replace("-", "_")):
            raise ToolExecutionError("The command name is invalid.")
        argv = (command, *args)
        if not any(
            len(prefix) <= len(argv) and argv[: len(prefix)] == prefix
            for prefix in self._allowed_prefixes
        ):
            raise ToolNotAllowedError("The command is not in the approved allowlist.")
        self._validate_sandbox_arguments(command, args)
        environment = _command_environment()
        # Resolve with the same PATH the child receives. The server may have
        # been launched through a Windows Store alias without its virtualenv on
        # PATH; the prepended venv keeps `pytest`/`python` resolvable.
        executable = shutil.which(command, path=environment.get("PATH") or None)
        if executable is None:
            raise ToolExecutionError("The command executable was not found.")
        if Path(executable).suffix.lower() in {".cmd", ".bat", ".ps1"}:
            raise ToolNotAllowedError("Script launchers are not supported by the command tool.")
        if Path(executable).name.casefold() in {"git", "git.exe"}:
            raise ToolNotAllowedError(
                "Git CLI is a Runtime System Operation, not an agent command."
            )
        requested = arguments.get("timeout_seconds")
        effective_timeout = min(
            float(requested) if requested is not None else self._timeout,
            self._timeout,
        )
        if context.is_cancelled:
            raise ToolCancelled("The Execution was cancelled.")

        # Windows' uvicorn selects a SelectorEventLoop unless the server runs
        # with --reload or multiple workers, and that loop cannot create
        # subprocess transports (asyncio.create_subprocess_exec raises
        # NotImplementedError). Run the child in a worker thread instead so
        # command execution is independent of the serving event loop.
        return await asyncio.to_thread(
            self._execute,
            command,
            executable,
            args,
            environment,
            context,
            effective_timeout,
        )

    @staticmethod
    def _validate_sandbox_arguments(command: str, args: list[str]) -> None:
        name = Path(command).name.casefold()
        if name in {"git", "git.exe", "git.cmd", "git.bat", "git.ps1"}:
            raise ToolNotAllowedError(
                "Git CLI is a Runtime System Operation, not an agent command."
            )
        for argument in args:
            if argument in {"-S", "-I", "-E"}:
                raise ToolNotAllowedError(
                    "Interpreter flags that disable the command sandbox are not allowed."
                )
            if (
                name.startswith("python")
                and argument.startswith("-")
                and not argument.startswith("--")
            ):
                if set(argument[1:]) & {"S", "I", "E"}:
                    raise ToolNotAllowedError(
                        "Interpreter flags that disable the command sandbox are not allowed."
                    )

    def _execute(
        self,
        command: str,
        executable: str,
        args: list[str],
        environment: dict[str, str],
        context: ToolContext,
        timeout_seconds: float,
    ) -> ToolResult:
        sandbox = prepare_command_sandbox(
            workspace_path=context.workspace_path,
            agent_id=context.agent_id,
            environment=environment,
        )
        try:
            return self._execute_in_sandbox(
                command,
                executable,
                args,
                sandbox,
                context,
                timeout_seconds,
            )
        finally:
            sandbox.cleanup()

    def _execute_in_sandbox(
        self,
        command: str,
        executable: str,
        args: list[str],
        sandbox: CommandSandbox,
        context: ToolContext,
        timeout_seconds: float,
    ) -> ToolResult:
        creation_flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if sys.platform == "win32" else 0
        )
        try:
            process = subprocess.Popen(
                _sandbox_command_argv(executable, command, args, sandbox),
                cwd=str(sandbox.workspace),
                env=sandbox.environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=creation_flags,
                start_new_session=sys.platform != "win32",
            )
        except OSError as exc:
            raise ToolExecutionError(
                f"The command executable could not be started ({type(exc).__name__})."
            ) from exc

        assert process.stdout is not None
        assert process.stderr is not None
        stdout_capture: list[tuple[bytes, bool]] = []
        stderr_capture: list[tuple[bytes, bool]] = []
        readers = (
            threading.Thread(
                target=_read_bounded,
                args=(process.stdout, _MAX_COMMAND_OUTPUT_CHARS, stdout_capture),
                daemon=True,
            ),
            threading.Thread(
                target=_read_bounded,
                args=(process.stderr, _MAX_COMMAND_OUTPUT_CHARS, stderr_capture),
                daemon=True,
            ),
        )
        for reader in readers:
            reader.start()
        if context.cancellation is not None:
            context.cancellation.register_process(process)

        deadline = time.monotonic() + timeout_seconds
        try:
            while True:
                if context.is_cancelled:
                    raise ToolCancelled("The Execution was cancelled.")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ToolTimeoutError("The command timed out.")
                try:
                    process.wait(timeout=min(0.25, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            for reader in readers:
                reader.join(timeout=5.0)
            if any(reader.is_alive() for reader in readers):
                _terminate(process)
                for reader in readers:
                    reader.join(timeout=1.0)
            if any(reader.is_alive() for reader in readers):
                raise ToolExecutionError("The command output could not be drained safely.")
            if context.is_cancelled:
                raise ToolCancelled("The Execution was cancelled.")
        except BaseException:
            _terminate(process)
            raise
        finally:
            if context.cancellation is not None:
                context.cancellation.unregister_process(process)
            for stream in (process.stdout, process.stderr):
                stream.close()
            for reader in readers:
                reader.join(timeout=1.0)

        stdout, stdout_overflow = stdout_capture[0]
        stderr, stderr_overflow = stderr_capture[0]
        stdout_text, stdout_truncated = _bound_command_output(stdout, stdout_overflow)
        stderr_text, stderr_truncated = _bound_command_output(stderr, stderr_overflow)
        return ToolResult(
            content=_json(
                {
                    "command": command,
                    "exit_code": process.returncode,
                    "stdout": stdout_text,
                    "stderr": stderr_text,
                    "truncated": stdout_truncated or stderr_truncated,
                }
            ),
            is_error=process.returncode != 0,
        )


def _command_environment() -> dict[str, str]:
    allowlist = {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "SystemRoot",
        "COMSPEC",
        "TEMP",
        "TMP",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "LANG",
        "LC_ALL",
    }
    env = {key: value for key, value in os.environ.items() if key in allowlist}
    env["PYTHONIOENCODING"] = "utf-8"
    # The server may be started through a launcher without its virtualenv on
    # PATH. Agents still need the project's test runner (pytest) and tools.
    backend_root = Path(__file__).resolve().parents[3]
    candidates = [
        path
        for path in (backend_root / ".venv" / "Scripts", backend_root / ".venv" / "bin")
        if path.is_dir()
    ]
    if candidates:
        prepend = os.pathsep.join(str(path) for path in candidates)
        current = env.get("PATH", "")
        env["PATH"] = f"{prepend}{os.pathsep}{current}" if current else prepend
    return env


def _read_bounded(stream, max_bytes: int, result: list[tuple[bytes, bool]]) -> None:
    retained = bytearray()
    truncated = False
    try:
        while chunk := stream.read(8192):
            available = max_bytes - len(retained)
            if available > 0:
                retained.extend(chunk[:available])
            if len(chunk) > available:
                truncated = True
    except OSError:
        truncated = True
    finally:
        result.append((bytes(retained), truncated))


def _bound_command_output(data: bytes, truncated: bool = False) -> tuple[str, bool]:
    text = data.decode("utf-8", errors="replace")
    if len(text) > _MAX_COMMAND_OUTPUT_CHARS:
        text = text[:_MAX_COMMAND_OUTPUT_CHARS]
        truncated = True
    if truncated:
        return text + "... [truncated]", True
    return text, False


def _terminate(process: subprocess.Popen[bytes]) -> None:
    """Terminate the child process tree and reap its leader with bounded waits."""
    terminate_process_tree(process, timeout_seconds=2.0)


def default_agent_tools(
    *,
    allowed_command_prefixes: tuple[tuple[str, ...], ...] = (),
    command_timeout_seconds: float = 30.0,
    configuration_service: ConfigurationService | None = None,
) -> list[Tool]:
    """Return the reference agent tool set.

    ``configuration_service`` is injected in production. When it is ``None`` the
    configuration request tool is registered but reports that requests are not
    enabled, which keeps agent definitions and tests consistent.
    """
    return [
        ListFilesTool(),
        ReadFileTool(),
        SearchTextTool(),
        WriteFileTool(),
        WriteTestFileTool(),
        DeleteFileTool(),
        RunCommandTool(
            allowed_prefixes=allowed_command_prefixes,
            timeout_seconds=command_timeout_seconds,
        ),
        InspectConfigurationTool(),
        RequestConfigurationTool(configuration_service),
    ]
