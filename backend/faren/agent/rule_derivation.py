"""Derive the rules of ``page_rules`` from records that a model read on the page.

No model takes part here. The rules are kept only if they return exactly the records that were
read, and they are refused if the page shows further complete entries of the same shape, because
then the reading covers only a part of the list.
"""

from __future__ import annotations

import pprint
import re
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from faren.agent import page_rules
from faren.agent.page_rules import (
    Page,
    Values,
    apply_rules,
    class_names,
    clean,
    entry_of,
    run_group,
    select,
    unique,
    values_above,
    with_heads,
)
from faren.records.models import RecordSchema

DERIVATION_TIMEOUT_S: float = 20.0
MAX_GROUPS: int = 3
MAX_ROW_PATHS: int = 18
MAX_ROWS: int = 400
MAX_RULES_PER_FIELD: int = 4

Rules = dict[str, Any]
Fields = list[dict[str, Any]]
Record = Mapping[str, Any]


class _PartlyRead(Exception):
    """The list holds complete entries of the same shape that are not in the reading."""


def rule_fields(schema: RecordSchema) -> Fields:
    return [{"name": f.name, "type": f.type, "required": f.required} for f in schema.fields]


def extractor_source(rules: Rules, fields: Fields) -> str:
    """A self-contained extractor: the rules on top, then the text of ``page_rules``."""
    runtime = Path(page_rules.__file__).read_text(encoding="utf-8")
    runtime = runtime.split("from __future__ import annotations\n", 1)[1]
    shown_rules = pprint.pformat(rules, width=96, sort_dicts=False)
    shown_fields = pprint.pformat(fields, width=96, sort_dicts=False)
    return (
        '"""Rules derived from the page. Only RULES differs between sites; the code below\n'
        "reads them: P is a tag path, C a class, H a heading above the entry, #0 the first match.\n"
        '"""\n\n'
        f"RULES = {shown_rules}\n\n"
        f"FIELDS = {shown_fields}\n"
        f"{runtime}\n\n"
        "def extract(reader, log):\n"
        "    doc = reader.bundle.documents[0]\n"
        "    raw = reader.read_bytes(doc)\n"
        "    return extract_with(RULES, FIELDS, raw, doc.content_type, doc.url)\n"
    )


def _address(value: Any) -> tuple[str, str]:
    try:
        parts = urlsplit(urljoin("http://h/", clean(value)))
    except ValueError:
        return clean(value), ""
    return parts.path.rstrip("/"), parts.query


@lru_cache(maxsize=100_000)
def _same_address(a: str, b: str) -> bool:
    return _address(a) == _address(b) and bool(clean(a)) == bool(clean(b))


def _same(ftype: str, a: Any, b: Any) -> bool:
    if ftype == "url":
        return _same_address(str(a or ""), str(b or ""))
    return clean(a) == clean(b)


def _key(record: Record, fields: Fields) -> tuple[str, ...]:
    out = []
    for f in fields:
        value = clean(record.get(f["name"]))
        if f["type"] == "url" and value:
            value = "?".join(_address(value))
        out.append(value)
    return tuple(out)


def derive_rules(
    html: str,
    fields: Fields,
    records: Sequence[Record],
    *,
    timeout_s: float = DERIVATION_TIMEOUT_S,
    clock: Callable[[], float] = time.monotonic,
) -> Rules | None:
    """Rules whose output equals ``records``, or None. Blocking; call it in a thread."""
    try:
        return _derive(html, fields, records, _Deadline(clock() + timeout_s, clock))
    except (_PartlyRead, TimeoutError):
        return None


class _Deadline:
    def __init__(self, at: float, clock: Callable[[], float]) -> None:
        self._at, self._clock = at, clock

    def check(self) -> None:
        if self._clock() > self._at:
            raise TimeoutError("rule derivation took too long")


def _derive(
    html: str, fields: Fields, records: Sequence[Record], deadline: _Deadline
) -> Rules | None:
    if not records:
        return None
    every = [_key(r, fields) for r in records]
    for parser in ("lxml", "html.parser"):
        page, left = Page(html, parser), list(records)
        groups: list[dict[str, Any]] = []
        largest = 0
        while left and len(groups) < MAX_GROUPS:  # e.g. a featured item, then the list
            got = _best_group(page, fields, left, bool(groups), every, deadline)
            if got is None:
                break
            groups.append(got[0])
            largest = max(largest, len(got[1]))
            left = [r for i, r in enumerate(left) if i not in got[1]]
        if left or not groups or largest < 2 or largest * 2 < len(records):
            continue  # single entries can only accompany a list, they are no pattern of their own
        rules = {"parser": parser, "groups": groups}
        if sorted(_key(r, fields) for r in apply_rules(rules, html, fields)) == sorted(set(every)):
            return rules
    return None


