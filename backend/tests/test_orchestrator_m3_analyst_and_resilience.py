"""Strict TDD tests for M3 Task 4: Orchestrator Analyst integration, C1/C3/C7/C8/C9, and m1/m9."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sqlite3
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from faren.agent.analyst import AnalystLLMItem, AnalystOutputEnvelope, AnalystService
from faren.agent.canary import (
    DEFAULT_CANARY_CALL_DEADLINE_S,
    CanaryExtractionResponse,
    CanaryVerificationResult,
)
from faren.events import (
    AnalystCompletedEvent,
    DiffComputedEvent,
    EventPublisher,
    RunStartedEvent,
    SSEEvent,
)
from faren.fetch.http_fetcher import FetchedDocument, FetchError
from faren.fetch.snapshot_store import SnapshotStore
from faren.llm.models import (
    AttemptRecord,
    BudgetExceededError,
    LLMChainExhaustedError,
    ModelTarget,
    RoleName,
    RouterConfig,
    RouterResult,
)
from faren.radar.models import GraduationState, ScheduledRunExecutor, compute_next_run_at
from faren.records.models import RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunResult, SnapshotReader
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sources.builtin_extractors import (
    build_fixture_announcements_spec,
    create_default_builtin_registry,
)
from faren.sources.models import FetchPlan, SnapshotBundle, SourceSpec
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.storage.db import Database
from faren.storage.repositories import (
    AlertRepository,
    ChangeEventRepository,
    ProbationVerificationRepository,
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
from faren.testing.fixture_app import FixtureMode, render_fixture_html
from faren.testing.forbidden_llm import ForbiddenLLM

_BASE_URL = "http://127.0.0.1:8765/announcements"
_T0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)


class _ManualClock:
    """Mutable deterministic UTC clock advancing by 1 second per call."""

    def __init__(self, start: datetime = _T0) -> None:
        self.current = start

    def set(self, dt: datetime) -> None:
        self.current = dt

    def __call__(self) -> datetime:
        value = self.current
        self.current = self.current + timedelta(seconds=1)
        return value


class _HtmlFetcher:
    """Deterministic fetcher returning fixture HTML, custom HTML, or FetchError."""

    def __init__(self, mode: FixtureMode = "v1") -> None:
        self.mode: FixtureMode = mode
        self.custom_html: str | None = None
        self.error: FetchError | None = None
        self.calls: list[FetchPlan] = []

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls.append(plan)
        if self.error is not None:
            raise self.error
        html = self.custom_html if self.custom_html is not None else render_fixture_html(self.mode)
        raw = html.encode("utf-8")
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=raw,
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        ]


class _SwitchableSandboxRunner:
    """Proxy SandboxRunner that can override results (sandbox_unavailable / extractor_error)."""

    def __init__(self, delegate: BuiltinExtractorRunner) -> None:
        self._delegate = delegate
        self.override_result: SandboxRunResult | None = None

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        if self.override_result is not None:
            return self.override_result
        return await self._delegate.run(request)


class _SpyPublisher:
    """In-memory EventPublisher recording all published SSE events."""

    def __init__(self) -> None:
        self.events: list[SSEEvent] = []

    def publish(self, event: SSEEvent) -> int:
        self.events.append(event)
        return 1


class _GatedAnalystLLM:
    """Scripted Analyst LLM that optionally blocks on an Event to verify async lock release."""

    def __init__(
        self,
        *,
        gate: asyncio.Event | None = None,
        entered: asyncio.Event | None = None,
        headline: str = "Burs listesinde yeni değişiklikler",
        summary: str = "İzlenen duyurularda doğrulanmış güncellemeler saptandı.",
    ) -> None:
        self._gate = gate
        self._entered = entered
        self._headline = headline
        self._summary = summary
        self.calls: list[dict[str, Any]] = []

    async def complete_structured(
        self,
        *,
        role: RoleName,
        messages: list[dict[str, str]],
        response_model: type[BaseModel],
        budget_key: str,
        daily_token_budget: int | None = None,
        validator: Any = None,
        call_deadline_s: float = 45.0,
        exclude_target_names: frozenset[str] = frozenset(),
    ) -> RouterResult[Any]:
        _ = (response_model, daily_token_budget, validator, call_deadline_s, exclude_target_names)
        assert role == "analyst"
        self.calls.append({"role": role, "budget_key": budget_key, "messages": messages})
        if self._entered is not None:
            self._entered.set()
        if self._gate is not None:
            await self._gate.wait()

        # Return an envelope with 0 explicit items so AnalystService completes all confirmed events
        # cleanly with host-verified titles/URLs, or score the first key if present.
        parsed = AnalystOutputEnvelope(
            headline=self._headline,
            summary=self._summary,
            items=[],
        )
        attempt = AttemptRecord(
            role="analyst",
            target_name="analyst-primary",
            provider="fake",
            model="analyst/test-model:free",
            budget_key=budget_key,
            attempt_number=1,
            status="ok",
            latency_ms=12.0,
            prompt_tokens=100,
            completion_tokens=40,
        )
        return RouterResult(
            parsed=parsed,
            role="analyst",
            budget_key=budget_key,
            target_name="analyst-primary",
            provider="fake",
            model="analyst/test-model:free",
            attempts=[attempt],
            prompt_tokens=100,
            completion_tokens=40,
            total_tokens=140,
            reasoning_tokens=0,
        )


class _ScoringAnalystLLM:
    """Scripted Analyst LLM scoring one explicit item to verify full LLM-grounded briefs."""

    def __init__(self, *, source_id: str, record_key: str) -> None:
        self._source_id = source_id
        self._record_key = record_key
        self.calls: int = 0

    async def complete_structured(
        self,
        *,
        role: RoleName,
        messages: list[dict[str, str]],
        response_model: type[BaseModel],
        budget_key: str,
        daily_token_budget: int | None = None,
        validator: Any = None,
        call_deadline_s: float = 45.0,
        exclude_target_names: frozenset[str] = frozenset(),
    ) -> RouterResult[Any]:
        _ = (
            messages,
            response_model,
            daily_token_budget,
            validator,
            call_deadline_s,
            exclude_target_names,
        )
        self.calls += 1
        parsed = AnalystOutputEnvelope(
            headline="Listeden kaldırılan duyuru tespit edildi",
            summary="Takip edilen bir duyuru listeden kaldırıldı.",
            items=[
                AnalystLLMItem(
                    source_id=self._source_id,
                    record_key=self._record_key,
                    priority="medium",
                    score=0.72,
                    reason="Kayıt listeden kaldırıldı",
                )
            ],
        )
        attempt = AttemptRecord(
            role=role,
            target_name="analyst-primary",
            provider="fake",
            model="analyst/test-model:free",
            budget_key=budget_key,
            attempt_number=1,
            status="ok",
            latency_ms=8.0,
            prompt_tokens=80,
            completion_tokens=30,
        )
        return RouterResult(
            parsed=parsed,
            role=role,
            budget_key=budget_key,
            target_name="analyst-primary",
            provider="fake",
            model="analyst/test-model:free",
            attempts=[attempt],
            prompt_tokens=80,
            completion_tokens=30,
            total_tokens=110,
            reasoning_tokens=0,
        )


class _CapturingCanaryLLM:
    """Scripted Canary LLM capturing raw messages so m1 secret redaction is verifiable."""

    def __init__(
        self,
        responses: Sequence[CanaryExtractionResponse | BaseException],
    ) -> None:
        self._responses = list(responses)
        targets = [
            ModelTarget(name="canary-a", provider="fake", model="canary/model-a:free"),
            ModelTarget(name="canary-b", provider="fake", model="canary/model-b:free"),
        ]
        self.config = RouterConfig(
            chains={
                "explorer": [targets[0]],
                "repairer": [targets[0]],
                "analyst": [targets[0]],
                "canary": targets,
            }
        )
        self.messages_seen: list[list[dict[str, str]]] = []
        self.call_count: int = 0

    async def complete_structured(
        self,
        *,
        role: RoleName,
        messages: list[dict[str, str]],
        response_model: type[BaseModel],
        budget_key: str,
        daily_token_budget: int | None = None,
        validator: Any = None,
        call_deadline_s: float = 60.0,
        exclude_target_names: frozenset[str] = frozenset(),
    ) -> RouterResult[Any]:
        _ = (response_model, daily_token_budget, validator, call_deadline_s)
        self.call_count += 1
        self.messages_seen.append(messages)
        available = [t for t in self.config.chains[role] if t.name not in exclude_target_names]
        if not available:
            raise LLMChainExhaustedError(role=role, attempts=[], last_error="all excluded")
        if not self._responses:
            raise AssertionError("_CapturingCanaryLLM ran out of responses")
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        chosen = available[0]
        attempt = AttemptRecord(
            role=role,
            target_name=chosen.name,
            provider=chosen.provider,
            model=chosen.model,
            budget_key=budget_key,
            attempt_number=1,
            status="ok",
            latency_ms=5.0,
            prompt_tokens=60,
            completion_tokens=40,
        )
        return RouterResult(
            parsed=item,
            role=role,
            budget_key=budget_key,
            target_name=chosen.name,
            provider=chosen.provider,
            model=chosen.model,
            attempts=[attempt],
            prompt_tokens=60,
            completion_tokens=40,
            total_tokens=100,
            reasoning_tokens=0,
        )


def _v1_canary_records() -> list[dict[str, Any]]:
    return [
        {
            "id": "SCH-2026-01",
            "title": "Graduate Robotics Fellowship",
            "deadline": "2026-10-15",
            "stipend": 2200,
            "url": "/announcements/SCH-2026-01",
        },
        {
            "id": "SCH-2026-02",
            "title": "Clean Energy Research Grant",
            "deadline": "2026-10-30",
            "stipend": 1500,
            "url": "/announcements/SCH-2026-02",
        },
        {
            "id": "SCH-2026-03",
            "title": "Computational Biology Scholarship",
            "deadline": "2026-11-05",
            "stipend": 1750,
            "url": "/announcements/SCH-2026-03",
        },
        {
            "id": "SCH-2026-04",
            "title": "Distributed Systems Doctoral Award",
            "deadline": "2026-11-15",
            "stipend": 2400,
            "url": "/announcements/SCH-2026-04",
        },
    ]


def _v2_canary_records() -> list[dict[str, Any]]:
    return [
        {
            "id": "SCH-2026-01",
            "title": "Graduate Robotics Fellowship",
            "deadline": "2026-10-15",
            "stipend": 2200,
            "url": "/announcements/SCH-2026-01",
        },
        {
            "id": "SCH-2026-02",
            "title": "Clean Energy Research Grant",
            "deadline": "2026-10-30",
            "stipend": 1850,
            "url": "/announcements/SCH-2026-02",
        },
        {
            "id": "SCH-2026-03",
            "title": "Computational Biology Scholarship",
            "deadline": "2026-11-05",
            "stipend": 1750,
            "url": "/announcements/SCH-2026-03",
        },
        {
            "id": "SCH-2026-07",
            "title": "Quantum Networking Fellowship",
            "deadline": "2026-12-15",
            "stipend": 2600,
            "url": "/announcements/SCH-2026-07",
        },
    ]


def _render_v1_without_sch06() -> str:
    """Render v1 HTML with only SCH-2026-06 removed (no new or changed records)."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(render_fixture_html("v1"), "lxml")
    for card in soup.select("article.announcement-card"):
        if card.get("data-id") == "SCH-2026-06":
            card.decompose()
    return str(soup)


