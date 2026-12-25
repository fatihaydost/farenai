"""Witnesses: stored records whose key can still be seen on a new version of the page.

After a redesign nobody knows what the right output is, but the page itself still shows many of the
records found before. Those records are evidence: a page that shows them is not empty, and code
that reads the page correctly must return them. The probe is deterministic, uses no LLM and never
puts a stored value into a prompt.

Witnesses only speak for old records. The rest of the list is found by shape: every place on the
page built like the place of a witness (same tag path) is a **slot** that should hold a record.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from faren.agent.dom_inspector import UNTRUSTED_END, UNTRUSTED_START, decode_snapshot_bytes
from faren.agent.layout_signature import tag_segment
from faren.records.models import KEY_SEPARATOR, RecordSchema, normalize_key_value
from faren.sandbox.base import SnapshotReader

MIN_WITNESSES: int = 3
"""With fewer shared records the field checks cannot tell a swapped field from a changed one."""
MIN_EXACT_WITNESSES: int = 2
"""Enough when every stored field of every witness is reproduced and the slots are known."""
MIN_LIST_FOR_ONE_ODD_ENTRY: int = 5
"""From this size on, one missing entry may be an advert or a pinned item: a person decides."""
MIN_PROBE_RECALL: float = 0.8
"""The probe must see this share of the stored records on the page they came from."""
MIN_TRIAGE_WITNESSES: int = 2
MIN_SLOT_USE: float = 0.9
"""Share of the old page's slots the stored records must fill; a filtered source fills fewer."""
MAX_SLOT_TEXT_CHARS: int = 400
MAX_SELECTOR_STEPS: int = 5
_CLASS_RE: re.Pattern[str] = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,31}")
MAX_CLASS_WORDS: int = 4
MAX_TEXTS_PER_ENTRY: float = 1.5
TRIAGE_SHARE: float = 0.2
MIN_TEXT_KEY_CHARS: int = 4
"""Shorter values ("5", "A1") turn up on any page by chance."""

_PAGE_CHROME: tuple[str, ...] = ("nav", "header", "footer", "aside")
_ENTRY_TAGS: tuple[str, ...] = ("article", "li", "tr", "main")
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
    rf"|\b(?:{_EMPTY_NOUNS_TR})\w*\s+(?:yok\w*|bulunma\w*)\b"
    r"|\b(?:bulunamadı|bulunamamıştır|bulunmuyor|bulunmamaktadır|eklenmemiş\w*)\b",
    re.IGNORECASE,
)


def _normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()


