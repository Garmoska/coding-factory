"""Deterministic storage keys. Kept in one place so adapters stay consistent."""

from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path

from .models import validate_issue_key

UUID_HEX_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def owner_hash(user_key: str) -> str:
    """Stable, path-safe hash of the stable user key."""
    return hashlib.sha256(user_key.encode("utf-8")).hexdigest()


def grouped_owner_hash(user_key: str) -> str:
    """Short stable hash for ticket-grouped History directories."""
    return hashlib.sha256(user_key.encode("utf-8")).hexdigest()[:24]


def grouped_issue_hash(jira_issue_key: str) -> str:
    """Short stable hash that keeps ticket grouping without path-length risk."""
    return hashlib.sha256(jira_issue_key.encode("utf-8")).hexdigest()[:16]


def canonical_execution_id(value: str) -> str:
    """Return the canonical UUID string, rejecting path-like input."""
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError(f"Invalid execution ID: {value!r}") from exc


def execution_key(execution_id: str) -> str:
    return f"executions/{canonical_execution_id(execution_id)}"


def workspace_metadata_key(execution_id: str) -> str:
    return f"workspaces/{canonical_execution_id(execution_id)}"


def init_key(*, user_key: str, execution_id: str) -> str:
    """One INIT operation record per Execution, grouped by owner."""
    return f"init/{grouped_owner_hash(user_key)}/{canonical_execution_id(execution_id)}.json"


def plan_key(*, user_key: str, execution_id: str) -> str:
    """One current Execution Plan per Execution, grouped by owner."""
    return f"plans/{grouped_owner_hash(user_key)}/{canonical_execution_id(execution_id)}.json"


def workflow_key(*, user_key: str, execution_id: str) -> str:
    """One current workflow result per Execution, grouped by owner."""
    return f"workflows/{grouped_owner_hash(user_key)}/{canonical_execution_id(execution_id)}.json"


def configuration_prefix(*, user_key: str, execution_id: str) -> str:
    """Storage prefix for one Execution's configuration requests."""
    return f"configurations/{grouped_owner_hash(user_key)}/{canonical_execution_id(execution_id)}"


def configuration_request_key(
    *,
    user_key: str,
    execution_id: str,
    request_id: str,
) -> str:
    """Storage key for one configuration request (metadata only)."""
    if not UUID_HEX_PATTERN.fullmatch(request_id):
        raise ValueError(f"Invalid configuration request ID: {request_id!r}.")
    return f"{configuration_prefix(user_key=user_key, execution_id=execution_id)}/{request_id}"


def git_publication_key(execution_id: str) -> str:
    """One Git publication record per Execution."""
    return f"publications/git/{canonical_execution_id(execution_id)}"


def jira_publication_key(execution_id: str) -> str:
    """One Jira publication record per Execution."""
    return f"publications/jira/{canonical_execution_id(execution_id)}"


def history_event_key(
    *,
    user_key: str,
    jira_issue_key: str,
    event_id: str,
) -> str:
    """Immutable event file, grouped by owner and Jira ticket.

    Short hashes keep the path well under Windows' legacy 260-character limit
    even with the temporary files used for atomic writes.
    """
    validate_issue_key(jira_issue_key)
    return (
        f"history/{grouped_owner_hash(user_key)}/"
        f"{grouped_issue_hash(jira_issue_key)}/{event_id}.json"
    )


def history_prefix(*, user_key: str, jira_issue_key: str) -> str:
    validate_issue_key(jira_issue_key)
    return f"history/{grouped_owner_hash(user_key)}/{grouped_issue_hash(jira_issue_key)}"


def workspace_path(root: Path | str, user_key: str, execution_id: str) -> Path:
    """Workspace tree for one stable user key and Execution ID."""
    canonical = canonical_execution_id(execution_id)
    return Path(root) / owner_hash(user_key) / canonical / "repo"
