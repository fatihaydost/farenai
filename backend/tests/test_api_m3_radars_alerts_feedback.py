"""Comprehensive TDD tests for M3 REST APIs, 202 batch runner, scheduler, and lifespan hooks.

Covers:
- Radar CRUD, member assignment, DELETE cascade/detach + PRAGMA foreign_key_check (C2, n5)
- POST /api/radars/{id}/run -> 202 Accepted, 409 lock conflicts, paused Radar allowed, skip rules,
  concurrency <= 2, atomic cross-source pending brief consolidation (C4, n2)
- PATCH /api/sources/{id}/schedule (enable/disable, interval, notify_on_gone, explicit null detach,
  404 unknown radar/source, 409 active batch membership conflict)
- POST /api/sources/{id}/run SandboxConfigurationError -> 503 (Task 4 Minor #3)
- Real SourceRunOrchestrator + real RadarScheduler integration (C1, C10)
- GET /api/briefs & GET /api/alerts cursor pagination + 400 malformed cursor + read/read-all (D4)
- GET/POST/DELETE /api/feedback + 404 nonexistent record (D5)
- Read-only GET guarantee under PRAGMA query_only=ON
- Lifespan startup sweep (0 LLM / ForbiddenLLM, C3) + 90-day retention prune (n6)
- Lifespan strict shutdown order (C9), enable_scheduler default False vs CLI True, m1 secrets wiring
"""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from faren.__main__ import _FarenUvicornServer
from faren.__main__ import main as cli_main
from faren.agent.analyst import AnalystOutputEnvelope, AnalystService
from faren.api.app import create_app
from faren.api.dto import (
    AlertDTO,
    AlertsListResponse,
    AlertsReadAllResponse,
    BriefsListResponse,
    FeedbackDTO,
    FeedbackListResponse,
    RadarBatchStartResponse,
    RadarDetailDTO,
    RadarsListResponse,
    SourceDetailDTO,
)
from faren.events import SSEEvent
from faren.fetch.http_fetcher import FetchedDocument, FetchError
from faren.fetch.snapshot_store import SnapshotStore
from faren.llm.fake import FakeLLM
from faren.llm.models import ModelTarget, RouterConfig
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.radar import (
    RadarBatchAlreadyRunningError,
    RadarBatchService,
    RadarNotFoundError,
    RadarScheduler,
)
from faren.radar.models import ChangeEvent, GraduationState, HealthState
from faren.records.models import Record
from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxRequest,
    SandboxRunner,
    SandboxRunResult,
)
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sources.builtin_extractors import (
    build_fixture_announcements_spec,
    create_default_builtin_registry,
)
from faren.sources.models import FetchPlan
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.storage.db import Database
from faren.storage.repositories import (
    AlertRepository,
    AlertRow,
    ChangeEventRepository,
    RadarBriefRepository,
    RadarBriefRow,
    RadarRepository,
    RadarRow,
    RecordRepository,
    RunRepository,
    RunRow,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.forbidden_llm import ForbiddenLLM

_WRITE_HEADERS: dict[str, str] = {
    "Origin": "http://localhost:5173",
    "Content-Type": "application/json",
}

_HTML_V1 = (
    b"<html><body><section id='announcements-list'>"
    b"<article class='announcement-card' data-id='ann-01'>"
    b"<h3 class='announcement-title'><a class='announcement-link' href='/a/1'>Alpha Grant</a></h3>"
    b"<span class='announcement-deadline'>2026-07-01</span>"
    b"<span class='announcement-stipend'>1500</span>"
    b"</article>"
    b"<article class='announcement-card' data-id='ann-02'>"
    b"<h3 class='announcement-title'><a class='announcement-link' href='/a/2'>Beta Grant</a></h3>"
    b"<span class='announcement-deadline'>2026-08-01</span>"
    b"<span class='announcement-stipend'>2000</span>"
    b"</article>"
    b"</section></body></html>"
)

_HTML_V2 = (
    b"<html><body><section id='announcements-list'>"
    b"<article class='announcement-card' data-id='ann-01'>"
    b"<h3 class='announcement-title'><a class='announcement-link' href='/a/1'>Alpha Grant</a></h3>"
    b"<span class='announcement-deadline'>2026-07-01</span>"
    b"<span class='announcement-stipend'>1800</span>"
    b"</article>"
    b"<article class='announcement-card' data-id='ann-02'>"
    b"<h3 class='announcement-title'><a class='announcement-link' href='/a/2'>Beta Grant</a></h3>"
    b"<span class='announcement-deadline'>2026-08-01</span>"
    b"<span class='announcement-stipend'>2000</span>"
    b"</article>"
    b"<article class='announcement-card' data-id='ann-03'>"
    b"<h3 class='announcement-title'><a class='announcement-link' href='/a/3'>Gamma Grant</a></h3>"
    b"<span class='announcement-deadline'>2026-09-01</span>"
    b"<span class='announcement-stipend'>2500</span>"
    b"</article>"
    b"</section></body></html>"
)


@asynccontextmanager
async def _lifespan_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client,
    ):
        yield client


class _MutableFetcher:
    """Controllable async fetcher with optional gate/concurrency tracking and error injection."""

    def __init__(
        self,
        *,
        html_by_url: dict[str, bytes] | None = None,
        default_html: bytes = _HTML_V1,
    ) -> None:
        self.html_by_url: dict[str, bytes] = dict(html_by_url or {})
        self.default_html: bytes = default_html
        self.error_by_url: dict[str, FetchError] = {}
        self.gate: asyncio.Event | None = None
        self.started_urls: list[str] = []
        self.started_event: asyncio.Event | None = None
        self.active_count: int = 0
        self.max_active_count: int = 0

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        url = plan.seed_urls[0]
        self.started_urls.append(url)
        self.active_count += 1
        self.max_active_count = max(self.max_active_count, self.active_count)
        if self.started_event is not None:
            self.started_event.set()
        try:
            if self.gate is not None:
                await self.gate.wait()
            if url in self.error_by_url:
                raise self.error_by_url[url]
            payload = self.html_by_url.get(url, self.default_html)
            return [
                FetchedDocument(
                    url=url,
                    status_code=200,
                    content_type="text/html; charset=utf-8",
                    raw_bytes=payload,
                    sha256=hashlib.sha256(payload).hexdigest(),
                )
            ]
        finally:
            self.active_count -= 1


def _seed_scripted_source(
    conn: sqlite3.Connection,
    *,
    source_id: str,
    name: str,
    seed_url: str,
    now: datetime,
    radar_id: str | None = None,
    graduation_state: GraduationState = "scripted",
    health_state: HealthState = "healthy",
    schedule_enabled: bool = False,
    schedule_interval_s: int = 1800,
    next_run_at: datetime | None = None,
    notify_on_gone: bool = False,
    baseline_established: bool = False,
    with_spec: bool = True,
) -> SourceRow:
    spec = build_fixture_announcements_spec(seed_url)
    row = SourceRow(
        source_id=source_id,
        name=name,
        seed_url=seed_url,
        active_spec_version=1 if with_spec else None,
        graduation_state=graduation_state,
        health_state=health_state,
        baseline_established=baseline_established,
        radar_id=radar_id,
        schedule_enabled=schedule_enabled,
        schedule_interval_s=schedule_interval_s,
        next_run_at=next_run_at,
        notify_on_gone=notify_on_gone,
        created_at=now,
        updated_at=now,
    )
    SourceRepository.insert(conn, row)
    if with_spec:
        SourceSpecRepository.insert(conn, source_id, spec, created_at=now)
    return row


def _make_analyst_router(envelope: AnalystOutputEnvelope) -> LLMRouter:
    target = ModelTarget(
        name="fake-analyst",
        provider="fake",
        model="fake/analyst-v1",
        api_key="sk-or-v1-fake-analyst-secret-99999999",
    )
    outcome = RawLLMOutcome(
        text=envelope.model_dump_json(),
        prompt_tokens=120,
        completion_tokens=60,
        total_tokens=180,
    )
    config = RouterConfig(chains={"analyst": [target]}, pass_backoff_s=0.0)
    return LLMRouter(config, FakeLLM(responses={"fake-analyst": [outcome]}))


