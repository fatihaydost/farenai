"""TDD tests for ExploreService, hardened LLMRouter lifespan wiring, pin source, and CLI locks.

Covers Task 6 requirements:
- C9: global max 1 active explore session, shared per-source lock, shutdown cancel, startup sweep
- D3: sync form/URL/literal-IP SSRF/LLM pre-flight validation vs async fetch/explorer failures
- m1: real LLMRouter lifespan wiring (non-None global budget, shared clock, log redaction, aclose)
- m3: sandbox_image_pin_source ('env' | 'file' | 'none') visibility & startup logging
- m4: separate sandbox_run_base_dir lock and traceback-free CLI InstanceLockError exit
- Task 5b Minor #1: ExploreSessionRepository.latest_for_source state enum validation
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import sqlite3
import sys
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from faren.__main__ import main as cli_main
from faren.agent import (
    DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET,
    FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV,
    ExploreConflictError,
    ExploreService,
    ExploreSessionNotFoundError,
    ExploreValidationError,
    LLMNotConfiguredError,
)
from faren.agent.models import (
    ExplorerActionEnvelope,
    FinishAction,
    GiveUpAction,
    ProposeSpecAction,
)
from faren.api.app import create_app
from faren.events import (
    ExploreUpdatedEvent,
    GraduationChangedEvent,
    SSEEvent,
)
from faren.fetch.http_fetcher import FetchedDocument, FetchError
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import FetchPolicy
from faren.llm.budget_store import SqliteTokenBudgetStore
from faren.llm.fake import FakeLLM
from faren.llm.model_config import (
    OPENROUTER_API_KEY_ENV,
    ModelConfigRepository,
    ModelConfigRow,
)
from faren.llm.models import ModelTarget, RouterConfig
from faren.llm.openai_transport import OpenAICompatTransport
from faren.llm.rate_limit import KeyedRpmLimiter
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.radar.models import ChangeEvent
from faren.records.models import Expectations, Record, RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunner, SandboxRunResult
from faren.sandbox.image_builder import (
    FAREN_SANDBOX_IMAGE_DIGEST_ENV,
    SANDBOX_IMAGE_ID_FILENAME,
    write_persisted_sandbox_image_id,
)
from faren.sources.models import ExtractorCode, FetchPlan, SourceSpec
from faren.sources.orchestrator import RunAlreadyInProgressError, SourceRunOrchestrator
from faren.storage.db import Database
from faren.storage.instance_lock import (
    INSTANCE_LOCK_FILENAME,
    DataDirInstanceLock,
    InstanceLockError,
)
from faren.storage.repositories import (
    ChangeEventRepository,
    ExploreSessionRepository,
    ExploreSessionRow,
    FeedbackRepository,
    FeedbackRow,
    RecordRepository,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
)
from faren.testing.forbidden_llm import ForbiddenLLM

_SAMPLE_HTML = (
    b"<html><body><main><section id='items'>"
    b"<article class='card' data-id='ITEM-1'><h3><a href='https://example.org/i/1'>"
    b"Robotics Fellowship Alpha</a></h3><span class='amt'>1500</span></article>"
    b"<article class='card' data-id='ITEM-2'><h3><a href='https://example.org/i/2'>"
    b"Climate Science Grant Beta</a></h3><span class='amt'>2000</span></article>"
    b"<article class='card' data-id='ITEM-3'><h3><a href='https://example.org/i/3'>"
    b"Quantum Systems Award Gamma</a></h3><span class='amt'>2500</span></article>"
    b"</section></main></body></html>"
)

_DYNAMIC_EXTRACTOR_CODE = """
from bs4 import BeautifulSoup

def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    items = []
    for card in soup.select("article.card"):
        items.append({
            "id": card.get("data-id", ""),
            "title": card.select_one("h3").get_text(strip=True),
            "amount": int(card.select_one(".amt").get_text(strip=True)),
        })
    log("info", f"extracted {len(items)} items")
    return items
