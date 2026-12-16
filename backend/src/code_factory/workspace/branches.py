"""Task branch discovery and selection from the Jira issue and repo conventions.

The selected task branch is always derived from repository evidence:

- the remote HEAD symref supplies the actual default branch (never hardcoded);
- existing remote heads supply the branch naming convention;
- an existing branch containing the Jira key is reused;
- otherwise the derived name is created from the default branch.

Nothing here mutates a repository. Creation happens in the Workspace after the
fresh clone, in :mod:`code_factory.workspace.manager`.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ..execution.cancellation import CancellationController
from ..execution.models import InvalidLaunchRequest, validate_source_branch
from .git import GitCliRunner, GitError

_SYMREF_PATTERN = re.compile(r"^ref:\s+refs/heads/(\S+)\s+HEAD$")
_JIRA_KEY_PATTERN = re.compile(r"[A-Z][A-Z0-9_]{0,63}-\d{1,9}", re.IGNORECASE)

# Conventional prefixes inspected during repository analysis. Order is only
# used for deterministic tie-breaking, never as a hardcoded branch.
KNOWN_PREFIXES = ("feature/", "bugfix/", "hotfix/", "fix/", "task/", "issue/", "chore/")
DEFAULT_PREFIX = "feature/"
DEFAULT_CONVENTION_DESCRIPTION = "feature/<JIRA-KEY>-<slug>"
_SLUG_MAX_LENGTH = 48


class BranchSelectionError(Exception):
    """The task branch cannot be determined safely.

    ``code`` is stable and safe to expose; diagnostics are sanitized by the Git
    layer and never contain credentials.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        diagnostics: Sequence[str] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.details = dict(details or {})
        self.diagnostics = list(diagnostics or [])
        super().__init__(message)


@dataclass(frozen=True)
class RemoteRefs:
    """Remote HEAD and head branches parsed from ``git ls-remote --symref``."""

    default_branch: str
    heads: tuple[str, ...]


@dataclass(frozen=True)
class BranchConvention:
    """A branch naming pattern inferred from existing remote heads."""

    prefix: str
    key_position: str  # "key-first" | "key-last"
    include_slug: bool
    source: str  # "detected" | "prefix" | "default" | "explicit"

    def describe(self) -> str:
        key = "<JIRA-KEY>"
        if self.include_slug:
            base = f"{key}-<slug>" if self.key_position == "key-first" else f"<slug>-{key}"
        else:
            base = key
        return f"`{self.prefix}{base}`"


@dataclass(frozen=True)
class BranchPlan:
    """The branch decision handed to Workspace provisioning."""

    default_branch: str
    task_branch: str
    task_exists: bool
    convention: BranchConvention
    matched_existing: bool = False

    @property
    def clone_branch(self) -> str:
        """Branch cloned before any task-branch creation."""
        return self.task_branch if self.task_exists else self.default_branch

    def to_dict(self) -> dict[str, Any]:
        return {
            "default_branch": self.default_branch,
            "task_branch": self.task_branch,
            "task_exists": self.task_exists,
            "matched_existing": self.matched_existing,
            "convention": self.convention.describe(),
            "convention_source": self.convention.source,
        }


def parse_remote_refs(output: str) -> RemoteRefs:
    """Parse ``git ls-remote --symref`` output.

    Raises when the remote does not advertise a symbolic HEAD; guessing a
    default branch (``main``/``develop``) is never acceptable.
    """
    default_branch: str | None = None
    heads: list[str] = []
    for raw_line in output.splitlines():
        line = raw_line.rstrip("\r")
        symref = _SYMREF_PATTERN.match(line)
        if symref:
            default_branch = symref.group(1)
            continue
        parts = line.split("\t")
        if len(parts) == 2 and parts[1].startswith("refs/heads/"):
            heads.append(parts[1][len("refs/heads/") :])
    if not default_branch:
        raise BranchSelectionError(
            "default_branch_not_found",
            "The repository did not advertise a default branch.",
        )
    try:
        validate_source_branch(default_branch)
    except InvalidLaunchRequest as exc:
        raise BranchSelectionError(
            "invalid_default_branch",
            "The repository advertised an unusable default branch.",
            diagnostics=[str(exc)],
        ) from exc
    return RemoteRefs(
        default_branch=default_branch,
        heads=tuple(sorted(dict.fromkeys(heads))),
    )


def _prefix_for(branch: str) -> str:
    for prefix in KNOWN_PREFIXES:
        if branch.startswith(prefix):
            return prefix
    return ""


