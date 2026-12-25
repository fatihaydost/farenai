"""TDD tests for spec-scoped probation fingerprinting, Canary quarantine, and C3/C4/C5/C9 guards."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import sqlite3
import subprocess
import sys
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from bs4 import BeautifulSoup
from pydantic import BaseModel

from faren.agent.canary import (
    DEFAULT_CANARY_CALL_DEADLINE_S,
    CanaryDiffRow,
    CanaryExtractionResponse,
    CanaryVerificationResult,
)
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
from faren.radar.models import GraduationState
from faren.records.models import KEY_SEPARATOR, FieldDef, RecordSchema
from faren.sandbox.base import SnapshotReader
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sources import (
    SourceNotReadyError as ExportedSourceNotReadyError,
)
from faren.sources import (
    compute_record_set_fingerprint as exported_compute_record_set_fingerprint,
)
from faren.sources import (
    select_probation_fingerprint_fields as exported_select_probation_fingerprint_fields,
)
from faren.sources.builtin_extractors import (
    build_fixture_announcements_schema,
    build_fixture_announcements_spec,
    create_default_builtin_registry,
)
from faren.sources.models import FetchPlan, SnapshotBundle, SourceSpec
from faren.sources.orchestrator import (
    RunAlreadyInProgressError,
    SourceNotReadyError,
    SourceRunOrchestrator,
)
from faren.sources.probation import (
    compute_record_set_fingerprint,
    select_probation_fingerprint_fields,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    ExploreSessionRepository,
    ExploreSessionRow,
    ProbationVerificationRepository,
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
_T0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)


class _AdvancingClock:
    """Deterministic monotonic UTC clock advancing 1 second per read."""

    def __init__(self, start: datetime = _T0, step_seconds: float = 1.0) -> None:
        self._current = start
        self._step = timedelta(seconds=step_seconds)

    def __call__(self) -> datetime:
        value = self._current
        self._current = self._current + self._step
        return value


class _HtmlFetcher:
    """Deterministic fetcher yielding either fixture mode HTML or custom HTML text."""

    def __init__(self, mode: FixtureMode = "v1") -> None:
        self.mode: FixtureMode = mode
        self.custom_html: str | None = None
        self.calls: list[FetchPlan] = []

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls.append(plan)
        html_text = (
            self.custom_html if self.custom_html is not None else render_fixture_html(self.mode)
        )
        raw = html_text.encode("utf-8")
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=raw,
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        ]


def _render_v1_with_html_views_and_order_churn() -> str:
    """Render v1 announcements with CSRF comments, mutated views_text, and reversed card order."""
    soup = BeautifulSoup(render_fixture_html("v1"), "lxml")
    section = soup.select_one("section#announcements-list")
    assert section is not None
    cards = list(section.select("article.announcement-card"))
    for idx, card in enumerate(cards):
        views = card.select_one("span.announcement-views")
        assert views is not None
        views.string = f"{900 + idx * 17} views (updated just now)"
    section.clear()
    for card in reversed(cards):
        section.append(card)
    body_html = str(soup)
    return body_html.replace(
        "<main>",
        "<main><!-- csrf_token=churn_987654321 ts=2026-12-10T12:05:00Z -->",
        1,
    )


class _ScriptedCanaryLLM:
    """Fake LLMRouter stand-in driving real CanaryVerifier without network calls."""

    def __init__(
        self,
        responses: Sequence[CanaryExtractionResponse | BaseException],
        *,
        targets: Sequence[ModelTarget] | None = None,
        tokens_per_call: int = 180,
    ) -> None:
        self._responses = list(responses)
        self._tokens_per_call = tokens_per_call
        resolved_targets = (
            list(targets)
            if targets is not None
            else [
                ModelTarget(name="canary-primary", provider="fake", model="canary/model-a:free"),
                ModelTarget(name="canary-backup", provider="fake", model="canary/model-b:free"),
            ]
        )
        self.config = RouterConfig(
            chains={
                "explorer": [resolved_targets[0]],
                "repairer": [resolved_targets[0]],
                "analyst": [resolved_targets[0]],
                "canary": resolved_targets,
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
        _ = (response_model, daily_token_budget, validator, call_deadline_s)
        available = [t for t in self.config.chains[role] if t.name not in exclude_target_names]
        self.invocations.append(
            {
                "role": role,
                "budget_key": budget_key,
                "exclude_target_names": exclude_target_names,
                "selected_target": available[0].name if available else None,
                "messages": messages,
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
            latency_ms=12.0,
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


class _CommitSpyPublisher:
    """Spy publisher verifying commit-before-publish on disk, including graduation.changed."""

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
                assert source.graduation_state == event.payload.new_state, (
                    "graduation.changed published before sources.graduation_state committed"
                )
                assert source.probation_verified_runs == event.payload.probation_verified_runs
                assert source.probation_required_runs == event.payload.probation_required_runs
                if event.run_id is not None:
                    run = RunRepository.get(conn, event.run_id)
                    assert run is not None and run.status != "running"
            elif isinstance(event, RunFinishedEvent):
                run = RunRepository.get(conn, event.run_id)
                assert run is not None and run.status == event.payload.status
            elif isinstance(event, DiffComputedEvent):
                run = RunRepository.get(conn, event.run_id)
                assert run is not None and run.status != "running"
            elif isinstance(event, (RunStartedEvent, FetchCompletedEvent, ExtractCompletedEvent)):
                run = RunRepository.get(conn, event.run_id)
                assert run is not None
            elif isinstance(event, HealthChangedEvent):
                source = SourceRepository.get(conn, event.source_id)
                assert source is not None and source.health_state == event.payload.new_state
        finally:
            conn.close()
        return 1


async def _seed_probation_source(
    db: Database,
    source_id: str,
    *,
    graduation_state: GraduationState = "probation",
    active_spec_version: int | None = 1,
    schema_locked: bool = True,
    probation_verified_runs: int = 0,
    probation_required_runs: int = 2,
    explorer_model: str | None = "explorer/primary:free",
    seed_url: str = _BASE_URL,
) -> SourceSpec:
    spec = build_fixture_announcements_spec(seed_url)
    created_at = _T0 - timedelta(minutes=10)

    def _insert(conn: sqlite3.Connection) -> None:
        SourceRepository.insert(
            conn,
            SourceRow(
                source_id=source_id,
                name=f"Source {source_id}",
                seed_url=seed_url,
                active_spec_version=active_spec_version,
                graduation_state=graduation_state,
                health_state="healthy",
                baseline_established=False,
                consecutive_suspect_runs=0,
                schema_locked=schema_locked,
                probation_verified_runs=probation_verified_runs,
                probation_required_runs=probation_required_runs,
                created_at=created_at,
                updated_at=created_at,
            ),
        )
        if active_spec_version is not None:
            versioned_spec = spec.model_copy(update={"version": active_spec_version})
            SourceSpecRepository.insert(conn, source_id, versioned_spec, created_at=created_at)
        if explorer_model is not None:
            ExploreSessionRepository.insert(
                conn,
                ExploreSessionRow(
                    session_id=f"exp_{source_id}",
                    source_id=source_id,
                    state="approved",
                    seed_url=seed_url,
                    explorer_model=explorer_model,
                    turns_used=2,
                    total_tokens=1500,
                    created_at=created_at,
                    updated_at=created_at,
                    finished_at=created_at,
                ),
            )

    await db.run(_insert)
    return spec


def test_compute_record_set_fingerprint_determinism_canonicalization_and_fallbacks() -> None:
    """Canonical SHA-256 fingerprint ignores order, untracked fields, whitespace/NFC, & -0.0."""
    schema = build_fixture_announcements_schema()
    assert select_probation_fingerprint_fields(schema) == (
        "deadline",
        "id",
        "stipend",
        "title",
        "url",
    )

    rec_a = (
        "SCH-2026-01",
        {
            "id": "SCH-2026-01",
            "title": "Graduate Robotics Fellowship",
            "deadline": "2026-10-15",
            "stipend": 2200,
            "url": "http://127.0.0.1:8765/announcements/SCH-2026-01",
            "views_text": "142 views",
        },
    )
    rec_b = (
        "SCH-2026-02",
        {
            "id": "SCH-2026-02",
            "title": "Clean Energy Research Grant",
            "deadline": "2026-10-30",
            "stipend": 1500,
            "url": "http://127.0.0.1:8765/announcements/SCH-2026-02",
            "views_text": "98 views",
        },
    )

    fp_ab = compute_record_set_fingerprint([rec_a, rec_b], schema)
    assert len(fp_ab) == 64
    assert fp_ab == fp_ab.lower()

    # Reordered records + mutated volatile track_changes=False field + whitespace/NFC jitter.
    rec_a_churn = (
        "SCH-2026-01",
        {
            **rec_a[1],
            "title": "  Graduate   Robotics\tFellowship \n",
            "views_text": "9999 views — totally volatile",
        },
    )
    rec_b_churn = (
        "SCH-2026-02",
        {
            **rec_b[1],
            "views_text": None,
        },
    )
    assert compute_record_set_fingerprint([rec_b_churn, rec_a_churn], schema) == fp_ab

    # Changing a tracked field alters the fingerprint; case change also alters it.
    rec_a_stipend = ("SCH-2026-01", {**rec_a[1], "stipend": 2500})
    assert compute_record_set_fingerprint([rec_a_stipend, rec_b], schema) != fp_ab
    rec_a_case = ("SCH-2026-01", {**rec_a[1], "title": "graduate robotics fellowship"})
    assert compute_record_set_fingerprint([rec_a_case, rec_b], schema) != fp_ab

    # NFC vs NFD strings, -0.0 vs 0.0, int vs float for float field, and omitted vs None.
    rich_schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(name="name", type="str", required=True, track_changes=True),
            FieldDef(name="score", type="float", required=True, track_changes=True),
            FieldDef(name="note", type="str", required=False, track_changes=True),
            FieldDef(name="volatile", type="str", required=False, track_changes=False),
        ]
    )
    r_nfc = (
        f"partA{KEY_SEPARATOR}partB",
        {"id": "partA", "name": "Caf\u00e9  Latte", "score": 0.0, "note": None, "volatile": "x"},
    )
    r_nfd = (
        f"partA{KEY_SEPARATOR}partB",
        {"id": "partA", "name": "Cafe\u0301 Latte", "score": -0.0, "volatile": "y"},
    )
    assert compute_record_set_fingerprint([r_nfc], rich_schema) == compute_record_set_fingerprint(
        [r_nfd], rich_schema
    )
    # Composite key separator \x1f MUST NOT collapse into space!
    r_space_key = (
        "partA partB",
        {"id": "partA", "name": "Caf\u00e9 Latte", "score": 0.0, "note": None},
    )
    assert compute_record_set_fingerprint([r_nfc], rich_schema) != compute_record_set_fingerprint(
        [r_space_key], rich_schema
    )
    # int 10 vs float 10.0 for float field canonicalize identically.
    r_int_score = ("k1", {"id": "k1", "name": "A", "score": 10})
    r_flt_score = ("k1", {"id": "k1", "name": "A", "score": 10.0})
    assert compute_record_set_fingerprint(
        [r_int_score], rich_schema
    ) == compute_record_set_fingerprint([r_flt_score], rich_schema)

    # Non-finite float rejected.
    with pytest.raises(ValueError):
        compute_record_set_fingerprint(
            [("k1", {"id": "k1", "name": "A", "score": float("nan")})],
            rich_schema,
        )

    # Fallback when ALL schema fields have track_changes=False -> includes all declared fields.
    all_untracked_schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=False),
            FieldDef(name="title", type="str", required=True, track_changes=False),
        ]
    )
    assert select_probation_fingerprint_fields(all_untracked_schema) == ("id", "title")
    fp_u1 = compute_record_set_fingerprint(
        [("k1", {"id": "k1", "title": "Alpha"})], all_untracked_schema
    )
    fp_u2 = compute_record_set_fingerprint(
        [("k1", {"id": "k1", "title": "Beta"})], all_untracked_schema
    )
    assert fp_u1 != fp_u2

    # Empty batch is deterministic; duplicate keys raise ValueError.
    assert len(compute_record_set_fingerprint([], schema)) == 64
    with pytest.raises(ValueError, match="Duplicate"):
        compute_record_set_fingerprint([rec_a, rec_a], schema)


async def test_probation_unchanged_html_churn_uses_zero_llm_and_failure_keeps_schema_lock(
    tmp_path: Path,
) -> None:
    """Full C3/C4/C5 probation lifecycle: 1/2 -> 0-LLM churn -> 2/2 scripted -> C3/C4/C5/infra."""
    db_path = tmp_path / "probation.db"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        clock = _AdvancingClock()
        spy = _CommitSpyPublisher(db_path)
        fetcher = _HtmlFetcher("v1")

        # ------------------------------------------------------------------
        # Part 1: v1 (1/2) -> v1+churn with ForbiddenLLM (stays 1/2) -> v1b (2/2 scripted)
        #         -> v2 on scripted with ForbiddenLLM (0 LLM, detects diffs)
        # ------------------------------------------------------------------
        await _seed_probation_source(
            db,
            "src_grad",
            graduation_state="probation",
            active_spec_version=1,
            schema_locked=True,
            probation_verified_runs=0,
            probation_required_runs=2,
            explorer_model="canary/model-a:free",
        )
        scripted_llm = _ScriptedCanaryLLM(
            responses=[
                CanaryExtractionResponse(records=_v1_canary_records()),
                CanaryExtractionResponse(records=_v1b_canary_records()),
            ]
        )
        orch_llm = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=scripted_llm,
            clock=clock,
        )

        # (1) Run v1 -> Canary verified -> 1/2, snapshot pinned, graduation.changed emitted.
        r1 = await orch_llm.run_source("src_grad")
        assert r1.status == "ok"
        assert r1.records_extracted == 6
        assert r1.llm_calls == 1
        assert r1.total_tokens == 180
        assert r1.health_metrics is not None
        assert r1.health_metrics.graduation_state == "probation"
        # Explorer model was excluded on Canary primary attempt, selecting model-b!
        assert len(scripted_llm.invocations) == 1
        assert scripted_llm.invocations[0]["selected_target"] == "canary-backup"

        src_after_r1 = await db.run(lambda conn: SourceRepository.get(conn, "src_grad"))
        assert src_after_r1 is not None
        assert src_after_r1.graduation_state == "probation"
        assert src_after_r1.probation_verified_runs == 1
        assert src_after_r1.baseline_established is True
        assert src_after_r1.last_healthy_bundle_id is not None

        snap_v1 = await db.run(
            lambda conn: SnapshotRepository.get(conn, src_after_r1.last_healthy_bundle_id or "")
        )
        assert snap_v1 is not None and snap_v1.pinned is True

        verifs_r1 = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_grad")
        )
        assert len(verifs_r1) == 1
        assert verifs_r1[0].outcome == "verified"
        assert verifs_r1[0].spec_version == 1
        assert verifs_r1[0].run_id == r1.run_id
        assert verifs_r1[0].bundle_id == snap_v1.bundle_id
        assert verifs_r1[0].used_distinct_model is True
        assert verifs_r1[0].llm_calls == 1
        assert verifs_r1[0].total_tokens == 180

        grad_evts_r1 = [e for e in spy.events if isinstance(e, GraduationChangedEvent)]
        assert len(grad_evts_r1) == 1
        assert grad_evts_r1[0].run_id == r1.run_id
        assert grad_evts_r1[0].payload.previous_state == "probation"
        assert grad_evts_r1[0].payload.new_state == "probation"
        assert grad_evts_r1[0].payload.probation_verified_runs == 1
        assert grad_evts_r1[0].payload.probation_required_runs == 2

        # (2) Run v1 + HTML/comment/views_text/card-order churn with ForbiddenLLM -> 0 LLM!
        spy.events.clear()
        fetcher.custom_html = _render_v1_with_html_views_and_order_churn()
        orch_forbidden = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        r2 = await orch_forbidden.run_source("src_grad")
        assert r2.status == "ok"
        assert r2.records_extracted == 6
        assert r2.changes_detected == 0
        assert r2.llm_calls == 0
        assert r2.total_tokens == 0

        src_after_r2 = await db.run(lambda conn: SourceRepository.get(conn, "src_grad"))
        assert src_after_r2 is not None
        assert src_after_r2.graduation_state == "probation"
        assert src_after_r2.probation_verified_runs == 1
        assert not any(isinstance(e, GraduationChangedEvent) for e in spy.events)

        verifs_r2 = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_grad")
        )
        assert len(verifs_r2) == 2
        assert verifs_r2[0].outcome == "unchanged_skipped"
        assert verifs_r2[0].run_id == r2.run_id
        assert verifs_r2[0].llm_calls == 0
        assert verifs_r2[0].total_tokens == 0
        assert verifs_r2[0].record_set_fingerprint == verifs_r1[0].record_set_fingerprint

        # (3) Run v1b -> Canary verified -> 2/2 -> promotes to scripted!
        spy.events.clear()
        fetcher.custom_html = None
        fetcher.mode = "v1b"
        r3 = await orch_llm.run_source("src_grad")
        assert r3.status == "ok"
        assert r3.records_extracted == 6
        assert r3.llm_calls == 1
        assert r3.total_tokens == 180
        assert r3.health_metrics is not None
        assert r3.health_metrics.graduation_state == "scripted"

        src_after_r3 = await db.run(lambda conn: SourceRepository.get(conn, "src_grad"))
        assert src_after_r3 is not None
        assert src_after_r3.graduation_state == "scripted"
        assert src_after_r3.probation_verified_runs == 2
        assert src_after_r3.last_healthy_bundle_id is not None
        snap_v1b = await db.run(
            lambda conn: SnapshotRepository.get(conn, src_after_r3.last_healthy_bundle_id or "")
        )
        assert snap_v1b is not None and snap_v1b.pinned is True

        grad_evts_r3 = [e for e in spy.events if isinstance(e, GraduationChangedEvent)]
        assert len(grad_evts_r3) == 1
        assert grad_evts_r3[0].run_id == r3.run_id
        assert grad_evts_r3[0].payload.previous_state == "probation"
        assert grad_evts_r3[0].payload.new_state == "scripted"
        assert grad_evts_r3[0].payload.probation_verified_runs == 2
        assert grad_evts_r3[0].payload.probation_required_runs == 2

        # (4) Run v1 then v2 on scripted with ForbiddenLLM -> 0 LLM, detects exact v2 diffs!
        spy.events.clear()
        fetcher.mode = "v1"
        r4a = await orch_forbidden.run_source("src_grad")
        assert r4a.status == "ok"
        assert r4a.llm_calls == 0
        assert r4a.total_tokens == 0

        spy.events.clear()
        fetcher.mode = "v2"
        r4b = await orch_forbidden.run_source("src_grad")
        assert r4b.status == "ok"
        assert r4b.llm_calls == 0
        assert r4b.total_tokens == 0
        assert r4b.changes_detected == 3
        v2_evts = await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r4b.run_id))
        assert sorted(e.kind for e in v2_evts) == ["changed", "changed", "new"]
        assert not any(isinstance(e, GraduationChangedEvent) for e in spy.events)

        # ------------------------------------------------------------------
        # Part 2: C3 spec_version scoping (v1 verified under spec v1 does NOT satisfy spec v2!)
        # ------------------------------------------------------------------
        spec_v2 = build_fixture_announcements_spec(_BASE_URL).model_copy(update={"version": 2})

        def _upgrade_to_spec_v2(conn: sqlite3.Connection) -> None:
            SourceSpecRepository.insert(conn, "src_grad", spec_v2, created_at=_T0)
            row = SourceRepository.get(conn, "src_grad")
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

        await db.run(_upgrade_to_spec_v2)
        spy.events.clear()
        fetcher.mode = "v1"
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
        r_spec2 = await orch_spec2.run_source("src_grad")
        assert r_spec2.status == "ok"
        assert r_spec2.llm_calls == 1  # NOT skipped despite v1 fingerprint verified under spec v1!
        assert len(spec2_llm.invocations) == 1
        src_spec2 = await db.run(lambda conn: SourceRepository.get(conn, "src_grad"))
        assert src_spec2 is not None
        assert src_spec2.graduation_state == "probation"
        assert src_spec2.probation_verified_runs == 1

        # ------------------------------------------------------------------
        # Part 3: C4 Canary confirmed failure quarantine + C5 exploring guard
        # ------------------------------------------------------------------
        await _seed_probation_source(
            db,
            "src_fail",
            graduation_state="probation",
            active_spec_version=1,
            schema_locked=True,
            probation_verified_runs=0,
            probation_required_runs=2,
        )
        fetcher.mode = "v1"
        fail_setup_llm = _ScriptedCanaryLLM(
            responses=[CanaryExtractionResponse(records=_v1_canary_records())]
        )
        orch_fail_setup = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=fail_setup_llm,
            clock=clock,
        )
        r_base = await orch_fail_setup.run_source("src_fail")
        assert r_base.status == "ok"
        before_fail_source = await db.run(lambda conn: SourceRepository.get(conn, "src_fail"))
        assert before_fail_source is not None
        assert before_fail_source.probation_verified_runs == 1
        assert before_fail_source.baseline_established is True
        assert before_fail_source.schema_locked is True
        before_fail_records = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_fail", status="all")
        )

        class _FailingCanary:
            def __init__(self) -> None:
                self.calls = 0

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
                self.calls += 1
                return CanaryVerificationResult(
                    outcome="failed",
                    overlap_score=0.2,
                    grounded_canary_count=5,
                    canary_model="canary/model-b:free",
                    used_distinct_model_from_explorer=True,
                    llm_calls=2,
                    total_tokens=410,
                    diff_table=[
                        CanaryDiffRow(
                            key="SCH-2026-02",
                            field="stipend",
                            canary_value=1500,
                            extractor_value=1850,
                            status="mismatch",
                        )
                    ],
                    detail="Confirmed canary mismatch across 2 targets (initial=20%, conf=20%)",
                )

        spy.events.clear()
        fetcher.mode = "v2"  # Would normally apply 3 diffs & add SCH-2026-07!
        failing_canary = _FailingCanary()
        orch_fail = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            canary_verifier=failing_canary,
            clock=clock,
        )
        r_fail = await orch_fail.run_source("src_fail")
        assert failing_canary.calls == 1
        assert r_fail.status == "quarantined"
        assert r_fail.records_extracted == 6
        assert r_fail.changes_detected == 0
        assert r_fail.llm_calls == 2
        assert r_fail.total_tokens == 410
        assert r_fail.error_message is not None
        assert r_fail.error_message.startswith("canary_mismatch:")
        assert r_fail.health_metrics is not None
        assert r_fail.health_metrics.graduation_state == "exploring"
        assert r_fail.health_metrics.health_state == "healthy"

        # Zero ChangeEvents persisted for this run; existing records byte-for-byte intact!
        fail_run_events = await db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, r_fail.run_id)
        )
        assert fail_run_events == []
        after_fail_records = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_fail", status="all")
        )
        assert after_fail_records == before_fail_records

        # Source reverted to exploring (0/2) keeping schema_locked, active_spec_version, & health!
        after_fail_source = await db.run(lambda conn: SourceRepository.get(conn, "src_fail"))
        assert after_fail_source is not None
        assert after_fail_source.graduation_state == "exploring"
        assert after_fail_source.probation_verified_runs == 0
        assert after_fail_source.schema_locked is True
        assert after_fail_source.active_spec_version == 1
        assert after_fail_source.baseline_established is True
        assert after_fail_source.health_state == "healthy"
        assert after_fail_source.consecutive_suspect_runs == 0
        assert after_fail_source.last_healthy_at == before_fail_source.last_healthy_at
        assert after_fail_source.last_healthy_bundle_id == before_fail_source.last_healthy_bundle_id

        # ProbationVerificationRow recorded with outcome="failed", diff_table, & pinned snapshot!
        fail_verif = await db.run(
            lambda conn: ProbationVerificationRepository.latest_failure_for_source(conn, "src_fail")
        )
        assert fail_verif is not None
        assert fail_verif.outcome == "failed"
        assert fail_verif.run_id == r_fail.run_id
        assert fail_verif.bundle_id is not None
        assert fail_verif.detail is not None and fail_verif.detail.startswith("canary_mismatch:")
        assert fail_verif.diff_table == [
            {
                "key": "SCH-2026-02",
                "field": "stipend",
                "canary_value": 1500,
                "extractor_value": 1850,
                "status": "mismatch",
            }
        ]
        failed_snap = await db.run(
            lambda conn: SnapshotRepository.get(conn, fail_verif.bundle_id or "")
        )
        assert failed_snap is not None and failed_snap.pinned is True

        # SSE emitted diff.computed(quarantined=True), graduation.changed, NO health.changed.
        diff_evts_fail = [e for e in spy.events if isinstance(e, DiffComputedEvent)]
        assert len(diff_evts_fail) == 1 and diff_evts_fail[0].payload.quarantined is True
        assert not any(isinstance(e, HealthChangedEvent) for e in spy.events)
        grad_evts_fail = [e for e in spy.events if isinstance(e, GraduationChangedEvent)]
        assert len(grad_evts_fail) == 1
        assert grad_evts_fail[0].run_id == r_fail.run_id
        assert grad_evts_fail[0].payload.previous_state == "probation"
        assert grad_evts_fail[0].payload.new_state == "exploring"
        assert grad_evts_fail[0].payload.probation_verified_runs == 0

        # C5: Subsequent run_source on exploring raises SourceNotReadyError with ZERO new runs!
        runs_before_c5 = await db.run(lambda conn: RunRepository.list_for_source(conn, "src_fail"))
        fetches_before_c5 = len(fetcher.calls)
        spy.events.clear()
        with pytest.raises(SourceNotReadyError) as not_ready_exc:
            await orch_fail.run_source("src_fail")
        assert not_ready_exc.value.source_id == "src_fail"
        assert not_ready_exc.value.graduation_state == "exploring"
        runs_after_c5 = await db.run(lambda conn: RunRepository.list_for_source(conn, "src_fail"))
        assert len(runs_after_c5) == len(runs_before_c5)
        assert len(fetcher.calls) == fetches_before_c5
        assert spy.events == []

        # ------------------------------------------------------------------
        # Part 4: Canary infra errors (BudgetExceeded, ChainExhausted, llm=None) -> inconclusive
        #         applies diff normally, keeps probation counter & state intact!
        # ------------------------------------------------------------------
        await _seed_probation_source(
            db,
            "src_infra",
            graduation_state="probation",
            active_spec_version=1,
            schema_locked=True,
            probation_verified_runs=0,
            probation_required_runs=2,
        )

        # (4a) llm=None -> inconclusive, still establishes baseline cleanly!
        spy.events.clear()
        fetcher.mode = "v1"
        orch_none = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=None,
            clock=clock,
        )
        r_none = await orch_none.run_source("src_infra")
        assert r_none.status == "ok"
        assert r_none.records_extracted == 6
        assert r_none.llm_calls == 0
        src_infra_1 = await db.run(lambda conn: SourceRepository.get(conn, "src_infra"))
        assert src_infra_1 is not None
        assert src_infra_1.baseline_established is True
        assert src_infra_1.graduation_state == "probation"
        assert src_infra_1.probation_verified_runs == 0
        assert not any(isinstance(e, GraduationChangedEvent) for e in spy.events)

        # (4b) BudgetExceededError -> inconclusive, still applies v2 diffs!
        spy.events.clear()
        fetcher.mode = "v2"
        budget_llm = _ScriptedCanaryLLM(
            responses=[
                BudgetExceededError(
                    "source:src_infra",
                    used=10_000,
                    reserved=0,
                    requested=500,
                    daily_limit=10_000,
                )
            ]
        )
        orch_budget = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=budget_llm,
            clock=clock,
        )
        r_budget = await orch_budget.run_source("src_infra")
        assert r_budget.status == "ok"
        assert r_budget.changes_detected == 3
        src_infra_2 = await db.run(lambda conn: SourceRepository.get(conn, "src_infra"))
        assert src_infra_2 is not None
        assert src_infra_2.graduation_state == "probation"
        assert src_infra_2.probation_verified_runs == 0
        assert not any(isinstance(e, GraduationChangedEvent) for e in spy.events)

        # (4c) LLMChainExhaustedError -> inconclusive, still applies v1b bulk_rotation diff!
        spy.events.clear()
        fetcher.mode = "v1b"
        exhausted_llm = _ScriptedCanaryLLM(
            responses=[
                LLMChainExhaustedError(role="canary", attempts=[], last_error="503 upstream"),
                LLMChainExhaustedError(role="canary", attempts=[], last_error="503 fallback"),
            ]
        )
        orch_exhausted = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=exhausted_llm,
            clock=clock,
        )
        r_exh = await orch_exhausted.run_source("src_infra")
        assert r_exh.status == "ok"
        assert r_exh.changes_detected == 1  # bulk_summary applied!
        src_infra_3 = await db.run(lambda conn: SourceRepository.get(conn, "src_infra"))
        assert src_infra_3 is not None
        assert src_infra_3.graduation_state == "probation"
        assert src_infra_3.probation_verified_runs == 0
        infra_verifs = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_infra")
        )
        assert len(infra_verifs) == 3
        assert all(v.outcome == "inconclusive" for v in infra_verifs)

        runner.close(wait=True)
    finally:
        await db.close()


async def test_probation_canary_runs_outside_db_transaction_and_pinned_snapshots_survive_pruning(
    tmp_path: Path,
) -> None:
    """Canary executes strictly outside db.run before Stage 5 commit, and pinned snaps survive."""
    db_path = tmp_path / "outside_tx.db"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _CommitSpyPublisher(db_path)
        clock = _AdvancingClock()

        await _seed_probation_source(
            db,
            "src_outside",
            graduation_state="probation",
            active_spec_version=1,
            probation_verified_runs=0,
            probation_required_runs=2,
        )

        # Seed 55 old unpinned snapshots (45 days old) so pruning executes on run completion.
        old_base = _T0 - timedelta(days=45)
        for idx in range(55):
            raw = f"<html>old-{idx}</html>".encode()
            doc = FetchedDocument(
                url=_BASE_URL,
                status_code=200,
                content_type="text/html",
                raw_bytes=raw,
                sha256=hashlib.sha256(raw).hexdigest(),
            )
            old_bundle = store.save_bundle(
                "src_outside",
                [doc],
                fetched_at=old_base + timedelta(seconds=idx),
                bundle_id=f"old_{idx:03d}",
            )
            await db.run(functools.partial(SnapshotRepository.insert, bundle=old_bundle))

        # Also seed an old (45 days) PINNED snapshot to prove pinned snaps survive pruning!
        pinned_raw = b"<html>old-pinned</html>"
        pinned_doc = FetchedDocument(
            url=_BASE_URL,
            status_code=200,
            content_type="text/html",
            raw_bytes=pinned_raw,
            sha256=hashlib.sha256(pinned_raw).hexdigest(),
        )
        old_pinned_bundle = store.save_bundle(
            "src_outside",
            [pinned_doc],
            fetched_at=old_base - timedelta(days=1),
            bundle_id="old_pinned_000",
        )
        await db.run(
            functools.partial(SnapshotRepository.insert, bundle=old_pinned_bundle, pinned=True)
        )

        observed_inside_canary: dict[str, Any] = {}

        class _DbProbingCanary:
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
                    explorer_model,
                    call_deadline_s,
                )
                # Calling await db.run() here proves Canary is OUTSIDE any db.run transaction!
                latest_run = await db.run(
                    lambda conn: RunRepository.latest_for_source(conn, source_id)
                )
                existing_records = await db.run(
                    lambda conn: RecordRepository.list_all(conn, source_id, status="all")
                )
                observed_inside_canary["run_status"] = (
                    latest_run.status if latest_run is not None else None
                )
                observed_inside_canary["record_count"] = len(existing_records)
                return CanaryVerificationResult(
                    outcome="verified",
                    overlap_score=1.0,
                    grounded_canary_count=4,
                    canary_model="canary/m:free",
                    used_distinct_model_from_explorer=True,
                    llm_calls=1,
                    total_tokens=120,
                    detail="Verified 100%",
                )

        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            canary_verifier=_DbProbingCanary(),
            clock=clock,
        )
        res = await orch.run_source("src_outside")
        assert res.status == "ok"
        # Inside Canary, the run was still 'running' and records had NOT been committed yet!
        assert observed_inside_canary == {"run_status": "running", "record_count": 0}

        # Old pinned snapshot survived BOTH SQLite pruning AND disk cleanup!
        still_pinned = await db.run(
            lambda conn: SnapshotRepository.get(conn, old_pinned_bundle.bundle_id)
        )
        assert still_pinned is not None and still_pinned.pinned is True
        assert (tmp_path / "snapshots" / "src_outside" / old_pinned_bundle.bundle_id).is_dir()
        # Oldest unpinned snapshot was pruned!
        assert await db.run(lambda conn: SnapshotRepository.get(conn, "old_000")) is None
        runner.close(wait=True)
    finally:
        await db.close()


async def test_probation_skips_canary_on_anomaly_quarantine_and_custom_store_without_open_reader(
    tmp_path: Path,
) -> None:
    """Anomaly quarantine skips Canary (0 LLM); store lacking open_reader returns inconclusive."""
    db_path = tmp_path / "edge_cases.db"
    db = Database(db_path)
    await db.initialize()
    try:
        real_store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), real_store.open_reader)
        fetcher = _HtmlFetcher("v3_empty")
        spy = _CommitSpyPublisher(db_path)
        clock = _AdvancingClock()

        await _seed_probation_source(
            db,
            "src_anom",
            graduation_state="probation",
            active_spec_version=1,
            probation_verified_runs=0,
            probation_required_runs=2,
        )
        orch_anom = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=real_store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        # v3_empty -> low_record_suspect -> anomaly already quarantined -> Canary NOT invoked!
        r_empty = await orch_anom.run_source("src_anom")
        assert r_empty.status == "quarantined"
        assert r_empty.llm_calls == 0
        assert (
            await db.run(
                lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_anom")
            )
            == []
        )
        src_anom = await db.run(lambda conn: SourceRepository.get(conn, "src_anom"))
        assert src_anom is not None and src_anom.graduation_state == "probation"

        # Custom SnapshotStore test double lacking open_reader -> graceful inconclusive!
        class _NoOpenReaderStore:
            def save_bundle(
                self,
                source_id: str,
                documents: Sequence[FetchedDocument],
                *,
                fetched_at: datetime,
                bundle_id: str | None = None,
            ) -> SnapshotBundle:
                return real_store.save_bundle(
                    source_id,
                    documents,
                    fetched_at=fetched_at,
                    bundle_id=bundle_id,
                )

            def prune_source_db(
                self,
                conn: sqlite3.Connection,
                source_id: str,
                *,
                now: datetime,
                protected_bundle_ids: AbstractSet[str] = frozenset(),
            ) -> list[str]:
                return real_store.prune_source_db(
                    conn,
                    source_id,
                    now=now,
                    protected_bundle_ids=protected_bundle_ids,
                )

            def cleanup_pruned_and_orphan_files(
                self,
                source_id: str,
                pruned_bundle_ids: Sequence[str],
                remaining_bundle_ids: AbstractSet[str],
            ) -> list[str]:
                return real_store.cleanup_pruned_and_orphan_files(
                    source_id,
                    pruned_bundle_ids,
                    remaining_bundle_ids,
                )

        fetcher.mode = "v1"
        orch_no_reader = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=_NoOpenReaderStore(),
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        r_no_reader = await orch_no_reader.run_source("src_anom")
        assert r_no_reader.status == "ok"
        assert r_no_reader.records_extracted == 6
        assert r_no_reader.llm_calls == 0
        verifs = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_anom")
        )
        assert len(verifs) == 1
        assert verifs[0].outcome == "inconclusive"

        # Now that baseline is established, v3_keydrift also skips Canary (0 LLM, ForbiddenLLM)!
        fetcher.mode = "v3_keydrift"
        r_kd = await orch_anom.run_source("src_anom")
        assert r_kd.status == "needs_attention"
        assert r_kd.llm_calls == 0
        verifs_after_kd = await db.run(
            lambda conn: ProbationVerificationRepository.list_for_source(conn, "src_anom")
        )
        assert len(verifs_after_kd) == 1
        src_after_kd = await db.run(lambda conn: SourceRepository.get(conn, "src_anom"))
        assert src_after_kd is not None and src_after_kd.graduation_state == "probation"
        runner.close(wait=True)
    finally:
        await db.close()


async def test_get_source_lock_shares_exact_lock_and_exploring_without_spec_raises_not_ready(
    tmp_path: Path,
) -> None:
    """get_source_lock shares run_source's lock (C9); exploring w/o spec raises SourceNotReady."""
    db_path = tmp_path / "locks.db"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        fetcher = _HtmlFetcher("v1")
        spy = _CommitSpyPublisher(db_path)

        await _seed_probation_source(
            db,
            "src_scripted",
            graduation_state="scripted",
            active_spec_version=1,
            explorer_model=None,
        )
        await _seed_probation_source(
            db,
            "src_new_exploring",
            graduation_state="exploring",
            active_spec_version=None,
            schema_locked=False,
            explorer_model=None,
        )

        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=_AdvancingClock(),
        )

        # Holding get_source_lock blocks run_source with RunAlreadyInProgressError!
        lock1 = orch.get_source_lock("src_scripted")
        assert isinstance(lock1, asyncio.Lock)
        assert orch.get_source_lock("src_scripted") is lock1
        async with lock1:
            with pytest.raises(RunAlreadyInProgressError):
                await orch.run_source("src_scripted")

        # After releasing, run_source succeeds AND lock identity remains stable while referenced.
        res = await orch.run_source("src_scripted")
        assert res.status == "ok"
        assert orch.get_source_lock("src_scripted") is lock1

        # Brand-new exploring source with active_spec_version=None raises SourceNotReadyError (C5).
        fetches_before = len(fetcher.calls)
        spy.events.clear()
        with pytest.raises(SourceNotReadyError) as exc_info:
            await orch.run_source("src_new_exploring")
        assert exc_info.value.source_id == "src_new_exploring"
        assert exc_info.value.graduation_state == "exploring"
        assert len(fetcher.calls) == fetches_before
        assert spy.events == []
        assert (
            await db.run(lambda conn: RunRepository.list_for_source(conn, "src_new_exploring"))
            == []
        )
        runner.close(wait=True)
    finally:
        await db.close()


def test_probation_exports_and_import_orders_have_zero_circular_imports() -> None:
    """faren.sources re-exports probation symbols cleanly with zero circular imports."""
    assert ExportedSourceNotReadyError is SourceNotReadyError
    assert exported_compute_record_set_fingerprint is compute_record_set_fingerprint
    assert exported_select_probation_fingerprint_fields is select_probation_fingerprint_fields

    backend_dir = Path(__file__).resolve().parent.parent
    import_statements = [
        "import faren.storage.repositories; import faren.sources.orchestrator",
        "import faren.sources.probation; import faren.sources.orchestrator",
        "import faren.sources.orchestrator; import faren.agent.canary",
        "import faren.agent.canary; import faren.sources.orchestrator",
        "from faren.sources import SourceNotReadyError, compute_record_set_fingerprint",
    ]
    for stmt in import_statements:
        proc = subprocess.run(
            [sys.executable, "-c", stmt],
            cwd=str(backend_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Import failed for {stmt!r}: {proc.stderr}"