async def test_radar_crud_member_assignment_and_delete_cascade_preserves_sources_and_standalone(
    tmp_path: Path,
) -> None:
    """Radar CRUD works; DELETE radar detaches sources & cascades Radar briefs/alerts (C2/n5)."""
    app = create_app(db_path=tmp_path / "radar_crud.db", llm=ForbiddenLLM())
    now = datetime.now(UTC)

    async with _lifespan_client(app) as client:
        db: Database = app.state.db

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_scripted_source(
                conn,
                source_id="src_a",
                name="Source A",
                seed_url="http://127.0.0.1:8765/a",
                now=now,
            )
            _seed_scripted_source(
                conn,
                source_id="src_b",
                name="Source B",
                seed_url="http://127.0.0.1:8765/b",
                now=now + timedelta(seconds=1),
            )
            _seed_scripted_source(
                conn,
                source_id="src_standalone",
                name="Standalone",
                seed_url="http://127.0.0.1:8765/s",
                now=now + timedelta(seconds=2),
            )
            RecordRepository.insert(
                conn,
                "src_a",
                Record(
                    record_key="rec-a-1",
                    data={"id": "rec-a-1", "title": "Grant A"},
                    status="active",
                    first_seen=now,
                    last_seen=now,
                ),
            )
            # Standalone brief + alert (radar_id=None) MUST survive radar deletion.
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_standalone",
                    radar_id=None,
                    source_id="src_standalone",
                    run_id=None,
                    headline="Standalone Headline",
                    summary="Standalone summary",
                    items=[],
                    source_ids=["src_standalone"],
                    change_event_ids=[],
                    status="fallback_host",
                    created_at=now,
                ),
            )
            AlertRepository.insert(
                conn,
                AlertRow(
                    alert_id="alt_standalone",
                    brief_id="brf_standalone",
                    radar_id=None,
                    source_id="src_standalone",
                    run_id=None,
                    severity="low",
                    title="Standalone Alert",
                    body="Standalone alert body",
                    links=[],
                    created_at=now,
                ),
            )

        await db.run(_seed)

        # POST /api/radars with nonexistent source_id -> 404
        bad_create = await client.post(
            "/api/radars",
            headers=_WRITE_HEADERS,
            json={"name": "Broken", "source_ids": ["src_missing"]},
        )
        assert bad_create.status_code == 404

        # POST /api/radars -> 201
        created_resp = await client.post(
            "/api/radars",
            headers=_WRITE_HEADERS,
            json={
                "name": "Burs Takibi",
                "description": "Yüksek lisans bursları",
                "source_ids": ["src_a", "src_b"],
            },
        )
        assert created_resp.status_code == 201
        created = RadarDetailDTO.model_validate(created_resp.json())
        assert created.name == "Burs Takibi"
        assert created.description == "Yüksek lisans bursları"
        assert created.status == "active"
        assert created.enabled is True
        assert created.member_count == 2
        assert [s.source_id for s in created.sources] == ["src_a", "src_b"]
        assert all(s.radar_id == created.radar_id for s in created.sources)

        # Seed radar-scoped briefs & alerts (both batch source_id=None and member source_id='src_a')
        def _seed_radar_briefs(conn: sqlite3.Connection) -> None:
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_radar_batch",
                    radar_id=created.radar_id,
                    source_id=None,
                    run_id=None,
                    headline="Radar Batch Headline",
                    summary="Cross-source summary",
                    items=[],
                    source_ids=["src_a", "src_b"],
                    change_event_ids=[],
                    analyst_model="fake/analyst-v1",
                    llm_calls=1,
                    total_tokens=150,
                    status="ok",
                    created_at=now + timedelta(minutes=1),
                ),
            )
            AlertRepository.insert(
                conn,
                AlertRow(
                    alert_id="alt_radar_batch",
                    brief_id="brf_radar_batch",
                    radar_id=created.radar_id,
                    source_id=None,
                    run_id=None,
                    severity="high",
                    title="Radar Batch Alert",
                    body="Batch body",
                    links=[],
                    probation_badge="Doğrulama 1/2",
                    created_at=now + timedelta(minutes=1),
                ),
            )
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_radar_member",
                    radar_id=created.radar_id,
                    source_id="src_a",
                    run_id=None,
                    headline="Member Brief",
                    summary="Member summary",
                    items=[],
                    source_ids=["src_a"],
                    change_event_ids=[],
                    status="fallback_host",
                    created_at=now + timedelta(minutes=2),
                ),
            )
            AlertRepository.insert(
                conn,
                AlertRow(
                    alert_id="alt_radar_member",
                    brief_id="brf_radar_member",
                    radar_id=created.radar_id,
                    source_id="src_a",
                    run_id=None,
                    severity="medium",
                    title="Member Alert",
                    body="Member alert body",
                    links=[],
                    created_at=now + timedelta(minutes=2),
                ),
            )

        await db.run(_seed_radar_briefs)

        # GET /api/radars
        list_resp = await client.get("/api/radars")
        assert list_resp.status_code == 200
        radars_list = RadarsListResponse.model_validate(list_resp.json())
        assert len(radars_list.radars) == 1
        assert radars_list.radars[0].radar_id == created.radar_id
        assert radars_list.radars[0].unread_alert_count == 2
        assert radars_list.radars[0].latest_brief_headline == "Member Brief"

        # GET /api/radars/{radar_id}
        detail_resp = await client.get(f"/api/radars/{created.radar_id}")
        assert detail_resp.status_code == 200
        detail = RadarDetailDTO.model_validate(detail_resp.json())
        assert detail.unread_alert_count == 2
        assert len(detail.recent_briefs) == 2
        batch_brief_dto = next(b for b in detail.recent_briefs if b.brief_id == "brf_radar_batch")
        assert batch_brief_dto.model_used == "fake/analyst-v1"
        assert batch_brief_dto.probation_badge == "Doğrulama 1/2"
        assert batch_brief_dto.llm_calls == 1
        assert batch_brief_dto.total_tokens == 150

        # GET /api/radars/rad_missing -> 404
        assert (await client.get("/api/radars/rad_missing")).status_code == 404

        # PATCH /api/radars/{radar_id}: pause via enabled=False, update name/description/members
        patch_resp = await client.patch(
            f"/api/radars/{created.radar_id}",
            headers=_WRITE_HEADERS,
            json={
                "name": "Burs Radarı",
                "description": "Güncel odak",
                "enabled": False,
                "source_ids": ["src_a"],
            },
        )
        assert patch_resp.status_code == 200
        patched = RadarDetailDTO.model_validate(patch_resp.json())
        assert patched.name == "Burs Radarı"
        assert patched.description == "Güncel odak"
        assert patched.status == "paused"
        assert patched.enabled is False
        assert [s.source_id for s in patched.sources] == ["src_a"]
        src_b_after = await db.run(lambda conn: SourceRepository.get(conn, "src_b"))
        assert src_b_after is not None and src_b_after.radar_id is None

        # DELETE /api/radars/{radar_id} -> 204
        del_resp = await client.delete(
            f"/api/radars/{created.radar_id}",
            headers=_WRITE_HEADERS,
        )
        assert del_resp.status_code == 204
        assert (await client.get(f"/api/radars/{created.radar_id}")).status_code == 404
        assert (
            await client.delete(f"/api/radars/{created.radar_id}", headers=_WRITE_HEADERS)
        ).status_code == 404

        # Verify C2 / n5 invariants: sources & records preserved with radar_id=NULL,
        # radar-scoped briefs/alerts cascaded, standalone brief/alert preserved, FK check clean.
        def _verify_after_delete(conn: sqlite3.Connection) -> None:
            src_a_row = SourceRepository.get(conn, "src_a")
            assert src_a_row is not None
            assert src_a_row.radar_id is None
            assert RecordRepository.get(conn, "src_a", "rec-a-1") is not None
            assert RadarBriefRepository.get(conn, "brf_radar_batch") is None
            assert RadarBriefRepository.get(conn, "brf_radar_member") is None
            assert AlertRepository.get(conn, "alt_radar_batch") is None
            assert AlertRepository.get(conn, "alt_radar_member") is None
            assert RadarBriefRepository.get(conn, "brf_standalone") is not None
            assert AlertRepository.get(conn, "alt_standalone") is not None
            fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            assert fk_issues == []

        await db.run(_verify_after_delete)


