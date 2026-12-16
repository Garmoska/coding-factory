"""Sitecustomize hook installed into sandboxed agent commands.

This file is copied to a temporary ``sitecustomize.py`` and loaded through
``PYTHONPATH`` for commands started by the Runtime. It restricts filesystem
reads/writes and blocks direct Git invocation for Python processes. It is
deliberately self-contained and never contains credentials.
"""

import json
import os
import re
import sys

_POLICY_ENV = "CODE_FACTORY_COMMAND_SANDBOX_POLICY"

_SECRET_FILE_NAMES = {
    ".env",
    ".netrc",
    ".git-credentials",
    "credentials.json",
    "auth.json",
    "id_rsa",
    "id_ed25519",
}
_SAFE_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
_SECRET_FILE_SUFFIXES = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".keystore",
    ".jks",
)
_TEST_DIRECTORY_NAMES = {
    "test",
    "tests",
    "__tests__",
    "spec",
    "specs",
    "e2e",
    "integration_tests",
}
_TEST_FILE_PATTERNS = (
    re.compile(r"^test_.+\.py$", re.IGNORECASE),
    re.compile(r"^.+_test\.py$", re.IGNORECASE),
    re.compile(r"^conftest\.py$", re.IGNORECASE),
    re.compile(r"^.+\.(test|spec)\.[A-Za-z0-9]+$", re.IGNORECASE),
    re.compile(r"^.+Tests?\.(java|kt|cs)$", re.IGNORECASE),
    re.compile(r"^.+_test\.go$", re.IGNORECASE),
)
_CACHE_PARTS = {
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".cache",
    "coverage",
}
_GIT_NAMES = {"git", "git.exe", "git.cmd", "git.bat", "git.ps1"}


def _resolve(path):
    if path is None:
        return None
    if isinstance(path, int):
        return None
    try:
        value = os.fspath(path)
    except TypeError:
        return None
    if isinstance(value, bytes):
        try:
            value = os.fsdecode(value)
        except Exception:
            return None
    if not value:
        return None
    lowered = value.lower()
    if lowered in {"nul", "/dev/null", "\\\\.\\nul"}:
        return None
    try:
        return os.path.realpath(os.path.abspath(value))
    except Exception:
        return None


def _within(path, root):
    if not path or not root:
        return False
    normalized_path = os.path.normcase(path)
    normalized_root = os.path.normcase(root).rstrip(os.sep)
    return normalized_path == normalized_root or normalized_path.startswith(
        normalized_root + os.sep
    )


def _is_secret_name(name):
    lowered = name.lower()
    if lowered in _SAFE_ENV_TEMPLATES:
        return False
    if lowered in _SECRET_FILE_NAMES or lowered.startswith(".env"):
        return True
    return lowered.endswith(_SECRET_FILE_SUFFIXES)


def _is_denied(resolved, denied_paths):
    parts = resolved.replace("\\", "/").split("/")
    if any(part.casefold() == ".git" for part in parts):
        return True
    if parts and _is_secret_name(parts[-1]):
        return True
    return any(_within(resolved, denied) for denied in denied_paths)


def _is_test_or_cache_path(relative):
    normalized = relative.replace("\\", "/")
    if not normalized or normalized in {".", ".."} or normalized.startswith("../"):
        return False
    parts = tuple(part for part in normalized.split("/") if part)
    if not parts:
        return False
    if any(part.casefold() in _CACHE_PARTS for part in parts):
        return True
    if parts[-1].casefold() == ".coverage":
        return True
    if any(part.casefold() in _TEST_DIRECTORY_NAMES for part in parts[:-1]):
        return True
    original_name = parts[-1]
    return any(pattern.fullmatch(original_name) for pattern in _TEST_FILE_PATTERNS)


def _git_token(token):
    try:
        text = os.fsdecode(token)
    except Exception:
        return False
    return os.path.basename(text).casefold() in _GIT_NAMES


