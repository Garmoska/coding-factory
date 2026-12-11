"""Role contract parsing: tester evidence must match its pass claim."""

from __future__ import annotations

import pytest

from code_factory.workflow.contracts import (
    AgentContractError,
    parse_escalation,
    parse_tester_outcome,
)


def test_completed_agent_flag_without_payload_is_ignored() -> None:
    assert (
        parse_escalation(
            status="completed",
            requested_plan_revision=True,
            structured_result={"role": "codebase_analyst"},
            errors=[],
            fallback_reason="Mapped the repository.",
        )
        is None
    )


def test_needs_input_uses_the_summary_as_the_reason() -> None:
    escalation = parse_escalation(
        status="needs_input",
        requested_plan_revision=False,
        structured_result={},
        errors=[],
        fallback_reason="The tool budget was exhausted.",
    )

    assert escalation is not None
    assert escalation.reason == "The tool budget was exhausted."


def test_needs_input_without_any_reason_is_rejected() -> None:
    with pytest.raises(AgentContractError):
        parse_escalation(
            status="needs_input",
            requested_plan_revision=False,
            structured_result={},
            errors=[],
            fallback_reason="   ",
        )


def test_explicit_escalation_without_reason_uses_the_fallback() -> None:
    escalation = parse_escalation(
        status="completed",
        requested_plan_revision=True,
        structured_result={"escalation": {"type": "missing_information"}},
        errors=[],
        fallback_reason="Requirements are missing.",
    )

    assert escalation is not None
    assert escalation.reason == "Requirements are missing."


def test_tester_cannot_claim_passing_tests_without_a_passed_command() -> None:
    with pytest.raises(AgentContractError) as excinfo:
        parse_tester_outcome(
            {
                "tests_passed": True,
                "retest_scope": ["unit"],
                "defects": [],
            }
        )

    assert "no passed command" in str(excinfo.value)


def test_tester_passing_claim_requires_one_passed_command() -> None:
    outcome = parse_tester_outcome(
        {
            "tests_passed": True,
            "commands": [
                {"command": "pytest", "passed": True},
                {"command": "ruff check", "passed": False},
            ],
            "retest_scope": ["unit"],
            "defects": [],
        }
    )

    assert outcome.tests_passed is True


def test_tester_failure_does_not_require_a_passed_command() -> None:
    outcome = parse_tester_outcome(
        {
            "tests_passed": False,
            "commands": [{"command": "pytest", "passed": False}],
            "retest_scope": [],
            "defects": [],
        }
    )

    assert outcome.tests_passed is False
