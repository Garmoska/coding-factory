"""Agent Definition and Agent Registry validation tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from code_factory.agents.definition import (
    AGENT_SCHEMA_VERSION,
    AgentDefinitionError,
    parse_agent_file,
)
from code_factory.agents.registry import AgentRegistry
from code_factory.tools.builtin import default_agent_tools
from code_factory.tools.probes import probe_tools
from code_factory.tools.registry import ToolRegistry


@pytest.fixture
def tools(tmp_path: Path) -> ToolRegistry:
    registry = ToolRegistry(workspace_root=tmp_path / "workspaces")
    for tool in default_agent_tools():
        registry.register(tool)
    for probe in probe_tools():
        registry.register(probe, probe=True)
    return registry


def write_agent(
    directory: Path,
    filename: str,
    *,
    name: str | None = "DEVELOPER_AGENT",
    description: str | None = "Implement the task.",
    body: str = "Follow the plan and report results.",
    extra: str = "",
    tools_line: str | None = None,
    model_line: str | None = None,
) -> Path:
    lines = ["---"]
    if name is not None:
        lines.append(f"name: {name}")
    if description is not None:
        lines.append(f"description: {description}")
    if tools_line is not None:
        lines.append(f"tools: {tools_line}")
    if model_line is not None:
        lines.append(f"model: {model_line}")
    if extra:
        lines.append(extra)
    lines.extend(["---", "", body, ""])
    path = directory / filename
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def test_minimal_native_definition_defaults_to_deny_all_tools(tmp_path: Path) -> None:
    path = write_agent(tmp_path, "developer.md", name="ANALYST_AGENT", description="Analyze.")
    definition = parse_agent_file(path, configured_model="deepseek-chat")

    assert definition.agent_id == "ANALYST_AGENT"
    assert definition.tools == ()
    assert definition.model is None
    assert definition.schema_version == AGENT_SCHEMA_VERSION


def test_tools_accept_list_and_comma_string(tmp_path: Path) -> None:
    comma = write_agent(
        tmp_path,
        "a.md",
        name="A_AGENT",
        tools_line="read_file, list_files, read_file",
    )
    listed = write_agent(
        tmp_path,
        "b.md",
        name="B_AGENT",
        extra="tools:\n  - search_text\n  - write_file",
    )

    assert parse_agent_file(comma, configured_model="m").tools == (
        "read_file",
        "list_files",
    )
    assert parse_agent_file(listed, configured_model="m").tools == (
        "search_text",
        "write_file",
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": None},
        {"description": None},
        {"body": ""},
        {"extra": "schema_version: 2"},
    ],
)
def test_invalid_definitions_are_rejected(tmp_path: Path, kwargs: dict[str, object]) -> None:
    path = write_agent(tmp_path, "agent.md", **kwargs)  # type: ignore[arg-type]
    with pytest.raises(AgentDefinitionError):
        parse_agent_file(path, configured_model="deepseek-chat")


def test_malformed_frontmatter_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "broken.md"
    path.write_text("---\nname: X_AGENT\ndescription: nope\n", encoding="utf-8")
    with pytest.raises(AgentDefinitionError):
        parse_agent_file(path, configured_model="m")

    no_frontmatter = tmp_path / "plain.md"
    no_frontmatter.write_text("Just instructions.\n", encoding="utf-8")
    with pytest.raises(AgentDefinitionError):
        parse_agent_file(no_frontmatter, configured_model="m")


def test_model_must_match_the_single_configured_model(tmp_path: Path) -> None:
    matching = write_agent(tmp_path, "match.md", name="MATCH_AGENT", model_line="deepseek-chat")
    inherited = write_agent(tmp_path, "inherit.md", name="INHERIT_AGENT", model_line="inherit")
    mismatch = write_agent(tmp_path, "mismatch.md", name="MISMATCH_AGENT", model_line="other-model")

    assert parse_agent_file(matching, configured_model="deepseek-chat").model == "deepseek-chat"
    assert parse_agent_file(inherited, configured_model="deepseek-chat").model is None
    with pytest.raises(AgentDefinitionError):
        parse_agent_file(mismatch, configured_model="deepseek-chat")


def test_registry_loads_valid_agents_and_reports_invalid_ones(
    tmp_path: Path, tools: ToolRegistry
) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    write_agent(
        agents_dir,
        "developer.md",
        name="DEVELOPER_AGENT",
        tools_line="read_file, write_file, run_command",
    )
    write_agent(agents_dir, "no-name.md", name=None)
    write_agent(agents_dir, "unknown-tool.md", name="UNKNOWN_AGENT", tools_line="publish_blog")

    registry = AgentRegistry(agents_dir, tools=tools, configured_model="deepseek-chat")
    registry.refresh()

    assert registry.agent_ids == ("DEVELOPER_AGENT",)
    assert len(registry.errors) == 2
    assert registry.get("developer_agent") is not None
    assert registry.get("DEVELOPER_AGENT").tools == (  # type: ignore[union-attr]
        "read_file",
        "write_file",
        "run_command",
    )


def test_registry_rejects_system_operations_and_probe_tools(
    tmp_path: Path, tools: ToolRegistry
) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    write_agent(agents_dir, "commit.md", name="COMMIT_AGENT", tools_line="git_commit")
    write_agent(agents_dir, "probe.md", name="PROBE_AGENT", tools_line="cf_probe_echo")

    registry = AgentRegistry(agents_dir, tools=tools, configured_model="deepseek-chat")
    registry.refresh()

    assert registry.agent_ids == ()
    assert len(registry.errors) == 2


def test_registry_rejects_duplicate_ids_case_insensitively(
    tmp_path: Path, tools: ToolRegistry
) -> None:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    write_agent(agents_dir, "a.md", name="DUP_AGENT")
    write_agent(agents_dir, "b.md", name="dup_agent")

    registry = AgentRegistry(agents_dir, tools=tools, configured_model="deepseek-chat")
    registry.refresh()

    assert registry.agent_ids == ("DUP_AGENT",)
    assert len(registry.errors) == 1


def test_missing_agents_directory_is_not_fatal(tmp_path: Path, tools: ToolRegistry) -> None:
    registry = AgentRegistry(tmp_path / "missing", tools=tools, configured_model="deepseek-chat")
    registry.refresh()

    assert registry.agent_ids == ()
    assert len(registry.errors) == 1
