"""Deterministic page-layout signature: did the template change, or only its items?

A signature is the set of root-to-node tag paths of a page. Item texts and counts do not matter,
so two listings from one template are identical, while a redesign replaces most paths.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, Tag

_IGNORED_TAGS: frozenset[str] = frozenset(
    {"script", "style", "noscript", "template", "link", "meta", "br", "svg", "head"}
)
_CLASS_PART_RE: re.Pattern[str] = re.compile(r"[-_]+")
_MIN_HASH_PART_CHARS: int = 5

LAYOUT_CHANGED_THRESHOLD: float = 0.6
"""Below this share the page is a new layout. On the calibration pages every legitimately empty
page scored at least 0.80 and most redesigns below 0.51; anything in between goes to the LLM."""
MIN_LAYOUT_PATHS: int = 4


def _is_generated_class(token: str) -> bool:
    """True for build-generated tokens such as ``css-1x9a2b`` or ``post-10432``."""
    for part in _CLASS_PART_RE.split(token):
        digits = sum(ch.isdigit() for ch in part)
        if digits == 0:
            continue
        if digits == len(part) or (len(part) >= _MIN_HASH_PART_CHARS and digits >= 1):
            return True
    return False


def _segment(node: Tag) -> str:
    # Root classes carry page state ("js", "logged-out") and would rename every path below them.
    if node.name in ("html", "body"):
        return node.name
    raw = node.get("class")
    tokens = raw if isinstance(raw, list) else str(raw).split() if raw else []
    for token in tokens:
        if not _is_generated_class(token):
            return f"{node.name}.{token.lower()}"
    return node.name


def compute_layout_signature(html_text: str, *, max_depth: int = 12) -> frozenset[str]:
    """Return the set of tag paths (``tag.first-class`` segments) down to ``max_depth``."""
    paths: set[str] = set()
    stack: list[tuple[Tag, str, int]] = [(BeautifulSoup(html_text, "lxml"), "", 0)]
    while stack:
        parent, prefix, depth = stack.pop()
        if depth >= max_depth:
            continue
        for child in parent.children:
            if not isinstance(child, Tag) or child.name in _IGNORED_TAGS:
                continue
            path = f"{prefix}/{_segment(child)}"
            paths.add(path)
            stack.append((child, path, depth + 1))
    return frozenset(paths)


def known_layout_share(current: frozenset[str], baseline: frozenset[str]) -> float | None:
    """Share of the current page's paths that the baseline page already had.

    Emptying a list only removes paths, so a legitimately empty page keeps a high share; a
    redesign introduces unknown paths. ``None`` when either page is too small to compare.
    """
    if min(len(current), len(baseline)) < MIN_LAYOUT_PATHS:
        return None
    return len(current & baseline) / len(current)


__all__ = [
    "LAYOUT_CHANGED_THRESHOLD",
    "MIN_LAYOUT_PATHS",
    "compute_layout_signature",
    "known_layout_share",
]
