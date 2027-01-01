"""Role-restricted execution sandbox for agent-run commands."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..agents.roles import ROLE_POLICIES
from ..configuration.secrets import is_secret_file
from ..tools.base import ToolExecutionError

_SANDBOX_POLICY_ENV = "CODE_FACTORY_COMMAND_SANDBOX_POLICY"
_HOOK_SOURCE = Path(__file__).with_name("sandbox_sitecustomize.py")
# Empty pytest config passed via ``-c`` when a workspace has no pytest config
# of its own. pytest otherwise walks parent directories until it finds one, and
# a workspace nested below the Code Factory checkout reaches the backend's
# pyproject.toml, which the sandbox denies.
_PYTEST_FALLBACK_CONFIG_NAME = "pytest-default.ini"
_PYTEST_FALLBACK_CONFIG_CONTENT = "[pytest]\n"


@dataclass
class CommandSandbox:
    """Prepared execution directory and environment for one command."""

    workspace: Path
    environment: dict[str, str]
    pytest_config_path: Path
    _temp_root: Path | None = None

    def cleanup(self) -> None:
        if self._temp_root is not None:
            shutil.rmtree(self._temp_root, ignore_errors=True)


def _may_edit_production(agent_id: str) -> bool:
    policy = ROLE_POLICIES.get(agent_id.casefold())
    if policy is not None:
        return policy.may_edit_production_code
    return agent_id.casefold() in {"developer"}


def _copy_workspace(source: Path, destination: Path) -> None:
    def ignore(directory: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        base = Path(directory)
        for name in names:
            candidate = base / name
            try:
                is_link = candidate.is_symlink()
            except OSError:
                is_link = True
            if name == ".git" or is_secret_file(name) or is_link:
                ignored.add(name)
        return ignored

    try:
        shutil.copytree(source, destination, symlinks=False, ignore=ignore)
    except (OSError, shutil.Error) as exc:
        raise ToolExecutionError("The command sandbox workspace could not be prepared.") from exc


def prepare_command_sandbox(
    *,
    workspace_path: Path,
    agent_id: str,
    environment: dict[str, str],
) -> CommandSandbox:
    """Create the role-restricted sandbox used for one command invocation."""
    workspace = workspace_path.expanduser().resolve()
    if not workspace.is_dir():
        raise ToolExecutionError("The Execution workspace does not exist.")
    try:
        temp_root = Path(tempfile.mkdtemp(prefix="code-factory-command-")).resolve()
    except OSError as exc:
        raise ToolExecutionError("The command sandbox could not be prepared.") from exc

    hook_root = temp_root / ".hook"
    sandbox_temp = temp_root / "tmp"
    sandbox_workspace = temp_root / "repo"
    # Lives in the readable sandbox temp root, not beside the protected hook.
    pytest_config_path = sandbox_temp / _PYTEST_FALLBACK_CONFIG_NAME
    try:
        hook_root.mkdir()
        sandbox_temp.mkdir()
        hook_source = _HOOK_SOURCE.read_text(encoding="utf-8")
        (hook_root / "sitecustomize.py").write_text(hook_source, encoding="utf-8")
        pytest_config_path.write_text(_PYTEST_FALLBACK_CONFIG_CONTENT, encoding="utf-8")
        if _may_edit_production(agent_id):
            mode = "developer"
            execution_workspace = workspace
        else:
            mode = "test_only"
            _copy_workspace(workspace, sandbox_workspace)
            execution_workspace = sandbox_workspace
    except Exception:
        shutil.rmtree(temp_root, ignore_errors=True)
        raise

    policy = {
        "mode": mode,
        "workspace": str(execution_workspace),
        "temp_root": str(sandbox_temp),
        "hook_root": str(hook_root),
        "denied_roots": [str(workspace)] if mode == "test_only" else [],
    }
    sandbox_environment = dict(environment)
    existing_pythonpath = sandbox_environment.get("PYTHONPATH")
    sandbox_environment["PYTHONPATH"] = (
        f"{hook_root}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else str(hook_root)
    )
    sandbox_environment[_SANDBOX_POLICY_ENV] = json.dumps(policy, sort_keys=True)
    sandbox_environment["PYTHONDONTWRITEBYTECODE"] = "1"
    sandbox_environment["TMP"] = str(sandbox_temp)
    sandbox_environment["TEMP"] = str(sandbox_temp)
    sandbox_environment["TMPDIR"] = str(sandbox_temp)
    return CommandSandbox(
        workspace=execution_workspace,
        environment=sandbox_environment,
        pytest_config_path=pytest_config_path,
        _temp_root=temp_root,
    )
