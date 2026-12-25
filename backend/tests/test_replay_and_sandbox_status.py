"""TDD tests for verification-only replay, dedicated sandbox_unavailable status, and 5a polish."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, get_args

import httpx
import pytest
from bs4 import BeautifulSoup
from pydantic import BaseModel, ValidationError

import faren.api.events_models as api_events_models
import faren.events as domain_events
from faren.agent.canary import (
    DEFAULT_CANARY_CALL_DEADLINE_S,
    CanaryDiffRow,
    CanaryExtractionResponse,
    CanaryVerificationResult,
)
from faren.api.app import create_app
from faren.events import (
    DiffComputedEvent,
    ExtractCompletedEvent,
    FetchCompletedEvent,
    GraduationChangedEvent,
    HealthChangedEvent,
    RunFinishedEvent,
    RunStartedEvent,
    SSEEvent,
)
from faren.fetch.http_fetcher import FetchedDocument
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
from faren.radar.models import ChangeEvent, GraduationState, HealthState
from faren.records.models import Record, RecordSchema
from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxRequest,
    SandboxRunResult,
    SnapshotReader,
)
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sandbox.docker_config import build_container_name
from faren.sources import (
    ReplayVerificationResult as SourcesReplayVerificationResult,
)
from faren.sources import (
    SnapshotNotFoundError as SourcesSnapshotNotFoundError,
)
from faren.sources.builtin_extractors import (
    build_fixture_announcements_spec,
    create_default_builtin_registry,
)
from faren.sources.models import FetchPlan, SnapshotBundle, SourceSpec
from faren.sources.orchestrator import (
    ReplayVerificationResult,
    RunAlreadyInProgressError,
    SnapshotNotFoundError,
    SourceNotFoundError,
    SourceNotReadyError,
    SourceRunOrchestrator,
)
from faren.sources.probation import (
    ProbationOutcome as ProbationModuleOutcome,
)
from faren.sources.probation import (
    ReplayVerificationResult as ProbationReplayVerificationResult,
)
from faren.sources.probation import (
    SnapshotNotFoundError as ProbationSnapshotNotFoundError,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    ExploreSessionRepository,
    ExploreSessionRow,
    ProbationOutcome,
    ProbationVerificationRepository,
    RecordRepository,
    RunRepository,
    RunRow,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.fixture_app import FixtureMode, render_fixture_html
from faren.testing.forbidden_llm import ForbiddenLLM

_BASE_URL = "http://127.0.0.1:8765/announcements"
_T0 = datetime(2026, 12, 10, 15, 0, 0, tzinfo=UTC)


class _AdvancingClock:
    """Deterministic monotonic UTC clock advancing 1 second per read."""

    def __init__(self, start: datetime = _T0, step_seconds: float = 1.0) -> None:
        self._current = start
        self._step = timedelta(seconds=step_seconds)

    def __call__(self) -> datetime:
        value = self._current
        self._current = self._current + self._step
        return value


class _ForbiddenFetcher:
    """Fetcher double asserting zero HTTP fetches occur during replay_source."""

    def __init__(self) -> None:
        self.calls: list[FetchPlan] = []

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls.append(plan)
        raise AssertionError("HTTP fetch MUST NEVER be invoked during verification-only replay")


class _HtmlFetcher:
    """Deterministic fetcher returning fixture HTML."""

    def __init__(self, mode: FixtureMode = "v1") -> None:
        self.mode: FixtureMode = mode
        self.calls: list[FetchPlan] = []

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls.append(plan)
        raw = render_fixture_html(self.mode).encode("utf-8")
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=raw,
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        ]


class _StaticSandboxRunner:
    """Fake SandboxRunner returning a caller-controlled result and recording requests."""

    def __init__(self, result: SandboxRunResult) -> None:
        self.result = result
        self.requests: list[SandboxRequest] = []

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        return self.result


def _render_v1_with_html_and_views_churn() -> str:
    """Render v1 HTML with comment churn, volatile views_text churn, and reversed cards."""
    soup = BeautifulSoup(render_fixture_html("v1"), "lxml")
    section = soup.select_one("section#announcements-list")
    assert section is not None
    cards = list(section.select("article.announcement-card"))
    for idx, card in enumerate(cards):
        views = card.select_one("span.announcement-views")
        assert views is not None
        views.string = f"{555 + idx * 11} views (replayed)"
    section.clear()
    for card in reversed(cards):
        section.append(card)
    return str(soup).replace("<main>", "<main><!-- replay_churn_token=abc123 -->", 1)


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


def _v1b_canary_records() -> list[dict[str, Any]]:
    return [
        {
            "id": "SCH-2026-11",
            "title": "Oceanographic Telemetry Fellowship",
            "deadline": "2026-12-20",
            "stipend": 1900,
            "url": "/announcements/SCH-2026-11",
        },
        {
            "id": "SCH-2026-12",
            "title": "Precision Agriculture Research Grant",
            "deadline": "2026-12-28",
            "stipend": 2100,
            "url": "/announcements/SCH-2026-12",
        },
        {
            "id": "SCH-2026-13",
            "title": "Photonic Computing Scholarship",
            "deadline": "2027-01-05",
            "stipend": 2300,
            "url": "/announcements/SCH-2026-13",
        },
        {
            "id": "SCH-2026-14",
            "title": "Geothermal Systems Doctoral Award",
            "deadline": "2027-01-15",
            "stipend": 2550,
            "url": "/announcements/SCH-2026-14",
        },
    ]


class _ScriptedCanaryLLM:
    """Fake LLMRouter stand-in driving real CanaryVerifier without network calls."""

    def __init__(
        self,
        responses: Sequence[CanaryExtractionResponse | BaseException],
        *,
        tokens_per_call: int = 180,
    ) -> None:
        self._responses = list(responses)
        self._tokens_per_call = tokens_per_call
        targets = [
            ModelTarget(name="canary-primary", provider="fake", model="canary/model-a:free"),
            ModelTarget(name="canary-backup", provider="fake", model="canary/model-b:free"),
        ]
        self.config = RouterConfig(
            chains={
                "explorer": [targets[0]],
                "repairer": [targets[0]],
                "analyst": [targets[0]],
                "canary": targets,
            }
        )
        self.invocations: list[dict[str, Any]] = []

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
        _ = (response_model, daily_token_budget, validator, call_deadline_s, messages)
        available = [t for t in self.config.chains[role] if t.name not in exclude_target_names]
        self.invocations.append(
            {
                "role": role,
                "budget_key": budget_key,
                "exclude_target_names": exclude_target_names,
                "selected_target": available[0].name if available else None,
            }
        )
        if not available:
            raise LLMChainExhaustedError(role=role, attempts=[], last_error="all excluded")
        if not self._responses:
            raise AssertionError("_ScriptedCanaryLLM ran out of scripted responses")
        next_item = self._responses.pop(0)
        if isinstance(next_item, BaseException):
            raise next_item
        chosen = available[0]
        attempt = AttemptRecord(
            role=role,
            target_name=chosen.name,
            provider=chosen.provider,
            model=chosen.model,
            budget_key=budget_key,
            attempt_number=1,
            status="ok",
            latency_ms=10.0,
            prompt_tokens=self._tokens_per_call // 2,
            completion_tokens=self._tokens_per_call - (self._tokens_per_call // 2),
        )
        return RouterResult(
            parsed=next_item,
            role=role,
            budget_key=budget_key,
            target_name=chosen.name,
            provider=chosen.provider,
            model=chosen.model,
            attempts=[attempt],
            prompt_tokens=attempt.prompt_tokens,
            completion_tokens=attempt.completion_tokens,
            total_tokens=self._tokens_per_call,
            reasoning_tokens=0,
        )


class _CommitSpyPublisher:
    """Spy EventPublisher verifying commit-before-publish on disk for replay and runs."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self.events: list[SSEEvent] = []

    def publish(self, event: SSEEvent) -> int:
        self.events.append(event)
        conn = sqlite3.connect(f"file:{self._db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            if isinstance(event, GraduationChangedEvent):
                source = SourceRepository.get(conn, event.source_id)
                assert source is not None
                assert source.graduation_state == event.payload.new_state
                assert source.probation_verified_runs == event.payload.probation_verified_runs
                assert source.probation_required_runs == event.payload.probation_required_runs
            elif isinstance(event, RunFinishedEvent):
                run = RunRepository.get(conn, event.run_id)
                assert run is not None
                assert run.status == event.payload.status
                assert run.finished_at is not None
                source = SourceRepository.get(conn, event.source_id)
                assert source is not None
                assert source.health_state == event.payload.health_state
                assert source.is_stale == event.payload.is_stale
            elif isinstance(event, (RunStartedEvent, FetchCompletedEvent)):
                run = RunRepository.get(conn, event.run_id)
                assert run is not None
        finally:
            conn.close()
        return 1


async def _save_html_snapshot(
    db: Database,
    store: SnapshotStore,
    source_id: str,
    bundle_id: str,
    html_text: str,
    *,
    fetched_at: datetime,
    pinned: bool = False,
) -> SnapshotBundle:
    raw = html_text.encode("utf-8")
    doc = FetchedDocument(
        url=_BASE_URL,
        status_code=200,
        content_type="text/html; charset=utf-8",
        raw_bytes=raw,
        sha256=hashlib.sha256(raw).hexdigest(),
    )
    bundle = store.save_bundle(source_id, [doc], fetched_at=fetched_at, bundle_id=bundle_id)
    await db.run(lambda conn: SnapshotRepository.insert(conn, bundle, pinned=pinned))
    return bundle


async def _seed_source_with_history(
    db: Database,
    source_id: str,
    *,
    graduation_state: GraduationState = "probation",
    health_state: HealthState = "healthy",
    consecutive_suspect_runs: int = 0,
    baseline_established: bool = True,
    active_spec_version: int | None = 1,
    schema_locked: bool = True,
    probation_verified_runs: int = 0,
    probation_required_runs: int = 2,
    last_healthy_bundle_id: str | None = "bnd_prev_healthy",
    seed_history: bool = True,
) -> SourceSpec:
    spec = build_fixture_announcements_spec(_BASE_URL)
    created_at = _T0 - timedelta(minutes=30)
    prev_run_ts = _T0 - timedelta(minutes=5)

    def _insert(conn: sqlite3.Connection) -> None:
        SourceRepository.insert(
            conn,
            SourceRow(
                source_id=source_id,
                name=f"Source {source_id}",
                seed_url=_BASE_URL,
                active_spec_version=active_spec_version,
                graduation_state=graduation_state,
                health_state=health_state,
                baseline_established=baseline_established,
                consecutive_suspect_runs=consecutive_suspect_runs,
                schema_locked=schema_locked,
                probation_verified_runs=probation_verified_runs,
                probation_required_runs=probation_required_runs,
                last_healthy_bundle_id=last_healthy_bundle_id if seed_history else None,
                last_run_at=prev_run_ts if seed_history else None,
                last_healthy_at=prev_run_ts if seed_history else None,
                created_at=created_at,
                updated_at=prev_run_ts if seed_history else created_at,
            ),
        )
        if active_spec_version is not None:
            SourceSpecRepository.insert(
                conn,
                source_id,
                spec.model_copy(update={"version": active_spec_version}),
                created_at=created_at,
            )
        if seed_history and active_spec_version is not None:
            RunRepository.insert(
                conn,
                RunRow(
                    run_id=f"run_seed_{source_id}",
                    source_id=source_id,
                    spec_version=active_spec_version,
                    status="ok",
                    started_at=prev_run_ts - timedelta(seconds=2),
                    finished_at=prev_run_ts,
                    duration_ms=2000.0,
                    records_extracted=1,
                    changes_detected=1,
                ),
            )
            RecordRepository.insert(
                conn,
                source_id,
                Record(
                    record_key="EXISTING-01",
                    data={
                        "id": "EXISTING-01",
                        "title": "Pre-existing Sentinel Record",
                        "deadline": "2026-09-01",
                        "stipend": 1000,
                        "url": "http://127.0.0.1:8765/announcements/EXISTING-01",
                        "views_text": "12 views",
                    },
                    status="active",
                    first_seen=prev_run_ts,
                    last_seen=prev_run_ts,
                ),
            )
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id=f"evt_seed_{source_id}",
                    source_id=source_id,
                    run_id=f"run_seed_{source_id}",
                    record_key="EXISTING-01",
                    kind="new",
                    changed_fields=["id", "title"],
                    before=None,
                    after={"id": "EXISTING-01", "title": "Pre-existing Sentinel Record"},
                    quarantined=False,
                    created_at=prev_run_ts,
                ),
            )

    await db.run(_insert)
    return spec


