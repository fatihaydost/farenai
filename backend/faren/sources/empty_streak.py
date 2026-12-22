"""Safety net for pages that are called "legitimately empty" for suspiciously long."""

from __future__ import annotations

from datetime import datetime, timedelta

EMPTY_STREAK_WINDOW: timedelta = timedelta(hours=72)


def should_escalate_empty_streak(
    *,
    empty_since: datetime | None,
    now: datetime,
    window: timedelta = EMPTY_STREAK_WINDOW,
) -> bool:
    """True once a source has been empty for ``window``; ``None`` means no streak is running."""
    return empty_since is not None and now - empty_since >= window


__all__ = ["EMPTY_STREAK_WINDOW", "should_escalate_empty_streak"]
