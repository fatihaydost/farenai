"""Primary-subtree DOM cleaner, untrusted delimiter framing, and bounded snapshot inspect tool."""

from __future__ import annotations

import asyncio
import html as html_lib
import json
import math
import re
import threading
from collections import Counter, OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import (
    BeautifulSoup,
    Comment,
    Declaration,
    Doctype,
    NavigableString,
    ProcessingInstruction,
    Tag,
)
from soupsieve import SelectorSyntaxError

from faren.delimiters import (
    UNTRUSTED_END,
    UNTRUSTED_FEEDBACK_END,
    UNTRUSTED_FEEDBACK_START,
    UNTRUSTED_START,
    escape_untrusted_delimiters,
)
from faren.errors import ModelCorrectableError
from faren.fetch.http_fetcher import is_pdf_magic
from faren.records.models import is_valid_http_url
from faren.sandbox.base import SnapshotReader
from faren.sources.models import SnapshotDoc

MAX_INITIAL_DOM_CHARS: int = 12_000
MAX_INSPECT_SELECTOR_CHARS: int = 256
MAX_INSPECT_OUTPUT_CHARS: int = 4_000
MAX_INSPECT_SERIALIZE_CHARS: int = 250_000
INSPECT_TIMEOUT_S: float = 2.0
DOM_PARSE_CACHE_MAX_ENTRIES: int = 4

_TRUNCATION_MARKER: str = "\n<!-- truncated -->"

_NON_TEXT_STRINGS: tuple[type[NavigableString], ...] = (
    Comment,
    ProcessingInstruction,
    Doctype,
    Declaration,
)

_STRIPPED_TAGS: tuple[str, ...] = (
    "script",
    "style",
    "svg",
    "noscript",
    "template",
    "iframe",
)

_EXACT_SEMANTIC_ATTRS: frozenset[str] = frozenset(
    {
        "href",
        "datetime",
        "id",
        "class",
        "title",
        "aria-label",
        "role",
    }
)

_LANDMARK_TAGS: frozenset[str] = frozenset(
    {
        "nav",
        "header",
        "footer",
        "aside",
        "head",
    }
)

_LANDMARK_ROLES: frozenset[str] = frozenset(
    {
        "navigation",
        "banner",
        "contentinfo",
        "complementary",
    }
)

_NON_CONTAINER_TAGS: frozenset[str] = frozenset(
    {
        "html",
        "head",
        "tr",
        "select",
        "optgroup",
        "datalist",
        "colgroup",
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "a",
        "span",
        "label",
        "button",
    }
)

_NON_RECORD_CHILD_TAGS: frozenset[str] = frozenset(
    {
        "br",
        "hr",
        "wbr",
        "meta",
        "link",
        "input",
        "option",
        "optgroup",
        "col",
        "colgroup",
        "source",
        "track",
        "param",
        "area",
        "base",
        "td",
        "th",
        "span",
        "b",
        "i",
        "u",
        "s",
        "em",
        "strong",
        "small",
        "sub",
        "sup",
        "mark",
        "abbr",
        "code",
        "kbd",
        "samp",
        "var",
        "q",
        "cite",
        "time",
        "img",
        "picture",
        "label",
        "button",
        "script",
        "style",
        "svg",
        "noscript",
        "template",
        "iframe",
    }
)


class _InspectCancelledError(Exception):
    """Internal sentinel raised when an in-flight inspect worker thread is cancelled."""


@dataclass(slots=True)
class _SubtreeStats:
    text_len: int
    descendant_tags: int
    has_descendant_href: bool
    has_self_or_descendant_href: bool


@dataclass(frozen=True, slots=True)
class CleanedDomResult:
    """Cleaned primary-subtree HTML and extracted grounding metadata for Explorer and Canary.

    ``original_chars`` records the character length of the raw input HTML before cleaning
    and truncation. ``plain_text``, ``resolved_hrefs``, and ``attribute_values`` are
    collected from the full cleaned primary subtree before ``cleaned_html`` is capped.
    """

    cleaned_html: str
    plain_text: str
    resolved_hrefs: tuple[str, ...]
    attribute_values: tuple[str, ...]
    truncated: bool
    original_chars: int


@dataclass(frozen=True, slots=True)
class InspectResult:
    """Bounded, untrusted-delimited output returned by the host-side ``inspect`` tool."""

    content: str
    raw_chars: int
    truncated: bool
    match_count: int | None


class DomParseCache:
    """Bounded, thread-safe LRU of cleaned inspect soups scoped to ONE agent session (m6/m10).

    Keys are ``(raw_bytes_path, sha256, content_type)`` from the immutable bundle manifest, so a
    cache hit skips both the snapshot read and the BeautifulSoup parse. Cached trees are only read
    (``select`` / bounded rendering) after insertion. The owning session must ``clear()`` it.
    """

    __slots__ = ("_entries", "_lock", "_max_entries")

    def __init__(self, max_entries: int = DOM_PARSE_CACHE_MAX_ENTRIES) -> None:
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError(f"max_entries must be an integer >= 1, got {max_entries!r}")
        self._max_entries: int = max_entries
        self._entries: OrderedDict[tuple[str, str, str], BeautifulSoup] = OrderedDict()
        self._lock: threading.Lock = threading.Lock()

    def get(self, key: tuple[str, str, str]) -> BeautifulSoup | None:
        with self._lock:
            soup = self._entries.get(key)
            if soup is not None:
                self._entries.move_to_end(key)
            return soup

    def put(self, key: tuple[str, str, str], soup: BeautifulSoup) -> None:
        with self._lock:
            self._entries[key] = soup
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def wrap_untrusted_snapshot(text: str) -> str:
    """Wrap untrusted snapshot text in explicit escaped delimiters."""
    return f"{UNTRUSTED_START}\n{escape_untrusted_delimiters(text)}\n{UNTRUSTED_END}"


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise _InspectCancelledError()