async def test_replay_source_is_verification_only_and_guards_state_and_ownership(
    tmp_path: Path,
) -> None:
    """C2/n4: replay advances 0/2 -> 1/2 -> 2/2 -> scripted without mutating records/runs/health."""
    db_path = tmp_path / "replay_verify.db"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _ForbiddenFetcher()
        spy = _CommitSpyPublisher(db_path)
        clock = _AdvancingClock()

        await _seed_source_with_history(
            db,
            "src_replay",
            graduation_state="probation",
            health_state="suspect",
            consecutive_suspect_runs=1,
            baseline_established=False,
            probation_verified_runs=0,
            probation_required_runs=2,
            seed_history=True,
        )
        await _seed_source_with_history(
            db,
            "src_other",
            graduation_state="probation",
            seed_history=False,
        )
        await _seed_source_with_history(
            db,
            "src_exploring",
            graduation_state="exploring",
            active_spec_version=None,
            schema_locked=False,
            seed_history=False,
        )

        # Seed an older approved session (model-a) and a newer failed session (model-b) to verify
        # explorer_model resolution prefers the latest state == "approved" session.
        def _seed_sessions(conn: sqlite3.Connection) -> None:
            t_approved = _T0 - timedelta(minutes=20)
            t_failed = _T0 - timedelta(minutes=10)
            ExploreSessionRepository.insert(
                conn,
                ExploreSessionRow(
                    session_id="exp_approved_1",
                    source_id="src_replay",
                    state="approved",
                    seed_url=_BASE_URL,
                    explorer_model="canary/model-a:free",
                    turns_used=2,
                    total_tokens=900,
                    created_at=t_approved,
                    updated_at=t_approved,
                    finished_at=t_approved,
                ),
            )
            ExploreSessionRepository.insert(
                conn,
                ExploreSessionRow(
                    session_id="exp_failed_2",
                    source_id="src_replay",
                    state="failed",
                    seed_url=_BASE_URL,
                    explorer_model="canary/model-b:free",
                    failure_reason="timeout",
                    turns_used=1,
                    total_tokens=200,
                    created_at=t_failed,
                    updated_at=t_failed,
                    finished_at=t_failed,
                ),
            )

        await db.run(_seed_sessions)

        await _save_html_snapshot(
            db, store, "src_replay", "bnd_v1", render_fixture_html("v1"), fetched_at=_T0
        )
        await _save_html_snapshot(
            db,
            store,
            "src_replay",
            "bnd_v1_churn",
            _render_v1_with_html_and_views_churn(),
            fetched_at=_T0 + timedelta(seconds=1),
        )
        await _save_html_snapshot(
            db,
            store,
            "src_replay",
            "bnd_v1b",
            render_fixture_html("v1b"),
            fetched_at=_T0 + timedelta(seconds=2),
        )
        await _save_html_snapshot(
            db,
            store,
            "src_other",
            "bnd_other",
            render_fixture_html("v1"),
            fetched_at=_T0 + timedelta(seconds=3),
        )
        await _save_html_snapshot(
            db,
            store,
            "src_replay",
            "bnd_missing_disk",
            render_fixture_html("v1"),
            fetched_at=_T0 + timedelta(seconds=4),
        )
        shutil.rmtree(tmp_path / "snapshots" / "src_replay" / "bnd_missing_disk")

        await _save_html_snapshot(
            db,
            store,
            "src_replay",
            "bnd_corrupt_disk",
            render_fixture_html("v1"),
            fetched_at=_T0 + timedelta(seconds=5),
        )
        (tmp_path / "snapshots" / "src_replay" / "bnd_corrupt_disk" / "doc_000.bin").write_bytes(
            b"<html>corrupted bytes</html>"
        )

        # Capture exact pre-replay DB state for strict byte-for-byte non-mutation assertions.
        before_source = await db.run(lambda conn: SourceRepository.get(conn, "src_replay"))
        assert before_source is not None
        before_records = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_replay", status="all")
        )
        before_runs = await db.run(lambda conn: RunRepository.list_for_source(conn, "src_replay"))
        before_events = await db.run(
            lambda conn: ChangeEventRepository.list_paginated(conn, "src_replay", limit=100).items
        )

        scripted_llm = _ScriptedCanaryLLM(
            responses=[
                CanaryExtractionResponse(records=_v1_canary_records()),
                CanaryExtractionResponse(records=_v1b_canary_records()),
            ]
        )
        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=scripted_llm,
            clock=clock,
        )

        # Guards: missing source, non-probation state, missing/foreign/deleted/corrupt bundle, lock.
        with pytest.raises(SourceNotFoundError) as missing_src_exc:
            await orch.replay_source("src_nonexistent", "bnd_v1")
        assert missing_src_exc.value.source_id == "src_nonexistent"

        with pytest.raises(SourceNotReadyError) as exploring_exc:
            await orch.replay_source("src_exploring", "bnd_v1")
        assert exploring_exc.value.source_id == "src_exploring"
        assert exploring_exc.value.graduation_state == "exploring"

        with pytest.raises(SnapshotNotFoundError) as missing_bnd_exc:
            await orch.replay_source("src_replay", "bnd_does_not_exist")
        assert missing_bnd_exc.value.source_id == "src_replay"
        assert missing_bnd_exc.value.bundle_id == "bnd_does_not_exist"

        with pytest.raises(SnapshotNotFoundError) as wrong_owner_exc:
            await orch.replay_source("src_replay", "bnd_other")
        assert wrong_owner_exc.value.source_id == "src_replay"
        assert wrong_owner_exc.value.bundle_id == "bnd_other"

        with pytest.raises(SnapshotNotFoundError) as deleted_disk_exc:
            await orch.replay_source("src_replay", "bnd_missing_disk")
        assert deleted_disk_exc.value.source_id == "src_replay"
        assert deleted_disk_exc.value.bundle_id == "bnd_missing_disk"

        with pytest.raises(SnapshotNotFoundError) as corrupt_disk_exc:
            await orch.replay_source("src_replay", "bnd_corrupt_disk")
        assert corrupt_disk_exc.value.source_id == "src_replay"
        assert corrupt_disk_exc.value.bundle_id == "bnd_corrupt_disk"

        # Shared non-blocking lock guard preserves empty _waiters.
        source_lock = orch.get_source_lock("src_replay")
        async with source_lock:
            with pytest.raises(RunAlreadyInProgressError) as locked_exc:
                await orch.replay_source("src_replay", "bnd_v1")
            assert locked_exc.value.source_id == "src_replay"
            waiters = getattr(source_lock, "_waiters", None)
            assert not waiters

        assert spy.events == []
        assert fetcher.calls == []

        # Replay 1: bnd_v1 -> verified (0/2 -> 1/2), pinned, graduation.changed(run_id=None).
        res1 = await orch.replay_source("src_replay", "bnd_v1")
        assert isinstance(res1, ReplayVerificationResult)
        assert res1.source_id == "src_replay"
        assert res1.bundle_id == "bnd_v1"
        assert res1.spec_version == 1
        assert res1.outcome == "verified"
        assert res1.probation_verified_runs == 1
        assert res1.probation_required_runs == 2
        assert res1.graduation_state == "probation"
        assert res1.overlap_score is not None and res1.overlap_score >= 0.6
        assert res1.grounded_canary_count == 4
        assert res1.llm_calls == 1
        assert res1.total_tokens == 180
        # Approved explore session's model-a was excluded -> Canary selected canary-backup!
        assert len(scripted_llm.invocations) == 1
        assert scripted_llm.invocations[0]["selected_target"] == "canary-backup"

        snap1 = await db.run(lambda conn: SnapshotRepository.get(conn, "bnd_v1"))
        assert snap1 is not None and snap1.pinned is True

        assert len(spy.events) == 1
        grad_evt_1 = spy.events[0]
        assert isinstance(grad_evt_1, GraduationChangedEvent)
        assert grad_evt_1.run_id is None
        assert grad_evt_1.payload.previous_state == "probation"
        assert grad_evt_1.payload.new_state == "probation"
        assert grad_evt_1.payload.probation_verified_runs == 1
        assert grad_evt_1.payload.probation_required_runs == 2

        verifs_after_1 = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_replay")
        )
        assert len(verifs_after_1) == 1
        assert verifs_after_1[0].run_id is None
        assert verifs_after_1[0].bundle_id == "bnd_v1"
        assert verifs_after_1[0].outcome == "verified"
        assert verifs_after_1[0].used_distinct_model is True

        # Replay 2: repeat fingerprint (HTML/views churn) with ForbiddenLLM -> 0 LLM!
        spy.events.clear()
        orch_forbidden = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        res_skip = await orch_forbidden.replay_source("src_replay", "bnd_v1_churn")
        assert res_skip.outcome == "unchanged_skipped"
        assert res_skip.probation_verified_runs == 1
        assert res_skip.probation_required_runs == 2
        assert res_skip.graduation_state == "probation"
        assert res_skip.overlap_score is None
        assert res_skip.grounded_canary_count == 0
        assert res_skip.llm_calls == 0
        assert res_skip.total_tokens == 0
        assert spy.events == []

        verifs_after_skip = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_replay")
        )
        assert len(verifs_after_skip) == 2
        assert verifs_after_skip[0].run_id is None
        assert verifs_after_skip[0].bundle_id == "bnd_v1_churn"
        assert verifs_after_skip[0].outcome == "unchanged_skipped"
        assert verifs_after_skip[0].llm_calls == 0
        assert verifs_after_skip[0].total_tokens == 0

        # Replay 3: distinct record set bnd_v1b -> verified (1/2 -> 2/2 -> scripted)!
        res2 = await orch.replay_source("src_replay", "bnd_v1b")
        assert res2.outcome == "verified"
        assert res2.probation_verified_runs == 2
        assert res2.probation_required_runs == 2
        assert res2.graduation_state == "scripted"
        assert res2.llm_calls == 1
        assert res2.total_tokens == 180

        snap2 = await db.run(lambda conn: SnapshotRepository.get(conn, "bnd_v1b"))
        assert snap2 is not None and snap2.pinned is True

        assert len(spy.events) == 1
        grad_evt_2 = spy.events[0]
        assert isinstance(grad_evt_2, GraduationChangedEvent)
        assert grad_evt_2.run_id is None
        assert grad_evt_2.payload.previous_state == "probation"
        assert grad_evt_2.payload.new_state == "scripted"
        assert grad_evt_2.payload.probation_verified_runs == 2
        assert grad_evt_2.payload.probation_required_runs == 2

        # Strict C2/n4 non-mutation assertions across ALL non-probation tables and SourceRow fields!
        after_source = await db.run(lambda conn: SourceRepository.get(conn, "src_replay"))
        assert after_source is not None
        assert after_source.graduation_state == "scripted"
        assert after_source.probation_verified_runs == 2
        assert after_source.baseline_established is before_source.baseline_established
        assert after_source.health_state == before_source.health_state
        assert after_source.consecutive_suspect_runs == before_source.consecutive_suspect_runs
        assert after_source.last_run_at == before_source.last_run_at
        assert after_source.last_healthy_at == before_source.last_healthy_at
        assert after_source.last_healthy_bundle_id == before_source.last_healthy_bundle_id
        assert after_source.schema_locked == before_source.schema_locked
        assert after_source.active_spec_version == before_source.active_spec_version

        assert (
            await db.run(lambda conn: RecordRepository.list_all(conn, "src_replay", status="all"))
            == before_records
        )
        assert (
            await db.run(lambda conn: RunRepository.list_for_source(conn, "src_replay"))
            == before_runs
        )
        assert (
            await db.run(
                lambda conn: (
                    ChangeEventRepository.list_paginated(conn, "src_replay", limit=100).items
                )
            )
            == before_events
        )
        assert fetcher.calls == []

        # Replay 4: scripted source is no longer in probation -> SourceNotReadyError!
        spy.events.clear()
        with pytest.raises(SourceNotReadyError) as scripted_exc:
            await orch_forbidden.replay_source("src_replay", "bnd_v1")
        assert scripted_exc.value.source_id == "src_replay"
        assert scripted_exc.value.graduation_state == "scripted"
        assert spy.events == []

        # Replay 5 (C3): upgrading to spec_version=2 resets fingerprint scope -> v1 NOT skipped!
        spec_v2 = build_fixture_announcements_spec(_BASE_URL).model_copy(update={"version": 2})

        def _upgrade_v2(conn: sqlite3.Connection) -> None:
            SourceSpecRepository.insert(conn, "src_replay", spec_v2, created_at=_T0)
            row = SourceRepository.get(conn, "src_replay")
            assert row is not None
            SourceRepository.update(
                conn,
                row.model_copy(
                    update={
                        "active_spec_version": 2,
                        "graduation_state": "probation",
                        "probation_verified_runs": 0,
                    }
                ),
            )

        await db.run(_upgrade_v2)
        spy.events.clear()
        spec2_llm = _ScriptedCanaryLLM(
            responses=[CanaryExtractionResponse(records=_v1_canary_records())]
        )
        orch_spec2 = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=spec2_llm,
            clock=clock,
        )
        res_v2 = await orch_spec2.replay_source("src_replay", "bnd_v1")
        assert res_v2.spec_version == 2
        assert res_v2.outcome == "verified"
        assert res_v2.probation_verified_runs == 1
        assert res_v2.graduation_state == "probation"
        assert res_v2.llm_calls == 1
        assert len(spec2_llm.invocations) == 1

        runner.close(wait=True)
    finally:
        await db.close()


