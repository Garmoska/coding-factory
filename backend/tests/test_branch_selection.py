"""Task branch discovery, convention detection, and selection tests."""

from __future__ import annotations

import pytest

from code_factory.workspace.branches import (
    BranchConvention,
    BranchPlan,
    BranchSelectionError,
    BranchSelector,
    RemoteRefs,
    derive_task_branch,
    detect_convention,
    issue_key_in_branch,
    parse_remote_refs,
    select_branch,
    slugify,
)
from code_factory.workspace.git import GitError
from tests.fakes import FakeGitRunner


def _refs(default: str = "trunk", *heads: str) -> RemoteRefs:
    return RemoteRefs(default_branch=default, heads=tuple(sorted(heads)))


def test_parse_remote_refs_discovers_a_non_main_default() -> None:
    output = (
        "ref: refs/heads/trunk\tHEAD\n"
        "1111111111111111111111111111111111111111\tHEAD\n"
        "1111111111111111111111111111111111111111\trefs/heads/trunk\n"
        "2222222222222222222222222222222222222222\trefs/tags/v1\n"
        "3333333333333333333333333333333333333333\trefs/heads/feature/ABC-1\n"
    )

    refs = parse_remote_refs(output)

    assert refs.default_branch == "trunk"
    assert refs.heads == ("feature/ABC-1", "trunk")


def test_parse_remote_refs_never_guesses_a_default() -> None:
    with pytest.raises(BranchSelectionError) as exc_info:
        parse_remote_refs("1111111111111111111111111111111111111111\trefs/heads/main\n")

    assert exc_info.value.code == "default_branch_not_found"


def test_detect_convention_prefers_key_bearing_shapes() -> None:
    convention = detect_convention(
        ("main", "feature/ABC-1-add-login", "feature/DEF-2-fix-tests", "bugfix/XYZ-3")
    )

    assert convention.prefix == "feature/"
    assert convention.key_position == "key-first"
    assert convention.include_slug is True
    assert convention.source == "detected"


def test_detect_convention_detects_key_last() -> None:
    convention = detect_convention(("feature/add-login-ABC-1", "feature/fix-DEF-2"))

    assert convention.prefix == "feature/"
    assert convention.key_position == "key-last"
    assert convention.include_slug is True


def test_detect_convention_uses_prefix_only_when_no_key_exists() -> None:
    convention = detect_convention(("bugfix/one", "bugfix/two", "main"))

    assert convention.prefix == "bugfix/"
    assert convention.key_position == "key-first"
    assert convention.include_slug is True
    assert convention.source == "prefix"


def test_detect_convention_falls_back_to_documented_default() -> None:
    convention = detect_convention(("main", "develop"))

    assert convention.prefix == "feature/"
    assert convention.key_position == "key-first"
    assert convention.include_slug is True
    assert convention.source == "default"
    assert convention.describe() == "`feature/<JIRA-KEY>-<slug>`"


def test_slugify_is_deterministic_and_bounded() -> None:
    assert slugify("Fix login: cookies & tokens!") == "fix-login-cookies-tokens"
    assert slugify("  Café déjà vu  ") == "cafe-deja-vu"
    assert slugify(None) == ""
    assert len(slugify("x" * 100)) == 48


def test_derive_task_branch_with_and_without_summary() -> None:
    convention = BranchConvention("feature/", "key-first", True, "default")

    assert derive_task_branch("ABC-123", "Fix login", convention) == ("feature/ABC-123-fix-login")
    assert derive_task_branch("ABC-123", None, convention) == "feature/ABC-123"


def test_derive_task_branch_supports_key_last_repositories() -> None:
    convention = BranchConvention("feature/", "key-last", True, "detected")

    assert derive_task_branch("ABC-123", "Fix login", convention) == ("feature/fix-login-ABC-123")


@pytest.mark.parametrize(
    ("branch", "expected"),
    [
        ("feature/ABC-123-fix", True),
        ("abc-123-fix", True),
        ("ABC-1234-fix", False),
        ("XABC-123-fix", False),
        ("feature/XYZ-9", False),
    ],
)
def test_issue_key_matching_respects_token_boundaries(branch: str, expected: bool) -> None:
    assert issue_key_in_branch(branch, "ABC-123") is expected