def _extract_charset(content_type: str | None) -> str | None:
    if not content_type:
        return None
    for part in content_type.split(";")[1:]:
        key, sep, value = part.partition("=")
        if sep and key.strip().lower() == "charset":
            candidate = value.strip().strip('"').strip("'").strip()
            if candidate:
                return candidate
    return None


def decode_snapshot_bytes(raw_bytes: bytes, *, content_type: str | None = None) -> str:
    """Decode raw snapshot bytes safely using declared charset or UTF-8 with replacement."""
    charset = _extract_charset(content_type)
    if charset is not None:
        try:
            decoded = raw_bytes.decode(charset, errors="replace")
        except (LookupError, ValueError):
            decoded = raw_bytes.decode("utf-8", errors="replace")
    else:
        decoded = raw_bytes.decode("utf-8", errors="replace")

    if decoded.startswith("\ufeff"):
        return decoded[1:]
    return decoded


def _is_semantic_attr(attr_name: str) -> bool:
    lower = attr_name.lower()
    if lower in _EXACT_SEMANTIC_ATTRS:
        return True
    return lower.startswith("data-") and len(lower) > 5


def _attr_value_to_str(raw_value: Any) -> str:
    if isinstance(raw_value, str):
        return raw_value.strip()
    if isinstance(raw_value, (list, tuple)):
        parts = [str(item).strip() for item in raw_value if str(item).strip()]
        return " ".join(parts)
    return ""


def _tag_roles(tag: Tag) -> frozenset[str]:
    raw_role = _attr_value_to_str(tag.attrs.get("role"))
    if not raw_role:
        return frozenset()
    return frozenset(raw_role.lower().split())


def _is_landmark(tag: Tag) -> bool:
    if tag.name.lower() in _LANDMARK_TAGS:
        return True
    return bool(_tag_roles(tag) & _LANDMARK_ROLES)


def _iter_subtree_tags(root: Tag) -> Iterator[Tag]:
    if root.name != "[document]":
        yield root
    yield from root.find_all(True)


def _normalized_text(tag: Tag) -> str:
    return " ".join(tag.get_text(separator=" ", strip=True).split())


def _has_meaningful_content(
    tag: Tag,
    *,
    include_self_attrs: bool = True,
    cancel_event: threading.Event | None = None,
) -> bool:
    if include_self_attrs and _attr_value_to_str(tag.attrs.get("href")):
        return True
    for node in tag.descendants:
        _check_cancelled(cancel_event)
        if isinstance(node, NavigableString) and not isinstance(node, _NON_TEXT_STRINGS):
            if str(node).strip():
                return True
        elif isinstance(node, Tag) and _attr_value_to_str(node.attrs.get("href")):
            return True
    return False


def _strip_noise_tags_and_comments(
    soup: BeautifulSoup,
    *,
    cancel_event: threading.Event | None = None,
) -> None:
    for node in list(
        soup.find_all(string=lambda text: isinstance(text, (Comment, ProcessingInstruction)))
    ):
        _check_cancelled(cancel_event)
        node.extract()
    for tag in list(soup.find_all(_STRIPPED_TAGS)):
        _check_cancelled(cancel_event)
        tag.decompose()


def _strip_non_semantic_attrs(
    root: Tag,
    *,
    cancel_event: threading.Event | None = None,
) -> None:
    for tag in _iter_subtree_tags(root):
        _check_cancelled(cancel_event)
        kept = {
            attr_name: attr_val
            for attr_name, attr_val in tag.attrs.items()
            if _is_semantic_attr(attr_name)
        }
        tag.attrs = kept


def _compact_html(raw_html: str) -> str:
    lines = [line.strip() for line in raw_html.splitlines() if line.strip()]
    return "\n".join(lines)


def _truncate_with_marker(text: str, max_chars: int) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    if max_chars <= len(_TRUNCATION_MARKER):
        return text[:max_chars], True
    prefix_budget = max_chars - len(_TRUNCATION_MARKER)
    return f"{text[:prefix_budget].rstrip()}{_TRUNCATION_MARKER}", True


def _format_opening_tag(tag: Tag) -> str:
    parts = [f"<{tag.name}"]
    for attr_name, raw_val in tag.attrs.items():
        if raw_val is None:
            parts.append(f" {attr_name}")
            continue
        if isinstance(raw_val, (list, tuple)):
            val_str = " ".join(str(item) for item in raw_val)
        else:
            val_str = str(raw_val)
        escaped_val = html_lib.escape(val_str, quote=True)
        parts.append(f' {attr_name}="{escaped_val}"')
    parts.append("/>" if tag.is_empty_element else ">")
    return "".join(parts)