async def _seed_radar(
    db: Database,
    radar_id: str,
    *,
    name: str,
    description: str = "Akademik burs duyuruları",
) -> RadarRow:
    row = RadarRow(
        radar_id=radar_id,
        name=name,
        description=description,
        status="active",
        created_at=_T0 - timedelta(hours=1),
        updated_at=_T0 - timedelta(hours=1),
    )
    await db.run(lambda conn: RadarRepository.insert(conn, row))
    return row


async def _seed_source(
    db: Database,
    source_id: str,
    *,
    graduation_state: GraduationState = "scripted",
    radar_id: str | None = None,
    schedule_enabled: bool = False,
    schedule_interval_s: int = 300,
    notify_on_gone: bool = False,
    probation_verified_runs: int = 0,
    probation_required_runs: int = 2,
) -> SourceSpec:
    spec = build_fixture_announcements_spec(_BASE_URL)
    created_at = _T0 - timedelta(minutes=30)

    def _insert(conn: sqlite3.Connection) -> None:
        SourceRepository.insert(
            conn,
            SourceRow(
                source_id=source_id,
                name=f"Burs Kaynağı {source_id}",
                seed_url=_BASE_URL,
                active_spec_version=1,
                graduation_state=graduation_state,
                health_state="healthy",
                baseline_established=False,
                consecutive_suspect_runs=0,
                schema_locked=True,
                probation_verified_runs=probation_verified_runs,
                probation_required_runs=probation_required_runs,
                radar_id=radar_id,
                schedule_enabled=schedule_enabled,
                schedule_interval_s=schedule_interval_s,
                next_run_at=_T0 if schedule_enabled else None,
                consecutive_fetch_errors=0,
                notify_on_gone=notify_on_gone,
                created_at=created_at,
                updated_at=created_at,
            ),
        )
        SourceSpecRepository.insert(conn, source_id, spec, created_at=created_at)

    await db.run(_insert)
    return spec