async def test_replay_confirmed_canary_failure_reverts_to_exploring_without_mutating_records_or_runs(  # noqa: E501
    tmp_path: Path,
) -> None:
    """n4: confirmed Canary failure on replay reverts to exploring while keeping records/runs."""
    db_path = tmp_path / "replay_fail.db"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _ForbiddenFetcher()
        spy = _CommitSpyPublisher(db_path)
        clock = _AdvancingClock()

        await _seed_source_with_history(
            db,
            "src_replay_fail",
            graduation_state="probation",
            health_state="healthy",
            consecutive_suspect_runs=0,
            baseline_established=True,
            active_spec_version=1,
            schema_locked=True,
            probation_verified_runs=1,
            probation_required_runs=2,
            seed_history=True,
        )
        await _save_html_snapshot(
            db,
            store,
            "src_replay_fail",
            "bnd_fail",
            render_fixture_html("v1b"),
            fetched_at=_T0,
        )

        before_source = await db.run(lambda conn: SourceRepository.get(conn, "src_replay_fail"))
        assert before_source is not None
        before_records = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_replay_fail", status="all")
        )
        before_runs = await db.run(
            lambda conn: RunRepository.list_for_source(conn, "src_replay_fail")
        )
        before_events = await db.run(
            lambda conn: (
                ChangeEventRepository.list_paginated(conn, "src_replay_fail", limit=100).items
            )
        )

        class _FailingCanary:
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
                    overlap_score=0.2,
                    grounded_canary_count=5,
                    canary_model="canary/model-b:free",
                    used_distinct_model_from_explorer=True,
                    llm_calls=2,
                    total_tokens=390,
                    diff_table=[
                        CanaryDiffRow(
                            key="SCH-2026-11",
                            field="stipend",
                            canary_value=1900,
                            extractor_value=9999,
                            status="mismatch",
                        )
                    ],
                    detail="Confirmed mismatch on /tmp/secret/host.html (20% overlap)",
                )

        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            canary_verifier=_FailingCanary(),
            clock=clock,
        )

        result = await orch.replay_source("src_replay_fail", "bnd_fail")
        assert result.source_id == "src_replay_fail"
        assert result.bundle_id == "bnd_fail"
        assert result.spec_version == 1
        assert result.outcome == "failed"
        assert result.probation_verified_runs == 0
        assert result.probation_required_runs == 2
        assert result.graduation_state == "exploring"
        assert result.overlap_score == 0.2
        assert result.grounded_canary_count == 5
        assert result.llm_calls == 2
        assert result.total_tokens == 390
        assert result.detail.startswith("canary_mismatch:")
        assert "/tmp/secret" not in result.detail

        # Snapshot pinned as failure evidence; verification row recorded with run_id=None.
        snap = await db.run(lambda conn: SnapshotRepository.get(conn, "bnd_fail"))
        assert snap is not None and snap.pinned is True

        fail_row = await db.run(
            lambda conn: ProbationVerificationRepository.latest_failure_for_source(
                conn, "src_replay_fail"
            )
        )
        assert fail_row is not None
        assert fail_row.run_id is None
        assert fail_row.bundle_id == "bnd_fail"
        assert fail_row.outcome == "failed"
        assert fail_row.diff_table == [
            {
                "key": "SCH-2026-11",
                "field": "stipend",
                "canary_value": 1900,
                "extractor_value": 9999,
                "status": "mismatch",
            }
        ]

        # Source reverted to exploring (0/2), preserving schema_locked, active_spec_version,
        # baseline_established, health_state, last_run_at, last_healthy_*, records, runs, events!
        after_source = await db.run(lambda conn: SourceRepository.get(conn, "src_replay_fail"))
        assert after_source is not None
        assert after_source.graduation_state == "exploring"
        assert after_source.probation_verified_runs == 0
        assert after_source.schema_locked is True
        assert after_source.active_spec_version == 1
        assert after_source.baseline_established == before_source.baseline_established
        assert after_source.health_state == before_source.health_state
        assert after_source.consecutive_suspect_runs == before_source.consecutive_suspect_runs
        assert after_source.last_run_at == before_source.last_run_at
        assert after_source.last_healthy_at == before_source.last_healthy_at
        assert after_source.last_healthy_bundle_id == before_source.last_healthy_bundle_id

        assert (
            await db.run(
                lambda conn: RecordRepository.list_all(conn, "src_replay_fail", status="all")
            )
            == before_records
        )
        assert (
            await db.run(lambda conn: RunRepository.list_for_source(conn, "src_replay_fail"))
            == before_runs
        )
        assert (
            await db.run(
                lambda conn: (
                    ChangeEventRepository.list_paginated(conn, "src_replay_fail", limit=100).items
                )
            )
            == before_events
        )
        assert fetcher.calls == []

        assert len(spy.events) == 1
        assert isinstance(spy.events[0], GraduationChangedEvent)
        assert spy.events[0].run_id is None
        assert spy.events[0].payload.previous_state == "probation"
        assert spy.events[0].payload.new_state == "exploring"
        assert spy.events[0].payload.probation_verified_runs == 0

        # Subsequent replay on exploring source raises SourceNotReadyError.
        with pytest.raises(SourceNotReadyError) as exc_info:
            await orch.replay_source("src_replay_fail", "bnd_fail")
        assert exc_info.value.graduation_state == "exploring"

        runner.close(wait=True)
    finally:
        await db.close()