def _render_tag_bounded(
    root: Tag,
    *,
    max_chars: int,
    cancel_event: threading.Event | None = None,
) -> tuple[str, bool]:
    """Iteratively serialize ``root`` to compact HTML, stopping once ``max_chars`` is reached."""
    if max_chars <= 0:
        return "", True

    stack: list[tuple[bool, Tag | NavigableString | str]] = []
    if root.name == "[document]":
        for child in reversed(list(root.children)):
            if isinstance(child, (Tag, NavigableString)):
                stack.append((True, child))
    else:
        stack.append((True, root))

    chunks: list[str] = []
    total_chars = 0
    last_ended_nl = True

    def _append(piece: str) -> bool:
        nonlocal total_chars, last_ended_nl
        chunks.append(piece)
        total_chars += len(piece)
        last_ended_nl = piece.endswith("\n")
        return total_chars >= max_chars

    while stack:
        _check_cancelled(cancel_event)
        is_node, item = stack.pop()

        if not is_node:
            if not isinstance(item, str):
                raise RuntimeError(f"Expected closing tag name str, got {type(item).__name__}")
            if _append(f"</{item}>"):
                return "".join(chunks), True
            continue

        if isinstance(item, Tag):
            if _append(_format_opening_tag(item)):
                return "".join(chunks), True
            if not item.is_empty_element:
                stack.append((False, item.name))
                for child in reversed(list(item.children)):
                    if isinstance(child, (Tag, NavigableString)):
                        stack.append((True, child))
            continue

        if isinstance(item, NavigableString) and not isinstance(item, _NON_TEXT_STRINGS):
            raw_text = str(item)
            if not raw_text:
                continue
            if not raw_text.strip():
                if "\n" in raw_text:
                    if chunks and not last_ended_nl and _append("\n"):
                        return "".join(chunks), True
                elif chunks and not last_ended_nl and _append(" "):
                    return "".join(chunks), True
                continue

            escaped = html_lib.escape(raw_text, quote=False)
            if "\n" in escaped:
                leading_ws_len = len(escaped) - len(escaped.lstrip())
                trailing_ws_start = len(escaped.rstrip())
                had_leading_nl = "\n" in escaped[:leading_ws_len]
                had_trailing_nl = "\n" in escaped[trailing_ws_start:]
                inner_lines = [line.strip() for line in escaped.splitlines() if line.strip()]
                piece = "\n".join(inner_lines)
                if had_leading_nl and chunks and not last_ended_nl:
                    piece = "\n" + piece
                if had_trailing_nl:
                    piece = piece + "\n"
            else:
                piece = escaped.lstrip() if last_ended_nl else escaped

            if piece and _append(piece):
                return "".join(chunks), True

    return "".join(chunks).strip("\n"), False


def _render_matches_bounded(
    matches: list[Tag],
    *,
    max_chars: int,
    cancel_event: threading.Event | None = None,
) -> tuple[str, bool]:
    """Incrementally serialize matched tags up to ``max_chars``, preventing nested amplification."""
    if max_chars <= 0:
        return "", True

    chunks: list[str] = []
    total_chars = 0

    for tag in matches:
        _check_cancelled(cancel_event)
        remaining = max_chars - total_chars
        if remaining <= 0:
            return "".join(chunks), True

        added_sep = False
        if chunks:
            chunks.append("\n")
            total_chars += 1
            remaining -= 1
            added_sep = True
            if remaining <= 0:
                return "".join(chunks), True

        piece, hit_limit = _render_tag_bounded(
            tag,
            max_chars=remaining,
            cancel_event=cancel_event,
        )
        if piece:
            chunks.append(piece)
            total_chars += len(piece)
        elif added_sep:
            chunks.pop()
            total_chars -= 1

        if hit_limit or total_chars >= max_chars:
            return "".join(chunks), True

    return "".join(chunks), False


