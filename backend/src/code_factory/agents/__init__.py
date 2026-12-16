"""Claude Code agent definitions, the Agent Registry, and MVP role policies."""

from .definition import (
    AGENT_SCHEMA_VERSION,
    AgentDefinition,
    AgentDefinitionError,
    parse_agent_file,
)
from .registry import AgentRegistry
from .roles import (
    ANALYST_AGENT_ID,
    CODEBASE_ANALYST_AGENT_ID,
    DEVELOPER_AGENT_ID,
    E2E_TESTER_AGENT_ID,
    EXECUTABLE_ROLE_IDS,
    REVIEWER_AGENT_ID,
    ROLE_ORDER_CONSTRAINTS,
    ROLE_POLICIES,
    TESTER_AGENT_ID,
    RolePolicy,
    RolePolicyError,
    is_supported_role,
    policy_for,
    validate_role_definition,
    validate_role_tools,
)

__all__ = [
    "AGENT_SCHEMA_VERSION",
    "ANALYST_AGENT_ID",
    "AgentDefinition",
    "AgentDefinitionError",
    "AgentRegistry",
    "CODEBASE_ANALYST_AGENT_ID",
    "DEVELOPER_AGENT_ID",
    "E2E_TESTER_AGENT_ID",
    "EXECUTABLE_ROLE_IDS",
    "REVIEWER_AGENT_ID",
    "ROLE_ORDER_CONSTRAINTS",
    "ROLE_POLICIES",
    "RolePolicy",
    "RolePolicyError",
    "TESTER_AGENT_ID",
    "is_supported_role",
    "parse_agent_file",
    "policy_for",
    "validate_role_definition",
    "validate_role_tools",
]
