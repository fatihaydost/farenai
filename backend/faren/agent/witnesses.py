"""Witnesses: stored records whose key can still be seen on a new version of the page.

After a redesign nobody knows what the right output is, but the page itself still shows many of the
records found before. Those records are evidence: a page that shows them is not empty, and code
that reads the page correctly must return them. The probe is deterministic, uses no LLM and never
puts a stored value into a prompt.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from faren.agent.dom_inspector import decode_snapshot_bytes
from faren.records.models import KEY_SEPARATOR, RecordSchema, normalize_key_value
from faren.sandbox.base import SnapshotReader

MIN_WITNESSES: int = 3
"""With fewer shared records the field checks cannot tell a swapped field from a changed one."""
MIN_PROBE_RECALL: float = 0.8
"""The probe must see this share of the stored records on the page they came from."""
MIN_TRIAGE_WITNESSES: int = 2
TRIAGE_SHARE: float = 0.5
MIN_TEXT_KEY_CHARS: int = 4
"""Shorter values ("5", "A1") turn up on any page by chance."""
TRIAGE_SHARE_NEW_LAYOUT: float = 0.2

_PAGE_CHROME: tuple[str, ...] = ("nav", "header", "footer", "aside")
_INVISIBLE: tuple[str, ...] = ("script", "style", "noscript", "template")
_EMPTY_NOUNS = (
    r"announcements?|items?|records?|results?|entries|grants?|listings?|calls?|vacanc(?:y|ies)|"
    r"jobs?|positions?|openings?|opportunit(?:y|ies)|tenders?|events?|alerts?|notices?|news|posts?"
)
_EMPTY_NOUNS_TR = r"başvuru|duyuru|kayıt|ilan|sonuç|çağrı|ihale|etkinlik|haber|pozisyon"
_EMPTY_LIST_RE: re.Pattern[str] = re.compile(
    rf"\bno\s+(?:\w+\s+){{0,3}}(?:{_EMPTY_NOUNS})\b"
    rf"|\b0\s+(?:{_EMPTY_NOUNS})\b"
    r"|\bcurrently\s+empty\b|\bnothing\s+(?:found|to\s+show)\b|\bliste\s+boş\b"
    rf"|\b(?:{_EMPTY_NOUNS_TR})\w*\s+(?:yok|bulunma\w*|bulunamadı|bulunmuyor)\b",
    re.IGNORECASE,
)


def _normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()


def _visible_soup(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all([*_INVISIBLE, *_PAGE_CHROME]):
        tag.decompose()
    return soup


def visible_keys(
    html: str,
    page_url: str,
    keys: AbstractSet[str],
    schema: RecordSchema,
    record_key: Sequence[str],
) -> frozenset[str]:
    """Return the record keys that the main part of the page shows.

    A URL must be the target of a link; its title is not enough, because announcement pages reuse
    titles. Any other value must appear as a whole phrase in the text or as an attribute value.
    """
    base_tag = BeautifulSoup(html, "lxml").select_one("base[href]")
    base = urljoin(page_url, str(base_tag["href"])) if base_tag is not None else page_url
    soup = _visible_soup(html)
    links: set[str] = set()
    for tag in soup.select("[href]"):
        try:
            links.add(normalize_key_value(urljoin(base, str(tag["href"]).strip())))
        except ValueError:
            continue
    text = _normalize_text(soup.get_text(" "))
    attributes = {
        _normalize_text(value)
        for tag in soup.find_all(True)
        for value in tag.attrs.values()
        if isinstance(value, str)
    }
    types = {field.name: field.type for field in schema.fields}

    def _seen(part: str, field_type: str | None) -> bool:
        if field_type == "url":
            return part in links
        phrase = _normalize_text(part)
        if len(phrase) < MIN_TEXT_KEY_CHARS:
            return False
        return phrase in attributes or (
            phrase in text and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None
        )

    found: set[str] = set()
    for key in keys:
        parts = key.split(KEY_SEPARATOR)
        if len(parts) == len(record_key) and all(
            _seen(part, types.get(name)) for part, name in zip(parts, record_key, strict=True)
        ):
            found.add(key)
    return frozenset(found)


def _read_html(reader: SnapshotReader) -> tuple[str, str] | None:
    doc = reader.bundle.documents[0]
    if "html" not in doc.content_type.lower():
        return None
    try:
        raw = reader.read_bytes(doc)
    except (OSError, KeyError, ValueError):
        return None
    return decode_snapshot_bytes(raw, content_type=doc.content_type), doc.url


def find_witnesses(
    reader: SnapshotReader,
    baseline: SnapshotReader | None,
    stored_keys: AbstractSet[str],
    schema: RecordSchema,
    record_key: Sequence[str],
) -> frozenset[str] | None:
    """Stored keys visible on the page, or ``None`` when the probe cannot judge this source.

    The probe is first tried on the page the records came from. Where it does not see them there
    (keys computed by the extractor, PDF or JSON sources), their absence elsewhere means nothing.
    """
    if not stored_keys or baseline is None:
        return None
    old, new = _read_html(baseline), _read_html(reader)
    if old is None or new is None:
        return None
    seen_before = visible_keys(old[0], old[1], stored_keys, schema, record_key)
    if len(seen_before) < MIN_PROBE_RECALL * len(stored_keys):
        return None
    return visible_keys(new[0], new[1], stored_keys, schema, record_key)


def allowed_missing_witnesses(count: int) -> int:
    """How many of ``count`` witnesses an extractor may miss (a teaser, a pinned old item)."""
    return max(count // 10, 1 if count >= 5 else 0)


def says_list_is_empty(html: str) -> bool:
    """True when the main part of the page states that there is nothing to list."""
    return _EMPTY_LIST_RE.search(" ".join(_visible_soup(html).get_text(" ").split())) is not None


__all__ = [
    "MIN_PROBE_RECALL",
    "MIN_TRIAGE_WITNESSES",
    "MIN_WITNESSES",
    "TRIAGE_SHARE",
    "TRIAGE_SHARE_NEW_LAYOUT",
    "allowed_missing_witnesses",
    "find_witnesses",
    "says_list_is_empty",
    "visible_keys",
]