async def test_c7_per_source_notify_on_gone_and_constructor_contracts(tmp_path: Path) -> None:
    """C7: global alert_on_gone removed; source.notify_on_gone gates gone events & Analyst wakeup."""  # noqa: E501
    db = Database(tmp_path / "c7.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _SpyPublisher()
        clock = _ManualClock()

        # Removed global alert_on_gone kwarg MUST fail with TypeError.
        with pytest.raises(TypeError):
            SourceRunOrchestrator(
                db=db,
                fetcher=fetcher,
                snapshot_store=store,
                sandbox_runner=runner,
                event_publisher=spy,
                alert_on_gone=True,  # type: ignore[call-arg]
            )

        # Validation of max_daily_inconclusive_canary_retries and secrets.
        for bad_cap in (True, False, 0, -2, "3"):
            with pytest.raises(ValueError, match="max_daily_inconclusive_canary_retries"):
                SourceRunOrchestrator(
                    db=db,
                    fetcher=fetcher,
                    snapshot_store=store,
                    sandbox_runner=runner,
                    event_publisher=spy,
                    max_daily_inconclusive_canary_retries=bad_cap,  # type: ignore[arg-type]
                )
        with pytest.raises(TypeError, match="secrets"):
            SourceRunOrchestrator(
                db=db,
                fetcher=fetcher,
                snapshot_store=store,
                sandbox_runner=runner,
                event_publisher=spy,
                secrets="bare-secret-str",
            )

        await _seed_source(db, "src_gone_test", notify_on_gone=False)

        forbidden_analyst = AnalystService(
            db=db,
            llm=ForbiddenLLM(),
            event_publisher=spy,
            now_fn=clock,
        )
        orch_forbidden = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            analyst_service=forbidden_analyst,
            clock=clock,
        )
        # Structural & static ScheduledRunExecutor protocol check.
        assert isinstance(orch_forbidden, ScheduledRunExecutor)
        executor: ScheduledRunExecutor = orch_forbidden
        assert executor.get_source_lock("src_gone_test") is orch_forbidden.get_source_lock(
            "src_gone_test"
        )

        # (1) Baseline v1 -> 0 LLM, 0 briefs, 0 alerts.
        r1 = await orch_forbidden.run_source("src_gone_test")
        assert r1.status == "ok" and r1.changes_detected == 0
        await forbidden_analyst.wait_idle()

        # (2) Unchanged v1 -> 0 LLM, 0 briefs, 0 alerts.
        r2 = await orch_forbidden.run_source("src_gone_test")
        assert r2.status == "ok" and r2.changes_detected == 0
        await forbidden_analyst.wait_idle()

        # (3) Only SCH-2026-06 gone while notify_on_gone=False -> 0 LLM, 0 events, 0 briefs/alerts!
        fetcher.custom_html = _render_v1_without_sch06()
        r3 = await orch_forbidden.run_source("src_gone_test")
        assert r3.status == "ok"
        assert r3.changes_detected == 0
        await forbidden_analyst.wait_idle()
        assert await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r3.run_id)) == []
        briefs_page, _ = await db.run(
            lambda conn: RadarBriefRepository.list_page(conn, source_id="src_gone_test")
        )
        assert briefs_page == []
        alerts_page, _ = await db.run(lambda conn: AlertRepository.list_page(conn))
        assert alerts_page == []

        # Restore v1 (SCH-2026-06 reappears) without Analyst, then flip notify_on_gone=True.
        fetcher.custom_html = None
        fetcher.mode = "v1"
        orch_plain = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        await orch_plain.run_source("src_gone_test")
        await db.run(
            lambda conn: SourceRepository.update_schedule(
                conn,
                "src_gone_test",
                notify_on_gone=True,
                now=clock(),
            )
        )

        # (4) SCH-2026-06 gone with notify_on_gone=True -> emits gone event & wakes Analyst!
        scoring_llm = _ScoringAnalystLLM(source_id="src_gone_test", record_key="SCH-2026-06")
        live_analyst = AnalystService(
            db=db,
            llm=scoring_llm,
            event_publisher=spy,
            now_fn=clock,
        )
        orch_live = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            analyst_service=live_analyst,
            clock=clock,
        )
        fetcher.custom_html = _render_v1_without_sch06()
        r4 = await orch_live.run_source("src_gone_test")
        assert r4.status == "ok"
        assert r4.changes_detected == 1
        await live_analyst.wait_idle()

        evts4 = await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r4.run_id))
        assert len(evts4) == 1
        assert evts4[0].kind == "gone"
        assert evts4[0].record_key == "SCH-2026-06"
        assert scoring_llm.calls == 1

        brief4 = await db.run(lambda conn: RadarBriefRepository.get_by_run_id(conn, r4.run_id))
        assert brief4 is not None
        assert brief4.status == "ok"
        assert brief4.llm_calls == 1
        alerts_after, _ = await db.run(lambda conn: AlertRepository.list_page(conn))
        assert len(alerts_after) == 1
        assert alerts_after[0].brief_id == brief4.brief_id

        await forbidden_analyst.close()
        await live_analyst.close()
        runner.close(wait=True)
    finally:
        await db.close()