def detect_convention(heads: Sequence[str]) -> BranchConvention:
    """Infer the repository's task-branch convention from head names.

    Preference order:
    1. the most common prefix/position/slug shape around a Jira key;
    2. the most common known prefix when no branch contains a key;
    3. the documented Code Factory default.
    """
    keyed_scores: Counter[tuple[str, str, bool]] = Counter()
    for head in heads:
        prefix = _prefix_for(head)
        rest = head[len(prefix) :]
        match = _JIRA_KEY_PATTERN.search(rest)
        if match is None:
            continue
        if match.start() == 0:
            position = "key-first"
            suffix = rest[match.end() :]
            include_slug = suffix.startswith("-") and len(suffix) > 1
        else:
            position = "key-last"
            include_slug = match.start() > 0 and rest[: match.start()].endswith("-")
        keyed_scores[(prefix, position, include_slug)] += 1

    if keyed_scores:

        def shape_key(item: tuple[tuple[str, str, bool], int]) -> tuple[Any, ...]:
            (prefix, position, include_slug), count = item
            return (
                -count,
                prefix,
                0 if position == "key-first" else 1,
                0 if include_slug else 1,
            )

        (prefix, position, include_slug), _ = sorted(keyed_scores.items(), key=shape_key)[0]
        return BranchConvention(prefix, position, include_slug, "detected")

    prefix_scores: Counter[str] = Counter(
        prefix for prefix in (_prefix_for(head) for head in heads) if prefix
    )
    if prefix_scores:

        def prefix_key(item: tuple[str, int]) -> tuple[Any, ...]:
            prefix, count = item
            return (-count, prefix)

        prefix, _ = sorted(prefix_scores.items(), key=prefix_key)[0]
        return BranchConvention(prefix, "key-first", True, "prefix")

    return BranchConvention(DEFAULT_PREFIX, "key-first", True, "default")


def slugify(value: str | None, *, max_length: int = _SLUG_MAX_LENGTH) -> str:
    """Convert an issue summary into a deterministic branch slug."""
    if not value:
        return ""
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if len(slug) > max_length:
        slug = slug[:max_length].rstrip("-")
    return slug


def derive_task_branch(
    issue_key: str,
    summary: str | None,
    convention: BranchConvention,
) -> str:
    """Derive the task branch name from the Jira key/title and convention."""
    key = issue_key.upper()
    slug = slugify(summary)
    if slug and convention.include_slug:
        base = f"{key}-{slug}" if convention.key_position == "key-first" else f"{slug}-{key}"
    else:
        base = key
    branch = f"{convention.prefix}{base}"
    validate_source_branch(branch)
    return branch


def issue_key_in_branch(branch: str, issue_key: str) -> bool:
    """Return whether ``branch`` contains the exact Jira key token."""
    pattern = re.compile(
        rf"(?<![A-Za-z0-9]){re.escape(issue_key)}(?![0-9])",
        re.IGNORECASE,
    )
    return pattern.search(branch) is not None


def select_branch(
    refs: RemoteRefs,
    issue_key: str,
    summary: str | None,
    *,
    explicit_branch: str | None = None,
) -> BranchPlan:
    """Choose the task branch from remote heads.

    An explicit branch is an operator override; it still must differ from the
    default branch. Otherwise the derived name is preferred, followed by the
    single remote head containing the Jira key. Multiple key-bearing heads with
    no exact match are ambiguous and fail instead of guessing.
    """
    if explicit_branch is not None:
        validate_source_branch(explicit_branch)
        if explicit_branch == refs.default_branch:
            raise BranchSelectionError(
                "invalid_task_branch",
                "The task branch must differ from the repository default branch.",
            )
        return BranchPlan(
            default_branch=refs.default_branch,
            task_branch=explicit_branch,
            task_exists=explicit_branch in refs.heads,
            convention=BranchConvention("", "key-first", True, "explicit"),
            matched_existing=explicit_branch in refs.heads,
        )

    convention = detect_convention(refs.heads)
    derived = derive_task_branch(issue_key, summary, convention)
    if derived == refs.default_branch:
        raise BranchSelectionError(
            "invalid_task_branch",
            "The derived task branch is the repository default branch.",
        )
    if derived in refs.heads:
        return BranchPlan(
            default_branch=refs.default_branch,
            task_branch=derived,
            task_exists=True,
            convention=convention,
            matched_existing=True,
        )

    matching = sorted(head for head in refs.heads if issue_key_in_branch(head, issue_key))
    if len(matching) == 1:
        return BranchPlan(
            default_branch=refs.default_branch,
            task_branch=matching[0],
            task_exists=True,
            convention=convention,
            matched_existing=True,
        )
    if len(matching) > 1:
        raise BranchSelectionError(
            "ambiguous_task_branch",
            "Multiple remote branches contain the Jira issue key.",
            details={"candidates": matching},
        )
    return BranchPlan(
        default_branch=refs.default_branch,
        task_branch=derived,
        task_exists=False,
        convention=convention,
        matched_existing=False,
    )


class BranchSelector:
    """Inspect the remote and resolve a :class:`BranchPlan`."""

    def __init__(self, git: GitCliRunner) -> None:
        self._git = git

    def resolve(
        self,
        *,
        clone_url: str,
        token: str | None,
        issue_key: str,
        summary: str | None,
        explicit_branch: str | None = None,
        cancellation: CancellationController | None = None,
    ) -> BranchPlan:
        environment = self._git.auth_env(token) if token else None
        try:
            output = self._git.ls_remote(
                clone_url,
                env_overrides=environment,
                cancellation=cancellation,
            )
        except GitError as exc:
            raise BranchSelectionError(
                "branch_selection_failed",
                "Could not inspect the remote repository to select the task branch.",
                diagnostics=[exc.stderr] if exc.stderr else [],
            ) from exc
        try:
            refs = parse_remote_refs(output)
            return select_branch(
                refs,
                issue_key,
                summary,
                explicit_branch=explicit_branch,
            )
        except BranchSelectionError:
            raise
        except InvalidLaunchRequest as exc:
            raise BranchSelectionError(
                "invalid_branch_configuration",
                str(exc),
            ) from exc
