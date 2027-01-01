"""Versioned Execution Plan JSON Schema and semantic validation.

Schema v1 is the contract the Planner must satisfy. Structural validation uses
Draft 2020-12; semantic validation resolves agents/tools against the Agent
Registry and checks the plan graph, inputs, outputs, gates, stop conditions, and
retry policies. Valid plans are normalized to canonical agent IDs and effective
settings before persistence.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from ..agents.registry import AgentRegistry
from ..agents.roles import (
    DEVELOPER_AGENT_ID,
    REVIEWER_AGENT_ID,
    ROLE_ORDER_CONSTRAINTS,
    is_supported_role,
)

EXECUTION_PLAN_SCHEMA_VERSION = 1
PLANNER_AGENT_ID = "PLANNER_AGENT"
RETRY_DELAYS_SECONDS = (2, 4, 8, 16)
DEFAULT_RETRY_POLICY: dict[str, Any] = {
    "max_attempts": 5,
    "delays_seconds": list(RETRY_DELAYS_SECONDS),
}
RUNTIME_INPUTS = frozenset(
    {
        "code_factory_profile",
        "jira_issue",
        "repository",
        "execution_context",
    }
)
MAX_PLAN_CHARS = 200_000
MAX_ISSUES = 50

_AGENT_ID_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$"
_GATE_ID_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$"
_AGENT_SOURCE_PATTERN = re.compile(r"^agent:([^:]+):([^:]+)$")

EXECUTION_PLAN_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Code Factory Execution Plan v1",
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "task", "agents", "stop_conditions"],
    "properties": {
        "schema_version": {"const": EXECUTION_PLAN_SCHEMA_VERSION},
        "task": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "jira_issue_key",
                "jira_issue_summary",
                "repository",
                "task_branch",
            ],
            "properties": {
                "jira_issue_key": {"type": "string", "minLength": 1, "maxLength": 80},
                # The Runtime may compose this from the Jira summary and
                # description; the plan is normalized to the authoritative
                # value, so the Planner may shorten its echo. The bound leaves
                # headroom over the Runtime task-text budget (16000) so an
                # exact copy of a long grounded ticket is never rejected.
                "jira_issue_summary": {
                    "type": ["string", "null"],
                    "maxLength": 20000,
                },
                "repository": {"type": "string", "minLength": 1, "maxLength": 201},
                "task_branch": {"type": "string", "minLength": 1, "maxLength": 255},
            },
        },
        "agents": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["agent_id", "order", "outputs"],
                "properties": {
                    "agent_id": {"type": "string", "pattern": _AGENT_ID_PATTERN},
                    "order": {"type": "integer", "minimum": 1, "maximum": 10_000},
                    "depends_on": {
                        "type": "array",
                        "items": {"type": "string"},
                        "uniqueItems": True,
                    },
                    "tools": {
                        "type": "array",
                        "items": {"type": "string"},
                        "uniqueItems": True,
                    },
                    "inputs": {
                        "type": "array",
                        "items": {"$ref": "#/$defs/input"},
                    },
                    "outputs": {
                        "type": "array",
                        "minItems": 1,
                        "items": {"$ref": "#/$defs/output"},
                    },
                    "allowed_handoffs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "uniqueItems": True,
                    },
                    "quality_gates": {
                        "type": "array",
                        "items": {"$ref": "#/$defs/quality_gate"},
                    },
                    "retry_policy": {"$ref": "#/$defs/retry_policy"},
                },
            },
        },
        "stop_conditions": {
            "type": "array",
            "minItems": 1,
            "uniqueItems": True,
            "items": {"type": "string", "minLength": 1, "maxLength": 500},
        },
        "notes": {"type": "string", "maxLength": 2000},
    },
    "$defs": {
        "input": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "source"],
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 100},
                "source": {"type": "string", "minLength": 1, "maxLength": 200},
            },
        },
        "output": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "kind"],
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 100},
                "kind": {"enum": ["markdown", "json"]},
                "schema": {"type": "object"},
            },
        },
        "quality_gate": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "description", "blocking"],
            "properties": {
                "id": {"type": "string", "pattern": _GATE_ID_PATTERN},
                "description": {"type": "string", "minLength": 1, "maxLength": 500},
                "blocking": {"type": "boolean"},
            },
        },
        "retry_policy": {
            "type": "object",
            "additionalProperties": False,
            "required": ["max_attempts", "delays_seconds"],
            "properties": {
                "max_attempts": {"type": "integer", "minimum": 1, "maximum": 5},
                "delays_seconds": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1, "maximum": 60},
                    "maxItems": 4,
                },
            },
        },
    },
}


class PlanParseError(Exception):
    """The Planner output is not a single JSON object."""

    def __init__(self, message: str, *, code: str = "plan_not_json") -> None:
        self.message = message
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class PlanValidationIssue:
    """One structured, audit-safe validation failure."""

    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "path": self.path, "message": self.message}


class PlanValidationError(Exception):
    """The plan failed structural or semantic validation."""

    code = "plan_invalid"

    def __init__(self, issues: list[PlanValidationIssue]) -> None:
        self.issues = list(issues)
        super().__init__("The Execution Plan is invalid.")


def parse_plan_json(content: str | None) -> dict[str, Any]:
    """Parse exactly one JSON object; fenced JSON is accepted."""
    if content is None or not content.strip():
        raise PlanParseError("The Planner returned no output.", code="plan_empty_output")
    text = content.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    if not text.startswith("{"):
        raise PlanParseError("The Planner output is not a JSON object.")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PlanParseError("The Planner output is not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise PlanParseError("The Planner output is not a JSON object.")
    return payload


def validate_plan(
    plan: dict[str, Any],
    *,
    expected_task: Mapping[str, Any],
    registry: AgentRegistry,
) -> dict[str, Any]:
    """Validate and normalize a plan for the execution context."""
    try:
        encoded = json.dumps(plan, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise PlanValidationError(
            [PlanValidationIssue("schema_violation", "$", "The plan is not JSON-serializable.")]
        ) from exc
    if len(encoded) > MAX_PLAN_CHARS:
        raise PlanValidationError(
            [
                PlanValidationIssue(
                    "plan_too_large",
                    "$",
                    f"The plan exceeds {MAX_PLAN_CHARS} characters.",
                )
            ]
        )

    structural_issues = _structural_issues(plan)
    if structural_issues:
        raise PlanValidationError(structural_issues)

    issues: list[PlanValidationIssue] = []
    _validate_task(plan, expected_task, issues)
    canonical_agents, by_id, blocking_gate_count = _canonical_agents(plan, registry, issues)
    _validate_references(canonical_agents, by_id, registry, issues)
    _validate_quality_gates(canonical_agents, blocking_gate_count, issues)
    _validate_role_invariants(canonical_agents, issues)
    _validate_stop_conditions(plan, issues)
    if issues:
        raise PlanValidationError(issues[:MAX_ISSUES])

    normalized = {
        "schema_version": EXECUTION_PLAN_SCHEMA_VERSION,
        "task": dict(expected_task),
        "agents": sorted(canonical_agents, key=lambda item: item["order"]),
        "stop_conditions": list(plan["stop_conditions"]),
    }
    if "notes" in plan:
        normalized["notes"] = plan["notes"]
    return normalized


def _structural_issues(plan: dict[str, Any]) -> list[PlanValidationIssue]:
    validator = Draft202012Validator(EXECUTION_PLAN_SCHEMA)
    errors = sorted(validator.iter_errors(plan), key=lambda item: list(item.absolute_path))
    issues: list[PlanValidationIssue] = []
    for error in errors[:MAX_ISSUES]:
        path = "$"
        for part in error.absolute_path:
            path += f".{part}" if isinstance(part, str) else f"[{part}]"
        issues.append(
            PlanValidationIssue(
                "schema_violation",
                path,
                f"{error.validator!r} constraint failed.",
            )
        )
    return issues


def _validate_task(
    plan: dict[str, Any],
    expected_task: Mapping[str, Any],
    issues: list[PlanValidationIssue],
) -> None:
    task = plan["task"]
    # Identifiers are strict: the Planner may not redirect the work. The
    # summary is runtime-owned (it can be a long Jira description) and the
    # normalized plan always takes the authoritative value, so a shortened or
    # reformatted echo is not an error.
    for key in ("jira_issue_key", "repository", "task_branch"):
        if task.get(key) != expected_task.get(key):
            issues.append(
                PlanValidationIssue(
                    "task_mismatch",
                    f"$.task.{key}",
                    "The plan must copy the authoritative task identifier exactly.",
                )
            )


def _canonical_agents(
    plan: dict[str, Any],
    registry: AgentRegistry,
    issues: list[PlanValidationIssue],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], int]:
    canonical_agents: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    orders: dict[int, str] = {}
    previous_order = 0
    blocking_gate_count = 0

    for index, agent in enumerate(plan["agents"]):
        path = f"$.agents[{index}]"
        raw_id = agent["agent_id"]
        definition = registry.get(raw_id)
        if definition is None:
            issues.append(
                PlanValidationIssue(
                    "unknown_agent",
                    f"{path}.agent_id",
                    f"Agent {raw_id!r} is not available in the Agent Registry.",
                )
            )
            continue
        if definition.agent_id.casefold() == PLANNER_AGENT_ID.casefold():
            issues.append(
                PlanValidationIssue(
                    "planner_not_selectable",
                    f"{path}.agent_id",
                    "The Planner cannot select itself as an execution agent.",
                )
            )
            continue
        if not is_supported_role(definition.agent_id):
            issues.append(
                PlanValidationIssue(
                    "unsupported_agent_role",
                    f"{path}.agent_id",
                    f"Agent {raw_id!r} is not an approved MVP engineering role.",
                )
            )
            continue
        key = definition.agent_id.casefold()
        if key in by_id:
            issues.append(
                PlanValidationIssue(
                    "duplicate_agent",
                    f"{path}.agent_id",
                    f"Agent {definition.agent_id!r} appears more than once.",
                )
            )
            continue
        order = agent["order"]
        if order in orders:
            issues.append(
                PlanValidationIssue(
                    "duplicate_order",
                    f"{path}.order",
                    f"Order {order} is already used by {orders[order]!r}.",
                )
            )
        if order <= previous_order:
            issues.append(
                PlanValidationIssue(
                    "agent_order_not_ascending",
                    f"{path}.order",
                    "Agents must be listed in ascending order.",
                )
            )
        previous_order = max(previous_order, order)
        orders.setdefault(order, definition.agent_id)

        tools = _effective_tools(agent, definition, path, issues)
        outputs = _validate_outputs(agent, path, issues)
        gates = _canonical_gates(agent, path, issues)
        blocking_gate_count += sum(1 for gate in gates if gate["blocking"])
        retry_policy = _retry_policy(agent, path, issues)

        canonical = {
            "agent_id": definition.agent_id,
            "order": order,
            "depends_on": list(agent.get("depends_on", [])),
            "tools": tools,
            "inputs": list(agent.get("inputs", [])),
            "outputs": outputs,
            "allowed_handoffs": list(agent.get("allowed_handoffs", [])),
            "quality_gates": gates,
            "retry_policy": retry_policy,
        }
        canonical_agents.append(canonical)
        by_id[key] = canonical

    return canonical_agents, by_id, blocking_gate_count


def _effective_tools(
    agent: dict[str, Any],
    definition: Any,
    path: str,
    issues: list[PlanValidationIssue],
) -> list[str]:
    requested = agent.get("tools")
    if requested is None:
        return list(definition.tools)
    tools: list[str] = []
    for tool in requested:
        if tool not in definition.tools:
            issues.append(
                PlanValidationIssue(
                    "tool_not_allowed",
                    f"{path}.tools",
                    f"Tool {tool!r} is not in the agent definition's allowlist.",
                )
            )
            continue
        if tool not in tools:
            tools.append(tool)
    return tools


def _validate_outputs(
    agent: dict[str, Any],
    path: str,
    issues: list[PlanValidationIssue],
) -> list[dict[str, Any]]:
    outputs: list[dict[str, Any]] = []
    names: set[str] = set()
    for output_index, output in enumerate(agent["outputs"]):
        output_path = f"{path}.outputs[{output_index}]"
        name = output["name"]
        if name in names:
            issues.append(
                PlanValidationIssue(
                    "duplicate_output",
                    f"{output_path}.name",
                    f"Output {name!r} is declared more than once.",
                )
            )
            continue
        names.add(name)
        kind = output["kind"]
        if kind == "json":
            schema = output.get("schema")
            if schema is None:
                issues.append(
                    PlanValidationIssue(
                        "missing_output_schema",
                        f"{output_path}.schema",
                        "A JSON output requires a schema.",
                    )
                )
            else:
                try:
                    Draft202012Validator.check_schema(schema)
                except SchemaError:
                    issues.append(
                        PlanValidationIssue(
                            "invalid_output_schema",
                            f"{output_path}.schema",
                            "The output schema is not a valid Draft 2020-12 schema.",
                        )
                    )
        elif "schema" in output:
            issues.append(
                PlanValidationIssue(
                    "unexpected_output_schema",
                    f"{output_path}.schema",
                    "Only JSON outputs may declare a schema.",
                )
            )
        outputs.append(dict(output))
    return outputs


def _canonical_gates(
    agent: dict[str, Any],
    path: str,
    issues: list[PlanValidationIssue],
) -> list[dict[str, Any]]:
    gates: list[dict[str, Any]] = []
    ids: set[str] = set()
    for gate_index, gate in enumerate(agent.get("quality_gates", [])):
        gate_path = f"{path}.quality_gates[{gate_index}]"
        key = gate["id"].casefold()
        if key in ids:
            issues.append(
                PlanValidationIssue(
                    "duplicate_quality_gate",
                    f"{gate_path}.id",
                    f"Quality gate {gate['id']!r} is declared more than once.",
                )
            )
            continue
        ids.add(key)
        gates.append(dict(gate))
    return gates


def _retry_policy(
    agent: dict[str, Any],
    path: str,
    issues: list[PlanValidationIssue],
) -> dict[str, Any]:
    policy = agent.get("retry_policy")
    if policy is None:
        return {
            "max_attempts": DEFAULT_RETRY_POLICY["max_attempts"],
            "delays_seconds": list(DEFAULT_RETRY_POLICY["delays_seconds"]),
        }
    max_attempts = policy["max_attempts"]
    delays = policy["delays_seconds"]
    expected = list(RETRY_DELAYS_SECONDS[: max_attempts - 1])
    if delays != expected:
        issues.append(
            PlanValidationIssue(
                "invalid_retry_policy",
                f"{path}.retry_policy",
                "Delays must be the 2/4/8/16-second prefix for max_attempts.",
            )
        )
    return {"max_attempts": max_attempts, "delays_seconds": list(delays)}


def _validate_references(
    canonical_agents: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    registry: AgentRegistry,
    issues: list[PlanValidationIssue],
) -> None:
    order_by_key = {agent["agent_id"].casefold(): agent["order"] for agent in canonical_agents}
    outputs_by_key = {
        agent["agent_id"].casefold(): {item["name"] for item in agent["outputs"]}
        for agent in canonical_agents
    }
    dependency_graph: dict[str, list[str]] = {}

    for index, agent in enumerate(canonical_agents):
        path = f"$.agents[{index}]"
        key = agent["agent_id"].casefold()

        dependencies: list[str] = []
        graph_edges: list[str] = []
        for raw_dep in agent["depends_on"]:
            definition = registry.get(raw_dep)
            if definition is None or definition.agent_id.casefold() not in by_id:
                issues.append(
                    PlanValidationIssue(
                        "unknown_dependency",
                        f"{path}.depends_on",
                        f"Dependency {raw_dep!r} is not a planned agent.",
                    )
                )
                continue
            dep_key = definition.agent_id.casefold()
            if dep_key == key:
                issues.append(
                    PlanValidationIssue(
                        "self_dependency",
                        f"{path}.depends_on",
                        "An agent cannot depend on itself.",
                    )
                )
                continue
            graph_edges.append(dep_key)
            if order_by_key[dep_key] >= agent["order"]:
                issues.append(
                    PlanValidationIssue(
                        "dependency_order",
                        f"{path}.depends_on",
                        "A dependency must have a lower order.",
                    )
                )
                continue
            dependency_id = definition.agent_id
            if dependency_id not in dependencies:
                dependencies.append(dependency_id)
        agent["depends_on"] = dependencies
        dependency_graph[key] = graph_edges

        handoffs: list[str] = []
        for raw_target in agent["allowed_handoffs"]:
            definition = registry.get(raw_target)
            if definition is None or definition.agent_id.casefold() not in by_id:
                issues.append(
                    PlanValidationIssue(
                        "unknown_handoff",
                        f"{path}.allowed_handoffs",
                        f"Handoff target {raw_target!r} is not a planned agent.",
                    )
                )
                continue
            target_key = definition.agent_id.casefold()
            if target_key == key:
                issues.append(
                    PlanValidationIssue(
                        "self_handoff",
                        f"{path}.allowed_handoffs",
                        "An agent cannot hand off to itself.",
                    )
                )
                continue
            target_id = definition.agent_id
            if target_id not in handoffs:
                handoffs.append(target_id)
        agent["allowed_handoffs"] = handoffs

        inputs: list[dict[str, Any]] = []
        input_names: set[str] = set()
        for input_index, item in enumerate(agent["inputs"]):
            input_path = f"{path}.inputs[{input_index}]"
            name = item["name"]
            if name in input_names:
                issues.append(
                    PlanValidationIssue(
                        "duplicate_input",
                        f"{input_path}.name",
                        f"Input {name!r} is declared more than once.",
                    )
                )
                continue
            input_names.add(name)
            source = item["source"]
            if source.startswith("runtime:"):
                artifact = source.removeprefix("runtime:")
                if artifact not in RUNTIME_INPUTS:
                    issues.append(
                        PlanValidationIssue(
                            "unknown_runtime_input",
                            f"{input_path}.source",
                            f"Runtime artifact {artifact!r} is not available.",
                        )
                    )
                else:
                    inputs.append(dict(item))
                continue
            match = _AGENT_SOURCE_PATTERN.fullmatch(source)
            if match is None:
                issues.append(
                    PlanValidationIssue(
                        "invalid_input_source",
                        f"{input_path}.source",
                        "Inputs must use runtime:<name> or agent:<id>:<output>.",
                    )
                )
                continue
            producer_ref, output_name = match.group(1), match.group(2)
            producer = registry.get(producer_ref)
            if producer is None or producer.agent_id.casefold() not in by_id:
                issues.append(
                    PlanValidationIssue(
                        "unknown_input_producer",
                        f"{input_path}.source",
                        f"Input producer {producer_ref!r} is not a planned agent.",
                    )
                )
                continue
            producer_key = producer.agent_id.casefold()
            if producer_key == key:
                issues.append(
                    PlanValidationIssue(
                        "self_input",
                        f"{input_path}.source",
                        "An agent cannot consume its own output as an input.",
                    )
                )
                continue
            if order_by_key[producer_key] >= agent["order"]:
                issues.append(
                    PlanValidationIssue(
                        "input_forward_reference",
                        f"{input_path}.source",
                        "An input producer must have a lower order.",
                    )
                )
                continue
            if output_name not in outputs_by_key.get(producer_key, set()):
                issues.append(
                    PlanValidationIssue(
                        "unknown_input_output",
                        f"{input_path}.source",
                        f"Producer {producer.agent_id!r} has no output {output_name!r}.",
                    )
                )
                continue
            inputs.append(
                {
                    "name": name,
                    "source": f"agent:{producer.agent_id}:{output_name}",
                }
            )
        agent["inputs"] = inputs

    _validate_cycles(dependency_graph, issues)


def _validate_cycles(
    graph: dict[str, list[str]],
    issues: list[PlanValidationIssue],
) -> None:
    visited: set[str] = set()
    stack: set[str] = set()

    def visit(node: str) -> bool:
        if node in stack:
            return True
        if node in visited:
            return False
        visited.add(node)
        stack.add(node)
        for dependency in graph.get(node, []):
            if visit(dependency):
                return True
        stack.remove(node)
        return False

    if any(visit(node) for node in graph):
        issues.append(
            PlanValidationIssue(
                "dependency_cycle",
                "$.agents",
                "Dependencies must not contain a cycle.",
            )
        )


def _validate_quality_gates(
    canonical_agents: list[dict[str, Any]],
    blocking_gate_count: int,
    issues: list[PlanValidationIssue],
) -> None:
    if blocking_gate_count == 0:
        issues.append(
            PlanValidationIssue(
                "no_blocking_quality_gate",
                "$.agents",
                "The plan must include at least one blocking quality gate.",
            )
        )
    for index, agent in enumerate(canonical_agents):
        for gate_index, gate in enumerate(agent["quality_gates"]):
            if not gate["description"].strip():
                issues.append(
                    PlanValidationIssue(
                        "invalid_quality_gate",
                        f"$.agents[{index}].quality_gates[{gate_index}].description",
                        "A quality gate description must not be blank.",
                    )
                )


def _validate_role_invariants(
    canonical_agents: list[dict[str, Any]],
    issues: list[PlanValidationIssue],
) -> None:
    """Enforce the MVP workflow ordering and the Review-Fix handoff.

    These are role-level plan invariants, complementing the generic dependency
    and handoff checks. They apply only when both roles are actually selected.
    """
    by_id = {agent["agent_id"].casefold(): agent for agent in canonical_agents}
    for before_id, after_id in ROLE_ORDER_CONSTRAINTS:
        before = by_id.get(before_id.casefold())
        after = by_id.get(after_id.casefold())
        if before is None or after is None:
            continue
        if before["order"] >= after["order"]:
            issues.append(
                PlanValidationIssue(
                    "role_order_invalid",
                    "$.agents",
                    f"{before['agent_id']} must precede {after['agent_id']} when both are planned.",
                )
            )

    reviewer = by_id.get(REVIEWER_AGENT_ID.casefold())
    developer = by_id.get(DEVELOPER_AGENT_ID.casefold())
    if reviewer is not None and developer is not None:
        handoffs = {target.casefold() for target in reviewer["allowed_handoffs"]}
        if DEVELOPER_AGENT_ID.casefold() not in handoffs:
            issues.append(
                PlanValidationIssue(
                    "review_handoff_missing",
                    "$.agents",
                    "The Reviewer must permit a handoff to the Developer for the Review-Fix cycle.",
                )
            )


def _validate_stop_conditions(
    plan: dict[str, Any],
    issues: list[PlanValidationIssue],
) -> None:
    for index, condition in enumerate(plan["stop_conditions"]):
        if not condition.strip():
            issues.append(
                PlanValidationIssue(
                    "blank_stop_condition",
                    f"$.stop_conditions[{index}]",
                    "A stop condition must not be blank.",
                )
            )


def plan_schema_text() -> str:
    """Return the schema as formatted JSON for the Planner prompt."""
    return json.dumps(EXECUTION_PLAN_SCHEMA, indent=2, ensure_ascii=False)