async def test_c3_n2_c9_crash_safe_async_analyst_lock_release_dynamic_radar_id_and_defer(
    tmp_path: Path,
) -> None:
    """C3/n2/C9: Stage 5 commits pending brief, releases lock before slow Analyst, tracks radar_id."""  # noqa: E501
    db = Database(tmp_path / "c3_c9.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _SpyPublisher()
        clock = _ManualClock()

        await _seed_radar(db, "rad_alpha", name="Alfa Burs Radarı")
        await _seed_radar(db, "rad_beta", name="Beta Burs Radarı")
        await _seed_source(db, "src_radar_dyn", radar_id="rad_alpha")

        entered = asyncio.Event()
        gate = asyncio.Event()
        slow_llm = _GatedAnalystLLM(gate=gate, entered=entered)
        analyst = AnalystService(
            db=db,
            llm=slow_llm,
            event_publisher=spy,
            now_fn=clock,
        )
        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            analyst_service=analyst,
            clock=clock,
        )

        # (1) Baseline run triggered by scheduler -> trigger="scheduled", all SSE carry rad_alpha.
        r_base = await orch.run_source("src_radar_dyn", trigger="scheduled")
        assert r_base.status == "ok"
        assert r_base.changes_detected == 0
        assert len(spy.events) == 5
        assert isinstance(spy.events[0], RunStartedEvent)
        assert spy.events[0].payload.trigger == "scheduled"
        assert all(evt.radar_id == "rad_alpha" for evt in spy.events)
        assert (
            await db.run(lambda conn: RadarBriefRepository.get_by_run_id(conn, r_base.run_id))
            is None
        )  # noqa: E501

        # (2) Changed run (v1 -> v2) MUST commit pending brief, release lock, and return BEFORE
        # slow Analyst LLM unblocks!
        spy.events.clear()
        fetcher.mode = "v2"
        r_v2 = await orch.run_source("src_radar_dyn", trigger="manual")
        assert r_v2.status == "ok"
        assert r_v2.changes_detected == 3

        # Lock is ALREADY released while slow Analyst mock is blocked!
        assert not orch.get_source_lock("src_radar_dyn").locked()

        # Pending brief is ALREADY committed in SQLite!
        pending_brief = await db.run(
            lambda conn: RadarBriefRepository.get_by_run_id(conn, r_v2.run_id)
        )
        assert pending_brief is not None
        assert pending_brief.status == "pending"
        assert pending_brief.radar_id == "rad_alpha"
        assert pending_brief.source_id == "src_radar_dyn"

        # Wait until background Analyst task actually enters LLM call, confirm still not finalized.
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        assert not orch.get_source_lock("src_radar_dyn").locked()

        # Unblock Analyst -> finalizes brief + alert + analyst.completed(radar_id=rad_alpha).
        gate.set()
        await analyst.wait_idle()

        finalized = await db.run(lambda conn: RadarBriefRepository.get_by_run_id(conn, r_v2.run_id))
        assert finalized is not None
        assert finalized.status == "ok"
        assert finalized.radar_id == "rad_alpha"
        assert len(finalized.items) == 3

        alerts, _ = await db.run(lambda conn: AlertRepository.list_page(conn, radar_id="rad_alpha"))
        assert len(alerts) == 1
        assert alerts[0].brief_id == finalized.brief_id
        assert alerts[0].radar_id == "rad_alpha"
        assert len(alerts[0].links) == 3

        analyst_evts = [e for e in spy.events if isinstance(e, AnalystCompletedEvent)]
        assert len(analyst_evts) == 1
        assert analyst_evts[0].radar_id == "rad_alpha"
        assert analyst_evts[0].source_id == "src_radar_dyn"
        assert analyst_evts[0].run_id == r_v2.run_id
        assert all(evt.radar_id == "rad_alpha" for evt in spy.events)

        # (3) Reassign source dynamically to rad_beta + run with defer_analyst_dispatch=True (n2):
        # MUST persist pending brief in Stage 5 tx WITHOUT scheduling Analyst finalization!
        await db.run(
            lambda conn: SourceRepository.update_schedule(
                conn,
                "src_radar_dyn",
                radar_id="rad_beta",
                now=clock(),
            )
        )
        spy.events.clear()
        calls_before_defer = len(slow_llm.calls)
        fetcher.mode = "v1"
        r_defer = await orch.run_source(
            "src_radar_dyn",
            trigger="manual",
            defer_analyst_dispatch=True,
        )
        assert r_defer.status == "ok"
        assert r_defer.changes_detected > 0
        assert all(evt.radar_id == "rad_beta" for evt in spy.events)
        assert not any(isinstance(evt, AnalystCompletedEvent) for evt in spy.events)

        # Yield event loop to prove no background Analyst task was scheduled.
        await asyncio.sleep(0.05)
        await analyst.wait_idle()
        assert len(slow_llm.calls) == calls_before_defer

        deferred_brief = await db.run(
            lambda conn: RadarBriefRepository.get_by_run_id(conn, r_defer.run_id)
        )
        assert deferred_brief is not None
        assert deferred_brief.status == "pending"
        assert deferred_brief.radar_id == "rad_beta"

        # (4) Detach from Radar (radar_id=None) -> SSE events carry radar_id=None dynamically!
        await db.run(
            lambda conn: SourceRepository.update_schedule(
                conn,
                "src_radar_dyn",
                radar_id=None,
                now=clock(),
            )
        )
        spy.events.clear()
        r_standalone = await orch.run_source(
            "src_radar_dyn",
            trigger="manual",
            defer_analyst_dispatch=True,
        )
        assert r_standalone.status == "ok"
        assert spy.events
        assert all(evt.radar_id is None for evt in spy.events)

        await analyst.close()
        runner.close(wait=True)
    finally:
        await db.close()


async def test_c8_probation_actionable_changes_create_brief_and_alert_with_probation_badge(
    tmp_path: Path,
) -> None:
    """C8: probation source with actionable diffs creates brief + Web alert with 'Doğrulama k/N'."""  # noqa: E501
    db = Database(tmp_path / "c8_badge.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _SpyPublisher()
        clock = _ManualClock()

        await _seed_source(
            db,
            "src_prob_brief",
            graduation_state="probation",
            probation_verified_runs=0,
            probation_required_runs=2,
        )

        # Run 1 (v1 baseline): Canary verified (0/2 -> 1/2), 0 changes -> 0 briefs.
        canary_llm = _CapturingCanaryLLM(
            responses=[
                CanaryExtractionResponse(records=_v1_canary_records()),
                BudgetExceededError(
                    "source:src_prob_brief",
                    used=5000,
                    reserved=0,
                    requested=200,
                    daily_limit=5000,
                ),
            ]
        )
        analyst_llm = _GatedAnalystLLM(
            headline="Doğrulama aşamasındaki kaynakta değişiklik",
            summary="Burs duyuruları güncellendi.",
        )
        analyst = AnalystService(db=db, llm=analyst_llm, event_publisher=spy, now_fn=clock)
        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=canary_llm,
            analyst_service=analyst,
            clock=clock,
        )

        r1 = await orch.run_source("src_prob_brief")
        assert r1.status == "ok" and r1.changes_detected == 0
        await analyst.wait_idle()
        assert (
            await db.run(lambda conn: RadarBriefRepository.get_by_run_id(conn, r1.run_id)) is None
        )  # noqa: E501

        # Run 2 (v2): Canary inconclusive (stays probation 1/2), diff applies -> brief + badge!
        fetcher.mode = "v2"
        r2 = await orch.run_source("src_prob_brief")
        assert r2.status == "ok" and r2.changes_detected == 3
        await analyst.wait_idle()

        brief2 = await db.run(lambda conn: RadarBriefRepository.get_by_run_id(conn, r2.run_id))
        assert brief2 is not None
        assert brief2.status == "ok"
        alerts, _ = await db.run(lambda conn: AlertRepository.list_page(conn))
        assert len(alerts) == 1
        assert alerts[0].brief_id == brief2.brief_id
        assert alerts[0].probation_badge == "Doğrulama 1/2"

        await analyst.close()
        runner.close(wait=True)
    finally:
        await db.close()


