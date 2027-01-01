"""MVP engineering role IDs, tool policies, and ordering invariants.

The Agent Registry stays generic: it can load any native Claude Code definition.
Code Factory's Phase 7 workflow, however, only executes the approved MVP roles
and only with the tool capabilities each role is allowed to hold. These checks
are Runtime-owned; an agent definition can never widen its own boundary.
"""

from __future__ import annotations

from dataclasses import dataclass

from .definition import AgentDefinition

ANALYST_AGENT_ID = "ANALYST_AGENT"
CODEBASE_ANALYST_AGENT_ID = "CODEBASE_ANALYST_AGENT"
DEVELOPER_AGENT_ID = "DEVELOPER_AGENT"
TESTER_AGENT_ID = "TESTER_AGENT"
REVIEWER_AGENT_ID = "REVIEWER_AGENT"
E2E_TESTER_AGENT_ID = "E2E_TESTER_AGENT"

CONFIGURATION_INSPECT_TOOL_NAMES: frozenset[str] = frozenset({"inspect_configuration"})
CONFIGURATION_REQUEST_TOOL_NAMES: frozenset[str] = frozenset({"request_configuration"})

READ_ONLY_TOOL_NAMES: frozenset[str] = (
    frozenset({"list_files", "read_file", "search_text"}) | CONFIGURATION_INSPECT_TOOL_NAMES
)
SOURCE_WRITE_TOOL_NAMES: frozenset[str] = frozenset({"write_file"})
TEST_WRITE_TOOL_NAMES: frozenset[str] = frozenset({"write_test_file"})
SOURCE_DELETE_TOOL_NAMES: frozenset[str] = frozenset({"delete_file"})
TEST_DELETE_TOOL_NAMES: frozenset[str] = frozenset({"delete_file"})
COMMAND_TOOL_NAMES: frozenset[str] = frozenset({"run_command"})

WRITE_OR_COMMAND_TOOL_NAMES: frozenset[str] = (
    SOURCE_WRITE_TOOL_NAMES
    | TEST_WRITE_TOOL_NAMES
    | SOURCE_DELETE_TOOL_NAMES
    | COMMAND_TOOL_NAMES
    | CONFIGURATION_REQUEST_TOOL_NAMES
)


@dataclass(frozen=True)
class RolePolicy:
    """The executable capability boundary for one MVP role."""

    agent_id: str
    allowed_tool_names: frozenset[str]
    read_only: bool = False
    may_edit_production_code: bool = False
    may_edit_test_code: bool = False
    may_run_commands: bool = False


ROLE_POLICIES: dict[str, RolePolicy] = {
    ANALYST_AGENT_ID.casefold(): RolePolicy(
        agent_id=ANALYST_AGENT_ID,
        allowed_tool_names=READ_ONLY_TOOL_NAMES,
        read_only=True,
    ),
    CODEBASE_ANALYST_AGENT_ID.casefold(): RolePolicy(
        agent_id=CODEBASE_ANALYST_AGENT_ID,
        allowed_tool_names=READ_ONLY_TOOL_NAMES,
        read_only=True,
    ),
    DEVELOPER_AGENT_ID.casefold(): RolePolicy(
        agent_id=DEVELOPER_AGENT_ID,
        allowed_tool_names=(
            READ_ONLY_TOOL_NAMES
            | SOURCE_WRITE_TOOL_NAMES
            | SOURCE_DELETE_TOOL_NAMES
            | COMMAND_TOOL_NAMES
            | CONFIGURATION_REQUEST_TOOL_NAMES
        ),
        may_edit_production_code=True,
        may_edit_test_code=True,
        may_run_commands=True,
    ),
    TESTER_AGENT_ID.casefold(): RolePolicy(
        agent_id=TESTER_AGENT_ID,
        allowed_tool_names=(
            READ_ONLY_TOOL_NAMES
            | TEST_WRITE_TOOL_NAMES
            | TEST_DELETE_TOOL_NAMES
            | COMMAND_TOOL_NAMES
            | CONFIGURATION_REQUEST_TOOL_NAMES
        ),
        may_edit_test_code=True,
        may_run_commands=True,
    ),
    REVIEWER_AGENT_ID.casefold(): RolePolicy(
        agent_id=REVIEWER_AGENT_ID,
        allowed_tool_names=READ_ONLY_TOOL_NAMES,
        read_only=True,
    ),
    E2E_TESTER_AGENT_ID.casefold(): RolePolicy(
        agent_id=E2E_TESTER_AGENT_ID,
        allowed_tool_names=(
            READ_ONLY_TOOL_NAMES
            | TEST_WRITE_TOOL_NAMES
            | TEST_DELETE_TOOL_NAMES
            | COMMAND_TOOL_NAMES
            | CONFIGURATION_REQUEST_TOOL_NAMES
        ),
        may_edit_test_code=True,
        may_run_commands=True,
    ),
}

