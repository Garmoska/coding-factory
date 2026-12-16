"""Git CLI abstraction. Local Git operations are Runtime System Operations.

Credentials are injected through Git configuration environment variables, never
through command-line arguments, records, diagnostics, or logs.
"""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from ..execution.cancellation import CancellationController, terminate_process_tree
from ..execution.models import validate_repository_component, validate_source_branch

_URL_CREDENTIAL_PATTERN = re.compile(r"(https?://)[^/@\s]+@", re.IGNORECASE)
_AUTH_HEADER_PATTERN = re.compile(r"(authorization\s*:\s*)(?:basic|bearer)\s+\S+", re.IGNORECASE)
_MAX_DIAGNOSTIC_CHARS = 2000

_ENV_ALLOWLIST = {
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "TEMP",
    "TMP",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "OS",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "LANG",
    "LANGUAGE",
    "GIT_EXEC_PATH",
    "GIT_SSH",
    "GIT_SSH_COMMAND",
}
_ENV_PREFIX_ALLOWLIST = ("LC_",)


class GitError(Exception):
    """A Git CLI invocation failed. Diagnostics are sanitized."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stderr: str = "",
        cancelled: bool = False,
    ) -> None:
        self.message = sanitize_git_output(message)
        self.returncode = returncode
        self.stderr = sanitize_git_output(stderr)
        self.cancelled = cancelled
        super().__init__(self.message)


def sanitize_git_output(value: str) -> str:
    """Remove URL credentials and authorization headers, then bound the size."""
    if not value:
        return ""
    cleaned = _URL_CREDENTIAL_PATTERN.sub(r"\1***@", value)
    cleaned = _AUTH_HEADER_PATTERN.sub(r"\1***REDACTED***", cleaned)
    if len(cleaned) > _MAX_DIAGNOSTIC_CHARS:
        cleaned = f"{cleaned[:_MAX_DIAGNOSTIC_CHARS]}...[truncated]"
    return cleaned


def build_clone_url(base_url: str, owner: str, name: str) -> str:
    """Build a GitHub-style clone URL from validated components."""
    validate_repository_component(owner, label="owner")
    validate_repository_component(name, label="name")
    return f"{base_url.rstrip('/')}/{owner}/{name}.git"


def auth_env(token: str) -> dict[str, str]:
    """Return Git config environment that carries an OAuth token safely."""
    encoded = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: Basic {encoded}",
    }


def _child_environment(overrides: Mapping[str, str] | None) -> dict[str, str]:
    environment: dict[str, str] = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper in _ENV_ALLOWLIST or any(
            upper.startswith(prefix) for prefix in _ENV_PREFIX_ALLOWLIST
        ):
            environment[key] = value
    environment.setdefault("GIT_TERMINAL_PROMPT", "0")
    if overrides:
        environment.update(overrides)
    return environment


class GitCliRunner:
    """Run Git CLI commands with bounded time and safe credential handling."""

    def __init__(self, executable: str = "git", *, timeout_seconds: float = 300.0) -> None:
        self._executable = executable
        self._timeout = timeout_seconds

    @property
    def executable(self) -> str:
        return self._executable

    @staticmethod
    def credential_env(token: str) -> dict[str, str]:
        return auth_env(token)

    def clone(
        self,
        *,
        clone_url: str,
        branch: str,
        destination: Path,
        env_overrides: Mapping[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> None:
        """Perform a fresh ordinary clone of a single remote branch."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        command = [self._executable]
        if sys.platform == "win32":
            command += ["-c", "core.longpaths=true"]
        command += [
            "clone",
            "--branch",
            branch,
            "--single-branch",
            clone_url,
            str(destination),
        ]
        self.run(
            command,
            env_overrides=env_overrides,
            cancellation=cancellation,
        )

    def head_sha(self, destination: Path) -> str:
        """Return the checked-out base commit SHA."""
        output = self.run([self._executable, "-C", str(destination), "rev-parse", "HEAD"])
        sha = output.strip()
        if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
            raise GitError("Git did not return a valid commit SHA.")
        return sha

    def is_tracked(self, destination: Path, relative_path: str) -> bool:
        """Return whether a workspace-relative path is tracked by Git.

        Secret configuration targets must be untracked so a value can never
        appear in ``git diff`` or a commit tree. A Git failure is raised rather
        than treated as "untracked"; callers fail closed for secret writes.
        """
        if not relative_path or "\x00" in relative_path:
            raise GitError("Invalid repository-relative path.")
        if not (destination / ".git").exists():
            return False
        command = [
            self._executable,
            "-C",
            str(destination),
            "ls-files",
            "--error-unmatch",
            "--",
            relative_path,
        ]
        if sys.platform == "win32":
            command[1:1] = ["-c", "core.longpaths=true"]
        creation_flags = 0
        if sys.platform == "win32":
            creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            process = subprocess.run(
                command,
                env=_child_environment(None),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=min(self._timeout, 30.0),
                shell=False,
                creationflags=creation_flags,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GitError("Git could not determine whether the path is tracked.") from exc
        if process.returncode == 0:
            return True
        if process.returncode == 1:
            return False
        raise GitError(
            "Git could not determine whether the path is tracked.",
            returncode=process.returncode,
            stderr=process.stderr,
        )

    def workspace_status(self, destination: Path) -> str:
        """Return porcelain status, including untracked files, NUL-separated."""
        return self.run(
            [
                self._executable,
                "-C",
                str(destination),
                "status",
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
            ]
        )

    def stage_all(self, destination: Path) -> None:
        """Stage every tracked modification, addition, and deletion."""
        self.run(
            [
                self._executable,
                "-C",
                str(destination),
                "add",
                "--all",
                "--",
                ".",
            ]
        )

    def unstage_paths(self, destination: Path, paths: Sequence[str]) -> None:
        """Remove paths from the index without touching workspace files."""
        candidates = [path for path in paths if path and "\x00" not in path]
        if not candidates:
            return
        self.run(
            [
                self._executable,
                "-C",
                str(destination),
                "reset",
                "--quiet",
                "HEAD",
                "--",
                *candidates,
            ]
        )

    def staged_paths(self, destination: Path) -> list[str]:
        """Return staged repository-relative paths."""
        output = self.run(
            [
                self._executable,
                "-C",
                str(destination),
                "diff",
                "--cached",
                "--name-only",
                "-z",
            ]
        )
        return [item for item in output.split("\x00") if item]

    def staged_diff(self, destination: Path) -> str:
        """Return the full staged patch for secret-canary inspection."""
        return self.run(
            [
                self._executable,
                "-C",
                str(destination),
                "diff",
                "--cached",
                "--no-color",
                "--no-ext-diff",
                "--unified=0",
            ]
        )

    def commit(
        self,
        destination: Path,
        *,
        message: str,
        author_name: str,
        author_email: str,
    ) -> str:
        """Create exactly one commit with an explicit, non-secret identity."""
        if not message.strip():
            raise GitError("A commit message is required.")
        self.run(
            [
                self._executable,
                "-C",
                str(destination),
                "-c",
                f"user.name={author_name}",
                "-c",
                f"user.email={author_email}",
                "commit",
                "-m",
                message,
            ]
        )
        return self.head_sha(destination)

    def push_branch(
        self,
        *,
        destination: Path,
        branch: str,
        env_overrides: Mapping[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> None:
        """Push the current HEAD to the remote task branch without force."""
        validate_source_branch(branch)
        command = [
            self._executable,
            "-C",
            str(destination),
            "push",
            "origin",
            f"HEAD:refs/heads/{branch}",
        ]
        self.run(
            command,
            env_overrides=env_overrides,
            cancellation=cancellation,
        )

    def remote_branch_sha(
        self,
        clone_url: str,
        branch: str,
        *,
        env_overrides: Mapping[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> str | None:
        """Return the remote task branch SHA, or ``None`` when it is absent."""
        validate_source_branch(branch)
        output = self.run(
            [
                self._executable,
                "ls-remote",
                clone_url,
                f"refs/heads/{branch}",
            ],
            env_overrides=env_overrides,
            cancellation=cancellation,
        )
        for line in output.splitlines():
            sha, _, ref = line.partition("\t")
            if ref.strip() == f"refs/heads/{branch}" and re.fullmatch(
                r"[0-9a-f]{40,64}", sha.strip()
            ):
                return sha.strip()
        return None

    def is_ancestor(self, destination: Path, ancestor: str, descendant: str) -> bool:
        """Return whether ``ancestor`` is contained in ``descendant``."""
        for value in (ancestor, descendant):
            if not re.fullmatch(r"[0-9a-f]{40,64}", value):
                raise GitError("Invalid commit SHA for ancestry check.")
        try:
            self.run(
                [
                    self._executable,
                    "-C",
                    str(destination),
                    "merge-base",
                    "--is-ancestor",
                    ancestor,
                    descendant,
                ]
            )
        except GitError as exc:
            if exc.returncode == 1:
                return False
            raise
        return True

    def ls_remote(
        self,
        clone_url: str,
        *,
        env_overrides: Mapping[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> str:
        """Inspect remote HEAD and heads without cloning.

        ``--symref`` makes Git report the remote HEAD's symbolic target, which
        is how the actual default branch is discovered. The caller parses the
        output; no branch name is assumed.
        """
        command = [self._executable]
        if sys.platform == "win32":
            command += ["-c", "core.longpaths=true"]
        command += ["ls-remote", "--symref", clone_url]
        return self.run(
            command,
            env_overrides=env_overrides,
            cancellation=cancellation,
        )

    def current_branch(self, destination: Path) -> str:
        """Return the checked-out branch, rejecting a detached HEAD."""
        output = self.run(
            [
                self._executable,
                "-C",
                str(destination),
                "symbolic-ref",
                "--quiet",
                "--short",
                "HEAD",
            ]
        )
        branch = output.strip()
        if not branch or "\n" in branch:
            raise GitError("Git did not report the checked-out branch.")
        validate_source_branch(branch)
        return branch

    def push_create_branch(
        self,
        *,
        destination: Path,
        branch: str,
        env_overrides: Mapping[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> None:
        """Create a remote branch without ever moving an existing one.

        ``--force-with-lease`` with an empty expected value gives create-only
        semantics: an absent ref is created, an existing ref at the same commit
        is a no-op, and an existing ref at a different commit is rejected
        (``stale info``). A rejected push is the branch-creation race signal.
        """
        validate_source_branch(branch)
        command = [
            self._executable,
            "-C",
            str(destination),
            "push",
            f"--force-with-lease=refs/heads/{branch}:",
            "origin",
            f"HEAD:refs/heads/{branch}",
        ]
        self.run(
            command,
            env_overrides=env_overrides,
            cancellation=cancellation,
        )

    def fetch_branch(
        self,
        *,
        destination: Path,
        branch: str,
        env_overrides: Mapping[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> None:
        """Fetch one remote task branch without fetching the default branch."""
        validate_source_branch(branch)
        # A single-branch clone does not track other remote branches, so fetch
        # with an explicit refspec to create ``origin/<branch>``.
        command = [
            self._executable,
            "-C",
            str(destination),
            "fetch",
            "--no-tags",
            "origin",
            f"{branch}:refs/remotes/origin/{branch}",
        ]
        self.run(
            command,
            env_overrides=env_overrides,
            cancellation=cancellation,
        )

    def checkout_tracking_branch(
        self,
        *,
        destination: Path,
        branch: str,
        env_overrides: Mapping[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> None:
        """Check out the remote task branch.

        ``-B`` is safe here: the workspace has no task work yet, and this
        points the local branch at the remote branch instead of merging or
        rebasing anything.
        """
        validate_source_branch(branch)
        command = [
            self._executable,
            "-C",
            str(destination),
            "checkout",
            "-B",
            branch,
            f"origin/{branch}",
        ]
        self.run(
            command,
            env_overrides=env_overrides,
            cancellation=cancellation,
        )

    def run(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env_overrides: Mapping[str, str] | None = None,
        cancellation: CancellationController | None = None,
    ) -> str:
        command = list(args)
        if (
            sys.platform == "win32"
            and command
            and Path(command[0]).name.lower() in {"git", "git.exe"}
            and "core.longpaths=true" not in command
        ):
            # Workspace paths routinely exceed Windows' legacy MAX_PATH. Apply
            # the setting to every invocation, not only clone.
            command[1:1] = ["-c", "core.longpaths=true"]
        creation_flags = 0
        if sys.platform == "win32":
            creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            process = subprocess.Popen(
                command,
                cwd=str(cwd) if cwd else None,
                env=_child_environment(env_overrides),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                creationflags=creation_flags,
                start_new_session=sys.platform != "win32",
            )
        except OSError as exc:
            raise GitError(f"Git could not be started: {exc}") from exc

        try:
            if cancellation is not None:
                cancellation.register_process(process)
            stdout, stderr = process.communicate(timeout=self._timeout)
        except subprocess.TimeoutExpired as timeout_error:
            terminate_process_tree(process, timeout_seconds=2.0)
            try:
                stdout, stderr = process.communicate(timeout=5.0)
            except subprocess.TimeoutExpired:
                stdout = timeout_error.output or ""
                stderr = timeout_error.stderr or ""
            raise GitError(
                "Git command timed out.",
                returncode=process.returncode,
                stderr=stderr,
                cancelled=cancellation.is_cancelled if cancellation else False,
            ) from None
        finally:
            if cancellation is not None:
                cancellation.unregister_process(process)

        if process.returncode != 0:
            raise GitError(
                "Git command failed.",
                returncode=process.returncode,
                stderr=stderr,
                cancelled=cancellation.is_cancelled if cancellation else False,
            )
        return stdout

    def auth_env(self, token: str) -> dict[str, str]:
        return auth_env(token)
