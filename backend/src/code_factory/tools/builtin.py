"""Coarse-grained repository tools with strict workspace confinement."""

from __future__ import annotations

import asyncio
import json
import os
import posixpath
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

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

_SECRET_FILE_NAMES = frozenset(
    {
        ".env",
        ".netrc",
        ".git-credentials",
        "credentials.json",
        "auth.json",
        "id_rsa",
        "id_ed25519",
    }
)
_SECRET_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")
_SAFE_ENV_EXAMPLE = frozenset({".env.example", ".env.sample", ".env.template"})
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
_TEST_FILE_PATTERNS = (
    re.compile(r"^test_.+\.py$", re.IGNORECASE),
    re.compile(r"^.+_test\.py$", re.IGNORECASE),
    re.compile(r"^conftest\.py$", re.IGNORECASE),
    re.compile(r"^.+\.(test|spec)\.[A-Za-z0-9]+$", re.IGNORECASE),
    re.compile(r"^.+Tests?\.(java|kt|cs)$", re.IGNORECASE),
    re.compile(r"^.+_test\.go$", re.IGNORECASE),
)


def is_secret_file(name: str) -> bool:
    lower = name.lower()
    if lower in _SAFE_ENV_EXAMPLE:
        return False
    if lower in _SECRET_FILE_NAMES:
        return True
    if lower.startswith(".env"):
        return True
    return lower.endswith(_SECRET_FILE_SUFFIXES)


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
        executable = shutil.which(command)
        if executable is None:
            raise ToolExecutionError("The command executable was not found.")
        if Path(executable).suffix.lower() in {".cmd", ".bat", ".ps1"}:
            raise ToolNotAllowedError("Script launchers are not supported by the command tool.")
        requested = arguments.get("timeout_seconds")
        effective_timeout = min(
            float(requested) if requested is not None else self._timeout,
            self._timeout,
        )
        if context.is_cancelled:
            raise ToolCancelled("The Execution was cancelled.")

        process = await asyncio.create_subprocess_exec(
            executable,
            *args,
            cwd=str(context.workspace_path),
            env=_command_environment(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        communicate = asyncio.create_task(process.communicate())
        try:
            stdout, stderr = await asyncio.wait_for(
                self._communicate(communicate, process, context),
                timeout=effective_timeout,
            )
        except TimeoutError as exc:
            await _kill(process, communicate)
            raise ToolTimeoutError("The command timed out.") from exc
        except ToolCancelled:
            await _kill(process, communicate)
            raise

        stdout_text, stdout_truncated = _bound_command_output(stdout)
        stderr_text, stderr_truncated = _bound_command_output(stderr)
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

    async def _communicate(
        self,
        communicate: asyncio.Task[tuple[bytes, bytes]],
        process: asyncio.subprocess.Process,
        context: ToolContext,
    ) -> tuple[bytes, bytes]:
        while not communicate.done():
            if context.is_cancelled:
                process.kill()
                communicate.cancel()
                raise ToolCancelled("The Execution was cancelled.")
            await asyncio.sleep(0.1)
        return communicate.result()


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
    return env


def _bound_command_output(data: bytes) -> tuple[str, bool]:
    text = data.decode("utf-8", errors="replace")
    if len(text) <= _MAX_COMMAND_OUTPUT_CHARS:
        return text, False
    return text[:_MAX_COMMAND_OUTPUT_CHARS] + "... [truncated]", True


async def _kill(
    process: asyncio.subprocess.Process,
    communicate: asyncio.Task[tuple[bytes, bytes]],
) -> None:
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    communicate.cancel()
    try:
        await asyncio.wait_for(process.wait(), timeout=5.0)
    except (TimeoutError, ProcessLookupError):
        pass


def default_agent_tools(
    *,
    allowed_command_prefixes: tuple[tuple[str, ...], ...] = (),
    command_timeout_seconds: float = 30.0,
) -> list[Tool]:
    """Return the Phase 4 reference agent tool set."""
    return [
        ListFilesTool(),
        ReadFileTool(),
        SearchTextTool(),
        WriteFileTool(),
        WriteTestFileTool(),
        RunCommandTool(
            allowed_prefixes=allowed_command_prefixes,
            timeout_seconds=command_timeout_seconds,
        ),
    ]