async def test_replay_sandbox_validation_empty_and_canary_infra_errors_record_inconclusive(
    tmp_path: Path,
) -> None:
    """Sandbox failure, validation error, 0 records, or Canary LLMRouterError -> inconclusive."""
    db_path = tmp_path / "replay_inconclusive.db"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        fetcher = _ForbiddenFetcher()
        spy = _CommitSpyPublisher(db_path)
        clock = _AdvancingClock()

        await _seed_source_with_history(
            db,
            "src_inc",
            graduation_state="probation",
            probation_verified_runs=1,
            probation_required_runs=2,
            seed_history=True,
        )
        await _save_html_snapshot(
            db, store, "src_inc", "bnd_inc", render_fixture_html("v1"), fetched_at=_T0
        )

        before_source = await db.run(lambda conn: SourceRepository.get(conn, "src_inc"))
        assert before_source is not None
        before_runs = await db.run(lambda conn: RunRepository.list_for_source(conn, "src_inc"))

        # (1) Sandbox extractor_error with host traceback -> inconclusive, sanitized single-line.
        static_runner = _StaticSandboxRunner(
            SandboxRunResult(
                status="extractor_error",
                records=[],
                exit_code=1,
                duration_s=0.05,
                stderr_tail=(
                    "Traceback (most recent call last):\n"
                    '  File "/home/secret/extractor.py", line 10, in extract\n'
                    '    raise ValueError("broken selector")\n'
                    "ValueError: broken selector\n"
                ),
            )
        )
        orch_static = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=static_runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        res_err = await orch_static.replay_source("src_inc", "bnd_inc")
        assert res_err.outcome == "inconclusive"
        assert res_err.probation_verified_runs == 1
        assert res_err.graduation_state == "probation"
        assert res_err.llm_calls == 0
        assert "\n" not in res_err.detail
        assert "/home/secret" not in res_err.detail
        assert "Traceback" not in res_err.detail
        # Docker-safe replay run_id format verified via build_container_name!
        assert len(static_runner.requests) == 1
        assert static_runner.requests[0].run_id.startswith("rpl-")
        assert build_container_name(static_runner.requests[0].run_id).startswith("faren-sb-rpl-")

        # (2) Sandbox unavailable -> inconclusive.
        static_runner.result = SandboxRunResult(
            status="sandbox_unavailable",
            records=[],
            exit_code=-1,
            duration_s=0.01,
            stderr_tail="Cannot connect to Docker daemon",
        )
        res_unavail = await orch_static.replay_source("src_inc", "bnd_inc")
        assert res_unavail.outcome == "inconclusive"
        assert "sandbox_unavailable" in res_unavail.detail

        # (3) Schema validation error -> inconclusive.
        static_runner.result = SandboxRunResult(
            status="ok",
            records=[
                {
                    "id": "BAD-1",
                    "title": "Bad URL",
                    "deadline": "2026-10-15",
                    "stipend": 1000,
                    "url": "javascript:alert(1)",
                    "views_text": "1 view",
                }
            ],
            exit_code=0,
            duration_s=0.02,
        )
        res_val = await orch_static.replay_source("src_inc", "bnd_inc")
        assert res_val.outcome == "inconclusive"
        assert res_val.detail

        # (4) 0 validated records -> inconclusive.
        static_runner.result = SandboxRunResult(
            status="ok",
            records=[],
            exit_code=0,
            duration_s=0.02,
        )
        res_empty = await orch_static.replay_source("src_inc", "bnd_inc")
        assert res_empty.outcome == "inconclusive"
        assert res_empty.detail

        # (5) Canary LLMRouterError (BudgetExceededError) -> inconclusive.
        real_runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        budget_llm = _ScriptedCanaryLLM(
            responses=[
                BudgetExceededError(
                    "source:src_inc",
                    used=5000,
                    reserved=0,
                    requested=300,
                    daily_limit=5000,
                )
            ]
        )
        orch_budget = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=real_runner,
            event_publisher=spy,
            llm=budget_llm,
            clock=clock,
        )
        res_budget = await orch_budget.replay_source("src_inc", "bnd_inc")
        assert res_budget.outcome == "inconclusive"
        assert res_budget.probation_verified_runs == 1
        assert res_budget.graduation_state == "probation"

        # Zero source mutations, zero run rows, zero SSE events, 5 inconclusive verification rows!
        assert await db.run(lambda conn: SourceRepository.get(conn, "src_inc")) == before_source
        assert (
            await db.run(lambda conn: RunRepository.list_for_source(conn, "src_inc")) == before_runs
        )
        assert spy.events == []
        verifs = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_inc")
        )
        assert len(verifs) == 5
        assert all(v.outcome == "inconclusive" and v.run_id is None for v in verifs)
        real_runner.close(wait=True)
    finally:
        await db.close()


