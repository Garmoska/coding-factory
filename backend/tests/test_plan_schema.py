"""Execution Plan schema and semantic validation tests."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from code_factory.agents.registry import AgentRegistry
from code_factory.planner.schema import (
    PlanParseError,
    PlanValidationError,
    parse_plan_json,
    validate_plan,
)
from code_factory.tools.builtin import default_agent_tools
from code_factory.tools.registry import ToolRegistry

_TASK = {
    "jira_issue_key": "ABC-123",
    "jira_issue_summary": "Fix login",
    "repository": "org/repo",
    "task_branch": "feature/ABC-123-fix-login",
}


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
        "description: Test agent for plan validation.",
        "schema_version: 1",
    ]
    if tools is not None:
        lines.append(f"tools: {tools}")
    lines.extend(["---", "", "Follow the Execution Plan.", ""])
    (directory / filename).write_text("\n".join(lines), encoding="utf-8")


@pytest.fixture
def registry(tmp_path: Path) -> AgentRegistry:
    agents = tmp_path / "agents"
    agents.mkdir()
    _write_agent(agents, "planner.md", "PLANNER_AGENT")
    _write_agent(agents, "analyst.md", "ANALYST_AGENT", tools="read_file, search_text")
    _write_agent(
        agents,
        "developer.md",
        "DEVELOPER_AGENT",
        tools="read_file, write_file, search_text",
    )
    _write_agent(agents, "tester.md", "TESTER_AGENT", tools="read_file, search_text")
    _write_agent(agents, "reviewer.md", "REVIEWER_AGENT", tools="read_file, search_text")

    tools = ToolRegistry(workspace_root=tmp_path / "workspaces")
    for tool in default_agent_tools():
        tools.register(tool)
    registry = AgentRegistry(agents, tools=tools, configured_model="deepseek-chat")
    registry.refresh()
    assert registry.errors == ()
    return registry


def valid_plan() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "task": dict(_TASK),
        "agents": [
            {
                "agent_id": "ANALYST_AGENT",
                "order": 1,
                "depends_on": [],
                "tools": ["read_file", "search_text"],
                "inputs": [{"name": "profile", "source": "runtime:code_factory_profile"}],
                "outputs": [{"name": "specification", "kind": "markdown"}],
                "allowed_handoffs": ["DEVELOPER_AGENT"],
                "quality_gates": [
                    {
                        "id": "spec_complete",
                        "description": "The specification is complete.",
                        "blocking": True,
                    }
                ],
                "retry_policy": {
                    "max_attempts": 5,
                    "delays_seconds": [2, 4, 8, 16],
                },
            },
            {
                "agent_id": "DEVELOPER_AGENT",
                "order": 2,
                "depends_on": ["ANALYST_AGENT"],
                "tools": ["read_file", "write_file"],
                "inputs": [
                    {
                        "name": "spec",
                        "source": "agent:ANALYST_AGENT:specification",
                    }
                ],
                "outputs": [
                    {"name": "implementation", "kind": "markdown"},
                    {
                        "name": "result",
                        "kind": "json",
                        "schema": {
                            "type": "object",
                            "properties": {"ok": {"type": "boolean"}},
                        },
                    },
                ],
                "allowed_handoffs": ["TESTER_AGENT"],
                "quality_gates": [
                    {
                        "id": "tests_pass",
                        "description": "Local tests pass.",
                        "blocking": True,
                    }
                ],
                "retry_policy": {
                    "max_attempts": 5,
                    "delays_seconds": [2, 4, 8, 16],
                },
            },
            {
                "agent_id": "TESTER_AGENT",
                "order": 3,
                "depends_on": ["DEVELOPER_AGENT"],
                "tools": ["read_file", "search_text"],
                "inputs": [
                    {
                        "name": "implementation",
                        "source": "agent:DEVELOPER_AGENT:implementation",
                    }
                ],
                "outputs": [{"name": "test_report", "kind": "markdown"}],
                "allowed_handoffs": ["DEVELOPER_AGENT"],
                "quality_gates": [
                    {
                        "id": "tests_executed",
                        "description": "Tests were executed.",
                        "blocking": True,
                    }
                ],
                "retry_policy": {
                    "max_attempts": 5,
                    "delays_seconds": [2, 4, 8, 16],
                },
            },
        ],
        "stop_conditions": ["requirements_contradictory"],
        "notes": "Minimal valid plan.",
    }


def _assert_issue(registry: AgentRegistry, plan: dict[str, Any], code: str) -> None:
    with pytest.raises(PlanValidationError) as exc_info:
        validate_plan(plan, expected_task=_TASK, registry=registry)
    assert code in {issue.code for issue in exc_info.value.issues}


def test_valid_plan_is_normalized(registry: AgentRegistry) -> None:
    normalized = validate_plan(valid_plan(), expected_task=_TASK, registry=registry)

    assert normalized["schema_version"] == 1
    assert normalized["task"] == _TASK
    assert [agent["agent_id"] for agent in normalized["agents"]] == [
        "ANALYST_AGENT",
        "DEVELOPER_AGENT",
        "TESTER_AGENT",
    ]
    assert normalized["agents"][0]["tools"] == ["read_file", "search_text"]
    assert normalized["agents"][1]["outputs"][1]["kind"] == "json"
    assert normalized["agents"][2]["allowed_handoffs"] == ["DEVELOPER_AGENT"]


def test_normalization_applies_defaults_and_canonical_ids(
    registry: AgentRegistry,
) -> None:
    plan = valid_plan()
    plan["agents"][0]["agent_id"] = "analyst_agent"
    plan["agents"][1]["agent_id"] = "developer_agent"
    plan["agents"][2]["agent_id"] = "tester_agent"
    plan["agents"][1]["depends_on"] = ["analyst_agent"]
    plan["agents"][2]["depends_on"] = ["developer_agent"]
    plan["agents"][0]["allowed_handoffs"] = ["developer_agent"]
    plan["agents"][1]["inputs"][0]["source"] = "agent:analyst_agent:specification"
    plan["agents"][2]["inputs"][0]["source"] = "agent:developer_agent:implementation"
    del plan["agents"][0]["tools"]
    del plan["agents"][1]["retry_policy"]

    normalized = validate_plan(plan, expected_task=_TASK, registry=registry)

    assert [agent["agent_id"] for agent in normalized["agents"]] == [
        "ANALYST_AGENT",
        "DEVELOPER_AGENT",
        "TESTER_AGENT",
    ]
    assert normalized["agents"][0]["tools"] == ["read_file", "search_text"]
    assert normalized["agents"][1]["retry_policy"] == {
        "max_attempts": 5,
        "delays_seconds": [2, 4, 8, 16],
    }
    assert normalized["agents"][2]["depends_on"] == ["DEVELOPER_AGENT"]
    assert normalized["agents"][1]["inputs"][0]["source"] == ("agent:ANALYST_AGENT:specification")


def test_schema_version_must_be_one(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["schema_version"] = 2
    _assert_issue(registry, plan, "schema_violation")


def test_missing_task_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    del plan["task"]
    _assert_issue(registry, plan, "schema_violation")


def test_task_must_match_the_execution_context(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["task"]["task_branch"] = "feature/other"
    _assert_issue(registry, plan, "task_mismatch")


def test_plan_may_shorten_the_task_summary(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["task"]["jira_issue_summary"] = "Fix login (shortened echo)"

    normalized = validate_plan(plan, expected_task=_TASK, registry=registry)

    assert normalized["task"] == _TASK


def test_long_task_summary_is_normalized_from_the_authoritative_value(
    registry: AgentRegistry,
) -> None:
    expected = {
        **_TASK,
        "jira_issue_summary": "Implement addition. " * 150,
    }
    plan = valid_plan()
    plan["task"]["jira_issue_summary"] = expected["jira_issue_summary"][:300]

    normalized = validate_plan(plan, expected_task=expected, registry=registry)

    assert normalized["task"] == expected


def test_planner_may_echo_a_long_grounded_task_summary(registry: AgentRegistry) -> None:
    long_summary = ("Grounding fact sentence. " * 200).strip()
    assert len(long_summary) > 4000
    expected = {**_TASK, "jira_issue_summary": long_summary}
    plan = valid_plan()
    plan["task"]["jira_issue_summary"] = long_summary

    normalized = validate_plan(plan, expected_task=expected, registry=registry)

    assert normalized["task"] == expected


def test_at_least_one_agent_is_required(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"] = []
    _assert_issue(registry, plan, "schema_violation")


def test_duplicate_agent_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][1]["agent_id"] = "ANALYST_AGENT"
    _assert_issue(registry, plan, "duplicate_agent")


def test_duplicate_order_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][1]["order"] = 1
    _assert_issue(registry, plan, "duplicate_order")


def test_agents_must_be_in_ascending_order(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["order"] = 3
    plan["agents"][2]["order"] = 1
    _assert_issue(registry, plan, "agent_order_not_ascending")


def test_unknown_agent_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["agent_id"] = "UNKNOWN_AGENT"
    _assert_issue(registry, plan, "unknown_agent")


def test_planner_cannot_select_itself(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["agent_id"] = "PLANNER_AGENT"
    _assert_issue(registry, plan, "planner_not_selectable")


def test_tools_cannot_exceed_the_agent_allowlist(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["tools"] = ["write_file"]
    _assert_issue(registry, plan, "tool_not_allowed")


def test_unknown_dependency_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][1]["depends_on"] = ["UNKNOWN_AGENT"]
    _assert_issue(registry, plan, "unknown_dependency")


def test_self_dependency_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["depends_on"] = ["ANALYST_AGENT"]
    _assert_issue(registry, plan, "self_dependency")


def test_dependency_must_have_lower_order(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["depends_on"] = ["DEVELOPER_AGENT"]
    _assert_issue(registry, plan, "dependency_order")


def test_dependency_cycle_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["depends_on"] = ["DEVELOPER_AGENT"]
    plan["agents"][1]["depends_on"] = ["ANALYST_AGENT"]
    _assert_issue(registry, plan, "dependency_cycle")


def test_unknown_handoff_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["allowed_handoffs"] = ["UNKNOWN_AGENT"]
    _assert_issue(registry, plan, "unknown_handoff")


def test_self_handoff_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["allowed_handoffs"] = ["ANALYST_AGENT"]
    _assert_issue(registry, plan, "self_handoff")


def test_missing_outputs_are_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    del plan["agents"][0]["outputs"]
    _assert_issue(registry, plan, "schema_violation")


def test_duplicate_outputs_are_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["outputs"].append({"name": "specification", "kind": "markdown"})
    _assert_issue(registry, plan, "duplicate_output")


def test_invalid_json_output_schema_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][1]["outputs"][1]["schema"] = {"type": 123}
    _assert_issue(registry, plan, "invalid_output_schema")


def test_markdown_output_cannot_declare_a_schema(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["outputs"][0]["schema"] = {"type": "object"}
    _assert_issue(registry, plan, "unexpected_output_schema")


def test_unknown_runtime_input_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["inputs"][0]["source"] = "runtime:nope"
    _assert_issue(registry, plan, "unknown_runtime_input")


def test_invalid_input_source_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["inputs"][0]["source"] = "somewhere"
    _assert_issue(registry, plan, "invalid_input_source")


def test_input_cannot_reference_a_later_agent(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["inputs"].append(
        {"name": "impl", "source": "agent:DEVELOPER_AGENT:implementation"}
    )
    _assert_issue(registry, plan, "input_forward_reference")


def test_input_must_reference_an_existing_output(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][1]["inputs"][0]["source"] = "agent:ANALYST_AGENT:missing"
    _assert_issue(registry, plan, "unknown_input_output")


def test_duplicate_inputs_are_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["inputs"].append({"name": "profile", "source": "runtime:repository"})
    _assert_issue(registry, plan, "duplicate_input")


def test_duplicate_quality_gate_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["quality_gates"].append(
        {
            "id": "spec_complete",
            "description": "Duplicate.",
            "blocking": True,
        }
    )
    _assert_issue(registry, plan, "duplicate_quality_gate")


def test_at_least_one_blocking_quality_gate_is_required(
    registry: AgentRegistry,
) -> None:
    plan = valid_plan()
    for agent in plan["agents"]:
        for gate in agent["quality_gates"]:
            gate["blocking"] = False
    _assert_issue(registry, plan, "no_blocking_quality_gate")


def test_blank_stop_condition_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["stop_conditions"] = ["   "]
    _assert_issue(registry, plan, "blank_stop_condition")


def test_empty_stop_conditions_are_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["stop_conditions"] = []
    _assert_issue(registry, plan, "schema_violation")


def test_invalid_retry_policy_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["agents"][0]["retry_policy"] = {
        "max_attempts": 3,
        "delays_seconds": [2, 4, 8],
    }
    _assert_issue(registry, plan, "invalid_retry_policy")


def test_oversized_plan_is_rejected(registry: AgentRegistry) -> None:
    plan = valid_plan()
    plan["stop_conditions"] = [f"condition-{index}-" + ("x" * 200) for index in range(1200)]
    _assert_issue(registry, plan, "plan_too_large")


def test_valid_plan_is_not_mutated(registry: AgentRegistry) -> None:
    plan = valid_plan()
    original = copy.deepcopy(plan)

    validate_plan(plan, expected_task=_TASK, registry=registry)

    assert plan == original


def test_parse_plan_json_accepts_fenced_json() -> None:
    assert parse_plan_json('```json\n{"schema_version": 1}\n```') == {"schema_version": 1}


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (None, "plan_empty_output"),
        ("not json", "plan_not_json"),
        ('["array"]', "plan_not_json"),
        ("{broken", "plan_not_json"),
    ],
)
def test_parse_plan_json_rejects_invalid_output(content: str | None, code: str) -> None:
    with pytest.raises(PlanParseError) as exc_info:
        parse_plan_json(content)
    assert exc_info.value.code == code