def select_primary_content_subtree(soup: BeautifulSoup) -> Tag:
    """Select the primary content subtree of ``soup`` in O(N) time following C10 priority rules.

    Priority order:
    1. Non-empty ``<main>`` or ``[role="main"]`` (case-insensitive); ties prefer richer text
       then more descendant elements.
    2. Deepest non-landmark container (excluding ``<nav>``, ``<header>``, ``<footer>``,
       ``<aside>``, ``<head>``, ARIA landmark equivalents, and their descendants) with the
       highest count (``>= 3``) of same-tag repeating direct record-bearing children; ties
       prefer deeper tree depth first, then larger normalized text length.
    3. ``<body>`` if present.
    4. ``soup`` itself.
    """
    direct_root_tags = [child for child in soup.children if isinstance(child, Tag)]

    # Single iterative pre-order walk (skipping <head>) to avoid recursion and gather tree order.
    ordered: list[tuple[Tag, int, bool, list[Tag]]] = []
    walk_stack: list[tuple[Tag, int, bool]] = []
    for child in reversed(direct_root_tags):
        walk_stack.append((child, 0, False))

    while walk_stack:
        tag, depth, in_landmark = walk_stack.pop()
        tag_name = tag.name.lower()
        if tag_name == "head":
            continue
        node_in_landmark = in_landmark or _is_landmark(tag)
        child_tags = [
            child
            for child in tag.children
            if isinstance(child, Tag) and child.name.lower() != "head"
        ]
        ordered.append((tag, depth, node_in_landmark, child_tags))
        for child in reversed(child_tags):
            walk_stack.append((child, depth + 1, node_in_landmark))

    # Bottom-up O(N) memoization of normalized text length, descendant count, and href presence.
    stats_by_id: dict[int, _SubtreeStats] = {}
    for tag, _depth, _in_landmark, _child_tags in reversed(ordered):
        chunk_lens: list[int] = []
        descendant_tags = 0
        has_descendant_href = False

        for node in tag.children:
            if isinstance(node, Tag):
                child_stats = stats_by_id.get(id(node))
                if child_stats is None:
                    continue
                descendant_tags += 1 + child_stats.descendant_tags
                if child_stats.has_self_or_descendant_href:
                    has_descendant_href = True
                if child_stats.text_len > 0:
                    chunk_lens.append(child_stats.text_len)
            elif isinstance(node, NavigableString) and not isinstance(node, _NON_TEXT_STRINGS):
                tokens = str(node).split()
                if tokens:
                    chunk_lens.append(sum(len(tok) for tok in tokens) + len(tokens) - 1)

        text_len = sum(chunk_lens) + max(0, len(chunk_lens) - 1) if chunk_lens else 0
        self_href = bool(_attr_value_to_str(tag.attrs.get("href")))
        stats_by_id[id(tag)] = _SubtreeStats(
            text_len=text_len,
            descendant_tags=descendant_tags,
            has_descendant_href=has_descendant_href,
            has_self_or_descendant_href=self_href or has_descendant_href,
        )

    best_main: Tag | None = None
    best_main_score: tuple[int, int] = (-1, -1)
    for tag, _depth, _in_landmark, _child_tags in ordered:
        tag_name = tag.name.lower()
        if tag_name == "main" or "main" in _tag_roles(tag):
            st = stats_by_id[id(tag)]
            if st.text_len > 0 or st.has_descendant_href:
                score = (st.text_len, st.descendant_tags)
                if score > best_main_score:
                    best_main_score = score
                    best_main = tag

    if best_main is not None:
        return best_main

    best_container: Tag | None = None
    best_container_score: tuple[int, int, int] = (-1, -1, -1)
    for tag, depth, in_landmark, child_tags in ordered:
        if in_landmark:
            continue
        tag_name = tag.name.lower()
        if tag_name in _NON_CONTAINER_TAGS:
            continue

        same_tag_counts: Counter[str] = Counter()
        for child in child_tags:
            child_name = child.name.lower()
            if child_name in _NON_RECORD_CHILD_TAGS or _is_landmark(child):
                continue
            child_st = stats_by_id[id(child)]
            if child_st.text_len > 0 or child_st.has_self_or_descendant_href:
                same_tag_counts[child_name] += 1

        max_repeat = max(same_tag_counts.values(), default=0)
        if max_repeat >= 3:
            container_score = (max_repeat, depth, stats_by_id[id(tag)].text_len)
            if container_score > best_container_score:
                best_container_score = container_score
                best_container = tag

    if best_container is not None:
        return best_container

    if soup.body is not None:
        return soup.body

    return soup


def _collect_hrefs_and_attributes(
    root: Tag,
    *,
    base_url: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    resolved_hrefs: list[str] = []
    seen_hrefs: set[str] = set()
    attribute_values: list[str] = []
    seen_attrs: set[str] = set()

    for tag in _iter_subtree_tags(root):
        for attr_name, raw_val in tag.attrs.items():
            if not _is_semantic_attr(attr_name):
                continue
            normalized_val = _attr_value_to_str(raw_val)
            if not normalized_val:
                continue
            if normalized_val not in seen_attrs:
                seen_attrs.add(normalized_val)
                attribute_values.append(normalized_val)
            if attr_name.lower() == "href":
                try:
                    resolved = urljoin(base_url, normalized_val)
                except ValueError:
                    continue
                if is_valid_http_url(resolved) and resolved not in seen_hrefs:
                    seen_hrefs.add(resolved)
                    resolved_hrefs.append(resolved)

    return tuple(resolved_hrefs), tuple(attribute_values)


def clean_html_for_agent(
    html_text: str,
    *,
    base_url: str,
    max_chars: int = MAX_INITIAL_DOM_CHARS,
    whole_page: bool = False,
) -> CleanedDomResult:
    """Clean raw snapshot HTML, select the primary subtree, and extract grounding metadata.

    ``whole_page`` keeps the full ``<body>`` instead of the guessed main block.
    """
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError(f"max_chars must be an integer >= 1, got {max_chars!r}")
    if not isinstance(html_text, str):
        raise TypeError(f"html_text must be a str, got {type(html_text).__name__}")

    original_chars = len(html_text)
    if not html_text.strip():
        return CleanedDomResult(
            cleaned_html="",
            plain_text="",
            resolved_hrefs=(),
            attribute_values=(),
            truncated=False,
            original_chars=original_chars,
        )

    soup = BeautifulSoup(html_text, "lxml")
    _strip_noise_tags_and_comments(soup)
    primary = (soup.body or soup) if whole_page else select_primary_content_subtree(soup)
    _strip_non_semantic_attrs(primary)

    plain_text = _normalized_text(primary)
    resolved_hrefs, attribute_values = _collect_hrefs_and_attributes(primary, base_url=base_url)

    full_cleaned = escape_untrusted_delimiters(_compact_html(str(primary)))
    cleaned_html, truncated = _truncate_with_marker(full_cleaned, max_chars)

    return CleanedDomResult(
        cleaned_html=cleaned_html,
        plain_text=plain_text,
        resolved_hrefs=resolved_hrefs,
        attribute_values=attribute_values,
        truncated=truncated,
        original_chars=original_chars,
    )


def _validate_inspect_inputs(
    reader: SnapshotReader,
    *,
    selector: str | None,
    text_range: tuple[int, int] | None,
    doc_index: int,
    timeout_s: float,
) -> tuple[str | None, tuple[int, int] | None, int, float]:
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s)
        or timeout_s <= 0.0
    ):
        raise ValueError(f"timeout_s must be a positive finite number, got {timeout_s!r}")

    if isinstance(doc_index, bool) or not isinstance(doc_index, int):
        raise ModelCorrectableError(f"doc_index must be an integer, got {doc_index!r}")
    doc_count = len(reader.bundle.documents)
    if doc_index < 0 or doc_index >= doc_count:
        raise ModelCorrectableError(
            f"doc_index {doc_index} is out of range (bundle has {doc_count} document(s))"
        )

    validated_selector: str | None = None
    if selector is not None:
        if not isinstance(selector, str):
            raise ModelCorrectableError("selector must be a string")
        if len(selector) > MAX_INSPECT_SELECTOR_CHARS:
            raise ModelCorrectableError(
                f"selector exceeds maximum length of {MAX_INSPECT_SELECTOR_CHARS} characters "
                f"(got {len(selector)})"
            )
        if "\x00" in selector:
            raise ModelCorrectableError("selector must not contain NUL characters")
        stripped_selector = selector.strip()
        if not stripped_selector:
            raise ModelCorrectableError("selector must not be empty or whitespace-only")
        validated_selector = stripped_selector

    validated_range: tuple[int, int] | None = None
    if text_range is not None:
        if not isinstance(text_range, (tuple, list)) or len(text_range) != 2:
            raise ModelCorrectableError("text_range must be a (start, end) pair of integers")
        start, end = text_range
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, int)
            or not isinstance(end, int)
        ):
            raise ModelCorrectableError("text_range bounds must be integers (not booleans)")
        if start < 0 or end < start:
            raise ModelCorrectableError(
                f"text_range must satisfy 0 <= start <= end, got ({start}, {end})"
            )
        if start > MAX_INSPECT_SERIALIZE_CHARS:
            raise ModelCorrectableError(
                f"text_range start {start} exceeds maximum inspectable offset of "
                f"{MAX_INSPECT_SERIALIZE_CHARS}"
            )
        validated_range = (start, end)

    return validated_selector, validated_range, doc_index, float(timeout_s)


