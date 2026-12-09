"""Semantic Jira transition selection.

Transition names and statuses vary per Jira workflow, so Code Factory never
hardcodes transition IDs or statuses. It compares the names/destinations the
server advertises and selects a Review or On Hold transition semantically.
When nothing suitable exists, publication records that explicitly instead of
guessing.
"""

from __future__ import annotations

import re

from ..mcp.tools import TransitionOption

_REVIEW_ALIASES = (
    "in review",
    "ready for review",
    "code review",
    "review",
)
_ON_HOLD_ALIASES = (
    "on hold",
    "on-hold",
    "hold",
)


def _text(option: TransitionOption) -> str:
    return f"{option.name} {option.target_status or ''}".casefold()


def _word(alias: str, text: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", text) is not None


def _best(options: list[TransitionOption], aliases: tuple[str, ...]) -> TransitionOption | None:
    scored: list[tuple[int, TransitionOption]] = []
    for option in options:
        text = _text(option)
        for rank, alias in enumerate(aliases):
            if _word(alias, text):
                # Earlier (more specific) aliases win; a destination status
                # match is preferred over only a transition name match.
                score = (len(aliases) - rank) * 10
                if option.target_status and _word(alias, option.target_status.casefold()):
                    score += 5
                scored.append((score, option))
                break
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        # Ambiguous: two distinct transitions look equally suitable.
        return None
    return scored[0][1]


def match_review_transition(options: list[TransitionOption]) -> TransitionOption | None:
    """Return the transition that moves the issue into Review, if any."""
    return _best(options, _REVIEW_ALIASES)


def match_on_hold_transition(options: list[TransitionOption]) -> TransitionOption | None:
    """Return the transition that puts the issue On Hold.

    A destination literally named ``Blocked`` is never selected: the
    architecture forbids using a Blocked state.
    """
    candidates = [option for option in options if "blocked" not in _text(option)]
    return _best(candidates, _ON_HOLD_ALIASES)


__all__ = [
    "match_on_hold_transition",
    "match_review_transition",
]
