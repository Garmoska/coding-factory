"""Phase 7 agent definitions, role boundaries, and plan role invariants."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from code_factory.agents.definition import AgentDefinition
from code_factory.agents.registry import AgentRegistry
from code_factory.agents.roles import (
    ANALYST_AGENT_ID,
    CODEBASE_ANALYST_AGENT_ID,
    DEVELOPER_AGENT_ID,
    E2E_TESTER_AGENT_ID,
    REVIEWER_AGENT_ID,
    TESTER_AGENT_ID,
    RolePolicyError,
    validate_role_definition,
    validate_role_tools,
)
from code_factory.planner.schema import PlanValidationError, validate_plan
from code_factory.tools.base import SYSTEM_OPERATION_NAMES
from code_factory.tools.builtin import default_agent_tools
from code_factory.tools.registry import ToolRegistry

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENTS_DIR = REPO_ROOT / ".claude" / "agents"

_TASK = {
    "jira_issue_key": "ABC-7",
    "jira_issue_summary": "Implement the ticket",
    "repository": "org/repo",
    "task_branch": "feature/ABC-7-implement",
}
_RETRY = {"max_attempts": 5, "delays_seconds": [2, 4, 8, 16]}

_EXPECTED_TOOLS: dict[str, set[str]] = {
    ANALYST_AGENT_ID: {
        "list_files",
        "read_file",
        "search_text",
        "inspect_configuration",
    },
    CODEBASE_ANALYST_AGENT_ID: {
        "list_files",
        "read_file",
        "search_text",
        "inspect_configuration",
    },
    DEVELOPER_AGENT_ID: {
        "list_files",
        "read_file",
        "search_text",
        "write_file",
        "delete_file",
        "run_command",
        "inspect_configuration",
        "request_configuration",
    },
    TESTER_AGENT_ID: {
        "list_files",
        "read_file",
        "search_text",
        "write_test_file",
        "delete_file",
        "run_command",
        "inspect_configuration",
        "request_configuration",
    },
    REVIEWER_AGENT_ID: {
        "list_files",
        "read_file",
        "search_text",
        "inspect_configuration",
    },
    E2E_TESTER_AGENT_ID: {
        "list_files",
        "read_file",
        "search_text",
        "write_test_file",
        "delete_file",
        "run_command",
        "inspect_configuration",
        "request_configuration",
    },
}

_REQUIRED_METHOD_PHRASES: dict[str, tuple[str, ...]] = {
    ANALYST_AGENT_ID: ("acceptance criteria", "root-cause", "evidence"),
    CODEBASE_ANALYST_AGENT_ID: ("trace", "repository", "evidence"),
    DEVELOPER_AGENT_ID: (
        "smallest coherent change",
        "local checks",
        "test",
        "conventions",
    ),
    TESTER_AGENT_ID: ("test", "production", "retest scope"),
    REVIEWER_AGENT_ID: ("read-only", "blocking", "verdict"),
    E2E_TESTER_AGENT_ID: ("end-to-end", "scenario", "cleanup"),
}

_FORBIDDEN_PUBLICATION_PHRASES = (
    "git commit",
    "git push",
    "create a pull request",
    "transition the jira issue",
)


def make_registry(directory: Path = AGENTS_DIR) -> AgentRegistry:
    tools = ToolRegistry(workspace_root=directory.parent.parent / "var" / "workspaces")
    for tool in default_agent_tools():
        tools.register(tool)
    registry = AgentRegistry(
        directory,
        tools=tools,
        configured_model="deepseek-chat",
    )
    registry.refresh()
    return registry


@pytest.fixture
def registry() -> AgentRegistry:
    return make_registry()


def definition(agent_id: str, tools: tuple[str, ...]) -> AgentDefinition:
    return AgentDefinition(
        agent_id=agent_id,
        description="Test role.",
        instructions="Test instructions.",
        tools=tools,
        model=None,
        source_path=Path(f"{agent_id}.md"),
    )


def test_phase7_roles_are_registered_with_approved_tools(
    registry: AgentRegistry,
) -> None:
    assert registry.errors == ()
    assert set(registry.agent_ids) == set(_EXPECTED_TOOLS) | {"PLANNER_AGENT"}

    for agent_id, expected_tools in _EXPECTED_TOOLS.items():
        role = registry.require(agent_id)
        assert set(role.tools) == expected_tools
        policy = validate_role_definition(role)
        assert policy.agent_id == agent_id
        assert policy.read_only is (
            agent_id
            in {
                ANALYST_AGENT_ID,
                CODEBASE_ANALYST_AGENT_ID,
                REVIEWER_AGENT_ID,
            }
        )
        assert policy.may_edit_production_code is (agent_id == DEVELOPER_AGENT_ID)
        assert policy.may_edit_test_code is (
            agent_id in {DEVELOPER_AGENT_ID, TESTER_AGENT_ID, E2E_TESTER_AGENT_ID}
        )
        for tool in role.tools:
            assert tool not in SYSTEM_OPERATION_NAMES


def test_role_instructions_retain_methods_and_exclude_publication(
    registry: AgentRegistry,
) -> None:
    for agent_id, phrases in _REQUIRED_METHOD_PHRASES.items():
        instructions = registry.require(agent_id).instructions.casefold()
        for phrase in phrases:
            assert phrase in instructions, (agent_id, phrase)
        for forbidden in _FORBIDDEN_PUBLICATION_PHRASES:
            assert forbidden not in instructions, (agent_id, forbidden)


def test_role_policy_rejects_boundary_violations() -> None:
    with pytest.raises(RolePolicyError) as reviewer_error:
        validate_role_definition(definition(REVIEWER_AGENT_ID, ("read_file", "write_file")))
    assert reviewer_error.value.code == "role_policy_violation"

    with pytest.raises(RolePolicyError):
        validate_role_definition(definition(TESTER_AGENT_ID, ("read_file", "write_file")))
    with pytest.raises(RolePolicyError):
        validate_role_definition(definition(REVIEWER_AGENT_ID, ("read_file", "delete_file")))

    tester = definition(TESTER_AGENT_ID, ("read_file", "write_test_file"))
    assert validate_role_definition(tester).may_edit_test_code is True

    with pytest.raises(RolePolicyError) as unknown_error:
        validate_role_definition(definition("CUSTOM_AGENT", ("read_file",)))
    assert unknown_error.value.code == "unsupported_agent_role"


def test_effective_tools_may_not_exceed_the_definition_or_role() -> None:
    developer = definition(DEVELOPER_AGENT_ID, ("read_file", "write_file"))
    assert validate_role_tools(developer, ("write_file",)).agent_id == DEVELOPER_AGENT_ID

    tester = definition(TESTER_AGENT_ID, ("read_file", "write_test_file"))
    with pytest.raises(RolePolicyError):
        validate_role_tools(tester, ("write_file",))
    with pytest.raises(RolePolicyError):
        validate_role_tools(tester, ("run_command",))


def _agent(
    agent_id: str,
    order: int,
    *,
    tools: list[str],
    depends_on: list[str] | None = None,
    inputs: list[dict[str, str]] | None = None,
    outputs: list[dict[str, Any]] | None = None,
    handoffs: list[str] | None = None,
    gates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "agent_id": agent_id,
        "order": order,
        "depends_on": list(depends_on or []),
        "tools": list(tools),
        "inputs": list(inputs or []),
        "outputs": list(outputs or [{"name": "result", "kind": "markdown"}]),
        "allowed_handoffs": list(handoffs or []),
        "quality_gates": list(
            gates
            or [
                {
                    "id": "gate",
                    "description": "Gate.",
                    "blocking": True,
                }
            ]
        ),
        "retry_policy": dict(_RETRY),
    }


def valid_plan() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "task": dict(_TASK),
        "agents": [
            _agent(
                ANALYST_AGENT_ID,
                1,
                tools=["read_file", "search_text"],
                outputs=[{"name": "specification", "kind": "markdown"}],
                handoffs=[DEVELOPER_AGENT_ID],
                gates=[
                    {
                        "id": "spec_complete",
                        "description": "Acceptance criteria are explicit.",
                        "blocking": True,
                    }
                ],
            ),
            _agent(
                DEVELOPER_AGENT_ID,
                2,
                tools=["read_file", "write_file"],
                depends_on=[ANALYST_AGENT_ID],
                inputs=[{"name": "spec", "source": f"agent:{ANALYST_AGENT_ID}:specification"}],
                outputs=[{"name": "implementation", "kind": "markdown"}],
                handoffs=[TESTER_AGENT_ID],
                gates=[
                    {
                        "id": "tests_pass",
                        "description": "Local tests pass.",
                        "blocking": True,
                    }
                ],
            ),
            _agent(
                TESTER_AGENT_ID,
                3,
                tools=["read_file", "search_text"],
                depends_on=[DEVELOPER_AGENT_ID],
                inputs=[
                    {
                        "name": "implementation",
                        "source": f"agent:{DEVELOPER_AGENT_ID}:implementation",
                    }
                ],
                outputs=[{"name": "test_report", "kind": "markdown"}],
                handoffs=[DEVELOPER_AGENT_ID],
                gates=[
                    {
                        "id": "tests_executed",
                        "description": "Required tests were executed.",
                        "blocking": True,
                    }
                ],
            ),
            _agent(
                REVIEWER_AGENT_ID,
                4,
                tools=["read_file", "search_text"],
                depends_on=[TESTER_AGENT_ID],
                inputs=[
                    {
                        "name": "implementation",
                        "source": f"agent:{DEVELOPER_AGENT_ID}:implementation",
                    },
                    {
                        "name": "test_report",
                        "source": f"agent:{TESTER_AGENT_ID}:test_report",
                    },
                ],
                outputs=[{"name": "review_report", "kind": "markdown"}],
                handoffs=[DEVELOPER_AGENT_ID],
                gates=[
                    {
                        "id": "review_approved",
                        "description": "The independent review is approved.",
                        "blocking": True,
                    }
                ],
            ),
        ],
        "stop_conditions": ["requirements_contradictory"],
        "notes": "Phase 7 role plan.",
    }


def _issue_codes(registry: AgentRegistry, plan: dict[str, Any]) -> set[str]:
    with pytest.raises(PlanValidationError) as exc_info:
        validate_plan(plan, expected_task=_TASK, registry=registry)
    return {issue.code for issue in exc_info.value.issues}


def test_valid_role_plan_is_accepted(registry: AgentRegistry) -> None:
    normalized = validate_plan(valid_plan(), expected_task=_TASK, registry=registry)
    assert [agent["agent_id"] for agent in normalized["agents"]] == [
        ANALYST_AGENT_ID,
        DEVELOPER_AGENT_ID,
        TESTER_AGENT_ID,
        REVIEWER_AGENT_ID,
    ]


def test_reviewer_must_follow_the_developer(registry: AgentRegistry) -> None:
    plan = valid_plan()
    reviewer = copy.deepcopy(plan["agents"][3])
    developer = copy.deepcopy(plan["agents"][1])
    reviewer["order"] = 1
    reviewer["depends_on"] = []
    reviewer["inputs"] = []
    developer["order"] = 2
    developer["depends_on"] = []
    developer["inputs"] = []
    plan["agents"] = [reviewer, developer]

    assert "role_order_invalid" in _issue_codes(registry, plan)


def test_reviewer_must_allow_a_handoff_to_the_developer(
    registry: AgentRegistry,
) -> None:
    plan = valid_plan()
    plan["agents"][3]["allowed_handoffs"] = []

    assert "review_handoff_missing" in _issue_codes(registry, plan)


def test_unapproved_custom_agents_cannot_be_planned(tmp_path: Path) -> None:
    directory = tmp_path / "agents"
    directory.mkdir()
    _write_agent(directory, "planner.md", "PLANNER_AGENT")
    _write_agent(directory, "analyst.md", ANALYST_AGENT_ID, tools="read_file, search_text")
    _write_agent(directory, "custom.md", "CUSTOM_AGENT", tools="read_file")
    registry = make_registry(directory)

    plan = {
        "schema_version": 1,
        "task": dict(_TASK),
        "agents": [
            _agent(
                "CUSTOM_AGENT",
                1,
                tools=["read_file"],
                gates=[
                    {
                        "id": "gate",
                        "description": "Gate.",
                        "blocking": True,
                    }
                ],
            )
        ],
        "stop_conditions": ["requirements_contradictory"],
    }

    assert "unsupported_agent_role" in _issue_codes(registry, plan)


def _write_agent(
    directory: Path,
    filename: str,
    name: str,
    *,
    tools: str | None = None,
) -> None:
    lines = [
        "---",
        f"name: {name}",
        "description: Test role for plan validation.",
        "schema_version: 1",
    ]
    if tools is not None:
        lines.append(f"tools: {tools}")
    lines.extend(["---", "", "Follow the plan.", ""])
    (directory / filename).write_text("\n".join(lines), encoding="utf-8")