def _sync_inspect_snapshot(
    reader: SnapshotReader,
    *,
    selector: str | None,
    text_range: tuple[int, int] | None,
    doc_index: int,
    cancel_event: threading.Event | None = None,
    cache: DomParseCache | None = None,
) -> InspectResult:
    _check_cancelled(cancel_event)
    doc = reader.bundle.documents[doc_index]
    cache_key = (doc.raw_bytes_path, doc.sha256.lower(), doc.content_type)
    cached = cache.get(cache_key) if cache is not None else None
    if cached is not None:
        soup = cached
    else:
        raw_bytes = reader.read_bytes(doc)
        _check_cancelled(cancel_event)
        html_text = decode_snapshot_bytes(raw_bytes, content_type=doc.content_type)
        _check_cancelled(cancel_event)

        soup = BeautifulSoup(html_text, "lxml")
        if cache is not None:
            # M4a-1 m1: once the heavy BeautifulSoup parse finishes, complete fast noise
            # stripping and store the cleaned tree BEFORE raising on timeout cancellation so
            # subsequent inspect calls on >1 MB pages hit the cache instead of timing out again.
            _strip_noise_tags_and_comments(soup, cancel_event=None)
            _strip_non_semantic_attrs(soup, cancel_event=None)
            cache.put(cache_key, soup)
            _check_cancelled(cancel_event)
        else:
            _check_cancelled(cancel_event)
            _strip_noise_tags_and_comments(soup, cancel_event=cancel_event)
            _strip_non_semantic_attrs(soup, cancel_event=cancel_event)

    if text_range is None:
        serialize_limit = MAX_INSPECT_OUTPUT_CHARS + 1
    else:
        start, end = text_range
        serialize_limit = min(end, start + MAX_INSPECT_OUTPUT_CHARS + 1)

    match_count: int | None
    if selector is not None:
        _check_cancelled(cancel_event)
        try:
            matches = soup.select(selector)
        except (SelectorSyntaxError, ValueError, NotImplementedError) as exc:
            raise ModelCorrectableError(f"Invalid CSS selector {selector!r}: {exc}") from exc
        match_count = len(matches)
        if serialize_limit == 0:
            rendered = ""
        else:
            rendered, _ = _render_matches_bounded(
                matches,
                max_chars=serialize_limit,
                cancel_event=cancel_event,
            )
    else:
        match_count = None
        if serialize_limit == 0:
            rendered = ""
        else:
            target: Tag = (
                soup.body
                if soup.body is not None
                and _has_meaningful_content(soup.body, cancel_event=cancel_event)
                else soup
            )
            rendered, _ = _render_tag_bounded(
                target,
                max_chars=serialize_limit,
                cancel_event=cancel_event,
            )

    _check_cancelled(cancel_event)
    raw_snippet = rendered[text_range[0] : text_range[1]] if text_range is not None else rendered
    raw_chars = len(raw_snippet)
    capped_snippet, truncated = _truncate_with_marker(raw_snippet, MAX_INSPECT_OUTPUT_CHARS)
    wrapped = wrap_untrusted_snapshot(capped_snippet)

    return InspectResult(
        content=wrapped,
        raw_chars=raw_chars,
        truncated=truncated,
        match_count=match_count,
    )


