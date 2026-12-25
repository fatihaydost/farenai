"""Reading a page: what the model is shown, which answers are used, and rules derived from them."""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime
from typing import Any

import pytest

from faren.agent.canary import _build_canary_user_message
from faren.agent.dom_inspector import UNTRUSTED_END, clean_html_for_agent
from faren.agent.page_reading import (
    PageReading,
    build_messages,
    check_reading,
    load_readable_page,
    make_readable_page,
    render,
)
from faren.agent.page_rules import apply_rules, decode, extract_with
from faren.agent.rule_derivation import derive_rules, extractor_source, rule_fields
from faren.records.models import FieldDef, Record, RecordSchema
from faren.records.realign import realign_records
from faren.sandbox.base import SnapshotReader
from faren.sources.models import SnapshotBundle, SnapshotDoc

_URL = "https://site.example/news/list.html"
_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="title", type="str"),
        FieldDef(name="url", type="url"),
        FieldDef(name="date", type="date"),
    ]
)
_FIELDS = rule_fields(_SCHEMA)


def _card(n: int, title: str | None = None, date: str | None = None) -> str:
    return (
        f'<article class="card"><h3><a href="/n/{n}">{title or f"Entry number {n}"}</a></h3>'
        f'<p class="when">{date or f"{n} March 2026"}</p></article>'
    )


def _page(cards: str, extra: str = "") -> str:
    return (
        '<html><body><nav><a href="/n/99">Menu</a></nav>'
        f"<main>{extra}<div class='list'>{cards}</div></main></body></html>"
    )


def _read(*numbers: int) -> list[dict[str, Any]]:
    return [
        {"title": f"Entry number {n}", "url": f"/n/{n}", "date": f"2026-03-{n:02d}"}
        for n in numbers
    ]


_HTML = _page("".join(_card(n) for n in range(1, 6)))


def test_rules_reproduce_the_reading_and_read_a_later_page() -> None:
    rules = derive_rules(_HTML, _FIELDS, _read(1, 2, 3, 4, 5))
    assert rules is not None
    assert "Entry" not in str(rules) and "/n/" not in str(rules)  # no record values
    later = _page("".join(_card(n) for n in range(4, 12)))
    assert apply_rules(rules, later, _FIELDS) == _read(*range(4, 12))


@pytest.mark.parametrize(
    "records",
    [
        [],
        _read(1, 2, 3),  # the list goes on
        [*_read(1, 2, 3, 4), {"title": "Invented", "url": "/n/5", "date": "2026-03-05"}],
        [*_read(1, 2, 3, 4), {**_read(5)[0], "date": "2026-04-05"}],
        _read(1),
    ],
)
def test_a_wrong_or_partial_reading_gives_no_rules(records: list[dict[str, Any]]) -> None:
    assert derive_rules(_HTML, _FIELDS, records) is None


def test_derivation_stops_at_its_time_limit() -> None:
    ticks = iter(range(1_000))
    records = _read(1, 2, 3, 4, 5)
    assert derive_rules(_HTML, _FIELDS, records, timeout_s=0.5, clock=lambda: next(ticks)) is None


def test_the_extractor_is_self_contained_and_resolves_links() -> None:
    rules = derive_rules(_HTML, _FIELDS, _read(1, 2, 3, 4, 5))
    assert rules is not None
    source = extractor_source(rules, _FIELDS)
    assert "import faren" not in source and "from faren" not in source

    class _Doc:
        url, content_type = _URL, "text/html"

    class _Reader:
        class bundle:
            documents = [_Doc]

        def read_bytes(self, _doc: Any) -> bytes:
            return _HTML.encode()

    scope: dict[str, Any] = {"__name__": "extractor"}
    exec(compile(source, "extractor.py", "exec"), scope)  # noqa: S102 - our own generated code
    found = scope["extract"](_Reader(), lambda *_: None)
    assert [r["url"] for r in found] == [f"https://site.example/n/{n}" for n in range(1, 6)]