async def test_radar_batch_202_conflicts_paused_allowed_skips_and_consolidates_one_brief(
    tmp_path: Path,
) -> None:
    """POST /radars/{id}/run returns 202, enforces 409, allows paused, skips ineligible, and consolidates (C4, n2)."""  # noqa: E501
    now = datetime.now(UTC)
    envelope = AnalystOutputEnvelope.model_validate(
        {
            "headline": "İki kaynakta yeni burs duyuruları",
            "summary": "Kaynak 1 ve Kaynak 2 üzerinde doğrulanmış değişiklikler birleştirildi.",
            "items": [
                {
                    "source_id": "src_1",
                    "record_key": "ann-03",
                    "priority": "high",
                    "score": 0.92,
                    "reason": "Yeni burs duyurusu eklendi.",
                },
                {
                    "source_id": "src_2",
                    "record_key": "ann-03",
                    "priority": "medium",
                    "score": 0.81,
                    "reason": "İkinci kaynakta yeni burs yayınlandı.",
                },
            ],
        }
    )
    router = _make_analyst_router(envelope)
    app = create_app(db_path=tmp_path / "radar_batch.db", llm=router)

    async with _lifespan_client(app) as client:
        db: Database = app.state.db
        fetcher = _MutableFetcher(default_html=_HTML_V1)

        # Swap orchestrator + batch service to use local fetcher with real Analyst & Semaphore(2).
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=app.state.snapshot_store,
            sandbox_runner=app.state.sandbox_runner,
            event_publisher=app.state.event_bus,
            llm=router,
            analyst_service=app.state.analyst_service,
        )
        batch_sem = asyncio.Semaphore(2)
        batch_service = RadarBatchService(
            db=db,
            executor=orchestrator,
            analyst_service=app.state.analyst_service,
            concurrency_semaphore=batch_sem,
        )
        app.state.orchestrator = orchestrator
        app.state.radar_batch_service = batch_service

        def _seed(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_main",
                    name="Paused Multi Radar",
                    description="Burs odak",
                    status="paused",  # C4: paused Radar still allows manual 202 batch run!
                    created_at=now,
                    updated_at=now,
                ),
            )
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_other",
                    name="Other Radar",
                    description="",
                    status="active",
                    created_at=now,
                    updated_at=now,
                ),
            )
            _seed_scripted_source(
                conn,
                source_id="src_1",
                name="Kaynak 1",
                seed_url="http://127.0.0.1:8765/1",
                now=now,
                radar_id="rad_main",
            )
            _seed_scripted_source(
                conn,
                source_id="src_2",
                name="Kaynak 2",
                seed_url="http://127.0.0.1:8765/2",
                now=now + timedelta(seconds=1),
                radar_id="rad_main",
            )
            _seed_scripted_source(
                conn,
                source_id="src_3",
                name="Kaynak 3",
                seed_url="http://127.0.0.1:8765/3",
                now=now + timedelta(seconds=2),
                radar_id="rad_main",
            )
            _seed_scripted_source(
                conn,
                source_id="src_exploring",
                name="Exploring Source",
                seed_url="http://127.0.0.1:8765/exp",
                now=now + timedelta(seconds=3),
                radar_id="rad_main",
                graduation_state="exploring",
                with_spec=False,
            )
            _seed_scripted_source(
                conn,
                source_id="src_needs_attn",
                name="Broken Source",
                seed_url="http://127.0.0.1:8765/broken",
                now=now + timedelta(seconds=4),
                radar_id="rad_main",
                health_state="needs_attention",
            )
            _seed_scripted_source(
                conn,
                source_id="src_locked",
                name="Locked Source",
                seed_url="http://127.0.0.1:8765/locked",
                now=now + timedelta(seconds=5),
                radar_id="rad_main",
            )

        await db.run(_seed)

        # Establish v1 baselines on src_1, src_2, src_3 cleanly first.
        for sid in ("src_1", "src_2", "src_3"):
            res = await orchestrator.run_source(sid)
            assert res.status == "ok"
        await app.state.analyst_service.wait_idle()

        # Switch src_1 & src_2 to v2, keep src_3 on v1, and gate fetch to verify 409 conflicts.
        fetcher.html_by_url = {
            "http://127.0.0.1:8765/1": _HTML_V2,
            "http://127.0.0.1:8765/2": _HTML_V2,
            "http://127.0.0.1:8765/3": _HTML_V1,
        }
        fetcher.gate = asyncio.Event()
        fetcher.started_event = asyncio.Event()
        fetcher.max_active_count = 0

        # Hold src_locked's per-source lock while starting batch -> must be skipped cleanly!
        locked_lock = orchestrator.get_source_lock("src_locked")
        await locked_lock.acquire()
        try:
            # 404 on unknown radar
            missing_run = await client.post(
                "/api/radars/rad_missing/run",
                headers=_WRITE_HEADERS,
                content=b"{}",
            )
            assert missing_run.status_code == 404

            # Trigger batch on PAUSED radar -> 202 Accepted
            start_resp = await client.post(
                "/api/radars/rad_main/run",
                headers=_WRITE_HEADERS,
                content=b"{}",
            )
            assert start_resp.status_code == 202
            started = RadarBatchStartResponse.model_validate(start_resp.json())
            assert started.radar_id == "rad_main"
            assert started.accepted_source_ids == [
                "src_1",
                "src_2",
                "src_3",
                "src_needs_attn",
            ]
            assert set(started.skipped_source_ids) == {
                "src_exploring",
                "src_locked",
            }
            assert batch_service.is_batch_running("rad_main") is True

            await asyncio.wait_for(fetcher.started_event.wait(), timeout=2.0)

            # C4: ALL overlapping mutations on rad_main MUST return 409 Conflict!
            assert (
                await client.post("/api/radars/rad_main/run", headers=_WRITE_HEADERS, content=b"{}")
            ).status_code == 409
            assert (
                await client.patch(
                    "/api/radars/rad_main",
                    headers=_WRITE_HEADERS,
                    json={"name": "Cannot Rename"},
                )
            ).status_code == 409
            assert (
                await client.delete("/api/radars/rad_main", headers=_WRITE_HEADERS)
            ).status_code == 409
            # Membership edit via PATCH /api/sources/{id}/schedule moving out of rad_main -> 409
            assert (
                await client.patch(
                    "/api/sources/src_1/schedule",
                    headers=_WRITE_HEADERS,
                    json={"radar_id": None},
                )
            ).status_code == 409
            # Creating or patching another radar to steal src_1 from active-batch rad_main -> 409
            assert (
                await client.post(
                    "/api/radars",
                    headers=_WRITE_HEADERS,
                    json={"name": "Steal", "source_ids": ["src_1"]},
                )
            ).status_code == 409
            assert (
                await client.patch(
                    "/api/radars/rad_other",
                    headers=_WRITE_HEADERS,
                    json={"source_ids": ["src_1"]},
                )
            ).status_code == 409

            # Release gate and wait for batch + consolidation to settle.
            fetcher.gate.set()
            await batch_service.wait_idle()
            await app.state.analyst_service.wait_idle()
        finally:
            locked_lock.release()

        assert batch_service.is_batch_running("rad_main") is False
        assert fetcher.max_active_count <= 2

        # n2: Multiple member runs consolidated into ONE Radar brief + ONE Web alert!
        briefs_resp = await client.get("/api/briefs", params={"radar_id": "rad_main"})
        assert briefs_resp.status_code == 200
        briefs_page = BriefsListResponse.model_validate(briefs_resp.json())
        assert len(briefs_page.items) == 1
        combined = briefs_page.items[0]
        assert combined.status == "ok"
        assert combined.radar_id == "rad_main"
        assert combined.source_id is None
        assert combined.source_ids == ["src_1", "src_2"]
        assert combined.model_used == "fake/analyst-v1"
        assert combined.llm_calls == 1
        assert combined.total_tokens == 180

        alerts_resp = await client.get("/api/alerts", params={"radar_id": "rad_main"})
        assert alerts_resp.status_code == 200
        alerts_page = AlertsListResponse.model_validate(alerts_resp.json())
        assert len(alerts_page.items) == 1
        assert alerts_page.unread_count == 1
        assert alerts_page.items[0].brief_id == combined.brief_id

        # Empty-eligible Radar returns 202 and does NOT leave batch stuck active.
        empty_resp = await client.post(
            "/api/radars/rad_other/run",
            headers=_WRITE_HEADERS,
            content=b"{}",
        )
        assert empty_resp.status_code == 202
        empty_started = RadarBatchStartResponse.model_validate(empty_resp.json())
        assert empty_started.accepted_source_ids == []
        assert batch_service.is_batch_running("rad_other") is False