def _install():
    raw = os.environ.get(_POLICY_ENV, "")
    if not raw:
        return
    try:
        policy = json.loads(raw)
    except Exception as exc:  # pragma: no cover - defensive
        raise RuntimeError("Invalid Code Factory command sandbox policy.") from exc
    if not isinstance(policy, dict):
        raise RuntimeError("Invalid Code Factory command sandbox policy.")
    mode = policy.get("mode")
    workspace = os.path.realpath(str(policy.get("workspace") or ""))
    temp_root = os.path.realpath(str(policy.get("temp_root") or ""))
    hook_root = os.path.realpath(str(policy.get("hook_root") or ""))
    denied_roots = tuple(
        os.path.realpath(str(item)) for item in policy.get("denied_roots") or () if item
    )
    if mode not in {"developer", "test_only"} or not workspace or not temp_root:
        raise RuntimeError("Incomplete Code Factory command sandbox policy.")

    runtime_roots = set()
    for value in (
        getattr(sys, "prefix", None),
        getattr(sys, "base_prefix", None),
        getattr(sys, "exec_prefix", None),
        getattr(sys, "base_exec_prefix", None),
        os.path.dirname(sys.executable),
        os.path.dirname(os.__file__),
    ):
        if value:
            runtime_roots.add(os.path.realpath(value))
    for entry in sys.path:
        if not entry:
            continue
        try:
            resolved_entry = os.path.realpath(entry)
        except Exception:
            continue
        if resolved_entry != workspace:
            runtime_roots.add(resolved_entry)
    for key in ("SystemRoot", "SYSTEMROOT"):
        value = os.environ.get(key)
        if value:
            runtime_roots.add(os.path.realpath(value))
    if os.name == "posix":
        for value in ("/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc", "/proc", "/dev"):
            if os.path.exists(value):
                runtime_roots.add(os.path.realpath(value))
    read_roots = tuple(runtime_roots | {workspace, temp_root})
    protected_roots = (hook_root,) if hook_root else ()

    def check_read(path):
        resolved = _resolve(path)
        if resolved is None:
            return
        if _is_denied(resolved, denied_roots) or any(
            _within(resolved, protected) for protected in protected_roots
        ):
            raise PermissionError("Code Factory sandbox denied access to this path.")
        if any(_within(resolved, root) for root in read_roots):
            return
        raise PermissionError("Code Factory sandbox denied a read outside the sandbox.")

    def check_write(path):
        resolved = _resolve(path)
        if resolved is None:
            return
        if _is_denied(resolved, denied_roots) or any(
            _within(resolved, protected) for protected in protected_roots
        ):
            raise PermissionError("Code Factory sandbox denied access to this path.")
        if _within(resolved, temp_root):
            return
        if mode == "developer":
            if _within(resolved, workspace):
                return
        elif _within(resolved, workspace):
            relative = os.path.relpath(resolved, workspace)
            if _is_test_or_cache_path(relative):
                return
        raise PermissionError("Code Factory sandbox denied a write outside the allowed role paths.")

    def check_executable(executable, args):
        candidates = []
        if executable:
            candidates.append(executable)
        if isinstance(args, (list, tuple)):
            candidates.extend(args[:2])
        elif isinstance(args, (str, bytes)):
            candidates.extend(str(args).split()[:2] if isinstance(args, str) else [])
        for candidate in candidates:
            if _git_token(candidate):
                raise PermissionError("Code Factory sandbox denied direct Git invocation.")
        if executable and not isinstance(executable, int):
            check_read(executable)

    busy = False

    def hook(event, args):
        nonlocal busy
        if busy:
            return
        busy = True
        try:
            if event == "open":
                path, mode, flags = (list(args) + [None, None, None])[:3]
                if isinstance(path, int):
                    return
                if mode is None and flags is None:
                    return
                writing = False
                if isinstance(mode, str) and any(letter in mode for letter in "wax+"):
                    writing = True
                if isinstance(flags, int) and flags & (
                    os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
                ):
                    writing = True
                if writing:
                    check_write(path)
                else:
                    check_read(path)
            elif event in {
                "os.remove",
                "os.rmdir",
                "os.mkdir",
                "os.truncate",
                "os.chmod",
                "os.chown",
                "os.utime",
            }:
                check_write(args[0])
            elif event in {"os.rename", "os.link", "os.symlink"}:
                check_write(args[0])
                check_write(args[1])
            elif event in {"shutil.copyfile", "shutil.copytree", "shutil.copy", "shutil.copy2"}:
                check_read(args[0])
                check_write(args[1])
            elif event == "shutil.move":
                check_write(args[0])
                check_write(args[1])
            elif event == "subprocess.Popen":
                executable = args[0] if len(args) > 0 else None
                process_args = args[1] if len(args) > 1 else None
                check_executable(executable, process_args)
            elif event in {"os.system", "os.posix_spawn", "os.spawn", "os.exec"}:
                check_executable(None, list(args))
        finally:
            busy = False

    sys.addaudithook(hook)


try:
    _install()
except Exception as exc:  # pragma: no cover - fail closed on broken policy
    sys.stderr.write(f"Code Factory command sandbox failed to start: {exc}\n")
    raise SystemExit(126) from exc