""".strip()

_SAMPLE_RECORDS = [
    {"id": "ITEM-1", "title": "Robotics Fellowship Alpha", "amount": 1500},
    {"id": "ITEM-2", "title": "Climate Science Grant Beta", "amount": 2000},
    {"id": "ITEM-3", "title": "Quantum Systems Award Gamma", "amount": 2500},
]


def _make_schema(*, title_label: str | None = "Başlık", amount_type: str = "int") -> RecordSchema:
    return RecordSchema.model_validate(
        {
            "fields": [
                {"name": "id", "type": "str", "required": True, "track_changes": True},
                {
                    "name": "title",
                    "type": "str",
                    "required": True,
                    "track_changes": True,
                    "label": title_label,
                },
                {
                    "name": "amount",
                    "type": amount_type,
                    "required": True,
                    "track_changes": True,
                },
            ]
        }
    )


def _make_propose_json(
    *,
    schema: RecordSchema | None = None,
    record_key: list[str] | None = None,
    summary: str = "Extract scholarship cards dynamically",
) -> str:
    action = ProposeSpecAction(
        record_schema=schema or _make_schema(),
        record_key=record_key or ["id"],
        expectations=Expectations(min_records=2),
        extractor_code=_DYNAMIC_EXTRACTOR_CODE,
        summary=summary,
    )
    return ExplorerActionEnvelope(action).model_dump_json()


def _make_finish_json(reason: str = "Dry-run validated cleanly") -> str:
    return ExplorerActionEnvelope(FinishAction(reason=reason)).model_dump_json()


def _make_fake_explorer_router(
    responses: list[RawLLMOutcome],
    *,
    api_key: str = "sk-or-v1-fake-explorer-secret-111111",
) -> LLMRouter:
    target = ModelTarget(
        name="fake-explorer",
        provider="fake",
        model="fake-explorer-model",
        api_key=api_key,
    )
    config = RouterConfig(chains={"explorer": [target], "canary": [target]}, pass_backoff_s=0.0)
    return LLMRouter(config, FakeLLM(responses={"fake-explorer": responses}))


class _SpyPublisher:
    def __init__(self) -> None:
        self.events: list[SSEEvent] = []

    def publish(self, event: SSEEvent) -> int:
        self.events.append(event)
        return 1


class _StubFetcher:
    def __init__(
        self,
        *,
        html: bytes = _SAMPLE_HTML,
        error: FetchError | None = None,
        gate: asyncio.Event | None = None,
        started: asyncio.Event | None = None,
    ) -> None:
        self.html = html
        self.error = error
        self.gate = gate
        self.started = started
        self.calls: list[FetchPlan] = []

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls.append(plan)
        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.error is not None:
            raise self.error
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=self.html,
                sha256=hashlib.sha256(self.html).hexdigest(),
            )
        ]


class _StubSandboxRunner(SandboxRunner):
    def __init__(
        self,
        *,
        records_fn: Callable[[SandboxRequest], list[dict[str, Any]]] | None = None,
    ) -> None:
        self._records_fn = records_fn
        self.requests: list[SandboxRequest] = []

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        records = (
            self._records_fn(request)
            if self._records_fn is not None
            else [dict(row) for row in _SAMPLE_RECORDS]
        )
        return SandboxRunResult(
            status="ok",
            records=records,
            logs=[],
            exit_code=0,
            oom_killed=False,
            duration_s=0.02,
            stderr_tail="",
        )


@asynccontextmanager
async def _lifespan_client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            yield c


async def test_explore_service_concurrency_sync_validation_approve_reset_and_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """C9 + D3: sync validation, global 1-active lock, approve/schema-lock/reset, delete, shutdown, startup sweep."""  # noqa: E501
    db_path = tmp_path / "explore_service.db"
    snapshot_dir = tmp_path / "snapshots"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(snapshot_dir)
        spy = _SpyPublisher()
        fetch_policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", 8765)}))
        fetcher = _StubFetcher()
        sandbox = _StubSandboxRunner()
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            event_publisher=spy,
            llm=ForbiddenLLM(),
        )

        # 0. Task 5b Minor #1: ExploreSessionRepository.latest_for_source validates state enum.
        with pytest.raises(ValueError, match="state"):
            await db.run(
                lambda conn: ExploreSessionRepository.latest_for_source(
                    conn,
                    "src_any",
                    state="not_a_valid_state",  # type: ignore[arg-type]
                )
            )

        # 1. Sync pre-flight validation (D3): bad inputs, literal-IP SSRF, missing/Forbidden LLM
        #    MUST fail synchronously before inserting ANY source or explore_session row.
        unconfigured_service = ExploreService(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=None,
        )
        for bad_name in ("", "   ", "Line1\nLine2", "Tab\tName", "x" * 121):
            with pytest.raises(ExploreValidationError):
                await unconfigured_service.start_new_source_explore(
                    name=bad_name,
                    seed_url="https://example.org/grants",
                )

        with pytest.raises(ExploreValidationError):
            await unconfigured_service.start_new_source_explore(
                name="Valid Name",
                seed_url="https://example.org/grants",
                goal="g" * 501,
            )

        for bad_url in (
            "",
            "ftp://example.org/grants",
            "file:///etc/passwd",
            "https://user:pass@example.org/grants",
            "https://example.org\\@evil.org/grants",
            "https://example.org:/grants",
            "https://example.org/grants\n",
            "http://127.0.0.1:9999/internal",  # wrong loopback port (only 8765 allowlisted)
            "http://127.0.0.1/internal",  # implicit port 80 not allowlisted
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/admin",
            "http://[::1]:8765/internal",  # IPv6 loopback not in allowlist
            "http://[::ffff:127.0.0.1]:8765/mapped",  # IPv4-mapped IPv6 always blocked
        ):
            with pytest.raises(ExploreValidationError):
                await unconfigured_service.start_new_source_explore(
                    name="Valid Name",
                    seed_url=bad_url,
                )

        # Missing LLM -> LLMNotConfiguredError (503) even for valid / allowlisted URL.
        with pytest.raises(LLMNotConfiguredError):
            await unconfigured_service.start_new_source_explore(
                name="Valid Name",
                seed_url="http://127.0.0.1:8765/announcements",
            )

        # ForbiddenLLM -> treated as unconfigured (503), NEVER triggers AssertionError!
        forbidden_service = ExploreService(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=ForbiddenLLM(),
        )
        with pytest.raises(LLMNotConfiguredError):
            await forbidden_service.start_new_source_explore(
                name="Valid Name",
                seed_url="https://example.org/grants",
            )

        assert await db.run(SourceRepository.list_all) == []
        assert fetcher.calls == []

        # 2. Async fetch / DNS-SSRF error transitions session to state='failed' cleanly (D3).
        ssrf_fetcher = _StubFetcher(
            error=FetchError("ssrf_blocked", "https://rebind.example/list", "resolved to 10.0.0.1")
        )
        ssrf_llm = _make_fake_explorer_router([])
        ssrf_service = ExploreService(
            db=db,
            fetcher=ssrf_fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=ssrf_llm,
        )
        ssrf_src, ssrf_sess = await ssrf_service.start_new_source_explore(
            name="Async SSRF Source",
            seed_url="https://rebind.example/list",
        )
        failed_sess = await ssrf_service.wait_for_session(ssrf_sess.session_id, timeout_s=5.0)
        assert failed_sess.state == "failed"
        assert failed_sess.failure_reason is not None
        assert "ssrf_blocked" in failed_sess.failure_reason
        assert "\n" not in failed_sess.failure_reason
        assert failed_sess.candidate_spec is None
        assert any(
            isinstance(ev, ExploreUpdatedEvent)
            and ev.payload.session_id == ssrf_sess.session_id
            and ev.payload.state == "failed"
            for ev in spy.events
        )
        # Clean up unapproved failed source.
        await ssrf_service.delete_unapproved_source(ssrf_src.source_id)
        assert await db.run(lambda conn: SourceRepository.get(conn, ssrf_src.source_id)) is None

        # 2b. Explorer give_up -> state='failed', zero candidate_spec persisted, snapshot unpinned.
        give_up_router = _make_fake_explorer_router(
            [
                RawLLMOutcome(
                    text=ExplorerActionEnvelope(
                        GiveUpAction(reason="Page requires JS login")
                    ).model_dump_json(),
                    prompt_tokens=60,
                    completion_tokens=20,
                    total_tokens=80,
                )
            ]
        )
        give_up_service = ExploreService(
            db=db,
            fetcher=_StubFetcher(),
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=give_up_router,
        )
        gu_src, gu_sess = await give_up_service.start_new_source_explore(
            name="JS Login Page",
            seed_url="https://example.org/login-only",
            fetch_tier="static_http",
        )
        gu_done = await give_up_service.wait_for_session(gu_sess.session_id, timeout_s=5.0)
        assert gu_done.state == "failed"
        assert gu_done.candidate_spec is None
        assert gu_done.failure_reason is not None and "JS login" in gu_done.failure_reason
        assert gu_done.snapshot_bundle_id is not None
        gu_snap = await db.run(
            lambda conn: SnapshotRepository.get(conn, gu_done.snapshot_bundle_id or "")
        )
        assert gu_snap is not None and gu_snap.pinned is False
        await give_up_service.delete_unapproved_source(gu_src.source_id)

        # 3. Global max 1 active explore session (409) + shared per-source lock (C9).
        gate = asyncio.Event()
        fetch_started = asyncio.Event()
        gated_fetcher = _StubFetcher(gate=gate, started=fetch_started)
        router_ok = _make_fake_explorer_router(
            [
                RawLLMOutcome(
                    text=_make_propose_json(),
                    prompt_tokens=100,
                    completion_tokens=80,
                    total_tokens=180,
                ),
                RawLLMOutcome(
                    text=_make_finish_json(),
                    prompt_tokens=120,
                    completion_tokens=40,
                    total_tokens=160,
                ),
            ]
        )
        service = ExploreService(
            db=db,
            fetcher=gated_fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=router_ok,
        )
        spy.events.clear()
        src1, sess1 = await service.start_new_source_explore(
            name="Scholarships v1",
            seed_url="http://127.0.0.1:8765/announcements",
            goal="Track scholarship titles and amounts",
        )
        await asyncio.wait_for(fetch_started.wait(), timeout=2.0)

        # Second concurrent explore across ANY source -> ExploreConflictError (409).
        with pytest.raises(ExploreConflictError):
            await service.start_new_source_explore(
                name="Concurrent Second Source",
                seed_url="https://example.org/other",
            )
        # Orchestrator shares the per-source lock -> RunAlreadyInProgressError!
        with pytest.raises(RunAlreadyInProgressError):
            await orchestrator.run_source(src1.source_id)
        # Deleting while running -> ExploreConflictError!
        with pytest.raises(ExploreConflictError):
            await service.delete_unapproved_source(src1.source_id)
        # Ensure lock has zero queued waiters.
        source1_lock = orchestrator.get_source_lock(src1.source_id)
        assert source1_lock.locked()
        assert not getattr(source1_lock, "_waiters", None)

        # Release fetch gate and wait for awaiting_approval.
        gate.set()
        awaiting_sess = await service.wait_for_session(sess1.session_id, timeout_s=5.0)
        assert awaiting_sess.state == "awaiting_approval"
        assert awaiting_sess.snapshot_bundle_id is not None
        assert awaiting_sess.candidate_spec is not None
        assert awaiting_sess.preview_record_count == 3
        assert awaiting_sess.turns_used == 2
        assert awaiting_sess.total_tokens == 340
        assert not source1_lock.locked()

        # Snapshot referenced by awaiting_approval MUST be pinned in SQLite.
        snap_row = await db.run(
            lambda conn: SnapshotRepository.get(conn, awaiting_sess.snapshot_bundle_id or "")
        )
        assert snap_row is not None and snap_row.pinned is True

        # 4. Approve session -> atomic v1 spec, schema_locked=1, probation 0/2, SSE events.
        spy.events.clear()
        approved_src, approved_sess, saved_spec = await service.approve_session(sess1.session_id)
        assert approved_src.active_spec_version == 1
        assert approved_src.schema_locked is True
        assert approved_src.graduation_state == "probation"
        assert approved_src.probation_verified_runs == 0
        assert approved_sess.state == "approved"
        assert saved_spec.version == 1
        assert any(
            isinstance(ev, ExploreUpdatedEvent)
            and ev.payload.session_id == sess1.session_id
            and ev.payload.state == "approved"
            for ev in spy.events
        )
        assert any(
            isinstance(ev, GraduationChangedEvent)
            and ev.payload.previous_state == "exploring"
            and ev.payload.new_state == "probation"
            and ev.payload.reason == "explore_approved"
            and ev.run_id is None
            for ev in spy.events
        )

        # Double-approve -> ExploreConflictError (409).
        with pytest.raises(ExploreConflictError):
            await service.approve_session(sess1.session_id)

        # Deleting an approved source -> ExploreConflictError (409).
        with pytest.raises(ExploreConflictError):
            await service.delete_unapproved_source(approved_src.source_id)

        # 5. Seed existing records + change_events + feedback + last_run_at + suspect state
        #    to verify confirm_schema_reset (m10 + D5).
        now_ts = datetime.now(UTC)
        hist_run_ts = now_ts - timedelta(hours=1)

        def _seed_records_and_events(conn: Any) -> None:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_unrelated_fb",
                    name="Unrelated Source",
                    seed_url="https://example.org/unrelated",
                    active_spec_version=None,
                    graduation_state="exploring",
                    created_at=now_ts - timedelta(hours=2),
                    updated_at=now_ts - timedelta(hours=2),
                ),
            )
            RecordRepository.insert(
                conn,
                approved_src.source_id,
                Record(
                    record_key="ITEM-1",
                    data={"id": "ITEM-1", "title": "Old Item", "amount": 100},
                    status="active",
                    first_seen=now_ts - timedelta(hours=2),
                    last_seen=hist_run_ts,
                ),
            )
            # Insert a dummy run so change_events FK is satisfied.
            from faren.storage.repositories import RunRepository, RunRow

            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_hist_1",
                    source_id=approved_src.source_id,
                    spec_version=1,
                    status="ok",
                    started_at=hist_run_ts,
                    finished_at=hist_run_ts,
                    duration_ms=10.0,
                    records_extracted=1,
                    changes_detected=1,
                ),
            )
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id="evt_hist_1",
                    source_id=approved_src.source_id,
                    run_id="run_hist_1",
                    record_key="ITEM-1",
                    kind="new",
                    changed_fields=["title"],
                    before=None,
                    after={"id": "ITEM-1", "title": "Old Item", "amount": 100},
                    quarantined=False,
                    created_at=hist_run_ts,
                ),
            )
            FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_reset_target",
                    source_id=approved_src.source_id,
                    record_key="ITEM-1",
                    event_id="evt_hist_1",
                    vote="up",
                    note="Old schema feedback",
                    created_at=hist_run_ts,
                    updated_at=hist_run_ts,
                ),
            )
            FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_unrelated_keep",
                    source_id="src_unrelated_fb",
                    record_key="OTHER-1",
                    vote="down",
                    note="Must survive reset of another source",
                    created_at=hist_run_ts,
                    updated_at=hist_run_ts,
                ),
            )
            SourceRepository.update(
                conn,
                approved_src.model_copy(
                    update={
                        "baseline_established": True,
                        "consecutive_suspect_runs": 2,
                        "health_state": "suspect",
                        "last_run_at": hist_run_ts,
                        "last_healthy_at": hist_run_ts,
                        "last_healthy_bundle_id": awaiting_sess.snapshot_bundle_id,
                        "updated_at": max(now_ts, approved_src.updated_at),
                    }
                ),
            )

        await db.run(_seed_records_and_events)

        # 6. Schema Lock violation on approve (confirm_schema_reset=False) -> ExploreConflictError.
        #    Insert a tampered awaiting_approval session with mismatched schema type (amount: str).
        tampered_spec = SourceSpec(
            version=2,
            fetch_plan=FetchPlan(seed_urls=[approved_src.seed_url]),
            record_schema=_make_schema(amount_type="str"),
            record_key=["id"],
            expectations=Expectations(min_records=1),
            extractor=ExtractorCode(source=_DYNAMIC_EXTRACTOR_CODE),
            author="explore",
        )
        tampered_sess = ExploreSessionRow(
            session_id="exp_tampered_lock",
            source_id=approved_src.source_id,
            state="awaiting_approval",
            seed_url=approved_src.seed_url,
            confirm_schema_reset=False,
            candidate_spec=tampered_spec,
            preview_records=[{"id": "ITEM-1", "title": "T", "amount": "1500"}],
            preview_record_count=1,
            created_at=now_ts,
            updated_at=now_ts,
            finished_at=now_ts,
        )
        await db.run(lambda conn: ExploreSessionRepository.insert(conn, tampered_sess))
        with pytest.raises(ExploreConflictError, match="[Ss]chema"):
            await service.approve_session("exp_tampered_lock")

        # 6b. Schema Lock permits FieldDef.label-only differences on approve without reset.
        label_only_spec = SourceSpec(
            version=2,
            fetch_plan=FetchPlan(seed_urls=[approved_src.seed_url]),
            record_schema=_make_schema(title_label="Duyuru Başlığı"),
            record_key=["id"],
            expectations=Expectations(min_records=1),
            extractor=ExtractorCode(source=_DYNAMIC_EXTRACTOR_CODE),
            author="explore",
        )
        label_sess = ExploreSessionRow(
            session_id="exp_label_only_ok",
            source_id=approved_src.source_id,
            state="awaiting_approval",
            seed_url=approved_src.seed_url,
            confirm_schema_reset=False,
            candidate_spec=label_only_spec,
            preview_records=[{"id": "ITEM-1", "title": "T", "amount": 1500}],
            preview_record_count=1,
            created_at=now_ts + timedelta(seconds=1),
            updated_at=now_ts + timedelta(seconds=1),
            finished_at=now_ts + timedelta(seconds=1),
        )
        await db.run(lambda conn: ExploreSessionRepository.insert(conn, label_sess))
        label_src, label_approved_sess, label_saved = await service.approve_session(
            "exp_label_only_ok"
        )
        assert label_approved_sess.state == "approved"
        assert label_saved.version == 2
        assert label_src.active_spec_version == 2
        # Existing record, last_run_at, and feedback preserved (confirm_schema_reset=False).
        assert (
            len(await db.run(lambda conn: RecordRepository.list_all(conn, label_src.source_id)))
            == 1
        )
        assert label_src.last_run_at == hist_run_ts
        assert (
            len(
                await db.run(
                    lambda conn: FeedbackRepository.list_for_source(conn, label_src.source_id)
                )
            )
            == 1
        )

        # 6c. When orchestrator holds the per-source lock, start_reexplore fails fast with 409
        #     without queuing waiters in lock._waiters.
        busy_lock = orchestrator.get_source_lock(approved_src.source_id)
        async with busy_lock:
            with pytest.raises(ExploreConflictError):
                await service.start_reexplore(approved_src.source_id)
            assert not getattr(busy_lock, "_waiters", None)

        # 7. start_reexplore with confirm_schema_reset=True -> rejects prior awaiting_approval,
        #    moves source to exploring, approves schema v3, clears records & resets baseline/health
        #    while keeping change_events intact!
        reset_schema = _make_schema(amount_type="float")
        reset_router = _make_fake_explorer_router(
            [
                RawLLMOutcome(
                    text=_make_propose_json(schema=reset_schema),
                    prompt_tokens=90,
                    completion_tokens=70,
                    total_tokens=160,
                ),
                RawLLMOutcome(
                    text=_make_finish_json("Schema reset approved"),
                    prompt_tokens=90,
                    completion_tokens=30,
                    total_tokens=120,
                ),
            ]
        )
        reset_service = ExploreService(
            db=db,
            fetcher=_StubFetcher(),
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=reset_router,
        )
        reexplore_sess = await reset_service.start_reexplore(
            approved_src.source_id,
            feedback_note="Switch amount to float",
            confirm_schema_reset=True,
        )
        # Prior awaiting_approval session MUST have been marked rejected.
        prior_tampered = await db.run(
            lambda conn: ExploreSessionRepository.get(conn, "exp_tampered_lock")
        )
        assert prior_tampered is not None and prior_tampered.state == "rejected"
        # Goal inherited from earlier session.
        assert reexplore_sess.goal == "Track scholarship titles and amounts"
        assert reexplore_sess.confirm_schema_reset is True

        reexplore_ready = await reset_service.wait_for_session(
            reexplore_sess.session_id, timeout_s=5.0
        )
        assert reexplore_ready.state == "awaiting_approval"

        reset_src, reset_approved_sess, reset_spec = await reset_service.approve_session(
            reexplore_sess.session_id
        )
        assert reset_approved_sess.state == "approved"
        assert reset_spec.version == 3
        assert reset_src.active_spec_version == 3
        assert reset_src.schema_locked is True
        assert reset_src.graduation_state == "probation"
        assert reset_src.probation_verified_runs == 0
        assert reset_src.baseline_established is False
        assert reset_src.consecutive_suspect_runs == 0
        assert reset_src.health_state == "healthy"
        assert reset_src.last_run_at is None  # m10: clears stale "Son kontrolde" summary
        assert reset_src.last_healthy_at is None
        assert reset_src.last_healthy_bundle_id is None
        assert (
            await db.run(
                lambda conn: ChangeEventRepository.latest_run_summary(
                    conn, reset_src.source_id, last_run_at=reset_src.last_run_at
                )
            )
            is None
        )
        # Records and stale feedback cleared (D5), unrelated feedback & change_events preserved!
        assert await db.run(lambda conn: RecordRepository.list_all(conn, reset_src.source_id)) == []
        assert (
            await db.run(lambda conn: FeedbackRepository.list_for_source(conn, reset_src.source_id))
            == []
        )
        assert (
            await db.run(lambda conn: FeedbackRepository.get(conn, "fb_unrelated_keep")) is not None
        )
        assert (
            await db.run(
                lambda conn: ChangeEventRepository.count_by_source(conn, reset_src.source_id)
            )
            == 1
        )

        # 8. reject_session(retry=True) and reject_session(retry=False) + delete_unapproved_source
        #    cleaning up snapshot files on disk!
        retry_router = _make_fake_explorer_router(
            [
                RawLLMOutcome(text=_make_propose_json(), prompt_tokens=50, total_tokens=90),
                RawLLMOutcome(text=_make_finish_json(), prompt_tokens=50, total_tokens=80),
                RawLLMOutcome(text=_make_propose_json(), prompt_tokens=50, total_tokens=90),
                RawLLMOutcome(text=_make_finish_json(), prompt_tokens=50, total_tokens=80),
            ]
        )
        retry_service = ExploreService(
            db=db,
            fetcher=_StubFetcher(),
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=retry_router,
        )
        del_src, del_sess1 = await retry_service.start_new_source_explore(
            name="Temporary Source",
            seed_url="https://example.org/temp",
            goal="Track temp items",
        )
        del_ready1 = await retry_service.wait_for_session(del_sess1.session_id, timeout_s=5.0)
        assert del_ready1.state == "awaiting_approval"
        assert del_ready1.snapshot_bundle_id is not None

        rejected_1, retried_2 = await retry_service.reject_session(
            del_sess1.session_id,
            feedback_note="Include award amount",
            retry=True,
        )
        assert rejected_1.state == "rejected"
        assert rejected_1.feedback_note == "Include award amount"
        assert retried_2 is not None
        assert retried_2.goal == "Track temp items"
        assert retried_2.feedback_note == "Include award amount"

        del_ready2 = await retry_service.wait_for_session(retried_2.session_id, timeout_s=5.0)
        assert del_ready2.state == "awaiting_approval"
        assert del_ready2.snapshot_bundle_id is not None

        # Reject without retry.
        rejected_2, none_next = await retry_service.reject_session(
            retried_2.session_id,
            feedback_note="Cancel for now",
            retry=False,
        )
        assert rejected_2.state == "rejected"
        assert none_next is None

        # Confirm snapshot files exist on disk before delete, and are completely removed after!
        src_snap_dir = snapshot_dir / del_src.source_id
        assert src_snap_dir.is_dir()
        assert any(src_snap_dir.rglob("*.bin"))
        await retry_service.delete_unapproved_source(del_src.source_id)
        assert await db.run(lambda conn: SourceRepository.get(conn, del_src.source_id)) is None
        assert not src_snap_dir.exists()

        # 9. Shutdown close() cancels active explore task and marks DB session 'failed' (C9).
        cancel_gate = asyncio.Event()
        cancel_started = asyncio.Event()
        cancel_fetcher = _StubFetcher(gate=cancel_gate, started=cancel_started)
        cancel_service = ExploreService(
            db=db,
            fetcher=cancel_fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=_make_fake_explorer_router([]),
        )
        spy.events.clear()
        cancel_src, cancel_sess = await cancel_service.start_new_source_explore(
            name="Will Be Cancelled",
            seed_url="https://example.org/cancel",
        )
        await asyncio.wait_for(cancel_started.wait(), timeout=2.0)
        await cancel_service.close()

        after_cancel = await db.run(
            lambda conn: ExploreSessionRepository.get(conn, cancel_sess.session_id)
        )
        assert after_cancel is not None
        assert after_cancel.state == "failed"
        assert after_cancel.failure_reason == "Exploration cancelled during shutdown"
        assert not orchestrator.get_source_lock(cancel_src.source_id).locked()
        assert any(
            isinstance(ev, ExploreUpdatedEvent)
            and ev.payload.session_id == cancel_sess.session_id
            and ev.payload.state == "failed"
            for ev in spy.events
        )

        # 9b. Calling start on an already-closed ExploreService fails fast with conflict.
        with pytest.raises(ExploreConflictError, match="shutting down"):
            await cancel_service.start_new_source_explore(
                name="After Close",
                seed_url="https://example.org/after-close",
            )

        # 9c. Pre-entry immediate close() (no intermediate await before close) ALSO transitions
        #     the DB session to 'failed' and releases the per-source lock cleanly!
        immediate_service = ExploreService(
            db=db,
            fetcher=cancel_fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=_make_fake_explorer_router([]),
        )
        immediate_src, immediate_sess = await immediate_service.start_new_source_explore(
            name="Cancelled Before First Tick",
            seed_url="https://example.org/cancel-immediate",
        )
        await immediate_service.close()
        after_immediate = await db.run(
            lambda conn: ExploreSessionRepository.get(conn, immediate_sess.session_id)
        )
        assert after_immediate is not None
        assert after_immediate.state == "failed"
        assert after_immediate.failure_reason == "Exploration cancelled during shutdown"
        assert not orchestrator.get_source_lock(immediate_src.source_id).locked()

        # Missing session lookup raises ExploreSessionNotFoundError (404).
        with pytest.raises(ExploreSessionNotFoundError):
            await service.approve_session("exp_does_not_exist")

        # 10. Seed a stale 'running' explore session to test SQLite-level conflict guard AND
        #     startup sweep in create_app lifespan.
        stale_sess = ExploreSessionRow(
            session_id="exp_stale_crash",
            source_id=cancel_src.source_id,
            state="running",
            seed_url=cancel_src.seed_url,
            created_at=datetime.now(UTC) - timedelta(minutes=10),
            updated_at=datetime.now(UTC) - timedelta(minutes=10),
        )
        await db.run(lambda conn: ExploreSessionRepository.insert(conn, stale_sess))
        # Even with no in-memory active task, SQLite has_any_running blocks a new explore (C9).
        with pytest.raises(ExploreConflictError, match="already running"):
            await service.start_new_source_explore(
                name="Blocked By DB Running Row",
                seed_url="https://example.org/db-guard",
            )
    finally:
        await db.close()

    # Boot FastAPI lifespan on the same DB -> stale running explore session swept to 'failed'!
    monkeypatch.delenv(OPENROUTER_API_KEY_ENV, raising=False)
    app = create_app(
        db_path=db_path,
        secrets_env_path=tmp_path / "nonexistent.env",
    )
    with caplog.at_level(logging.WARNING, logger="faren.api.app"):
        async with _lifespan_client(app):
            swept = await app.state.db.run(
                lambda conn: ExploreSessionRepository.get(conn, "exp_stale_crash")
            )
            assert swept is not None
            assert swept.state == "failed"
            assert swept.finished_at is not None
            assert swept.failure_reason is not None
    assert any("explore session" in rec.message.lower() for rec in caplog.records)


async def test_app_lifespan_wires_real_llm_router_with_budget_clock_redaction_and_aclose(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """m1: real LLMRouter lifespan wiring (budget, shared clock, log redaction, aclose, DB models)."""  # noqa: E501
    synthetic_key = "sk-or-v1-synthetic-lifespan-test-secret-0123456789abcdef"
    env_file = tmp_path / "test_secrets.env"
    env_file.write_text(f"{OPENROUTER_API_KEY_ENV}={synthetic_key}\n", encoding="utf-8")

    monkeypatch.delenv(OPENROUTER_API_KEY_ENV, raising=False)
    monkeypatch.delenv(FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV, raising=False)

    orig_factory = logging.getLogRecordFactory()
    db_path = tmp_path / "wired_llm.db"
    app = create_app(db_path=db_path, secrets_env_path=env_file)

    # Pre-lifespan state is uninitialized and disk-free.
    assert app.state.llm is None
    assert app.state.llm_configured is False
    assert app.state.llm_transport is None
    assert app.state.explore_service is None
    assert not db_path.exists()

    shutdown_order: list[str] = []

    async with _lifespan_client(app) as client:
        assert (await client.get("/api/health")).status_code == 200
        assert app.state.llm_configured is True
        router = app.state.llm
        assert isinstance(router, LLMRouter)
        assert router.global_daily_token_budget == DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET
        assert isinstance(router.budget_store, SqliteTokenBudgetStore)
        assert router.budget_store.db is app.state.db
        assert isinstance(router.rpm_limiter, KeyedRpmLimiter)
        # Shared monotonic clock between KeyedRpmLimiter and LLMRouter (m1).
        assert router.rpm_limiter._clock is router._clock
        assert isinstance(app.state.llm_transport, OpenAICompatTransport)
        assert isinstance(app.state.explore_service, ExploreService)
        assert app.state.orchestrator._llm is router
        assert app.state.explore_service._llm is router

        # Process-wide log redaction is active BEFORE any LLM call!
        caplog.clear()
        test_logger = logging.getLogger("faren.tests.m1_redaction_probe")
        with caplog.at_level(logging.INFO, logger="faren.tests.m1_redaction_probe"):
            test_logger.info("Simulated header leak key=%s", synthetic_key)
        probe_records = [
            rec for rec in caplog.records if rec.name == "faren.tests.m1_redaction_probe"
        ]
        assert len(probe_records) == 1
        assert synthetic_key not in probe_records[0].getMessage()
        assert "[REDACTED]" in probe_records[0].getMessage()

        # Spy on shutdown ordering: explore_service.close -> llm_transport.aclose -> db.close.
        orig_explore_close = app.state.explore_service.close
        orig_transport_aclose = app.state.llm_transport.aclose
        orig_db_close = app.state.db.close

        async def _spy_explore_close() -> None:
            shutdown_order.append("explore.close")
            await orig_explore_close()

        async def _spy_transport_aclose() -> None:
            shutdown_order.append("transport.aclose")
            await orig_transport_aclose()

        async def _spy_db_close() -> None:
            shutdown_order.append("db.close")
            await orig_db_close()

        monkeypatch.setattr(app.state.explore_service, "close", _spy_explore_close)
        monkeypatch.setattr(app.state.llm_transport, "aclose", _spy_transport_aclose)
        monkeypatch.setattr(app.state.db, "close", _spy_db_close)

    # Shutdown closed everything in the required order and restored the log record factory!
    assert shutdown_order == ["explore.close", "transport.aclose", "db.close"]
    assert logging.getLogRecordFactory() is orig_factory
    assert app.state.llm is None
    assert app.state.llm_configured is False
    assert app.state.llm_transport is None
    assert app.state.explore_service is None

    # Env override for FAREN_GLOBAL_DAILY_TOKEN_BUDGET works and invalid values fail closed.
    monkeypatch.setenv(FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV, "250000")
    app_custom_budget = create_app(db_path=db_path, secrets_env_path=env_file)
    async with _lifespan_client(app_custom_budget):
        assert app_custom_budget.state.llm.global_daily_token_budget == 250_000

    for bad_env in ("0", "-5", "not-an-int"):
        monkeypatch.setenv(FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV, bad_env)
        bad_app = create_app(db_path=db_path, secrets_env_path=env_file)
        with pytest.raises(ValueError, match=FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV):
            async with _lifespan_client(bad_app):
                pass
    monkeypatch.delenv(FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV, raising=False)

    # Persisted loopback openai_compat target in model_configs works with NO OpenRouter key!
    loopback_db_path = tmp_path / "loopback_models.db"
    seed_db = Database(loopback_db_path)
    await seed_db.initialize()
    try:
        await seed_db.run(
            lambda conn: ModelConfigRepository.upsert_row(
                conn,
                ModelConfigRow(
                    role="explorer",
                    priority=0,
                    target_name="local-ollama",
                    provider="openai_compat",
                    model="qwen2.5:7b",
                    base_url="http://127.0.0.1:11434/v1",
                ),
            )
        )
    finally:
        await seed_db.close()

    loopback_app = create_app(
        db_path=loopback_db_path,
        secrets_env_path=tmp_path / "missing.env",
        global_daily_token_budget=500_000,
    )
    async with _lifespan_client(loopback_app):
        assert loopback_app.state.llm_configured is True
        assert isinstance(loopback_app.state.llm, LLMRouter)
        assert loopback_app.state.llm.global_daily_token_budget == 500_000
        assert [t.name for t in loopback_app.state.llm.config.chains["explorer"]] == [
            "local-ollama"
        ]


async def test_app_starts_cleanly_without_api_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """m1: app boots cleanly with llm=None/llm_configured=False when no API key is configured."""
    monkeypatch.delenv(OPENROUTER_API_KEY_ENV, raising=False)
    monkeypatch.delenv(FAREN_GLOBAL_DAILY_TOKEN_BUDGET_ENV, raising=False)

    db_path = tmp_path / "nokey.db"
    app = create_app(
        db_path=db_path,
        secrets_env_path=tmp_path / "does_not_exist.env",
    )
    async with _lifespan_client(app) as client:
        resp = await client.get("/api/health")
        assert resp.status_code == 200
        assert app.state.llm is None
        assert app.state.llm_configured is False
        assert app.state.llm_transport is None
        assert isinstance(app.state.explore_service, ExploreService)

        with pytest.raises(LLMNotConfiguredError):
            await app.state.explore_service.start_new_source_explore(
                name="Should Fail 503",
                seed_url="https://example.org/grants",
            )
        assert await app.state.db.run(SourceRepository.list_all) == []

    # Explicit ForbiddenLLM also sets llm_configured=False without touching ForbiddenLLM attrs.
    forbidden_app = create_app(
        db_path=tmp_path / "forbidden.db",
        llm=ForbiddenLLM(),
    )
    async with _lifespan_client(forbidden_app):
        assert forbidden_app.state.llm_configured is False
        assert isinstance(forbidden_app.state.llm, ForbiddenLLM)


async def test_app_health_pin_source_separate_rundir_lock_and_cli_lock_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """m3 + m4: sandbox_image_pin_source, external sandbox_run_base_dir lock, clean CLI lock exit."""  # noqa: E501
    monkeypatch.delenv(OPENROUTER_API_KEY_ENV, raising=False)
    monkeypatch.delenv(FAREN_SANDBOX_IMAGE_DIGEST_ENV, raising=False)
    missing_env = tmp_path / "missing.env"

    # 1. sandbox_image_pin_source: 'none' -> 'file' -> 'env'; corrupt file fails closed to 'none'.
    pin_data = tmp_path / "pin_data"
    pin_db = pin_data / "faren.db"

    app_none = create_app(db_path=pin_db, secrets_env_path=missing_env, llm=ForbiddenLLM())
    with caplog.at_level(logging.INFO, logger="faren.api.app"):
        async with _lifespan_client(app_none):
            assert app_none.state.sandbox_image_pin_source == "none"
    assert any(
        "pin source" in rec.message.lower() and "none" in rec.message.lower()
        for rec in caplog.records
    )

    caplog.clear()
    file_digest = "sha256:" + "a" * 64
    write_persisted_sandbox_image_id(pin_data / SANDBOX_IMAGE_ID_FILENAME, file_digest)
    app_file = create_app(db_path=pin_db, secrets_env_path=missing_env, llm=ForbiddenLLM())
    with caplog.at_level(logging.INFO, logger="faren.api.app"):
        async with _lifespan_client(app_file):
            assert app_file.state.sandbox_image_pin_source == "file"
    assert any(
        "pin source" in rec.message.lower() and "file" in rec.message.lower()
        for rec in caplog.records
    )

    caplog.clear()
    env_digest = "sha256:" + "b" * 64
    monkeypatch.setenv(FAREN_SANDBOX_IMAGE_DIGEST_ENV, env_digest)
    app_env = create_app(db_path=pin_db, secrets_env_path=missing_env, llm=ForbiddenLLM())
    with caplog.at_level(logging.INFO, logger="faren.api.app"):
        async with _lifespan_client(app_env):
            assert app_env.state.sandbox_image_pin_source == "env"
    assert any(
        "pin source" in rec.message.lower() and "env" in rec.message.lower()
        for rec in caplog.records
    )
    monkeypatch.delenv(FAREN_SANDBOX_IMAGE_DIGEST_ENV, raising=False)

    # Corrupt pin file -> fails closed to _UnavailableCodeSandboxRunner with pin_source == 'none'.
    (pin_data / SANDBOX_IMAGE_ID_FILENAME).write_text("corrupt-pin\n", encoding="utf-8")
    app_corrupt = create_app(db_path=pin_db, secrets_env_path=missing_env, llm=ForbiddenLLM())
    async with _lifespan_client(app_corrupt):
        assert app_corrupt.state.sandbox_image_pin_source == "none"

    # 2. Separate sandbox_run_base_dir outside data_dir acquires its own DataDirInstanceLock (m4).
    shared_runs = tmp_path / "external_runs"
    app_a = create_app(
        db_path=tmp_path / "inst_a" / "faren.db",
        sandbox_run_base_dir=shared_runs,
        secrets_env_path=missing_env,
        llm=ForbiddenLLM(),
    )
    app_b = create_app(
        db_path=tmp_path / "inst_b" / "faren.db",
        sandbox_run_base_dir=shared_runs,
        secrets_env_path=missing_env,
        llm=ForbiddenLLM(),
    )
    app_mem_ext = create_app(
        db_path=Path(":memory:"),
        sandbox_run_base_dir=shared_runs,
        secrets_env_path=missing_env,
        llm=ForbiddenLLM(),
    )
    async with _lifespan_client(app_a):
        assert (shared_runs / INSTANCE_LOCK_FILENAME).exists()
        with pytest.raises(InstanceLockError, match="Another FarenAI instance"):
            async with _lifespan_client(app_b):
                pass
        with pytest.raises(InstanceLockError, match="Another FarenAI instance"):
            async with _lifespan_client(app_mem_ext):
                pass
    # Released cleanly after app_a exits.
    async with _lifespan_client(app_b):
        assert (shared_runs / INSTANCE_LOCK_FILENAME).exists()

    # sandbox_run_base_dir inside data_dir does NOT self-deadlock on double lock.
    nested_data = tmp_path / "nested_data"
    app_nested = create_app(
        db_path=nested_data / "faren.db",
        sandbox_run_base_dir=nested_data / "custom-runs",
        secrets_env_path=missing_env,
        llm=ForbiddenLLM(),
    )
    async with _lifespan_client(app_nested) as client:
        assert (await client.get("/api/health")).status_code == 200
        assert not (nested_data / "custom-runs" / INSTANCE_LOCK_FILENAME).exists()

    # 3. CLI InstanceLockError formatting (m4): `faren` and `faren demo` exit 1 without traceback!
    locked_dir = tmp_path / "locked_cli_data"
    locked_db = locked_dir / "faren.db"
    holder = DataDirInstanceLock(locked_dir / INSTANCE_LOCK_FILENAME)
    holder.acquire()
    try:
        sub_env = os.environ.copy()
        sub_env.pop(OPENROUTER_API_KEY_ENV, None)

        async def _run_cli_subproc(*cli_args: str) -> tuple[int, str, str]:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "faren",
                *cli_args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=sub_env,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=15.0)
            rc = proc.returncode if proc.returncode is not None else -1
            return rc, stdout_b.decode("utf-8"), stderr_b.decode("utf-8")

        # (a) `faren demo` via real subprocess -> exit code 1, clean Error: line, zero traceback.
        demo_rc, demo_out, demo_err = await _run_cli_subproc(
            "demo",
            "--db-path",
            str(locked_db),
            "--port",
            "18401",
            "--fixture-port",
            "18402",
        )
        assert demo_rc == 1, f"stderr={demo_err!r}"
        assert "Error:" in demo_err
        assert "Another FarenAI instance" in demo_err
        assert "Traceback" not in demo_err
        assert "Traceback" not in demo_out

        # (b) `faren` server via real subprocess -> exit code 1, clean Error: line, zero traceback.
        srv_rc, srv_out, srv_err = await _run_cli_subproc(
            "--db-path",
            str(locked_db),
            "--port",
            "18403",
        )
        assert srv_rc == 1, f"stderr={srv_err!r}"
        assert "Error:" in srv_err
        assert "Another FarenAI instance" in srv_err
        assert "Traceback" not in srv_err
        assert "Traceback" not in srv_out

        # (c) In-process main() calls (server & demo) convert InstanceLockError -> SystemExit(1).
        from faren.__main__ import _FarenUvicornServer

        def _raise_lock_on_run(_self: _FarenUvicornServer) -> None:
            raise InstanceLockError("Another FarenAI instance is holding the lock")

        monkeypatch.setattr(_FarenUvicornServer, "run", _raise_lock_on_run)
        capsys.readouterr()
        with pytest.raises(SystemExit) as srv_exit:
            cli_main(["--db-path", str(locked_db), "--port", "18404"])
        assert srv_exit.value.code == 1
        captured = capsys.readouterr()
        assert "Error: Another FarenAI instance is holding the lock" in captured.err
        assert "Traceback" not in captured.err

        # Also test in-process demo main() in a worker thread (own event loop) against real flock!
        def _run_demo_main_in_thread() -> int:
            try:
                cli_main(
                    [
                        "demo",
                        "--db-path",
                        str(locked_db),
                        "--port",
                        "18405",
                        "--fixture-port",
                        "18406",
                    ]
                )
            except SystemExit as exc:
                return int(exc.code) if isinstance(exc.code, int) else -1
            return 0

        capsys.readouterr()
        demo_code = await asyncio.to_thread(_run_demo_main_in_thread)
        assert demo_code == 1
        demo_captured = capsys.readouterr()
        assert "Error:" in demo_captured.err
        assert "Another FarenAI instance" in demo_captured.err
        assert "Traceback" not in demo_captured.err
    finally:
        holder.release()


async def test_default_create_app_in_non_live_tests_is_isolated_from_host_secrets(
    tmp_path: Path,
) -> None:
    """Critical #1: default create_app in non-llm_live tests never reads the host secrets file."""
    from faren.llm import DEFAULT_SECRETS_ENV_PATH

    assert DEFAULT_SECRETS_ENV_PATH == Path("~/.config/faren/.env")
    app = create_app(db_path=tmp_path / "isolated_default.db")
    async with _lifespan_client(app) as client:
        assert (await client.get("/api/health")).status_code == 200
        assert app.state.llm is None
        assert app.state.llm_configured is False
        assert app.state.llm_transport is None


