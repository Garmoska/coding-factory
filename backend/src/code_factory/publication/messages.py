"""Safe Jira comment text.

Comments contain only issue metadata, branch, commit SHA, aggregate test/review
results, and a bounded failure explanation. They never contain credentials,
secret values, private reasoning, or full agent transcripts.
"""

from __future__ import annotations

from collections.abc import Sequence

# The agent escalation reason is bounded upstream (MAX_REASON_CHARS = 1000);
# keep the failure explanation and each diagnostic whole. The Jira publisher
# still enforces the hard 32767-character comment limit.
_MAX_EXPLANATION_CHARS = 2000
_MAX_DIAGNOSTIC_CHARS = 1200


def _one_line(value: str, limit: int = 200) -> str:
    return " ".join(value.split())[:limit]


def build_success_comment(
    *,
    issue_key: str,
    issue_summary: str | None,
    branch: str,
    commit_sha: str,
    base_commit_sha: str | None,
    tests_passed: bool | None,
    review_verdict: str | None,
    review_rounds: int,
    stages: int,
) -> str:
    if tests_passed is True:
        tests = "passed"
    elif tests_passed is False:
        tests = "reported failures"
    else:
        tests = "not reported"
    review = review_verdict or "not reported"
    lines = [
        "Code Factory completed this task.",
        "",
        f"Branch: {branch}",
        f"Commit: {commit_sha}",
    ]
    if base_commit_sha:
        lines.append(f"Base commit: {base_commit_sha}")
    lines.extend(
        [
            f"Tests: {tests}",
            f"Review: {review} ({review_rounds} round(s))",
            f"Automated stages: {stages}",
        ]
    )
    if issue_summary:
        lines.extend(["", f"Summary: {_one_line(issue_summary)}"])
    lines.extend(["", f"Jira issue: {issue_key}"])
    return "\n".join(lines)


def build_blocked_comment(
    *,
    issue_key: str,
    issue_summary: str | None,
    branch: str | None,
    base_commit_sha: str | None,
    error_code: str,
    error_message: str,
    diagnostics: Sequence[str] = (),
) -> str:
    lines = [
        "Code Factory could not complete this task.",
        "",
        f"Reason: {error_code}",
    ]
    if error_message:
        lines.append(f"Explanation: {_one_line(error_message, _MAX_EXPLANATION_CHARS)}")
    if branch:
        lines.append(f"Branch: {branch}")
    if base_commit_sha:
        lines.append(f"Base commit: {base_commit_sha}")
    if diagnostics:
        lines.extend(["", "Details:"])
        lines.extend(
            f"- {_one_line(item, _MAX_DIAGNOSTIC_CHARS)}" for item in list(diagnostics)[:8]
        )
    lines.extend(
        [
            "",
            "No commit was published. Correct the issue or supply the requested "
            "values, then launch a new attempt.",
            f"Jira issue: {issue_key}",
        ]
    )
    if issue_summary:
        lines.extend(["", f"Summary: {_one_line(issue_summary)}"])
    return "\n".join(lines)


def build_failure_comment(
    *,
    issue_key: str,
    issue_summary: str | None,
    execution_id: str | None,
    branch: str | None,
    base_commit_sha: str | None,
    error_code: str,
    error_message: str,
    diagnostics: Sequence[str] = (),
) -> str:
    lines = [
        "Code Factory attempt failed.",
        "",
        f"Reason: {_one_line(error_code or 'agent_workflow_failed', 200)}",
    ]
    if error_message:
        lines.append(f"Explanation: {_one_line(error_message, _MAX_EXPLANATION_CHARS)}")
    if execution_id:
        lines.append(f"Execution: {execution_id}")
    if branch:
        lines.append(f"Branch: {branch}")
    if base_commit_sha:
        lines.append(f"Base commit: {base_commit_sha}")
    if diagnostics:
        lines.extend(["", "Details:"])
        lines.extend(
            f"- {_one_line(item, _MAX_DIAGNOSTIC_CHARS)}" for item in list(diagnostics)[:8]
        )
    lines.extend(
        [
            "",
            "No commit was published. See the Execution in Code Factory History for "
            "the full reports, fix the cause, then launch a new attempt.",
            f"Jira issue: {issue_key}",
        ]
    )
    if issue_summary:
        lines.extend(["", f"Summary: {_one_line(issue_summary)}"])
    return "\n".join(lines)


__all__ = ["build_blocked_comment", "build_failure_comment", "build_success_comment"]