async def test_c1_n1_every_terminal_run_status_updates_schedule_outcome_and_backoff(
    tmp_path: Path,
) -> None:
    """C1/n1: ALL 6 terminal statuses update next_run_at & consecutive_fetch_errors accurately."""
    db = Database(tmp_path / "c1_schedule.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        builtin = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        runner = _SwitchableSandboxRunner(builtin)
        fetcher = _HtmlFetcher("v1")
        spy = _SpyPublisher()
        clock = _ManualClock()

        await _seed_source(
            db,
            "src_sched",
            graduation_state="scripted",
            schedule_enabled=True,
            schedule_interval_s=300,
        )
        await _seed_source(
            db,
            "src_unsched",
            graduation_state="scripted",
            schedule_enabled=False,
            schedule_interval_s=300,
        )

        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )

        # (1) ok -> consecutive_fetch_errors=0, next_run_at = finished_at + 300s
        r_ok = await orch.run_source("src_sched")
        assert r_ok.status == "ok"
        s = await db.run(lambda conn: SourceRepository.get(conn, "src_sched"))
        assert s is not None
        assert s.consecutive_fetch_errors == 0
        assert s.next_run_at == compute_next_run_at(
            r_ok.finished_at, interval_s=300, consecutive_fetch_errors=0
        )

        # (2) fetch_error #1 -> errors=1, exponential backoff = 300 * 2^1 = 600s
        fetcher.error = FetchError("http_status", _BASE_URL, "Upstream 503", status_code=503)
        r_fe1 = await orch.run_source("src_sched")
        assert r_fe1.status == "fetch_error"
        s = await db.run(lambda conn: SourceRepository.get(conn, "src_sched"))
        assert s is not None
        assert s.consecutive_fetch_errors == 1
        assert s.next_run_at == r_fe1.finished_at + timedelta(seconds=600)

        # (3) fetch_error #2 -> errors=2, exponential backoff = 300 * 2^2 = 1200s
        r_fe2 = await orch.run_source("src_sched")
        assert r_fe2.status == "fetch_error"
        s = await db.run(lambda conn: SourceRepository.get(conn, "src_sched"))
        assert s is not None
        assert s.consecutive_fetch_errors == 2
        assert s.next_run_at == r_fe2.finished_at + timedelta(seconds=1200)
        fetcher.error = None

        # (4) sandbox_unavailable -> errors UNCHANGED (still 2!), waits FULL 300s interval.
        runner.override_result = SandboxRunResult(
            status="sandbox_unavailable",
            records=[],
            exit_code=-1,
            duration_s=0.01,
            stderr_tail="Docker daemon stopped",
        )
        r_sbx = await orch.run_source("src_sched")
        assert r_sbx.status == "sandbox_unavailable"
        s = await db.run(lambda conn: SourceRepository.get(conn, "src_sched"))
        assert s is not None
        assert s.consecutive_fetch_errors == 2
        assert s.next_run_at == r_sbx.finished_at + timedelta(seconds=300)
        runner.override_result = None

        # (5) extract_error -> fetch succeeded, resets errors=0, next_run_at = finished_at + 300s
        fetcher.mode = "v3_layout"
        r_ee = await orch.run_source("src_sched")
        assert r_ee.status == "extract_error"
        s = await db.run(lambda conn: SourceRepository.get(conn, "src_sched"))
        assert s is not None
        assert s.consecutive_fetch_errors == 0
        assert s.next_run_at == r_ee.finished_at + timedelta(seconds=300)

        # (6) quarantined (v3_empty suspect #2) -> errors=0, next_run_at = finished_at + 300s
        fetcher.mode = "v3_empty"
        r_q = await orch.run_source("src_sched")
        assert r_q.status == "quarantined"
        s = await db.run(lambda conn: SourceRepository.get(conn, "src_sched"))
        assert s is not None
        assert s.consecutive_fetch_errors == 0
        assert s.next_run_at == r_q.finished_at + timedelta(seconds=300)

        # (7) needs_attention (3rd suspect) -> errors=0, next_run_at advances, excluded from due.
        r_na = await orch.run_source("src_sched")
        assert r_na.status == "needs_attention"
        s = await db.run(lambda conn: SourceRepository.get(conn, "src_sched"))
        assert s is not None
        assert s.health_state == "needs_attention"
        assert s.consecutive_fetch_errors == 0
        assert s.next_run_at == r_na.finished_at + timedelta(seconds=300)
        due_later = await db.run(
            lambda conn: SourceRepository.list_due_for_schedule(
                conn,
                now=r_na.finished_at + timedelta(hours=1),
            )
        )
        assert all(row.source_id != "src_sched" for row in due_later)

        # (8) Canary failure (probation -> quarantined) resets errors=0 & advances next_run_at!
        await _seed_source(
            db,
            "src_sched_canary_fail",
            graduation_state="probation",
            schedule_enabled=True,
            schedule_interval_s=300,
        )
        await db.run(
            lambda conn: SourceRepository.update_run_schedule_outcome(
                conn,
                "src_sched_canary_fail",
                consecutive_fetch_errors=2,
                next_run_at=_T0,
                updated_at=_T0,
            )
        )

        class _AlwaysFailCanary:
            async def verify(
                self,
                *,
                source_id: str,
                bundle: SnapshotBundle,
                reader: SnapshotReader,
                schema: RecordSchema,
                record_key: Sequence[str],
                extractor_records: Sequence[tuple[str, Mapping[str, Any]]],
                budget_key: str,
                explorer_model: str | None = None,
                call_deadline_s: float = DEFAULT_CANARY_CALL_DEADLINE_S,
                goal: str | None = None,
            ) -> CanaryVerificationResult:
                _ = (
                    source_id,
                    bundle,
                    reader,
                    schema,
                    record_key,
                    extractor_records,
                    budget_key,
                    explorer_model,
                    call_deadline_s,
                )
                return CanaryVerificationResult(
                    outcome="failed",
                    overlap_score=0.1,
                    grounded_canary_count=4,
                    detail="mismatch",
                )

        fetcher.mode = "v1"
        orch_canary_fail = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            canary_verifier=_AlwaysFailCanary(),
            clock=clock,
        )
        r_cf = await orch_canary_fail.run_source("src_sched_canary_fail")
        assert r_cf.status == "quarantined"
        s_cf = await db.run(lambda conn: SourceRepository.get(conn, "src_sched_canary_fail"))
        assert s_cf is not None
        assert s_cf.consecutive_fetch_errors == 0
        assert s_cf.next_run_at == r_cf.finished_at + timedelta(seconds=300)

        # (9) Disabled schedule keeps next_run_at=None while still tracking fetch errors.
        fetcher.error = FetchError("timeout", _BASE_URL, "Timed out")
        r_unsched_fe = await orch.run_source("src_unsched")
        assert r_unsched_fe.status == "fetch_error"
        s_un = await db.run(lambda conn: SourceRepository.get(conn, "src_unsched"))
        assert s_un is not None
        assert s_un.consecutive_fetch_errors == 1
        assert s_un.next_run_at is None
        fetcher.error = None
        r_unsched_ok = await orch.run_source("src_unsched")
        assert r_unsched_ok.status == "ok"
        s_un = await db.run(lambda conn: SourceRepository.get(conn, "src_unsched"))
        assert s_un is not None
        assert s_un.consecutive_fetch_errors == 0
        assert s_un.next_run_at is None

        builtin.close(wait=True)
    finally:
        await db.close()