async def test_explore_persist_snapshot_tx_failure_marks_session_failed_without_fk_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Important #1: _persist_snapshot_tx failure marks session 'failed' with bundle_id=None."""
    db = Database(tmp_path / "snap_tx_fail.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        spy = _SpyPublisher()
        fetch_policy = FetchPolicy()
        fetcher = _StubFetcher()
        sandbox = _StubSandboxRunner()
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            event_publisher=spy,
            llm=ForbiddenLLM(),
        )
        service = ExploreService(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=_make_fake_explorer_router([]),
        )

        def _failing_snapshot_insert(*_args: Any, **_kwargs: Any) -> Any:
            raise sqlite3.OperationalError("simulated snapshot insert error")

        monkeypatch.setattr(SnapshotRepository, "insert", staticmethod(_failing_snapshot_insert))

        src, sess = await service.start_new_source_explore(
            name="Snapshot Insert Fails",
            seed_url="https://example.org/snap-fail",
        )
        terminal = await service.wait_for_session(sess.session_id, timeout_s=5.0)
        assert terminal.state == "failed"
        assert terminal.snapshot_bundle_id is None
        assert terminal.failure_reason is not None
        assert "simulated snapshot insert error" in terminal.failure_reason
        assert await db.run(ExploreSessionRepository.has_any_running) is False
        assert not orchestrator.get_source_lock(src.source_id).locked()
    finally:
        await db.close()


