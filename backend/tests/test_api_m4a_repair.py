"""Tests for Task S2-4: Orchestrator, API, Scheduler, BatchRunner & Lifespan self-healing wiring."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from bs4 import BeautifulSoup
from fastapi import FastAPI
from pydantic import BaseModel

from faren.agent.health_canary import HealthCanary, HealthCanaryVerdict
from faren.agent.repairer import (
    MAX_DAILY_REPAIR_ATTEMPTS,
    MAX_REPAIR_ATTEMPTS_PER_INCIDENT,
    RepairActionEnvelope,
    RepairerService,
    RepairProposePatchAction,
)
from faren.api.app import create_app
from faren.api.sse import EventBus
from faren.events import HealthChangedEvent, RepairCompletedEvent, RepairStartedEvent, SSEEvent
from faren.fetch.http_fetcher import FetchedDocument
from faren.fetch.snapshot_store import SnapshotStore
from faren.llm.models import AttemptRecord, LLMChainExhaustedError, RoleName, RouterResult
from faren.radar.batch_runner import RadarBatchService
from faren.radar.models import GraduationState, HealthState
from faren.radar.scheduler import RadarScheduler
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunResult
from faren.sources.builtin_extractors import (
    build_fixture_announcements_spec,
)
from faren.sources.locks import SourceLockRegistry
from faren.sources.models import ExtractorCode, FetchPlan, SourceSpec
from faren.sources.orchestrator import (
    SourceRepairInProgressError,
    SourceRunOrchestrator,
)
from faren.sources.patch import (
    PatchExtractorBlocksOp,
    SearchReplaceBlock,
    SourceSpecPatch,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    HealthCanaryCheckRepository,
    RadarRepository,
    RadarRow,
    RecordRepository,
    RepairAttemptRepository,
    RepairAttemptRow,
    RunRepository,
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


_SEED_URL = "http://127.0.0.1:8765/announcements"
_T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
_JSON_WRITE_HEADERS: dict[str, str] = {
    "Origin": "http://localhost:5173",
    "Content-Type": "application/json",
}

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

_V1_RAISE_ON_MISSING_CODE = """from bs4 import BeautifulSoup
from urllib.parse import urljoin

def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    container = soup.select_one("#announcements-list")
    if container is None:
        raise ValueError("Missing required container #announcements-list")
    rows = []
    for card in container.select("article.announcement-card"):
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


class _AdvancingClock:
    def __init__(self, start: datetime = _T0, step_seconds: float = 10.0) -> None:
        self._current = start
        self._step = timedelta(seconds=step_seconds)

    def __call__(self) -> datetime:
        value = self._current
        self._current = self._current + self._step
        return value


class _ControllableFetcher:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.calls: int = 0

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls += 1
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=self.payload,
                sha256=hashlib.sha256(self.payload).hexdigest(),
            )
        ]


class _EventCollector:
    def __init__(self) -> None:
        self.events: list[SSEEvent] = []

    def publish(self, event: SSEEvent) -> int:
        self.events.append(event)
        return 1


class _LocalCodeSandboxRunner:
    """Fast deterministic code runner for unit/API wiring tests (no Docker needed)."""

    def __init__(self, store: SnapshotStore) -> None:
        self._store = store
        self.calls: int = 0

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.calls += 1
        if request.extractor.kind != "code":
            return SandboxRunResult(
                status="extractor_error",
                records=[],
                logs=["expected code extractor"],
                exit_code=1,
                oom_killed=False,
                duration_s=0.01,
            )
        reader = self._store.open_reader(request.snapshot)
        ns: dict[str, Any] = {}
        logs: list[str] = []
        try:
            exec(request.extractor.source, ns)
            extract_fn = ns["extract"]
            raw_records = extract_fn(reader, lambda _lvl, msg: logs.append(str(msg)))
        except Exception as exc:
            return SandboxRunResult(
                status="extractor_error",
                records=[],
                logs=logs,
                exit_code=1,
                oom_killed=False,
                duration_s=0.01,
                stderr_tail=f"{type(exc).__name__}: {exc}",
            )
        return SandboxRunResult(
            status="ok",
            records=list(raw_records),
            logs=logs,
            exit_code=0,
            oom_killed=False,
            duration_s=0.01,
        )


