"""Jira comment message composition: full failure explanations and diagnostics."""

from __future__ import annotations

from code_factory.publication.messages import build_blocked_comment, build_failure_comment


def test_failure_comment_keeps_full_plan_revision_request() -> None:
    reason = "Missing drawing rule detail. " * 20 + "END-OF-REASON-MARKER"
    assert len(reason) > 500
    error_message = (
        f"The agent requested more plan revisions than the Runtime allows. Last request: {reason}"
    )
    diagnostic = f"plan_revision_limit: {error_message}"

    comment = build_failure_comment(
        issue_key="CALC-6",
        issue_summary="Draw rules",
        execution_id="exec-1",
        branch="feature/CALC-6",
        base_commit_sha=None,
        error_code="plan_revision_limit",
        error_message=error_message,
        diagnostics=[diagnostic],
    )

    assert f"Explanation: {error_message}" in comment
    assert f"- {diagnostic}" in comment
    assert "END-OF-REASON-MARKER" in comment
    assert len(comment) < 32767


def test_blocked_comment_keeps_full_plan_revision_request() -> None:
    reason = "Missing drawing rule detail. " * 20 + "END-OF-REASON-MARKER"
    error_message = (
        f"The agent requested more plan revisions than the Runtime allows. Last request: {reason}"
    )
    diagnostic = f"plan_revision_limit: {error_message}"

    comment = build_blocked_comment(
        issue_key="CALC-6",
        issue_summary="Draw rules",
        branch="feature/CALC-6",
        base_commit_sha=None,
        error_code="plan_revision_limit",
        error_message=error_message,
        diagnostics=[diagnostic],
    )

    assert f"Explanation: {error_message}" in comment
    assert f"- {diagnostic}" in comment
    assert "END-OF-REASON-MARKER" in comment
    assert len(comment) < 32767


def test_failure_comment_still_bounds_oversized_values() -> None:
    comment = build_failure_comment(
        issue_key="CALC-6",
        issue_summary="Draw rules",
        execution_id="exec-1",
        branch=None,
        base_commit_sha=None,
        error_code="agent_failed",
        error_message="x" * 5000,
        diagnostics=["y" * 5000],
    )

    explanation = next(line for line in comment.splitlines() if line.startswith("Explanation: "))
    detail = next(line for line in comment.splitlines() if line.startswith("- "))
    assert len(explanation) <= len("Explanation: ") + 2000
    assert len(detail) <= len("- ") + 1200