async def test_radar_batch_service_propagates_forbidden_llm_assertion_error(tmp_path: Path) -> None:
    """RadarBatchService NEVER swallows AssertionError (ForbiddenLLM) during consolidation."""
    db = Database(tmp_path / "batch_assert.db")
    await db.initialize()
    try:
        now = datetime.now(UTC)
        store = SnapshotStore(tmp_path / "snapshots")
        builtin_runner = BuiltinExtractorRunner(
            create_default_builtin_registry(),
            store.open_reader,
        )
        fetcher = _MutableFetcher(default_html=_HTML_V1)
        events: list[SSEEvent] = []

        class _SpyPub:
            def publish(self, event: SSEEvent) -> int:
                events.append(event)
                return 1

        analyst_service = AnalystService(db=db, llm=ForbiddenLLM(), event_publisher=_SpyPub())
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=builtin_runner,
            event_publisher=_SpyPub(),
            llm=ForbiddenLLM(),
            analyst_service=analyst_service,
        )
        batch_service = RadarBatchService(
            db=db,
            executor=orchestrator,
            analyst_service=analyst_service,
        )

        def _seed(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_err",
                    name="Err Radar",
                    description="",
                    status="active",
                    created_at=now,
                    updated_at=now,
                ),
            )
            _seed_scripted_source(
                conn,
                source_id="src_e1",
                name="Source E1",
                seed_url="http://127.0.0.1:8765/e1",
                now=now,
                radar_id="rad_err",
            )

        await db.run(_seed)
        await orchestrator.run_source("src_e1")  # baseline (0 LLM)
        # Triggers change -> pending brief -> consolidation hits ForbiddenLLM!
        fetcher.default_html = _HTML_V2

        with pytest.raises(RadarNotFoundError):
            await batch_service.start_batch("rad_missing")

        result = await batch_service.start_batch("rad_err")
        assert result.accepted_source_ids == ("src_e1",)

        with pytest.raises(AssertionError):
            await batch_service.wait_idle()
        assert batch_service.is_batch_running("rad_err") is False

        # Re-check close() also propagates AssertionError cleanly.
        fetcher.default_html = _HTML_V1
        await batch_service.start_batch("rad_err")
        await asyncio.sleep(0.05)
        with pytest.raises(AssertionError):
            await batch_service.close()
    finally:
        await db.close()


async def test_source_schedule_patch_and_run_sandbox_config_503(tmp_path: Path) -> None:
    """PATCH /sources/{id}/schedule updates schedule/radar; POST /run maps SandboxConfigurationError -> 503."""  # noqa: E501
    now = datetime.now(UTC)
    app = create_app(db_path=tmp_path / "schedule_patch.db", llm=ForbiddenLLM())

    async with _lifespan_client(app) as client:
        db: Database = app.state.db

        def _seed(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_sched",
                    name="Schedule Radar",
                    description="",
                    status="active",
                    created_at=now,
                    updated_at=now,
                ),
            )
            _seed_scripted_source(
                conn,
                source_id="src_sched",
                name="Scheduled Source",
                seed_url="http://127.0.0.1:8765/sched",
                now=now,
            )

        await db.run(_seed)

        # 404 on unknown source and unknown target radar
        assert (
            await client.patch(
                "/api/sources/src_missing/schedule",
                headers=_WRITE_HEADERS,
                json={"schedule_enabled": True},
            )
        ).status_code == 404
        assert (
            await client.patch(
                "/api/sources/src_sched/schedule",
                headers=_WRITE_HEADERS,
                json={"radar_id": "rad_missing"},
            )
        ).status_code == 404

        # Enable schedule + attach to radar + enable notify_on_gone + set interval 300s
        resp1 = await client.patch(
            "/api/sources/src_sched/schedule",
            headers=_WRITE_HEADERS,
            json={
                "schedule_enabled": True,
                "schedule_interval_s": 300,
                "notify_on_gone": True,
                "radar_id": "rad_sched",
            },
        )
        assert resp1.status_code == 200
        d1 = SourceDetailDTO.model_validate(resp1.json())
        assert d1.schedule_enabled is True
        assert d1.schedule_interval_s == 300
        assert d1.notify_on_gone is True
        assert d1.radar_id == "rad_sched"
        assert d1.next_run_at is not None

        # Omitting radar_id preserves existing radar_id while toggling notify_on_gone
        resp2 = await client.patch(
            "/api/sources/src_sched/schedule",
            headers=_WRITE_HEADERS,
            json={"notify_on_gone": False},
        )
        assert resp2.status_code == 200
        d2 = SourceDetailDTO.model_validate(resp2.json())
        assert d2.radar_id == "rad_sched"
        assert d2.notify_on_gone is False
        assert d2.schedule_enabled is True

        # Explicit radar_id=null detaches source; schedule_enabled=False clears next_run_at
        resp3 = await client.patch(
            "/api/sources/src_sched/schedule",
            headers=_WRITE_HEADERS,
            json={"radar_id": None, "schedule_enabled": False},
        )
        assert resp3.status_code == 200
        d3 = SourceDetailDTO.model_validate(resp3.json())
        assert d3.radar_id is None
        assert d3.schedule_enabled is False
        assert d3.next_run_at is None

        # Minor #3 from Task 4: POST /api/sources/{id}/run maps SandboxConfigurationError -> 503
        class _BrokenSandbox(SandboxRunner):
            async def run(self, request: SandboxRequest) -> SandboxRunResult:
                _ = request
                raise SandboxConfigurationError("Runner rejects extractor kind")

        app.state.orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=_MutableFetcher(default_html=_HTML_V1),
            snapshot_store=app.state.snapshot_store,
            sandbox_runner=_BrokenSandbox(),
            event_publisher=app.state.event_bus,
            llm=ForbiddenLLM(),
        )
        run_503 = await client.post(
            "/api/sources/src_sched/run",
            headers=_WRITE_HEADERS,
            content=b"{}",
        )
        assert run_503.status_code == 503
        assert "Runner rejects extractor kind" in run_503.json()["detail"]


async def test_real_orchestrator_and_real_scheduler_end_to_end_tick_and_fetch_backoff(
    tmp_path: Path,
) -> None:
    """C10: Real orchestrator + real scheduler advance next_run_at and apply fetch_error backoff."""
    current_time = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    db = Database(tmp_path / "real_sched_orch.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        builtin_runner = BuiltinExtractorRunner(
            create_default_builtin_registry(),
            store.open_reader,
        )
        fetcher = _MutableFetcher(default_html=_HTML_V1)
        published: list[SSEEvent] = []

        class _SpyPub:
            def publish(self, event: SSEEvent) -> int:
                published.append(event)
                return 1

        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=builtin_runner,
            event_publisher=_SpyPub(),
            llm=ForbiddenLLM(),
            clock=lambda: current_time,
        )
        scheduler = RadarScheduler(
            db=db,
            executor=orchestrator,
            now_fn=lambda: current_time,
        )

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_scripted_source(
                conn,
                source_id="src_due",
                name="Due Source",
                seed_url="http://127.0.0.1:8765/due",
                now=current_time - timedelta(hours=1),
                schedule_enabled=True,
                schedule_interval_s=300,
                next_run_at=current_time - timedelta(seconds=1),
            )

        await db.run(_seed)

        # Tick 1: due source runs once and advances next_run_at to T + 300s
        launched_1 = await scheduler.run_once()
        assert launched_1 == ["src_due"]
        await scheduler.wait_active_runs()

        src_after_1 = await db.run(lambda conn: SourceRepository.get(conn, "src_due"))
        assert src_after_1 is not None
        assert src_after_1.consecutive_fetch_errors == 0
        assert src_after_1.next_run_at == current_time + timedelta(seconds=300)

        # Immediate Tick 2: NOT due yet -> skipped cleanly
        assert await scheduler.run_once() == []

        # Advance clock to T + 300s and inject fetch_error -> exponential backoff: 300 * 2^1 = 600s!
        current_time = current_time + timedelta(seconds=300)
        fetcher.error_by_url["http://127.0.0.1:8765/due"] = FetchError(
            "http_status",
            "HTTP 503 upstream",
            status_code=503,
        )
        launched_2 = await scheduler.run_once()
        assert launched_2 == ["src_due"]
        await scheduler.wait_active_runs()

        src_after_err = await db.run(lambda conn: SourceRepository.get(conn, "src_due"))
        assert src_after_err is not None
        assert src_after_err.consecutive_fetch_errors == 1
        assert src_after_err.next_run_at == current_time + timedelta(seconds=600)

        # At T + 300s + 300s (normal interval): still in backoff -> NOT run!
        current_time = current_time + timedelta(seconds=300)
        assert await scheduler.run_once() == []

        # At T + 300s + 600s: clear error -> runs ok and resets consecutive_fetch_errors to 0!
        current_time = current_time + timedelta(seconds=300)
        fetcher.error_by_url.clear()
        launched_3 = await scheduler.run_once()
        assert launched_3 == ["src_due"]
        await scheduler.wait_active_runs()

        src_recovered = await db.run(lambda conn: SourceRepository.get(conn, "src_due"))
        assert src_recovered is not None
        assert src_recovered.consecutive_fetch_errors == 0
        assert src_recovered.next_run_at == current_time + timedelta(seconds=300)
        await scheduler.close()
    finally:
        await db.close()