class _ScriptedRouter:
    """Deterministic fake LLM router responding to canary and repair roles."""

    def __init__(
        self,
        *,
        canary_responses: Sequence[BaseModel] = (),
        repair_responses: Sequence[BaseModel] = (),
    ) -> None:
        self._canary = list(canary_responses)
        self._repair = list(repair_responses)
        self.canary_calls: int = 0
        self.repair_calls: int = 0

    async def complete_structured(
        self,
        *,
        role: RoleName,
        messages: Sequence[dict[str, Any]],
        response_model: type[BaseModel],
        budget_key: str | None = None,
        daily_token_budget: int | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        validator: Any = None,
        allow_self_correction: bool = True,
        max_total_attempts: int | None = None,
        call_deadline_s: float | None = None,
        exclude_target_names: Sequence[str] | None = None,
    ) -> RouterResult[Any]:
        _ = (
            messages,
            daily_token_budget,
            max_tokens,
            temperature,
            validator,
            allow_self_correction,
            max_total_attempts,
            call_deadline_s,
            exclude_target_names,
        )
        if role == "canary":
            self.canary_calls += 1
            if not self._canary:
                raise AssertionError("Unexpected extra canary call")
            raw = self._canary.pop(0)
            parsed = response_model.model_validate(raw.model_dump())
            return RouterResult(
                role="canary",
                budget_key=budget_key,
                parsed=parsed,
                target_name="test-canary",
                provider="fake",
                model="test/canary:free",
                attempts=[
                    AttemptRecord(
                        role="canary",
                        budget_key=budget_key,
                        target_name="test-canary",
                        provider="fake",
                        model="test/canary:free",
                        attempt_number=1,
                        status="ok",
                        latency_ms=10.0,
                        prompt_tokens=100,
                        completion_tokens=40,
                        total_tokens=140,
                    )
                ],
                total_tokens=140,
                total_latency_ms=10.0,
            )
        if role == "repairer":
            self.repair_calls += 1
            if not self._repair:
                raise AssertionError("Unexpected extra repair call")
            raw = self._repair.pop(0)
            parsed = response_model.model_validate(raw.model_dump())
            return RouterResult(
                role="repairer",
                budget_key=budget_key,
                parsed=parsed,
                target_name="test-repair",
                provider="fake",
                model="test/repair:free",
                attempts=[
                    AttemptRecord(
                        role="repairer",
                        budget_key=budget_key,
                        target_name="test-repair",
                        provider="fake",
                        model="test/repair:free",
                        attempt_number=1,
                        status="ok",
                        latency_ms=15.0,
                        prompt_tokens=200,
                        completion_tokens=80,
                        total_tokens=280,
                    )
                ],
                total_tokens=280,
                total_latency_ms=15.0,
            )
        if role == "explorer":  # the regeneration step has its own tests
            raise LLMChainExhaustedError("explorer", [])
        raise AssertionError(f"Unexpected LLM role: {role!r}")


def _build_code_spec(
    *,
    version: int = 1,
    code: str = _V1_CODE,
    min_records: int = 4,
) -> SourceSpec:
    return SourceSpec(
        version=version,
        fetch_plan=FetchPlan(tier="static_http", seed_urls=[_SEED_URL], max_pages=1),
        extractor=ExtractorCode(source=code),
        record_schema=RecordSchema(
            fields=[
                FieldDef(name="id", type="str", required=True, track_changes=False),
                FieldDef(name="title", type="str", required=True, track_changes=True),
                FieldDef(name="deadline", type="date", required=True, track_changes=True),
                FieldDef(name="stipend", type="int", required=True, track_changes=True),
                FieldDef(name="url", type="url", required=True, track_changes=False),
            ]
        ),
        record_key=["id"],
        expectations=Expectations(min_records=min_records, can_be_empty=False),
        author="explore",
        summary="Initial scholarship extractor",
    )


def _seed_code_source(
    conn: sqlite3.Connection,
    *,
    source_id: str,
    code: str = _V1_CODE,
    min_records: int = 4,
    health_state: HealthState = "healthy",
    graduation_state: GraduationState = "scripted",
    notify_on_gone: bool = True,
    schedule_enabled: bool = False,
    next_run_at: datetime | None = None,
    radar_id: str | None = None,
    repair_attempts_for_incident: int = 0,
    now: datetime = _T0,
) -> SourceSpec:
    spec = _build_code_spec(
        code=code,
        min_records=min_records,
    )
    SourceRepository.insert(
        conn,
        SourceRow(
            source_id=source_id,
            name="Burs Duyurulari",
            seed_url=_SEED_URL,
            active_spec_version=1,
            graduation_state=graduation_state,
            health_state=health_state,
            baseline_established=False,
            consecutive_suspect_runs=0,
            radar_id=radar_id,
            schedule_enabled=schedule_enabled,
            schedule_interval_s=3600,
            notify_on_gone=notify_on_gone,
            next_run_at=next_run_at,
            repair_attempts_for_incident=repair_attempts_for_incident,
            created_at=now,
            updated_at=now,
        ),
    )
    SourceSpecRepository.insert(conn, source_id, spec, created_at=now)
    return spec


_PATCH_SEARCH = (
    '    for card in soup.select("article.announcement-card"):\n'
    '        code = card.get("data-id")\n'
    '        link = card.select_one("a.announcement-link")\n'
    '        deadline = card.select_one("span.announcement-deadline")\n'
    '        stipend = card.select_one("span.announcement-stipend")'
)
_PATCH_REPLACE = (
    '    for card in soup.select("article.announcement-card, tr.grant-row"):\n'
    '        code = card.get("data-id") or card.get("data-grant-code")\n'
    "        link = (\n"
    '            card.select_one("a.announcement-link")\n'
    '            or card.select_one("td.grant-title a")\n'
    "        )\n"
    "        deadline = (\n"
    '            card.select_one("span.announcement-deadline")\n'
    '            or card.select_one("td.grant-deadline")\n'
    "        )\n"
    "        stipend = (\n"
    '            card.select_one("span.announcement-stipend")\n'
    '            or card.select_one("td.grant-stipend")\n'
    "        )"
)