async def test_sandbox_unavailable_commits_dedicated_run_status_without_drift(
    tmp_path: Path,
) -> None:
    """m12: sandbox_unavailable commits dedicated RunStatus without health/probation/record drift."""  # noqa: E501
    db_path = tmp_path / "sandbox_unavail.db"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        fetcher = _HtmlFetcher("v1")
        spy = _CommitSpyPublisher(db_path)
        clock = _AdvancingClock()

        await _seed_source_with_history(
            db,
            "src_sbx_healthy",
            graduation_state="scripted",
            health_state="healthy",
            consecutive_suspect_runs=0,
            baseline_established=True,
            seed_history=True,
        )
        await _seed_source_with_history(
            db,
            "src_sbx_suspect",
            graduation_state="scripted",
            health_state="suspect",
            consecutive_suspect_runs=2,
            baseline_established=True,
            seed_history=True,
        )
        await _seed_source_with_history(
            db,
            "src_sbx_probation",
            graduation_state="probation",
            health_state="healthy",
            consecutive_suspect_runs=0,
            baseline_established=True,
            probation_verified_runs=1,
            probation_required_runs=2,
            seed_history=True,
        )

        # Pre-check C1 summary was present before sandbox_unavailable run.
        before_healthy = await db.run(lambda conn: SourceRepository.get(conn, "src_sbx_healthy"))
        assert before_healthy is not None
        pre_summary = await db.run(
            lambda conn: ChangeEventRepository.latest_run_summary(
                conn, "src_sbx_healthy", last_run_at=before_healthy.last_run_at
            )
        )
        assert pre_summary is not None and pre_summary.new_count == 1
        before_records = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_sbx_healthy", status="all")
        )

        unavail_runner = _StaticSandboxRunner(
            SandboxRunResult(
                status="sandbox_unavailable",
                records=[],
                exit_code=-1,
                duration_s=0.01,
                stderr_tail=(
                    "Traceback (most recent call last):\n"
                    '  File "/home/user/private/docker.py", line 12, in run\n'
                    "ConnectionError: Cannot connect to /var/run/docker.sock\n"
                ),
            )
        )
        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=unavail_runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )

        # 1. Healthy scripted source -> dedicated status="sandbox_unavailable", C1 summary cleared!
        res_h = await orch.run_source("src_sbx_healthy")
        assert res_h.status == "sandbox_unavailable"
        assert res_h.records_extracted == 0
        assert res_h.changes_detected == 0
        assert res_h.llm_calls == 0
        assert res_h.total_tokens == 0
        assert res_h.error_message is not None
        assert "sandbox_unavailable" in res_h.error_message
        assert "\n" not in res_h.error_message
        assert "/home/user" not in res_h.error_message
        assert "Traceback" not in res_h.error_message

        run_h = await db.run(lambda conn: RunRepository.get(conn, res_h.run_id))
        assert run_h is not None and run_h.status == "sandbox_unavailable"

        after_healthy = await db.run(lambda conn: SourceRepository.get(conn, "src_sbx_healthy"))
        assert after_healthy is not None
        assert after_healthy.health_state == "healthy"
        assert after_healthy.consecutive_suspect_runs == 0
        assert after_healthy.baseline_established is True
        assert after_healthy.last_healthy_at == before_healthy.last_healthy_at
        assert after_healthy.last_healthy_bundle_id == before_healthy.last_healthy_bundle_id
        assert after_healthy.last_run_at == res_h.finished_at
        # C1: advancing last_run_at clears stale summary bar!
        post_summary = await db.run(
            lambda conn: ChangeEventRepository.latest_run_summary(
                conn, "src_sbx_healthy", last_run_at=after_healthy.last_run_at
            )
        )
        assert post_summary is None
        assert (
            await db.run(
                lambda conn: RecordRepository.list_all(conn, "src_sbx_healthy", status="all")
            )
            == before_records
        )
        assert (
            await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, res_h.run_id)) == []
        )
        assert [e.type for e in spy.events] == ["run.started", "fetch.completed", "run.finished"]
        assert isinstance(spy.events[2], RunFinishedEvent)
        assert spy.events[2].payload.status == "sandbox_unavailable"
        assert not any(
            isinstance(e, (ExtractCompletedEvent, DiffComputedEvent, HealthChangedEvent))
            for e in spy.events
        )

        # 2. Already-suspect (2/3) source -> NEVER escalates to needs_attention!
        spy.events.clear()
        res_s = await orch.run_source("src_sbx_suspect")
        assert res_s.status == "sandbox_unavailable"
        after_suspect = await db.run(lambda conn: SourceRepository.get(conn, "src_sbx_suspect"))
        assert after_suspect is not None
        assert after_suspect.health_state == "suspect"
        assert after_suspect.consecutive_suspect_runs == 2
        assert (
            await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, res_s.run_id)) == []
        )
        assert [e.type for e in spy.events] == ["run.started", "fetch.completed", "run.finished"]

        # 3. Probation source with ForbiddenLLM -> 0 LLM, graduation_state/counter untouched!
        spy.events.clear()
        res_p = await orch.run_source("src_sbx_probation")
        assert res_p.status == "sandbox_unavailable"
        assert res_p.llm_calls == 0
        after_prob = await db.run(lambda conn: SourceRepository.get(conn, "src_sbx_probation"))
        assert after_prob is not None
        assert after_prob.graduation_state == "probation"
        assert after_prob.probation_verified_runs == 1
        assert (
            await db.run(
                lambda conn: ProbationVerificationRepository.list_for_source(
                    conn, "src_sbx_probation"
                )
            )
            == []
        )
        assert not any(isinstance(e, GraduationChangedEvent) for e in spy.events)
    finally:
        await db.close()


