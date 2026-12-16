"""Root ``CODE_FACTORY.md`` format, validation, and freshness rules.

Freshness depends only on the ``Last Updated`` date. Git history and
repository contents are never inspected to decide whether the profile is
stale.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

PROFILE_FILENAME = "CODE_FACTORY.md"
PROFILE_TITLE = "# Code Factory Repository Profile"
LAST_UPDATED_PREFIX = "Last Updated:"
STALE_AFTER_DAYS = 14
MAX_PROFILE_BYTES = 64 * 1024
REQUIRED_SECTIONS = (
    "## Repository",
    "## Languages",
    "## Structure",
    "## Build and Test",
    "## Branch Conventions",
)

_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ProfileFormatError(ValueError):
    """A generated or existing profile does not match the basic format."""


@dataclass(frozen=True)
class ProfileDecision:
    """Whether INIT must regenerate the profile and why."""

    required: bool
    reason: str
    last_updated: date | None = None


def profile_path(workspace_path: Path | str) -> Path:
    """Return the root profile path inside a Workspace."""
    return Path(workspace_path).resolve() / PROFILE_FILENAME


def parse_last_updated(text: str) -> date | None:
    """Return the single ``Last Updated`` date, or ``None`` when invalid."""
    values = [
        line.split(":", 1)[1].strip()
        for line in text.splitlines()
        if line.strip().startswith(LAST_UPDATED_PREFIX)
    ]
    if len(values) != 1:
        return None
    if not _DATE_PATTERN.fullmatch(values[0]):
        return None
    try:
        return date.fromisoformat(values[0])
    except ValueError:
        return None


def decide_init(path: Path | str, *, today: date) -> ProfileDecision:
    """Decide whether INIT is required.

    Missing, unreadable, malformed, future-dated, and older-than-14-calendar-
    day profiles are all regenerated. A profile exactly 14 days old is fresh.
    """
    target = Path(path)
    if not target.exists() or not target.is_file():
        return ProfileDecision(True, "missing")
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ProfileDecision(True, "unreadable")
    last_updated = parse_last_updated(text)
    if last_updated is None:
        return ProfileDecision(True, "invalid_date")
    if last_updated > today:
        return ProfileDecision(True, "future_date", last_updated)
    if (today - last_updated).days > STALE_AFTER_DAYS:
        return ProfileDecision(True, "stale", last_updated)
    return ProfileDecision(False, "fresh", last_updated)


def validate_profile(text: str) -> None:
    """Apply basic format validation before an INIT write."""
    if len(text.encode("utf-8")) > MAX_PROFILE_BYTES:
        raise ProfileFormatError("The generated profile is too large.")
    if not text.startswith(f"{PROFILE_TITLE}\n"):
        raise ProfileFormatError("The generated profile has no valid title.")
    if not text.endswith("\n"):
        raise ProfileFormatError("The generated profile must end with a newline.")
    if parse_last_updated(text) is None:
        raise ProfileFormatError("The generated profile has no valid Last Updated date.")
    for section in REQUIRED_SECTIONS:
        if section not in text:
            raise ProfileFormatError(f"The generated profile is missing {section!r}.")