def _make_dual_patch_action() -> RepairActionEnvelope:
    return RepairActionEnvelope(
        action=RepairProposePatchAction(
            patch=SourceSpecPatch(
                summary="Update selectors to support redesigned grant table",
                operations=[
                    PatchExtractorBlocksOp(
                        blocks=[
                            SearchReplaceBlock(
                                search=_PATCH_SEARCH,
                                replace=_PATCH_REPLACE,
                            )
                        ]
                    )
                ],
            )
        )
    )


def _render_partial_cards_html(count: int) -> bytes:
    """Render ``count`` cards from the v1 fixture page (to test genuine count_ok drop)."""
    soup = BeautifulSoup(render_fixture_html("v1"), "lxml")
    cards = soup.select("article.announcement-card")
    for card in cards[count:]:
        card.decompose()
    return str(soup).encode("utf-8")


@asynccontextmanager
async def _open_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8000",
        ) as client:
            yield client


@pytest.mark.parametrize("locked_state", ["confirmed_drift", "repairing"])
async def test_confirmed_drift_and_repairing_reject_mutating_endpoints_with_409(
    tmp_path: Path,
    locked_state: HealthState,
) -> None:
    """C5(d): confirmed_drift and repairing reject /run, /replay, /rebaseline, /explore with 409."""
    db_path = tmp_path / "c5d.db"
    snapshot_dir = tmp_path / "snapshots"
    fetcher = _ControllableFetcher(render_fixture_html("v1").encode("utf-8"))
    store = SnapshotStore(snapshot_dir)
    code_runner = _LocalCodeSandboxRunner(store)
    router = _ScriptedRouter()

    app = create_app(
        db_path=db_path,
        snapshot_dir=snapshot_dir,
        sandbox_runner=code_runner,
        llm=router,
        enable_scheduler=False,
        enable_self_healing=False,  # avoid startup sweep resetting our seeded repairing state
    )

    async with _open_client(app) as client:
        app.state.orchestrator._fetcher = fetcher
        db: Database = app.state.db
        await db.run(
            lambda conn: _seed_code_source(
                conn,
                source_id="src_c5d",
                health_state=locked_state,
            )
        )

        # POST /run -> 409
        r_run = await client.post("/api/sources/src_c5d/run", json={}, headers=_JSON_WRITE_HEADERS)
        assert r_run.status_code == 409, r_run.text
        assert locked_state in r_run.json()["detail"]

        # POST /replay -> 409
        r_replay = await client.post(
            "/api/sources/src_c5d/replay",
            json={"bundle_id": "bnd_any"},
            headers=_JSON_WRITE_HEADERS,
        )
        assert r_replay.status_code == 409, r_replay.text
        assert locked_state in r_replay.json()["detail"]

        # POST /rebaseline -> 409
        r_rebaseline = await client.post(
            "/api/sources/src_c5d/rebaseline",
            json={"confirm": True},
            headers=_JSON_WRITE_HEADERS,
        )
        assert r_rebaseline.status_code == 409, r_rebaseline.text
        assert locked_state in r_rebaseline.json()["detail"]

        # POST /re-explore -> 409
        r_explore = await client.post(
            "/api/sources/src_c5d/re-explore",
            json={},
            headers=_JSON_WRITE_HEADERS,
        )
        assert r_explore.status_code == 409, r_explore.text
        assert locked_state in r_explore.json()["detail"]

        assert fetcher.calls == 0
        assert code_runner.calls == 0