def _rank(rule: str, where: set[int], need: set[int], vals: dict[int, Values], ftype: str) -> Any:
    how = rule.split("|", 1)[1]
    size = sum(vals[i].size.get(rule, 0) for i in where) / len(where)
    plain = ("text", "tight", "own").index(how) if how in ("text", "tight", "own") else 3
    return (
        -len(where & need),
        rule[0] == "H",
        "|" in how and ftype == "str",
        how.startswith("slug"),
        round(size / 40),
        plain,
        rule[0] != "C",
        len(rule),
        rule,
    )


def _pick_rules(
    known: dict[int, Record], vals: dict[int, Values], name: str, ftype: str
) -> tuple[list[str], int] | None:
    """Rules for one field, in order, and how many of them are needed.

    A later rule is used only where the earlier ones give nothing. None if a known value stays
    unexplained.
    """
    where: dict[str, set[int]] = {}
    wrong: set[str] = set()
    want = {i: clean(record.get(name)) for i, record in known.items()}
    for i, value in want.items():
        for rule, found in vals[i].items():
            if value and _same(ftype, found, value):
                where.setdefault(rule, set()).add(i)
            else:
                wrong.add(rule)
    full = {i for i, value in want.items() if value}
    need = set(full)
    good = [rule for rule in where if rule not in wrong]
    chosen: list[str] = []
    while need:
        useful = [rule for rule in good if where[rule] & need]
        if not useful or len(chosen) == MAX_RULES_PER_FIELD:
            return None
        chosen.append(min(useful, key=lambda k: _rank(k, where[k], need, vals, ftype)))
        need -= where[chosen[-1]]
    needed = len(chosen)
    if needed == 1:  # spares that read the same values elsewhere, for entries without that place
        spares = [rule for rule in good if where[rule] == full and rule[0] != "H"]
        spares.sort(key=lambda k: _rank(k, where[k], need, vals, ftype)[1:])
        first = _place(chosen[0])
        for rule in spares:
            place = _place(rule)
            if len(chosen) == 3:
                break
            if place in map(_place, chosen):
                continue
            if rule[0] != first[0] or place.split("#")[0] != first.split("#")[0]:
                chosen.append(rule)
    return chosen, needed


def _place(rule: str) -> str:
    return rule.split("|", 1)[0]


def _unread(
    els: list[Any], group: dict[str, Any], page: Page, fields: Fields, wanted: list[tuple[str, ...]]
) -> bool:
    """Whether the element around the read entries holds complete entries that were not read."""
    if len(els) < 2:
        return False
    first = min(page.order[id(e)] for e in els)
    last = max(page.end[id(e)] for e in els)
    box = els[0].parent
    while id(box) in page.order and not (
        page.order[id(box)] <= first and page.end[id(box)] >= last
    ):
        box = box.parent
    if id(box) not in page.order:
        return False
    start, end, path = page.order[id(box)], page.end[id(box)], page.tags[id(els[0])]
    rows = [
        e
        for e in page.by_name.get(els[0].name, [])
        if start < page.order[id(e)] <= end and page.tags[id(e)] == path
    ]
    # A second link to a read record is not a new one.
    at = next((n for n, f in enumerate(fields) if f["type"] == "url"), None)
    seen = {w if at is None else w[at] for w in wanted}
    keys = [_key(record, fields) for _, record in run_group(rows, group, page, fields)]
    return any((key if at is None else key[at]) not in seen for key in keys)


def _marks(page: Page, fields: Fields, records: Sequence[Record]) -> list[tuple[int, Any]]:
    """The links that could belong to each record, those that show its title first."""
    url = next((f["name"] for f in fields if f["type"] == "url"), None)
    title = next((f["name"] for f in fields if f["name"] == "title"), fields[0]["name"])
    links = [a for a in page.by_name.get("a", []) if a.get("href")]
    shown = {id(a): _folded(a.get_text(" ")) for a in links}
    marks = []
    for i, record in enumerate(records):
        if url is None or not clean(record.get(url)):
            continue
        found = [a for a in links if _same("url", a["href"], record[url])]
        want = _folded(record.get(title))
        named = [a for a in found if want and want in shown[id(a)]]
        first = (named or found)[:3]
        marks += [(i, a) for a in first]
        marks += [(i, a) for a in found[:3] if not any(a is b for b in first)]
    return marks


def _folded(value: Any) -> str:
    return re.sub(r"[\W_]+", "", clean(value)).casefold()


