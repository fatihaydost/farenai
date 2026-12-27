"""Safety net for pages that are called "legitimately empty" for suspiciously long."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

EMPTY_STREAK_WINDOW: timedelta = timedelta(hours=72)
MIN_EMPTY_CHECKS: int = 3
# One empty answer is often a hiccup of the site, so the records are not dropped right away.
EMPTY_CONFIRM_WINDOW: timedelta = timedelta(hours=1)


def should_escalate_empty_streak(
    *,
    empty_since: datetime | None,
    now: datetime,
    window: timedelta = EMPTY_STREAK_WINDOW,
) -> bool:
    """True once a source has been empty for ``window``; ``None`` means no streak is running."""
    return empty_since is not None and now - empty_since >= window


def is_empty_confirmed(
    *,
    empty_since: datetime | None,
    held_checks: int,
    now: datetime,
) -> bool:
    """With the current empty check, is the page empty often and long enough to believe it?"""
    return (
        empty_since is not None
        and held_checks + 1 >= MIN_EMPTY_CHECKS
        and now - empty_since >= EMPTY_CONFIRM_WINDOW
    )


def seen_empty_enough(recent_counts: Sequence[int]) -> bool:
    """With the current empty check, were the last ``MIN_EMPTY_CHECKS`` checks all empty?

    ``recent_counts`` holds earlier healthy runs, newest first. Two checks a week apart say little.
    """
    earlier = recent_counts[: MIN_EMPTY_CHECKS - 1]
    return len(earlier) == MIN_EMPTY_CHECKS - 1 and not any(earlier)


__all__ = [
    "EMPTY_CONFIRM_WINDOW",
    "EMPTY_STREAK_WINDOW",
    "MIN_EMPTY_CHECKS",
    "is_empty_confirmed",
    "seen_empty_enough",
    "should_escalate_empty_streak",
]
