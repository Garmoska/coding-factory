"""Agent Registry loading only native Claude Code agent files."""

from __future__ import annotations

import logging
from pathlib import Path

from ..tools.base import ToolError
from ..tools.registry import ToolRegistry
from .definition import AgentDefinition, AgentDefinitionError, parse_agent_file

logger = logging.getLogger(__name__)


class AgentRegistry:
    """Load ``.claude/agents/*.md`` definitions and validate their contracts.

    Invalid definitions are reported and excluded; a missing agents directory
    yields an empty registry. Neither prevents the server from starting.
    """

    def __init__(
        self,
        agents_root: Path,
        *,
        tools: ToolRegistry,
        configured_model: str,
    ) -> None:
        self._agents_root = agents_root.expanduser()
        self._tools = tools
        self._configured_model = configured_model
        self._agents: dict[str, AgentDefinition] = {}
        self._errors: list[AgentDefinitionError] = []

    def refresh(self) -> None:
        """Reload the directory; existing state is replaced atomically."""
        agents: dict[str, AgentDefinition] = {}
        errors: list[AgentDefinitionError] = []

        if not self._agents_root.exists():
            errors.append(
                AgentDefinitionError(
                    self._agents_root,
                    "Agents directory was not found; the registry is empty.",
                )
            )
            self._agents, self._errors = agents, errors
            logger.warning(
                "agent_registry_empty",
                extra={"context": {"reason": "agents_directory_missing"}},
            )
            return
        if not self._agents_root.is_dir():
            errors.append(
                AgentDefinitionError(self._agents_root, "Agents path is not a directory.")
            )
            self._agents, self._errors = agents, errors
            return

        for path in sorted(self._agents_root.glob("*.md")):
            try:
                definition = parse_agent_file(path, configured_model=self._configured_model)
            except AgentDefinitionError as exc:
                errors.append(exc)
                logger.warning(
                    "agent_definition_invalid",
                    extra={
                        "context": {
                            "file": path.name,
                            "agent_id": exc.agent_id,
                            "reason": exc.message,
                        }
                    },
                )
                continue

            key = definition.agent_id.casefold()
            if key in agents:
                errors.append(
                    AgentDefinitionError(
                        path,
                        f"Duplicate agent ID {definition.agent_id!r}.",
                        agent_id=definition.agent_id,
                    )
                )
                continue
            try:
                validated_tools = self._tools.validate_agent_tools(
                    definition.agent_id, definition.tools
                )
            except ToolError as exc:
                errors.append(
                    AgentDefinitionError(
                        path,
                        exc.message,
                        agent_id=definition.agent_id,
                    )
                )
                logger.warning(
                    "agent_tool_contract_invalid",
                    extra={
                        "context": {
                            "file": path.name,
                            "agent_id": definition.agent_id,
                            "reason": exc.message,
                        }
                    },
                )
                continue
            if validated_tools != definition.tools:
                definition = AgentDefinition(
                    agent_id=definition.agent_id,
                    description=definition.description,
                    instructions=definition.instructions,
                    tools=validated_tools,
                    model=definition.model,
                    source_path=definition.source_path,
                    schema_version=definition.schema_version,
                )
            agents[key] = definition

        self._agents, self._errors = agents, errors
        logger.info(
            "agent_registry_loaded",
            extra={
                "context": {
                    "agents": len(agents),
                    "invalid": len(errors),
                }
            },
        )

    def get(self, agent_id: str) -> AgentDefinition | None:
        return self._agents.get(agent_id.casefold())

    def require(self, agent_id: str) -> AgentDefinition:
        definition = self.get(agent_id)
        if definition is None:
            raise KeyError(f"Agent {agent_id!r} is not available in the Agent Registry.")
        return definition

    def list(self) -> list[AgentDefinition]:
        return sorted(self._agents.values(), key=lambda item: item.agent_id.casefold())

    @property
    def agent_ids(self) -> tuple[str, ...]:
        return tuple(agent.agent_id for agent in self.list())

    @property
    def errors(self) -> tuple[AgentDefinitionError, ...]:
        return tuple(self._errors)

    def __len__(self) -> int:
        return len(self._agents)
