"""Role result contracts for the Runtime-owned engineering workflow.

Agents return the generic envelope; these parsers interpret the role-specific
``structured_result`` payloads the Runtime needs: Reviewer verdicts, Tester
results, escalations, and plan-declared JSON output schemas. Nothing here
accepts free-form conversation history or private reasoning.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

REVIEW_VERDICTS: frozenset[str] = frozenset({"approved", "changes_required"})
ALLOWED_ESCALATION_TYPES: frozenset[str] = frozenset(
    {
        "architecture_change",
        "missing_information",
        "plan_revision",
        "requirement_change",
        "specialist_recommendation",
    }
)
MAX_FINDINGS = 25
MAX_FINDING_CHARS = 500
MAX_REASON_CHARS = 1000


class AgentContractError(Exception):
    """A role result does not satisfy its machine-readable contract."""

    def __init__(self, message: str, *, code: str = "agent_contract_invalid") -> None:
        self.message = message
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class ReviewOutcome:
    verdict: str
    blocking_findings: tuple[dict[str, Any], ...]
    non_blocking_findings: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class TesterOutcome:
    tests_passed: bool
    retest_scope: tuple[str, ...]
    defects: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class Escalation:
    """An agent request that only the Planner may resolve."""

    type: str
    reason: str
    recommended_agent: str | None


def parse_review_outcome(structured_result: dict[str, Any]) -> ReviewOutcome:
    verdict = structured_result.get("verdict")
    if not isinstance(verdict, str) or verdict.casefold() not in REVIEW_VERDICTS:
        raise AgentContractError(
            "The Reviewer result must declare verdict 'approved' or 'changes_required'."
        )
    verdict = verdict.casefold()
    blocking = _findings(structured_result.get("blocking_findings"), "blocking_findings")
    non_blocking = _findings(
        structured_result.get("non_blocking_findings"), "non_blocking_findings"
    )
    if verdict == "changes_required" and not blocking:
        raise AgentContractError(
            "A changes_required verdict requires at least one blocking finding."
        )
    return ReviewOutcome(
        verdict=verdict,
        blocking_findings=tuple(blocking),
        non_blocking_findings=tuple(non_blocking),
    )


def parse_tester_outcome(structured_result: dict[str, Any]) -> TesterOutcome:
    passed = structured_result.get("tests_passed")
    if not isinstance(passed, bool):
        raise AgentContractError("The Tester result must declare a boolean 'tests_passed' value.")
    if passed and not _has_passed_command(structured_result.get("commands")):
        raise AgentContractError(
            "The Tester result claims tests passed but reports no passed command. "
            "Run the suite with run_command and report each command and its result."
        )
    return TesterOutcome(
        tests_passed=passed,
        retest_scope=tuple(_string_list(structured_result.get("retest_scope"), "retest_scope")),
        defects=tuple(_findings(structured_result.get("defects"), "defects")),
    )


def _has_passed_command(raw: Any) -> bool:
    return isinstance(raw, list) and any(
        isinstance(item, dict) and item.get("passed") is True for item in raw
    )


def parse_e2e_outcome(structured_result: dict[str, Any]) -> bool:
    passed = structured_result.get("passed")
    if not isinstance(passed, bool):
        raise AgentContractError("The E2E Tester result must declare a boolean 'passed' value.")
    return passed


def parse_escalation(
    *,
    status: str,
    requested_plan_revision: bool,
    structured_result: dict[str, Any],
    errors: Sequence[str],
    fallback_reason: str | None = None,
) -> Escalation | None:
    """Return an escalation when the agent asked Runtime for a plan change."""
    if not requested_plan_revision and status != "needs_input":
        return None

    raw = structured_result.get("escalation")
    has_payload = isinstance(raw, dict) or (isinstance(raw, str) and bool(raw.strip()))
    escalation_type = "plan_revision"
    reason: str | None = None
    recommended_agent: str | None = None
    if isinstance(raw, dict):
        candidate_type = raw.get("type")
        if isinstance(candidate_type, str) and candidate_type.strip():
            escalation_type = candidate_type.strip().casefold()
        candidate_reason = raw.get("reason") or raw.get("message")
        if isinstance(candidate_reason, str) and candidate_reason.strip():
            reason = candidate_reason.strip()
        candidate_agent = raw.get("recommended_agent")
        if isinstance(candidate_agent, str) and candidate_agent.strip():
            recommended_agent = candidate_agent.strip()
    elif isinstance(raw, str) and raw.strip():
        reason = raw.strip()

    if escalation_type not in ALLOWED_ESCALATION_TYPES:
        raise AgentContractError(f"Unsupported escalation type {escalation_type!r}.")
    if reason is None:
        candidate = structured_result.get("revision_reason")
        if isinstance(candidate, str) and candidate.strip():
            reason = candidate.strip()
    if reason is None and errors:
        reason = "; ".join(str(item) for item in errors if str(item).strip())
    if reason is None and (status == "needs_input" or has_payload):
        candidate = (fallback_reason or "").strip()
        if candidate:
            reason = candidate
    if not reason:
        if status != "needs_input" and not has_payload:
            # A completed agent that only set the flag (no escalation payload,
            # no reason, no errors) has nothing actionable. Ignoring it keeps a
            # transient model inconsistency from failing the whole Execution.
            return None
        raise AgentContractError("An agent escalation requires a reason.")
    return Escalation(
        type=escalation_type,
        reason=reason[:MAX_REASON_CHARS],
        recommended_agent=recommended_agent,
    )


def validate_declared_outputs(
    plan_agent: dict[str, Any],
    *,
    structured_result: dict[str, Any],
    report_markdown: str,
) -> None:
    """Validate the agent result against the plan-declared output schemas.

    JSON outputs are machine-consumed. When a plan declares one JSON output, the
    whole ``structured_result`` is its payload. When it declares several, each
    payload is nested under the output name. Markdown outputs are satisfied by
    the non-empty report.
    """
    outputs = plan_agent.get("outputs") or []
    json_outputs = [output for output in outputs if output.get("kind") == "json"]
    for output in outputs:
        if output.get("kind") == "markdown" and not report_markdown.strip():
            raise AgentContractError(
                f"Output {output.get('name')!r} requires a non-empty report.",
                code="agent_output_missing",
            )

    for output in json_outputs:
        schema = output.get("schema")
        if not isinstance(schema, dict):
            raise AgentContractError(
                f"Output {output.get('name')!r} has no JSON schema.",
                code="agent_output_schema_invalid",
            )
        if len(json_outputs) == 1:
            candidate: Any = structured_result
        else:
            candidate = structured_result.get(str(output.get("name")))
            if not isinstance(candidate, dict):
                raise AgentContractError(
                    f"Output {output.get('name')!r} is missing from structured_result.",
                    code="agent_output_missing",
                )
        errors = sorted(
            Draft202012Validator(schema).iter_errors(candidate),
            key=lambda error: list(error.absolute_path),
        )
        if errors:
            first = errors[0]
            path = "$"
            for part in first.absolute_path:
                path += f".{part}" if isinstance(part, str) else f"[{part}]"
            raise AgentContractError(
                f"structured_result does not match output {output.get('name')!r} at {path}.",
                code="agent_output_schema_invalid",
            )


def safe_findings(findings: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [safe_finding(finding) for finding in findings[:MAX_FINDINGS]]


def safe_finding(finding: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key in ("severity", "location", "issue", "why", "correction"):
        value = finding.get(key)
        if value is not None:
            result[key] = str(value)[:MAX_FINDING_CHARS]
    if "issue" not in result:
        fallback = finding.get("summary") or finding.get("message") or finding
        result["issue"] = str(fallback)[:MAX_FINDING_CHARS]
    return result


def _findings(value: Any, field: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise AgentContractError(f"'{field}' must be a list of findings.")
    findings: list[dict[str, Any]] = []
    for item in value[:MAX_FINDINGS]:
        if not isinstance(item, dict):
            raise AgentContractError(f"Every entry in '{field}' must be an object.")
        findings.append(safe_finding(item))
    return findings


def _string_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise AgentContractError(f"'{field}' must be a list of strings.")
    return [item.strip()[:MAX_FINDING_CHARS] for item in value if item.strip()]


__all__ = [
    "ALLOWED_ESCALATION_TYPES",
    "AgentContractError",
    "Escalation",
    "REVIEW_VERDICTS",
    "ReviewOutcome",
    "TesterOutcome",
    "parse_e2e_outcome",
    "parse_escalation",
    "parse_review_outcome",
    "parse_tester_outcome",
    "safe_finding",
    "safe_findings",
    "validate_declared_outputs",
]