async def test_stage45_unexpected_canary_exception_propagates_and_finalizes_interrupted(
    tmp_path: Path,
) -> None:
    """Non-LLMRouterError & ForbiddenLLM exceptions in Stage 4.5 propagate & mark interrupted."""
    db_path = tmp_path / "stage45_crash.db"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _CommitSpyPublisher(db_path)
        clock = _AdvancingClock()

        await _seed_source_with_history(
            db,
            "src_canary_boom",
            graduation_state="probation",
            probation_verified_runs=0,
            probation_required_runs=2,
            seed_history=False,
        )

        class _BoomCanary:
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
                raise RuntimeError("unexpected canary bug at /opt/secret/canary.py")

        orch_boom = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            canary_verifier=_BoomCanary(),
            clock=clock,
        )

        # (1) RuntimeError propagates, run finalized as interrupted, lock released.
        with pytest.raises(RuntimeError, match="unexpected canary bug"):
            await orch_boom.run_source("src_canary_boom")

        runs_after_1 = await db.run(
            lambda conn: RunRepository.list_for_source(conn, "src_canary_boom")
        )
        assert len(runs_after_1) == 1
        assert runs_after_1[0].status == "interrupted"
        assert runs_after_1[0].finished_at is not None
        assert runs_after_1[0].error_message is not None
        assert "/opt/secret" not in runs_after_1[0].error_message
        assert isinstance(spy.events[-1], RunFinishedEvent)
        assert spy.events[-1].payload.status == "interrupted"
        assert not orch_boom.get_source_lock("src_canary_boom").locked()

        # (2) ForbiddenLLM AssertionError during unverified probation ALSO propagates & interrupts!
        spy.events.clear()
        orch_forbidden = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        with pytest.raises(AssertionError):
            await orch_forbidden.run_source("src_canary_boom")

        runs_after_2 = await db.run(
            lambda conn: RunRepository.list_for_source(conn, "src_canary_boom")
        )
        assert len(runs_after_2) == 2
        assert runs_after_2[0].status == "interrupted"
        assert isinstance(spy.events[-1], RunFinishedEvent)
        assert spy.events[-1].payload.status == "interrupted"
        assert not orch_forbidden.get_source_lock("src_canary_boom").locked()

        # Source state and records remained uncorrupted across both failures.
        src = await db.run(lambda conn: SourceRepository.get(conn, "src_canary_boom"))
        assert src is not None
        assert src.graduation_state == "probation"
        assert src.probation_verified_runs == 0
        assert (
            await db.run(
                lambda conn: RecordRepository.list_all(conn, "src_canary_boom", status="all")
            )
            == []
        )
        runner.close(wait=True)
    finally:
        await db.close()


