"""Claude Code agent definition schema (Markdown + YAML frontmatter).

Schema versioning: the Code Factory Agent Definition schema is version 1.
A definition may carry ``schema_version: 1``; omission means version 1 for
compatibility with native Claude Code files. Unknown keys are tolerated so the
registry does not reject native frontmatter it does not use.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

AGENT_SCHEMA_VERSION = 1
_AGENT_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


class AgentDefinitionError(Exception):
    """One agent definition is invalid; the rest of the registry may stay usable."""

    def __init__(self, path: Path, message: str, *, agent_id: str | None = None) -> None:
        self.path = path
        self.message = message
        self.agent_id = agent_id
        super().__init__(f"{path.name}: {message}")


@dataclass(frozen=True)
class AgentDefinition:
    """A validated Claude Code agent definition."""

    agent_id: str
    description: str
    instructions: str
    tools: tuple[str, ...]
    model: str | None
    source_path: Path
    schema_version: int = AGENT_SCHEMA_VERSION

    @property
    def name(self) -> str:
        return self.agent_id


def parse_agent_file(path: Path, *, configured_model: str) -> AgentDefinition:
    """Parse and validate one ``.claude/agents/*.md`` file."""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise AgentDefinitionError(path, "The agent file could not be read.") from exc

    frontmatter, body = _split_frontmatter(path, raw)
    try:
        data = yaml.safe_load(frontmatter)
    except yaml.YAMLError as exc:
        raise AgentDefinitionError(path, "Malformed YAML frontmatter.") from exc
    if not isinstance(data, dict):
        raise AgentDefinitionError(path, "Frontmatter must be a YAML mapping.")

    agent_id = data.get("name")
    if not isinstance(agent_id, str) or not agent_id.strip():
        raise AgentDefinitionError(path, "Frontmatter requires a non-empty 'name'.")
    agent_id = agent_id.strip()
    if not _AGENT_NAME_PATTERN.fullmatch(agent_id):
        raise AgentDefinitionError(
            path,
            "Agent 'name' must begin with a letter and contain only letters, "
            "digits, '.', '_' or '-'.",
            agent_id=agent_id,
        )

    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        raise AgentDefinitionError(
            path, "Frontmatter requires a non-empty 'description'.", agent_id=agent_id
        )
    description = description.strip()
    if len(description) > 2000:
        raise AgentDefinitionError(
            path, "Agent 'description' exceeds 2000 characters.", agent_id=agent_id
        )

    instructions = body.strip()
    if not instructions:
        raise AgentDefinitionError(
            path, "The agent definition body must contain instructions.", agent_id=agent_id
        )

    schema_version = _schema_version(path, data, agent_id)
    tools = _tools(path, data, agent_id)
    model = _model(path, data, agent_id, configured_model=configured_model)

    return AgentDefinition(
        agent_id=agent_id,
        description=description,
        instructions=instructions,
        tools=tools,
        model=model,
        source_path=path,
        schema_version=schema_version,
    )


def _split_frontmatter(path: Path, raw: str) -> tuple[str, str]:
    if not raw.startswith("---"):
        raise AgentDefinitionError(path, "The file must start with YAML frontmatter.")
    lines = raw.splitlines(keepends=True)
    if lines[0].strip() != "---":
        raise AgentDefinitionError(path, "The frontmatter opening delimiter is malformed.")
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            frontmatter = "".join(lines[1:index])
            body = "".join(lines[index + 1 :])
            return frontmatter, body
    raise AgentDefinitionError(path, "The frontmatter closing delimiter is missing.")


def _schema_version(path: Path, data: dict[str, Any], agent_id: str) -> int:
    raw = data.get("schema_version", AGENT_SCHEMA_VERSION)
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        raise AgentDefinitionError(
            path, "Agent 'schema_version' must be an integer.", agent_id=agent_id
        )
    try:
        version = int(raw)
    except (TypeError, ValueError) as exc:
        raise AgentDefinitionError(
            path, "Agent 'schema_version' must be an integer.", agent_id=agent_id
        ) from exc
    if version != AGENT_SCHEMA_VERSION:
        raise AgentDefinitionError(
            path,
            f"Unsupported Agent Definition schema version: {version}.",
            agent_id=agent_id,
        )
    return version


def _tools(path: Path, data: dict[str, Any], agent_id: str) -> tuple[str, ...]:
    raw = data.get("tools")
    if raw is None:
        # Claude Code treats an omitted tools field as "all tools". Code Factory
        # deliberately defaults to deny-all: an agent receives only what its
        # definition explicitly lists.
        return ()
    if isinstance(raw, str):
        candidates = [part for part in re.split(r"[,\s]+", raw) if part]
    elif isinstance(raw, (list, tuple)):
        candidates = list(raw)
    else:
        raise AgentDefinitionError(
            path, "Agent 'tools' must be a list or comma-separated string.", agent_id=agent_id
        )

    tools: list[str] = []
    for candidate in candidates:
        if not isinstance(candidate, str):
            raise AgentDefinitionError(
                path, "Every agent tool entry must be a string.", agent_id=agent_id
            )
        name = candidate.strip()
        if not name:
            continue
        if not _TOOL_NAME_PATTERN.fullmatch(name):
            raise AgentDefinitionError(path, f"Invalid tool name {name!r}.", agent_id=agent_id)
        if name not in tools:
            tools.append(name)
    return tuple(tools)


def _model(
    path: Path,
    data: dict[str, Any],
    agent_id: str,
    *,
    configured_model: str,
) -> str | None:
    raw = data.get("model")
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise AgentDefinitionError(
            path, "Agent 'model' must be a non-empty string.", agent_id=agent_id
        )
    model = raw.strip()
    if model.lower() == "inherit":
        return None
    if not configured_model.strip():
        raise AgentDefinitionError(
            path,
            "Agent 'model' is set but no LLM model is configured.",
            agent_id=agent_id,
        )
    if model != configured_model:
        raise AgentDefinitionError(
            path,
            f"Agent 'model' {model!r} does not match the single configured model "
            f"{configured_model!r}. MVP supports one model for all agents.",
            agent_id=agent_id,
        )
    return model