async def test_briefs_alerts_pagination_read_all_feedback_and_readonly_gets(tmp_path: Path) -> None:
    """Briefs/Alerts cursor pagination (400 bad cursor), read-all, Feedback upsert/404/delete, and read-only GETs."""  # noqa: E501
    app = create_app(db_path=tmp_path / "m3_queries.db", llm=ForbiddenLLM())
    base = datetime.now(UTC) - timedelta(hours=1)

    async with _lifespan_client(app) as client:
        db: Database = app.state.db

        def _seed(conn: sqlite3.Connection) -> None:
            for rid in ("rad_1", "rad_2"):
                RadarRepository.insert(
                    conn,
                    RadarRow(
                        radar_id=rid,
                        name=f"Radar {rid}",
                        description="",
                        status="active",
                        created_at=base,
                        updated_at=base,
                    ),
                )
            _seed_scripted_source(
                conn,
                source_id="src_1",
                name="Source 1",
                seed_url="http://127.0.0.1:8765/1",
                now=base,
                radar_id="rad_1",
            )
            _seed_scripted_source(
                conn,
                source_id="src_2",
                name="Source 2",
                seed_url="http://127.0.0.1:8765/2",
                now=base,
                radar_id="rad_2",
            )
            RecordRepository.insert(
                conn,
                "src_1",
                Record(
                    record_key="rec-1",
                    data={"id": "rec-1", "title": "Grant 1"},
                    status="active",
                    first_seen=base,
                    last_seen=base,
                ),
            )
            RecordRepository.insert(
                conn,
                "src_2",
                Record(
                    record_key="rec-2",
                    data={"id": "rec-2", "title": "Grant 2"},
                    status="active",
                    first_seen=base,
                    last_seen=base,
                ),
            )
            for idx in range(1, 5):
                ts = base + timedelta(minutes=idx)
                rid = "rad_1" if idx <= 3 else "rad_2"
                sid = "src_1" if idx <= 3 else "src_2"
                RadarBriefRepository.insert(
                    conn,
                    RadarBriefRow(
                        brief_id=f"brf_{idx:02d}",
                        radar_id=rid,
                        source_id=sid,
                        run_id=None,
                        headline=f"Headline {idx}",
                        summary=f"Summary {idx}",
                        items=[],
                        source_ids=[sid],
                        change_event_ids=[],
                        status="fallback_host",
                        created_at=ts,
                    ),
                )
                AlertRepository.insert(
                    conn,
                    AlertRow(
                        alert_id=f"alt_{idx:02d}",
                        brief_id=f"brf_{idx:02d}",
                        radar_id=rid,
                        source_id=sid,
                        run_id=None,
                        severity="medium",
                        title=f"Alert {idx}",
                        body=f"Body {idx}",
                        links=[
                            {
                                "label": "Grant Link",
                                "url": "https://example.org/grant",
                                "source_id": sid,
                                "record_key": "rec-1" if idx <= 3 else "rec-2",
                            }
                        ],
                        created_at=ts,
                    ),
                )

        await db.run(_seed)

        # Briefs cursor pagination + 400 on malformed cursor
        bad_brief_cursor = await client.get("/api/briefs", params={"cursor": "!!!not-valid!!!"})
        assert bad_brief_cursor.status_code == 400
        b_p1 = BriefsListResponse.model_validate(
            (await client.get("/api/briefs", params={"limit": 2})).json()
        )
        assert [b.brief_id for b in b_p1.items] == ["brf_04", "brf_03"]
        assert b_p1.next_cursor is not None
        b_p2_resp = await client.get("/api/briefs", params={"limit": 2, "cursor": b_p1.next_cursor})
        b_p2 = BriefsListResponse.model_validate(b_p2_resp.json())
        assert [b.brief_id for b in b_p2.items] == ["brf_02", "brf_01"]
        assert b_p2.next_cursor is None

        # Alerts cursor pagination + 400 malformed cursor + unread_count
        assert (await client.get("/api/alerts", params={"cursor": "bad_cursor"})).status_code == 400
        a_p1 = AlertsListResponse.model_validate(
            (await client.get("/api/alerts", params={"limit": 2})).json()
        )
        assert [a.alert_id for a in a_p1.items] == ["alt_04", "alt_03"]
        assert a_p1.unread_count == 4
        assert a_p1.next_cursor is not None
        a_p2_resp = await client.get("/api/alerts", params={"limit": 2, "cursor": a_p1.next_cursor})
        a_p2 = AlertsListResponse.model_validate(a_p2_resp.json())
        assert [a.alert_id for a in a_p2.items] == ["alt_02", "alt_01"]
        assert a_p2.next_cursor is None

        # Mark single alert read + 404 missing
        assert (
            await client.post("/api/alerts/alt_missing/read", headers=_WRITE_HEADERS, content=b"{}")
        ).status_code == 404
        read_resp = await client.post(
            "/api/alerts/alt_01/read", headers=_WRITE_HEADERS, content=b"{}"
        )
        assert read_resp.status_code == 200
        read_dto = AlertDTO.model_validate(read_resp.json())
        assert read_dto.read_at is not None

        # Scoped read-all for rad_1 marks remaining 2 alerts in rad_1, leaving rad_2 unread!
        ra_rad1 = AlertsReadAllResponse.model_validate(
            (
                await client.post(
                    "/api/alerts/read-all",
                    params={"radar_id": "rad_1"},
                    headers=_WRITE_HEADERS,
                    content=b"{}",
                )
            ).json()
        )
        assert ra_rad1.updated_count == 2
        assert ra_rad1.unread_count == 0

        # Global unread count is now 1 (alt_04 in rad_2); unread_only=true returns only alt_04
        unread_page = AlertsListResponse.model_validate(
            (await client.get("/api/alerts", params={"unread_only": True})).json()
        )
        assert [a.alert_id for a in unread_page.items] == ["alt_04"]
        assert unread_page.unread_count == 1

        # Global read-all clears remaining alert
        ra_all_resp = await client.post(
            "/api/alerts/read-all", headers=_WRITE_HEADERS, content=b"{}"
        )
        ra_all = AlertsReadAllResponse.model_validate(ra_all_resp.json())
        assert ra_all.updated_count == 1
        assert ra_all.unread_count == 0

        # Feedback: 404 for nonexistent record (D5) and nonexistent brief_id
        assert (
            await client.post(
                "/api/feedback",
                headers=_WRITE_HEADERS,
                json={"source_id": "src_1", "record_key": "rec-missing", "vote": "up"},
            )
        ).status_code == 404
        assert (
            await client.post(
                "/api/feedback",
                headers=_WRITE_HEADERS,
                json={
                    "source_id": "src_1",
                    "record_key": "rec-1",
                    "vote": "up",
                    "brief_id": "brf_missing",
                },
            )
        ).status_code == 404

        # Feedback create + idempotent upsert preserving feedback_id
        fb1_resp = await client.post(
            "/api/feedback",
            headers=_WRITE_HEADERS,
            json={
                "source_id": "src_1",
                "record_key": "rec-1",
                "vote": "up",
                "note": "Çok ilgili burs",
                "brief_id": "brf_01",
            },
        )
        assert fb1_resp.status_code == 200
        fb1 = FeedbackDTO.model_validate(fb1_resp.json())
        assert fb1.vote == "up"
        assert fb1.note == "Çok ilgili burs"

        fb2_resp = await client.post(
            "/api/feedback",
            headers=_WRITE_HEADERS,
            json={
                "source_id": "src_1",
                "record_key": "rec-1",
                "vote": "down",
                "note": "Kriter uymuyor",
            },
        )
        assert fb2_resp.status_code == 200
        fb2 = FeedbackDTO.model_validate(fb2_resp.json())
        assert fb2.feedback_id == fb1.feedback_id
        assert fb2.created_at == fb1.created_at
        assert fb2.vote == "down"
        assert fb2.note == "Kriter uymuyor"
        assert fb2.brief_id == "brf_01"

        # Add feedback on src_2 to verify radar_id & source_id filters
        await client.post(
            "/api/feedback",
            headers=_WRITE_HEADERS,
            json={"source_id": "src_2", "record_key": "rec-2", "vote": "up"},
        )

        # Read-only guarantee under PRAGMA query_only = ON across all new M3 GET endpoints
        await db.run(lambda conn: conn.execute("PRAGMA query_only = ON"))
        try:
            assert (await client.get("/api/radars")).status_code == 200
            assert (await client.get("/api/radars/rad_1")).status_code == 200
            assert (await client.get("/api/briefs")).status_code == 200
            assert (await client.get("/api/alerts")).status_code == 200
            fb_r1 = FeedbackListResponse.model_validate(
                (await client.get("/api/feedback", params={"radar_id": "rad_1"})).json()
            )
            assert len(fb_r1.items) == 1
            assert fb_r1.items[0].feedback_id == fb1.feedback_id
            fb_key = FeedbackListResponse.model_validate(
                (
                    await client.get(
                        "/api/feedback",
                        params={"source_id": "src_1", "record_key": "rec-1"},
                    )
                ).json()
            )
            assert len(fb_key.items) == 1
        finally:
            await db.run(lambda conn: conn.execute("PRAGMA query_only = OFF"))

        # DELETE /api/feedback/{feedback_id} -> 204 then 404
        assert (
            await client.delete(f"/api/feedback/{fb1.feedback_id}", headers=_WRITE_HEADERS)
        ).status_code == 204
        assert (
            await client.delete(f"/api/feedback/{fb1.feedback_id}", headers=_WRITE_HEADERS)
        ).status_code == 404