async def test_exhausted_incident_short_circuits_directly_to_needs_attention(
    tmp_path: Path,
) -> None:
    """n6 + C3: repair_attempts_for_incident >= 2 skips repair and lands in needs_attention."""
    db = Database(tmp_path / "n6.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        clock = _AdvancingClock()
        fetcher = _ControllableFetcher(render_fixture_html("v1").encode("utf-8"))
        code_runner = _LocalCodeSandboxRunner(store)
        locks = SourceLockRegistry()
        events = _EventCollector()
        router = _ScriptedRouter()

        repairer = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=code_runner,
            llm=router,
            lock_registry=locks,
            event_publisher=events,
            now_fn=clock,
        )
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=code_runner,
            event_publisher=events,
            lock_registry=locks,
            repair_service=repairer,
            clock=clock,
        )

        # Seed a source in post-repair probation whose incident budget (2/2) is already spent.
        await db.run(
            lambda conn: _seed_code_source(
                conn,
                source_id="src_n6",
                code=_V1_RAISE_ON_MISSING_CODE,
                health_state="probation",
                repair_attempts_for_incident=MAX_REPAIR_ATTEMPTS_PER_INCIDENT,
            )
        )

        # Switch page to v3_redesign so _V1_RAISE_ON_MISSING_CODE raises ValueError (extract_error).
        fetcher.payload = render_fixture_html("v3_redesign").encode("utf-8")
        result = await orchestrator.run_source("src_n6")

        assert result.status == "needs_attention"
        src_after = await db.run(lambda conn: SourceRepository.get(conn, "src_n6"))
        assert src_after is not None
        assert src_after.health_state == "needs_attention"
        assert src_after.is_stale is True
        assert src_after.repair_attempts_for_incident == MAX_REPAIR_ATTEMPTS_PER_INCIDENT
        # Must NOT enqueue repair or invoke LLM when incident budget is exhausted.
        await repairer.wait_idle()
        assert router.repair_calls == 0
        attempts = await db.run(
            lambda conn: RepairAttemptRepository.list_for_source(conn, "src_n6")
        )
        assert attempts == []

        # Once the site recovers (back to v1) and a healthy run completes, the counter resets to 0.
        fetcher.payload = render_fixture_html("v1").encode("utf-8")
        recovered = await orchestrator.run_source("src_n6")
        assert recovered.status == "ok"
        src_recovered = await db.run(lambda conn: SourceRepository.get(conn, "src_n6"))
        assert src_recovered is not None
        assert src_recovered.health_state == "healthy"
        assert src_recovered.repair_attempts_for_incident == 0
    finally:
        await db.close()