def test_select_reuses_the_exact_derived_branch() -> None:
    plan = select_branch(
        _refs("trunk", "trunk", "feature/ABC-123-fix-login"),
        "ABC-123",
        "Fix login",
    )

    assert plan.task_branch == "feature/ABC-123-fix-login"
    assert plan.task_exists is True
    assert plan.matched_existing is True
    assert plan.default_branch == "trunk"


def test_select_reuses_a_unique_branch_containing_the_key() -> None:
    plan = select_branch(
        _refs("trunk", "trunk", "task/ABC-123-do-the-work"),
        "ABC-123",
        "Fix login",
    )

    assert plan.task_branch == "task/ABC-123-do-the-work"
    assert plan.task_exists is True
    assert plan.matched_existing is True


def test_select_rejects_ambiguous_key_bearing_branches() -> None:
    with pytest.raises(BranchSelectionError) as exc_info:
        select_branch(
            _refs("trunk", "trunk", "feature/ABC-123-one", "feature/ABC-123-two"),
            "ABC-123",
            "Fix login",
        )

    assert exc_info.value.code == "ambiguous_task_branch"
    assert exc_info.value.details["candidates"] == [
        "feature/ABC-123-one",
        "feature/ABC-123-two",
    ]


def test_select_derives_a_new_branch_from_the_default() -> None:
    plan = select_branch(_refs("trunk", "trunk"), "ABC-123", "Fix login")

    assert plan.task_branch == "feature/ABC-123-fix-login"
    assert plan.task_exists is False
    assert plan.clone_branch == "trunk"
    assert plan.default_branch == "trunk"


def test_explicit_override_is_used_and_validated() -> None:
    existing = select_branch(
        _refs("trunk", "trunk", "feature/ABC-123-fix-login"),
        "ABC-123",
        "Fix login",
        explicit_branch="feature/ABC-123-fix-login",
    )
    new = select_branch(
        _refs("trunk", "trunk"),
        "ABC-123",
        "Fix login",
        explicit_branch="release-candidate",
    )

    assert existing.task_exists is True
    assert new.task_exists is False
    assert new.task_branch == "release-candidate"
    assert new.convention.source == "explicit"


def test_explicit_branch_equal_to_default_is_rejected() -> None:
    with pytest.raises(BranchSelectionError) as exc_info:
        select_branch(
            _refs("trunk", "trunk"),
            "ABC-123",
            "Fix login",
            explicit_branch="trunk",
        )

    assert exc_info.value.code == "invalid_task_branch"


def test_branch_selector_inspects_the_remote_with_credentials() -> None:
    git = FakeGitRunner(
        remote_default="trunk",
        remote_heads=("trunk", "feature/ABC-123-fix-login"),
    )
    selector = BranchSelector(git)  # type: ignore[arg-type]

    plan = selector.resolve(
        clone_url="https://github.com/org/repo.git",
        token="fake-token",
        issue_key="ABC-123",
        summary="Fix login",
    )

    assert plan.task_branch == "feature/ABC-123-fix-login"
    assert plan.task_exists is True
    assert git.tokens == ["fake-token"]
    assert isinstance(plan, BranchPlan)


def test_branch_selector_wraps_remote_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    git = FakeGitRunner()

    def failing_ls_remote(*args, **kwargs):
        raise GitError(
            "Git command failed.",
            stderr="fatal: https://user:pass@github.com/org/repo.git",
        )

    monkeypatch.setattr(git, "ls_remote", failing_ls_remote)
    selector = BranchSelector(git)  # type: ignore[arg-type]

    with pytest.raises(BranchSelectionError) as exc_info:
        selector.resolve(
            clone_url="https://github.com/org/repo.git",
            token="fake-token",
            issue_key="ABC-123",
            summary="Fix login",
        )

    assert exc_info.value.code == "branch_selection_failed"
    assert "user:pass" not in " ".join(exc_info.value.diagnostics)