EXECUTABLE_ROLE_IDS: frozenset[str] = frozenset(
    policy.agent_id for policy in ROLE_POLICIES.values()
)

# The first role must have a lower order than the second role when both are
# planned. These are MVP workflow invariants, not a required technology stack.
ROLE_ORDER_CONSTRAINTS: tuple[tuple[str, str], ...] = (
    (ANALYST_AGENT_ID, DEVELOPER_AGENT_ID),
    (CODEBASE_ANALYST_AGENT_ID, DEVELOPER_AGENT_ID),
    (DEVELOPER_AGENT_ID, TESTER_AGENT_ID),
    (DEVELOPER_AGENT_ID, E2E_TESTER_AGENT_ID),
    (DEVELOPER_AGENT_ID, REVIEWER_AGENT_ID),
    (TESTER_AGENT_ID, E2E_TESTER_AGENT_ID),
    (TESTER_AGENT_ID, REVIEWER_AGENT_ID),
)


class RolePolicyError(Exception):
    """An agent definition or effective plan exceeds its role boundary."""

    def __init__(self, message: str, *, code: str = "role_policy_violation") -> None:
        self.message = message
        self.code = code
        super().__init__(message)


def is_supported_role(agent_id: str) -> bool:
    return agent_id.casefold() in ROLE_POLICIES


def policy_for(agent_id: str) -> RolePolicy:
    policy = ROLE_POLICIES.get(agent_id.casefold())
    if policy is None:
        raise RolePolicyError(
            f"Agent {agent_id!r} is not an approved MVP engineering role.",
            code="unsupported_agent_role",
        )
    return policy


def validate_role_definition(definition: AgentDefinition) -> RolePolicy:
    """Reject a definition whose full allowlist exceeds its role policy."""
    policy = policy_for(definition.agent_id)
    unknown = sorted(set(definition.tools) - policy.allowed_tool_names)
    if unknown:
        raise RolePolicyError(
            f"Agent {definition.agent_id!r} lists tools outside its role policy: "
            + ", ".join(unknown)
            + "."
        )
    if policy.read_only and any(tool in WRITE_OR_COMMAND_TOOL_NAMES for tool in definition.tools):
        raise RolePolicyError(
            f"Agent {definition.agent_id!r} is read-only and may not hold write or command tools."
        )
    return policy


def validate_role_tools(definition: AgentDefinition, tools: tuple[str, ...]) -> RolePolicy:
    """Reject effective plan tools that exceed the role or the definition."""
    policy = validate_role_definition(definition)
    unknown = sorted(set(tools) - policy.allowed_tool_names)
    if unknown:
        raise RolePolicyError(
            f"Agent {definition.agent_id!r} was granted tools outside its role "
            "policy: " + ", ".join(unknown) + "."
        )
    not_defined = sorted(set(tools) - set(definition.tools))
    if not_defined:
        raise RolePolicyError(
            f"Agent {definition.agent_id!r} was granted tools absent from its "
            "definition: " + ", ".join(not_defined) + "."
        )
    return policy


__all__ = [
    "ANALYST_AGENT_ID",
    "CODEBASE_ANALYST_AGENT_ID",
    "COMMAND_TOOL_NAMES",
    "CONFIGURATION_INSPECT_TOOL_NAMES",
    "CONFIGURATION_REQUEST_TOOL_NAMES",
    "DEVELOPER_AGENT_ID",
    "E2E_TESTER_AGENT_ID",
    "EXECUTABLE_ROLE_IDS",
    "READ_ONLY_TOOL_NAMES",
    "REVIEWER_AGENT_ID",
    "SOURCE_DELETE_TOOL_NAMES",
    "TEST_DELETE_TOOL_NAMES",
    "ROLE_ORDER_CONSTRAINTS",
    "ROLE_POLICIES",
    "RolePolicy",
    "RolePolicyError",
    "SOURCE_WRITE_TOOL_NAMES",
    "TESTER_AGENT_ID",
    "TEST_WRITE_TOOL_NAMES",
    "WRITE_OR_COMMAND_TOOL_NAMES",
    "is_supported_role",
    "policy_for",
    "validate_role_definition",
    "validate_role_tools",
]
