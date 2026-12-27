"""Verification must work on pages with year-less dates and with records outside the main block."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from faren.agent import CanaryVerifier, clean_html_for_agent, ground_canary_records
from faren.agent.canary import (
    CanaryExtractionResponse,
    _values_match_tolerantly,
    _window_on_records,
    compare_canary_against_extractor,
)
from faren.llm.fake import FakeLLM
from faren.llm.models import ModelTarget, RouterConfig
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.records.models import FieldDef, RecordSchema
from faren.sandbox.base import SnapshotReader
from faren.sources.models import SnapshotBundle, SnapshotDoc

_BASE_URL = "https://example.edu.tr/duyurular"
_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="title", type="str", required=True),
        FieldDef(name="date", type="date", required=True),
        FieldDef(name="url", type="url", required=True),
    ]
)


def _listing(entries: list[tuple[str, str, str]]) -> str:
    items = "".join(
        f'<div class="item"><div class="month">{month}</div><div class="day">{day}</div>'
        f'<h3><a href="/d/{idx}">{title}</a></h3></div>'
        for idx, (month, day, title) in enumerate(entries, start=1)
    )
    return f'<html><body><div class="list">{items}</div></body></html>'


# "Ara 24" directly followed by a title that starts with a year reads like "Ara 24 2027".
_YEARLESS = _listing(
    [
        ("Ara", "24", "2027 Yılı Seviye Tespit Sınavı Takvimi"),
        ("Ara", "18", "Münhal Kadro Duyurusu"),
        ("Ara", "16", "Spor Dostu Kampüs Programı"),
        ("Kas", "27", "Mısır Hükûmeti Bursu"),
    ]
)


def _record(idx: int, title: str, date: str) -> dict[str, Any]:
    return {"title": title, "date": date, "url": f"https://example.edu.tr/d/{idx}"}


def test_yearless_page_dates_ground_records_whatever_year_the_model_adds() -> None:
    dom = clean_html_for_agent(_YEARLESS, base_url=_BASE_URL)
    grounded = ground_canary_records(
        [
            _record(1, "2027 Yılı Seviye Tespit Sınavı Takvimi", "2026-12-24"),
            _record(2, "Münhal Kadro Duyurusu", "Ara 18"),
            _record(3, "Spor Dostu Kampüs Programı", "2026-12-16"),
        ],
        cleaned_dom=dom,
        schema=_SCHEMA,
        base_url=_BASE_URL,
    )
    assert [r["date"] for r in grounded] == ["--12-24", "--12-18", "--12-16"]


def test_yearless_page_still_rejects_a_day_that_is_not_on_the_page() -> None:
    dom = clean_html_for_agent(_YEARLESS, base_url=_BASE_URL)
    assert (
        ground_canary_records(
            [_record(2, "Münhal Kadro Duyurusu", "2026-12-19")],
            cleaned_dom=dom,
            schema=_SCHEMA,
            base_url=_BASE_URL,
        )
        == []
    )


def test_page_with_full_dates_does_not_accept_a_wrong_year() -> None:
    html = _listing(
        [("24", "Aralık 2026", "A"), ("18", "Aralık 2026", "B"), ("1", "Ocak 2026", "C")]
    )
    dom = clean_html_for_agent(html, base_url=_BASE_URL)
    assert (
        ground_canary_records(
            [_record(1, "A", "2025-12-24")], cleaned_dom=dom, schema=_SCHEMA, base_url=_BASE_URL
        )
        == []
    )


@pytest.mark.parametrize(
    ("extracted", "expected"), [("2026-12-24", True), ("2026-12-23", False), (None, False)]
)
def test_yearless_canary_date_is_compared_by_day_and_month(
    extracted: str | None, expected: bool
) -> None:
    field = _SCHEMA.field_map()["date"]
    assert _values_match_tolerantly(field, "--12-24", extracted) is expected


def _reader(html: str) -> tuple[SnapshotBundle, SnapshotReader]:
    raw = html.encode()
    doc = SnapshotDoc(
        url=_BASE_URL,
        content_type="text/html; charset=utf-8",
        status_code=200,
        sha256=hashlib.sha256(raw).hexdigest(),
        raw_bytes_path="docs/0.html",
    )
    bundle = SnapshotBundle(
        bundle_id="b1",
        source_id="src_1",
        fetched_at=datetime(2026, 12, 27, tzinfo=UTC),
        documents=[doc],
    )
    return bundle, SnapshotReader.from_mapping(bundle, {"docs/0.html": raw})


async def test_canary_reads_the_whole_page_when_the_main_block_misses_the_records() -> None:
    """A long footer link list must not hide a short announcement list from the verifier."""
    footer = "".join(
        f'<li><a href="https://b{i}.example.org/">Birim {i}</a></li>' for i in range(9)
    )
    news = "".join(
        f'<div class="list"><a href="/d/{i}">Duyuru başlığı {i}</a></div>' for i in range(1, 4)
    )
    html = (
        f"<html><body><div id='top'><span>x</span>{news}</div>"
        f"<div><ul>{footer}</ul></div></body></html>"
    )
    schema = RecordSchema(
        fields=[
            FieldDef(name="title", type="str", required=True),
            FieldDef(name="url", type="url", required=True),
        ]
    )
    records = [
        {"title": f"Duyuru başlığı {i}", "url": f"https://example.edu.tr/d/{i}"}
        for i in range(1, 4)
    ]
    fake = FakeLLM(
        responses={
            "t": [
                RawLLMOutcome(
                    text=json.dumps({"records": records}, ensure_ascii=False),
                    finish_reason="stop",
                    prompt_tokens=10,
                    completion_tokens=10,
                    total_tokens=20,
                )
            ]
        }
    )
    target = ModelTarget(name="t", provider="fake", model="fake/t")
    llm = LLMRouter(RouterConfig(chains={"canary": [target]}), fake)
    bundle, reader = _reader(html)
    result = await CanaryVerifier(llm).verify(
        source_id="src_1",
        bundle=bundle,
        reader=reader,
        schema=schema,
        record_key=["url"],
        extractor_records=[(r["url"], r) for r in records],
        budget_key="source:src_1",
    )
    assert "Duyuru başlığı 1" in str(fake.invocations[0].messages)
    assert result.outcome == "verified", result.detail


def test_line_breaks_copied_from_a_table_cell_do_not_fail_grounding() -> None:
    html = "<table><tr><td>e-YDS</td><td>07.01.2026 14:00<br/>15.01.2026 23:59</td></tr></table>"
    schema = RecordSchema(
        fields=[
            FieldDef(name="exam", type="str", required=True),
            FieldDef(name="dates", type="str", required=True),
        ]
    )
    answer = CanaryExtractionResponse(
        records=[{"exam": "e-YDS", "dates": "07.01.2026 14:00<br/>15.01.2026 23:59"}]
    )
    grounded = ground_canary_records(
        answer.records,
        cleaned_dom=clean_html_for_agent(html, base_url="https://example.edu.tr"),
        schema=schema,
    )
    assert len(grounded) == 1


@pytest.mark.parametrize(
    ("url", "grounded"),
    [("https://example.edu.tr/list", 1), ("https://example.edu.tr/other", 0)],
)
def test_the_address_of_the_page_itself_counts_as_grounded(url: str, grounded: int) -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="title", type="str", required=True),
            FieldDef(name="page", type="url", required=True),
        ]
    )
    base = "https://example.edu.tr/list"
    dom = clean_html_for_agent("<p>Duyuru</p>", base_url=base)
    records = [{"title": "Duyuru", "page": url}]
    result = ground_canary_records(records, cleaned_dom=dom, schema=schema, base_url=base)
    assert len(result) == grounded


async def test_a_repeated_key_is_a_misreading_and_not_a_mismatch() -> None:
    """``e-YDS`` stands on many rows; the exam is told apart by its full name."""
    rows = [("e-YDS", "e-YDS 2027/1"), ("KPSS", "KPSS Lisans"), ("e-YDS", "e-YDS 2027/2")]
    rows += [("ALES", "ALES 2027/1"), ("DGS", "DGS 2027")]
    html = "".join(
        f"<tr><td><a>{short}</a><p>{full}</p><p>{n}</p></td></tr>"
        for n, (short, full) in enumerate(rows)
    )
    fake = FakeLLM(
        responses={
            "t": [
                RawLLMOutcome(
                    text=json.dumps(
                        {"records": [{"exam": short, "n": n} for n, (short, _) in enumerate(rows)]}
                    ),
                    finish_reason="stop",
                    prompt_tokens=10,
                    completion_tokens=10,
                    total_tokens=20,
                )
            ]
        }
    )
    target = ModelTarget(name="t", provider="fake", model="fake/t")
    llm = LLMRouter(RouterConfig(chains={"canary": [target]}), fake)
    bundle, reader = _reader(f"<html><body><table>{html}</table></body></html>")
    result = await CanaryVerifier(llm).verify(
        source_id="src_1",
        bundle=bundle,
        reader=reader,
        schema=RecordSchema(
            fields=[
                FieldDef(name="exam", type="str", required=True),
                FieldDef(name="n", type="int", required=True),
            ]
        ),
        record_key=["exam"],
        extractor_records=[(full, {"exam": full, "n": 900}) for _, full in rows],
        budget_key="source:src_1",
    )
    assert result.outcome == "inconclusive", result.detail
    assert "same record key" in result.detail


@pytest.mark.parametrize(("canary_day", "overlap"), [("2027-01-16", 1.0), ("2027-01-17", 0.0)])
def test_a_shortened_key_is_accepted_only_when_the_rest_of_the_row_matches(
    canary_day: str, overlap: float
) -> None:
    html = "<p>e-YDS 2027/1</p><p>e-YDS 2027/2</p><p>2027-01-16</p><p>2027-01-17</p>"
    schema = RecordSchema(
        fields=[
            FieldDef(name="exam", type="str", required=True),
            FieldDef(name="day", type="date", required=True),
        ]
    )
    extracted = [
        ("e-YDS 2027/1", {"exam": "e-YDS 2027/1", "day": "2027-01-16"}),
        ("e-YDS 2027/2", {"exam": "e-YDS 2027/2", "day": "2027-05-08"}),
    ]
    _, score, _ = compare_canary_against_extractor(
        [{"exam": "e-YDS", "day": canary_day}],
        extracted,
        schema=schema,
        record_key=["exam"],
        min_overlap=0.6,
        base_url="https://example.org/",
        cleaned_dom=clean_html_for_agent(html, base_url="https://example.org/"),
    )
    assert score == overlap


def test_tags_joined_with_commas_or_spaces_are_the_same() -> None:
    tags = FieldDef(name="tags", type="str")
    assert _values_match_tolerantly(tags, "courage friends", "courage, friends")
    assert _values_match_tolerantly(tags, "20.01.2027 / 28.01.2027", "20.01.2027 28.01.2027")
    assert not _values_match_tolerantly(tags, "courage", "courage, friends")


def test_a_long_page_is_shown_from_where_the_records_are() -> None:
    old = "".join(f"<tr><td>KPSS 2026/{i}</td></tr>\n" for i in range(1000))
    new = "".join(f"<tr><td>KPSS 2027/{i} A & B</td></tr>\n" for i in range(5)).replace(
        "&", "&amp;"
    )
    records = [(f"KPSS 2027/{i} A & B", {"exam": f"KPSS 2027/{i} A & B"}) for i in range(5)]
    window = _window_on_records(old + new, records, record_key=["exam"], max_chars=12_000)
    assert window is not None
    assert window.startswith("<tr>") and "KPSS 2027/4 A &amp; B" in window
    assert _window_on_records(new + old, records, record_key=["exam"], max_chars=12_000) is None