def _visible_soup(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all([*_INVISIBLE, *_PAGE_CHROME]):
        # An entry may have a header of its own; only the page's header is no content.
        if tag.name in ("header", "footer") and tag.find_parent(_ENTRY_TAGS) is not None:
            continue
        if not tag.decomposed:
            tag.decompose()
    return soup


def _is_plain_class(token: str) -> bool:
    """Class names come from the page and end up in prompts, so sentences are not accepted."""
    words = [word for word in re.split(r"[-_]+", token) if word]
    return _CLASS_RE.fullmatch(token) is not None and len(words) <= MAX_CLASS_WORDS


def _climb(tags: Sequence[Tag], values: Sequence[str], witnesses: AbstractSet[str]) -> list[Tag]:
    """Replace each tag by the largest element around it that still belongs to one record.

    No element may hold two known records. Going up may put several values into one element only
    if they look like one entry (title and "PDF" link) and not like neighbours (a row of cards).
    """
    texts = {text for tag in tags if (text := _normalize_text(tag.get_text(" ")))}
    distinct = len(set(values))
    least = (len(texts) if len(texts) * 2 >= distinct else distinct) / MAX_TEXTS_PER_ENTRY
    current = list(tags)
    while True:
        parents = [tag.parent for tag in current]
        if any(parent is None or parent.name in ("main", "body", "html") for parent in parents):
            return current
        inside: dict[int, list[str]] = defaultdict(list)
        for parent, value in zip(parents, values, strict=True):
            if value not in inside[id(parent)]:
                inside[id(parent)].append(value)
        if any(len(witnesses & set(found)) > 1 for found in inside.values()):
            return current
        if len(inside) < least and not _same_column(list(inside.values()), witnesses):
            return current
        current = [parent for parent in parents if parent is not None]


def _same_column(groups: Sequence[Sequence[str]], witnesses: AbstractSet[str]) -> bool:
    """True when all groups are equally long and hold their known record at the same position.

    That is a column of a table; among cards laid out in rows, known records stand anywhere.
    """
    positions = [i for group in groups for i, value in enumerate(group) if value in witnesses]
    return (
        len({len(group) for group in groups}) == 1
        and len(positions) >= MIN_WITNESSES
        and len(set(positions)) == 1
    )


@dataclass(frozen=True, slots=True)
class _RecordList:
    path: str
    slots: tuple[frozenset[str], ...]
    selector: str


class _Page:
    """The main part of a page: link targets, text and attribute values."""

    def __init__(self, html: str, page_url: str) -> None:
        base_tag = BeautifulSoup(html, "lxml").select_one("base[href]")
        self._base = urljoin(page_url, str(base_tag["href"])) if base_tag is not None else page_url
        self._soup = _visible_soup(html)
        self._links = {
            link for tag in self._soup.select("[href]") if (link := self._target(tag)) is not None
        }
        self._text = _normalize_text(self._soup.get_text(" "))
        self._attributes = {
            _normalize_text(value)
            for tag in self._soup.find_all(True)
            for value in tag.attrs.values()
            if isinstance(value, str)
        }

    def _target(self, tag: Tag) -> str | None:
        try:
            return normalize_key_value(urljoin(self._base, str(tag["href"]).strip()))
        except ValueError:
            return None

    def shows(self, part: str, field_type: str | None) -> bool:
        if field_type == "url":
            return part in self._links
        phrase = _normalize_text(part)
        if len(phrase) < MIN_TEXT_KEY_CHARS:
            return False
        return phrase in self._attributes or (
            phrase in self._text
            and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", self._text) is not None
        )

    def places(self, *, is_url: bool) -> dict[str, list[tuple[Tag, str]]]:
        """Every link target (or text and attribute value) by the tag path it stands in."""
        places: dict[str, list[tuple[Tag, str]]] = defaultdict(list)
        stack: list[tuple[Tag, str]] = [(self._soup, "")]
        while stack:
            parent, prefix = stack.pop()
            for child in parent.children:
                if not isinstance(child, Tag):
                    continue
                path = f"{prefix}/{tag_segment(child)}"
                stack.append((child, path))
                if is_url:
                    link = (
                        self._target(child) if child.name == "a" and "href" in child.attrs else ""
                    )
                    if link:
                        places[path].append((child, link))
                    continue
                values = {f"{path}@{name}": value for name, value in child.attrs.items()}
                values[path] = child.get_text(" ")
                for place, raw in values.items():
                    value = _normalize_text(raw) if isinstance(raw, str) else ""
                    if MIN_TEXT_KEY_CHARS <= len(value) <= MAX_SLOT_TEXT_CHARS:
                        places[place].append((child, value))
        return places

    def find_list(self, witnesses: AbstractSet[str], *, is_url: bool) -> _RecordList | None:
        """The list the witnesses stand in: all places built like theirs, grouped by entry."""
        places = self.places(is_url=is_url)

        def _rank(path: str) -> tuple[int, bool, int]:
            items = places[path]
            values = {value for _, value in items}
            # Image links repeat the title links; the entry around a title says more.
            worded = sum(bool(tag.get_text(strip=True)) for tag, _ in items) * 2 > len(items)
            return len(values & witnesses), worded, -len(values)

        path = max(places, key=_rank, default="")
        items = places.get(path, [])
        values = [value for _, value in items]
        if witnesses.isdisjoint(values):
            return None
        entries = _climb([tag for tag, _ in items], values, witnesses)
        by_entry: dict[int, set[str]] = defaultdict(set)
        for entry, value in zip(entries, values, strict=True):
            by_entry[id(entry)].add(value)
        slots = tuple({frozenset(found) for found in by_entry.values()})
        unique = list({id(entry): entry for entry in entries}.values())
        return _RecordList(path, slots, self._selector(unique) if len(slots) > 1 else "")

    def _selector(self, entries: Sequence[Tag]) -> str:
        """Shortest selector that matches these elements only, built from what they share."""
        wanted = {id(tag) for tag in entries}
        selector = ""
        level: list[Tag] = list(entries)
        for _ in range(MAX_SELECTOR_STEPS):
            if level[0].name in ("html", "[document]"):
                break
            shared = set.intersection(*(set(node.get("class") or ()) for node in level))
            tokens = [t for t in level[0].get("class") or () if t in shared and _is_plain_class(t)]
            step = f"{level[0].name}.{tokens[0]}" if tokens else level[0].name
            selector = f"{step} > {selector}" if selector else step
            if {id(tag) for tag in self._soup.select(selector)} <= wanted:
                break
            parents = {id(node.parent): node.parent for node in level if node.parent is not None}
            level = list(parents.values())
            if not level or len({node.name for node in level}) > 1:
                break
        return selector


def _shown_keys(
    page: _Page, keys: AbstractSet[str], schema: RecordSchema, record_key: Sequence[str]
) -> frozenset[str]:
    types = {field.name: field.type for field in schema.fields}
    found: set[str] = set()
    for key in keys:
        parts = key.split(KEY_SEPARATOR)
        if len(parts) == len(record_key) and all(
            page.shows(part, types.get(name)) for part, name in zip(parts, record_key, strict=True)
        ):
            found.add(key)
    return frozenset(found)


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
    return _shown_keys(_Page(html, page_url), keys, schema, record_key)


@dataclass(frozen=True, slots=True)
class Gap:
    """Records that the page shows and an extractor did not return."""

    kind: str
    missing: int
    total: int
    feedback: str

    @property
    def may_be_an_odd_entry(self) -> bool:
        return self.missing == 1 and self.total >= MIN_LIST_FOR_ONE_ODD_ENTRY

    def __str__(self) -> str:
        return f"{self.kind} ({self.missing} of {self.total})"


@dataclass(frozen=True, slots=True)
class PageEvidence:
    """What a new page says about the right output without any model."""

    witnesses: frozenset[str]
    slots: tuple[frozenset[str], ...] | None = None
    """``None`` when the shape of the page says nothing about which entries are records."""
    keys_are_urls: bool = True
    selector: str = ""
    in_new_place: bool | None = None
    """Whether the list moved: its old place is empty, and its new one did not exist before."""

    def hint(self) -> str:
        """Where the records are, for a prompt. Holds page structure only, never a stored value."""
        if not self.slots or not self.selector:
            return ""
        return (
            "Records known from before are still on this page. Inspect the elements that match the "
            "CSS selector between the markers first and read every record of that list: "
            f"{UNTRUSTED_START} {self.selector} {UNTRUSTED_END}"
        )

    def stands_in_new_place(self, layout_is_new: Callable[[], bool]) -> bool:
        return layout_is_new() if self.in_new_place is None else self.in_new_place

    def _comparable(self, keys: AbstractSet[str]) -> dict[str, str]:
        return {key if self.keys_are_urls else _normalize_text(key): key for key in keys}

    def empty_slots(self, found: AbstractSet[str]) -> int:
        """Slots from which the extractor returned nothing."""
        values = self._comparable(found).keys()
        return sum(slot.isdisjoint(values) for slot in self.slots or ())

    def gap(self, found: AbstractSet[str]) -> Gap | None:
        """What is missing from the output; the feedback holds counts only, no stored value."""
        missed, total = len(self.witnesses - found), len(self.witnesses)
        if missed:
            return Gap(
                "missed_visible_records",
                missed,
                total,
                f"The page still shows {total} records known from before, but {missed} of them "
                f"{'is' if missed == 1 else 'are'} missing from the output or "
                f"{'has' if missed == 1 else 'have'} another record_key. Read the complete list "
                "and keep the existing record_key semantics.",
            )
        missed, total = self.empty_slots(found), len(self.slots or ())
        if missed:
            return Gap(
                "incomplete_list",
                missed,
                total,
                f"The list on the page has {total} entries of the same shape, but {missed} of "
                f"them {'is' if missed == 1 else 'are'} missing from the output. Read the "
                "complete list; an entry whose values cannot be parsed must not be dropped.",
            )
        return None

    def recognised(self, found: AbstractSet[str]) -> frozenset[str]:
        """Extracted keys that are witnesses or stand in a slot."""
        in_slots = frozenset().union(*(self.slots or ()))
        return frozenset(
            key
            for value, key in self._comparable(found).items()
            if key in self.witnesses or value in in_slots
        )


def _read_html(reader: SnapshotReader) -> tuple[str, str] | None:
    doc = reader.bundle.documents[0]
    if "html" not in doc.content_type.lower():
        return None
    try:
        raw = reader.read_bytes(doc)
    except (OSError, KeyError, ValueError):
        return None
    return decode_snapshot_bytes(raw, content_type=doc.content_type), doc.url


def find_evidence(
    reader: SnapshotReader,
    baseline: SnapshotReader | None,
    stored_keys: AbstractSet[str],
    schema: RecordSchema,
    record_key: Sequence[str],
) -> PageEvidence | None:
    """Witnesses and slots of the new page, or ``None`` when this source cannot be judged so.

    Both probes are first tried on the page the records came from. Where the stored records are not
    seen there (keys computed by the extractor, PDF or JSON sources), their absence elsewhere means
    nothing; where they fill only part of the slots, the source is a selection from the list.
    """
    if not stored_keys or baseline is None:
        return None
    old, new = _read_html(baseline), _read_html(reader)
    if old is None or new is None:
        return None
    old_page, new_page = _Page(*old), _Page(*new)
    seen_before = _shown_keys(old_page, stored_keys, schema, record_key)
    if len(seen_before) < MIN_PROBE_RECALL * len(stored_keys):
        return None
    witnesses = _shown_keys(new_page, stored_keys, schema, record_key)
    if len(record_key) != 1:
        return PageEvidence(witnesses)
    is_url = any(f.name == record_key[0] and f.type == "url" for f in schema.fields)

    def _values(keys: AbstractSet[str]) -> frozenset[str]:
        return frozenset(keys if is_url else (_normalize_text(key) for key in keys))

    old_list = old_page.find_list(_values(seen_before), is_url=is_url)
    if old_list is None:
        return PageEvidence(witnesses, keys_are_urls=is_url)
    used = sum(not slot.isdisjoint(_values(stored_keys)) for slot in old_list.slots)
    if used < MIN_SLOT_USE * len(old_list.slots):
        return PageEvidence(witnesses, keys_are_urls=is_url)
    new_list = new_page.find_list(_values(witnesses), is_url=is_url)
    if new_list is None:
        return PageEvidence(witnesses, keys_are_urls=is_url)
    # A stored record that is only linked elsewhere ("most read") left the list.
    in_list = frozenset().union(*new_list.slots)
    return PageEvidence(
        frozenset(key for key in witnesses if (key if is_url else _normalize_text(key)) in in_list),
        new_list.slots,
        is_url,
        new_list.selector,
        in_new_place=(
            new_list.path not in old_page.places(is_url=is_url)
            and old_list.path not in new_page.places(is_url=is_url)
        ),
    )


def find_witnesses(
    reader: SnapshotReader,
    baseline: SnapshotReader | None,
    stored_keys: AbstractSet[str],
    schema: RecordSchema,
    record_key: Sequence[str],
) -> frozenset[str] | None:
    """Stored keys visible on the new page, or ``None`` when the probe cannot judge this source."""
    evidence = find_evidence(reader, baseline, stored_keys, schema, record_key)
    return None if evidence is None else evidence.witnesses


def says_list_is_empty(html: str) -> bool:
    """True when the main part of the page states that there is nothing to list."""
    return _EMPTY_LIST_RE.search(" ".join(_visible_soup(html).get_text(" ").split())) is not None


__all__ = [
    "MIN_EXACT_WITNESSES",
    "MIN_PROBE_RECALL",
    "MIN_TRIAGE_WITNESSES",
    "MIN_WITNESSES",
    "TRIAGE_SHARE",
    "Gap",
    "PageEvidence",
    "find_evidence",
    "find_witnesses",
    "says_list_is_empty",
    "visible_keys",
]