async def test_explore_close_during_inflight_start_and_cancel_during_db_run_clean_up_running_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Important #2 & #3 + Minor #1/#2: close/cancel mid-db.run cleans up, delete survives disk err."""  # noqa: E501
    db = Database(tmp_path / "inflight_close.db")
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        spy = _SpyPublisher()
        fetch_policy = FetchPolicy()
        fetcher = _StubFetcher()
        sandbox = _StubSandboxRunner()
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            event_publisher=spy,
            llm=ForbiddenLLM(),
        )

        # (1) close() called while start_new_source_explore is awaiting db.run -> prevents task
        #     spawn, marks inserted row 'failed', releases lock, and raises ExploreConflictError.
        service1 = ExploreService(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=_make_fake_explorer_router([]),
        )
        orig_db_run = db.run
        tx_entered = asyncio.Event()
        release_tx = threading.Event()
        intercepted_once = False

        async def _gated_db_run(fn: Any) -> Any:
            nonlocal intercepted_once
            if not intercepted_once and getattr(fn, "__name__", "") == "_create_tx":
                intercepted_once = True
                loop = asyncio.get_running_loop()

                def _wrapped_tx(conn: sqlite3.Connection) -> Any:
                    result = fn(conn)
                    loop.call_soon_threadsafe(tx_entered.set)
                    assert release_tx.wait(timeout=5.0)
                    return result

                return await orig_db_run(_wrapped_tx)
            return await orig_db_run(fn)

        monkeypatch.setattr(db, "run", _gated_db_run)

        start_task = asyncio.create_task(
            service1.start_new_source_explore(
                name="Mid Start Close",
                seed_url="https://example.org/mid-close",
            )
        )
        await asyncio.wait_for(tx_entered.wait(), timeout=2.0)
        close_task = asyncio.create_task(service1.close())
        await asyncio.sleep(0)
        release_tx.set()

        with pytest.raises(ExploreConflictError, match="shutting down"):
            await asyncio.wait_for(start_task, timeout=5.0)
        await asyncio.wait_for(close_task, timeout=5.0)

        assert service1._active_task is None
        assert await orig_db_run(ExploreSessionRepository.has_any_running) is False
        all_sources = await orig_db_run(SourceRepository.list_all)
        assert len(all_sources) == 1
        latest_s1 = await orig_db_run(
            lambda conn: ExploreSessionRepository.latest_for_source(conn, all_sources[0].source_id)
        )
        assert latest_s1 is not None and latest_s1.state == "failed"
        assert not orchestrator.get_source_lock(all_sources[0].source_id).locked()

        # (2) CancelledError arriving during await db.run after worker thread commits cleans up
        #     the orphaned 'running' row via shielded cleanup!
        monkeypatch.setattr(db, "run", orig_db_run)
        service2 = ExploreService(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=sandbox,
            orchestrator=orchestrator,
            fetch_policy=fetch_policy,
            event_publisher=spy,
            llm=_make_fake_explorer_router([]),
        )
        cancel_tx_entered = asyncio.Event()
        release_cancel_tx = threading.Event()
        cancel_intercepted = False

        async def _cancel_gated_run(fn: Any) -> Any:
            nonlocal cancel_intercepted
            if not cancel_intercepted and getattr(fn, "__name__", "") == "_create_tx":
                cancel_intercepted = True
                loop = asyncio.get_running_loop()

                def _wrapped_cancel_tx(conn: sqlite3.Connection) -> Any:
                    result = fn(conn)
                    loop.call_soon_threadsafe(cancel_tx_entered.set)
                    assert release_cancel_tx.wait(timeout=5.0)
                    return result

                return await orig_db_run(_wrapped_cancel_tx)
            return await orig_db_run(fn)

        monkeypatch.setattr(db, "run", _cancel_gated_run)
        cancel_start_task = asyncio.create_task(
            service2.start_new_source_explore(
                name="Mid Start Cancel",
                seed_url="https://example.org/mid-cancel",
            )
        )
        await asyncio.wait_for(cancel_tx_entered.wait(), timeout=2.0)
        cancel_start_task.cancel()
        release_cancel_tx.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(cancel_start_task, timeout=5.0)

        monkeypatch.setattr(db, "run", orig_db_run)
        assert service2._active_task is None
        assert await db.run(ExploreSessionRepository.has_any_running) is False
        sources_after_cancel = await db.run(SourceRepository.list_all)
        assert len(sources_after_cancel) == 2
        newest_src = next(s for s in sources_after_cancel if s.name == "Mid Start Cancel")
        newest_sess = await db.run(
            lambda conn: ExploreSessionRepository.latest_for_source(conn, newest_src.source_id)
        )
        assert newest_sess is not None and newest_sess.state == "failed"
        assert not orchestrator.get_source_lock(newest_src.source_id).locked()

        # (3) Minor #1: delete_unapproved_source swallows post-commit disk cleanup error cleanly.
        def _boom_cleanup(*_args: Any, **_kwargs: Any) -> list[str]:
            raise OSError("simulated disk permission error")

        monkeypatch.setattr(store, "cleanup_pruned_and_orphan_files", _boom_cleanup)
        await service2.delete_unapproved_source(newest_src.source_id)
        assert await db.run(lambda conn: SourceRepository.get(conn, newest_src.source_id)) is None

        # (4) Minor #2: schema_locked without active spec fails fast with ExploreConflictError,
        #     and reject_session(retry=True) resets non-exploring source back to 'exploring'.
        now_ts = datetime.now(UTC)
        locked_no_spec_src = all_sources[0]
        await db.run(
            lambda conn: SourceRepository.update(
                conn,
                locked_no_spec_src.model_copy(update={"schema_locked": True, "updated_at": now_ts}),
            )
        )
        with pytest.raises(ExploreConflictError, match="Schema Lock"):
            await service2.start_reexplore(locked_no_spec_src.source_id, confirm_schema_reset=False)

        # Unlock schema, place source in probation with an awaiting_approval session ->
        # reject_session(retry=True) transitions source back to 'exploring' and emits graduation.
        await db.run(
            lambda conn: (
                SourceRepository.update(
                    conn,
                    locked_no_spec_src.model_copy(
                        update={
                            "schema_locked": False,
                            "graduation_state": "probation",
                            "probation_verified_runs": 1,
                            "updated_at": now_ts + timedelta(seconds=1),
                        }
                    ),
                ),
                ExploreSessionRepository.insert(
                    conn,
                    ExploreSessionRow(
                        session_id="exp_retry_grad_check",
                        source_id=locked_no_spec_src.source_id,
                        state="awaiting_approval",
                        seed_url=locked_no_spec_src.seed_url,
                        created_at=now_ts + timedelta(seconds=1),
                        updated_at=now_ts + timedelta(seconds=1),
                        finished_at=now_ts + timedelta(seconds=1),
                    ),
                ),
            )
        )
        spy.events.clear()
        _, retried_sess = await service2.reject_session(
            "exp_retry_grad_check",
            feedback_note="Retry extraction",
            retry=True,
        )
        assert retried_sess is not None
        updated_retry_src = await db.run(
            lambda conn: SourceRepository.get(conn, locked_no_spec_src.source_id)
        )
        assert updated_retry_src is not None
        assert updated_retry_src.graduation_state == "exploring"
        assert updated_retry_src.probation_verified_runs == 0
        assert any(
            isinstance(ev, GraduationChangedEvent)
            and ev.payload.previous_state == "probation"
            and ev.payload.new_state == "exploring"
            for ev in spy.events
        )
        await service2.close()
    finally:
        await db.close()


