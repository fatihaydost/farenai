"""Tests for M4a Slice 1 manual rebaseline (H4, D1, n1, n2) and key-scoped feedback cleanup."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import threading
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from faren.agent.analyst import select_actionable_events
from faren.api.app import create_app
from faren.api.dto import SourceRebaselineResponse
from faren.events import HealthChangedEvent, RunFinishedEvent, SSEEvent
from faren.fetch.http_fetcher import FetchedDocument, FetchError
from faren.fetch.snapshot_store import SnapshotStore
from faren.radar.models import GraduationState, HealthState
from faren.records.models import Expectations, FieldDef, Record, RecordSchema
from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxRequest,
    SandboxRunResult,
    SandboxStatus,
)
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sources.builtin_extractors import (
    build_fixture_announcements_spec,
    create_default_builtin_registry,
)
from faren.sources.models import FetchPlan, SnapshotBundle, SourceSpec
from faren.sources.orchestrator import (
    RebaselineConflictError,
    RebaselineFetchError,
    RebaselineResult,
    RebaselineSandboxUnavailableError,
    RebaselineValidationError,
    RunAlreadyInProgressError,
    SourceNotReadyError,
    SourceRunOrchestrator,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    AlertRepository,
    ChangeEventRepository,
    FeedbackRepository,
    FeedbackRow,
    RadarBriefRepository,
    RadarRepository,
    RadarRow,
    RecordRepository,
    RunRepository,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.forbidden_llm import ForbiddenLLM

_SEED_URL = "http://127.0.0.1:8765/announcements"
_T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
_JSON_WRITE_HEADERS: dict[str, str] = {
    "Origin": "http://localhost:5173",
    "Content-Type": "application/json",
}


class _AdvancingClock:
    """Deterministic monotonic UTC clock advancing by ``step_seconds`` per read."""

    def __init__(self, start: datetime = _T0, step_seconds: float = 10.0) -> None:
        self._current = start
        self._step = timedelta(seconds=step_seconds)

    def __call__(self) -> datetime:
        value = self._current
        self._current = self._current + self._step
        return value


def _render_cards_html(cards: Sequence[tuple[str, str, str, int, str | None]]) -> bytes:
    """Render deterministic fixture announcement cards."""
    parts = ["<html><body><section id='announcements-list'>"]
    for rec_id, title, deadline, stipend, views_text in cards:
        views_html = (
            f"<span class='announcement-views'>{views_text}</span>"
            if views_text is not None
            else ""
        )
        parts.append(
            f"<article class='announcement-card' data-id='{rec_id}'>"
            f"<h3 class='announcement-title'>"
            f"<a class='announcement-link' href='/announcements/{rec_id}'>{title}</a></h3>"
            f"<span class='announcement-deadline'>{deadline}</span>"
            f"<span class='announcement-stipend'>{stipend}</span>"
            f"{views_html}"
            f"</article>"
        )
    parts.append("</section></body></html>")
    return "".join(parts).encode("utf-8")


_BASELINE_CARDS: tuple[tuple[str, str, str, int, str | None], ...] = (
    ("SCH-2026-01", "Graduate Robotics Fellowship", "2026-10-15", 2200, "142 views"),
    ("SCH-2026-02", "Clean Energy Research Grant", "2026-10-30", 1500, "98 views"),
    ("SCH-2026-03", "Computational Biology Scholarship", "2026-11-05", 1750, "64 views"),
    ("SCH-2026-04", "Distributed Systems Doctoral Award", "2026-11-15", 2400, "117 views"),
    ("SCH-2026-05", "Applied Mathematics Stipend", "2026-11-20", 1600, "83 views"),
    ("SCH-2026-06", "Urban Sustainability Bursary", "2026-11-25", 1400, "51 views"),
)

# 5/6 keys renamed with identical non-key fields (triggers key_drift) while SCH-2026-06 survives.
_PARTIAL_DRIFT_CARDS: tuple[tuple[str, str, str, int, str | None], ...] = (
    ("LEGACY-01", "Graduate Robotics Fellowship", "2026-10-15", 2200, "145 views"),
    ("LEGACY-02", "Clean Energy Research Grant", "2026-10-30", 1500, "101 views"),
    ("LEGACY-03", "Computational Biology Scholarship", "2026-11-05", 1750, "67 views"),
    ("LEGACY-04", "Distributed Systems Doctoral Award", "2026-11-15", 2400, "120 views"),
    ("LEGACY-05", "Applied Mathematics Stipend", "2026-11-20", 1600, "88 views"),
    ("SCH-2026-06", "Urban Sustainability Bursary", "2026-11-25", 1450, "59 views"),
)


class _ControllableFetcher:
    """Fake Tier1 fetcher serving caller-controlled HTML bytes or FetchError."""

    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.error: BaseException | None = None
        self.calls: int = 0

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=self.payload,
                sha256=hashlib.sha256(self.payload).hexdigest(),
            )
        ]


class _BlockingFetcher:
    """Fake fetcher holding a request open until released, for active-lock conflict tests."""

    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.entered.set()
        await self.release.wait()
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=self._payload,
                sha256=hashlib.sha256(self._payload).hexdigest(),
            )
        ]


class _OverrideSandboxRunner:
    """SandboxRunner delegating to an inner runner unless an override result/error is armed."""

    def __init__(self, inner: BuiltinExtractorRunner) -> None:
        self._inner = inner
        self.override_result: SandboxRunResult | None = None
        self.override_error: BaseException | None = None

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        if self.override_error is not None:
            raise self.override_error
        if self.override_result is not None:
            return self.override_result
        return await self._inner.run(request)


@asynccontextmanager
async def _lifespan_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client,
    ):
        yield client


def _snapshot_tree(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


async def _seed_source(
    db: Database,
    *,
    source_id: str,
    spec: SourceSpec | None = None,
    graduation_state: GraduationState = "scripted",
    health_state: HealthState = "healthy",
    active_spec_version: int | None = 1,
    baseline_established: bool = False,
    consecutive_suspect_runs: int = 0,
    consecutive_fetch_errors: int = 0,
    radar_id: str | None = None,
    schedule_enabled: bool = False,
    schedule_interval_s: int = 1800,
    next_run_at: datetime | None = None,
    now: datetime = _T0,
) -> SourceSpec:
    resolved_spec = spec if spec is not None else build_fixture_announcements_spec(_SEED_URL)

    def _insert(conn: sqlite3.Connection) -> None:
        SourceRepository.insert(
            conn,
            SourceRow(
                source_id=source_id,
                name=f"Source {source_id}",
                seed_url=_SEED_URL,
                active_spec_version=active_spec_version,
                graduation_state=graduation_state,
                health_state=health_state,
                baseline_established=baseline_established,
                consecutive_suspect_runs=consecutive_suspect_runs,
                consecutive_fetch_errors=consecutive_fetch_errors,
                radar_id=radar_id,
                schedule_enabled=schedule_enabled,
                schedule_interval_s=schedule_interval_s,
                next_run_at=next_run_at,
                created_at=now,
                updated_at=now,
            ),
        )
        if active_spec_version is not None:
            SourceSpecRepository.insert(conn, source_id, resolved_spec, created_at=now)

    await db.run(_insert)
    return resolved_spec


async def test_feedback_repository_delete_for_source_keys_chunked_and_scoped(
    tmp_path: Path,
) -> None:
    """FeedbackRepository.delete_for_source_keys handles empty, dedup, >500 chunks, and scoping."""
    db = Database(tmp_path / "feedback_repo.db")
    await db.initialize()
    try:
        await _seed_source(db, source_id="src_a")
        await _seed_source(db, source_id="src_b")

        def _seed_feedback(conn: sqlite3.Connection) -> None:
            # 525 keys on src_a: keys 0..519 will be deleted (exceeds 500 chunk size),
            # keys 520..524 must survive.
            for idx in range(525):
                FeedbackRepository.upsert(
                    conn,
                    FeedbackRow(
                        feedback_id=f"fb_a_{idx:04d}",
                        source_id="src_a",
                        record_key=f"key-{idx:04d}",
                        vote="up" if idx % 2 == 0 else "down",
                        note=f"note-{idx}",
                        created_at=_T0,
                        updated_at=_T0,
                    ),
                )
            # Same key on another source must NEVER be touched.
            FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_b_0000",
                    source_id="src_b",
                    record_key="key-0000",
                    vote="up",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )

        await db.run(_seed_feedback)

        # Empty sequence returns 0 without executing any write SQL (verified under query_only=ON).
        def _check_empty_readonly(conn: sqlite3.Connection) -> int:
            conn.execute("PRAGMA query_only=ON;")
            try:
                return FeedbackRepository.delete_for_source_keys(conn, "src_a", [])
            finally:
                conn.execute("PRAGMA query_only=OFF;")

        assert await db.run(_check_empty_readonly) == 0

        # Bare string is rejected defensively.
        with pytest.raises(TypeError, match="record_keys"):
            await db.run(
                lambda conn: FeedbackRepository.delete_for_source_keys(conn, "src_a", "key-0000")
            )

        # Delete 520 keys with duplicates included -> chunked cleanly, returns exact 520.
        keys_to_delete = [f"key-{idx:04d}" for idx in range(520)] + ["key-0000", "key-0001"]
        deleted = await db.run(
            lambda conn: FeedbackRepository.delete_for_source_keys(conn, "src_a", keys_to_delete)
        )
        assert deleted == 520

        remaining_a = await db.run(lambda conn: FeedbackRepository.list_for_source(conn, "src_a"))
        assert sorted(row.record_key for row in remaining_a) == [
            f"key-{idx:04d}" for idx in range(520, 525)
        ]
        remaining_b = await db.run(lambda conn: FeedbackRepository.list_for_source(conn, "src_b"))
        assert [row.record_key for row in remaining_b] == ["key-0000"]
    finally:
        await db.close()


async def test_rebaseline_recovers_key_drift_with_zero_llm_archives_old_preserves_matching_first_seen_and_clears_feedback(  # noqa: E501
    tmp_path: Path,
) -> None:
    """key_drift -> POST /rebaseline under ForbiddenLLM: 0 LLM, atomic swap, key-scoped feedback."""
    db_path = tmp_path / "rebaseline_drift.db"
    snapshot_dir = tmp_path / "snapshots"
    clock = _AdvancingClock(_T0, step_seconds=15.0)
    fetcher = _ControllableFetcher(_render_cards_html(_BASELINE_CARDS))

    app = create_app(
        db_path=db_path,
        snapshot_dir=snapshot_dir,
        llm=ForbiddenLLM(),
        analyst_llm=ForbiddenLLM(),
    )

    async with _lifespan_client(app) as client:
        db: Database = app.state.db
        store: SnapshotStore = app.state.snapshot_store
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        app.state.orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=app.state.event_bus,
            llm=ForbiddenLLM(),
            analyst_service=app.state.analyst_service,
            clock=clock,
        )

        await _seed_source(db, source_id="src_drift")
        await _seed_source(db, source_id="src_other")

        # Run 1: establish baseline (6 active records SCH-2026-01..06, 0 LLM calls).
        run1_resp = await client.post(
            "/api/sources/src_drift/run",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert run1_resp.status_code == 200
        assert run1_resp.json()["status"] == "ok"
        assert run1_resp.json()["records_extracted"] == 6

        before_records = await db.run(
            lambda conn: {
                r.record_key: r for r in RecordRepository.list_all(conn, "src_drift", status="all")
            }
        )
        surviving_original_first_seen = before_records["SCH-2026-06"].first_seen
        archived_original_first_seen = before_records["SCH-2026-01"].first_seen
        archived_original_last_seen = before_records["SCH-2026-01"].last_seen
        source_after_baseline = await db.run(lambda conn: SourceRepository.get(conn, "src_drift"))
        assert source_after_baseline is not None
        baseline_bundle_id = source_after_baseline.last_healthy_bundle_id
        assert baseline_bundle_id is not None

        # Seed feedback on an archived key, a surviving key, and another source's matching key.
        def _seed_feedback(conn: sqlite3.Connection) -> None:
            FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_archived",
                    source_id="src_drift",
                    record_key="SCH-2026-01",
                    vote="down",
                    note="Old key feedback must be cleared",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
            FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_surviving",
                    source_id="src_drift",
                    record_key="SCH-2026-06",
                    vote="up",
                    note="Surviving key feedback must stay",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
            FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_other_source",
                    source_id="src_other",
                    record_key="SCH-2026-01",
                    vote="up",
                    note="Other source feedback untouched",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )

        await db.run(_seed_feedback)

        # Run 2: switch fetcher to partial key drift -> needs_attention (0 LLM calls).
        fetcher.payload = _render_cards_html(_PARTIAL_DRIFT_CARDS)
        run2_resp = await client.post(
            "/api/sources/src_drift/run",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert run2_resp.status_code == 200
        assert run2_resp.json()["status"] == "needs_attention"
        assert run2_resp.json()["health_state"] == "needs_attention"

        # Manual rebaseline with {"confirm": true} under ForbiddenLLM.
        rebaseline_resp = await client.post(
            "/api/sources/src_drift/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert rebaseline_resp.status_code == 200, rebaseline_resp.text
        parsed = SourceRebaselineResponse.model_validate(rebaseline_resp.json())
        assert parsed.archived_count == 5
        assert parsed.new_baseline_count == 6
        assert parsed.source.source_id == "src_drift"
        assert parsed.source.health_state == "healthy"
        assert parsed.source.is_stale is False
        assert parsed.source.consecutive_suspect_runs == 0
        assert parsed.source.baseline_established is True
        assert parsed.source.active_record_count == 6
        assert parsed.source.last_run_status == "ok"
        assert parsed.source.last_error_message is None
        assert parsed.source.latest_run_summary is None

        # Verify DB state thoroughly.
        def _inspect_db(conn: sqlite3.Connection) -> dict[str, Any]:
            src = SourceRepository.get(conn, "src_drift")
            recs = {
                r.record_key: r for r in RecordRepository.list_all(conn, "src_drift", status="all")
            }
            run_row = RunRepository.get(conn, parsed.run_id)
            run_events = ChangeEventRepository.list_for_run(conn, parsed.run_id)
            snaps = SnapshotRepository.list_for_source(conn, "src_drift")
            fb_drift = FeedbackRepository.list_for_source(conn, "src_drift")
            fb_other = FeedbackRepository.list_for_source(conn, "src_other")
            briefs, _ = RadarBriefRepository.list_page(conn, source_id="src_drift", limit=50)
            alerts, _ = AlertRepository.list_page(conn, source_id="src_drift", limit=50)
            return {
                "source": src,
                "records": recs,
                "run": run_row,
                "run_events": run_events,
                "snapshots": snaps,
                "fb_drift": fb_drift,
                "fb_other": fb_other,
                "briefs": briefs,
                "alerts": alerts,
            }

        state = await db.run(_inspect_db)
        src: SourceRow = state["source"]
        assert src.health_state == "healthy"
        assert src.consecutive_suspect_runs == 0
        assert src.consecutive_fetch_errors == 0
        assert src.baseline_established is True
        assert src.last_healthy_bundle_id is not None
        assert src.last_healthy_bundle_id != baseline_bundle_id

        # Snapshot row persisted and bundle files exist on disk (n2).
        snap_ids = {s.bundle_id for s in state["snapshots"]}
        assert src.last_healthy_bundle_id in snap_ids
        new_snap_row = next(
            s for s in state["snapshots"] if s.bundle_id == src.last_healthy_bundle_id
        )
        reader = store.open_reader(new_snap_row.bundle)
        assert reader.read_bytes(new_snap_row.bundle.documents[0]) == _render_cards_html(
            _PARTIAL_DRIFT_CARDS
        )

        # Zero briefs, zero LLM calls; the only alert is the one that announced the key drift.
        assert state["briefs"] == []
        assert [a.brief_id for a in state["alerts"]] == [None]
        assert "ilgilenmeniz gerekiyor" in state["alerts"][0].title
        run_row = state["run"]
        assert run_row is not None
        assert run_row.status == "ok"
        assert run_row.records_extracted == 6
        assert run_row.changes_detected == 0
        assert run_row.llm_calls == 0
        assert run_row.total_tokens == 0

        # Audit ChangeEvent is non-actionable (select_actionable_events ignores it).
        assert len(state["run_events"]) == 1
        audit_evt = state["run_events"][0]
        assert audit_evt.kind == "incident"
        assert audit_evt.record_key is None
        assert audit_evt.quarantined is False
        assert audit_evt.after == {
            "reason": "manual_rebaseline",
            "archived_count": 5,
            "new_baseline_count": 6,
        }
        assert select_actionable_events([audit_evt]) == []

        # Records: 5 old keys archived 'gone', 5 new keys active, 1 surviving key keeps first_seen.
        recs = state["records"]
        for i in range(1, 6):
            old_rec = recs[f"SCH-2026-0{i}"]
            assert old_rec.status == "gone"
            new_rec = recs[f"LEGACY-0{i}"]
            assert new_rec.status == "active"
            assert new_rec.first_seen == run_row.finished_at
            assert new_rec.last_seen == run_row.finished_at
        assert recs["SCH-2026-01"].first_seen == archived_original_first_seen
        assert recs["SCH-2026-01"].last_seen == archived_original_last_seen

        surviving_rec = recs["SCH-2026-06"]
        assert surviving_rec.status == "active"
        assert surviving_rec.first_seen == surviving_original_first_seen
        assert surviving_rec.last_seen == run_row.finished_at
        assert surviving_rec.data["stipend"] == 1450

        # Feedback: archived key deleted, surviving key & other source preserved (n1).
        assert [row.record_key for row in state["fb_drift"]] == ["SCH-2026-06"]
        assert state["fb_drift"][0].feedback_id == "fb_surviving"
        assert [row.record_key for row in state["fb_other"]] == ["SCH-2026-01"]


async def test_rebaseline_failure_leaves_existing_records_and_health_untouched(
    tmp_path: Path,
) -> None:
    """Fetch 502, sandbox 503, and validation/min_records/fill_rate 422 leave DB & disk untouched."""  # noqa: E501
    db_path = tmp_path / "rebaseline_failures.db"
    snapshot_dir = tmp_path / "snapshots"
    clock = _AdvancingClock(_T0, step_seconds=10.0)
    fetcher = _ControllableFetcher(_render_cards_html(_BASELINE_CARDS))

    app = create_app(
        db_path=db_path,
        snapshot_dir=snapshot_dir,
        llm=ForbiddenLLM(),
        analyst_llm=ForbiddenLLM(),
    )

    async with _lifespan_client(app) as client:
        db: Database = app.state.db
        store: SnapshotStore = app.state.snapshot_store
        inner_runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        sandbox = _OverrideSandboxRunner(inner_runner)
        app.state.orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            event_publisher=app.state.event_bus,
            llm=ForbiddenLLM(),
            analyst_service=app.state.analyst_service,
            clock=clock,
        )

        # Source 1: fixture source with min_records=2, min_fill_rate=0.8.
        spec = build_fixture_announcements_spec(_SEED_URL).model_copy(
            update={
                "expectations": Expectations(
                    min_records=2,
                    can_be_empty=False,
                    min_fill_rate=0.8,
                )
            }
        )
        await _seed_source(db, source_id="src_fail", spec=spec)

        # Source 2: schema with 1 required + 3 optional fields to isolate min_fill_rate failure.
        low_fill_schema = RecordSchema(
            fields=[
                FieldDef(name="id", type="str", required=True, track_changes=True),
                FieldDef(name="opt_a", type="str", required=False, track_changes=True),
                FieldDef(name="opt_b", type="str", required=False, track_changes=True),
                FieldDef(name="opt_c", type="str", required=False, track_changes=True),
            ]
        )
        low_fill_spec = spec.model_copy(
            update={
                "record_schema": low_fill_schema,
                "record_key": ["id"],
                "expectations": Expectations(
                    min_records=1,
                    can_be_empty=False,
                    min_fill_rate=0.8,
                ),
            }
        )
        await _seed_source(
            db,
            source_id="src_lowfill",
            spec=low_fill_spec,
            health_state="needs_attention",
            baseline_established=True,
            consecutive_suspect_runs=1,
        )

        # Establish baseline + drift on src_fail.
        assert (
            await client.post(
                "/api/sources/src_fail/run", headers=_JSON_WRITE_HEADERS, content=b"{}"
            )
        ).status_code == 200
        fetcher.payload = _render_cards_html(_PARTIAL_DRIFT_CARDS)
        drift_resp = await client.post(
            "/api/sources/src_fail/run", headers=_JSON_WRITE_HEADERS, content=b"{}"
        )
        assert drift_resp.status_code == 200
        assert drift_resp.json()["health_state"] == "needs_attention"

        await db.run(
            lambda conn: FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_keep",
                    source_id="src_fail",
                    record_key="SCH-2026-01",
                    vote="up",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
        )

        async def _capture_state(source_id: str) -> dict[str, Any]:
            def _read(conn: sqlite3.Connection) -> dict[str, Any]:
                return {
                    "source": SourceRepository.get(conn, source_id),
                    "records": RecordRepository.list_all(conn, source_id, status="all"),
                    "runs": RunRepository.list_for_source(conn, source_id, limit=100),
                    "events": ChangeEventRepository.list_paginated(
                        conn, source_id, limit=100
                    ).items,
                    "snapshots": SnapshotRepository.list_for_source(conn, source_id),
                    "feedback": FeedbackRepository.list_for_source(conn, source_id),
                }

            captured = await db.run(_read)
            captured["disk"] = _snapshot_tree(snapshot_dir)
            return captured

        baseline_state = await _capture_state("src_fail")

        # 1. FetchError -> 502 (zero DB/disk mutation).
        fetcher.error = FetchError("http_status", "Upstream returned HTTP 503", status_code=503)
        resp_502 = await client.post(
            "/api/sources/src_fail/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert resp_502.status_code == 502
        assert await _capture_state("src_fail") == baseline_state
        fetcher.error = None

        # 2. SandboxConfigurationError -> 503 (staged snapshot cleaned up!).
        sandbox.override_error = SandboxConfigurationError("Docker sandbox misconfigured")
        resp_503_cfg = await client.post(
            "/api/sources/src_fail/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert resp_503_cfg.status_code == 503
        assert await _capture_state("src_fail") == baseline_state
        sandbox.override_error = None

        # 3. sandbox_unavailable status -> 503 (staged snapshot cleaned up!).
        sandbox.override_result = SandboxRunResult(
            status="sandbox_unavailable",
            records=[],
            logs=[],
            exit_code=-1,
            duration_s=0.1,
            stderr_tail="Docker daemon not reachable",
        )
        resp_503_unavail = await client.post(
            "/api/sources/src_fail/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert resp_503_unavail.status_code == 503
        assert await _capture_state("src_fail") == baseline_state

        # 4. Extractor error / timeout -> 422 (staged snapshot cleaned up!).
        bad_statuses: tuple[SandboxStatus, ...] = ("extractor_error", "timeout")
        for bad_status in bad_statuses:
            sandbox.override_result = SandboxRunResult(
                status=bad_status,
                records=[],
                logs=[],
                exit_code=1,
                duration_s=0.2,
                stderr_tail=f"Simulated {bad_status}",
            )
            resp_err = await client.post(
                "/api/sources/src_fail/rebaseline",
                headers=_JSON_WRITE_HEADERS,
                json={"confirm": True},
            )
            assert resp_err.status_code == 422
            assert await _capture_state("src_fail") == baseline_state

        # 5. Schema validation failure -> 422 (staged snapshot cleaned up!).
        sandbox.override_result = SandboxRunResult(
            status="ok",
            records=[
                {
                    "id": "BAD-1",
                    "title": "Bad Date Row",
                    "deadline": "not-a-date",
                    "stipend": 1000,
                    "url": "https://example.org/1",
                }
            ],
            logs=[],
            exit_code=0,
            duration_s=0.1,
            stderr_tail="",
        )
        resp_schema = await client.post(
            "/api/sources/src_fail/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert resp_schema.status_code == 422
        assert await _capture_state("src_fail") == baseline_state

        # 6. Empty result when can_be_empty=False -> 422.
        sandbox.override_result = SandboxRunResult(
            status="ok",
            records=[],
            logs=[],
            exit_code=0,
            duration_s=0.1,
            stderr_tail="",
        )
        resp_empty = await client.post(
            "/api/sources/src_fail/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert resp_empty.status_code == 422
        assert await _capture_state("src_fail") == baseline_state

        # 7. Below min_records (1 < 2) -> 422.
        sandbox.override_result = SandboxRunResult(
            status="ok",
            records=[
                {
                    "id": "ONLY-1",
                    "title": "Single Record",
                    "deadline": "2026-10-15",
                    "stipend": 1200,
                    "url": "https://example.org/only-1",
                    "views_text": "10 views",
                }
            ],
            logs=[],
            exit_code=0,
            duration_s=0.1,
            stderr_tail="",
        )
        resp_min_records = await client.post(
            "/api/sources/src_fail/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert resp_min_records.status_code == 422
        assert await _capture_state("src_fail") == baseline_state

        # 8. Below min_fill_rate (1/4 = 0.25 < 0.8) -> 422 with zero orphan snapshot files!
        lowfill_before = await _capture_state("src_lowfill")
        sandbox.override_result = SandboxRunResult(
            status="ok",
            records=[
                {"id": "LF-1", "opt_a": None, "opt_b": None, "opt_c": None},
                {"id": "LF-2", "opt_a": None, "opt_b": None, "opt_c": None},
            ],
            logs=[],
            exit_code=0,
            duration_s=0.1,
            stderr_tail="",
        )
        resp_fill_rate = await client.post(
            "/api/sources/src_lowfill/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert resp_fill_rate.status_code == 422
        assert await _capture_state("src_lowfill") == lowfill_before

        # 9. AssertionError is NEVER swallowed and still cleans up staged snapshot files.
        sandbox.override_result = None
        sandbox.override_error = AssertionError("ForbiddenLLM sentinel must propagate")
        with pytest.raises(AssertionError, match="ForbiddenLLM sentinel"):
            await app.state.orchestrator.rebaseline_source("src_fail")
        assert await _capture_state("src_fail") == baseline_state
        sandbox.override_error = None


async def test_rebaseline_guards_confirm_required_422_exploring_409_missing_404_and_origin_content_type(  # noqa: E501
    tmp_path: Path,
) -> None:
    """confirm validation (422), exploring/repair/active-lock (409), missing (404), write guard."""
    db_path = tmp_path / "rebaseline_guards.db"
    snapshot_dir = tmp_path / "snapshots"
    blocking_fetcher = _BlockingFetcher(_render_cards_html(_BASELINE_CARDS))

    app = create_app(db_path=db_path, snapshot_dir=snapshot_dir, llm=ForbiddenLLM())

    async with _lifespan_client(app) as client:
        db: Database = app.state.db
        store: SnapshotStore = app.state.snapshot_store
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        app.state.orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=blocking_fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=app.state.event_bus,
            llm=ForbiddenLLM(),
            analyst_service=app.state.analyst_service,
        )

        await _seed_source(
            db,
            source_id="src_exploring",
            graduation_state="exploring",
            active_spec_version=None,
        )
        await _seed_source(
            db,
            source_id="src_confirmed_drift",
            health_state="confirmed_drift",
        )
        await _seed_source(
            db,
            source_id="src_repairing",
            health_state="repairing",
        )
        await _seed_source(
            db,
            source_id="src_busy",
            health_state="needs_attention",
        )

        # Origin & Content-Type write guards.
        no_origin = await client.post(
            "/api/sources/src_busy/rebaseline",
            headers={"Sec-Fetch-Site": "same-site", "Content-Type": "application/json"},
            json={"confirm": True},
        )
        assert no_origin.status_code == 403

        foreign_origin = await client.post(
            "/api/sources/src_busy/rebaseline",
            headers={"Origin": "http://evil.example", "Content-Type": "application/json"},
            json={"confirm": True},
        )
        assert foreign_origin.status_code == 403

        non_json = await client.post(
            "/api/sources/src_busy/rebaseline",
            headers={"Origin": "http://localhost:5173", "Content-Type": "text/plain"},
            content=b'{"confirm":true}',
        )
        assert non_json.status_code == 415

        # Request body validation -> 422.
        for bad_body in (
            {},
            {"confirm": False},
            {"confirm": 1},
            {"confirm": "true"},
            {"confirm": True, "unexpected": "field"},
        ):
            bad_resp = await client.post(
                "/api/sources/src_busy/rebaseline",
                headers=_JSON_WRITE_HEADERS,
                json=bad_body,
            )
            assert bad_resp.status_code == 422, f"Expected 422 for body={bad_body!r}"

        # Missing source -> 404.
        missing_resp = await client.post(
            "/api/sources/src_does_not_exist/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert missing_resp.status_code == 404

        # exploring / confirmed_drift / repairing -> 409.
        for blocked_id in ("src_exploring", "src_confirmed_drift", "src_repairing"):
            conflict_resp = await client.post(
                f"/api/sources/{blocked_id}/rebaseline",
                headers=_JSON_WRITE_HEADERS,
                json={"confirm": True},
            )
            assert conflict_resp.status_code == 409, f"Expected 409 for {blocked_id}"

        # Direct orchestrator typed conflict exceptions check.
        with pytest.raises(SourceNotReadyError):
            await app.state.orchestrator.rebaseline_source("src_exploring")
        with pytest.raises(RebaselineConflictError):
            await app.state.orchestrator.rebaseline_source("src_confirmed_drift")
        with pytest.raises(RebaselineConflictError):
            await app.state.orchestrator.rebaseline_source("src_repairing")

        # Active lock held by an in-flight run -> 409.
        inflight_task = asyncio.create_task(
            client.post("/api/sources/src_busy/run", headers=_JSON_WRITE_HEADERS, content=b"{}")
        )
        try:
            await asyncio.wait_for(blocking_fetcher.entered.wait(), timeout=5.0)
            locked_resp = await client.post(
                "/api/sources/src_busy/rebaseline",
                headers=_JSON_WRITE_HEADERS,
                json={"confirm": True},
            )
            assert locked_resp.status_code == 409
            with pytest.raises(RunAlreadyInProgressError):
                await app.state.orchestrator.rebaseline_source("src_busy")
        finally:
            blocking_fetcher.release.set()
            run_resp = await inflight_task
            assert run_resp.status_code == 200


async def test_rebaseline_updates_next_run_at_when_scheduled_and_publishes_sse_after_commit(
    tmp_path: Path,
) -> None:
    """Scheduled rebaseline updates next_run_at and publishes health.changed + run.finished post-commit."""  # noqa: E501
    db_path = tmp_path / "rebaseline_sse.db"
    snapshot_dir = tmp_path / "snapshots"
    clock = _AdvancingClock(_T0, step_seconds=30.0)
    fetcher = _ControllableFetcher(_render_cards_html(_BASELINE_CARDS))

    observed_during_publish: list[dict[str, Any]] = []

    class _CommitCheckingSpyPublisher:
        def __init__(self) -> None:
            self.events: list[SSEEvent] = []

        def publish(self, event: SSEEvent) -> int:
            self.events.append(event)
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            try:
                assert event.source_id is not None
                src = SourceRepository.get(conn, event.source_id)
                assert src is not None, "Source missing during SSE publish"
                assert src.health_state == "healthy", "SSE published before commit!"
                assert src.consecutive_suspect_runs == 0
                assert src.consecutive_fetch_errors == 0
                assert src.last_healthy_bundle_id is not None
                assert event.run_id is not None
                run_row = RunRepository.get(conn, event.run_id)
                assert run_row is not None and run_row.status == "ok"
                evts = ChangeEventRepository.list_for_run(conn, event.run_id)
                assert len(evts) == 1
                assert evts[0].after is not None
                assert evts[0].after["reason"] == "manual_rebaseline"
                observed_during_publish.append(
                    {
                        "type": event.type,
                        "radar_id": event.radar_id,
                        "next_run_at": src.next_run_at,
                        "last_run_at": src.last_run_at,
                    }
                )
            finally:
                conn.close()
            return 1

    spy_publisher = _CommitCheckingSpyPublisher()
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(snapshot_dir)
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy_publisher,
            llm=ForbiddenLLM(),
            clock=clock,
        )

        # Create Radar and attach a scheduled source in needs_attention with prior fetch errors.
        await db.run(
            lambda conn: RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_sched",
                    name="Scheduled Radar",
                    description="Tracks grants",
                    status="active",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
        )
        old_next_run = _T0 - timedelta(minutes=5)
        await _seed_source(
            db,
            source_id="src_sched",
            health_state="needs_attention",
            baseline_established=True,
            consecutive_suspect_runs=2,
            consecutive_fetch_errors=4,
            radar_id="rad_sched",
            schedule_enabled=True,
            schedule_interval_s=900,
            next_run_at=old_next_run,
        )

        result = await orchestrator.rebaseline_source("src_sched")
        assert isinstance(result, RebaselineResult)
        assert result.source.health_state == "healthy"
        assert result.source.consecutive_suspect_runs == 0
        assert result.source.consecutive_fetch_errors == 0
        assert result.source.last_run_at is not None
        assert result.source.next_run_at == result.source.last_run_at + timedelta(seconds=900)
        assert result.source.next_run_at != old_next_run

        # SSE events published strictly after commit with dynamic radar_id.
        assert [evt.type for evt in spy_publisher.events] == ["health.changed", "run.finished"]
        assert len(observed_during_publish) == 2

        health_evt = spy_publisher.events[0]
        assert isinstance(health_evt, HealthChangedEvent)
        assert health_evt.radar_id == "rad_sched"
        assert health_evt.run_id == result.run_id
        assert health_evt.payload.previous_state == "needs_attention"
        assert health_evt.payload.new_state == "healthy"
        assert health_evt.payload.reason == "manual_rebaseline"
        assert health_evt.payload.consecutive_suspect_runs == 0

        finished_evt = spy_publisher.events[1]
        assert isinstance(finished_evt, RunFinishedEvent)
        assert finished_evt.radar_id == "rad_sched"
        assert finished_evt.run_id == result.run_id
        assert finished_evt.payload.status == "ok"
        assert finished_evt.payload.records_extracted == 6
        assert finished_evt.payload.changes_detected == 0
        assert finished_evt.payload.health_state == "healthy"
        assert finished_evt.payload.is_stale is False

        # Rebaselining an ALREADY healthy source emits only run.finished (no spurious health.changed).  # noqa: E501
        spy_publisher.events.clear()
        second = await orchestrator.rebaseline_source("src_sched")
        assert [evt.type for evt in spy_publisher.events] == ["run.finished"]
        assert spy_publisher.events[0].radar_id == "rad_sched"
        assert spy_publisher.events[0].run_id == second.run_id
    finally:
        await db.close()


def test_rebaseline_exception_hierarchy_exports() -> None:
    """Exported rebaseline exceptions have clean inheritance for router and callers."""
    assert issubclass(RebaselineFetchError, RuntimeError)
    assert issubclass(RebaselineValidationError, ValueError)
    assert issubclass(RebaselineConflictError, RuntimeError)
    assert issubclass(RebaselineSandboxUnavailableError, RuntimeError)


async def test_rebaseline_cancellation_during_save_bundle_and_sandbox_leaves_zero_orphans(
    tmp_path: Path,
) -> None:
    """CancelledError during save_bundle or sandbox run leaves zero DB mutations and zero orphan files."""  # noqa: E501
    db_path = tmp_path / "rebaseline_cancel.db"
    snapshot_dir = tmp_path / "snapshots"
    clock = _AdvancingClock(_T0, step_seconds=10.0)
    fetcher = _ControllableFetcher(_render_cards_html(_BASELINE_CARDS))

    class _BlockingSaveSnapshotStore:
        """Proxy over SnapshotStore that can block inside save_bundle on threading.Events."""

        def __init__(self, inner: SnapshotStore) -> None:
            self._inner = inner
            self.base_dir = inner.base_dir
            self.entered: threading.Event | None = None
            self.release: threading.Event | None = None

        def save_bundle(
            self,
            source_id: str,
            documents: Sequence[FetchedDocument],
            *,
            fetched_at: datetime,
            bundle_id: str | None = None,
        ) -> SnapshotBundle:
            if self.entered is not None and self.release is not None:
                self.entered.set()
                assert self.release.wait(timeout=5.0), "Timed out waiting to release save_bundle"
            return self._inner.save_bundle(
                source_id,
                documents,
                fetched_at=fetched_at,
                bundle_id=bundle_id,
            )

        def delete_bundle_files(self, source_id: str, bundle_id: str) -> None:
            self._inner.delete_bundle_files(source_id, bundle_id)

        def prune_source_db(
            self,
            conn: sqlite3.Connection,
            source_id: str,
            *,
            now: datetime,
            protected_bundle_ids: Any = frozenset(),
        ) -> list[str]:
            return self._inner.prune_source_db(
                conn,
                source_id,
                now=now,
                protected_bundle_ids=protected_bundle_ids,
            )

        def cleanup_pruned_and_orphan_files(
            self,
            source_id: str,
            pruned_bundle_ids: Sequence[str],
            remaining_bundle_ids: Any,
        ) -> list[str]:
            return self._inner.cleanup_pruned_and_orphan_files(
                source_id,
                pruned_bundle_ids,
                remaining_bundle_ids,
            )

    class _BlockingSandboxRunner:
        """SandboxRunner that pauses on an asyncio.Event to allow cancellation mid-extraction."""

        def __init__(self, inner: BuiltinExtractorRunner) -> None:
            self._inner = inner
            self.entered: asyncio.Event | None = None
            self.release: asyncio.Event | None = None

        async def run(self, request: SandboxRequest) -> SandboxRunResult:
            if self.entered is not None and self.release is not None:
                self.entered.set()
                await self.release.wait()
            return await self._inner.run(request)

    db = Database(db_path)
    await db.initialize()
    try:
        real_store = SnapshotStore(snapshot_dir)
        blocking_store = _BlockingSaveSnapshotStore(real_store)
        inner_runner = BuiltinExtractorRunner(
            create_default_builtin_registry(),
            real_store.open_reader,
        )
        blocking_sandbox = _BlockingSandboxRunner(inner_runner)
        published: list[SSEEvent] = []

        class _NoopPublisher:
            def publish(self, event: SSEEvent) -> int:
                published.append(event)
                return 1

        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=blocking_store,
            sandbox_runner=blocking_sandbox,
            event_publisher=_NoopPublisher(),
            llm=ForbiddenLLM(),
            clock=clock,
        )
        await _seed_source(
            db,
            source_id="src_cancel",
            health_state="needs_attention",
            baseline_established=True,
            consecutive_suspect_runs=1,
        )

        async def _capture_state() -> dict[str, Any]:
            def _read(conn: sqlite3.Connection) -> dict[str, Any]:
                return {
                    "source": SourceRepository.get(conn, "src_cancel"),
                    "records": RecordRepository.list_all(conn, "src_cancel", status="all"),
                    "runs": RunRepository.list_for_source(conn, "src_cancel", limit=100),
                    "snapshots": SnapshotRepository.list_for_source(conn, "src_cancel"),
                    "events": ChangeEventRepository.list_paginated(
                        conn, "src_cancel", limit=100
                    ).items,
                }

            state = await db.run(_read)
            state["disk"] = _snapshot_tree(snapshot_dir)
            return state

        state_before = await _capture_state()

        # Part A: CancelledError while save_bundle is executing on its worker thread.
        save_entered = threading.Event()
        save_release = threading.Event()
        blocking_store.entered = save_entered
        blocking_store.release = save_release

        save_cancel_task = asyncio.create_task(orchestrator.rebaseline_source("src_cancel"))
        try:
            assert await asyncio.to_thread(save_entered.wait, 5.0)
            save_cancel_task.cancel()
            await asyncio.sleep(0.05)
            save_release.set()
            with pytest.raises(asyncio.CancelledError):
                await save_cancel_task
        finally:
            save_release.set()
            blocking_store.entered = None
            blocking_store.release = None

        assert await _capture_state() == state_before
        assert published == []

        # Part B: CancelledError while sandbox execution is in progress after save_bundle completed.
        sandbox_entered = asyncio.Event()
        sandbox_release = asyncio.Event()
        blocking_sandbox.entered = sandbox_entered
        blocking_sandbox.release = sandbox_release

        sandbox_cancel_task = asyncio.create_task(orchestrator.rebaseline_source("src_cancel"))
        try:
            await asyncio.wait_for(sandbox_entered.wait(), timeout=5.0)
            # Staged snapshot exists on disk while sandbox is running.
            assert _snapshot_tree(snapshot_dir) != state_before["disk"]
            sandbox_cancel_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await sandbox_cancel_task
        finally:
            sandbox_release.set()
            blocking_sandbox.entered = None
            blocking_sandbox.release = None

        assert await _capture_state() == state_before
        assert published == []
    finally:
        await db.close()


async def test_rebaseline_cancellation_during_commit_preserves_committed_snapshot_on_disk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CancelledError during _commit_rebaseline must NOT delete committed snapshot files on disk."""
    db_path = tmp_path / "rebaseline_commit_cancel.db"
    snapshot_dir = tmp_path / "snapshots"
    clock = _AdvancingClock(_T0, step_seconds=10.0)
    fetcher = _ControllableFetcher(_render_cards_html(_BASELINE_CARDS))

    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(snapshot_dir)
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)

        class _NoopPublisher:
            def publish(self, event: SSEEvent) -> int:
                return 1

        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=_NoopPublisher(),
            llm=ForbiddenLLM(),
            clock=clock,
        )
        await _seed_source(
            db,
            source_id="src_commit_cancel",
            health_state="needs_attention",
            baseline_established=True,
            consecutive_suspect_runs=1,
        )

        commit_entered = threading.Event()
        commit_release = threading.Event()
        original_insert = SnapshotRepository.insert

        def _pausing_insert(
            conn: sqlite3.Connection,
            bundle: SnapshotBundle,
            *,
            pinned: bool = False,
        ) -> Any:
            row = original_insert(conn, bundle, pinned=pinned)
            commit_entered.set()
            assert commit_release.wait(timeout=5.0), "Timed out waiting to release commit"
            return row

        monkeypatch.setattr(SnapshotRepository, "insert", staticmethod(_pausing_insert))

        task = asyncio.create_task(orchestrator.rebaseline_source("src_commit_cancel"))
        try:
            assert await asyncio.to_thread(commit_entered.wait, 5.0)
            task.cancel()
            await asyncio.sleep(0.05)
            commit_release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            commit_release.set()

        # Verify SQLite committed AND the committed snapshot bundle files remain readable on disk!
        committed_source = await db.run(
            lambda conn: SourceRepository.get(conn, "src_commit_cancel")
        )
        assert committed_source is not None
        assert committed_source.health_state == "healthy"
        assert committed_source.last_healthy_bundle_id is not None

        committed_snap = await db.run(
            lambda conn: SnapshotRepository.get(conn, committed_source.last_healthy_bundle_id or "")
        )
        assert committed_snap is not None
        reader = store.open_reader(committed_snap.bundle)
        assert reader.read_bytes(committed_snap.bundle.documents[0]) == _render_cards_html(
            _BASELINE_CARDS
        )

        # Rollback inside _commit_rebaseline DOES confirm absence in SQLite and cleans up disk!
        disk_after_commit = _snapshot_tree(snapshot_dir)

        def _failing_insert(
            conn: sqlite3.Connection,
            bundle: SnapshotBundle,
            *,
            pinned: bool = False,
        ) -> Any:
            original_insert(conn, bundle, pinned=pinned)
            raise sqlite3.OperationalError("simulated rollback after snapshot insert")

        monkeypatch.setattr(SnapshotRepository, "insert", staticmethod(_failing_insert))
        with pytest.raises(sqlite3.OperationalError, match="simulated rollback"):
            await orchestrator.rebaseline_source("src_commit_cancel")
        assert _snapshot_tree(snapshot_dir) == disk_after_commit
    finally:
        await db.close()