async def test_startup_sweep_recovers_pending_brief_with_zero_llm_and_prunes_90d_retention(
    tmp_path: Path,
) -> None:
    """Lifespan startup recovers pending briefs via fallback_host (0 LLM, C3) and prunes >90d (n6)."""  # noqa: E501
    db_file = tmp_path / "startup_recovery.db"
    now = datetime.now(UTC)
    old_ts = now - timedelta(days=95)
    recent_ts = now - timedelta(days=5)

    # Pre-populate DB directly before lifespan start
    seed_db = Database(db_file)
    await seed_db.initialize()
    try:

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_scripted_source(
                conn,
                source_id="src_rec",
                name="Recovery Source",
                seed_url="http://127.0.0.1:8765/rec",
                now=old_ts,
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_orphan",
                    source_id="src_rec",
                    spec_version=1,
                    status="ok",
                    started_at=recent_ts,
                    finished_at=recent_ts,
                    duration_ms=10.0,
                    records_extracted=1,
                    changes_detected=1,
                ),
            )
            RecordRepository.insert(
                conn,
                "src_rec",
                Record(
                    record_key="rec-orphan",
                    data={
                        "id": "rec-orphan",
                        "title": "Orphan Grant",
                        "url": "https://example.org/orphan",
                    },
                    status="active",
                    first_seen=recent_ts,
                    last_seen=recent_ts,
                ),
            )
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id="evt_orphan",
                    source_id="src_rec",
                    run_id="run_orphan",
                    record_key="rec-orphan",
                    kind="new",
                    changed_fields=[],
                    before=None,
                    after={"id": "rec-orphan", "title": "Orphan Grant"},
                    quarantined=False,
                    created_at=recent_ts,
                ),
            )
            # 1. Orphaned pending brief (even with old timestamp!) MUST be recovered, not pruned.
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_orphan_pending",
                    radar_id=None,
                    source_id="src_rec",
                    run_id="run_orphan",
                    headline="",
                    summary="",
                    items=[],
                    source_ids=["src_rec"],
                    change_event_ids=["evt_orphan"],
                    status="pending",
                    created_at=old_ts,
                ),
            )
            # 2. Old finalized brief + old alert (>90 days) -> MUST be pruned on startup.
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_old_final",
                    radar_id=None,
                    source_id="src_rec",
                    run_id=None,
                    headline="Old Brief",
                    summary="Old summary",
                    items=[],
                    source_ids=["src_rec"],
                    change_event_ids=[],
                    status="fallback_host",
                    created_at=old_ts,
                ),
            )
            AlertRepository.insert(
                conn,
                AlertRow(
                    alert_id="alt_old",
                    brief_id="brf_old_final",
                    radar_id=None,
                    source_id="src_rec",
                    run_id=None,
                    severity="low",
                    title="Old Alert",
                    body="Old body",
                    links=[],
                    created_at=old_ts,
                ),
            )
            # 3. Recent finalized brief + recent alert -> MUST be preserved!
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_recent",
                    radar_id=None,
                    source_id="src_rec",
                    run_id=None,
                    headline="Recent Brief",
                    summary="Recent summary",
                    items=[],
                    source_ids=["src_rec"],
                    change_event_ids=[],
                    status="ok",
                    created_at=recent_ts,
                ),
            )
            AlertRepository.insert(
                conn,
                AlertRow(
                    alert_id="alt_recent",
                    brief_id="brf_recent",
                    radar_id=None,
                    source_id="src_rec",
                    run_id=None,
                    severity="medium",
                    title="Recent Alert",
                    body="Recent body",
                    links=[],
                    created_at=recent_ts,
                ),
            )

        await seed_db.run(_seed)
    finally:
        await seed_db.close()

    # Boot app with ForbiddenLLM to prove startup sweep uses strictly 0 LLM calls.
    app = create_app(db_path=db_file, llm=ForbiddenLLM())
    async with _lifespan_client(app) as client:
        briefs = BriefsListResponse.model_validate((await client.get("/api/briefs")).json())
        briefs_by_id = {b.brief_id: b for b in briefs.items}
        assert "brf_old_final" not in briefs_by_id
        assert "brf_recent" in briefs_by_id
        assert "brf_orphan_pending" in briefs_by_id
        assert briefs_by_id["brf_orphan_pending"].status == "fallback_host"
        assert briefs_by_id["brf_orphan_pending"].llm_calls == 0

        alerts = AlertsListResponse.model_validate((await client.get("/api/alerts")).json())
        alert_ids = {a.alert_id for a in alerts.items}
        assert "alt_old" not in alert_ids
        assert "alt_recent" in alert_ids
        recovered_alerts = [a for a in alerts.items if a.brief_id == "brf_orphan_pending"]
        assert len(recovered_alerts) == 1
        assert recovered_alerts[0].links[0].url == "https://example.org/orphan"


