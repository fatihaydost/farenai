"""Tests for bounded patch-based RepairerAgent and RepairerService (Task S2-3)."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from bs4 import BeautifulSoup
from pydantic import BaseModel

from faren.agent.repairer import (
    MAX_DAILY_REPAIR_ATTEMPTS,
    MAX_REPAIR_ATTEMPTS_PER_INCIDENT,
    RepairActionEnvelope,
    RepairerAgent,
    RepairerService,
    RepairGiveUpAction,
    RepairProposePatchAction,
    ShadowRunEvaluation,
    compute_field_agreement,
    find_merged_text_fields,
    find_replaced_fields,
)
from faren.events import SSEEvent
from faren.fetch.http_fetcher import FetchedDocument
from faren.fetch.snapshot_store import SnapshotStore
from faren.llm.models import AttemptRecord, LLMChainExhaustedError, RoleName, RouterResult
from faren.records.models import Expectations, FieldDef, Record, RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunResult
from faren.sources.locks import SourceLockRegistry
from faren.sources.models import ExtractorCode, FetchPlan, SnapshotBundle, SourceSpec
from faren.sources.patch import (
    PatchExtractorBlocksOp,
    ReplaceExtractorCodeOp,
    SearchReplaceBlock,
    SourceSpecPatch,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    RecordRepository,
    RepairAttemptRepository,
    RepairAttemptRow,
    RunRepository,
    RunRow,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.fixture_app import render_fixture_html
from faren.testing.forbidden_llm import ForbiddenLLM


@pytest.fixture(autouse=True)
def _pages_without_a_reading(unreadable_pages: None) -> None:
    """These tests cover sources the model cannot read (PDF, JSON, paged): stored records decide."""


_TS0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
_TS1 = datetime(2026, 12, 11, 10, 5, 0, tzinfo=UTC)
_SEED_URL = "http://127.0.0.1:8765/announcements"

_V1_CODE = """from bs4 import BeautifulSoup
from urllib.parse import urljoin

def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    rows = []
    for card in soup.select("article.announcement-card"):
        code = card.get("data-id")
        link = card.select_one("a.announcement-link")
        deadline = card.select_one("span.announcement-deadline")
        stipend = card.select_one("span.announcement-stipend")
        if not (code and link and deadline and stipend):
            continue
        rows.append({
            "id": str(code),
            "title": link.get_text(strip=True),
            "deadline": deadline.get_text(strip=True),
            "stipend": int(stipend.get_text(strip=True)),
            "url": urljoin(doc.url, str(link.get("href", ""))),
        })
    return rows
"""

_V3_REDESIGN_CODE = """from bs4 import BeautifulSoup
from urllib.parse import urljoin

def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    rows = []
    for card in soup.select("tr.grant-row"):
        code = card.get("data-grant-code")
        link = card.select_one("td.grant-title a")
        deadline = card.select_one("td.grant-deadline")
        stipend = card.select_one("td.grant-stipend")
        if not (code and link and deadline and stipend):
            continue
        rows.append({
            "id": str(code),
            "title": link.get_text(strip=True),
            "deadline": deadline.get_text(strip=True),
            "stipend": int(stipend.get_text(strip=True)),
            "url": urljoin(doc.url, str(link.get("href", ""))),
        })
    return rows
"""

_COMPATIBLE_DUAL_CODE = """from bs4 import BeautifulSoup
from urllib.parse import urljoin

def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    rows = []
    for card in soup.select("article.announcement-card, tr.grant-row"):
        code = card.get("data-id") or card.get("data-grant-code")
        link = card.select_one("a.announcement-link") or card.select_one("td.grant-title a")
        dl = card.select_one("span.announcement-deadline") or card.select_one("td.grant-deadline")
        st = card.select_one("span.announcement-stipend") or card.select_one("td.grant-stipend")
        if not (code and link and dl and st):
            continue
        rows.append({
            "id": str(code),
            "title": link.get_text(strip=True),
            "deadline": dl.get_text(strip=True),
            "stipend": int(st.get_text(strip=True)),
            "url": urljoin(doc.url, str(link.get("href", ""))),
        })
    return rows