async def test_rebaseline_reactivates_previously_gone_record_and_excludes_prior_gone_from_archived_count(  # noqa: E501
    tmp_path: Path,
) -> None:
    """Previously gone key reappearing becomes active preserving first_seen; prior gone excluded from archived_count."""  # noqa: E501
    db_path = tmp_path / "rebaseline_reactivate.db"
    snapshot_dir = tmp_path / "snapshots"
    clock = _AdvancingClock(_T0, step_seconds=10.0)

    new_cards: tuple[tuple[str, str, str, int, str | None], ...] = (
        ("A-2", "Surviving Active Grant", "2026-11-01", 1800, "20 views"),
        ("G-1", "Returned Grant Updated", "2026-12-01", 2500, "30 views"),
        ("NEW-1", "Brand New Grant", "2026-12-15", 3000, "10 views"),
    )
    fetcher = _ControllableFetcher(_render_cards_html(new_cards))

    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(snapshot_dir)
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)

        class _NoopPublisher:
            def publish(self, event: SSEEvent) -> int:
                return 1

        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=_NoopPublisher(),
            llm=ForbiddenLLM(),
            clock=clock,
        )
        await _seed_source(
            db,
            source_id="src_react",
            health_state="needs_attention",
            baseline_established=True,
            consecutive_suspect_runs=1,
        )

        old_first = _T0 - timedelta(days=5)
        old_last = _T0 - timedelta(days=3)

        def _seed_prior(conn: sqlite3.Connection) -> None:
            RecordRepository.upsert_many(
                conn,
                "src_react",
                [
                    Record(
                        record_key="A-1",
                        data={
                            "id": "A-1",
                            "title": "Old Active",
                            "deadline": "2026-10-01",
                            "stipend": 1000,
                            "url": "http://127.0.0.1:8765/announcements/A-1",
                            "views_text": "1 view",
                        },
                        status="active",
                        first_seen=old_first,
                        last_seen=old_last,
                    ),
                    Record(
                        record_key="A-2",
                        data={
                            "id": "A-2",
                            "title": "Surviving Active Grant",
                            "deadline": "2026-11-01",
                            "stipend": 1500,
                            "url": "http://127.0.0.1:8765/announcements/A-2",
                            "views_text": "5 views",
                        },
                        status="active",
                        first_seen=old_first,
                        last_seen=old_last,
                    ),
                    Record(
                        record_key="G-1",
                        data={
                            "id": "G-1",
                            "title": "Returned Grant Old",
                            "deadline": "2026-09-01",
                            "stipend": 1200,
                            "url": "http://127.0.0.1:8765/announcements/G-1",
                            "views_text": "2 views",
                        },
                        status="gone",
                        first_seen=old_first,
                        last_seen=old_last,
                    ),
                    Record(
                        record_key="G-2",
                        data={
                            "id": "G-2",
                            "title": "Remains Gone Grant",
                            "deadline": "2026-08-01",
                            "stipend": 900,
                            "url": "http://127.0.0.1:8765/announcements/G-2",
                            "views_text": "1 view",
                        },
                        status="gone",
                        first_seen=old_first,
                        last_seen=old_last,
                    ),
                ],
            )
            for idx, key in enumerate(("A-1", "A-2", "G-1", "G-2")):
                FeedbackRepository.upsert(
                    conn,
                    FeedbackRow(
                        feedback_id=f"fb_{idx}",
                        source_id="src_react",
                        record_key=key,
                        vote="up",
                        created_at=old_last,
                        updated_at=old_last,
                    ),
                )

        await db.run(_seed_prior)

        result = await orchestrator.rebaseline_source("src_react")
        assert result.archived_count == 1  # Only A-1 (G-2 was already gone)
        assert result.new_baseline_count == 3

        records_after = await db.run(
            lambda conn: {
                r.record_key: r for r in RecordRepository.list_all(conn, "src_react", status="all")
            }
        )
        run_row = await db.run(lambda conn: RunRepository.get(conn, result.run_id))
        assert run_row is not None and run_row.finished_at is not None

        # G-1 reactivated preserving original first_seen and updating last_seen & data.
        assert records_after["G-1"].status == "active"
        assert records_after["G-1"].first_seen == old_first
        assert records_after["G-1"].last_seen == run_row.finished_at
        assert records_after["G-1"].data["title"] == "Returned Grant Updated"
        assert records_after["G-1"].data["stipend"] == 2500

        # G-2 remains untouched as gone.
        assert records_after["G-2"].status == "gone"
        assert records_after["G-2"].first_seen == old_first
        assert records_after["G-2"].last_seen == old_last

        # A-1 archived to gone; A-2 survives; NEW-1 freshly created.
        assert records_after["A-1"].status == "gone"
        assert records_after["A-2"].status == "active"
        assert records_after["A-2"].first_seen == old_first
        assert records_after["NEW-1"].status == "active"
        assert records_after["NEW-1"].first_seen == run_row.finished_at

        # Feedback deleted ONLY for newly archived A-1.
        fb_keys = await db.run(
            lambda conn: sorted(
                row.record_key for row in FeedbackRepository.list_for_source(conn, "src_react")
            )
        )
        assert fb_keys == ["A-2", "G-1", "G-2"]
    finally:
        await db.close()


