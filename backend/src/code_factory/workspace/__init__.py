"""Fresh per-Execution Workspaces backed by ordinary Git clones."""

from .branches import (
    BranchConvention,
    BranchPlan,
    BranchSelectionError,
    BranchSelector,
    RemoteRefs,
    derive_task_branch,
    detect_convention,
    parse_remote_refs,
    select_branch,
    slugify,
)
from .git import GitCliRunner, GitError, build_clone_url, sanitize_git_output
from .manager import (
    WorkspaceManager,
    WorkspaceMetadata,
    WorkspaceProvisionError,
    WorkspaceStoreError,
)

__all__ = [
    "BranchConvention",
    "BranchPlan",
    "BranchSelectionError",
    "BranchSelector",
    "GitCliRunner",
    "GitError",
    "RemoteRefs",
    "WorkspaceManager",
    "WorkspaceMetadata",
    "WorkspaceProvisionError",
    "WorkspaceStoreError",
    "build_clone_url",
    "derive_task_branch",
    "detect_convention",
    "parse_remote_refs",
    "sanitize_git_output",
    "select_branch",
    "slugify",
]
