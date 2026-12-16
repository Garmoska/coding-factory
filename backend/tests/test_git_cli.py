"""Git CLI abstraction tests: commands, credentials, and sanitization."""

from __future__ import annotations

import base64
import os
import time
from pathlib import Path

import pytest

from code_factory.execution.models import InvalidLaunchRequest
from code_factory.workspace.git import (
    GitCliRunner,
    GitError,
    _child_environment,
    auth_env,
    build_clone_url,
    sanitize_git_output,
)


def test_build_clone_url() -> None:
    assert (
        build_clone_url("https://github.com/", "org", "repo") == "https://github.com/org/repo.git"
    )


@pytest.mark.parametrize("owner,name", [("../evil", "repo"), ("org", ".."), ("a/b", "c")])
def test_build_clone_url_rejects_unsafe_components(owner: str, name: str) -> None:
    with pytest.raises(InvalidLaunchRequest):
        build_clone_url("https://github.com", owner, name)


def test_auth_env_carries_token_only_in_config_value() -> None:
    env = auth_env("secret-token")

    assert env["GIT_CONFIG_KEY_0"] == "http.extraheader"
    encoded = env["GIT_CONFIG_VALUE_0"].split("Basic ", 1)[1]
    assert base64.b64decode(encoded).decode() == "x-access-token:secret-token"
    assert "secret-token" not in env["GIT_CONFIG_KEY_0"]


def test_sanitize_git_output_redacts_credentials_and_headers() -> None:
    cleaned = sanitize_git_output(
        "fatal: https://user:pass@github.com/org/repo.git Authorization: Basic abc123"
    )

    assert "user:pass" not in cleaned
    assert "abc123" not in cleaned
    assert "***@" in cleaned
    assert "***REDACTED***" in cleaned


def test_git_error_sanitizes_at_construction() -> None:
    error = GitError(
        "failed https://user:pass@example.com/x.git",
        stderr="AUTHORIZATION: Bearer vsecret",
    )

    assert "user:pass" not in str(error)
    assert "vsecret" not in error.stderr


def test_clone_uses_ordinary_clone_and_never_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = GitCliRunner("git")
    calls: list[list[str]] = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        return ""

    monkeypatch.setattr(runner, "run", fake_run)
    runner.clone(
        clone_url="https://github.com/org/repo.git",
        branch="feature/ABC-1",
        destination=tmp_path / "repo",
    )

    assert calls
    command = calls[0]
    assert command[0] == "git"
    assert "clone" in command
    assert "--branch" in command
    assert "feature/ABC-1" in command
    assert "https://github.com/org/repo.git" in command
    assert not any("worktree" in part for part in command)


def test_head_sha_validates_output(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    runner = GitCliRunner("git")
    monkeypatch.setattr(runner, "run", lambda *args, **kwargs: "b" * 40 + "\n")

    assert runner.head_sha(tmp_path) == "b" * 40


def test_head_sha_rejects_garbage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    runner = GitCliRunner("git")
    monkeypatch.setattr(runner, "run", lambda *args, **kwargs: "not-a-sha")

    with pytest.raises(GitError):
        runner.head_sha(tmp_path)


def test_child_environment_excludes_application_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODE_FACTORY_TOKEN_ENCRYPTION_KEY", "super-secret")
    monkeypatch.setenv("CODE_FACTORY_LLM_API_KEY", "llm-secret")
    monkeypatch.setenv("PATH", "somewhere")

    environment = _child_environment(None)

    assert environment["PATH"] == "somewhere"
    assert environment["GIT_TERMINAL_PROMPT"] == "0"
    assert "CODE_FACTORY_TOKEN_ENCRYPTION_KEY" not in environment
    assert "CODE_FACTORY_LLM_API_KEY" not in environment


@pytest.mark.skipif(os.name != "posix", reason="Process group behavior is POSIX-specific.")
def test_git_timeout_terminates_descendants_and_bounds_cleanup(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    executable = tmp_path / "fake-git"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, subprocess, sys, time\n"
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid))\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    executable.chmod(0o755)

    runner = GitCliRunner(str(executable), timeout_seconds=0.2)
    started = time.monotonic()
    with pytest.raises(GitError, match="timed out"):
        runner.run([str(executable)])

    assert time.monotonic() - started < 5
    child_pid = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        pytest.fail("The Git descendant survived timeout cleanup.")