async def test_m1_orchestrator_passes_secrets_to_default_canary_verifier(tmp_path: Path) -> None:
    """m1: secrets passed to SourceRunOrchestrator redact Canary prompts in run_source & replay."""
    db = Database(tmp_path / "m1_secrets.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        secret_token = "faren-super-secret-m1-canary-token-98765"
        html_with_secret = render_fixture_html("v1").replace(
            "Graduate Robotics Fellowship",
            f"Graduate Robotics Fellowship {secret_token}",
        )
        fetcher = _HtmlFetcher("v1")
        fetcher.custom_html = html_with_secret
        spy = _SpyPublisher()
        clock = _ManualClock()

        await _seed_source(
            db,
            "src_m1_secret",
            graduation_state="probation",
            probation_verified_runs=0,
            probation_required_runs=2,
        )

        canary_llm = _CapturingCanaryLLM(
            responses=[
                CanaryExtractionResponse(records=_v1_canary_records()),
                CanaryExtractionResponse(records=_v1_canary_records()),
            ]
        )
        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=canary_llm,
            secrets=(secret_token,),
            clock=clock,
        )

        # (1) Probation run_source: default CanaryVerifier receives secrets and redacts prompt.
        r1 = await orch.run_source("src_m1_secret")
        assert r1.status == "ok"
        assert canary_llm.call_count == 1
        joined_run_prompt = "\n".join(m["content"] for m in canary_llm.messages_seen[0])
        assert secret_token not in joined_run_prompt
        assert "[REDACTED]" in joined_run_prompt

        # (2) replay_source on a distinct probation source also passes secrets to CanaryVerifier!
        await _seed_source(
            db,
            "src_m1_replay",
            graduation_state="probation",
            probation_verified_runs=0,
            probation_required_runs=2,
        )
        raw = html_with_secret.encode("utf-8")
        doc = FetchedDocument(
            url=_BASE_URL,
            status_code=200,
            content_type="text/html; charset=utf-8",
            raw_bytes=raw,
            sha256=hashlib.sha256(raw).hexdigest(),
        )
        bundle = store.save_bundle("src_m1_replay", [doc], fetched_at=_T0, bundle_id="bnd_m1_rpl")
        await db.run(lambda conn: SnapshotRepository.insert(conn, bundle))

        replay_res = await orch.replay_source("src_m1_replay", "bnd_m1_rpl")
        assert replay_res.llm_calls == 1
        assert canary_llm.call_count == 2
        joined_replay_prompt = "\n".join(m["content"] for m in canary_llm.messages_seen[1])
        assert secret_token not in joined_replay_prompt
        assert "[REDACTED]" in joined_replay_prompt

        runner.close(wait=True)
    finally:
        await db.close()


async def test_m9_probation_deduplicates_repeated_unchanged_skipped_rows(tmp_path: Path) -> None:
    """m9: consecutive unchanged_skipped probation runs & replays insert only 1 row."""
    db = Database(tmp_path / "m9_dedup.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _SpyPublisher()
        clock = _ManualClock()

        await _seed_source(
            db,
            "src_m9",
            graduation_state="probation",
            probation_verified_runs=0,
            probation_required_runs=2,
        )

        canary_llm = _CapturingCanaryLLM(
            responses=[CanaryExtractionResponse(records=_v1_canary_records())]
        )
        orch_llm = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=canary_llm,
            clock=clock,
        )

        # Run 1 (v1): verified -> 1 row.
        r1 = await orch_llm.run_source("src_m9")
        assert r1.status == "ok" and r1.llm_calls == 1

        # Runs 2, 3, 4 (v1 unchanged with ForbiddenLLM): only 1 unchanged_skipped row inserted!
        orch_forbidden = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        for _ in range(3):
            res = await orch_forbidden.run_source("src_m9")
            assert res.status == "ok" and res.llm_calls == 0

        verifs = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_m9")
        )
        assert [v.outcome for v in verifs] == ["unchanged_skipped", "verified"]

        # Repeated replay_source on same verified snapshot ALSO deduplicates!
        snaps = await db.run(lambda conn: SnapshotRepository.list_for_source(conn, "src_m9"))
        assert snaps
        for _ in range(2):
            rep = await orch_forbidden.replay_source("src_m9", snaps[0].bundle_id)
            assert rep.outcome == "unchanged_skipped"

        verifs_after_replay = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_m9")
        )
        assert [v.outcome for v in verifs_after_replay] == ["unchanged_skipped", "verified"]

        runner.close(wait=True)
    finally:
        await db.close()


