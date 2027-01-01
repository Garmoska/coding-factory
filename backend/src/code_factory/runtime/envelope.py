"""Validated structured output envelope for agent runs."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

_JSON_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


class AgentOutputError(Exception):
    """The model did not return the required structured envelope."""

    code = "agent_output_invalid"

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class AgentOutputEnvelope(BaseModel):
    """Schema v1. Private reasoning and tool transcripts are not part of it."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    agent_id: str = Field(min_length=1, max_length=64)
    status: Literal["completed", "failed", "needs_input"]
    summary: str = Field(min_length=1, max_length=2000)
    report_markdown: str = Field(min_length=1, max_length=100_000)
    structured_result: dict[str, Any] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    requested_plan_revision: bool = False


def parse_agent_envelope(content: str | None, *, expected_agent_id: str) -> AgentOutputEnvelope:
    """Parse exactly one JSON object; fenced JSON and prose-wrapped JSON are accepted."""
    if content is None or not content.strip():
        raise AgentOutputError("The agent returned no structured output.")
    text = content.strip()
    fenced = _JSON_FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            return _validate_payload(payload, expected_agent_id=expected_agent_id)
    elif "{" not in text:
        raise AgentOutputError("The agent output is not a JSON object.")

    # Models sometimes wrap the envelope in a short explanation. Scan for a
    # JSON object and accept the first one that validates against the contract.
    decoder = json.JSONDecoder()
    first_error: AgentOutputError | None = None
    for index, character in enumerate(text):
        if character != "{":
            continue
        try:
            payload, _ = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        try:
            return _validate_payload(payload, expected_agent_id=expected_agent_id)
        except AgentOutputError as exc:
            if first_error is None:
                first_error = exc
    if first_error is not None:
        raise first_error
    if text.startswith("{"):
        raise AgentOutputError("The agent output is not valid JSON.")
    raise AgentOutputError("The agent output is not a JSON object.")


def _validate_payload(payload: dict[str, Any], *, expected_agent_id: str) -> AgentOutputEnvelope:
    try:
        envelope = AgentOutputEnvelope.model_validate(payload)
    except ValidationError as exc:
        location = _first_location(exc)
        raise AgentOutputError(
            f"The agent output does not match the envelope schema at {location}."
        ) from exc
    if envelope.agent_id.casefold() != expected_agent_id.casefold():
        raise AgentOutputError("The agent output names a different agent.")
    return envelope


def _first_location(error: ValidationError) -> str:
    errors = error.errors(include_input=False, include_url=False)
    if not errors:
        return "$"
    location = ".".join(str(part) for part in errors[0].get("loc", ())) or "$"
    return location