async def inspect_snapshot(
    reader: SnapshotReader,
    *,
    selector: str | None = None,
    text_range: tuple[int, int] | None = None,
    doc_index: int = 0,
    timeout_s: float = INSPECT_TIMEOUT_S,
    cache: DomParseCache | None = None,
) -> InspectResult:
    """Inspect a cleaned snapshot document under strict selector, output, and timeout bounds.

    Pass a session-scoped ``DomParseCache`` to reuse the cleaned tree across repeated calls.
    """
    validated_selector, validated_range, validated_doc_index, validated_timeout = (
        _validate_inspect_inputs(
            reader,
            selector=selector,
            text_range=text_range,
            doc_index=doc_index,
            timeout_s=timeout_s,
        )
    )

    cancel_event = threading.Event()
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                _sync_inspect_snapshot,
                reader,
                selector=validated_selector,
                text_range=validated_range,
                doc_index=validated_doc_index,
                cancel_event=cancel_event,
                cache=cache,
            ),
            timeout=validated_timeout,
        )
    except TimeoutError as exc:
        cancel_event.set()
        raise ModelCorrectableError(
            f"Snapshot inspect timed out after {validated_timeout:.2f}s"
        ) from exc
    except BaseException:
        cancel_event.set()
        raise


_PDF_MEDIA_TYPES: frozenset[str] = frozenset({"application/pdf", "application/x-pdf"})
_JSON_MEDIA_TYPES: frozenset[str] = frozenset({"application/json", "text/json"})
_JSON_GROUNDING_MAX_INPUT_CHARS: int = 5_000_000
_JSON_GROUNDING_MAX_NODES: int = 20_000
_JSON_GROUNDING_MAX_URLS: int = 2_000
_JSON_URL_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "url",
        "href",
        "link",
        "uri",
        "permalink",
        "canonical_url",
        "detail_url",
        "source_url",
    }
)
_JSON_URL_FIELD_SUFFIXES: tuple[str, ...] = ("_url", "_href", "_link")
_URL_IN_TEXT_RE: re.Pattern[str] = re.compile(r"https?://[^\s'\"<>\\\]\)]+")
_URL_WHITESPACE_OR_CTRL_RE: re.Pattern[str] = re.compile(r"[\s\x00-\x1f\x7f]")


def _is_json_content_type(content_type: str) -> bool:
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type in _JSON_MEDIA_TYPES or media_type.endswith("+json")


def _extract_json_grounding(
    raw_text: str,
    *,
    base_url: str,
    max_text_chars: int | None = None,
) -> tuple[str, tuple[str, ...]] | None:
    """Parse bounded JSON and extract decoded scalar text plus resolved HTTP(S) URLs.

    Returns ``None`` when ``raw_text`` is empty, oversized, or not valid JSON.
    Every resolved URL originates verbatim from a JSON string value (absolute ``http(s)://``,
    root/dot-relative path, or URL-named field resolved via ``urljoin(base_url, ...)``) and
    must pass ``is_valid_http_url``.
    """
    if not raw_text.strip() or len(raw_text) > _JSON_GROUNDING_MAX_INPUT_CHARS:
        return None
    try:
        parsed: Any = json.loads(raw_text)
    except ValueError:
        return None

    text_parts: list[str] = []
    text_len = 0
    urls: list[str] = []
    seen_urls: set[str] = set()
    stack: list[tuple[str | None, Any]] = [(None, parsed)]
    visited = 0

    def _add_url(candidate: str) -> None:
        if len(urls) >= _JSON_GROUNDING_MAX_URLS:
            return
        if candidate not in seen_urls and is_valid_http_url(candidate):
            seen_urls.add(candidate)
            urls.append(candidate)

    while stack and visited < _JSON_GROUNDING_MAX_NODES:
        key, node = stack.pop()
        visited += 1

        if isinstance(node, dict):
            for k, v in reversed(list(node.items())):
                stack.append((str(k), v))
        elif isinstance(node, list):
            for item in reversed(node):
                stack.append((key, item))
        elif isinstance(node, str):
            normalized = " ".join(node.split())
            if normalized and (max_text_chars is None or text_len < max_text_chars):
                text_parts.append(normalized)
                text_len += len(normalized) + 1

            if len(urls) < _JSON_GROUNDING_MAX_URLS:
                stripped = node.strip()
                if (
                    stripped
                    and len(stripped) <= 2048
                    and not _URL_WHITESPACE_OR_CTRL_RE.search(stripped)
                ):
                    candidate: str | None = None
                    if stripped.startswith(("http://", "https://")):
                        candidate = stripped
                    elif stripped.startswith(("/", "./", "../")) and len(stripped) >= 2:
                        try:
                            candidate = urljoin(base_url, stripped)
                        except ValueError:
                            candidate = None
                    elif key is not None:
                        lower_key = key.lower()
                        if lower_key in _JSON_URL_FIELD_NAMES or lower_key.endswith(
                            _JSON_URL_FIELD_SUFFIXES
                        ):
                            try:
                                candidate = urljoin(base_url, stripped)
                            except ValueError:
                                candidate = None
                    if candidate is not None:
                        _add_url(candidate)

                for match in _URL_IN_TEXT_RE.finditer(node):
                    if len(urls) >= _JSON_GROUNDING_MAX_URLS:
                        break
                    _add_url(match.group(0).rstrip(".,;:"))
        elif isinstance(node, (int, float)) and not isinstance(node, bool):
            if max_text_chars is None or text_len < max_text_chars:
                num_str = str(node)
                text_parts.append(num_str)
                text_len += len(num_str) + 1

    plain = " ".join(text_parts)
    if max_text_chars is not None:
        plain = plain[:max_text_chars]
    return plain, tuple(urls)


