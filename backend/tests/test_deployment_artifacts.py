"""Deployment configuration artifact checks (Docker, Compose, nginx, env)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_docker_compose_structure_and_healthcheck() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert set(services) == {"backend", "frontend"}
    backend = services["backend"]
    assert backend["build"]["dockerfile"] == "backend/Dockerfile"
    assert any("healthcheck" in key for key in backend)
    assert "healthcheck" in backend
    assert backend["volumes"] and any("storage" in volume for volume in backend["volumes"])
    frontend = services["frontend"]
    assert frontend["depends_on"]["backend"]["condition"] == "service_healthy"
    ports = frontend["ports"]
    assert any(str(port).startswith("127.0.0.1:") for port in ports)
    assert set(compose["volumes"]) >= {"code_factory_storage", "code_factory_workspaces"}


def test_backend_dockerfile_is_non_root_and_has_healthcheck() -> None:
    text = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "uv sync --locked --no-dev" in text
    assert "USER factory" in text
    assert "HEALTHCHECK" in text
    assert "/api/health" in text
    assert ".claude" in text
    assert "uvicorn" in text and "code_factory.main:create_app" in text


def test_frontend_nginx_proxies_api_mcp_and_oauth_paths() -> None:
    text = (REPO_ROOT / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    for required in (
        "location /api/",
        "location = /mcp",
        "location /oauth/",
        "authorize|token|register|revoke",
        "location /.well-known/",
        "proxy_pass http://backend:8000",
        "proxy_buffering off",
        "try_files $uri $uri/ /index.html",
    ):
        assert required in text
    assert "client_max_body_size" in text


def test_env_examples_have_placeholders_and_required_keys() -> None:
    backend_example = (REPO_ROOT / "backend" / ".env.example").read_text(encoding="utf-8")
    root_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for key in (
        "CODE_FACTORY_MCP_PUBLIC_BASE_URL",
        "CODE_FACTORY_MCP_REQUIRED_SCOPES",
        "CODE_FACTORY_LOCAL_ACCOUNTS_ENABLED",
        "CODE_FACTORY_ATLASSIAN_AUTH_MODE",
        "CODE_FACTORY_ATLASSIAN_3LO_CLIENT_ID",
        "CODE_FACTORY_ATLASSIAN_3LO_CLIENT_SECRET",
        "CODE_FACTORY_GITHUB_AUTH_MODE",
        "CODE_FACTORY_GITHUB_APP_ID",
        "CODE_FACTORY_GITHUB_APP_CLIENT_ID",
        "CODE_FACTORY_GITHUB_APP_CLIENT_SECRET",
        "CODE_FACTORY_GITHUB_APP_PRIVATE_KEY_PATH",
    ):
        assert key in root_example, key
        assert key in backend_example, key

    assert "replace-with" in root_example
    # No obvious real secret values (long base64/hex assignments without placeholders).
    for line in root_example.splitlines():
        if line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if any(word in key for word in ("SECRET", "KEY", "TOKEN")):
            numeric_setting = any(
                marker in key for marker in ("TTL", "SECONDS", "VERSION", "TIMEOUT", "SCOPES")
            )
            if numeric_setting or key.endswith("_PATH"):
                continue
            assert (
                value == ""
                or "replace-with" in value
                or value
                in {
                    "true",
                    "false",
                    "1",
                }
            ), (key, value)
    assert not re.search(r"sk-[A-Za-z0-9]{20,}", backend_example + root_example)


def test_mcp_readme_and_required_docs_exist() -> None:
    docs = REPO_ROOT / "docs" / "mcp"
    for name in (
        "INITIAL_ARCHITECTURE_ASSESSMENT.md",
        "TARGET_ARCHITECTURE.md",
        "IMPLEMENTATION_PLAN.md",
        "IMPLEMENTATION_STATUS.md",
        "README.md",
        "ARCHITECTURE.md",
        "AUTHENTICATION.md",
        "JIRA_SETUP.md",
        "GITHUB_SETUP.md",
        "LOCAL_DEPLOYMENT.md",
        "REMOTE_DEPLOYMENT.md",
        "HARNESS_CONFIGURATION.md",
        "SECURITY.md",
        "TROUBLESHOOTING.md",
        "PHASE_1_QUALITY_GATE.md",
        "PHASE_2_QUALITY_GATE.md",
        "PHASE_3_QUALITY_GATE.md",
        "PHASE_4_QUALITY_GATE.md",
        "FINAL_IMPLEMENTATION_REPORT.md",
    ):
        assert (docs / name).is_file(), name