def _shapes(els: list[Any], path: str) -> list[dict[str, Any]]:
    """Ways to describe the rows, from general to specific."""
    common: list[str] = sorted(
        set(class_names(els[0])).intersection(*(set(class_names(e)) for e in els))
    )

    def _names(parent: Any) -> list[str]:
        ident = str(parent.get("id") or "")
        return [
            *class_names(parent),
            *(["#" + ident] if ident and not re.search(r"\d{2,}", ident) else []),
        ]

    counts = Counter(name for e in els for name in {n for p in e.parents for n in _names(p)})
    inside = [n for p in els[0].parents for n in _names(p) if counts[n] == len(els)]
    classes: list[str | None] = [*common, None]
    out = [{"path": path, "exact": False, "cls": c, "in": None} for c in common]
    out += [{"path": path, "exact": True, "cls": c, "in": None} for c in classes]
    out += [
        {"path": path, "exact": exact, "cls": c, "in": name}
        for name in dict.fromkeys(inside[:6])
        for exact in (False, True)
        for c in classes
    ]
    return out


def _fit_fields(
    rows: dict[int, tuple[int, Any]],
    chosen: list[Any],
    seg: str,
    page: Page,
    fields: Fields,
    records: Sequence[Record],
) -> tuple[dict[str, list[str]], int] | None:
    ids = {id(e) for e in chosen}
    title = next((f["name"] for f in fields if f["name"] == "title"), fields[0]["name"])
    known = {id(e): records[i] for i, e in rows.values()}
    out: dict[str, list[str]] = {}
    total = 0
    for f in fields:
        vals = {k: page.read(entry_of(e, seg, ids), f["type"]) for k, (_, e) in rows.items()}
        got = _pick_rules(known, vals, f["name"], f["type"])
        if got is None and f["type"] in ("date", "str") and f["name"] != title:
            above = values_above(chosen, page, f["type"])
            vals = {k: with_heads(v, above[k]) for k, v in vals.items()}
            got = _pick_rules(known, vals, f["name"], f["type"])
        if got is None:
            return None
        out[f["name"]] = got[0]
        total += got[1]
    return out, total


def _best_group(
    page: Page,
    fields: Fields,
    records: Sequence[Record],
    single: bool,
    every: list[tuple[str, ...]],
    deadline: _Deadline,
) -> tuple[dict[str, Any], set[int]] | None:
    """The group of entries that explains most records and returns nothing that was not read."""
    # Every ancestor of a record's link can be its row, as long as it holds no other record.
    by_path: dict[tuple[str, int], dict[int, Any]] = {}
    nth: Counter[tuple[str, int]] = Counter()
    for i, link in _marks(page, fields, records):
        place = page.tags[id(link)], i
        n, e = nth[place], link
        nth[place] += 1
        while e is not None and e.name not in ("body", "html", "[document]"):
            by_path.setdefault((page.tags[id(e)], n), {}).setdefault(i, e)
            e = e.parent
    options = sorted(
        by_path.items(),
        key=lambda kv: (-len({id(e) for e in kv[1].values()}), kv[0][1], kv[0][0].count("/")),
    )
    wanted = [_key(r, fields) for r in records]
    best: tuple[tuple[Any, ...], dict[str, Any], set[int]] | None = None
    tried: set[tuple[Any, ...]] = set()
    whole_entry = False  # some element holds every field of its record: no need for neighbours
    settled = False
    for (path, _), rows_of in options[:MAX_ROW_PATHS]:
        rows = {id(e): (i, e) for i, e in rows_of.items()}
        if len(rows) < len(rows_of) or (len(rows) < 2 and not single):
            continue  # two records share this element: it is the list, not an entry
        if settled and len(rows) < len(records):
            continue
        els = [e for _, e in rows.values()]
        shapes = _shapes(els, path)
        if settled:
            shapes = [{"path": path, "exact": True, "cls": None, "in": None}]
        for shape in shapes:
            deadline.check()
            chosen = select(page, shape)
            ids = {id(e) for e in chosen}
            if not rows.keys() <= ids or len(chosen) > MAX_ROWS:
                continue
            for seg in ("self",) if whole_entry else ("self", "next", "prev"):
                signature = (tuple(sorted(ids)), seg)
                if signature in tried:
                    continue
                tried.add(signature)
                fitted = _fit_fields(rows, chosen, seg, page, fields, records)
                if fitted is None:
                    continue
                group = {"row": shape, "seg": seg, "fields": fitted[0]}
                found = [
                    _key(r, fields) for r in unique(run_group(chosen, group, page, fields), page)
                ]
                whole_entry = whole_entry or seg == "self"
                if seg == "self" and _unread(els, group, page, fields, every):
                    raise _PartlyRead
                if not set(found) <= set(wanted):
                    continue
                done = {i for i, key in enumerate(wanted) if key in found}
                score = (
                    -len(done),
                    fitted[1],
                    seg != "self",
                    bool(shape["in"]),
                    shape["exact"],
                    path.count("/"),
                )
                if done and (best is None or score < best[0]):
                    best = (score, group, done)
        if best and len(best[2]) == len(records) and best[0][1] <= len(fields) + 1:
            settled = True
    return (best[1], best[2]) if best else None


__all__ = ["DERIVATION_TIMEOUT_S", "derive_rules", "extractor_source", "rule_fields"]