async def test_c8_daily_inconclusive_canary_cap_skips_4th_call_preserves_diff_and_resets_next_day(
    tmp_path: Path,
) -> None:
    """C8: 3 inconclusive Canary runs/day -> 4th skips Canary (0 LLM, no row #4), applies diff, resets next UTC day."""  # noqa: E501
    db = Database(tmp_path / "c8_cap.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _SpyPublisher()
        clock = _ManualClock(datetime(2026, 12, 10, 9, 0, 0, tzinfo=UTC))

        await _seed_source(
            db,
            "src_c8_cap",
            graduation_state="probation",
            probation_verified_runs=0,
            probation_required_runs=2,
        )

        # Step 1: Verify v1 baseline -> probation 1/2.
        v1_llm = _CapturingCanaryLLM(
            responses=[CanaryExtractionResponse(records=_v1_canary_records())]
        )
        orch_v1 = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=v1_llm,
            clock=clock,
        )
        r_base = await orch_v1.run_source("src_c8_cap")
        assert r_base.status == "ok"
        assert v1_llm.call_count == 1

        # Step 2: 3 inconclusive Canary attempts on v2 on UTC day 2026-12-10
        # (flipping back to v1 between runs so records return to v1 before each v2 diff).
        inc_llm = _CapturingCanaryLLM(
            responses=[
                BudgetExceededError(
                    "source:src_c8_cap", used=100, reserved=0, requested=10, daily_limit=100
                ),  # noqa: E501
                BudgetExceededError(
                    "source:src_c8_cap", used=100, reserved=0, requested=10, daily_limit=100
                ),  # noqa: E501
                BudgetExceededError(
                    "source:src_c8_cap", used=100, reserved=0, requested=10, daily_limit=100
                ),  # noqa: E501
            ]
        )
        orch_inc = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=inc_llm,
            clock=clock,
            max_daily_inconclusive_canary_retries=3,
        )
        orch_reset_v1 = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )

        for idx in range(3):
            fetcher.mode = "v2"
            r_inc = await orch_inc.run_source("src_c8_cap")
            assert r_inc.status == "ok"
            assert r_inc.changes_detected == 3
            assert inc_llm.call_count == idx + 1
            # Flip back to v1 (already verified -> unchanged_skipped, 0 LLM) so next v2 has diff!
            fetcher.mode = "v1"
            r_back = await orch_reset_v1.run_source("src_c8_cap")
            assert r_back.status == "ok"

        verifs_before_4th = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_c8_cap")
        )
        inconclusive_rows_before = [v for v in verifs_before_4th if v.outcome == "inconclusive"]
        assert len(inconclusive_rows_before) == 3

        # Step 3: 4th v2 run on SAME UTC day (2026-12-10) with ForbiddenLLM for Canary AND
        # AnalystService wired -> Canary skipped (0 LLM), no row #4, diff + Analyst proceed!
        analyst_llm = _GatedAnalystLLM(
            headline="Cap sonrası değişiklik özeti",
            summary="Canary günlük limiti dolu olsa da değişiklik analizi çalıştı.",
        )
        analyst = AnalystService(db=db, llm=analyst_llm, event_publisher=spy, now_fn=clock)
        orch_capped = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            analyst_service=analyst,
            clock=clock,
            max_daily_inconclusive_canary_retries=3,
        )
        fetcher.mode = "v2"
        r_4th = await orch_capped.run_source("src_c8_cap")
        assert r_4th.status == "ok"
        assert r_4th.llm_calls == 0
        assert r_4th.changes_detected == 3
        await analyst.wait_idle()

        # Verify NO 4th inconclusive row inserted, records updated to v2, AND Analyst brief created!
        verifs_after_4th = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_c8_cap")
        )
        assert len([v for v in verifs_after_4th if v.outcome == "inconclusive"]) == 3
        active_recs = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_c8_cap", status="active")
        )
        assert any(rec.record_key == "SCH-2026-07" for rec in active_recs)

        brief_4th = await db.run(
            lambda conn: RadarBriefRepository.get_by_run_id(conn, r_4th.run_id)
        )
        assert brief_4th is not None and brief_4th.status == "ok"
        alerts, _ = await db.run(lambda conn: AlertRepository.list_page(conn))
        assert len(alerts) == 1
        assert alerts[0].probation_badge == "Doğrulama 1/2"

        # Step 4: Next UTC day (2026-12-11) resets daily cap -> Canary runs & graduates to scripted!
        clock.set(datetime(2026, 12, 11, 0, 5, 0, tzinfo=UTC))
        next_day_llm = _CapturingCanaryLLM(
            responses=[CanaryExtractionResponse(records=_v2_canary_records())]
        )
        orch_next_day = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=next_day_llm,
            clock=clock,
            max_daily_inconclusive_canary_retries=3,
        )
        r_next_day = await orch_next_day.run_source("src_c8_cap")
        assert r_next_day.status == "ok"
        assert r_next_day.llm_calls == 1
        assert next_day_llm.call_count == 1
        final_src = await db.run(lambda conn: SourceRepository.get(conn, "src_c8_cap"))
        assert final_src is not None
        assert final_src.graduation_state == "scripted"
        assert final_src.probation_verified_runs == 2

        await analyst.close()
        runner.close(wait=True)
    finally:
        await db.close()