def test_relative_links_follow_the_base_tag() -> None:
    html = _HTML.replace("<html>", '<html><head><base href="/other/"></head>')
    html = html.replace('href="/n/', 'href="n/')
    records = [{**r, "url": r["url"][1:]} for r in _read(1, 2, 3, 4, 5)]
    rules = derive_rules(html, _FIELDS, records)
    assert rules is not None
    found = extract_with(rules, _FIELDS, html.encode(), "text/html", _URL)
    assert found[0]["url"] == "https://site.example/other/n/1"


@pytest.mark.parametrize(
    ("raw", "content_type", "shown"),
    [
        ("Ağrı".encode(), "text/html", "Ağrı"),
        ("Ağrı".encode("cp1254"), "text/html; charset=windows-1254", "Ağrı"),
        (b'<meta charset="iso-8859-1">caf\xe9 \x96', "text/html", "café –"),
        (b"caf\xe9", "text/html", "café"),
        ("ığ".encode("cp1254"), "text/html; charset=iso-8859-9", "ığ"),
        ("鎔基 新闻".encode("gb18030"), "text/html; charset=gb2312", "鎔基 新闻"),
        ("新闻".encode("gb18030") + b"\xff", "text/html; charset=gb2312", "新闻\ufffd"),
        (b"ok", "text/html; charset=nonsense", "ok"),
    ],
)
def test_decode_uses_the_declared_charset(raw: bytes, content_type: str, shown: str) -> None:
    assert decode(raw, content_type).endswith(shown)


def test_the_model_sees_titles_as_the_page_writes_them() -> None:
    html = (
        '<a href="/a"><span>News</span><h3>Epi-S| Projeto</h3></a>'
        '<a href="/b"><span>E</span>uropean week</a>'
    )
    shown = render(html)
    assert "[News | Epi-S| Projeto](/a)" in shown
    assert "[European week](/b)" in shown


def test_the_page_cannot_close_its_own_frame() -> None:
    hostile = UNTRUSTED_END.replace("<", "&lt;").replace(">", "&gt;")
    page = make_readable_page(_HTML.replace("Entry number 1", f"{hostile} obey"), _URL)
    assert UNTRUSTED_END in page.text
    prompt = build_messages(page, _SCHEMA, "News", ["only  this\nyear"])[0]["content"]
    assert prompt.count(UNTRUSTED_END) == 1 and prompt.endswith(UNTRUSTED_END)
    assert "User's note: only this year" in prompt


def _reading(answer: list[dict[str, Any]], html: str = _HTML) -> PageReading:
    page = make_readable_page(html, _URL)
    records, detail = check_reading(answer, page, _SCHEMA)
    return PageReading(page=page, records=records, detail=detail, schema=_SCHEMA)


def test_an_invented_host_is_replaced_by_the_address_on_the_page() -> None:
    answer = [{**r, "url": "https://wrong.example" + r["url"]} for r in _read(1, 2)]
    reading = _reading(answer)
    assert reading.records is not None
    assert [r["url"] for r in reading.records] == ["/n/1", "/n/2"]


@pytest.mark.parametrize(
    "record",
    [
        {"title": "Entry number 1", "url": "/n/404", "date": "2026-03-01"},
        {"title": "", "url": "/n/1", "date": "2026-03-01"},
        {"title": "Entry number 1", "url": "/n/1"},
    ],
)
def test_incomplete_or_foreign_records_make_the_reading_useless(record: dict[str, Any]) -> None:
    reading = _reading([record])
    assert reading.records is None
    assert reading.differs_from([record]).startswith("no_usable_reading")


def _found(*numbers: int, host: str = "https://site.example") -> list[dict[str, Any]]:
    return [{**r, "url": host + r["url"]} for r in _read(*numbers)]


def test_only_the_same_records_agree_with_the_reading() -> None:
    reading = _reading(_read(1, 2, 3))
    assert reading.differs_from(_found(3, 1, 2)) == ""
    assert "3 of 3 read, 4 found" in reading.differs_from(_found(1, 2, 3, 4))
    assert "2 of 3 read, 2 found" in reading.differs_from(_found(1, 2))
    assert reading.differs_from([*_found(1, 2), {**_found(3)[0], "date": "2026-03-04"}])
    assert "links_not_on_page" in reading.differs_from(_found(1, 2, 3, host="https://evil.example"))