def _clean_json_for_agent(
    raw_text: str,
    *,
    base_url: str,
    max_chars: int = MAX_INITIAL_DOM_CHARS,
) -> CleanedDomResult | None:
    """Clean a JSON snapshot document directly, preserving JSON syntax and resolved URLs."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError(f"max_chars must be an integer >= 1, got {max_chars!r}")
    extracted = _extract_json_grounding(raw_text, base_url=base_url)
    if extracted is None:
        return None
    decoded_text, resolved_hrefs = extracted
    raw_norm = " ".join(raw_text.split())
    plain_text = f"{decoded_text} {raw_norm}".strip() if decoded_text else raw_norm
    escaped_json = escape_untrusted_delimiters(raw_text.strip())
    cleaned_html, truncated = _truncate_with_marker(escaped_json, max_chars)
    return CleanedDomResult(
        cleaned_html=cleaned_html,
        plain_text=plain_text,
        resolved_hrefs=resolved_hrefs,
        attribute_values=(),
        truncated=truncated,
        original_chars=len(raw_text),
    )


def load_and_clean_primary_document(
    reader: SnapshotReader,
    *,
    max_chars: int = MAX_INITIAL_DOM_CHARS,
    whole_page: bool = False,
) -> CleanedDomResult:
    """Read, decode, and clean the primary snapshot document (blocking; call via ``to_thread``)."""
    primary_doc = reader.bundle.documents[0]
    raw_bytes = reader.read_bytes(primary_doc)
    raw_html = decode_snapshot_bytes(raw_bytes, content_type=primary_doc.content_type)
    if _is_json_content_type(primary_doc.content_type):
        json_cleaned = _clean_json_for_agent(
            raw_html,
            base_url=primary_doc.url,
            max_chars=max_chars,
        )
        if json_cleaned is not None:
            return json_cleaned
    return clean_html_for_agent(
        raw_html,
        base_url=primary_doc.url,
        max_chars=max_chars,
        whole_page=whole_page,
    )


def is_pdf_document(doc: SnapshotDoc, raw_bytes: bytes | None = None) -> bool:
    """Return True when ``doc`` represents a PDF document (magic bytes authoritative if given)."""
    if raw_bytes is not None:
        return is_pdf_magic(raw_bytes)
    media_type = doc.content_type.split(";", 1)[0].strip().lower()
    if media_type in _PDF_MEDIA_TYPES:
        return True
    return urlsplit(doc.url).path.lower().endswith(".pdf")


def format_captured_xhr_summary(
    reader: SnapshotReader,
    *,
    doc_index: int = 0,
    max_chars: int = 3_000,
) -> str | None:
    """Format a bounded, untrusted-delimited summary of ``captured_xhr`` on ``doc_index``."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError(f"max_chars must be an integer >= 1, got {max_chars!r}")
    docs = reader.bundle.documents
    if isinstance(doc_index, bool) or not isinstance(doc_index, int):
        return None
    if doc_index < 0 or doc_index >= len(docs):
        return None
    xhrs = docs[doc_index].captured_xhr
    if not xhrs:
        return None

    lines: list[str] = [f"Captured XHR responses for doc[{doc_index}] ({len(xhrs)} total):"]
    for idx, xhr in enumerate(xhrs):
        try:
            raw = reader.read_bytes(xhr)
            decoded = decode_snapshot_bytes(raw, content_type=xhr.content_type)
            byte_count = len(raw)
        except OSError:
            decoded = ""
            byte_count = 0
        compact_preview = " ".join(decoded[:240].split())
        if len(decoded) > 240:
            compact_preview = compact_preview[:237] + "..."
        lines.append(
            f"- xhr_index={idx} {xhr.method} {xhr.status_code} {xhr.url} "
            f"({xhr.content_type}, {byte_count} bytes) preview: {compact_preview}"
        )

    combined = escape_untrusted_delimiters("\n".join(lines))
    capped, _ = _truncate_with_marker(combined, max_chars)
    return wrap_untrusted_snapshot(capped)