async def test_assertion_error_from_publisher_propagates_uncaught(tmp_path: Path) -> None:
    """AssertionError (e.g. ForbiddenLLM or spy assertion) is never swallowed by _safe_publish."""
    db = Database(tmp_path / "assert_prop.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        clock = _ManualClock()

        await _seed_source(db, "src_assert_pub")

        class _AssertingPublisher:
            def publish(self, event: SSEEvent) -> int:
                if isinstance(event, DiffComputedEvent):
                    raise AssertionError("synthetic spy assertion failure")
                return 1

        pub: EventPublisher = _AssertingPublisher()
        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=pub,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        with pytest.raises(AssertionError, match="synthetic spy assertion failure"):
            await orch.run_source("src_assert_pub")

        assert not orch.get_source_lock("src_assert_pub").locked()
        runner.close(wait=True)
    finally:
        await db.close()


async def test_interrupted_run_updates_schedule_next_run_at_and_preserves_fetch_errors(
    tmp_path: Path,
) -> None:
    """C1/n1: interrupted run advances next_run_at by 1 full interval & preserves fetch errors."""
    db = Database(tmp_path / "interrupted_sched.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        builtin = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _SpyPublisher()
        clock = _ManualClock()

        await _seed_source(
            db,
            "src_int_sched",
            schedule_enabled=True,
            schedule_interval_s=300,
        )
        await _seed_source(
            db,
            "src_int_unsched",
            schedule_enabled=False,
            schedule_interval_s=300,
        )
        # Seed pre-existing consecutive_fetch_errors=2 and a past next_run_at on both sources.
        past_due = _T0 - timedelta(minutes=10)
        await db.run(
            lambda conn: SourceRepository.update_run_schedule_outcome(
                conn,
                "src_int_sched",
                consecutive_fetch_errors=2,
                next_run_at=past_due,
                updated_at=_T0,
            )
        )
        await db.run(
            lambda conn: SourceRepository.update_run_schedule_outcome(
                conn,
                "src_int_unsched",
                consecutive_fetch_errors=2,
                next_run_at=None,
                updated_at=_T0,
            )
        )

        class _CrashingSandboxRunner:
            async def run(self, request: SandboxRequest) -> SandboxRunResult:
                _ = request
                raise RuntimeError("unexpected sandbox transport failure")

        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=_CrashingSandboxRunner(),
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )

        with pytest.raises(RuntimeError, match="unexpected sandbox transport failure"):
            await orch.run_source("src_int_sched")

        run_row = await db.run(lambda conn: RunRepository.latest_for_source(conn, "src_int_sched"))
        assert run_row is not None
        assert run_row.status == "interrupted"
        assert run_row.finished_at is not None

        src_after = await db.run(lambda conn: SourceRepository.get(conn, "src_int_sched"))
        assert src_after is not None
        assert src_after.consecutive_fetch_errors == 2
        assert src_after.next_run_at == run_row.finished_at + timedelta(seconds=300)
        assert not orch.get_source_lock("src_int_sched").locked()

        # Disabled schedule keeps next_run_at=None while preserving consecutive_fetch_errors=2.
        with pytest.raises(RuntimeError, match="unexpected sandbox transport failure"):
            await orch.run_source("src_int_unsched")

        unsched_after = await db.run(lambda conn: SourceRepository.get(conn, "src_int_unsched"))
        assert unsched_after is not None
        assert unsched_after.consecutive_fetch_errors == 2
        assert unsched_after.next_run_at is None

        builtin.close(wait=True)
    finally:
        await db.close()


async def test_schedule_finalize_brief_runtime_error_logged_and_assertion_error_propagates(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Post-lock schedule_finalize_brief RuntimeError is logged safely; AssertionError raises."""
    db = Database(tmp_path / "sched_dispatch_err.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _SpyPublisher()
        clock = _ManualClock()

        await _seed_source(db, "src_dispatch_err")

        # Establish baseline v1 cleanly.
        orch_plain = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        r_base = await orch_plain.run_source("src_dispatch_err")
        assert r_base.status == "ok"

        # (1) Closed AnalystService raises RuntimeError on schedule_finalize_brief ->
        # logged as warning, RunResult still returned, pending brief stays committed in SQLite!
        closed_analyst = AnalystService(
            db=db,
            llm=ForbiddenLLM(),
            event_publisher=spy,
            now_fn=clock,
        )
        await closed_analyst.close()

        orch_closed = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            analyst_service=closed_analyst,
            clock=clock,
        )
        fetcher.mode = "v2"
        with caplog.at_level(logging.WARNING, logger="faren.sources.orchestrator"):
            r_v2 = await orch_closed.run_source("src_dispatch_err")

        assert r_v2.status == "ok"
        assert r_v2.changes_detected == 3
        assert not orch_closed.get_source_lock("src_dispatch_err").locked()
        assert any(
            "Failed to schedule background Analyst finalization" in rec.message
            for rec in caplog.records
        )
        pending_v2 = await db.run(
            lambda conn: RadarBriefRepository.get_by_run_id(conn, r_v2.run_id)
        )
        assert pending_v2 is not None
        assert pending_v2.status == "pending"

        # (2) AssertionError from schedule_finalize_brief propagates uncaught!
        class _AssertingAnalyst(AnalystService):
            def schedule_finalize_brief(self, brief_id: str) -> asyncio.Task[Any]:
                _ = brief_id
                raise AssertionError("forbidden dispatch assertion")

        asserting_analyst = _AssertingAnalyst(
            db=db,
            llm=ForbiddenLLM(),
            event_publisher=spy,
            now_fn=clock,
        )
        orch_assert = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            analyst_service=asserting_analyst,
            clock=clock,
        )
        fetcher.mode = "v1"
        with pytest.raises(AssertionError, match="forbidden dispatch assertion"):
            await orch_assert.run_source("src_dispatch_err")

        assert not orch_assert.get_source_lock("src_dispatch_err").locked()
        latest_run = await db.run(
            lambda conn: RunRepository.latest_for_source(conn, "src_dispatch_err")
        )
        assert latest_run is not None and latest_run.status == "ok"
        pending_latest = await db.run(
            lambda conn: RadarBriefRepository.get_by_run_id(conn, latest_run.run_id)
        )
        assert pending_latest is not None and pending_latest.status == "pending"

        await asserting_analyst.close()
        runner.close(wait=True)
    finally:
        await db.close()


async def test_concurrent_mid_run_m3_source_edits_preserved_on_stage5_commit(
    tmp_path: Path,
) -> None:
    """Concurrent edits to schedule_enabled/interval/radar_id/notify_on_gone survive Stage 5."""
    db = Database(tmp_path / "mid_run_m3_edits.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        spy = _SpyPublisher()
        clock = _ManualClock()

        await _seed_radar(db, "rad_mid_edit", name="Mid-Run Radar")
        await _seed_source(
            db,
            "src_mid_edit",
            radar_id=None,
            schedule_enabled=False,
            schedule_interval_s=300,
            notify_on_gone=False,
        )

        # Establish baseline v1 first.
        base_fetcher = _HtmlFetcher("v1")
        orch_base = SourceRunOrchestrator(
            db=db,
            fetcher=base_fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        r_base = await orch_base.run_source("src_mid_edit")
        assert r_base.status == "ok"

        async def _apply_mid_run_edits() -> None:
            await db.run(
                lambda conn: SourceRepository.update_schedule(
                    conn,
                    "src_mid_edit",
                    schedule_enabled=True,
                    schedule_interval_s=900,
                    radar_id="rad_mid_edit",
                    notify_on_gone=True,
                    now=clock(),
                )
            )

        class _HookedFetcher:
            def __init__(self, on_fetch: Callable[[], Awaitable[None]]) -> None:
                self._on_fetch = on_fetch

            async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
                await self._on_fetch()
                raw = _render_v1_without_sch06().encode("utf-8")
                return [
                    FetchedDocument(
                        url=plan.seed_urls[0],
                        status_code=200,
                        content_type="text/html; charset=utf-8",
                        raw_bytes=raw,
                        sha256=hashlib.sha256(raw).hexdigest(),
                    )
                ]

        spy.events.clear()
        orch_hooked = SourceRunOrchestrator(
            db=db,
            fetcher=_HookedFetcher(_apply_mid_run_edits),
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        r_edit = await orch_hooked.run_source("src_mid_edit")
        assert r_edit.status == "ok"

        # Stage 5 re-read fresh SourceRow -> observed notify_on_gone=True, emitted 1 gone event!
        assert r_edit.changes_detected == 1
        evts = await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r_edit.run_id))
        assert len(evts) == 1 and evts[0].kind == "gone"

        # All mid-run M3 field edits survived Stage 5 AND next_run_at used the 900s interval!
        src_after = await db.run(lambda conn: SourceRepository.get(conn, "src_mid_edit"))
        assert src_after is not None
        assert src_after.schedule_enabled is True
        assert src_after.schedule_interval_s == 900
        assert src_after.radar_id == "rad_mid_edit"
        assert src_after.notify_on_gone is True
        assert src_after.next_run_at == r_edit.finished_at + timedelta(seconds=900)

        # Stage 3+ SSE events dynamically reflect the newly assigned radar_id!
        post_fetch_events = [evt for evt in spy.events if not isinstance(evt, RunStartedEvent)]
        assert post_fetch_events
        assert all(evt.radar_id == "rad_mid_edit" for evt in post_fetch_events)

        runner.close(wait=True)
    finally:
        await db.close()