async def test_stage5_preserves_canary_telemetry_fallback_model_and_reexports(
    tmp_path: Path,
) -> None:
    """5a polish: Stage 5 keeps LLM telemetry, explorer_model fallback, & events_models exports."""
    db_path = tmp_path / "polish.db"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _CommitSpyPublisher(db_path)
        clock = _AdvancingClock()

        await _seed_source_with_history(
            db,
            "src_polish",
            graduation_state="probation",
            probation_verified_runs=0,
            probation_required_runs=2,
            seed_history=False,
        )
        # Only a non-approved session exists -> explorer_model falls back to latest session!
        await db.run(
            lambda conn: ExploreSessionRepository.insert(
                conn,
                ExploreSessionRow(
                    session_id="exp_fallback_only",
                    source_id="src_polish",
                    state="awaiting_approval",
                    seed_url=_BASE_URL,
                    explorer_model="explorer/fallback-model:free",
                    turns_used=1,
                    total_tokens=100,
                    created_at=_T0 - timedelta(minutes=5),
                    updated_at=_T0 - timedelta(minutes=5),
                ),
            )
        )

        observed_explorer_models: list[str | None] = []

        class _MutatingCanary:
            """Returns LLM telemetry while mutating graduation_state to scripted before Stage 5."""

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
                    bundle,
                    reader,
                    schema,
                    record_key,
                    extractor_records,
                    budget_key,
                    call_deadline_s,
                )
                observed_explorer_models.append(explorer_model)

                # Concurrently switch source to scripted before Stage 5 runs!
                def _flip(conn: sqlite3.Connection) -> None:
                    row = SourceRepository.get(conn, source_id)
                    assert row is not None
                    SourceRepository.update(
                        conn, row.model_copy(update={"graduation_state": "scripted"})
                    )

                await db.run(_flip)
                return CanaryVerificationResult(
                    outcome="verified",
                    overlap_score=1.0,
                    grounded_canary_count=4,
                    canary_model="canary/m:free",
                    used_distinct_model_from_explorer=True,
                    llm_calls=1,
                    total_tokens=222,
                    detail="Verified",
                )

        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            canary_verifier=_MutatingCanary(),
            clock=clock,
        )
        res = await orch.run_source("src_polish")
        assert res.status == "ok"
        assert observed_explorer_models == ["explorer/fallback-model:free"]
        # Telemetry from Stage 4.5 MUST NOT be dropped even when Stage 5 skips probation write!
        assert res.llm_calls == 1
        assert res.total_tokens == 222
        run_row = await db.run(lambda conn: RunRepository.get(conn, res.run_id))
        assert run_row is not None
        assert run_row.llm_calls == 1
        assert run_row.total_tokens == 222
        runner.close(wait=True)
    finally:
        await db.close()