async def test_app_lifespan_mid_startup_failure_closes_llm_transport_and_uninstalls_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mid-startup failure after LLM wiring still awaits llm_transport.aclose() & restores logs."""
    import faren.api.app as api_app_mod

    synthetic_key = "sk-or-v1-mid-startup-fail-secret-abcdef0123456789"
    env_file = tmp_path / "mid_fail.env"
    env_file.write_text(f"{OPENROUTER_API_KEY_ENV}={synthetic_key}\n", encoding="utf-8")

    orig_factory = logging.getLogRecordFactory()
    aclose_calls = 0
    orig_aclose = OpenAICompatTransport.aclose

    async def _spy_aclose(self: OpenAICompatTransport) -> None:
        nonlocal aclose_calls
        aclose_calls += 1
        await orig_aclose(self)

    def _boom_explore_service(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("boom after llm wiring")

    monkeypatch.setattr(OpenAICompatTransport, "aclose", _spy_aclose)
    monkeypatch.setattr(api_app_mod, "ExploreService", _boom_explore_service)

    app = create_app(db_path=tmp_path / "mid_fail.db", secrets_env_path=env_file)
    with pytest.raises(RuntimeError, match="boom after llm wiring"):
        async with _lifespan_client(app):
            pass

    assert aclose_calls == 1
    assert logging.getLogRecordFactory() is orig_factory
    assert app.state.llm is None
    assert app.state.llm_transport is None
    assert app.state.llm_configured is False
