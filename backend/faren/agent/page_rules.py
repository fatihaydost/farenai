"""Rules that read a list page: tag paths and class names, no record values and no language model.

The text of this module is also the extractor. ``extractor_source`` appends the rules to it, and the
result runs unchanged in the sandbox on every later check, so nothing here may import from
``faren`` and the only third-party import is BeautifulSoup.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from datetime import date
from functools import lru_cache
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

SKIP = ["script", "style", "noscript", "template"]
SEG = "§"  # marks an element that stands next to the entry's first element
MAX_ENTRY_SIBLINGS = 12
_MONTH_NAMES = [
    "jan oca gen ene янв sty led sij ian ιαν",
    "feb şub fév fev úno vel lut φεβ",
    "mar mär mrt maa bře ožu μαρ març",
    "apr nis avr abr huh dub kwi tra απρ",
    "may mai maj mei mag tou kvě svi maí μαϊ μαΐ",
    "jun haz juin giu kes čvn cze lip iun ιουν jún",
    "jul tem juil lug júl hei srp iul ιουλ",
    "aug ağu août ago ágú elo sie kol αυγ",
    "sep eyl set syy zář wrz ruj σεπ",
    "oct eki okt ott out lok říj paź lis οκτ",
    "nov kas marras stu νοε",
    "dec ara dez dic déc jou des pro gru δεκ",
]
MONTH = {part: i for i, names in enumerate(_MONTH_NAMES, 1) for part in names.split()}
MONTH |= {"tam": 1, "hel": 2, "már": 3, "ápr": 4, "cze": 6, "čer": 6, "červenc": 7, "červene": 7}
MONTH |= {"lipc": 7, "lipi": 7, "sze": 9, "noi": 11, "srpn": 8, "srpe": 8, "srpnj": 7, "srpa": 7}
_LISTOPAD = {"pl": 11, "cs": 11, "hr": 10, "sl": 11, "uk": 11}
_SEPARATORS = (" | ", " - ", " – ", " — ", ": ", " / ", " • ", " · ")
_NUM = re.compile(
    r"(?<!\d)(\d{4})\s?[-/.年]\s?(\d{1,2})\s?[-/.月]\s?(\d{1,2})(?!\d)"
    r"|(?<!\d)(\d{1,2})\s?[ ./-]\s?(\d{1,2})\s?[ ./-]\s?(\d{4}|\d{2})(?!\d)"
)
_DMY = re.compile(
    r"(?<!\d)(\d{1,2})(?:st|nd|rd|th|er|º|\.)?[\s,-]{0,4}(?:de |of )?([^\W\d_]{3,20})\.?,?"
    r"[\s-]{0,4}(?:de |del )?(\d{4})(?!\d)"
)
_MDY = re.compile(r"([^\W\d_]{3,20})\.?\s*(\d{1,2})(?:st|nd|rd|th)?\s*,?\s+(\d{4})(?!\d)")
_UNSTABLE_CLASS = re.compile(
    r"\d{2,}|^(odd|even|first|last|active|clearfix)$|(first|last|odd|even)$|^(css|sc)-"
)
MAX_DATE_TEXT = 5_000  # dates stand in short texts; long ones would only cost time
_WIDER_CHARSET = {  # browsers read these names as their larger relatives
    **dict.fromkeys(("iso-8859-1", "latin-1", "latin1", "us-ascii", "ascii"), "cp1252"),
    **dict.fromkeys(("iso-8859-9", "latin5"), "cp1254"),
    **dict.fromkeys(("gb2312", "gbk", "gb_2312-80"), "gb18030"),
    **dict.fromkeys(("shift_jis", "shift-jis", "sjis", "x-sjis"), "cp932"),
    **dict.fromkeys(("euc-kr", "ks_c_5601-1987"), "cp949"),
}
_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]+)", re.IGNORECASE)
_HEADER_CHARSET = re.compile(r"charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]+)", re.IGNORECASE)


def decode(raw: bytes, content_type: str | None) -> str:
    """The declared charset (header, then <meta>), else UTF-8, else Windows-1252."""
    declared = _HEADER_CHARSET.search(content_type or "")
    in_page = _META_CHARSET.search(raw[:4096])
    names = [declared[1]] if declared else []
    names += [in_page[1].decode("ascii")] if in_page else []
    names = [_WIDER_CHARSET.get(name.lower(), name) for name in names]
    for name in [*names, "utf-8"]:
        try:
            return raw.decode(name).lstrip("\ufeff")
        except (LookupError, UnicodeDecodeError):
            continue
    for name in [*names, "cp1252"]:  # a few broken bytes must not change the charset
        try:
            return raw.decode(name, "replace").lstrip("\ufeff")
        except LookupError:
            continue
    return raw.decode("utf-8", "replace")


def base_url(soup: Any, page_url: str) -> str:
    tag = soup.select_one("base[href]")
    return urljoin(page_url, str(tag["href"])) if tag is not None else page_url


def address_of(value: Any, base: str = "http://h/") -> tuple[str, str, str]:
    """Path, query and fragment: "#/job/3" and "#top" are different places."""
    try:
        parts = urlsplit(urljoin(base, clean(value)))
    except ValueError:
        return clean(value), "", ""
    return parts.path.rstrip("/"), parts.query, parts.fragment


def text(value: Any) -> str:
    return re.sub(r"\s+", " ", "" if value is None else str(value)).strip()


@lru_cache(maxsize=100_000)
def _clean(value: str) -> str:
    plain = unicodedata.normalize("NFC", value)
    return text("".join(c for c in plain if unicodedata.category(c) != "Cf"))


def clean(value: Any) -> str:
    """Text for comparisons, also without invisible characters."""
    raw = text(value)
    return raw if raw.isascii() else _clean(raw)


def _month(word: str, lang: str) -> int | None:
    name = word.casefold().rstrip(".")
    if name.startswith("listopad"):  # November in Polish and Czech, October in Croatian
        return _LISTOPAD.get(lang[:2])
    for length in range(len(name), 2, -1):
        if name[:length] in MONTH:
            return MONTH[name[:length]]
    return None


def _iso(year: str, month: Any, day: str) -> str | None:
    year = year if len(year) == 4 else "20" + year.zfill(2)
    if not month or not 1990 <= int(year) <= 2050:
        return None
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:  # 31 February
        return None


def _numeric_date(groups: tuple[str, ...], order: str) -> str | None:
    a, b, c, d, e, f = groups
    if a:
        return _iso(a, b, c)
    if order == "dmy":
        return _iso(f, e, d)
    if order == "mdy":
        return _iso(f, d, e)
    return _iso(d, e, f) if len(f) == 2 else None


def dates(raw: str, order: str, lang: str = "") -> list[str]:
    """Every date in a text, in order of appearance; ``order`` settles 03/04/2026."""
    raw = raw[:MAX_DATE_TEXT]
    found: list[tuple[int, str]] = []
    for m in _NUM.finditer(raw):
        if value := _numeric_date(m.groups(), order):
            found.append((m.start(), value))
    for m in _DMY.finditer(raw):
        if value := _iso(m[3], _month(m[2], lang), m[1]):
            found.append((m.start(), value))
    for m in _MDY.finditer(raw):
        if value := _iso(m[3], _month(m[1], lang), m[2]):
            found.append((m.start(), value))
    return [value for _, value in sorted(found)]


def class_names(tag: Any) -> list[str]:
    raw = tag.get("class") or []
    raw = raw.split() if isinstance(raw, str) else raw
    return [name for name in raw if not _UNSTABLE_CLASS.search(name)]


class Values(dict[str, str]):
    """Rule -> value, with the length of the text each rule reads."""

    def __init__(self) -> None:
        super().__init__()
        self.size: dict[str, int] = {}


class Page:
    """A parsed page with the lookups every rule needs; its elements live as long as it does."""

    def __init__(self, html: str, parser: str, check: Callable[[], None] = lambda: None) -> None:
        self.check = check  # raises when the time for a derivation is over
        self.soup: Any = BeautifulSoup(html, parser)
        for tag in self.soup(SKIP):
            tag.decompose()
        root = self.soup.html
        self.lang = str(root.get("lang") or "").lower() if root else ""
        self.all: list[Any] = self.soup.find_all(True)
        self.order = {id(e): i for i, e in enumerate(self.all)}
        self.tags: dict[int, str] = {}
        self.around: dict[int, frozenset[str]] = {}
        self.by_name: dict[str, list[Any]] = {}
        self._values: dict[tuple[Any, ...], Values] = {}
        self._heads: dict[str, list[tuple[int, dict[str, str]]]] = {}
        for e in self.all:  # document order: a parent always comes first
            up = id(e.parent)
            if up in self.tags:
                self.tags[id(e)] = f"{self.tags[up]}/{e.name}"
                here = {*(e.parent.get("class") or []), "#" + str(e.parent.get("id"))}
                known = self.around[up]
                self.around[id(e)] = known | here if here - known else known
            else:
                self.tags[id(e)] = e.name
                self.around[id(e)] = frozenset()
            self.by_name.setdefault(e.name, []).append(e)
        self.end = {id(e): i for i, e in enumerate(self.all)}  # last position inside each element
        for e in reversed(self.all):
            if id(e.parent) in self.end:
                self.end[id(e.parent)] = max(self.end[id(e.parent)], self.end[id(e)])

    def heads(self, ftype: str) -> list[tuple[int, dict[str, str]]]:
        """Short texts that could stand above a group of entries, with their position."""
        if ftype not in self._heads:
            out = []
            for i, e in enumerate(self.all):
                is_heading = e.name in ("h1", "h2", "h3", "h4", "h5", "dt", "th", "strong")
                if self.end[id(e)] - i > 8 or (ftype != "date" and not is_heading):
                    continue
                shown = clean(e.get_text(" "))
                if not shown or len(shown) >= 80:
                    continue
                keys = [e.name, *(f"{e.name}.{c}" for c in class_names(e))]
                if ftype != "date":
                    out.append((i, {f"H{k}|text": shown for k in keys}))
                    continue
                got: dict[str, str] = {}
                for order in ("mdy", "dmy", "ymd"):
                    if found := dates(shown, order, self.lang):
                        got |= {f"H{k}|text|{order}0": found[0] for k in keys}
                if got:
                    out.append((i, got))
            self._heads[ftype] = out
        return self._heads[ftype]

    def read(self, entry: list[Any], ftype: str) -> Values:
        key = (ftype, *map(id, entry))
        if key not in self._values:
            self.check()
            self._values[key] = _entry_values(entry, ftype, self.lang)
        return self._values[key]


def entry_of(row: Any, seg: str, row_ids: set[int]) -> list[Any]:
    """The elements of one entry: the row itself, or the row with the siblings up to the next."""
    out = [row]
    if seg == "self":
        return out
    e = row
    while True:
        e = e.find_next_sibling() if seg == "next" else e.find_previous_sibling()
        if e is None or id(e) in row_ids or len(out) > MAX_ENTRY_SIBLINGS:
            return out
        out.append(e)


def _entry_values(entry: list[Any], ftype: str, lang: str) -> Values:
    """Every value a simple rule could read from this entry, keyed by the rule."""
    out = Values()
    seen: Counter[str] = Counter()

    def put(where: list[str], how: str, value: str | None, size: int = 0) -> None:
        for place in where if value else ():
            rule = f"{place}|{how}"
            if rule not in out:
                out[rule] = str(value)
                out.size[rule] = size

    for n, top in enumerate(entry):
        for e in [top, *top.find_all(True)]:
            path, p = [], e
            while p is not top:
                path.append(p.name)
                p = p.parent
            rel = (f"{SEG}{top.name}" if n else "") + "/" + "/".join(reversed(path))
            mark = SEG if n else ""
            where = []
            for name in [f"P{rel}", *(f"C{mark}{e.name}.{c}" for c in class_names(e))]:
                where.append(f"{name}#{seen[name]}")
                seen[name] += 1
            if ftype == "url":
                put(where, "href", text(e.get("href")))
                continue
            own = [text(x) for x in e.find_all(string=True, recursive=False)]
            texts = {
                "text": text(e.get_text(" ")),
                "tight": text(e.get_text("")),
                "own": text(" ".join(own)),
            }
            texts |= {f"node{i}": x for i, x in enumerate([x for x in own if x][:4])}
            for attribute in ("datetime", "title", "aria-label", "content", "alt"):
                if e.get(attribute):
                    texts["@" + attribute] = text(e[attribute])
            for how, shown in texts.items():
                if ftype == "date":
                    for order in ("mdy", "dmy", "ymd"):
                        for i, day in enumerate(dates(shown, order, lang)[:3]):
                            put(where, f"{how}|{order}{i}", day, len(shown))
                    continue
                put(where, how, shown, len(shown))
                if how == "text":
                    for sep in _SEPARATORS:  # a label or a date beside the value
                        if sep in shown:
                            before, after = shown.split(sep, 1)
                            put(where, f"{how}|after{sep}", text(after))
                            put(where, f"{how}|before{sep}", text(before))
                    for m in re.finditer(r"\b[A-Z]{2,6}[- ]?\d[\w-]*", shown):
                        put(where, f"{how}|code", m.group())
            if e.get("href"):
                href = str(e["href"])
                if ftype == "date":
                    put(where, "href|dmy0", next(iter(dates(href, "dmy")), None))
                    if packed := re.search(r"(?<!\d)(20\d\d)-?(\d\d)-?(\d\d)(?!\d)", href):
                        put(where, "href|packed", _iso(packed[1], packed[2], packed[3]))
                else:
                    put(where, "slug", _path_of(href).rstrip("/").rsplit("/", 1)[-1])
    return out


def _path_of(href: str) -> str:
    try:
        return urlsplit(href).path
    except ValueError:
        return ""


def with_heads(values: Values, more: dict[str, str]) -> Values:
    out = Values()
    out.update(values)
    out.update(more)
    out.size = values.size
    return out


def values_above(rows: list[Any], page: Page, ftype: str) -> dict[int, dict[str, str]]:
    """Values in the nearest heading above a row, for lists grouped by a date or category."""
    out: dict[int, dict[str, str]] = {}
    heads, n, inside = page.heads(ftype), 0, -1
    last: dict[str, str] = {}
    for row in sorted(rows, key=lambda e: page.order[id(e)]):
        at = page.order[id(row)]
        while n < len(heads) and heads[n][0] < at:
            if heads[n][0] > inside:
                last = {**last, **heads[n][1]}
            n += 1
        out[id(row)] = last
        inside = max(inside, page.end[id(row)])
    return out


def select(page: Page, row: dict[str, Any]) -> list[Any]:
    out = []
    for e in page.by_name.get(row["path"].rsplit("/", 1)[-1], []):
        if row["cls"] and row["cls"] not in (e.get("class") or []):
            continue
        if row["exact"] and page.tags[id(e)] != row["path"]:
            continue
        if row["in"] and row["in"] not in page.around[id(e)]:
            continue
        out.append(e)
    return out


def run_group(
    rows: list[Any], group: dict[str, Any], page: Page, fields: list[dict[str, Any]]
) -> list[tuple[Any, dict[str, Any]]]:
    """The complete records of one group of entries, each with its row."""
    ids = {id(r) for r in rows}
    above = {
        f["name"]: values_above(rows, page, f["type"])
        for f in fields
        if any(rule[0] == "H" for rule in group["fields"].get(f["name"], []))
    }
    out = []
    for row in rows:
        entry = entry_of(row, group["seg"], ids)
        record: dict[str, Any] = {}
        for f in fields:
            rules = group["fields"].get(f["name"], [])
            values = page.read(entry, f["type"]) if rules else Values()
            if f["name"] in above:
                values = with_heads(values, above[f["name"]].get(id(row), {}))
            record[f["name"]] = next((values[rule] for rule in rules if rule in values), None)
        if all(record[f["name"]] for f in fields if f["required"]):
            out.append((row, record))
    return out


def unique(pairs: list[tuple[Any, dict[str, Any]]], page: Page) -> list[dict[str, Any]]:
    out, seen = [], set()
    for _, record in sorted(pairs, key=lambda x: page.order[id(x[0])]):
        key = tuple(record.values())
        if key not in seen:
            seen.add(key)
            out.append(record)
    return out


def apply_rules(
    rules: dict[str, Any], html: str, fields: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The records of a page, in page order, with link addresses as the page writes them."""
    page = Page(html, rules["parser"])
    pairs = []
    for group in rules["groups"]:
        pairs += run_group(select(page, group["row"]), group, page, fields)
    return unique(pairs, page)


def extract_with(
    rules: dict[str, Any], fields: list[dict[str, Any]], raw: bytes, content_type: str, url: str
) -> list[dict[str, Any]]:
    html = decode(raw, content_type)
    records = apply_rules(rules, html, fields)
    base = base_url(BeautifulSoup(html, "html.parser"), url)
    for record in records:
        for f in fields:
            record[f["name"]] = _typed(record[f["name"]], f["type"], base)
    return records


def _typed(value: str | None, ftype: str, base: str) -> Any:
    if value is None:
        return None
    try:
        if ftype == "url":
            return urljoin(base, value)
        return {"int": int, "float": float}.get(ftype, str)(value)
    except ValueError:
        return value  # the schema check reports it