def test_replay_model_validation_api_events_models_reexports_and_zero_circular_imports() -> None:
    """ReplayVerificationResult is frozen/strict; api.events_models & sources re-export cleanly."""
    sample = ReplayVerificationResult(
        source_id="src_1",
        bundle_id="bnd_1",
        spec_version=1,
        outcome="verified",
        probation_verified_runs=1,
        probation_required_runs=2,
        graduation_state="probation",
        overlap_score=0.9,
        grounded_canary_count=4,
        llm_calls=1,
        total_tokens=150,
        detail="ok",
    )
    with pytest.raises(ValidationError):
        sample.outcome = "failed"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        ReplayVerificationResult.model_validate({**sample.model_dump(), "extra_field": 1})
    with pytest.raises(ValidationError):
        ReplayVerificationResult.model_validate({**sample.model_dump(), "llm_calls": True})
    with pytest.raises(ValidationError):
        ReplayVerificationResult.model_validate({**sample.model_dump(), "overlap_score": 1.5})
    with pytest.raises(ValidationError):
        ReplayVerificationResult.model_validate({**sample.model_dump(), "source_id": "   "})

    # Verify api.events_models mirrors all 7 M2c event symbols from faren.events identically.
    for symbol_name in (
        "ExploreSessionState",
        "ExploreUpdatedEvent",
        "ExploreUpdatedPayload",
        "GraduationChangedEvent",
        "GraduationChangedPayload",
        "make_explore_updated_event",
        "make_graduation_changed_event",
    ):
        assert hasattr(api_events_models, symbol_name), f"Missing {symbol_name} in events_models"
        assert getattr(api_events_models, symbol_name) is getattr(domain_events, symbol_name)
        assert symbol_name in api_events_models.__all__

    # Verify SnapshotNotFoundError & ReplayVerificationResult exports + zero circular imports.
    assert SourcesSnapshotNotFoundError is SnapshotNotFoundError
    assert ProbationSnapshotNotFoundError is SnapshotNotFoundError
    assert SourcesReplayVerificationResult is ReplayVerificationResult
    assert ProbationReplayVerificationResult is ReplayVerificationResult
    assert get_args(ProbationModuleOutcome) == get_args(ProbationOutcome)

    backend_dir = Path(__file__).resolve().parent.parent
    for stmt in (
        "import faren.storage.repositories; import faren.sources.probation",
        "import faren.sources; from faren.sources import SnapshotNotFoundError, ReplayVerificationResult",  # noqa: E501
        "from faren.sources.orchestrator import SnapshotNotFoundError, ReplayVerificationResult",
        "from faren.api.events_models import ExploreUpdatedEvent, GraduationChangedEvent, make_graduation_changed_event",  # noqa: E501
    ):
        proc = subprocess.run(
            [sys.executable, "-c", stmt],
            cwd=str(backend_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Import failed for {stmt!r}: {proc.stderr}"


async def test_replay_endpoint_maps_sandbox_configuration_error_to_503(tmp_path: Path) -> None:
    """m7: POST /api/sources/{id}/replay maps SandboxConfigurationError cleanly to HTTP 503."""

    class _MisconfiguredSandboxRunner:
        async def run(self, request: SandboxRequest) -> SandboxRunResult:
            raise SandboxConfigurationError(
                f"Sandbox runner does not accept extractor kind={request.extractor.kind!r}"
            )

    db_path = tmp_path / "replay_503.db"
    snapshot_dir = tmp_path / "snapshots"
    app = create_app(
        db_path=db_path,
        snapshot_dir=snapshot_dir,
        sandbox_runner=_MisconfiguredSandboxRunner(),
        llm=ForbiddenLLM(),
    )
    async with app.router.lifespan_context(app):
        db: Database = app.state.db
        store: SnapshotStore = app.state.snapshot_store
        await _seed_source_with_history(
            db,
            "src_replay_cfg",
            graduation_state="probation",
            probation_verified_runs=0,
            probation_required_runs=2,
            seed_history=False,
        )
        await _save_html_snapshot(
            db,
            store,
            "src_replay_cfg",
            "bnd_cfg_1",
            render_fixture_html("v1"),
            fetched_at=_T0,
        )

        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8000",
        ) as client:
            resp = await client.post(
                "/api/sources/src_replay_cfg/replay",
                headers={
                    "Origin": "http://127.0.0.1:8000",
                    "Content-Type": "application/json",
                },
                json={"bundle_id": "bnd_cfg_1"},
            )

        assert resp.status_code == 503
        body = resp.json()
        assert "detail" in body
        assert "extractor kind='builtin'" in body["detail"]