async def test_rebaseline_non_exploring_without_active_spec_returns_409_and_can_be_empty_zero_records_succeeds(  # noqa: E501
    tmp_path: Path,
) -> None:
    """Non-exploring source with active_spec_version=None -> 409; can_be_empty=True with 0 records -> 200."""  # noqa: E501
    db_path = tmp_path / "rebaseline_edge_cases.db"
    snapshot_dir = tmp_path / "snapshots"
    clock = _AdvancingClock(_T0, step_seconds=10.0)
    fetcher = _ControllableFetcher(
        b"<html><body><section id='announcements-list'></section></body></html>"
    )

    app = create_app(
        db_path=db_path,
        snapshot_dir=snapshot_dir,
        llm=ForbiddenLLM(),
        analyst_llm=ForbiddenLLM(),
    )

    async with _lifespan_client(app) as client:
        db: Database = app.state.db
        store: SnapshotStore = app.state.snapshot_store
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        app.state.orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=app.state.event_bus,
            llm=ForbiddenLLM(),
            analyst_service=app.state.analyst_service,
            clock=clock,
        )

        # 1. Non-exploring source with active_spec_version=None -> 409 (RebaselineConflictError).
        await _seed_source(
            db,
            source_id="src_no_spec",
            graduation_state="scripted",
            active_spec_version=None,
            health_state="needs_attention",
        )
        no_spec_resp = await client.post(
            "/api/sources/src_no_spec/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert no_spec_resp.status_code == 409
        with pytest.raises(RebaselineConflictError):
            await app.state.orchestrator.rebaseline_source("src_no_spec")

        # 2. can_be_empty=True with 0 extracted records -> 200, archives prior records cleanly.
        empty_ok_spec = build_fixture_announcements_spec(_SEED_URL).model_copy(
            update={
                "expectations": Expectations(
                    min_records=1,
                    can_be_empty=True,
                    min_fill_rate=0.8,
                )
            }
        )
        await _seed_source(
            db,
            source_id="src_empty_ok",
            spec=empty_ok_spec,
            graduation_state="scripted",
            health_state="needs_attention",
            baseline_established=True,
            consecutive_suspect_runs=2,
        )

        def _seed_old_active(conn: sqlite3.Connection) -> None:
            RecordRepository.upsert_many(
                conn,
                "src_empty_ok",
                [
                    Record(
                        record_key="OLD-1",
                        data={
                            "id": "OLD-1",
                            "title": "Old One",
                            "deadline": "2026-10-01",
                            "stipend": 1000,
                            "url": "http://127.0.0.1:8765/announcements/OLD-1",
                            "views_text": "1 view",
                        },
                        status="active",
                        first_seen=_T0 - timedelta(days=2),
                        last_seen=_T0 - timedelta(days=1),
                    ),
                    Record(
                        record_key="OLD-2",
                        data={
                            "id": "OLD-2",
                            "title": "Old Two",
                            "deadline": "2026-10-02",
                            "stipend": 1200,
                            "url": "http://127.0.0.1:8765/announcements/OLD-2",
                            "views_text": "2 views",
                        },
                        status="active",
                        first_seen=_T0 - timedelta(days=2),
                        last_seen=_T0 - timedelta(days=1),
                    ),
                ],
            )
            FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_old_1",
                    source_id="src_empty_ok",
                    record_key="OLD-1",
                    vote="down",
                    created_at=_T0 - timedelta(days=1),
                    updated_at=_T0 - timedelta(days=1),
                ),
            )

        await db.run(_seed_old_active)

        empty_resp = await client.post(
            "/api/sources/src_empty_ok/rebaseline",
            headers=_JSON_WRITE_HEADERS,
            json={"confirm": True},
        )
        assert empty_resp.status_code == 200, empty_resp.text
        parsed = SourceRebaselineResponse.model_validate(empty_resp.json())
        assert parsed.archived_count == 2
        assert parsed.new_baseline_count == 0
        assert parsed.source.health_state == "healthy"
        assert parsed.source.is_stale is False
        assert parsed.source.active_record_count == 0
        assert parsed.source.baseline_established is True

        remaining_fb = await db.run(
            lambda conn: FeedbackRepository.list_for_source(conn, "src_empty_ok")
        )
        assert remaining_fb == []

        audit_events = await db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, parsed.run_id)
        )
        assert len(audit_events) == 1
        assert audit_events[0].after == {
            "reason": "manual_rebaseline",
            "archived_count": 2,
            "new_baseline_count": 0,
        }
