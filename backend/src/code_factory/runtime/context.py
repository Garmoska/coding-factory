"""Minimal, explicit context assembly; never full conversation history."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..agents.definition import AgentDefinition
from ..tools.redaction import SecretRedactor


class ContextAssemblyError(Exception):
    """The explicit context cannot be assembled safely within configured limits."""

    code = "context_assembly_failed"

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class ContextArtifact:
    """One explicit artifact the Runtime chose to provide to an agent."""

    name: str
    content: str
    kind: str = "artifact"


class ContextAssembler:
    """Build the two-message context an agent receives.

    There is deliberately no conversation-history input. Only the agent
    definition, the selected artifacts, and the output contract are included.
    """

    def __init__(self, *, max_chars: int, redactor: SecretRedactor) -> None:
        if max_chars <= 0:
            raise ValueError("max_chars must be positive.")
        self._max_chars = max_chars
        self._redactor = redactor

    def assemble(
        self,
        agent: AgentDefinition,
        artifacts: Sequence[ContextArtifact],
    ) -> list[dict[str, str]]:
        instructions = self._redactor.redact_text(agent.instructions.strip())
        system = (
            f"{instructions}\n\n"
            "Runtime contract:\n"
            "- Work only from the supplied artifacts and tools.\n"
            "- Do not request or reveal credentials, secrets, or private reasoning.\n"
            "- Return exactly one JSON object and nothing else. The object must match:\n"
            "  {"
            '"schema_version": 1, '
            f'"agent_id": "{agent.agent_id}", '
            '"status": "completed" | "failed" | "needs_input", '
            '"summary": string, '
            '"report_markdown": string, '
            '"structured_result": object, '
            '"errors": string[], '
            '"requested_plan_revision": boolean'
            "}.\n"
            "- The report must be concise Markdown. Put machine-readable results in "
            "structured_result."
        )
        sections: list[str] = []
        total = len(system)
        for artifact in artifacts:
            name = artifact.name.strip() or "artifact"
            kind = artifact.kind.strip() or "artifact"
            content = self._redactor.redact_text(artifact.content)
            section = f"## ARTIFACT: {name} ({kind})\n{content}"
            total += len(section)
            if total > self._max_chars:
                raise ContextAssemblyError(
                    f"The requested agent context is {total} characters, exceeding "
                    f"the configured limit of {self._max_chars}."
                )
            sections.append(section)
        if not sections:
            sections.append("No additional artifacts were supplied.")
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(sections)},
        ]