def inspect_captured_xhr(
    reader: SnapshotReader,
    *,
    doc_index: int = 0,
    xhr_index: int = 0,
    text_range: tuple[int, int] | None = None,
    max_chars: int = MAX_INSPECT_OUTPUT_CHARS,
) -> InspectResult:
    """Inspect a captured XHR response body under strict bounds and untrusted framing."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError(f"max_chars must be an integer >= 1, got {max_chars!r}")
    if isinstance(doc_index, bool) or not isinstance(doc_index, int):
        raise ModelCorrectableError(f"doc_index must be an integer, got {doc_index!r}")
    docs = reader.bundle.documents
    if doc_index < 0 or doc_index >= len(docs):
        raise ModelCorrectableError(
            f"doc_index {doc_index} is out of range (bundle has {len(docs)} document(s))"
        )
    xhrs = docs[doc_index].captured_xhr
    if isinstance(xhr_index, bool) or not isinstance(xhr_index, int):
        raise ModelCorrectableError(f"xhr_index must be an integer, got {xhr_index!r}")
    if xhr_index < 0 or xhr_index >= len(xhrs):
        raise ModelCorrectableError(
            f"xhr_index {xhr_index} is out of range (doc[{doc_index}] has {len(xhrs)} captured XHR)"
        )

    validated_range: tuple[int, int] | None = None
    if text_range is not None:
        if not isinstance(text_range, (tuple, list)) or len(text_range) != 2:
            raise ModelCorrectableError("text_range must be a (start, end) pair of integers")
        start, end = text_range
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, int)
            or not isinstance(end, int)
        ):
            raise ModelCorrectableError("text_range bounds must be integers (not booleans)")
        if start < 0 or end < start:
            raise ModelCorrectableError(
                f"text_range must satisfy 0 <= start <= end, got ({start}, {end})"
            )
        if start > MAX_INSPECT_SERIALIZE_CHARS:
            raise ModelCorrectableError(
                f"text_range start {start} exceeds maximum inspectable offset of "
                f"{MAX_INSPECT_SERIALIZE_CHARS}"
            )
        validated_range = (start, end)

    xhr = xhrs[xhr_index]
    raw = reader.read_bytes(xhr)
    decoded = decode_snapshot_bytes(raw, content_type=xhr.content_type)
    raw_snippet = (
        decoded[validated_range[0] : validated_range[1]] if validated_range is not None else decoded
    )
    raw_chars = len(raw_snippet)
    header = (
        f"XHR[{xhr_index}] {xhr.method} {xhr.status_code} {xhr.url} "
        f"({xhr.content_type}, {len(raw)} bytes)\n"
    )
    escaped_body = escape_untrusted_delimiters(raw_snippet)
    capped_body, truncated = _truncate_with_marker(escaped_body, max_chars)
    wrapped = wrap_untrusted_snapshot(escape_untrusted_delimiters(header) + capped_body)
    return InspectResult(
        content=wrapped,
        raw_chars=raw_chars,
        truncated=truncated,
        match_count=None,
    )


def collect_captured_xhr_grounding_text(
    reader: SnapshotReader,
    *,
    doc_index: int = 0,
    max_chars: int = MAX_INITIAL_DOM_CHARS,
) -> tuple[str, tuple[str, ...]]:
    """Collect bounded plain text and valid HTTP URLs from ``captured_xhr`` for Canary grounding."""
    docs = reader.bundle.documents
    if doc_index < 0 or doc_index >= len(docs):
        return "", ()
    xhrs = docs[doc_index].captured_xhr
    if not xhrs:
        return "", ()

    text_parts: list[str] = []
    urls: list[str] = []
    seen_urls: set[str] = set()
    budget = max_chars
    for xhr in xhrs:
        if budget <= 0:
            break
        try:
            raw = reader.read_bytes(xhr)
            decoded = decode_snapshot_bytes(raw, content_type=xhr.content_type)
        except OSError:
            continue
        snippet = decoded[:budget]
        json_grounding: tuple[str, tuple[str, ...]] | None = None
        if _is_json_content_type(xhr.content_type) or decoded.lstrip()[:1] in {"{", "["}:
            json_grounding = _extract_json_grounding(
                decoded,
                base_url=xhr.url or docs[doc_index].url,
                max_text_chars=budget,
            )
        if json_grounding is not None:
            json_text, json_urls = json_grounding
            for candidate in json_urls:
                if candidate not in seen_urls:
                    seen_urls.add(candidate)
                    urls.append(candidate)
            combined_norm = " ".join(f"{json_text} {snippet}".split())
            if combined_norm:
                piece = combined_norm[:budget]
                text_parts.append(piece)
                budget -= len(piece) + 1
        else:
            normalized = " ".join(snippet.split())
            if normalized:
                text_parts.append(normalized)
                budget -= len(normalized) + 1
        for match in _URL_IN_TEXT_RE.finditer(snippet):
            candidate = match.group(0).rstrip(".,;:")
            if candidate not in seen_urls and is_valid_http_url(candidate):
                seen_urls.add(candidate)
                urls.append(candidate)

    return " ".join(text_parts)[:max_chars], tuple(urls)


__all__ = [
    "DOM_PARSE_CACHE_MAX_ENTRIES",
    "INSPECT_TIMEOUT_S",
    "MAX_INITIAL_DOM_CHARS",
    "MAX_INSPECT_OUTPUT_CHARS",
    "MAX_INSPECT_SELECTOR_CHARS",
    "MAX_INSPECT_SERIALIZE_CHARS",
    "UNTRUSTED_END",
    "UNTRUSTED_FEEDBACK_END",
    "UNTRUSTED_FEEDBACK_START",
    "UNTRUSTED_START",
    "CleanedDomResult",
    "DomParseCache",
    "InspectResult",
    "clean_html_for_agent",
    "collect_captured_xhr_grounding_text",
    "decode_snapshot_bytes",
    "escape_untrusted_delimiters",
    "format_captured_xhr_summary",
    "inspect_captured_xhr",
    "inspect_snapshot",
    "is_pdf_document",
    "load_and_clean_primary_document",
    "select_primary_content_subtree",
    "wrap_untrusted_snapshot",
]