async def test_lifespan_scheduler_default_cli_override_m1_secrets_and_strict_shutdown_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C9 & m1: scheduler default False, CLI True, m1 secrets wiring, strict shutdown order."""
    synthetic_secret = "sk-or-v1-lifespan-m1-secret-1234567890"
    env_file = tmp_path / "secrets.env"
    env_file.write_text(f"OPENROUTER_API_KEY={synthetic_secret}\n", encoding="utf-8")

    # 1. Default enable_scheduler=False -> scheduler loop NOT started
    app_default = create_app(db_path=tmp_path / "default_sched.db", secrets_env_path=env_file)
    assert app_default.state.enable_scheduler is False
    async with _lifespan_client(app_default):
        assert app_default.state.radar_scheduler._loop_task is None
        # m1: target_secrets passed to both SourceRunOrchestrator and AnalystService!
        assert synthetic_secret in app_default.state.orchestrator._secrets
        assert synthetic_secret in app_default.state.analyst_service._secrets
        # Shared concurrency semaphore between RadarScheduler and RadarBatchService!
        assert (
            app_default.state.radar_scheduler._concurrency_semaphore
            is app_default.state.radar_batch_service._concurrency_semaphore
        )

    # 2. CLI main() passes enable_scheduler=True
    recorded: dict[str, Any] = {}

    def _fake_run(server: _FarenUvicornServer) -> None:
        recorded["app"] = server.config.app

    monkeypatch.setattr(_FarenUvicornServer, "run", _fake_run)
    cli_main(["--db-path", str(tmp_path / "cli_sched.db")])
    assert recorded["app"].state.enable_scheduler is True

    # 3. Strict shutdown order (C9):
    #    Scheduler -> Batch -> Analyst -> Explore -> EventBus -> Sandbox -> Transport -> Database
    order: list[str] = []
    app_order = create_app(
        db_path=tmp_path / "shutdown_order.db",
        secrets_env_path=env_file,
        enable_scheduler=True,
        scheduler_tick_interval_s=10.0,
    )
    async with _lifespan_client(app_order):
        assert app_order.state.radar_scheduler._loop_task is not None

        orig_sched_close = app_order.state.radar_scheduler.close
        orig_batch_close = app_order.state.radar_batch_service.close
        orig_analyst_close = app_order.state.analyst_service.close
        orig_explore_close = app_order.state.explore_service.close
        orig_bus_close = app_order.state.event_bus.close_all
        orig_sandbox_close = app_order.state.sandbox_runner.close
        orig_transport_close = app_order.state.llm_transport.aclose
        orig_db_close = app_order.state.db.close

        async def _wrap_async(label: str, fn: Callable[..., Any]) -> Callable[..., Any]:
            async def _inner(*args: Any, **kwargs: Any) -> Any:
                order.append(label)
                return await fn(*args, **kwargs)

            return _inner

        def _wrap_sync(label: str, fn: Callable[..., Any]) -> Callable[..., Any]:
            def _inner(*args: Any, **kwargs: Any) -> Any:
                order.append(label)
                return fn(*args, **kwargs)

            return _inner

        app_order.state.radar_scheduler.close = await _wrap_async("scheduler", orig_sched_close)
        app_order.state.radar_batch_service.close = await _wrap_async("batch", orig_batch_close)
        app_order.state.analyst_service.close = await _wrap_async("analyst", orig_analyst_close)
        app_order.state.explore_service.close = await _wrap_async("explore", orig_explore_close)
        app_order.state.event_bus.close_all = _wrap_sync("event_bus", orig_bus_close)
        app_order.state.sandbox_runner.close = await _wrap_async("sandbox", orig_sandbox_close)
        app_order.state.llm_transport.aclose = await _wrap_async(
            "llm_transport", orig_transport_close
        )
        app_order.state.db.close = await _wrap_async("db", orig_db_close)

    assert order == [
        "scheduler",
        "batch",
        "analyst",
        "explore",
        "event_bus",
        "sandbox",
        "llm_transport",
        "db",
    ]


async def test_radar_batch_skips_mid_batch_errors_and_ignores_unrelated_pending_briefs(
    tmp_path: Path,
) -> None:
    """Mid-batch skip/error never aborts batch; consolidation touches only this batch's run_ids."""
    db = Database(tmp_path / "batch_isolation.db")
    await db.initialize()
    try:
        now = datetime.now(UTC)
        store = SnapshotStore(tmp_path / "snapshots")
        builtin_runner = BuiltinExtractorRunner(
            create_default_builtin_registry(),
            store.open_reader,
        )
        fetcher = _MutableFetcher(default_html=_HTML_V1)

        class _NoopPub:
            def publish(self, _event: SSEEvent) -> int:
                return 0

        analyst_service = AnalystService(db=db, llm=None, event_publisher=_NoopPub())
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=builtin_runner,
            event_publisher=_NoopPub(),
            llm=None,
            analyst_service=analyst_service,
        )
        batch_service = RadarBatchService(
            db=db,
            executor=orchestrator,
            analyst_service=analyst_service,
        )

        def _seed(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_iso",
                    name="Isolation Radar",
                    description="",
                    status="active",
                    created_at=now,
                    updated_at=now,
                ),
            )
            _seed_scripted_source(
                conn,
                source_id="src_good",
                name="Good Source",
                seed_url="http://127.0.0.1:8765/good",
                now=now,
                radar_id="rad_iso",
            )
            _seed_scripted_source(
                conn,
                source_id="src_fail",
                name="Failing Source",
                seed_url="http://127.0.0.1:8765/fail",
                now=now + timedelta(seconds=1),
                radar_id="rad_iso",
            )
            # Pre-existing UNRELATED pending brief on the same Radar from an earlier run!
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_unrelated_pending",
                    radar_id="rad_iso",
                    source_id="src_fail",
                    run_id=None,
                    headline="",
                    summary="",
                    items=[],
                    source_ids=["src_fail"],
                    change_event_ids=[],
                    status="pending",
                    created_at=now,
                ),
            )

        await db.run(_seed)
        await orchestrator.run_source("src_good")
        await orchestrator.run_source("src_fail")
        await analyst_service.wait_idle()

        # src_good changes to v2 while src_fail hits fetch error; concurrent start_batch -> 409!
        fetcher.html_by_url["http://127.0.0.1:8765/good"] = _HTML_V2
        fetcher.error_by_url["http://127.0.0.1:8765/fail"] = FetchError(
            "http_status", "HTTP 500", status_code=500
        )

        results = await asyncio.gather(
            batch_service.start_batch("rad_iso"),
            batch_service.start_batch("rad_iso"),
            return_exceptions=True,
        )
        errors = [r for r in results if isinstance(r, BaseException)]
        assert len(errors) == 1
        assert isinstance(errors[0], RadarBatchAlreadyRunningError)

        await batch_service.wait_idle()
        await analyst_service.wait_idle()

        # Unrelated pending brief stays untouched while src_good's brief finalizes cleanly!
        unrelated = await db.run(
            lambda conn: RadarBriefRepository.get(conn, "brf_unrelated_pending")
        )
        assert unrelated is not None
        assert unrelated.status == "pending"

        all_briefs, _ = await db.run(
            lambda conn: RadarBriefRepository.list_page(conn, radar_id="rad_iso")
        )
        finalized = [b for b in all_briefs if b.status == "fallback_host"]
        assert len(finalized) == 1
        assert finalized[0].source_ids == ["src_good"]
    finally:
        await db.close()


async def test_m3_validation_edge_cases_and_pending_probation_badge(tmp_path: Path) -> None:
    """Verify strict 422 validation on PATCH/POST DTOs and live probation_badge on pending briefs."""  # noqa: E501
    now = datetime.now(UTC)
    app = create_app(db_path=tmp_path / "m3_validation.db", llm=ForbiddenLLM())

    async with _lifespan_client(app) as client:
        db: Database = app.state.db

        def _seed(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_v",
                    name="Val Radar",
                    description="",
                    status="active",
                    created_at=now,
                    updated_at=now,
                ),
            )
            _seed_scripted_source(
                conn,
                source_id="src_prob",
                name="Probation Source",
                seed_url="http://127.0.0.1:8765/prob",
                now=now,
                radar_id="rad_v",
                graduation_state="probation",
            )
            SourceRepository.update(
                conn,
                SourceRepository.get(conn, "src_prob").model_copy(  # type: ignore[union-attr]
                    update={"probation_verified_runs": 1, "probation_required_runs": 2}
                ),
            )
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_pending_prob",
                    radar_id="rad_v",
                    source_id="src_prob",
                    run_id=None,
                    headline="",
                    summary="",
                    items=[],
                    source_ids=["src_prob"],
                    change_event_ids=[],
                    status="pending",
                    created_at=now,
                ),
            )

        await db.run(_seed)

        # Pending brief for probation source exposes live Doğrulama 1/2 badge
        briefs_page = BriefsListResponse.model_validate(
            (await client.get("/api/briefs", params={"source_id": "src_prob"})).json()
        )
        assert len(briefs_page.items) == 1
        assert briefs_page.items[0].status == "pending"
        assert briefs_page.items[0].probation_badge == "Doğrulama 1/2"

        # Contradictory status & enabled -> 422
        assert (
            await client.patch(
                "/api/radars/rad_v",
                headers=_WRITE_HEADERS,
                json={"status": "paused", "enabled": True},
            )
        ).status_code == 422

        # Explicit null on non-nullable fields -> 422
        assert (
            await client.patch(
                "/api/radars/rad_v",
                headers=_WRITE_HEADERS,
                json={"name": None},
            )
        ).status_code == 422
        assert (
            await client.patch(
                "/api/sources/src_prob/schedule",
                headers=_WRITE_HEADERS,
                json={"schedule_enabled": None},
            )
        ).status_code == 422

        # Out-of-bounds or bool interval -> 422
        assert (
            await client.patch(
                "/api/sources/src_prob/schedule",
                headers=_WRITE_HEADERS,
                json={"schedule_interval_s": 59},
            )
        ).status_code == 422
        assert (
            await client.patch(
                "/api/sources/src_prob/schedule",
                headers=_WRITE_HEADERS,
                json={"schedule_interval_s": True},
            )
        ).status_code == 422

        # Multiline feedback note -> 422
        assert (
            await client.post(
                "/api/feedback",
                headers=_WRITE_HEADERS,
                json={
                    "source_id": "src_prob",
                    "record_key": "k1",
                    "vote": "up",
                    "note": "line1\nline2",
                },
            )
        ).status_code == 422

        # Empty body b"" with JSON Content-Type works on read-all
        empty_read_all = await client.post(
            "/api/alerts/read-all",
            headers=_WRITE_HEADERS,
            content=b"",
        )
        assert empty_read_all.status_code == 200
        # Extra unexpected key rejected with 422
        assert (
            await client.post(
                "/api/alerts/read-all",
                headers=_WRITE_HEADERS,
                json={"unexpected": True},
            )
        ).status_code == 422