"""

_V1_SELECTOR_SNIPPET = (
    '    for card in soup.select("article.announcement-card"):\n'
    '        code = card.get("data-id")\n'
    '        link = card.select_one("a.announcement-link")\n'
    '        deadline = card.select_one("span.announcement-deadline")\n'
    '        stipend = card.select_one("span.announcement-stipend")'
)

_V3_SELECTOR_SNIPPET = (
    '    for card in soup.select("tr.grant-row"):\n'
    '        code = card.get("data-grant-code")\n'
    '        link = card.select_one("td.grant-title a")\n'
    '        deadline = card.select_one("td.grant-deadline")\n'
    '        stipend = card.select_one("td.grant-stipend")'
)


class _SpyEventPublisher:
    def __init__(self) -> None:
        self.events: list[SSEEvent] = []

    def publish(self, event: SSEEvent) -> int:
        self.events.append(event)
        return 1


class _CodeExecSandboxRunner:
    """In-test SandboxRunner executing Python test extractors cleanly without Docker."""

    def __init__(
        self,
        snapshot_store: SnapshotStore,
        *,
        unavailable: bool = False,
        delay_s: float = 0.0,
    ) -> None:
        self._store = snapshot_store
        self.unavailable = unavailable
        self.delay_s = delay_s
        self.calls: list[SandboxRequest] = []

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.calls.append(request)
        if self.delay_s > 0:
            await asyncio.sleep(self.delay_s)
        if self.unavailable:
            return SandboxRunResult(
                status="sandbox_unavailable",
                records=[],
                logs=[],
                exit_code=-1,
                oom_killed=False,
                duration_s=0.01,
                stderr_tail="Docker daemon unavailable",
            )
        assert isinstance(request.extractor, ExtractorCode)
        reader = self._store.open_reader(request.snapshot)
        namespace: dict[str, Any] = {}
        try:
            compiled = compile(request.extractor.source, "<test-extractor>", "exec")
            exec(compiled, namespace)  # noqa: S102
            fn = namespace["extract"]
            records = fn(reader, lambda _lvl, _msg: None)
            if not isinstance(records, list):
                return SandboxRunResult(
                    status="invalid_output",
                    records=[],
                    logs=[],
                    exit_code=0,
                    oom_killed=False,
                    duration_s=0.01,
                    stderr_tail="extract must return list",
                )
            return SandboxRunResult(
                status="ok",
                records=records,
                logs=[],
                exit_code=0,
                oom_killed=False,
                duration_s=0.01,
                stderr_tail="",
            )
        except Exception as exc:
            return SandboxRunResult(
                status="extractor_error",
                records=[],
                logs=[],
                exit_code=1,
                oom_killed=False,
                duration_s=0.01,
                stderr_tail=f"{type(exc).__name__}: {exc}",
            )


class _ScriptedRepairLLM:
    """Deterministic StructuredLLMClient returning scripted RepairActionEnvelopes."""

    def __init__(
        self,
        responses: Sequence[RepairActionEnvelope | Exception],
        *,
        model: str = "meta/test-repair:free",
        delay_s: float = 0.0,
        on_call: Any = None,
    ) -> None:
        self._responses = list(responses)
        self._model = model
        self._delay_s = delay_s
        self._on_call = on_call
        self.recorded_messages: list[list[dict[str, str]]] = []
        self.call_count = 0

    async def complete_structured[T: BaseModel](
        self,
        *,
        role: RoleName,
        messages: list[dict[str, str]],
        response_model: type[T],
        budget_key: str,
        daily_token_budget: int | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        validator: Any = None,
        allow_self_correction: bool = True,
        max_total_attempts: int | None = None,
        call_deadline_s: float | None = None,
    ) -> RouterResult[T]:
        if role == "explorer":  # the regeneration step has its own tests
            raise LLMChainExhaustedError("explorer", [])
        assert role == "repairer"
        self.call_count += 1
        self.recorded_messages.append([dict(m) for m in messages])
        if self._on_call is not None:
            res = self._on_call(self.call_count)
            if asyncio.iscoroutine(res):
                await res
        if self._delay_s > 0:
            await asyncio.sleep(self._delay_s)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        parsed = response_model.model_validate(item.model_dump())
        attempt = AttemptRecord(
            role="repairer",
            budget_key=budget_key,
            target_name="repair-free-1",
            provider="fake",
            model=self._model,
            attempt_number=1,
            status="ok",
            latency_ms=12.0,
            prompt_tokens=300,
            completion_tokens=150,
            total_tokens=450,
        )
        return RouterResult(
            role="repairer",
            budget_key=budget_key,
            parsed=parsed,
            target_name="repair-free-1",
            provider="fake",
            model=self._model,
            attempts=[attempt],
            total_tokens=450,
            total_latency_ms=12.0,
        )


def _make_schema() -> RecordSchema:
    return RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=False),
            FieldDef(name="title", type="str", required=True, track_changes=True),
            FieldDef(name="deadline", type="date", required=True, track_changes=True),
            FieldDef(name="stipend", type="int", required=True, track_changes=True),
            FieldDef(name="url", type="url", required=True, track_changes=False),
        ]
    )


def _make_spec(*, version: int = 1, code: str = _V1_CODE, min_records: int = 3) -> SourceSpec:
    return SourceSpec(
        version=version,
        fetch_plan=FetchPlan(seed_urls=[_SEED_URL], tier="static_http", max_pages=1),
        record_schema=_make_schema(),
        record_key=["id"],
        expectations=Expectations(min_records=min_records, can_be_empty=False),
        extractor=ExtractorCode(source=code),
        author="explore",
        summary="Initial scholarship extractor",
    )


def _save_html_snapshot(
    store: SnapshotStore,
    conn: sqlite3.Connection,
    *,
    source_id: str,
    bundle_id: str,
    html: str,
    fetched_at: datetime = _TS0,
) -> SnapshotBundle:
    raw = html.encode("utf-8")
    doc = FetchedDocument(
        url=_SEED_URL,
        content_type="text/html; charset=utf-8",
        status_code=200,
        raw_bytes=raw,
        sha256=hashlib.sha256(raw).hexdigest(),
    )
    bundle = store.save_bundle(source_id, [doc], fetched_at=fetched_at, bundle_id=bundle_id)
    SnapshotRepository.insert(conn, bundle)
    return bundle


def _seed_v1_records(conn: sqlite3.Connection, source_id: str) -> list[str]:
    v1_html = render_fixture_html("v1")
    soup = BeautifulSoup(v1_html, "lxml")
    keys: list[str] = []
    records: list[Record] = []
    for card in soup.select("article.announcement-card"):
        cid = str(card.get("data-id"))
        link = card.select_one("a.announcement-link")
        deadline = card.select_one("span.announcement-deadline")
        stipend = card.select_one("span.announcement-stipend")
        assert link and deadline and stipend
        keys.append(cid)
        records.append(
            Record(
                record_key=cid,
                data={
                    "id": cid,
                    "title": link.get_text(strip=True),
                    "deadline": deadline.get_text(strip=True),
                    "stipend": int(stipend.get_text(strip=True)),
                    "url": f"http://127.0.0.1:8765/announcements/{cid}",
                },
                status="active",
                first_seen=_TS0,
                last_seen=_TS0,
            )
        )
    RecordRepository.upsert_many(conn, source_id, records)
    return keys


def _make_patch_v1_to_redesign() -> RepairActionEnvelope:
    return RepairActionEnvelope(
        action=RepairProposePatchAction(
            patch=SourceSpecPatch(
                summary="Switch selectors to redesigned grant-table markup",
                operations=[
                    PatchExtractorBlocksOp(
                        blocks=[
                            SearchReplaceBlock(
                                search=_V1_SELECTOR_SNIPPET,
                                replace=_V3_SELECTOR_SNIPPET,
                            )
                        ]
                    )
                ],
            )
        )
    )


async def _setup_source(
    db: Database,
    store: SnapshotStore,
    *,
    source_id: str = "src-1",
    health_state: str = "confirmed_drift",
    broken_html: str | None = None,
    healthy_html: str | None = None,
    seed_records: bool = True,
    spec_code: str = _V1_CODE,
    min_records: int = 3,
    repair_attempts_for_incident: int = 0,
) -> tuple[str, str | None, list[str]]:
    def _seed(conn: sqlite3.Connection) -> tuple[str, str | None, list[str]]:
        src = SourceRow.model_validate(
            {
                "source_id": source_id,
                "name": f"Source {source_id}",
                "seed_url": _SEED_URL,
                "active_spec_version": 1,
                "graduation_state": "scripted",
                "health_state": health_state,
                "baseline_established": True,
                "schema_locked": True,
                "probation_verified_runs": 2,
                "probation_required_runs": 2,
                "repair_attempts_for_incident": repair_attempts_for_incident,
                "created_at": _TS0,
                "updated_at": _TS0,
            }
        )
        SourceRepository.insert(conn, src)
        SourceSpecRepository.insert(
            conn,
            source_id,
            _make_spec(version=1, code=spec_code, min_records=min_records),
            created_at=_TS0,
        )
        healthy_bid: str | None = None
        if healthy_html is not None:
            hb = _save_html_snapshot(
                store,
                conn,
                source_id=source_id,
                bundle_id=f"{source_id}_healthy",
                html=healthy_html,
                fetched_at=_TS0,
            )
            healthy_bid = hb.bundle_id
            SourceRepository.update(
                conn, src.model_copy(update={"last_healthy_bundle_id": healthy_bid})
            )
        bb = _save_html_snapshot(
            store,
            conn,
            source_id=source_id,
            bundle_id=f"{source_id}_broken",
            html=broken_html if broken_html is not None else render_fixture_html("v3_redesign"),
            fetched_at=_TS1,
        )
        RunRepository.insert(
            conn,
            RunRow(
                run_id=f"run_{source_id}_broken",
                source_id=source_id,
                spec_version=1,
                status="extract_error",
                started_at=_TS0,
                finished_at=_TS1,
                duration_ms=25.0,
            ),
        )
        keys = _seed_v1_records(conn, source_id) if seed_records else []
        return bb.bundle_id, healthy_bid, keys

    return await db.run(_seed)


async def test_repairer_attempt1_prefers_patch_blocks_passes_shadow_and_commits_health_probation_without_resetting_counter(  # noqa: E501
    tmp_path: Path,
) -> None:
    """C3/C7/D2/D6/p2: Attempt 1 enforces block-patch first, improvement gate & health probation."""
    db = Database(tmp_path / "repair_ok.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    sandbox = _CodeExecSandboxRunner(store)
    locks = SourceLockRegistry()
    spy = _SpyEventPublisher()

    try:
        broken_id, healthy_id, active_keys = await _setup_source(
            db,
            store,
            broken_html=render_fixture_html("v3_redesign"),
            healthy_html=render_fixture_html("v1"),
            min_records=3,
        )

        # Turn 1 tries replace_extractor_code on Attempt 1 (rejected before patch_blocks fails).
        # Turn 2 proposes a no-op partial patch returning 3 records when broken_extracted_count=3
        # (rejected by p2 improvement gate).
        # Turn 3 proposes the real patch_extractor_blocks -> passes shadow -> commits v2.
        noop_partial_code = _V3_SELECTOR_SNIPPET.replace(
            'soup.select("tr.grant-row")',
            'soup.select("tr.grant-row")[:3]',
        )
        llm = _ScriptedRepairLLM(
            [
                RepairActionEnvelope(
                    action=RepairProposePatchAction(
                        patch=SourceSpecPatch(
                            summary="Premature full replace",
                            operations=[ReplaceExtractorCodeOp(code=_V3_REDESIGN_CODE)],
                        )
                    )
                ),
                RepairActionEnvelope(
                    action=RepairProposePatchAction(
                        patch=SourceSpecPatch(
                            summary="Partial no-op patch returning only 3 records",
                            operations=[
                                PatchExtractorBlocksOp(
                                    blocks=[
                                        SearchReplaceBlock(
                                            search=_V1_SELECTOR_SNIPPET,
                                            replace=noop_partial_code,
                                        )
                                    ]
                                )
                            ],
                        )
                    )
                ),
                _make_patch_v1_to_redesign(),
            ]
        )

        service = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=llm,
            lock_registry=locks,
            event_publisher=spy,
            now_fn=lambda: _TS1,
        )
        enqueued = service.enqueue_repair(
            source_id="src-1",
            from_spec_version=1,
            broken_bundle_id=broken_id,
            trigger_reason="empty_drift",
            broken_extracted_count=3,
            broken_error_detail="Partial extraction drift",
            last_healthy_bundle_id=healthy_id,
        )
        assert enqueued is True
        await service.wait_idle()

        # Verify D2: prior active record keys NEVER appeared in system prompt or feedback.
        assert llm.call_count == 3
        first_system = llm.recorded_messages[0][0]["content"]
        for key in active_keys:
            assert key not in first_system
        turn2_feedback = llm.recorded_messages[1][-1]["content"]
        assert "patch_extractor_blocks" in turn2_feedback
        turn3_feedback = llm.recorded_messages[2][-1]["content"]
        assert "improve" in turn3_feedback.lower() or "6" in turn3_feedback

        def _inspect(conn: sqlite3.Connection) -> tuple[SourceRow, SourceSpec, RepairAttemptRow]:
            src = SourceRepository.get(conn, "src-1")
            assert src is not None
            spec_v2 = SourceSpecRepository.get(conn, "src-1", 2)
            assert spec_v2 is not None
            att = RepairAttemptRepository.latest_for_source(conn, "src-1")
            assert att is not None
            return src, spec_v2, att

        src_after, spec_v2, attempt = await db.run(_inspect)
        assert src_after.active_spec_version == 2
        assert src_after.graduation_state == "probation"
        assert src_after.probation_verified_runs == 0
        assert src_after.health_state == "probation"
        assert src_after.is_stale is True
        assert src_after.repair_attempts_for_incident == 1

        assert spec_v2.author == "repair"
        assert spec_v2.version == 2
        assert attempt.status == "succeeded"
        assert attempt.attempt_number == 1
        assert attempt.to_spec_version == 2
        assert attempt.shadow_record_count == 6
        assert attempt.shadow_overlap_score == pytest.approx(1.0)
        assert attempt.shadow_fill_rate == pytest.approx(1.0)
        assert attempt.model == "meta/test-repair:free"
        assert attempt.llm_calls == 3
        assert attempt.total_tokens == 1350
        assert store.ephemeral_pinned_bundle_ids() == frozenset()
        assert len(spy.events) >= 2
    finally:
        await db.close()


async def test_repairer_attempt1_shadow_reject_escalates_to_attempt2_replace_code_and_exhausts_to_needs_attention(  # noqa: E501
    tmp_path: Path,
) -> None:
    """C3/D3/p2: low overlap rejects Attempt 1, Attempt 2 unlocks replace_code, exhausts safely."""
    db = Database(tmp_path / "repair_exhaust.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    sandbox = _CodeExecSandboxRunner(store)
    locks = SourceLockRegistry()

    try:
        broken_id, healthy_id, _ = await _setup_source(
            db,
            store,
            broken_html=render_fixture_html("v3_redesign"),
            healthy_html=render_fixture_html("v1"),
            min_records=3,
        )

        bad_overlap_code = _V3_REDESIGN_CODE.replace(
            '"id": str(code),', '"id": "WRONG-" + str(code),'
        )
        bad_search = (
            f"{_V1_SELECTOR_SNIPPET}\n"
            "        if not (code and link and deadline and stipend):\n"
            "            continue\n"
            "        rows.append({\n"
            '            "id": str(code),'
        )
        bad_replace = (
            f"{_V3_SELECTOR_SNIPPET}\n"
            "        if not (code and link and deadline and stipend):\n"
            "            continue\n"
            "        rows.append({\n"
            '            "id": "WRONG-" + str(code),'
        )

        llm = _ScriptedRepairLLM(
            [
                RepairActionEnvelope(
                    action=RepairProposePatchAction(
                        patch=SourceSpecPatch(
                            summary="Bad key transform on Attempt 1",
                            operations=[
                                PatchExtractorBlocksOp(
                                    blocks=[
                                        SearchReplaceBlock(search=bad_search, replace=bad_replace)
                                    ]
                                )
                            ],
                        )
                    )
                ),
                # The page still shows the stored records, so the first give-up is contested.
                RepairActionEnvelope(action=RepairGiveUpAction(reason="Cannot match keys")),
                RepairActionEnvelope(action=RepairGiveUpAction(reason="Cannot match keys")),
                RepairActionEnvelope(
                    action=RepairProposePatchAction(
                        patch=SourceSpecPatch(
                            summary="Attempt 2 full replace still wrong keys",
                            operations=[ReplaceExtractorCodeOp(code=bad_overlap_code)],
                        )
                    )
                ),
                RepairActionEnvelope(action=RepairGiveUpAction(reason="Still mismatched")),
                RepairActionEnvelope(action=RepairGiveUpAction(reason="Still mismatched")),
            ]
        )

        service = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=llm,
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )
        service.enqueue_repair(
            source_id="src-1",
            from_spec_version=1,
            broken_bundle_id=broken_id,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_id,
        )
        await service.wait_idle()

        def _inspect(
            conn: sqlite3.Connection,
        ) -> tuple[SourceRow, list[RepairAttemptRow], int, int]:
            src = SourceRepository.get(conn, "src-1")
            assert src is not None
            attempts = RepairAttemptRepository.list_for_source(conn, "src-1", limit=10)
            page = ChangeEventRepository.list_paginated(conn, "src-1", limit=20)
            incidents = [ev for ev in page.items if ev.kind == "incident"]
            active_recs = RecordRepository.count_by_source(conn, "src-1", status="active")
            return src, attempts, len(incidents), active_recs

        src_after, attempts, incident_count, active_recs = await db.run(_inspect)
        assert src_after.health_state == "needs_attention"
        assert src_after.active_spec_version == 1
        assert src_after.repair_attempts_for_incident == MAX_REPAIR_ATTEMPTS_PER_INCIDENT
        assert len(attempts) == 2
        by_num = {a.attempt_number: a for a in attempts}
        assert by_num[1].status == "rejected_shadow"
        assert by_num[1].shadow_overlap_score == pytest.approx(0.0)
        assert by_num[2].status == "exhausted"
        assert incident_count == 1
        assert active_recs == 6
        assert "patch_extractor_blocks" not in llm.recorded_messages[4][-1]["content"]
    finally:
        await db.close()


async def test_repairer_d3_compatibility_uses_last_healthy_snapshot_when_compatible_and_falls_back_to_broken_bundle_when_incompatible(  # noqa: E501
    tmp_path: Path,
) -> None:
    """D3 + p3: compatible last_healthy_snapshot is used for overlap (incl. manual trigger)."""
    db = Database(tmp_path / "repair_d3.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    sandbox = _CodeExecSandboxRunner(store)
    locks = SourceLockRegistry()

    try:
        # Broken snapshot has DIFFERENT keys (bulk_rotation), while last_healthy has v1 keys.
        # Compatible dual extractor yields 6/6=1.0 on last_healthy (PASS) under manual trigger.
        broken_id, healthy_id, _ = await _setup_source(
            db,
            store,
            broken_html=render_fixture_html("bulk_rotation"),
            healthy_html=render_fixture_html("v1"),
            min_records=3,
        )

        # Fail patch_blocks once to unlock replace_extractor_code on Attempt 1, then apply dual.
        llm = _ScriptedRepairLLM(
            [
                RepairActionEnvelope(
                    action=RepairProposePatchAction(
                        patch=SourceSpecPatch(
                            summary="Non-matching block to unlock replace",
                            operations=[
                                PatchExtractorBlocksOp(
                                    blocks=[
                                        SearchReplaceBlock(
                                            search="NONEXISTENT_SNIPPET", replace="x"
                                        )
                                    ]
                                )
                            ],
                        )
                    )
                ),
                RepairActionEnvelope(
                    action=RepairProposePatchAction(
                        patch=SourceSpecPatch(
                            summary="Dual-selector compatible extractor",
                            operations=[ReplaceExtractorCodeOp(code=_COMPATIBLE_DUAL_CODE)],
                        )
                    )
                ),
            ]
        )

        service = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=llm,
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )
        service.enqueue_repair(
            source_id="src-1",
            from_spec_version=1,
            broken_bundle_id=broken_id,
            trigger_reason="manual",
            last_healthy_bundle_id=healthy_id,
        )
        await service.wait_idle()

        att = await db.run(lambda c: RepairAttemptRepository.latest_for_source(c, "src-1"))
        assert att is not None
        assert att.status == "succeeded"
        assert att.shadow_overlap_score == pytest.approx(1.0)

        # Incompatible last_healthy (v1) + broken (v3_redesign): falls back to broken_bundle.
        broken_2, healthy_2, _ = await _setup_source(
            db,
            store,
            source_id="src-2",
            broken_html=render_fixture_html("v3_redesign"),
            healthy_html=render_fixture_html("v1"),
            min_records=3,
        )
        llm2 = _ScriptedRepairLLM([_make_patch_v1_to_redesign()])
        service2 = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=llm2,
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )
        service2.enqueue_repair(
            source_id="src-2",
            from_spec_version=1,
            broken_bundle_id=broken_2,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_2,
        )
        await service2.wait_idle()
        att2 = await db.run(lambda c: RepairAttemptRepository.latest_for_source(c, "src-2"))
        assert att2 is not None
        assert att2.status == "succeeded"
        assert att2.shadow_overlap_score == pytest.approx(1.0)
    finally:
        await db.close()


async def test_repairer_c5_race_guards_deleted_source_and_concurrent_spec_version_change_abort_commit_cleanly(  # noqa: E501
    tmp_path: Path,
) -> None:
    """C5(c): deleting source or advancing active_spec_version mid-repair aborts commit cleanly."""
    db = Database(tmp_path / "repair_races.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    sandbox = _CodeExecSandboxRunner(store)
    locks = SourceLockRegistry()

    try:
        broken_a, healthy_a, _ = await _setup_source(db, store, source_id="src-del")

        async def _delete_mid_flight(_call_no: int) -> None:
            await db.run(lambda conn: SourceRepository.delete(conn, "src-del"))

        llm_del = _ScriptedRepairLLM([_make_patch_v1_to_redesign()], on_call=_delete_mid_flight)
        svc_del = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=llm_del,
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )
        svc_del.enqueue_repair(
            source_id="src-del",
            from_spec_version=1,
            broken_bundle_id=broken_a,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_a,
        )
        await svc_del.wait_idle()
        assert await db.run(lambda c: SourceRepository.get(c, "src-del")) is None

        broken_b, healthy_b, _ = await _setup_source(db, store, source_id="src-spec-race")

        async def _bump_spec_mid_flight(_call_no: int) -> None:
            def _bump(conn: sqlite3.Connection) -> None:
                SourceSpecRepository.insert(
                    conn, "src-spec-race", _make_spec(version=2), created_at=_TS1
                )
                src = SourceRepository.get(conn, "src-spec-race")
                assert src is not None
                SourceRepository.update(
                    conn,
                    src.model_copy(
                        update={
                            "active_spec_version": 2,
                            "health_state": "healthy",
                            "updated_at": _TS1,
                        }
                    ),
                )

            await db.run(_bump)

        llm_race = _ScriptedRepairLLM([_make_patch_v1_to_redesign()], on_call=_bump_spec_mid_flight)
        svc_race = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=llm_race,
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )
        svc_race.enqueue_repair(
            source_id="src-spec-race",
            from_spec_version=1,
            broken_bundle_id=broken_b,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_b,
        )
        await svc_race.wait_idle()

        src_b = await db.run(lambda c: SourceRepository.get(c, "src-spec-race"))
        assert src_b is not None
        assert src_b.active_spec_version == 2
        assert src_b.health_state == "healthy"
        att_b = await db.run(
            lambda c: RepairAttemptRepository.latest_for_source(c, "src-spec-race")
        )
        assert att_b is not None
        assert att_b.status == "failed"
    finally:
        await db.close()


async def test_repairer_global_semaphore_serializes_concurrent_repairs_and_pins_snapshots_until_finally(  # noqa: E501
    tmp_path: Path,
) -> None:
    """D3 + D4: Semaphore(1) serializes two repairs and keeps broken bundles pinned until done."""
    db = Database(tmp_path / "repair_sem.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    sandbox = _CodeExecSandboxRunner(store)
    locks = SourceLockRegistry()

    try:
        broken_1, healthy_1, _ = await _setup_source(db, store, source_id="src-a")
        broken_2, healthy_2, _ = await _setup_source(db, store, source_id="src-b")

        in_flight = 0
        peak_in_flight = 0
        seen_pins_during_run: list[frozenset[str]] = []

        async def _track_concurrency(_call_no: int) -> None:
            nonlocal in_flight, peak_in_flight
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            seen_pins_during_run.append(store.ephemeral_pinned_bundle_ids())
            await asyncio.sleep(0.05)
            in_flight -= 1

        llm = _ScriptedRepairLLM(
            [_make_patch_v1_to_redesign(), _make_patch_v1_to_redesign()],
            on_call=_track_concurrency,
        )
        service = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=llm,
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )

        assert service.enqueue_repair(
            source_id="src-a",
            from_spec_version=1,
            broken_bundle_id=broken_1,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_1,
        )
        assert service.enqueue_repair(
            source_id="src-b",
            from_spec_version=1,
            broken_bundle_id=broken_2,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_2,
        )
        assert {broken_1, broken_2}.issubset(store.ephemeral_pinned_bundle_ids())

        await service.wait_idle()
        assert peak_in_flight == 1
        assert len(seen_pins_during_run) == 2
        assert store.ephemeral_pinned_bundle_ids() == frozenset()
    finally:
        await db.close()


async def test_repairer_startup_sweep_fails_orphaned_running_and_resets_stuck_confirmed_drift_repairing_to_needs_attention(  # noqa: E501
    tmp_path: Path,
) -> None:
    """m1: startup sweep runs with 0 LLM calls (ForbiddenLLM-safe) and cleans orphaned rows."""
    db = Database(tmp_path / "repair_sweep.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    sandbox = _CodeExecSandboxRunner(store)
    locks = SourceLockRegistry()

    try:
        await _setup_source(db, store, source_id="src-run", health_state="repairing")
        await _setup_source(db, store, source_id="src-drift", health_state="confirmed_drift")
        await db.run(
            lambda conn: RepairAttemptRepository.insert(
                conn,
                RepairAttemptRow(
                    attempt_id="att-orphan",
                    source_id="src-run",
                    from_spec_version=1,
                    trigger_reason="extract_error",
                    attempt_number=1,
                    status="running",
                    started_at=_TS0,
                ),
            )
        )

        service = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=ForbiddenLLM(),
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )
        failed_count, reset_count = await service.sweep_orphaned_repairs_on_startup()
        assert failed_count == 1
        assert reset_count == 2

        att = await db.run(lambda c: RepairAttemptRepository.get(c, "att-orphan"))
        assert att is not None and att.status == "failed"
        assert att.detail == "interrupted_by_shutdown"
        src_run = await db.run(lambda c: SourceRepository.get(c, "src-run"))
        src_drift = await db.run(lambda c: SourceRepository.get(c, "src-drift"))
        assert src_run is not None and src_run.health_state == "needs_attention"
        assert src_drift is not None and src_drift.health_state == "needs_attention"
    finally:
        await db.close()


async def test_repairer_close_cancels_active_repair_marks_interrupted_and_propagates_assertion_error(  # noqa: E501
    tmp_path: Path,
) -> None:
    """C8 + n7: close() cancels in-flight repair, marks failed, and propagates AssertionError."""
    db = Database(tmp_path / "repair_close.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    sandbox = _CodeExecSandboxRunner(store)
    locks = SourceLockRegistry()

    try:
        broken_1, healthy_1, _ = await _setup_source(db, store, source_id="src-cancel")
        entered_llm = asyncio.Event()

        async def _block_forever(_call_no: int) -> None:
            entered_llm.set()
            await asyncio.sleep(30.0)

        llm_slow = _ScriptedRepairLLM([_make_patch_v1_to_redesign()], on_call=_block_forever)
        svc_cancel = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=llm_slow,
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )
        svc_cancel.enqueue_repair(
            source_id="src-cancel",
            from_spec_version=1,
            broken_bundle_id=broken_1,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_1,
        )
        await asyncio.wait_for(entered_llm.wait(), timeout=2.0)
        await svc_cancel.close(timeout_s=2.0)

        att = await db.run(lambda c: RepairAttemptRepository.latest_for_source(c, "src-cancel"))
        assert att is not None and att.status == "failed"
        assert att.detail == "interrupted_by_shutdown"
        src = await db.run(lambda c: SourceRepository.get(c, "src-cancel"))
        assert src is not None and src.health_state == "needs_attention"
        assert store.ephemeral_pinned_bundle_ids() == frozenset()

        broken_2, healthy_2, _ = await _setup_source(db, store, source_id="src-forbid")
        svc_forbid = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=ForbiddenLLM(),
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )
        svc_forbid.enqueue_repair(
            source_id="src-forbid",
            from_spec_version=1,
            broken_bundle_id=broken_2,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_2,
        )
        for _ in range(50):
            if not svc_forbid.is_source_queued_or_repairing("src-forbid"):
                break
            await asyncio.sleep(0.01)
        with pytest.raises(AssertionError, match="forbidden"):
            await svc_forbid.close(timeout_s=2.0)
    finally:
        await db.close()


async def test_repairer_respects_daily_cap_and_sanitizes_secret_and_paths_in_detail(
    tmp_path: Path,
) -> None:
    """C3/C4 daily cap + p6 single-line secret/path-free detail + sandbox_unavailable fast fail."""
    db = Database(tmp_path / "repair_cap.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    locks = SourceLockRegistry()
    secret = "sk-or-v1-supersecret-repair-token-999"

    try:
        broken_1, healthy_1, _ = await _setup_source(db, store, source_id="src-sand")
        unavail_sandbox = _CodeExecSandboxRunner(store, unavailable=True)
        llm = _ScriptedRepairLLM([_make_patch_v1_to_redesign()])
        svc = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=unavail_sandbox,
            llm=llm,
            lock_registry=locks,
            secrets=(secret,),
            now_fn=lambda: _TS1,
        )
        svc.enqueue_repair(
            source_id="src-sand",
            from_spec_version=1,
            broken_bundle_id=broken_1,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_1,
        )
        await svc.wait_idle()
        att = await db.run(lambda c: RepairAttemptRepository.latest_for_source(c, "src-sand"))
        assert att is not None
        assert att.status == "failed"
        assert att.detail is not None
        assert "sandbox_unavailable" in att.detail
        assert "\n" not in att.detail
        assert secret not in att.detail

        broken_cap, healthy_cap, _ = await _setup_source(db, store, source_id="src-cap")

        def _seed_4_today(conn: sqlite3.Connection) -> None:
            for idx in range(MAX_DAILY_REPAIR_ATTEMPTS):
                RepairAttemptRepository.insert(
                    conn,
                    RepairAttemptRow(
                        attempt_id=f"att-day-{idx}",
                        source_id="src-cap",
                        from_spec_version=1,
                        trigger_reason="extract_error",
                        attempt_number=(idx % 2) + 1,
                        status="failed",
                        started_at=_TS0 + timedelta(minutes=idx),
                        finished_at=_TS0 + timedelta(minutes=idx, seconds=10),
                    ),
                )

        await db.run(_seed_4_today)
        svc_cap = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=_CodeExecSandboxRunner(store),
            llm=ForbiddenLLM(),
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )
        svc_cap.enqueue_repair(
            source_id="src-cap",
            from_spec_version=1,
            broken_bundle_id=broken_cap,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_cap,
        )
        await svc_cap.wait_idle()
        src_cap = await db.run(lambda c: SourceRepository.get(c, "src-cap"))
        assert src_cap is not None and src_cap.health_state == "needs_attention"
    finally:
        await db.close()


async def test_repair_prompt_flat_nested_envelope_pre_network_calls_and_crash_recovery(
    tmp_path: Path,
) -> None:
    """Live eval regression: JSON prompt shapes, flat/nested envelope, 0-call skips, recovery."""
    from pydantic import ValidationError

    from faren.agent.repairer import _build_repair_system_prompt, _count_network_attempts

    # 1. System prompt explicitly documents all JSON action shapes and EVERY JSON example
    # line must parse verbatim into RepairActionEnvelope without validation errors.
    p1 = _build_repair_system_prompt(1)
    p2 = _build_repair_system_prompt(2)
    for prompt in (p1, p2):
        json_lines = [line.strip() for line in prompt.splitlines() if line.strip().startswith("{")]
        assert len(json_lines) == 5
        parsed_examples = [RepairActionEnvelope.model_validate_json(line) for line in json_lines]
        assert [ex.action.action for ex in parsed_examples] == [
            "inspect",
            "propose_patch",
            "propose_patch",
            "propose_patch",
            "give_up",
        ]
        assert isinstance(parsed_examples[1].action, RepairProposePatchAction)
        assert isinstance(parsed_examples[1].action.patch.operations[0], PatchExtractorBlocksOp)
        assert isinstance(parsed_examples[2].action, RepairProposePatchAction)
        assert isinstance(parsed_examples[2].action.patch.operations[0], ReplaceExtractorCodeOp)
        assert isinstance(parsed_examples[3].action, RepairProposePatchAction)
        assert parsed_examples[3].action.patch.operations[0].op == "update_fetch_plan"
        assert "reader.read_text(doc)" in prompt

    # 2. RepairActionEnvelope accepts both flat and nested JSON while enforcing extra="forbid".
    flat_patch = {
        "action": "propose_patch",
        "patch": {
            "summary": "Fix table selectors",
            "operations": [
                {
                    "op": "patch_extractor_blocks",
                    "blocks": [{"search": "old", "replace": "new"}],
                }
            ],
        },
    }
    parsed_flat = RepairActionEnvelope.model_validate(flat_patch)
    assert isinstance(parsed_flat.action, RepairProposePatchAction)
    parsed_nested = RepairActionEnvelope.model_validate({"action": flat_patch})
    assert parsed_nested == parsed_flat

    with pytest.raises(ValidationError):
        RepairActionEnvelope.model_validate({"action": "give_up", "reason": "x", "extra_key": 1})
    with pytest.raises(ValidationError):
        RepairActionEnvelope.model_validate(
            {"action": {"action": "give_up", "reason": "x"}, "extra_key": 1}
        )

    # 3. Pre-network circuit_open / rate_limited_local attempts do NOT count as llm_calls.
    attempts = [
        AttemptRecord(
            role="repairer",
            budget_key="source:s1",
            target_name="t1",
            provider="fake",
            model="m1",
            attempt_number=1,
            status="circuit_open",
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
        ),
        AttemptRecord(
            role="repairer",
            budget_key="source:s1",
            target_name="t2",
            provider="fake",
            model="m2",
            attempt_number=2,
            status="rate_limited_local",
            latency_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
        ),
        AttemptRecord(
            role="repairer",
            budget_key="source:s1",
            target_name="t3",
            provider="fake",
            model="m3",
            attempt_number=3,
            status="ok",
            latency_ms=10.0,
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
        ),
    ]
    assert _count_network_attempts(attempts) == 1

    # 4. Unexpected non-AssertionError exception inside LLM never leaves source wedged in repairing.
    db = Database(tmp_path / "unexpected_err.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snap")
        locks = SourceLockRegistry()
        broken_id, healthy_id, _ = await _setup_source(db, store, source_id="src-crash")

        class _CrashingLLM:
            async def complete_structured(self, **_kwargs: Any) -> Any:
                raise RuntimeError("unexpected non-router crash")

        svc = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=_CodeExecSandboxRunner(store),
            llm=_CrashingLLM(),
            lock_registry=locks,
            now_fn=lambda: _TS1,
        )
        svc.enqueue_repair(
            source_id="src-crash",
            from_spec_version=1,
            broken_bundle_id=broken_id,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_id,
        )
        await svc.wait_idle()
        src = await db.run(lambda c: SourceRepository.get(c, "src-crash"))
        att = await db.run(lambda c: RepairAttemptRepository.latest_for_source(c, "src-crash"))
        assert src is not None and src.health_state == "needs_attention"
        assert att is not None and att.status == "failed"
        assert att.detail is not None and "unexpected_repair_error" in att.detail
    finally:
        await db.close()


async def test_repairer_queued_second_source_gets_fresh_deadline_and_all_failure_paths_settle(
    tmp_path: Path,
) -> None:
    """I1 / F1 / W3 / m5 / m6: semaphore-after deadline, commit-error & cap-exhausted settling."""
    db = Database(tmp_path / "queue_deadline.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    sandbox = _CodeExecSandboxRunner(store)
    locks = SourceLockRegistry()
    spy = _SpyEventPublisher()

    try:
        # 1. Queue starvation regression (I1 / F1): two sources break simultaneously; while
        # src-a holds global Semaphore(1), virtual clock advances +250s (> 240s job_deadline_s).
        # src-b MUST start its own 240s job_deadline AFTER acquiring the semaphore and succeed!
        b_a, h_a, _ = await _setup_source(
            db,
            store,
            source_id="src-a",
            broken_html=render_fixture_html("v3_redesign"),
            healthy_html=render_fixture_html("v1"),
        )
        b_b, h_b, _ = await _setup_source(
            db,
            store,
            source_id="src-b",
            broken_html=render_fixture_html("v3_redesign"),
            healthy_html=render_fixture_html("v1"),
        )

        now_monotonic = [1000.0]

        async def _advance_on_call(call_num: int) -> None:
            # First repair occupies the semaphore for 250s (> 240s job_deadline_s).
            if call_num == 1:
                now_monotonic[0] += 250.0
            else:
                now_monotonic[0] += 5.0

        llm = _ScriptedRepairLLM(
            [_make_patch_v1_to_redesign(), _make_patch_v1_to_redesign()],
            on_call=_advance_on_call,
        )
        service = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=llm,
            lock_registry=locks,
            event_publisher=spy,
            now_fn=lambda: _TS1,
            clock=lambda: now_monotonic[0],
            job_deadline_s=240.0,
        )
        assert service.enqueue_repair(
            source_id="src-a",
            from_spec_version=1,
            broken_bundle_id=b_a,
            trigger_reason="empty_drift",
            last_healthy_bundle_id=h_a,
        )
        assert service.enqueue_repair(
            source_id="src-b",
            from_spec_version=1,
            broken_bundle_id=b_b,
            trigger_reason="empty_drift",
            last_healthy_bundle_id=h_b,
        )
        await service.wait_idle()

        assert llm.call_count == 2
        src_a = await db.run(lambda c: SourceRepository.get(c, "src-a"))
        src_b = await db.run(lambda c: SourceRepository.get(c, "src-b"))
        att_b = await db.run(lambda c: RepairAttemptRepository.latest_for_source(c, "src-b"))
        assert src_a is not None and src_a.health_state == "probation"
        assert src_b is not None and src_b.health_state == "probation"
        assert src_b.active_spec_version == 2
        assert att_b is not None and att_b.status == "succeeded"

        # 2. Commit DB exception never leaves source wedged in repairing or attempt in running (I1).
        b_c, h_c, _ = await _setup_source(
            db,
            store,
            source_id="src-commit-err",
            broken_html=render_fixture_html("v3_redesign"),
            healthy_html=render_fixture_html("v1"),
        )
        service_err = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=_ScriptedRepairLLM([_make_patch_v1_to_redesign()]),
            lock_registry=locks,
            event_publisher=spy,
            now_fn=lambda: _TS1,
            clock=lambda: now_monotonic[0],
        )

        async def _boom_commit(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("simulated sqlite commit error")

        service_err._commit_success = _boom_commit  # type: ignore[method-assign]
        assert service_err.enqueue_repair(
            source_id="src-commit-err",
            from_spec_version=1,
            broken_bundle_id=b_c,
            trigger_reason="key_drift",
            last_healthy_bundle_id=h_c,
        )
        await service_err.wait_idle()
        src_c = await db.run(lambda c: SourceRepository.get(c, "src-commit-err"))
        att_c = await db.run(
            lambda c: RepairAttemptRepository.latest_for_source(c, "src-commit-err")
        )
        events_c = await db.run(
            lambda c: ChangeEventRepository.list_paginated(c, "src-commit-err", limit=20).items
        )
        assert src_c is not None and src_c.health_state == "needs_attention"
        assert att_c is not None and att_c.status == "failed"
        assert any(
            ev.kind == "incident"
            and ev.after is not None
            and ev.after.get("reason") == "repair_exhausted"
            and ev.after.get("trigger_reason") == "key_drift"
            for ev in events_c
        )

        # 3. Pre-exhausted claim path records incident with trigger_reason + real previous_state
        #    and radar_id in health.changed SSE (Fable m5 + Opus W3).
        b_d, h_d, _ = await _setup_source(
            db,
            store,
            source_id="src-cap-claim",
            broken_html=render_fixture_html("v3_redesign"),
            healthy_html=render_fixture_html("v1"),
            repair_attempts_for_incident=2,
        )
        spy_d = _SpyEventPublisher()
        service_d = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=_ScriptedRepairLLM([]),
            lock_registry=locks,
            event_publisher=spy_d,
            now_fn=lambda: _TS1,
        )
        assert service_d.enqueue_repair(
            source_id="src-cap-claim",
            from_spec_version=1,
            broken_bundle_id=b_d,
            trigger_reason="key_drift",
            last_healthy_bundle_id=h_d,
        )
        await service_d.wait_idle()
        src_d = await db.run(lambda c: SourceRepository.get(c, "src-cap-claim"))
        events_d = await db.run(
            lambda c: ChangeEventRepository.list_paginated(c, "src-cap-claim", limit=20).items
        )
        assert src_d is not None and src_d.health_state == "needs_attention"
        assert any(
            ev.kind == "incident"
            and ev.after is not None
            and ev.after.get("reason") == "repair_budget_exhausted"
            and ev.after.get("trigger_reason") == "key_drift"
            for ev in events_d
        )
        health_ev_d = [ev for ev in spy_d.events if ev.type == "health.changed"]
        assert len(health_ev_d) == 1
        assert health_ev_d[0].payload.previous_state == "confirmed_drift"
        assert health_ev_d[0].payload.new_state == "needs_attention"

        # 4. _safe_publish re-raises AssertionError instead of swallowing it (Fable m6).
        class _AssertingPublisher:
            def publish(self, _event: Any) -> int:
                raise AssertionError("publish tripwire")

        service_pub = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=_ScriptedRepairLLM([]),
            lock_registry=locks,
            event_publisher=_AssertingPublisher(),
            now_fn=lambda: _TS1,
        )
        with pytest.raises(AssertionError, match="publish tripwire"):
            service_pub._safe_publish(health_ev_d[0])
    finally:
        await db.close()


def _two_field_schema() -> RecordSchema:
    return RecordSchema(
        fields=[
            FieldDef(name="title", type="str", required=True, track_changes=True),
            FieldDef(name="url", type="url", required=True, track_changes=False),
        ]
    )


def test_field_agreement_normalises_whitespace_case_and_trailing_slash() -> None:
    same = {"title": "c", "url": "https://x/c"}
    agreement, fields = compute_field_agreement(
        {"k1": {"title": " A  b ", "url": "https://x/a/"}, "k2": same},
        {"k1": {"title": "a b", "url": "https://x/a"}, "k2": dict(same)},
        _two_field_schema(),
    )
    assert agreement == pytest.approx(1.0)
    assert fields == ()


def test_field_agreement_flags_merged_title() -> None:
    healthy = {f"k{i}": {"title": "Software Eng Conf", "url": f"https://x/{i}"} for i in range(5)}
    candidate = {k: {**v, "title": "ICSE 2027 Software Eng Conf"} for k, v in healthy.items()}
    agreement, fields = compute_field_agreement(candidate, healthy, _two_field_schema())
    assert agreement == pytest.approx(0.5)
    assert fields == ("title",)


def test_field_agreement_needs_two_shared_keys() -> None:
    row = {"title": "a", "url": "https://x/a"}
    assert compute_field_agreement({"k1": row}, {"k1": row}, _two_field_schema()) == (None, ())


def test_merged_text_fields_ignores_ordinary_value_changes() -> None:
    healthy = {
        f"k{i}": {"title": f"Systems Conference {i}", "url": f"https://x/{i}"} for i in range(4)
    }
    changed = {k: {**v, "title": f"Renamed event {k}"} for k, v in healthy.items()}
    merged = {k: {**v, "title": f"ACR{k} {v['title']}"} for k, v in healthy.items()}
    one_longer = {**healthy, "k0": {**healthy["k0"], "title": "Systems Conference 0 (extended)"}}
    schema = _two_field_schema()
    assert find_merged_text_fields(changed, healthy, schema) == ()
    assert find_merged_text_fields(one_longer, healthy, schema) == ()
    assert find_merged_text_fields(merged, healthy, schema) == ("title",)


async def _shadow_eval(
    tmp_path: Path,
    *,
    code: str,
    broken_html: str,
    has_healthy_snapshot: bool = True,
) -> tuple[ShadowRunEvaluation, dict[str, dict[str, Any]]]:
    db = Database(tmp_path / "field_gate.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    sandbox = _CodeExecSandboxRunner(store)
    try:

        def _save(conn: sqlite3.Connection) -> tuple[SnapshotBundle, SnapshotBundle]:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src-1",
                    name="S",
                    seed_url=_SEED_URL,
                    created_at=_TS0,
                    updated_at=_TS0,
                ),
            )
            return (
                _save_html_snapshot(
                    store,
                    conn,
                    source_id="src-1",
                    bundle_id="b-ref",
                    html=render_fixture_html("v1"),
                ),
                _save_html_snapshot(
                    store, conn, source_id="src-1", bundle_id="b-new", html=broken_html
                ),
            )

        reference, broken = await db.run(_save)
        stored = await sandbox.run(
            SandboxRequest(
                run_id="ref", extractor=ExtractorCode(source=_V1_CODE), snapshot=reference
            )
        )
        records = {str(r["id"]): dict(r) for r in stored.records}
        agent = RepairerAgent(
            llm=ForbiddenLLM(),
            sandbox_runner=sandbox,
            snapshot_store=store,
        )
        result = await agent._evaluate_candidate_shadow(
            source_id="src-1",
            attempt_prefix="a1",
            turn_no=1,
            candidate_spec=_make_spec(code=code),
            trigger_reason="manual",
            broken_bundle=broken,
            broken_extracted_count=0,
            last_healthy_bundle=reference if has_healthy_snapshot else None,
            healthy_active_keys=frozenset(records),
            healthy_active_records=records,
        )
        return result, records
    finally:
        await db.close()


_TITLE_LINE = '"title": link.get_text(strip=True),'
_MERGED_TITLE_LINE = '"title": str(code) + " " + link.get_text(strip=True),'


async def test_shadow_rejects_patch_with_low_field_agreement(tmp_path: Path) -> None:
    result, records = await _shadow_eval(
        tmp_path,
        code=_COMPATIBLE_DUAL_CODE.replace(_TITLE_LINE, _MERGED_TITLE_LINE),
        broken_html=render_fixture_html("v3_redesign"),
    )
    assert result.passed is False
    assert result.detail.startswith("shadow_low_field_agreement")
    assert result.shadow_field_agreement == pytest.approx(0.8)
    assert "title" in result.feedback
    assert all(str(rec["title"]) not in result.feedback for rec in records.values())


async def test_shadow_rejects_merged_title_when_patch_only_reads_the_new_layout(
    tmp_path: Path,
) -> None:
    result, records = await _shadow_eval(
        tmp_path,
        code=_V3_REDESIGN_CODE.replace(_TITLE_LINE, _MERGED_TITLE_LINE),
        broken_html=render_fixture_html("v3_redesign"),
    )
    assert result.passed is False
    assert result.detail.startswith("shadow_merged_field_values")
    assert all(str(rec["title"]) not in result.feedback for rec in records.values())


async def test_shadow_accepts_correct_patches_with_field_gate(tmp_path: Path) -> None:
    for idx, code in enumerate((_COMPATIBLE_DUAL_CODE, _V3_REDESIGN_CODE)):
        result, _ = await _shadow_eval(
            tmp_path / str(idx),
            code=code,
            broken_html=render_fixture_html("v3_redesign"),
        )
        assert result.passed is True, result.detail


async def test_shadow_skips_field_gate_without_last_healthy_bundle(tmp_path: Path) -> None:
    result, _ = await _shadow_eval(
        tmp_path,
        code=_V3_REDESIGN_CODE,
        broken_html=render_fixture_html("v3_redesign"),
        has_healthy_snapshot=False,
    )
    assert result.passed is True
    assert result.shadow_field_agreement is None


def test_field_agreement_ignores_optional_values_the_old_page_no_longer_yields() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="title", type="str", required=True),
            FieldDef(name="date", type="date", required=False),
        ]
    )
    healthy = {f"k{i}": {"title": f"T{i}", "date": "2026-01-01"} for i in range(4)}
    no_dates = {k: {**v, "date": None} for k, v in healthy.items()}
    wrong_dates = {k: {**v, "date": "2020-01-01"} for k, v in healthy.items()}
    assert compute_field_agreement(no_dates, healthy, schema) == (1.0, ())
    assert compute_field_agreement(wrong_dates, healthy, schema) == (0.5, ("date",))


@pytest.mark.parametrize(
    ("old", "new"),
    [("AI", "Main"), ("AI", "AI & Data"), ("Ankara", "Ankara, Turkey"), ("Open calls", "Open")],
)
def test_short_labels_that_grow_are_not_merged_fields(old: str, new: str) -> None:
    healthy = {f"k{i}": {"title": old, "url": f"https://x/{i}"} for i in range(4)}
    candidate = {k: {**v, "title": new} for k, v in healthy.items()}
    assert find_merged_text_fields(candidate, healthy, _two_field_schema()) == ()


def test_field_filled_from_another_field_is_flagged() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="acronym", type="str", required=True),
            FieldDef(name="title", type="str", required=True),
        ]
    )
    healthy = {f"C{i}": {"acronym": f"C{i}", "title": f"Conference number {i}"} for i in range(4)}
    swapped = {k: {**v, "title": v["acronym"]} for k, v in healthy.items()}
    same = {k: {"acronym": k, "title": k} for k in healthy}
    assert find_merged_text_fields(swapped, healthy, schema) == ("title",)
    assert find_merged_text_fields(same, same, schema) == ()


async def test_shadow_checks_the_new_page_even_when_the_old_page_replay_agrees(
    tmp_path: Path,
) -> None:
    # Correct on the old layout, but the title is glued to the code on the redesigned page.
    code = _COMPATIBLE_DUAL_CODE.replace(
        _TITLE_LINE,
        '"title": link.get_text(strip=True) if card.name == "article" '
        'else str(code) + " " + link.get_text(strip=True),',
    )
    result, _ = await _shadow_eval(
        tmp_path, code=code, broken_html=render_fixture_html("v3_redesign")
    )
    assert result.passed is False
    assert result.detail.startswith("shadow_merged_field_values")


_REPLACED_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="code", type="str", required=True, track_changes=False),
        FieldDef(name="title", type="str", required=True, track_changes=True),
        FieldDef(name="deadline", type="date", required=True, track_changes=True),
        FieldDef(name="amount", type="int", required=True, track_changes=True),
        FieldDef(name="unit", type="str", required=True, track_changes=True),
    ]
)


def _calls(**overrides: Any) -> dict[str, dict[str, Any]]:
    rows = {}
    for i in range(1, 5):
        row = {
            "code": f"C-{i}",
            "title": f"Research support programme number {i}",
            "deadline": f"2027-01-0{i}",
            "amount": 1000 * i,
            "unit": "TR",
        }
        row.update({name: make(i) for name, make in overrides.items()})
        rows[f"C-{i}"] = row
    return rows


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        # Reordered PDF columns: the title now holds the amount as printed.
        ({"title": lambda i: f"{i},000 TRY"}, ("title",)),
        ({}, ()),
        # Seen on a real site: the redesign shifted the dates of all records.
        ({"deadline": lambda i: f"2026-11-1{i}"}, ()),
        # Ordinary changes: some titles reworded, amounts raised, a label spelled out.
        ({"title": lambda i: f"Programme {i}: research support (extended)"}, ()),
        ({"title": lambda i: "Closed" if i == 1 else f"Research support programme number {i}"}, ()),
        ({"amount": lambda i: 5000 * i}, ()),
        ({"unit": lambda i: "Türkiye"}, ()),
        ({"deadline": lambda i: "2027-02-01" if i < 4 else "2027-01-04"}, ()),
    ],
)
def test_replaced_fields(overrides: dict[str, Any], expected: tuple[str, ...]) -> None:
    assert find_replaced_fields(_calls(**overrides), _calls(), _REPLACED_SCHEMA) == expected


def test_replaced_fields_need_three_shared_records() -> None:
    new = dict(list(_calls(title=lambda i: f"{i},000 TRY").items())[:2])
    assert find_replaced_fields(new, _calls(), _REPLACED_SCHEMA) == ()


async def test_shadow_rejects_a_title_filled_with_unrelated_text(tmp_path: Path) -> None:
    code = _V3_REDESIGN_CODE.replace(
        '"title": link.get_text(strip=True),',
        '"title": "EUR " + stipend.get_text(strip=True) + ".00",',
    )
    result, _ = await _shadow_eval(
        tmp_path, code=code, broken_html=render_fixture_html("v3_redesign")
    )
    assert result.passed is False
    assert result.detail == "shadow_replaced_field_values (fields=title)"
