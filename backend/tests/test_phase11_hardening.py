"""Phase 11 hardening audits.

These tests prove release invariants: every API route enforces the session,
cross-user execution sub-resources are denied, Workspace paths cannot escape via
symlinks or traversal, Git input cannot inject options, only one concurrent
launch can start, credentials are never persisted, and the Git surface has no
merge/rebase/PR or shell execution.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from code_factory.core.config import Settings
from code_factory.execution.models import InvalidLaunchRequest, validate_source_branch
from code_factory.execution.service import ExecutionServiceError
from code_factory.execution.store import JsonExecutionStore
from code_factory.integrations.oauth.crypto import TokenCipher
from code_factory.main import create_app
from code_factory.tools.base import ToolContext, ToolExecutionError
from code_factory.tools.builtin import ReadFileTool, WriteFileTool
from code_factory.workspace.git import GitCliRunner, build_clone_url
from tests.fakes import (
    FakeCredentialProvider,
    FakeGitRunner,
    FakePlannerService,
    FakeReadiness,
    build_execution_harness,
    launch_execution,
    make_execution_record,
)

ROUTES_DIR = Path(__file__).resolve().parents[1] / "src" / "code_factory" / "api" / "routes"

# Endpoints that are intentionally reachable without a Code Factory session.
PUBLIC_ENDPOINTS = {
    ("auth.py", "account_login"),
    ("auth.py", "auth_methods"),
    ("auth.py", "local_login"),
    ("auth.py", "logout"),
    ("health.py", "health"),
    ("health.py", "readiness"),
    ("integrations.py", "atlassian_callback"),
    ("integrations.py", "github_callback"),
    ("test_page.py", "integration_test_page"),
}
# `local_login`/`account_login` create the first session (there is no CSRF token
# yet). `logout` is idempotent: it checks CSRF only when a session exists.
CSRF_EXEMPT = {("auth.py", "local_login"), ("auth.py", "account_login"), ("auth.py", "logout")}
MUTATING_METHODS = {"post", "put", "patch", "delete"}

PUBLIC_PATHS = {
    "/api/health",
    "/api/readiness",
    "/api/auth/methods",
    "/api/integrations/atlassian/callback",
    "/api/integrations/github/callback",
    "/oauth/authorize",
    "/test",
}


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        storage_root=tmp_path / "storage",
        workspace_root=tmp_path / "workspaces",
        secret_key="test-secret-value",
        token_encryption_key=TokenCipher.generate_key(),
    )


def _app(tmp_path: Path):
    app = create_app(
        _settings(tmp_path),
        git_runner=FakeGitRunner(),
        git_credentials=FakeCredentialProvider(),
        planner_service=FakePlannerService(),  # type: ignore[arg-type]
    )
    app.state.llm_readiness = FakeReadiness()
    return app


def _login(client: TestClient) -> str:
    response = client.post("/api/auth/local-login")
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _api_path(template: str) -> str:
    return (
        template.replace("{execution_id}", str(uuid.uuid4()))
        .replace("{request_id}", "a" * 32)
        .replace("{issue_key}", "ABC-1")
        .replace("{owner}", "org")
        .replace("{repo}", "repo")
    )


def _route_functions():
    for path in sorted(ROUTES_DIR.glob("*.py")):
        if path.name == "__init__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call):
                    continue
                func = decorator.func
                if not isinstance(func, ast.Attribute) or not isinstance(func.value, ast.Name):
                    continue
                if func.value.id != "router" or func.attr not in MUTATING_METHODS | {"get"}:
                    continue
                calls = {
                    call.func.id
                    for call in ast.walk(node)
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                }
                yield path.name, node.name, func.attr, calls


def test_every_route_enforces_session_csrf_and_origin() -> None:
    endpoints = list(_route_functions())
    # 41 route functions exist today. A new endpoint must be reviewed here.
    assert len(endpoints) == 41

    for module, name, method, calls in endpoints:
        endpoint = (module, name)
        if endpoint not in PUBLIC_ENDPOINTS:
            assert "require_session" in calls, endpoint
        if method in MUTATING_METHODS and endpoint not in CSRF_EXEMPT:
            assert "require_csrf" in calls, endpoint
            assert "check_origin" in calls, endpoint


def test_all_get_routes_return_401_without_a_session(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        for route in app.routes:
            if not isinstance(route, APIRoute) or "GET" not in route.methods:
                continue
            if route.path in PUBLIC_PATHS:
                continue
            response = client.get(_api_path(route.path))
            assert response.status_code == 401, (route.path, response.status_code)
            assert response.json()["error"]["code"] == "authentication_required"


def test_integration_mutations_return_401_without_a_session(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        requests = [
            ("/api/integrations/atlassian/connect", None),
            ("/api/integrations/atlassian/disconnect", None),
            ("/api/integrations/atlassian/issues/ABC-1/comments", {"comment": "hello"}),
            ("/api/integrations/github/connect", None),
            ("/api/integrations/github/disconnect", None),
        ]
        for path, body in requests:
            response = client.post(path, json=body) if body is not None else client.post(path)
            assert response.status_code == 401, (path, response.status_code)


def test_cross_user_configuration_and_publication_are_denied(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        csrf = _login(client)
        store = JsonExecutionStore(app.state.storage)
        record = make_execution_record(owner="bob")
        store.create(record)
        execution_id = record.execution_id

        assert client.get(f"/api/executions/{execution_id}/configuration").status_code == 404
        assert client.get(f"/api/executions/{execution_id}/publication").status_code == 404
        submitted = client.post(
            f"/api/executions/{execution_id}/configuration/{'a' * 32}",
            json={"values": {"KEY": "value"}},
            headers={"X-CSRF-Token": csrf},
        )
        assert submitted.status_code == 404
        retried = client.post(
            f"/api/executions/{execution_id}/publication/jira/retry",
            headers={"X-CSRF-Token": csrf},
        )
        assert retried.status_code == 404


def test_tool_guards_reject_symlink_and_traversal_escapes(tmp_path: Path) -> None:
    workspace = tmp_path / "workspaces" / "alice" / "repo"
    workspace.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside data\n", encoding="utf-8")
    try:
        (workspace / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks are unavailable: {exc}")

    context = ToolContext(
        execution_id=str(uuid.uuid4()),
        owner_key="alice",
        workspace_path=workspace,
        agent_id="DEVELOPER_AGENT",
    )

    with pytest.raises(ToolExecutionError, match="escapes"):
        asyncio.run(ReadFileTool().execute({"path": "link/secret.txt"}, context))
    with pytest.raises(ToolExecutionError, match="escapes"):
        asyncio.run(WriteFileTool().execute({"path": "link/new.txt", "content": "x"}, context))
    with pytest.raises(ToolExecutionError, match="escapes"):
        asyncio.run(ReadFileTool().execute({"path": "../outside/secret.txt"}, context))
    assert not (outside / "new.txt").exists()


@pytest.mark.parametrize(
    "branch",
    [
        "-x",
        "--upload-pack=evil",
        "../main",
        "feature branch",
        "feature\nmain",
        "/main",
        "main/",
        "main.",
        "a//b",
        "feature\x00x",
        "@{-1}",
        "a:b",
    ],
)
def test_invalid_branch_names_are_rejected(branch: str) -> None:
    with pytest.raises(InvalidLaunchRequest):
        validate_source_branch(branch)


@pytest.mark.parametrize(
    "value",
    [".", "..", "../x", "a/b", "a b", "a\\b", "a:b", "", "x" * 101],
)
def test_invalid_repository_components_are_rejected(value: str) -> None:
    with pytest.raises(InvalidLaunchRequest):
        build_clone_url("https://github.com", value, "repo")
    with pytest.raises(InvalidLaunchRequest):
        build_clone_url("https://github.com", "org", value)


def test_concurrent_launches_admit_exactly_one(tmp_path: Path) -> None:
    harness = build_execution_harness(tmp_path)
    barrier = threading.Barrier(5)

    def attempt(index: int) -> tuple[str, str]:
        barrier.wait()
        try:
            record = launch_execution(harness, issue=f"ABC-{index}")
            return "ok", record.execution_id
        except ExecutionServiceError as exc:
            return "error", exc.code

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(attempt, range(5)))

    successes = [result for result in results if result[0] == "ok"]
    errors = [result for result in results if result[0] == "error"]
    assert len(successes) == 1
    assert len(errors) == 4
    assert {code for _, code in errors} == {"worker_busy"}
    assert len(harness.store.list_all()) == 1


def test_git_token_is_never_persisted(tmp_path: Path) -> None:
    token = "phase11-canary-token-7c1d"
    harness = build_execution_harness(tmp_path)
    launch_execution(harness, token=token)

    for root in (tmp_path / "storage", tmp_path / "workspaces"):
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            try:
                data = path.read_bytes()
            except PermissionError:
                continue
            assert token.encode() not in data, path


def test_git_surface_excludes_merge_rebase_and_pull_requests() -> None:
    names = {name for name, _ in inspect.getmembers(GitCliRunner, predicate=inspect.isfunction)}
    forbidden = [
        name
        for name in names
        if any(part in name.casefold() for part in ("merge", "rebase", "pull_request", "create_pr"))
    ]
    assert forbidden == []

    source = inspect.getsource(GitCliRunner)
    assert "git merge" not in source
    assert "git rebase" not in source
    assert "shell=True" not in source
    assert "shell=False" in source
    # Branch creation is create-only: an empty expected lease value.
    assert "--force-with-lease=refs/heads/" in source