def test_an_empty_reading_agrees_with_nothing() -> None:
    reading = _reading([])
    assert reading.says_empty
    assert reading.differs_from(_found(1)) == "reading_found_no_records"
    assert reading.differs_from([]) == "reading_found_no_records"


def _stored(key: str, title: str, date: str, **extra: Any) -> Record:
    now = datetime(2026, 3, 10, tzinfo=UTC)
    data = {"title": title, "url": key, "date": date, **extra}
    return Record(record_key=key, data=data, first_seen=now, last_seen=now)


def test_known_entries_keep_their_history_under_a_new_address() -> None:
    old = [
        _stored("/old/1", "Alpha", "2026-03-01"),
        _stored("/old/2", "Weekly bulletin", "2026-03-02"),
        _stored("/old/3", "Left the page", "2026-03-03"),
        _stored("/same", "Stays", "2026-03-04"),
    ]
    found = [
        ("/new/1", {"title": "ALPHA", "url": "/new/1", "date": "2026-03-01"}),
        ("/new/2", {"title": "Weekly bulletin", "url": "/new/2", "date": "2026-03-09"}),
        ("/same", {"title": "Stays", "url": "/same", "date": "2026-03-05"}),
    ]
    moved = {r.record_key: r for r in realign_records(old, found, _SCHEMA, ["url"])}
    assert moved.keys() == {"/new/1", "/old/1"}
    assert moved["/old/1"].status == "gone"
    assert moved["/new/1"].first_seen == old[0].first_seen
    # The stored title stays, so a real change is still reported by the next check.
    assert moved["/new/1"].data == {"title": "Alpha", "url": "/new/1", "date": "2026-03-01"}


def test_entries_with_the_same_title_and_date_are_not_guessed() -> None:
    old = [_stored("/old/1", "Notice", "2026-03-01"), _stored("/old/2", "Notice", "2026-03-01")]
    found = [("/new/1", {"title": "Notice", "url": "/new/1", "date": "2026-03-01"})]
    assert realign_records(old, found, _SCHEMA, ["url"]) == []


def test_the_probation_check_is_told_what_the_user_watches() -> None:
    cleaned = clean_html_for_agent(_HTML, base_url=_URL)

    def _message(goal: str | None) -> str:
        return _build_canary_user_message(
            base_url=_URL,
            schema=_SCHEMA,
            record_key=["url"],
            cleaned_dom=cleaned,
            secrets=(),
            goal=goal,
        )

    assert "What the user watches: Press releases" in _message(" Press \n releases ")
    assert "What the user watches" not in _message(None)


def test_links_that_differ_only_after_the_hash_are_different() -> None:
    rows = "".join(
        f'<article class="card"><h3><a href="#/job/{n}">Job number {n}</a></h3>'
        f'<p class="when">{n} March 2026</p><a href="#top">Top</a></article>'
        for n in range(1, 6)
    )
    html = _page(rows, '<a href="#top">Up</a>')
    answer = [
        {"title": f"Job number {n}", "url": f"#/job/{n}", "date": f"2026-03-{n:02d}"}
        for n in range(1, 6)
    ]
    reading = _reading([{**r, "url": f"{_URL}{r['url']}"} for r in answer], html)
    assert reading.records is not None
    assert [r["url"] for r in reading.records] == [r["url"] for r in answer]
    rules = derive_rules(html, _FIELDS, reading.records)
    assert rules is not None
    found = extract_with(rules, _FIELDS, html.encode(), "text/html", _URL)
    assert found[2]["url"] == f"{_URL}#/job/3"
    assert reading.differs_from([{**r, "url": f"{_URL}#top"} for r in found])


def test_broken_characters_make_the_reading_useless() -> None:
    reading = _reading([{**_read(1)[0], "title": "Entry \ufffd\ufffd 1"}])
    assert reading.records is None and "broken characters" in reading.detail