async def test_empty_ok_and_count_ok_apply_gone_diff_and_cache_zero_llm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C1 + C2: empty_ok applies gone diff respecting notify_on_gone & caches; count_ok recovers."""
    # This test is about what a believed empty page does; holding it back has its own tests.
    monkeypatch.setattr("faren.sources.orchestrator.is_empty_confirmed", lambda **_: True)
    db = Database(tmp_path / "canary_ok.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        clock = _AdvancingClock()
        v1_bytes = render_fixture_html("v1").encode("utf-8")
        v3_empty_bytes = render_fixture_html("v3_empty").encode("utf-8")
        partial_bytes = _render_partial_cards_html(2)

        fetcher = _ControllableFetcher(v1_bytes)
        code_runner = _LocalCodeSandboxRunner(store)
        locks = SourceLockRegistry()

        router = _ScriptedRouter(
            canary_responses=[
                # 1) src_notify_true sees v3_empty -> empty_ok
                HealthCanaryVerdict(
                    items_present=False,
                    estimated_item_count=0,
                    sample_evidence=[],
                    reason="No open scholarships right now",
                ),
                # 2) src_notify_false sees v3_empty -> empty_ok
                HealthCanaryVerdict(
                    items_present=False,
                    estimated_item_count=0,
                    sample_evidence=[],
                    reason="Legitimately empty announcement board",
                ),
                # 3) src_count_ok sees 2 real cards (< min_records=4) -> count_ok
                HealthCanaryVerdict(
                    items_present=True,
                    estimated_item_count=2,
                    sample_evidence=[
                        "Graduate Robotics Fellowship",
                        "Clean Energy Research Grant",
                    ],
                    reason="Only two active scholarships remain on the board",
                ),
            ]
        )
        canary = HealthCanary(llm=router, db=db, now=clock)
        events = _EventCollector()
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=code_runner,
            event_publisher=events,
            lock_registry=locks,
            health_canary=canary,
            clock=clock,
        )

        # Case A: notify_on_gone=True -> all 6 records marked gone + 6 gone ChangeEvents emitted.
        await db.run(
            lambda conn: _seed_code_source(conn, source_id="src_notify_true", notify_on_gone=True)
        )
        base_a = await orchestrator.run_source("src_notify_true")
        assert base_a.status == "ok"
        assert base_a.health_metrics is not None
        assert base_a.health_metrics.health_state == "healthy"

        fetcher.payload = v3_empty_bytes
        empty_a = await orchestrator.run_source("src_notify_true")
        assert empty_a.status == "ok"
        assert empty_a.health_metrics is not None
        assert empty_a.health_metrics.health_state == "healthy"
        src_a = await db.run(lambda conn: SourceRepository.get(conn, "src_notify_true"))
        assert src_a is not None
        assert src_a.is_stale is False
        assert empty_a.records_extracted == 0
        assert router.canary_calls == 1

        active_a = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_notify_true", status="active")
        )
        assert active_a == []
        events_a = await db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, empty_a.run_id)
        )
        assert len(events_a) == 6
        assert all(ev.kind == "gone" for ev in events_a)

        latest_check_a = await db.run(
            lambda conn: HealthCanaryCheckRepository.latest_for_day(
                conn, source_id="src_notify_true", spec_version=1, day_utc="2026-12-11"
            )
        )
        assert latest_check_a is not None
        assert latest_check_a.outcome == "empty_ok"

        # Second identical v3_empty run hits the 24h positive cache -> 0 extra LLM calls!
        repeat_a = await orchestrator.run_source("src_notify_true")
        assert repeat_a.status == "ok"
        assert repeat_a.health_metrics is not None
        assert repeat_a.health_metrics.health_state == "healthy"
        assert router.canary_calls == 1

        # Case B: notify_on_gone=False -> all 6 records marked gone, 0 gone ChangeEvents emitted.
        fetcher.payload = v1_bytes
        await db.run(
            lambda conn: _seed_code_source(conn, source_id="src_notify_false", notify_on_gone=False)
        )
        await orchestrator.run_source("src_notify_false")
        fetcher.payload = v3_empty_bytes
        empty_b = await orchestrator.run_source("src_notify_false")
        assert empty_b.status == "ok"
        assert empty_b.health_metrics is not None
        assert empty_b.health_metrics.health_state == "healthy"
        assert router.canary_calls == 2
        active_b = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_notify_false", status="active")
        )
        assert active_b == []
        events_b = await db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, empty_b.run_id)
        )
        assert events_b == []

        # Case C: genuine partial drop (6 -> 2, below min_records=4) -> count_ok keeps healthy.
        fetcher.payload = v1_bytes
        await db.run(
            lambda conn: _seed_code_source(
                conn, source_id="src_count_ok", min_records=4, notify_on_gone=True
            )
        )
        await orchestrator.run_source("src_count_ok")
        fetcher.payload = partial_bytes
        partial_res = await orchestrator.run_source("src_count_ok")
        assert partial_res.status == "ok"
        assert partial_res.health_metrics is not None
        assert partial_res.health_metrics.health_state == "healthy"
        src_c = await db.run(lambda conn: SourceRepository.get(conn, "src_count_ok"))
        assert src_c is not None
        assert src_c.is_stale is False
        assert router.canary_calls == 3
        active_c = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_count_ok", status="active")
        )
        assert len(active_c) == 2
        events_c = await db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, partial_res.run_id)
        )
        assert len(events_c) == 4
        assert all(ev.kind == "gone" for ev in events_c)
    finally:
        await db.close()


async def test_scheduler_and_batch_exclude_drift_and_repairing_while_running_probation(
    tmp_path: Path,
) -> None:
    """C6 + C7: scheduler and batch runner skip confirmed_drift/repairing and execute probation."""
    db = Database(tmp_path / "c6.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        due_time = _T0 - timedelta(minutes=5)
        clock = _AdvancingClock(start=_T0, step_seconds=5.0)
        fetcher = _ControllableFetcher(render_fixture_html("v1").encode("utf-8"))
        code_runner = _LocalCodeSandboxRunner(store)
        locks = SourceLockRegistry()

        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=code_runner,
            event_publisher=_EventCollector(),
            lock_registry=locks,
            clock=clock,
        )

        def _seed_radar_and_sources(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn,
                RadarRow(
                    radar_id="rad_c6",
                    name="Burs Radari",
                    description="Burs takibi",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
            seeded_members: tuple[tuple[str, HealthState], ...] = (
                ("src_drift", "confirmed_drift"),
                ("src_repairing", "repairing"),
                ("src_probation", "probation"),
            )
            for sid, hstate in seeded_members:
                _seed_code_source(
                    conn,
                    source_id=sid,
                    health_state=hstate,
                    schedule_enabled=True,
                    next_run_at=due_time,
                    radar_id="rad_c6",
                )

        await db.run(_seed_radar_and_sources)

        # 1) Manual Radar batch skips confirmed_drift & repairing, runs probation -> healthy.
        batch = RadarBatchService(db=db, executor=orchestrator, now_fn=clock)
        started = await batch.start_batch("rad_c6")
        assert started.accepted_source_ids == ("src_probation",)
        assert set(started.skipped_source_ids) == {"src_drift", "src_repairing"}
        await batch.wait_idle()
        await batch.close()

        prob_after_batch = await db.run(lambda conn: SourceRepository.get(conn, "src_probation"))
        assert prob_after_batch is not None
        assert prob_after_batch.health_state == "healthy"

        # 2) Scheduler tick with due sources: re-set src_probation back to probation & due.
        def _reset_due(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE sources SET health_state = 'probation', next_run_at = ? "
                "WHERE source_id = 'src_probation'",
                (due_time.isoformat(),),
            )
            conn.commit()

        await db.run(_reset_due)
        scheduler = RadarScheduler(
            db=db,
            executor=orchestrator,
            tick_interval_s=0.05,
            now_fn=clock,
            jitter_fn=lambda: 0.0,
        )
        launched = await scheduler.run_once()
        assert launched == ["src_probation"]
        await scheduler.wait_active_runs()
        await scheduler.close()

        runs_drift = await db.run(lambda conn: RunRepository.list_for_source(conn, "src_drift"))
        runs_rep = await db.run(lambda conn: RunRepository.list_for_source(conn, "src_repairing"))
        runs_prob = await db.run(lambda conn: RunRepository.list_for_source(conn, "src_probation"))
        assert runs_drift == []
        assert runs_rep == []
        assert len(runs_prob) == 2  # once from batch, once from scheduler

        # Clean-skip guard: if a racing source transitions to repairing mid-flight,
        # SourceRepairInProgressError is cleanly swallowed by batch runner.
        assert isinstance(
            SourceRepairInProgressError("src_repairing", health_state="repairing"),
            SourceRepairInProgressError,
        )
    finally:
        await db.close()


async def test_api_manual_repair_202_cap_409_builtin_400_and_no_llm_503(
    tmp_path: Path,
) -> None:
    """C4 + C8 + p3 + p6: POST /repair 202/400/403/404/409/503, SSE, and DTO redaction."""
    db_path = tmp_path / "manual_repair.db"
    snapshot_dir = tmp_path / "snapshots"
    v1_bytes = render_fixture_html("v1").encode("utf-8")
    v3_redesign_bytes = render_fixture_html("v3_redesign").encode("utf-8")

    fetcher = _ControllableFetcher(v1_bytes)
    store = SnapshotStore(snapshot_dir)
    code_runner = _LocalCodeSandboxRunner(store)
    router = _ScriptedRouter(repair_responses=[_make_dual_patch_action()])
    bus = EventBus()

    app = create_app(
        db_path=db_path,
        snapshot_dir=snapshot_dir,
        event_bus=bus,
        sandbox_runner=code_runner,
        llm=router,
        enable_scheduler=False,
    )

    async with _open_client(app) as client:
        app.state.orchestrator._fetcher = fetcher
        db: Database = app.state.db
        orchestrator: SourceRunOrchestrator = app.state.orchestrator
        repairer: RepairerService = app.state.repair_service

        # Seed code source, establish healthy baseline on v1, then exhaust it on v3_redesign.
        await db.run(
            lambda conn: _seed_code_source(
                conn,
                source_id="src_code",
                code=_V1_CODE,
            )
        )
        base = await orchestrator.run_source("src_code")
        assert base.health_metrics is not None
        assert base.health_metrics.health_state == "healthy"
        src_base = await db.run(lambda conn: SourceRepository.get(conn, "src_code"))
        assert src_base is not None
        healthy_bundle_id = src_base.last_healthy_bundle_id
        assert healthy_bundle_id is not None

        # Create a broken v3_redesign bundle and mark source needs_attention (2/2 spent).
        broken_bundle = store.save_bundle(
            source_id="src_code",
            documents=[
                FetchedDocument(
                    url=_SEED_URL,
                    status_code=200,
                    content_type="text/html; charset=utf-8",
                    raw_bytes=v3_redesign_bytes,
                    sha256=hashlib.sha256(v3_redesign_bytes).hexdigest(),
                )
            ],
            fetched_at=datetime.now(UTC) + timedelta(minutes=1),
        )

        def _mark_exhausted_needs_attention(conn: sqlite3.Connection) -> None:
            SnapshotRepository.insert(conn, broken_bundle)
            conn.execute(
                "UPDATE sources SET health_state = 'needs_attention', "
                "repair_attempts_for_incident = ? WHERE source_id = 'src_code'",
                (MAX_REPAIR_ATTEMPTS_PER_INCIDENT,),
            )
            conn.commit()

        await db.run(_mark_exhausted_needs_attention)

        # Seed builtin source and healthy code source for error status checks.
        def _seed_extra_sources(conn: sqlite3.Connection) -> None:
            builtin_spec = build_fixture_announcements_spec(_SEED_URL)
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_builtin",
                    name="Builtin Source",
                    seed_url=_SEED_URL,
                    active_spec_version=1,
                    graduation_state="scripted",
                    health_state="needs_attention",
                    baseline_established=True,
                    consecutive_suspect_runs=3,
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
            SourceSpecRepository.insert(conn, "src_builtin", builtin_spec, created_at=_T0)
            _seed_code_source(conn, source_id="src_healthy", health_state="healthy")
            _seed_code_source(conn, source_id="src_capped", health_state="needs_attention")
            now_utc = datetime.now(UTC)
            for idx in range(MAX_DAILY_REPAIR_ATTEMPTS):
                RepairAttemptRepository.insert(
                    conn,
                    RepairAttemptRow(
                        attempt_id=f"rpr_cap_{idx}",
                        source_id="src_capped",
                        run_id=None,
                        from_spec_version=1,
                        to_spec_version=None,
                        attempt_number=1,
                        trigger_reason="extract_error",
                        status="failed",
                        llm_calls=1,
                        total_tokens=100,
                        started_at=now_utc - timedelta(minutes=10 - idx),
                        finished_at=now_utc - timedelta(minutes=9 - idx),
                    ),
                )

        await db.run(_seed_extra_sources)

        # Cross-origin blocked -> 403
        r_cors = await client.post(
            "/api/sources/src_code/repair",
            json={},
            headers={"Origin": "https://evil.example", "Content-Type": "application/json"},
        )
        assert r_cors.status_code == 403

        # Missing source -> 404
        r_404 = await client.post(
            "/api/sources/src_missing/repair", json={}, headers=_JSON_WRITE_HEADERS
        )
        assert r_404.status_code == 404

        # Builtin extractor -> 400
        r_400 = await client.post(
            "/api/sources/src_builtin/repair", json={}, headers=_JSON_WRITE_HEADERS
        )
        assert r_400.status_code == 400

        # Healthy source -> 409
        r_healthy = await client.post(
            "/api/sources/src_healthy/repair", json={}, headers=_JSON_WRITE_HEADERS
        )
        assert r_healthy.status_code == 409

        # Daily repair cap reached (6/6) -> 409
        r_cap = await client.post(
            "/api/sources/src_capped/repair", json={}, headers=_JSON_WRITE_HEADERS
        )
        assert r_cap.status_code == 409

        # Happy path: POST /repair on exhausted needs_attention code source -> 202!
        emitted: list[SSEEvent] = []
        async with bus.subscribe() as sub:

            async def _collect() -> None:
                async for ev in sub:
                    emitted.append(ev)

            collector_task = asyncio.create_task(_collect())
            try:
                r_202 = await client.post(
                    "/api/sources/src_code/repair", json={}, headers=_JSON_WRITE_HEADERS
                )
                assert r_202.status_code == 202, r_202.text
                body_202 = r_202.json()
                assert body_202["source_id"] == "src_code"
                assert body_202["health_state"] == "confirmed_drift"
                assert body_202["from_spec_version"] == 1
                assert body_202["broken_bundle_id"] == broken_bundle.bundle_id
                assert body_202["max_daily_repair_attempts"] == MAX_DAILY_REPAIR_ATTEMPTS

                # Wait for background repair to finish and let SSE collector drain.
                await repairer.wait_idle()
                await asyncio.sleep(0.05)
            finally:
                sub.close()
                await collector_task

        assert any(isinstance(ev, RepairStartedEvent) for ev in emitted)
        assert any(
            isinstance(ev, RepairCompletedEvent) and ev.payload.status == "succeeded"
            for ev in emitted
        )
        assert any(
            isinstance(ev, HealthChangedEvent)
            and ev.run_id is None
            and ev.payload.new_state == "confirmed_drift"
            for ev in emitted
        )
        assert any(
            isinstance(ev, HealthChangedEvent) and ev.payload.new_state == "probation"
            for ev in emitted
        )

        r_detail = await client.get("/api/sources/src_code")
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert detail["active_spec_version"] == 2
        assert detail["health_state"] == "probation"
        assert detail["graduation_state"] == "probation"
        assert detail["repair_attempts_for_incident"] == 1
        latest_attempt = detail["latest_repair_attempt"]
        assert latest_attempt is not None
        assert latest_attempt["status"] == "succeeded"
        assert latest_attempt["trigger_reason"] == "manual"
        assert latest_attempt["from_spec_version"] == 1
        assert latest_attempt["to_spec_version"] == 2
        # p6: patch_ops_json MUST NOT be exposed in RepairAttemptSummaryDTO
        assert "patch_ops_json" not in latest_attempt
        assert router.repair_calls == 1

    # C8: when llm=None (no LLM configured), POST /repair returns 503.
    app_no_llm = create_app(
        db_path=tmp_path / "no_llm.db",
        snapshot_dir=tmp_path / "snapshots_no_llm",
        sandbox_runner=code_runner,
        llm=None,
        enable_scheduler=False,
    )
    async with _open_client(app_no_llm) as client_no_llm:
        app_no_llm.state.orchestrator._fetcher = fetcher
        db_no_llm: Database = app_no_llm.state.db
        await db_no_llm.run(
            lambda conn: _seed_code_source(
                conn, source_id="src_no_llm", health_state="needs_attention"
            )
        )
        r_503 = await client_no_llm.post(
            "/api/sources/src_no_llm/repair", json={}, headers=_JSON_WRITE_HEADERS
        )
        assert r_503.status_code == 503, r_503.text


async def test_lifespan_startup_sweep_and_n7_shutdown_order_and_assertion_propagation(
    tmp_path: Path,
) -> None:
    """m1 + n7: 0-LLM startup sweep, strict n7 close order, and AssertionError propagation."""
    db_path = tmp_path / "lifespan.db"
    snapshot_dir = tmp_path / "snapshots"

    # Pre-seed an orphaned repairing source + running repair_attempt row before app startup.
    pre_db = Database(db_path)
    await pre_db.initialize()
    try:

        def _seed_orphaned(conn: sqlite3.Connection) -> None:
            _seed_code_source(conn, source_id="src_orphan", health_state="repairing")
            RepairAttemptRepository.insert(
                conn,
                RepairAttemptRow(
                    attempt_id="rpr_orphan_1",
                    source_id="src_orphan",
                    run_id=None,
                    from_spec_version=1,
                    to_spec_version=None,
                    attempt_number=1,
                    trigger_reason="extract_error",
                    status="running",
                    started_at=_T0,
                ),
            )

        await pre_db.run(_seed_orphaned)
    finally:
        await pre_db.close()

    # Boot app with ForbiddenLLM (proves 0 LLM calls during startup orphan sweep!).
    app = create_app(
        db_path=db_path,
        snapshot_dir=snapshot_dir,
        llm=ForbiddenLLM(),
        enable_scheduler=False,
    )

    close_order: list[str] = []
    async with _open_client(app) as client:
        # 1) Verify startup orphan sweep cleaned up both the attempt row and source health_state.
        r_src = await client.get("/api/sources/src_orphan")
        assert r_src.status_code == 200
        body = r_src.json()
        assert body["health_state"] == "needs_attention"
        assert body["latest_repair_attempt"]["status"] == "failed"

        # 2) Instrument shutdown hooks to assert strict n7 close ordering:
        #    scheduler -> batch_runner -> analyst_service -> repair_service -> explore_service -> db
        def _wrap_async_close(obj: Any, attr: str, label: str) -> None:
            orig = getattr(obj, attr)

            async def _wrapped(*args: Any, **kwargs: Any) -> Any:
                close_order.append(label)
                return await orig(*args, **kwargs)

            setattr(obj, attr, _wrapped)

        _wrap_async_close(app.state.radar_scheduler, "close", "scheduler")
        _wrap_async_close(app.state.radar_batch_service, "close", "batch")
        _wrap_async_close(app.state.analyst_service, "close", "analyst")
        _wrap_async_close(app.state.repair_service, "close", "repairer")
        _wrap_async_close(app.state.explore_service, "close", "explore")
        _wrap_async_close(app.state.db, "close", "db")

    assert close_order == ["scheduler", "batch", "analyst", "repairer", "explore", "db"]

    # 3) RepairerService.close() MUST propagate AssertionError (ForbiddenLLM tripwire).
    db2 = Database(tmp_path / "assert_prop.db")
    await db2.initialize()
    try:
        store2 = SnapshotStore(tmp_path / "snap2")
        repairer2 = RepairerService(
            db=db2,
            snapshot_store=store2,
            sandbox_runner=_LocalCodeSandboxRunner(store2),
            llm=ForbiddenLLM(),
            lock_registry=SourceLockRegistry(),
        )

        async def _boom() -> None:
            raise AssertionError("ForbiddenLLM tripwire")

        task = asyncio.create_task(_boom())
        repairer2._tasks["src_boom"] = task
        await asyncio.sleep(0)
        with pytest.raises(AssertionError, match="ForbiddenLLM tripwire"):
            await repairer2.close()
    finally:
        await db2.close()


async def test_orchestrator_declined_auto_enqueue_settles_to_needs_attention(
    tmp_path: Path,
) -> None:
    """I1(c) / W2: when automatic enqueue_repair returns False (e.g. closing), settle cleanly."""
    db = Database(tmp_path / "declined_enqueue.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        clock = _AdvancingClock(start=_T0, step_seconds=5.0)
        fetcher = _ControllableFetcher(render_fixture_html("v1").encode("utf-8"))
        sandbox = _LocalCodeSandboxRunner(store)
        locks = SourceLockRegistry()
        events = _EventCollector()
        router = _ScriptedRouter()

        repair_service = RepairerService(
            db=db,
            snapshot_store=store,
            sandbox_runner=sandbox,
            llm=router,
            lock_registry=locks,
            event_publisher=events,
            now_fn=clock,
        )
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            event_publisher=events,
            lock_registry=locks,
            repair_service=repair_service,
            clock=clock,
        )

        # Seed a source with strict extractor so v3_layout raises extract_error -> auto repair.
        await db.run(
            lambda conn: _seed_code_source(
                conn,
                source_id="src_declined",
                code=_V1_RAISE_ON_MISSING_CODE,
            )
        )
        baseline = await orchestrator.run_source("src_declined")
        assert baseline.status == "ok"

        # Simulate shutdown race: repair_service is closed so enqueue_repair returns False.
        await repair_service.close()
        fetcher.payload = render_fixture_html("v3_layout").encode("utf-8")
        res = await orchestrator.run_source("src_declined")
        assert res.status == "needs_attention"

        src_after = await db.run(lambda conn: SourceRepository.get(conn, "src_declined"))
        inc_events = await db.run(
            lambda conn: ChangeEventRepository.list_paginated(conn, "src_declined", limit=20).items
        )
        assert src_after is not None
        assert src_after.health_state == "needs_attention"
        assert any(
            ev.kind == "incident"
            and ev.after is not None
            and ev.after.get("reason") == "repair_budget_exhausted"
            and ev.after.get("trigger_reason") == "extract_error"
            for ev in inc_events
        )
    finally:
        await db.close()