async def test_create_app_preserves_forbidden_llm_on_analyst_and_raises_on_changed_run(
    tmp_path: Path,
) -> None:
    """C6: create_app(llm=ForbiddenLLM()) wires ForbiddenLLM to AnalystService (not None)."""
    now = datetime.now(UTC)

    # Cannot specify both analyst_service and analyst_llm.
    dummy_db = Database(tmp_path / "dummy.db")
    with pytest.raises(ValueError, match="analyst_service and analyst_llm"):
        create_app(
            db_path=tmp_path / "conflict.db",
            analyst_service=AnalystService(db=dummy_db, llm=None),
            analyst_llm=None,
        )

    app = create_app(db_path=tmp_path / "forbidden_wiring.db", llm=ForbiddenLLM())

    # Startup sweep and baseline/unchanged runs execute with 0 LLM calls under ForbiddenLLM.
    with pytest.raises(AssertionError):
        async with _lifespan_client(app):
            assert app.state.llm_configured is False
            assert isinstance(app.state.analyst_service._llm, ForbiddenLLM)
            db: Database = app.state.db
            fetcher = _MutableFetcher(default_html=_HTML_V1)
            orchestrator = SourceRunOrchestrator(
                db=db,
                fetcher=fetcher,
                snapshot_store=app.state.snapshot_store,
                sandbox_runner=app.state.sandbox_runner,
                event_publisher=app.state.event_bus,
                llm=app.state.llm,
                analyst_service=app.state.analyst_service,
            )

            await db.run(
                lambda conn: _seed_scripted_source(
                    conn,
                    source_id="src_f",
                    name="Forbidden Source",
                    seed_url="http://127.0.0.1:8765/f",
                    now=now,
                )
            )
            # Baseline + unchanged run: 0 LLM calls, wait_idle() succeeds cleanly.
            assert (await orchestrator.run_source("src_f")).status == "ok"
            assert (await orchestrator.run_source("src_f")).status == "ok"
            await app.state.analyst_service.wait_idle()

            # Changed run wakes AnalystService -> ForbiddenLLM raises AssertionError!
            fetcher.default_html = _HTML_V2
            assert (await orchestrator.run_source("src_f")).status == "ok"
            with pytest.raises(AssertionError):
                await app.state.analyst_service.wait_idle()

            # Trigger another changed run right before exiting lifespan -> shutdown propagates!
            fetcher.default_html = _HTML_V1
            assert (await orchestrator.run_source("src_f")).status == "ok"
            await asyncio.sleep(0.05)


async def test_feedback_rejects_cross_source_brief_and_mismatched_or_null_key_event(
    tmp_path: Path,
) -> None:
    """D5: POST /api/feedback validates brief_id belongs to source and event_id matches record."""
    now = datetime.now(UTC)
    app = create_app(db_path=tmp_path / "fb_validation.db", llm=ForbiddenLLM())

    async with _lifespan_client(app) as client:
        db: Database = app.state.db

        def _seed(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_fb",
                    name="FB Radar",
                    description="",
                    status="active",
                    created_at=now,
                    updated_at=now,
                ),
            )
            _seed_scripted_source(
                conn,
                source_id="src_1",
                name="Source 1",
                seed_url="http://127.0.0.1:8765/1",
                now=now,
                radar_id="rad_fb",
            )
            _seed_scripted_source(
                conn,
                source_id="src_2",
                name="Source 2",
                seed_url="http://127.0.0.1:8765/2",
                now=now,
                radar_id="rad_fb",
            )
            for sid, key in (("src_1", "rec-1"), ("src_1", "rec-other"), ("src_2", "rec-2")):
                RecordRepository.insert(
                    conn,
                    sid,
                    Record(
                        record_key=key,
                        data={"id": key, "title": f"Title {key}"},
                        status="active",
                        first_seen=now,
                        last_seen=now,
                    ),
                )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_fb1",
                    source_id="src_1",
                    spec_version=1,
                    status="ok",
                    started_at=now,
                    finished_at=now,
                    duration_ms=5.0,
                    records_extracted=2,
                    changes_detected=1,
                ),
            )
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id="evt_rec_other",
                    source_id="src_1",
                    run_id="run_fb1",
                    record_key="rec-other",
                    kind="new",
                    changed_fields=[],
                    created_at=now,
                ),
            )
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id="evt_incident",
                    source_id="src_1",
                    run_id="run_fb1",
                    record_key=None,
                    kind="incident",
                    changed_fields=[],
                    quarantined=True,
                    created_at=now,
                ),
            )
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id="evt_match",
                    source_id="src_1",
                    run_id="run_fb1",
                    record_key="rec-1",
                    kind="new",
                    changed_fields=[],
                    created_at=now,
                ),
            )
            # Brief owned solely by src_2
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_src2_only",
                    radar_id="rad_fb",
                    source_id="src_2",
                    run_id=None,
                    headline="Source 2 brief",
                    summary="Only src_2",
                    items=[],
                    source_ids=["src_2"],
                    change_event_ids=[],
                    status="fallback_host",
                    created_at=now,
                ),
            )
            # Multi-source Radar batch brief (source_id=None, source_ids includes src_1 & src_2)
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_radar_multi",
                    radar_id="rad_fb",
                    source_id=None,
                    run_id=None,
                    headline="Combined brief",
                    summary="Includes src_1 and src_2",
                    items=[],
                    source_ids=["src_1", "src_2"],
                    change_event_ids=[],
                    status="fallback_host",
                    created_at=now,
                ),
            )

        await db.run(_seed)

        # Cross-source brief_id -> 404
        assert (
            await client.post(
                "/api/feedback",
                headers=_WRITE_HEADERS,
                json={
                    "source_id": "src_1",
                    "record_key": "rec-1",
                    "vote": "up",
                    "brief_id": "brf_src2_only",
                },
            )
        ).status_code == 404

        # Cross-record event_id (same source, different record_key) -> 404
        assert (
            await client.post(
                "/api/feedback",
                headers=_WRITE_HEADERS,
                json={
                    "source_id": "src_1",
                    "record_key": "rec-1",
                    "vote": "up",
                    "event_id": "evt_rec_other",
                },
            )
        ).status_code == 404

        # Incident event with record_key=None -> 404
        assert (
            await client.post(
                "/api/feedback",
                headers=_WRITE_HEADERS,
                json={
                    "source_id": "src_1",
                    "record_key": "rec-1",
                    "vote": "down",
                    "event_id": "evt_incident",
                },
            )
        ).status_code == 404

        # Matching event_id + multi-source batch brief containing src_1 in source_ids -> 200!
        ok_resp = await client.post(
            "/api/feedback",
            headers=_WRITE_HEADERS,
            json={
                "source_id": "src_1",
                "record_key": "rec-1",
                "vote": "up",
                "event_id": "evt_match",
                "brief_id": "brf_radar_multi",
            },
        )
        assert ok_resp.status_code == 200
        ok_dto = FeedbackDTO.model_validate(ok_resp.json())
        assert ok_dto.event_id == "evt_match"
        assert ok_dto.brief_id == "brf_radar_multi"


async def test_lifespan_shutdown_completes_downstream_cleanup_when_early_steps_fail(
    tmp_path: Path,
) -> None:
    """C9: Errors in explore_service.close() or event_bus.close_all() never skip db.close()."""
    steps: list[str] = []
    app = create_app(db_path=tmp_path / "shutdown_resilience.db", llm=ForbiddenLLM())

    with pytest.raises(AssertionError, match="explore close assertion"):
        async with _lifespan_client(app):
            orig_explore_close = app.state.explore_service.close
            orig_bus_close = app.state.event_bus.close_all
            orig_sandbox_close = app.state.sandbox_runner.close
            orig_db_close = app.state.db.close

            async def _failing_explore_close() -> None:
                steps.append("explore")
                await orig_explore_close()
                raise AssertionError("explore close assertion")

            def _failing_bus_close() -> int:
                steps.append("event_bus")
                orig_bus_close()
                raise RuntimeError("simulated bus teardown failure")

            async def _spy_sandbox_close() -> None:
                steps.append("sandbox")
                await orig_sandbox_close()

            async def _spy_db_close() -> None:
                steps.append("db")
                await orig_db_close()

            app.state.explore_service.close = _failing_explore_close
            app.state.event_bus.close_all = _failing_bus_close
            app.state.sandbox_runner.close = _spy_sandbox_close
            app.state.db.close = _spy_db_close

    assert steps == ["explore", "event_bus", "sandbox", "db"]
    assert app.state.db is None
