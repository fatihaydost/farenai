"""Deterministic page-layout signature: did the template change, or only its items?

A signature is the set of root-to-node tag paths of a page. Item texts and counts do not matter,
so two listings from one template are identical, while a redesign replaces most paths.
"""

from __future__ import annotations

import re
from collections import Counter

from bs4 import BeautifulSoup, Tag

from faren.agent.dom_inspector import decode_snapshot_bytes
from faren.sandbox.base import SnapshotReader

_IGNORED_TAGS: frozenset[str] = frozenset(
    {"script", "style", "noscript", "template", "link", "meta", "br", "svg", "head"}
)
_CLASS_PART_RE: re.Pattern[str] = re.compile(r"[-_]+")
_MIN_HASH_PART_CHARS: int = 5

LAYOUT_CHANGED_THRESHOLD: float = 0.6
"""Below this share the page is a new layout. On the calibration pages every legitimately empty
page scored at least 0.80 and most redesigns below 0.51; anything in between goes to the LLM."""
MIN_LAYOUT_PATHS: int = 4
MIN_REPEATED_ITEMS: int = 3
_MIN_ITEM_TEXT_CHARS: int = 10
_CHROME_TAGS: frozenset[str] = frozenset({"nav", "header", "footer", "aside", "form", "select"})


def _is_generated_class(token: str) -> bool:
    """True for build-generated tokens such as ``css-1x9a2b`` or ``post-10432``."""
    for part in _CLASS_PART_RE.split(token):
        digits = sum(ch.isdigit() for ch in part)
        if digits == 0:
            continue
        if digits == len(part) or (len(part) >= _MIN_HASH_PART_CHARS and digits >= 1):
            return True
    return False


def tag_segment(node: Tag) -> str:
    """Tag name with its first hand-written class, for example ``li.card``."""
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
            path = f"{prefix}/{tag_segment(child)}"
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


def has_new_layout(current: SnapshotReader, baseline: SnapshotReader) -> bool:
    """True when most tag paths of the current page are unknown to the baseline page."""
    signatures: list[frozenset[str]] = []
    for reader in (current, baseline):
        doc = reader.bundle.documents[0]
        if "html" not in doc.content_type.lower():
            return False
        try:
            raw = reader.read_bytes(doc)
        except (OSError, KeyError, ValueError):
            return False
        signatures.append(
            compute_layout_signature(decode_snapshot_bytes(raw, content_type=doc.content_type))
        )
    known = known_layout_share(signatures[0], signatures[1])
    return known is not None and known < LAYOUT_CHANGED_THRESHOLD


def _repeated_groups(html_text: str) -> dict[tuple[str, str], int]:
    """Largest run of same-shaped siblings per (parent, child) shape, outside page chrome."""
    groups: dict[tuple[str, str], int] = {}
    for parent in BeautifulSoup(html_text, "lxml").find_all(True):
        if parent.name in _CHROME_TAGS or parent.find_parent(list(_CHROME_TAGS)) is not None:
            continue
        counts: Counter[str] = Counter()
        for child in parent.find_all(True, recursive=False):
            if child.name in _IGNORED_TAGS:
                continue
            if len(" ".join(child.get_text(" ").split())) >= _MIN_ITEM_TEXT_CHARS:
                counts[tag_segment(child)] += 1
        for segment, count in counts.items():
            shape = (tag_segment(parent), segment)
            groups[shape] = max(groups.get(shape, 0), count)
    return groups


def is_redesigned_listing(current_html: str, baseline_html: str, *, min_items: int = 1) -> bool:
    """True when the page has a new layout *and* visibly lists items in it.

    An unknown layout alone is not enough: a rich "no results" block or a renamed page wrapper
    also looks new. The page must show a repeated structure the baseline did not have.
    """
    known = known_layout_share(
        compute_layout_signature(current_html), compute_layout_signature(baseline_html)
    )
    if known is None or known >= LAYOUT_CHANGED_THRESHOLD:
        return False
    before = _repeated_groups(baseline_html)
    needed = max(MIN_REPEATED_ITEMS, min_items)
    return any(
        count >= needed and shape not in before
        for shape, count in _repeated_groups(current_html).items()
    )


__all__ = [
    "LAYOUT_CHANGED_THRESHOLD",
    "MIN_LAYOUT_PATHS",
    "MIN_REPEATED_ITEMS",
    "compute_layout_signature",
    "has_new_layout",
    "is_redesigned_listing",
    "known_layout_share",
    "tag_segment",
]