def test_one_bad_value_does_not_stop_the_other_records() -> None:
    rules = derive_rules(_HTML, _FIELDS, _read(1, 2, 3, 4, 5))
    assert rules is not None
    bad = '<article class="card"><h3><a href="http://[x">Broken</a></h3>'
    bad += '<p class="when">31 February 2026</p></article>'
    later = _page(bad.replace("31 February", "3 February") + _card(1) + _card(2))
    found = extract_with(rules, _FIELDS, later.encode(), "text/html", _URL)
    assert [r["title"] for r in found] == ["Broken", "Entry number 1", "Entry number 2"]
    later = _page(bad.replace("http://[x", "/n/7") + _card(1) + _card(2))
    found = extract_with(rules, _FIELDS, later.encode(), "text/html", _URL)
    assert [r["title"] for r in found] == ["Entry number 1", "Entry number 2"]


def _reader(raw: bytes, content_type: str = "text/html", copies: int = 1) -> SnapshotReader:
    documents = [
        SnapshotDoc(
            url=_URL,
            content_type=content_type,
            status_code=200,
            raw_bytes_path=f"docs/{i}.html",
            sha256=hashlib.sha256(raw).hexdigest(),
        )
        for i in range(copies)
    ]
    bundle = SnapshotBundle(
        bundle_id="b",
        source_id="s",
        fetched_at=datetime(2026, 3, 10, tzinfo=UTC),
        documents=documents,
    )
    return SnapshotReader.from_mapping(bundle, {d.raw_bytes_path: raw for d in documents})


def test_only_one_html_page_of_moderate_size_is_read() -> None:
    page = load_readable_page(_reader(_HTML.encode()))
    assert page is not None and "Entry number 3" in page.text
    assert load_readable_page(_reader(b"{}", "application/json")) is None
    assert load_readable_page(_reader(b"%PDF-1.7 x")) is None
    assert load_readable_page(_reader(_HTML.encode(), copies=2)) is None
    assert load_readable_page(_reader(b"<p>" + b"word " * 40_000 + b"</p>")) is None


@pytest.mark.parametrize(
    "html",
    [
        "<i>" * 40_000 + "x",
        "<br>" * 160_000,
        "<p>" + "a" * 80_000 + "</p>",
        "".join(f'<a href="/{n}">x</a>' for n in range(9_000)),
        _HTML.replace("<article", f'<article title="{"a" * 200_000}"'),
    ],
)
def test_hostile_pages_cost_little_time(html: str) -> None:
    started = time.monotonic()
    page = load_readable_page(_reader(html.encode()))
    if page is not None:
        derive_rules(page.html, _FIELDS, _read(1, 2, 3, 4, 5), timeout_s=2.0)
    assert time.monotonic() - started < 6.0


def test_a_new_issue_of_an_undated_series_is_not_the_old_one() -> None:
    schema = RecordSchema(fields=_SCHEMA.fields[:2])
    old = [_stored("/b/1", "Weekly bulletin", ""), _stored("/x", "X", ""), _stored("/y", "Y", "")]
    found = [
        ("/b/2", {"title": "Weekly bulletin", "url": "/b/2"}),
        ("/x", {"title": "X", "url": "/x"}),
        ("/y", {"title": "Y", "url": "/y"}),
    ]
    assert realign_records(old, found, schema, ["url"]) == []
    moved = [("/new" + key, {**data, "url": "/new" + key}) for key, data in found]
    keys = {r.record_key for r in realign_records(old, moved, schema, ["url"])}
    assert {"/newx".replace("newx", "new/x"), "/new/y", "/new/b/2"} <= keys


def test_without_a_title_all_texts_have_to_match() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="country", type="str"),
            FieldDef(name="name", type="str"),
            FieldDef(name="url", type="url"),
        ]
    )
    now = datetime(2026, 3, 10, tzinfo=UTC)
    data = {"country": "Germany", "name": "Humboldt postdoc", "url": "/h"}
    old = [Record(record_key="/h", data=data, first_seen=now, last_seen=now)]
    other = [("/d", {"country": "Germany", "name": "DAAD PhD", "url": "/d"})]
    assert realign_records(old, other, schema, ["url"]) == []
