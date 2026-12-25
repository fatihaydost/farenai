"""Repair jobs in which the model reads the redesigned page and rules are derived from that."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from bs4 import BeautifulSoup
from pydantic import BaseModel

from faren.agent.page_reading import ReadingResponse
from faren.agent.repairer import (
    RepairActionEnvelope,
    RepairGiveUpAction,
    RepairProposePatchAction,
    _version_note,
)
from faren.fetch.http_fetcher import FetchedDocument
from faren.llm.models import AttemptRecord, LLMRouterError, RoleName, RouterResult
from faren.sources.patch import ReplaceExtractorCodeOp, SourceSpecPatch, UpdateFetchPlanOp
from faren.storage.repositories import RecordRepository, SourceSpecRepository
from faren.testing.fixture_app import render_fixture_html
from tests.test_agent_regeneration import _MERGED_TITLE_CODE, _explorer_script, _Job
from tests.test_agent_repairer import _SEED_URL, _V3_REDESIGN_CODE, _make_spec

_NEW_PAGE = render_fixture_html("v3_redesign")


def _page_records(html: str = _NEW_PAGE) -> list[dict[str, Any]]:
    """What a careful reader finds on the redesigned fixture page."""
    out = []
    for row in BeautifulSoup(html, "lxml").select("tr.grant-row"):
        link = row.select_one("a")
        deadline = row.select_one("td.grant-deadline")
        assert link is not None and deadline is not None
        href = str(link["href"])
        numbers = [td.get_text(strip=True) for td in row.select("td")]
        out.append(
            {
                "id": href.rstrip("/").rsplit("/", 1)[-1],
                "title": link.get_text(strip=True),
                "deadline": deadline.get_text(strip=True),
                "stipend": next(int(n) for n in reversed(numbers) if n.isdigit()),
                "url": href,
            }
        )
    return out


class _ReadingLLM:
    """Answers the reading, then follows the Explorer script; patch attempts give up."""

    def __init__(self, reading: Any, explorer: Sequence[Any] = ()) -> None:
        self._reading = reading
        self._explorer = list(explorer)
        self.calls: list[str] = []
        self.prompt = ""

    async def complete_structured[T: BaseModel](
        self,
        *,
        role: RoleName,
        messages: list[dict[str, str]],
        response_model: type[T],
        budget_key: str,
        **_kwargs: Any,
    ) -> RouterResult[T]:
        if response_model is ReadingResponse:
            self.calls.append("reading")
            self.prompt = messages[-1]["content"]
            if isinstance(self._reading, Exception):
                raise self._reading
            data: Any = {"records": self._reading}
        else:
            self.calls.append(role)
            data = (
                self._explorer.pop(0).model_dump()
                if role == "explorer"
                else RepairActionEnvelope(action=RepairGiveUpAction(reason="cannot")).model_dump()
            )
        attempt = AttemptRecord(
            role=role,
            budget_key=budget_key,
            target_name="t",
            provider="fake",
            model="fake/model",
            attempt_number=1,
            status="ok",
            latency_ms=1.0,
            prompt_tokens=60,
            completion_tokens=40,
            total_tokens=100,
        )
        return RouterResult(
            role=role,
            budget_key=budget_key,
            parsed=response_model.model_validate(data),
            target_name="t",
            provider="fake",
            model="fake/model",
            attempts=[attempt],
            total_tokens=100,
            total_latency_ms=1.0,
        )


async def _run(tmp_path: Path, llm: _ReadingLLM, **kwargs: Any) -> tuple[Any, Any, Any, Any]:
    job = _Job(tmp_path, llm, **kwargs)
    try:
        source, rows = await job.run()
        version = source.active_spec_version or 0
        spec = await job.db.run(lambda conn: SourceSpecRepository.get(conn, "src-1", version))
        records = await job.db.run(
            lambda conn: RecordRepository.list_all(conn, "src-1", status="active")
        )
        return source, rows, spec, records
    finally:
        await job.db.close()


async def test_rules_from_the_reading_go_live_after_one_call(tmp_path: Path) -> None:
    llm = _ReadingLLM(_page_records())
    source, rows, spec, _ = await _run(tmp_path, llm)
    assert llm.calls == ["reading"]
    assert (source.health_state, source.active_spec_version) == ("probation", 2)
    assert [(r.status, r.detail, r.llm_calls, r.total_tokens) for r in rows] == [
        ("succeeded", "rules_from_reading_v2", 1, 100)
    ]
    assert spec.summary in (_version_note("rules", "tr"), _version_note("rules", "en"))
    for record in _page_records():  # the stored code holds rules, no records
        assert record["title"] not in spec.extractor.source


async def test_stored_records_are_not_shown_to_the_model(tmp_path: Path) -> None:
    llm = _ReadingLLM([])
    await _run(tmp_path, llm, broken_html="<html><body><p>Nothing</p></body></html>")
    assert "Nothing" in llm.prompt
    assert all(record["title"] not in llm.prompt for record in _page_records())


async def test_code_goes_live_only_if_it_equals_the_reading(tmp_path: Path) -> None:
    # One amount is misread, so no rule explains the reading and the model writes code.
    wrong = _page_records()
    wrong[0]["stipend"] += 1
    llm = _ReadingLLM(wrong, _explorer_script(_V3_REDESIGN_CODE))
    source, rows, *_ = await _run(tmp_path, llm)
    assert llm.calls == ["reading", "explorer", "explorer"]
    assert (source.health_state, source.active_spec_version) == ("needs_attention", 1)
    assert [r.attempt_number for r in rows] == [1]  # patches would meet the same reading
    assert rows[0].detail.startswith("held_for_approval")
    assert "differs_from_reading" in rows[0].detail


async def test_wrong_code_is_held_when_the_reading_is_right_but_gives_no_rules(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setattr("faren.agent.repairer.derive_rules", lambda *_a, **_k: None)
    bad = _ReadingLLM(_page_records(), _explorer_script(_MERGED_TITLE_CODE))
    source, *_ = await _run(tmp_path / "bad", bad)
    assert source.active_spec_version == 1
    good = _ReadingLLM(_page_records(), _explorer_script(_V3_REDESIGN_CODE))
    source, rows, *_ = await _run(tmp_path / "good", good)
    assert source.active_spec_version == 2
    assert rows[0].detail == "regenerated_v2"
    assert (rows[0].llm_calls, rows[0].total_tokens) == (3, 300)


async def test_a_list_the_model_reads_as_empty_stops_code_that_finds_records(
    tmp_path: Path,
) -> None:
    llm = _ReadingLLM([])
    source, rows, *_ = await _run(tmp_path, llm)
    assert source.active_spec_version == 1
    assert "explorer" not in llm.calls  # nothing it could write would go live
    assert "reading_found_no_records" in (rows[0].detail or "")


async def test_a_failed_reading_lets_nothing_go_live(tmp_path: Path) -> None:
    llm = _ReadingLLM(LLMRouterError("down"), _explorer_script(_V3_REDESIGN_CODE))
    source, rows, *_ = await _run(tmp_path, llm)
    assert (source.health_state, source.active_spec_version) == ("needs_attention", 1)
    assert "held_for_approval" in (rows[-1].detail or "")


async def test_a_field_the_page_does_not_show_falls_back_to_stored_records(
    tmp_path: Path,
) -> None:
    hidden = [{**record, "id": None} for record in _page_records()]
    llm = _ReadingLLM(hidden, _explorer_script(_V3_REDESIGN_CODE))
    source, rows, *_ = await _run(tmp_path, llm)
    assert source.active_spec_version == 2
    assert (rows[0].llm_calls, rows[0].total_tokens) == (3, 300)


async def test_a_shorter_list_lowers_the_minimum(tmp_path: Path) -> None:
    soup = BeautifulSoup(_NEW_PAGE, "lxml")
    for row in soup.select("tr.grant-row")[2:]:
        row.decompose()
    html = str(soup)
    source, _, spec, _ = await _run(tmp_path, _ReadingLLM(_page_records(html)), broken_html=html)
    assert source.active_spec_version == 2
    assert spec.expectations.min_records == 1


async def test_known_records_move_to_their_new_addresses(tmp_path: Path) -> None:
    html = re.sub(r"SCH-2026-0(\d)", r"call-\1", _NEW_PAGE)
    *_, records = await _run(tmp_path, _ReadingLLM(_page_records(html)), broken_html=html)
    assert {r.record_key for r in records} == {r["id"] for r in _page_records(html)}
    assert all(r.data["id"] == r.record_key for r in records)
    assert all(r.data["url"].endswith(r.record_key) for r in records)


async def test_a_reading_of_the_wrong_block_is_held(tmp_path: Path) -> None:
    box = "".join(
        f'<li class="hot"><a href="/announcements/HOT-{n}">Hot call {n}</a>'
        f"<b>2026-11-0{n}</b><i>{n}00</i></li>"
        for n in (1, 2, 3)
    )
    html = _NEW_PAGE.replace("</body>", f"<ul>{box}</ul></body>")
    wrong = [
        {
            "id": f"HOT-{n}",
            "title": f"Hot call {n}",
            "deadline": f"2026-11-0{n}",
            "stipend": n * 100,
            "url": f"/announcements/HOT-{n}",
        }
        for n in (1, 2, 3)
    ]
    llm = _ReadingLLM(wrong)
    source, rows, spec, _ = await _run(tmp_path, llm, broken_html=html)
    assert llm.calls == ["reading"]
    assert (source.health_state, source.active_spec_version) == ("needs_attention", 1)
    assert "reading_misses_known_records (0 of 6)" in (rows[0].detail or "")
    assert spec.expectations.min_records == 3


async def test_the_page_is_read_when_the_incident_continues(tmp_path: Path) -> None:
    llm = _ReadingLLM(_page_records())
    job = _Job(tmp_path, llm)
    try:
        await job.db.initialize()
        enqueue = job.service.enqueue_repair

        def _enqueue(**kwargs: Any) -> Any:
            with sqlite3.connect(tmp_path / "job.db") as conn:
                conn.execute("UPDATE sources SET repair_attempts_for_incident = 1")
            return enqueue(**kwargs)

        job.service.enqueue_repair = _enqueue  # type: ignore[method-assign]
        source, rows = await job.run()
        assert llm.calls == ["reading"]
        assert [(r.attempt_number, r.detail) for r in rows] == [(2, "rules_from_reading_v2")]
        assert source.active_spec_version == 2
    finally:
        await job.db.close()


class _RefetchingLLM(_ReadingLLM):
    """After the reading, a patch with new code and a fetch plan that changes nothing real."""

    async def complete_structured(self, **kwargs: Any) -> Any:
        if kwargs["role"] == "repairer" and kwargs["response_model"] is not ReadingResponse:
            plan = _make_spec().fetch_plan.model_copy(update={"max_pages": 2})
            action = RepairProposePatchAction(
                patch=SourceSpecPatch(
                    summary="refetch",
                    operations=[
                        UpdateFetchPlanOp(fetch_plan=plan),
                        ReplaceExtractorCodeOp(code=_V3_REDESIGN_CODE),
                    ],
                )
            )
            self.calls.append("patch")
            result = await super().complete_structured(
                **{**kwargs, "response_model": RepairActionEnvelope}
            )
            return result.model_copy(update={"parsed": RepairActionEnvelope(action=action)})
        return await super().complete_structured(**kwargs)


@pytest.mark.parametrize("other_page", [False, True])
async def test_a_patch_cannot_leave_the_reading_behind(tmp_path: Path, other_page: bool) -> None:
    llm = _RefetchingLLM([])  # the model saw an empty list
    job = _Job(tmp_path, llm)
    raw = (_NEW_PAGE + ("<!-- rendered -->" if other_page else "")).encode()

    class _Fetcher:
        async def fetch_plan(self, _plan: Any) -> list[FetchedDocument]:
            return [
                FetchedDocument(
                    url=_SEED_URL,
                    content_type="text/html; charset=utf-8",
                    status_code=200,
                    raw_bytes=raw,
                    sha256=hashlib.sha256(raw).hexdigest(),
                )
            ]

    job.service._fetcher = _Fetcher()
    try:
        source, rows = await job.run()
        assert "patch" in llm.calls
        assert source.active_spec_version == 1
        assert llm.calls.count("reading") == (3 if other_page else 1)  # once per fetched page
        assert "reading_found_no_records" in " ".join(r.detail or "" for r in rows)
    finally:
        await job.db.close()


async def test_the_page_that_was_read_counts_as_one_verified_run(tmp_path: Path) -> None:
    source, *_ = await _run(tmp_path, _ReadingLLM(_page_records()))
    assert (source.probation_verified_runs, source.probation_required_runs) == (1, 2)


def test_the_version_note_follows_the_interface_language() -> None:
    assert _version_note("rules", "tr").startswith("Sayfa düzeni değişti")
    assert _version_note("code", None).startswith("Page layout changed")
