"""Tests for SourceRunOrchestrator, ForbiddenLLM, commit-before-publish SSE, and layering audit."""

from __future__ import annotations

import ast
import asyncio
import functools
import hashlib
import logging
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from faren.agent.health_canary import HealthCanaryResult
from faren.api.sse import EventBus
from faren.events import (
    DiffComputedEvent,
    ExtractCompletedEvent,
    FetchCompletedEvent,
    HealthChangedEvent,
    RunFinishedEvent,
    RunStartedEvent,
    SSEEvent,
)
from faren.fetch.http_fetcher import FetchedDocument, FetchError, Tier1HttpFetcher
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import FetchPolicy
from faren.records.models import Expectations
from faren.sandbox.base import SandboxRequest, SandboxRunResult
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sources.builtin_extractors import (
    build_fixture_announcements_spec,
    create_default_builtin_registry,
)
from faren.sources.models import ExtractorCode, FetchPlan, SnapshotBundle, SourceSpec
from faren.sources.orchestrator import (
    RunAlreadyInProgressError,
    SourceNotFoundError,
    SourceRunOrchestrator,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    HealthCanaryOutcome,
    RecordRepository,
    RunRepository,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing import ForbiddenLLM as ExportedForbiddenLLM
from faren.testing.fixture_app import FixtureMode, render_fixture_html
from faren.testing.forbidden_llm import FORBIDDEN_LLM_ERROR_MESSAGE, ForbiddenLLM

_BASE_URL = "http://127.0.0.1:8765/announcements"
_T0 = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)


class _AdvancingClock:
    """Deterministic monotonic UTC clock advancing by 1 second per read."""

    def __init__(self, start: datetime = _T0, step_seconds: float = 1.0) -> None:
        self._current = start
        self._step = timedelta(seconds=step_seconds)

    def __call__(self) -> datetime:
        value = self._current
        self._current = self._current + self._step
        return value


class _ScriptedFixtureFetcher:
    """Deterministic fake Tier 1 fetcher backed by pure render_fixture_html modes."""

    def __init__(self, mode: FixtureMode = "v1") -> None:
        self.mode: FixtureMode = mode
        self.error: FetchError | None = None
        self.calls: list[FetchPlan] = []

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls.append(plan)
        if self.error is not None:
            raise self.error
        html_bytes = render_fixture_html(self.mode).encode("utf-8")
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=html_bytes,
                sha256=hashlib.sha256(html_bytes).hexdigest(),
            )
        ]


class _BlockingFetcher:
    """Fake fetcher holding a target source open on an asyncio.Event for concurrency tests."""

    def __init__(self, blocked_url: str) -> None:
        self._blocked_url = blocked_url
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        url = plan.seed_urls[0]
        if url == self._blocked_url:
            self.entered.set()
            await self.release.wait()
        html_bytes = render_fixture_html("v1").encode("utf-8")
        return [
            FetchedDocument(
                url=url,
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=html_bytes,
                sha256=hashlib.sha256(html_bytes).hexdigest(),
            )
        ]


class _CrashingSnapshotStore:
    """SnapshotStore proxy that can inject crashes on save_bundle or prune methods."""

    def __init__(
        self,
        inner: SnapshotStore,
        *,
        save_error: BaseException | None = None,
        prune_error: Exception | None = None,
    ) -> None:
        self._inner = inner
        self.save_error = save_error
        self.prune_error = prune_error
        self.prune_calls: list[tuple[str, frozenset[str]]] = []

    def save_bundle(
        self,
        source_id: str,
        documents: Sequence[FetchedDocument],
        *,
        fetched_at: datetime,
        bundle_id: str | None = None,
    ) -> SnapshotBundle:
        if self.save_error is not None:
            raise self.save_error
        return self._inner.save_bundle(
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
        self.prune_calls.append((source_id, frozenset(protected_bundle_ids)))
        if self.prune_error is not None:
            raise self.prune_error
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
        remaining_bundle_ids: AbstractSet[str],
    ) -> list[str]:
        if self.prune_error is not None:
            raise self.prune_error
        return self._inner.cleanup_pruned_and_orphan_files(
            source_id,
            pruned_bundle_ids,
            remaining_bundle_ids,
        )

    def prune_source(
        self,
        conn: sqlite3.Connection,
        source_id: str,
        *,
        now: datetime,
        protected_bundle_ids: AbstractSet[str] = frozenset(),
    ) -> tuple[list[str], list[str]]:
        self.prune_calls.append((source_id, frozenset(protected_bundle_ids)))
        if self.prune_error is not None:
            raise self.prune_error
        return self._inner.prune_source(
            conn,
            source_id,
            now=now,
            protected_bundle_ids=protected_bundle_ids,
        )


class _StaticSandboxRunner:
    """Fake SandboxRunner returning a caller-controlled SandboxRunResult."""

    def __init__(self, result: SandboxRunResult) -> None:
        self.result = result
        self.requests: list[SandboxRequest] = []

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        return self.result


class _CommitCheckingSpyPublisher:
    """Spy EventPublisher verifying every emitted SSE event sees committed SQLite rows on disk."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self.events: list[SSEEvent] = []
        self.observed_db_states: list[dict[str, Any]] = []

    def _open_readonly_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{self._db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def publish(self, event: SSEEvent) -> int:
        self.events.append(event)
        conn = self._open_readonly_conn()
        try:
            if isinstance(event, RunStartedEvent):
                run_row = RunRepository.get(conn, event.run_id)
                assert run_row is not None, "run.started published before runs row committed"
                assert run_row.status == "running"
                assert run_row.spec_version == event.payload.spec_version
                assert run_row.finished_at is None
                self.observed_db_states.append(
                    {"event_type": event.type, "run_status": run_row.status}
                )
            elif isinstance(event, FetchCompletedEvent):
                if event.payload.status == "ok":
                    assert event.payload.bundle_id is not None
                    snap_row = SnapshotRepository.get(conn, event.payload.bundle_id)
                    assert snap_row is not None, (
                        "fetch.completed(ok) published before snapshots row committed"
                    )
                    assert len(snap_row.bundle.documents) == event.payload.document_count
                    self.observed_db_states.append(
                        {"event_type": event.type, "bundle_id": snap_row.bundle_id}
                    )
                else:
                    run_row = RunRepository.get(conn, event.run_id)
                    assert run_row is not None
                    assert run_row.status == "fetch_error", (
                        "fetch.completed(fetch_error) published before runs row committed"
                    )
                    assert run_row.finished_at is not None
                    self.observed_db_states.append(
                        {"event_type": event.type, "run_status": run_row.status}
                    )
            elif isinstance(event, ExtractCompletedEvent):
                run_row = RunRepository.get(conn, event.run_id)
                assert run_row is not None
                assert run_row.status != "running", (
                    "extract.completed published before terminal run transaction committed"
                )
                assert run_row.finished_at is not None
                self.observed_db_states.append(
                    {"event_type": event.type, "run_status": run_row.status}
                )
            elif isinstance(event, DiffComputedEvent):
                run_row = RunRepository.get(conn, event.run_id)
                source_row = SourceRepository.get(conn, event.source_id)
                run_events = ChangeEventRepository.list_for_run(conn, event.run_id)
                active_count = SourceRepository.get_active_record_count(conn, event.source_id)
                assert run_row is not None and run_row.status != "running"
                assert source_row is not None
                if not event.payload.quarantined:
                    assert source_row.baseline_established is True
                self.observed_db_states.append(
                    {
                        "event_type": event.type,
                        "run_status": run_row.status,
                        "active_count": active_count,
                        "persisted_events": len(run_events),
                    }
                )
            elif isinstance(event, HealthChangedEvent):
                source_row = SourceRepository.get(conn, event.source_id)
                assert source_row is not None
                assert source_row.health_state == event.payload.new_state, (
                    "health.changed published before sources.health_state committed"
                )
                assert source_row.consecutive_suspect_runs == event.payload.consecutive_suspect_runs
                self.observed_db_states.append(
                    {
                        "event_type": event.type,
                        "health_state": source_row.health_state,
                        "consecutive_suspect_runs": source_row.consecutive_suspect_runs,
                    }
                )
            elif isinstance(event, RunFinishedEvent):
                run_row = RunRepository.get(conn, event.run_id)
                source_row = SourceRepository.get(conn, event.source_id)
                assert run_row is not None
                assert source_row is not None
                assert run_row.status == event.payload.status, (
                    "run.finished published before final runs.status committed"
                )
                assert run_row.finished_at is not None
                assert run_row.duration_ms is not None
                assert source_row.health_state == event.payload.health_state
                assert source_row.is_stale == event.payload.is_stale
                self.observed_db_states.append(
                    {
                        "event_type": event.type,
                        "run_status": run_row.status,
                        "health_state": source_row.health_state,
                    }
                )
        finally:
            conn.close()
        return 1


async def _seed_source(
    db: Database,
    source_id: str = "src_scholarships",
    *,
    seed_url: str = _BASE_URL,
    spec: SourceSpec | None = None,
    created_at: datetime = _T0 - timedelta(minutes=5),
) -> SourceSpec:
    resolved_spec = spec if spec is not None else build_fixture_announcements_spec(seed_url)

    def _insert(conn: sqlite3.Connection) -> None:
        SourceRepository.insert(
            conn,
            SourceRow(
                source_id=source_id,
                name=f"Source {source_id}",
                seed_url=resolved_spec.fetch_plan.seed_urls[0],
                active_spec_version=resolved_spec.version,
                graduation_state="scripted",
                health_state="healthy",
                baseline_established=False,
                consecutive_suspect_runs=0,
                created_at=created_at,
                updated_at=created_at,
            ),
        )
        SourceSpecRepository.insert(conn, source_id, resolved_spec, created_at=created_at)

    await db.run(_insert)
    return resolved_spec


def _build_orchestrator(
    db: Database,
    snapshot_store: SnapshotStore | _CrashingSnapshotStore,
    fetcher: _ScriptedFixtureFetcher | _BlockingFetcher,
    publisher: _CommitCheckingSpyPublisher,
    *,
    sandbox_runner: BuiltinExtractorRunner | _StaticSandboxRunner | None = None,
    llm: Any = None,
    clock: Callable[[], datetime] | None = None,
) -> SourceRunOrchestrator:
    if sandbox_runner is None:
        real_store = (
            snapshot_store._inner
            if isinstance(snapshot_store, _CrashingSnapshotStore)
            else snapshot_store
        )
        runner: BuiltinExtractorRunner | _StaticSandboxRunner = BuiltinExtractorRunner(
            create_default_builtin_registry(),
            real_store.open_reader,
        )
    else:
        runner = sandbox_runner
    return SourceRunOrchestrator(
        db=db,
        fetcher=fetcher,
        snapshot_store=snapshot_store,
        sandbox_runner=runner,
        event_publisher=publisher,
        llm=llm,
        clock=clock,
    )


def _find_forbidden_imports(
    source_text: str,
    *,
    module_package_parts: tuple[str, ...],
    forbidden_targets: set[str],
    filename: str = "<memory>",
) -> list[str]:
    """Return violations for absolute or relative imports matching forbidden target prefixes."""
    tree = ast.parse(source_text, filename=filename)
    violations: list[str] = []

    def _matches_target(full_name: str) -> bool:
        return any(
            full_name == target or full_name.startswith(f"{target}.")
            for target in forbidden_targets
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _matches_target(alias.name):
                    violations.append(f"{filename}:{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
                if base and _matches_target(base):
                    violations.append(f"{filename}:{node.lineno}: from {base} import ...")
                for alias in node.names:
                    candidate = f"{base}.{alias.name}" if base else alias.name
                    if _matches_target(candidate):
                        violations.append(
                            f"{filename}:{node.lineno}: from {base} import {alias.name}"
                        )
            else:
                pop_count = node.level - 1
                anchor_parts = (
                    module_package_parts[:-pop_count] if pop_count > 0 else module_package_parts
                )
                rel_parts = list(anchor_parts)
                if node.module:
                    rel_parts.extend(node.module.split("."))
                resolved_base = ".".join(rel_parts)
                if resolved_base and _matches_target(resolved_base):
                    violations.append(
                        f"{filename}:{node.lineno}: relative from {'.' * node.level}"
                        f"{node.module or ''} import ... (-> {resolved_base})"
                    )
                for alias in node.names:
                    candidate = f"{resolved_base}.{alias.name}" if resolved_base else alias.name
                    if _matches_target(candidate):
                        violations.append(
                            f"{filename}:{node.lineno}: relative from {'.' * node.level}"
                            f"{node.module or ''} import {alias.name} (-> {candidate})"
                        )
    return violations


async def test_orchestrator_publishes_sse_strictly_after_sqlite_commit(tmp_path: Path) -> None:
    """Spy EventPublisher verifies committed SQLite rows are already visible inside publish()."""
    db_path = tmp_path / "faren.db"
    db = Database(db_path)
    await db.initialize()
    try:
        await _seed_source(db, "src_commit_order")
        store = SnapshotStore(tmp_path / "snapshots")
        fetcher = _ScriptedFixtureFetcher("v1")
        spy = _CommitCheckingSpyPublisher(db_path)
        clock = _AdvancingClock()
        orch = _build_orchestrator(db, store, fetcher, spy, llm=ForbiddenLLM(), clock=clock)

        # 1. Baseline run (v1)
        res1 = await orch.run_source("src_commit_order")
        assert res1.status == "ok"
        assert res1.records_extracted == 6
        assert res1.changes_detected == 0
        types1 = [evt.type for evt in spy.events]
        assert types1 == [
            "run.started",
            "fetch.completed",
            "extract.completed",
            "diff.computed",
            "run.finished",
        ]
        diff_evt1 = spy.events[3]
        assert isinstance(diff_evt1, DiffComputedEvent)
        assert diff_evt1.payload.baseline is True
        assert diff_evt1.payload.quarantined is False
        assert diff_evt1.payload.bulk_summary is False

        # 2. Live diff run (v2)
        spy.events.clear()
        fetcher.mode = "v2"
        res2 = await orch.run_source("src_commit_order")
        assert res2.status == "ok"
        assert res2.records_extracted == 6
        assert res2.changes_detected == 3
        assert [evt.type for evt in spy.events] == [
            "run.started",
            "fetch.completed",
            "extract.completed",
            "diff.computed",
            "run.finished",
        ]
        diff_evt2 = spy.events[3]
        assert isinstance(diff_evt2, DiffComputedEvent)
        assert diff_evt2.payload.baseline is False
        assert diff_evt2.payload.new_count == 1
        assert diff_evt2.payload.changed_count == 2
        assert diff_evt2.payload.gone_count == 1

        # 3. Suspect transition (v3_empty) emits health.changed strictly post-commit
        spy.events.clear()
        fetcher.mode = "v3_empty"
        res3 = await orch.run_source("src_commit_order")
        assert res3.status == "quarantined"
        assert [evt.type for evt in spy.events] == [
            "run.started",
            "fetch.completed",
            "extract.completed",
            "diff.computed",
            "health.changed",
            "run.finished",
        ]
        health_evt3 = spy.events[4]
        assert isinstance(health_evt3, HealthChangedEvent)
        assert health_evt3.payload.previous_state == "healthy"
        assert health_evt3.payload.new_state == "suspect"
        assert health_evt3.payload.consecutive_suspect_runs == 1

        # 4. Extraction failure (v3_layout) commits suspect counter before extract.completed
        spy.events.clear()
        fetcher.mode = "v3_layout"
        res4 = await orch.run_source("src_commit_order")
        assert res4.status == "extract_error"
        assert [evt.type for evt in spy.events] == [
            "run.started",
            "fetch.completed",
            "extract.completed",
            "run.finished",
        ]
        ext_evt4 = spy.events[2]
        assert isinstance(ext_evt4, ExtractCompletedEvent)
        assert ext_evt4.payload.status == "extractor_error"

        # 5. Fetch error commits runs(status="fetch_error") before fetch.completed(fetch_error)
        spy.events.clear()
        fetcher.error = FetchError("http_status", _BASE_URL, "Forbidden", status_code=403)
        res5 = await orch.run_source("src_commit_order")
        assert res5.status == "fetch_error"
        assert [evt.type for evt in spy.events] == [
            "run.started",
            "fetch.completed",
            "run.finished",
        ]
        fetch_evt5 = spy.events[1]
        assert isinstance(fetch_evt5, FetchCompletedEvent)
        assert fetch_evt5.payload.status == "fetch_error"
        assert fetch_evt5.payload.error_code == "http_status"
        assert fetch_evt5.payload.bundle_id is None
    finally:
        await db.close()


async def test_orchestrator_finalizes_interrupted_run_on_unexpected_exception(
    tmp_path: Path,
) -> None:
    """Mid-run OSError finalizes runs.status='interrupted', emits run.finished, releases lock."""
    db_path = tmp_path / "faren.db"
    db = Database(db_path)
    await db.initialize()
    try:
        await _seed_source(db, "src_crash")
        real_store = SnapshotStore(tmp_path / "snapshots")
        crashing_store = _CrashingSnapshotStore(real_store, save_error=OSError("disk full"))
        fetcher = _ScriptedFixtureFetcher("v1")
        spy = _CommitCheckingSpyPublisher(db_path)
        clock = _AdvancingClock()
        orch = _build_orchestrator(
            db,
            crashing_store,
            fetcher,
            spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )

        with pytest.raises(OSError, match="disk full"):
            await orch.run_source("src_crash")

        assert [evt.type for evt in spy.events] == ["run.started", "run.finished"]
        finished_evt = spy.events[1]
        assert isinstance(finished_evt, RunFinishedEvent)
        assert finished_evt.payload.status == "interrupted"
        assert finished_evt.payload.health_state == "healthy"
        assert finished_evt.payload.is_stale is False

        interrupted_run = await db.run(
            lambda conn: RunRepository.latest_for_source(conn, "src_crash")
        )
        assert interrupted_run is not None
        assert interrupted_run.status == "interrupted"
        assert interrupted_run.finished_at is not None
        assert interrupted_run.duration_ms is not None and interrupted_run.duration_ms >= 0.0
        assert interrupted_run.error_message is not None
        assert "disk full" in interrupted_run.error_message

        # Lock MUST be released: clearing the disk error allows the next run to succeed cleanly.
        crashing_store.save_error = None
        spy.events.clear()
        recovery_result = await orch.run_source("src_crash")
        assert recovery_result.status == "ok"
        assert recovery_result.records_extracted == 6

        # Task cancellation mid-run ALSO finalizes runs as 'interrupted' and releases the lock.
        spy.events.clear()
        blocking_fetcher = _BlockingFetcher(_BASE_URL)
        cancel_orch = _build_orchestrator(
            db,
            real_store,
            blocking_fetcher,
            spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )
        task = asyncio.create_task(cancel_orch.run_source("src_crash"))
        await asyncio.wait_for(blocking_fetcher.entered.wait(), timeout=2.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert [evt.type for evt in spy.events] == ["run.started", "run.finished"]
        assert isinstance(spy.events[1], RunFinishedEvent)
        assert spy.events[1].payload.status == "interrupted"

        cancelled_run = await db.run(
            lambda conn: RunRepository.latest_for_source(conn, "src_crash")
        )
        assert cancelled_run is not None
        assert cancelled_run.status == "interrupted"
        assert cancelled_run.finished_at is not None

        # Lock released after cancellation as well.
        blocking_fetcher.release.set()
        post_cancel_result = await cancel_orch.run_source("src_crash")
        assert post_cancel_result.status == "ok"
    finally:
        await db.close()


async def test_orchestrator_rejects_concurrent_run_for_same_source_with_conflict(
    tmp_path: Path,
) -> None:
    """Overlapping run_source for the same source raises RunAlreadyInProgressError fast."""
    db_path = tmp_path / "faren.db"
    db = Database(db_path)
    await db.initialize()
    try:
        other_url = "http://127.0.0.1:8765/other-announcements"
        await _seed_source(db, "src_one", seed_url=_BASE_URL)
        await _seed_source(db, "src_two", seed_url=other_url)

        store = SnapshotStore(tmp_path / "snapshots")
        fetcher = _BlockingFetcher(_BASE_URL)
        spy = _CommitCheckingSpyPublisher(db_path)
        clock = _AdvancingClock()
        orch = _build_orchestrator(db, store, fetcher, spy, llm=ForbiddenLLM(), clock=clock)

        first_task = asyncio.create_task(orch.run_source("src_one"))
        await asyncio.wait_for(fetcher.entered.wait(), timeout=2.0)

        # Overlapping run for the SAME source fails immediately with RunAlreadyInProgressError.
        with pytest.raises(RunAlreadyInProgressError) as exc_info:
            await orch.run_source("src_one")
        assert exc_info.value.source_id == "src_one"

        # A DIFFERENT source is NOT blocked by src_one's per-source lock.
        other_result = await orch.run_source("src_two")
        assert other_result.status == "ok"
        assert other_result.records_extracted == 6

        # Only 1 run row exists for src_one (the rejected duplicate never inserted a row).
        runs_one_mid = await db.run(lambda conn: RunRepository.list_for_source(conn, "src_one"))
        assert len(runs_one_mid) == 1
        assert runs_one_mid[0].status == "running"

        # Unblock first run -> completes cleanly and releases the lock.
        fetcher.release.set()
        first_result = await first_task
        assert first_result.status == "ok"
        assert first_result.records_extracted == 6

        # Subsequent sequential run on src_one succeeds.
        second_result = await orch.run_source("src_one")
        assert second_result.status == "ok"
    finally:
        await db.close()


async def test_orchestrator_forbidden_llm_zero_sdk_imports_and_clean_layering(
    tmp_path: Path,
) -> None:
    """Verify ForbiddenLLM across all M1 modes plus static AST zero-SDK and layering audits."""
    # 1. Verify ForbiddenLLM contract & re-export from faren.testing.
    assert ExportedForbiddenLLM is ForbiddenLLM
    forbidden_llm = ForbiddenLLM()
    assert repr(forbidden_llm) == "ForbiddenLLM()"
    with pytest.raises(AssertionError, match=FORBIDDEN_LLM_ERROR_MESSAGE):
        forbidden_llm("prompt")
    with pytest.raises(AssertionError, match=FORBIDDEN_LLM_ERROR_MESSAGE):
        _ = forbidden_llm.complete
    with pytest.raises(AssertionError, match=FORBIDDEN_LLM_ERROR_MESSAGE):
        _ = forbidden_llm["chat"]

    # 2. Drive full M1 scenario trajectory with ForbiddenLLM() injected.
    db_path = tmp_path / "faren.db"
    db = Database(db_path)
    await db.initialize()
    try:
        await _seed_source(db, "src_full")
        store = SnapshotStore(tmp_path / "snapshots")
        fetcher = _ScriptedFixtureFetcher("v1")
        spy = _CommitCheckingSpyPublisher(db_path)
        clock = _AdvancingClock()
        orch = _build_orchestrator(db, store, fetcher, spy, llm=forbidden_llm, clock=clock)

        # (a) Baseline v1
        r_v1 = await orch.run_source("src_full")
        assert r_v1.status == "ok"
        assert r_v1.records_extracted == 6
        assert r_v1.changes_detected == 0
        assert r_v1.llm_calls == 0
        assert r_v1.total_tokens == 0
        src_v1 = await db.run(lambda conn: SourceRepository.get(conn, "src_full"))
        assert src_v1 is not None
        assert src_v1.baseline_established is True
        assert src_v1.health_state == "healthy"
        assert src_v1.is_stale is False
        assert src_v1.last_healthy_bundle_id is not None
        assert src_v1.last_healthy_at == r_v1.finished_at
        v1_sch06 = await db.run(lambda conn: RecordRepository.get(conn, "src_full", "SCH-2026-06"))
        assert v1_sch06 is not None
        assert v1_sch06.status == "active"
        original_sch06_first_seen = v1_sch06.first_seen

        # (b) v2 normal diff (1 new, 2 changed, 1 silent gone, 1 untracked views_text)
        fetcher.mode = "v2"
        r_v2 = await orch.run_source("src_full")
        assert r_v2.status == "ok"
        assert r_v2.records_extracted == 6
        assert r_v2.changes_detected == 3
        v2_events = await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r_v2.run_id))
        assert sorted(e.kind for e in v2_events) == ["changed", "changed", "new"]
        v2_sch06 = await db.run(lambda conn: RecordRepository.get(conn, "src_full", "SCH-2026-06"))
        assert v2_sch06 is not None and v2_sch06.status == "gone"

        # (c) Reappearing gone record preserves original first_seen (Review Focus #1)
        fetcher.mode = "v1"
        r_reappear = await orch.run_source("src_full")
        assert r_reappear.status == "ok"
        reappeared_sch06 = await db.run(
            lambda conn: RecordRepository.get(conn, "src_full", "SCH-2026-06")
        )
        assert reappeared_sch06 is not None
        assert reappeared_sch06.status == "active"
        assert reappeared_sch06.first_seen == original_sch06_first_seen
        assert reappeared_sch06.last_seen == r_reappear.finished_at
        healthy_bundle_before_drift = await db.run(
            lambda conn: SourceRepository.get(conn, "src_full")
        )
        assert healthy_bundle_before_drift is not None
        preserved_healthy_bundle_id = healthy_bundle_before_drift.last_healthy_bundle_id

        # (d) v3_keydrift -> immediate needs_attention + 1 quarantined incident; records untouched
        spy.events.clear()
        fetcher.mode = "v3_keydrift"
        r_kd1 = await orch.run_source("src_full")
        assert r_kd1.status == "needs_attention"
        assert r_kd1.records_extracted == 6
        assert r_kd1.changes_detected == 0
        kd1_events = await db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, r_kd1.run_id)
        )
        assert len(kd1_events) == 1
        assert kd1_events[0].kind == "incident"
        assert kd1_events[0].quarantined is True
        assert kd1_events[0].record_key is None
        assert kd1_events[0].after is not None
        assert kd1_events[0].after["reason"] == "key_drift"
        src_kd1 = await db.run(lambda conn: SourceRepository.get(conn, "src_full"))
        assert src_kd1 is not None
        assert src_kd1.health_state == "needs_attention"
        assert src_kd1.is_stale is True
        assert src_kd1.consecutive_suspect_runs == 1
        assert src_kd1.last_healthy_bundle_id == preserved_healthy_bundle_id
        active_after_kd1 = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_full", status="active")
        )
        assert sorted(r.record_key for r in active_after_kd1) == [
            f"SCH-2026-0{i}" for i in range(1, 7)
        ]
        assert any(isinstance(e, HealthChangedEvent) for e in spy.events)

        # (e) Repeated v3_keydrift -> stays needs_attention, NO duplicate incident or health.changed
        spy.events.clear()
        r_kd2 = await orch.run_source("src_full")
        assert r_kd2.status == "needs_attention"
        kd2_events = await db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, r_kd2.run_id)
        )
        assert kd2_events == []
        assert not any(isinstance(e, HealthChangedEvent) for e in spy.events)
        src_kd2 = await db.run(lambda conn: SourceRepository.get(conn, "src_full"))
        assert src_kd2 is not None and src_kd2.consecutive_suspect_runs == 2

        # (f) Recovery to v1 -> healthy, counter reset to 0
        spy.events.clear()
        fetcher.mode = "v1"
        r_rec1 = await orch.run_source("src_full")
        assert r_rec1.status == "ok"
        src_rec1 = await db.run(lambda conn: SourceRepository.get(conn, "src_full"))
        assert src_rec1 is not None
        assert src_rec1.health_state == "healthy"
        assert src_rec1.consecutive_suspect_runs == 0
        assert src_rec1.is_stale is False
        health_evts_rec1 = [e for e in spy.events if isinstance(e, HealthChangedEvent)]
        assert len(health_evts_rec1) == 1
        assert health_evts_rec1[0].payload.previous_state == "needs_attention"
        assert health_evts_rec1[0].payload.new_state == "healthy"

        # (g) bulk_rotation -> applies diff, 1 non-quarantined bulk_summary event, stays healthy
        spy.events.clear()
        fetcher.mode = "bulk_rotation"
        r_bulk = await orch.run_source("src_full")
        assert r_bulk.status == "ok"
        assert r_bulk.records_extracted == 6
        assert r_bulk.changes_detected == 1
        bulk_events = await db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, r_bulk.run_id)
        )
        assert len(bulk_events) == 1
        assert bulk_events[0].kind == "bulk_summary"
        assert bulk_events[0].quarantined is False
        active_after_bulk = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_full", status="active")
        )
        assert sorted(r.record_key for r in active_after_bulk) == [
            f"AUTUMN-0{i}" for i in range(1, 7)
        ]
        bulk_diff_evts = [e for e in spy.events if isinstance(e, DiffComputedEvent)]
        assert len(bulk_diff_evts) == 1
        assert bulk_diff_evts[0].payload.bulk_summary is True
        assert bulk_diff_evts[0].payload.quarantined is False

        # (h) v3_empty (suspect #1) -> quarantined, suspect count = 1, 0 incidents
        fetcher.mode = "v3_empty"
        r_s1 = await orch.run_source("src_full")
        assert r_s1.status == "quarantined"
        assert r_s1.records_extracted == 0
        assert r_s1.changes_detected == 0
        s1_events = await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r_s1.run_id))
        assert s1_events == []
        src_s1 = await db.run(lambda conn: SourceRepository.get(conn, "src_full"))
        assert src_s1 is not None
        assert src_s1.health_state == "suspect"
        assert src_s1.consecutive_suspect_runs == 1

        # (i) fetch_error while suspect -> preserves health_state='suspect' & count=1
        spy.events.clear()
        fetcher.error = FetchError("http_status", _BASE_URL, "Rate limited", status_code=429)
        r_fe = await orch.run_source("src_full")
        assert r_fe.status == "fetch_error"
        assert r_fe.error_message is not None and "429" in r_fe.error_message
        src_fe = await db.run(lambda conn: SourceRepository.get(conn, "src_full"))
        assert src_fe is not None
        assert src_fe.health_state == "suspect"
        assert src_fe.consecutive_suspect_runs == 1
        assert src_fe.last_run_at == r_fe.finished_at
        assert not any(isinstance(e, HealthChangedEvent) for e in spy.events)
        assert not any(isinstance(e, ExtractCompletedEvent) for e in spy.events)
        assert not any(isinstance(e, DiffComputedEvent) for e in spy.events)
        fetcher.error = None

        # (j) v3_layout (suspect #2) -> extract_error, suspect count = 2, 0 incidents
        fetcher.mode = "v3_layout"
        r_s2 = await orch.run_source("src_full")
        assert r_s2.status == "extract_error"
        assert r_s2.error_message is not None
        s2_events = await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r_s2.run_id))
        assert s2_events == []
        src_s2 = await db.run(lambda conn: SourceRepository.get(conn, "src_full"))
        assert src_s2 is not None
        assert src_s2.health_state == "suspect"
        assert src_s2.consecutive_suspect_runs == 2

        # (k) v3_empty (suspect #3) -> escalates to needs_attention with 1 incident event
        spy.events.clear()
        fetcher.mode = "v3_empty"
        r_s3 = await orch.run_source("src_full")
        assert r_s3.status == "needs_attention"
        assert r_s3.changes_detected == 0
        s3_events = await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r_s3.run_id))
        assert len(s3_events) == 1
        assert s3_events[0].kind == "incident"
        assert s3_events[0].quarantined is True
        assert s3_events[0].record_key is None
        assert s3_events[0].after is not None
        assert s3_events[0].after["reason"] == "consecutive_suspect_escalation"
        assert s3_events[0].after["consecutive_suspect_runs"] == 3
        src_s3 = await db.run(lambda conn: SourceRepository.get(conn, "src_full"))
        assert src_s3 is not None
        assert src_s3.health_state == "needs_attention"
        assert src_s3.consecutive_suspect_runs == 3
        assert any(
            isinstance(e, HealthChangedEvent)
            and e.payload.previous_state == "suspect"
            and e.payload.new_state == "needs_attention"
            for e in spy.events
        )

        # (l) v3_layout (suspect #4) -> stays needs_attention, NO duplicate incident
        spy.events.clear()
        fetcher.mode = "v3_layout"
        r_s4 = await orch.run_source("src_full")
        assert r_s4.status == "needs_attention"
        s4_events = await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r_s4.run_id))
        assert s4_events == []
        assert not any(isinstance(e, HealthChangedEvent) for e in spy.events)
        src_s4 = await db.run(lambda conn: SourceRepository.get(conn, "src_full"))
        assert src_s4 is not None and src_s4.consecutive_suspect_runs == 4

        # Prior AUTUMN-* active records remained intact throughout all outages!
        active_after_outages = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_full", status="active")
        )
        assert sorted(r.record_key for r in active_after_outages) == [
            f"AUTUMN-0{i}" for i in range(1, 7)
        ]
    finally:
        await db.close()

    # 3. Static AST audit: self-check scanner + scan all target modules synchronously.
    _assert_zero_sdk_imports_and_clean_layering()


def _assert_zero_sdk_imports_and_clean_layering() -> None:
    """Audit faren domain packages for zero openai/anthropic SDK and zero faren.api imports."""
    synthetic_samples = [
        ("import openai\n", ("faren", "sources"), {"openai", "anthropic"}),
        ("from anthropic import Anthropic\n", ("faren", "fetch"), {"openai", "anthropic"}),
        ("import faren.api.sse\n", ("faren", "sources"), {"faren.api"}),
        ("from faren import api\n", ("faren", "sources"), {"faren.api"}),
        ("from ..api import dto\n", ("faren", "sources"), {"faren.api"}),
        ("from .. import api\n", ("faren", "sources"), {"faren.api"}),
        ("from .api import app\n", ("faren",), {"faren.api"}),
        ("from . import api\n", ("faren",), {"faren.api"}),
    ]
    for snippet, pkg_parts, targets in synthetic_samples:
        found = _find_forbidden_imports(
            snippet,
            module_package_parts=pkg_parts,
            forbidden_targets=targets,
        )
        assert found, f"AST scanner missed synthetic violation: {snippet!r}"

    faren_root = Path(__file__).resolve().parent.parent / "faren"

    # (1) faren/fetch, faren/records, faren/sources MUST NEVER import openai or anthropic.
    sdk_violations: list[str] = []
    for pkg_name in ("fetch", "records", "sources"):
        pkg_dir = faren_root / pkg_name
        py_files = sorted(pkg_dir.rglob("*.py"))
        assert py_files, f"Expected Python files under {pkg_dir}"
        for py_file in py_files:
            rel = py_file.relative_to(faren_root.parent)
            pkg_parts = tuple(rel.parent.parts)
            sdk_violations.extend(
                _find_forbidden_imports(
                    py_file.read_text(encoding="utf-8"),
                    module_package_parts=pkg_parts,
                    forbidden_targets={"openai", "anthropic"},
                    filename=str(rel),
                )
            )
    assert sdk_violations == [], f"Forbidden LLM SDK imports found: {sdk_violations}"

    # (2) Domain packages MUST NEVER import faren.api.
    api_violations: list[str] = []
    domain_targets = (
        "ids.py",
        "time.py",
        "events.py",
        "records",
        "fetch",
        "sandbox",
        "sources",
        "storage",
        "radar",
    )
    scanned_domain_files = 0
    for target in domain_targets:
        path = faren_root / target
        files = [path] if path.is_file() else sorted(path.rglob("*.py"))
        assert files, f"Expected Python file(s) for domain target {target}"
        for py_file in files:
            scanned_domain_files += 1
            rel = py_file.relative_to(faren_root.parent)
            pkg_parts = tuple(rel.parent.parts)
            api_violations.extend(
                _find_forbidden_imports(
                    py_file.read_text(encoding="utf-8"),
                    module_package_parts=pkg_parts,
                    forbidden_targets={"faren.api"},
                    filename=str(rel),
                )
            )
    assert scanned_domain_files >= 15
    assert api_violations == [], f"Forbidden faren.api imports in domain layer: {api_violations}"


async def test_orchestrator_unknown_source_and_missing_spec_raise_source_not_found(
    tmp_path: Path,
) -> None:
    """Missing source or missing active SourceSpec raises SourceNotFoundError cleanly."""
    db_path = tmp_path / "faren.db"
    db = Database(db_path)
    await db.initialize()
    try:
        store = SnapshotStore(tmp_path / "snapshots")
        fetcher = _ScriptedFixtureFetcher("v1")
        spy = _CommitCheckingSpyPublisher(db_path)
        orch = _build_orchestrator(db, store, fetcher, spy, llm=ForbiddenLLM())

        with pytest.raises(SourceNotFoundError) as exc_info:
            await orch.run_source("src_does_not_exist")
        assert exc_info.value.source_id == "src_does_not_exist"
        assert spy.events == []

        # Source row present without matching source_specs row also raises SourceNotFoundError.
        await db.run(
            lambda conn: SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_orphan_spec",
                    name="Orphan Source",
                    seed_url=_BASE_URL,
                    active_spec_version=1,
                    graduation_state="scripted",
                    health_state="healthy",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
        )
        with pytest.raises(SourceNotFoundError) as orphan_exc:
            await orch.run_source("src_orphan_spec")
        assert orphan_exc.value.source_id == "src_orphan_spec"
        assert spy.events == []
        assert (
            await db.run(lambda conn: RunRepository.list_for_source(conn, "src_orphan_spec")) == []
        )
    finally:
        await db.close()


async def test_orchestrator_schema_validation_error_and_timeout_escalate_cleanly(
    tmp_path: Path,
) -> None:
    """Schema validation errors and sandbox timeouts map ExtractEventStatus and escalate at N=3."""
    db_path = tmp_path / "faren.db"
    db = Database(db_path)
    await db.initialize()
    try:
        await _seed_source(db, "src_val")
        store = SnapshotStore(tmp_path / "snapshots")
        fetcher = _ScriptedFixtureFetcher("v1")
        spy = _CommitCheckingSpyPublisher(db_path)
        clock = _AdvancingClock()

        invalid_record_runner = _StaticSandboxRunner(
            SandboxRunResult(
                status="ok",
                records=[
                    {
                        "id": "BAD-1",
                        "title": "Bad URL Scholarship",
                        "deadline": "2026-10-15",
                        "stipend": 1200,
                        "url": "javascript:alert(1)",
                        "views_text": "1 view",
                    }
                ],
                exit_code=0,
                duration_s=0.05,
            )
        )
        orch = _build_orchestrator(
            db,
            store,
            fetcher,
            spy,
            sandbox_runner=invalid_record_runner,
            llm=ForbiddenLLM(),
            clock=clock,
        )

        # 1st validation failure -> extract_error, suspect=1, extract.completed(validation_error)
        r1 = await orch.run_source("src_val")
        assert r1.status == "extract_error"
        assert r1.records_extracted == 0
        assert r1.error_message is not None and "http://" in r1.error_message
        ext1 = [e for e in spy.events if isinstance(e, ExtractCompletedEvent)]
        assert len(ext1) == 1
        assert ext1[0].payload.status == "validation_error"

        # 2nd failure: sandbox timeout -> extract_error, suspect=2, extract.completed(timeout)
        spy.events.clear()
        invalid_record_runner.result = SandboxRunResult(
            status="timeout",
            records=[],
            exit_code=137,
            duration_s=30.0,
            stderr_tail="Sandbox timed out after 30s",
        )
        r2 = await orch.run_source("src_val")
        assert r2.status == "extract_error"
        ext2 = [e for e in spy.events if isinstance(e, ExtractCompletedEvent)]
        assert len(ext2) == 1
        assert ext2[0].payload.status == "timeout"

        # 3rd failure: timeout -> escalates to needs_attention with 1 incident event
        spy.events.clear()
        r3 = await orch.run_source("src_val")
        assert r3.status == "needs_attention"
        evts3 = await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r3.run_id))
        assert len(evts3) == 1
        assert evts3[0].kind == "incident"
        assert evts3[0].quarantined is True
        assert evts3[0].after is not None
        assert evts3[0].after["reason"] == "consecutive_suspect_escalation"
        assert evts3[0].after["consecutive_suspect_runs"] == 3
        assert "Sandbox timed out" in str(evts3[0].after["detail"])
    finally:
        await db.close()


async def test_orchestrator_best_effort_prune_and_initial_empty_baseline_semantics(
    tmp_path: Path,
) -> None:
    """Prune protects last_healthy_bundle_id without failing runs; can_be_empty governs baseline."""
    db_path = tmp_path / "faren.db"
    db = Database(db_path)
    await db.initialize()
    try:
        # 1. Prune failure never fails an already-committed healthy run.
        await _seed_source(db, "src_prune")
        real_store = SnapshotStore(tmp_path / "snapshots")
        flaky_prune_store = _CrashingSnapshotStore(
            real_store,
            prune_error=OSError("transient prune io error"),
        )
        fetcher = _ScriptedFixtureFetcher("v1")
        spy = _CommitCheckingSpyPublisher(db_path)
        clock = _AdvancingClock()
        orch = _build_orchestrator(
            db,
            flaky_prune_store,
            fetcher,
            spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )

        res = await orch.run_source("src_prune")
        assert res.status == "ok"
        assert res.records_extracted == 6
        src_row = await db.run(lambda conn: SourceRepository.get(conn, "src_prune"))
        assert src_row is not None and src_row.last_healthy_bundle_id is not None
        assert flaky_prune_store.prune_calls == [
            ("src_prune", frozenset({src_row.last_healthy_bundle_id}))
        ]

        # 2. Initial empty run with can_be_empty=False -> does NOT establish baseline.
        await _seed_source(db, "src_no_empty")
        fetcher.mode = "v3_empty"
        orch_normal = _build_orchestrator(db, real_store, fetcher, spy, clock=clock)
        res_no_empty = await orch_normal.run_source("src_no_empty")
        assert res_no_empty.status == "quarantined"
        row_no_empty = await db.run(lambda conn: SourceRepository.get(conn, "src_no_empty"))
        assert row_no_empty is not None
        assert row_no_empty.baseline_established is False
        assert row_no_empty.health_state == "suspect"

        # 3. Initial empty run with can_be_empty=True -> establishes empty baseline cleanly.
        base_spec = build_fixture_announcements_spec(_BASE_URL)
        empty_ok_spec = base_spec.model_copy(
            update={"expectations": Expectations(min_records=0, can_be_empty=True)}
        )
        await _seed_source(db, "src_empty_ok", spec=empty_ok_spec)
        res_empty_ok = await orch_normal.run_source("src_empty_ok")
        assert res_empty_ok.status == "ok"
        assert res_empty_ok.records_extracted == 0
        row_empty_ok = await db.run(lambda conn: SourceRepository.get(conn, "src_empty_ok"))
        assert row_empty_ok is not None
        assert row_empty_ok.baseline_established is True
        assert row_empty_ok.health_state == "healthy"
    finally:
        await db.close()


def test_orchestrator_import_orders_have_zero_circular_imports() -> None:
    """Fresh Python subprocesses import orchestrator, repositories, fetcher, and testing cleanly."""
    backend_dir = Path(__file__).resolve().parent.parent
    import_statements = [
        "import faren.storage.repositories; import faren.sources.orchestrator",
        "import faren.fetch.http_fetcher; import faren.sources.orchestrator",
        "import faren.sources.orchestrator; import faren.storage.repositories",
        "from faren.testing import ForbiddenLLM; "
        "from faren.sources.orchestrator import SourceRunOrchestrator",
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


class _StaticPublicDNSResolver:
    """Deterministic DNSResolver returning a public documentation IP for real fetcher wiring."""

    async def resolve(self, host: str, port: int) -> list[str]:
        _ = (host, port)
        return ["93.184.216.34"]


async def test_orchestrator_wires_real_tier1_fetcher_snapshot_store_runner_and_event_bus(
    tmp_path: Path,
) -> None:
    """Real Tier1HttpFetcher, SnapshotStore, BuiltinExtractorRunner, and EventBus interoperate."""
    db_path = tmp_path / "wired.db"
    db = Database(db_path)
    await db.initialize()
    try:
        target_url = "http://scholarships.example/announcements"
        await _seed_source(db, "src_wired", seed_url=target_url)

        def _handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["host"] == "scholarships.example"
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                content=render_fixture_html("v1").encode("utf-8"),
            )

        fetcher = Tier1HttpFetcher(
            policy=FetchPolicy(),
            resolver=_StaticPublicDNSResolver(),
            transport=httpx.MockTransport(_handler),
        )
        store = SnapshotStore(tmp_path / "snapshots")
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        event_bus = EventBus()
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=event_bus,
            llm=ForbiddenLLM(),
            clock=_AdvancingClock(),
        )

        received: list[SSEEvent] = []
        async with event_bus.subscribe() as sub:
            result = await orchestrator.run_source("src_wired")
            for _ in range(5):
                received.append(await asyncio.wait_for(anext(sub), timeout=1.0))

        assert result.status == "ok"
        assert result.records_extracted == 6
        assert [evt.type for evt in received] == [
            "run.started",
            "fetch.completed",
            "extract.completed",
            "diff.computed",
            "run.finished",
        ]
    finally:
        await db.close()


async def test_orchestrator_sanitizes_sandbox_traceback_and_host_paths_in_db_and_incident(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failing extractor traceback with host paths stores only a safe single-line summary."""
    db_path = tmp_path / "sanitize.db"
    db = Database(db_path)
    await db.initialize()
    try:
        await _seed_source(db, "src_sanitize")
        store = SnapshotStore(tmp_path / "snapshots")
        fetcher = _ScriptedFixtureFetcher("v1")
        spy = _CommitCheckingSpyPublisher(db_path)
        clock = _AdvancingClock()

        raw_traceback = (
            "Traceback (most recent call last):\n"
            '  File "/home/user/secret/file.py", line 42, in extract\n'
            '    raise ValueError("Missing #announcements-list")\n'
            "ValueError: Missing #announcements-list\n"
        )
        runner = _StaticSandboxRunner(
            SandboxRunResult(
                status="extractor_error",
                records=[],
                exit_code=1,
                duration_s=0.05,
                stderr_tail=raw_traceback,
            )
        )
        orch = _build_orchestrator(
            db,
            store,
            fetcher,
            spy,
            sandbox_runner=runner,
            llm=ForbiddenLLM(),
            clock=clock,
        )

        # Escalate to needs_attention across 3 consecutive failures so an incident row is created.
        with caplog.at_level(logging.WARNING, logger="faren.sources.orchestrator"):
            r1 = await orch.run_source("src_sanitize")
            # Run 2: exception message itself contains a host path; path must be redacted.
            runner.result = SandboxRunResult(
                status="extractor_error",
                records=[],
                exit_code=1,
                duration_s=0.05,
                stderr_tail=(
                    "Traceback (most recent call last):\n"
                    '  File "/home/user/secret/file.py", line 17, in parse\n'
                    '    open("/home/user/secret/file.py")\n'
                    "FileNotFoundError: missing '/home/user/secret/file.py'\n"
                ),
            )
            r2 = await orch.run_source("src_sanitize")
            # Run 3: back to raw_traceback -> triggers escalation incident.
            runner.result = SandboxRunResult(
                status="extractor_error",
                records=[],
                exit_code=1,
                duration_s=0.05,
                stderr_tail=raw_traceback,
            )
            r3 = await orch.run_source("src_sanitize")

        # Full traceback is logged on host at WARNING level.
        assert any("/home/user/secret/file.py" in rec.message for rec in caplog.records)

        # Run 1 & Run 3: single-line clean summary with ZERO '/' file paths and ZERO 'Traceback'.
        for res in (r1, r3):
            assert res.error_message == "ValueError: Missing #announcements-list"
            assert "\n" not in res.error_message
            assert "/" not in res.error_message
            assert "Traceback" not in res.error_message
            run_row = await db.run(functools.partial(RunRepository.get, run_id=res.run_id))
            assert run_row is not None
            assert run_row.error_message == "ValueError: Missing #announcements-list"

        # Run 2: host path inside exception message itself is redacted too.
        assert r2.error_message is not None
        assert "\n" not in r2.error_message
        assert "/" not in r2.error_message
        assert "secret" not in r2.error_message
        assert "Traceback" not in r2.error_message
        assert "FileNotFoundError" in r2.error_message

        # Escalation incident stores ONLY the sanitized single-line summary in after['detail'].
        incidents = await db.run(lambda conn: ChangeEventRepository.list_for_run(conn, r3.run_id))
        assert len(incidents) == 1
        assert incidents[0].kind == "incident"
        assert incidents[0].after is not None
        detail = str(incidents[0].after["detail"])
        assert detail == "ValueError: Missing #announcements-list"
        assert "\n" not in detail
        assert "/" not in detail
        assert "Traceback" not in detail

        # Run 4: empty stderr and overly long error messages are handled safely & capped at 300.
        runner.result = SandboxRunResult(
            status="extractor_error",
            records=[],
            exit_code=1,
            duration_s=0.01,
            stderr_tail="   \n  ",
        )
        r4 = await orch.run_source("src_sanitize")
        assert r4.error_message == "Extractor failed with status=extractor_error"

        runner.result = SandboxRunResult(
            status="extractor_error",
            records=[],
            exit_code=1,
            duration_s=0.01,
            stderr_tail="ValueError: " + ("x" * 500),
        )
        r5 = await orch.run_source("src_sanitize")
        assert r5.error_message is not None
        assert len(r5.error_message) <= 300
    finally:
        await db.close()


async def test_orchestrator_rereads_source_row_inside_stage2_stage4_stage5_commits(
    tmp_path: Path,
) -> None:
    """Concurrent metadata edits during fetch are preserved by Stage 2, Stage 4, and Stage 5."""
    db_path = tmp_path / "reread.db"
    db = Database(db_path)
    await db.initialize()
    try:
        spec_v1 = await _seed_source(db, "src_concurrent_meta")
        spec_v2 = spec_v1.model_copy(update={"version": 2, "author": "manual"})

        async def _mutate_source(new_name: str, *, bump_spec_v2: bool = False) -> None:
            def _tx(conn: sqlite3.Connection) -> None:
                if bump_spec_v2:
                    SourceSpecRepository.insert(
                        conn,
                        "src_concurrent_meta",
                        spec_v2,
                        created_at=_T0,
                    )
                row = SourceRepository.get(conn, "src_concurrent_meta")
                assert row is not None
                SourceRepository.update(
                    conn,
                    row.model_copy(
                        update={
                            "name": new_name,
                            "active_spec_version": 2 if bump_spec_v2 else row.active_spec_version,
                        }
                    ),
                )

            await db.run(_tx)

        class _HookedFetcher:
            def __init__(self) -> None:
                self.mode: FixtureMode = "v1"
                self.error: FetchError | None = None
                self.on_fetch: Callable[[], Any] | None = None

            async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
                if self.on_fetch is not None:
                    await self.on_fetch()
                if self.error is not None:
                    raise self.error
                html_bytes = render_fixture_html(self.mode).encode("utf-8")
                return [
                    FetchedDocument(
                        url=plan.seed_urls[0],
                        status_code=200,
                        content_type="text/html; charset=utf-8",
                        raw_bytes=html_bytes,
                        sha256=hashlib.sha256(html_bytes).hexdigest(),
                    )
                ]

        store = SnapshotStore(tmp_path / "snapshots")
        fetcher = _HookedFetcher()
        spy = _CommitCheckingSpyPublisher(db_path)
        clock = _AdvancingClock()
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), store.open_reader)
        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=clock,
        )

        # Stage 5 (ok) preserves concurrent name + active_spec_version=2 edit.
        fetcher.on_fetch = lambda: _mutate_source("Renamed During Stage 5", bump_spec_v2=True)
        res_ok = await orch.run_source("src_concurrent_meta")
        assert res_ok.status == "ok"
        row_after_s5 = await db.run(lambda conn: SourceRepository.get(conn, "src_concurrent_meta"))
        assert row_after_s5 is not None
        assert row_after_s5.name == "Renamed During Stage 5"
        assert row_after_s5.active_spec_version == 2
        assert row_after_s5.baseline_established is True

        # Stage 2 (fetch_error) preserves concurrent name edit.
        fetcher.error = FetchError("http_status", _BASE_URL, "Forbidden", status_code=403)
        fetcher.on_fetch = lambda: _mutate_source("Renamed During Stage 2")
        res_fe = await orch.run_source("src_concurrent_meta")
        assert res_fe.status == "fetch_error"
        row_after_s2 = await db.run(lambda conn: SourceRepository.get(conn, "src_concurrent_meta"))
        assert row_after_s2 is not None
        assert row_after_s2.name == "Renamed During Stage 2"
        assert row_after_s2.active_spec_version == 2

        # Stage 4 (extract_error) preserves concurrent name edit.
        fetcher.error = None
        fetcher.mode = "v3_layout"
        fetcher.on_fetch = lambda: _mutate_source("Renamed During Stage 4")
        res_ee = await orch.run_source("src_concurrent_meta")
        assert res_ee.status == "extract_error"
        row_after_s4 = await db.run(lambda conn: SourceRepository.get(conn, "src_concurrent_meta"))
        assert row_after_s4 is not None
        assert row_after_s4.name == "Renamed During Stage 4"
        assert row_after_s4.active_spec_version == 2
        assert row_after_s4.health_state == "suspect"
        runner.close(wait=True)
    finally:
        await db.close()


async def test_orchestrator_safe_publish_prevents_raising_publisher_from_corrupting_committed_run(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A raising EventPublisher never marks a committed run interrupted or skips pruning."""
    db_path = tmp_path / "raising_pub.db"
    db = Database(db_path)
    await db.initialize()
    try:
        await _seed_source(db, "src_pub_err")
        real_store = SnapshotStore(tmp_path / "snapshots")
        spy_store = _CrashingSnapshotStore(real_store)
        fetcher = _ScriptedFixtureFetcher("v1")

        class _RaisingPublisher:
            def __init__(self) -> None:
                self.attempts: list[str] = []

            def publish(self, event: SSEEvent) -> int:
                self.attempts.append(event.type)
                raise RuntimeError("event bus exploded")

        bad_pub = _RaisingPublisher()
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), real_store.open_reader)
        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=spy_store,
            sandbox_runner=runner,
            event_publisher=bad_pub,
            llm=ForbiddenLLM(),
            clock=_AdvancingClock(),
        )

        with caplog.at_level(logging.WARNING, logger="faren.sources.orchestrator"):
            result = await orch.run_source("src_pub_err")

        assert result.status == "ok"
        assert result.records_extracted == 6
        assert bad_pub.attempts == [
            "run.started",
            "fetch.completed",
            "extract.completed",
            "diff.computed",
            "run.finished",
        ]
        # Committed SQLite run row MUST remain 'ok', never corrupted to 'interrupted'.
        persisted_run = await db.run(lambda conn: RunRepository.get(conn, result.run_id))
        assert persisted_run is not None
        assert persisted_run.status == "ok"
        active_records = await db.run(
            lambda conn: RecordRepository.list_all(conn, "src_pub_err", status="active")
        )
        assert len(active_records) == 6
        # Post-commit pruning STILL executed despite publish failures.
        assert len(spy_store.prune_calls) == 1
        assert any("Failed to publish SSE event" in rec.message for rec in caplog.records)
        runner.close(wait=True)
    finally:
        await db.close()


async def test_orchestrator_offloads_save_bundle_and_commits_prune_before_unlinking_files(
    tmp_path: Path,
) -> None:
    """save_bundle and post-commit file cleanup run off-loop; DB prune commits before unlink."""
    db_path = tmp_path / "commit_prune.db"
    db = Database(db_path)
    await db.initialize()
    try:
        await _seed_source(db, "src_prune_order")
        real_store = SnapshotStore(tmp_path / "snapshots")

        # Seed 55 old snapshots (45 days ago) so the run triggers actual DB pruning!
        old_base = _T0 - timedelta(days=45)
        for idx in range(55):
            raw = f"<html>old-{idx}</html>".encode()
            old_doc = FetchedDocument(
                url=_BASE_URL,
                status_code=200,
                content_type="text/html",
                raw_bytes=raw,
                sha256=hashlib.sha256(raw).hexdigest(),
            )
            old_bundle = real_store.save_bundle(
                "src_prune_order",
                [old_doc],
                fetched_at=old_base + timedelta(seconds=idx),
                bundle_id=f"old_{idx:03d}",
            )
            await db.run(functools.partial(SnapshotRepository.insert, bundle=old_bundle))

        loop_thread_id = threading.get_ident()
        save_thread_ids: list[int] = []
        cleanup_thread_ids: list[int] = []
        pruned_ids_seen_at_cleanup: list[str] = []

        class _OrderCheckingStore:
            def save_bundle(
                self,
                source_id: str,
                documents: Sequence[FetchedDocument],
                *,
                fetched_at: datetime,
                bundle_id: str | None = None,
            ) -> SnapshotBundle:
                save_thread_ids.append(threading.get_ident())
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
                cleanup_thread_ids.append(threading.get_ident())
                pruned_ids_seen_at_cleanup.extend(pruned_bundle_ids)
                # Verify SQLite ALREADY committed the deletes BEFORE any disk unlink!
                ro = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                ro.row_factory = sqlite3.Row
                try:
                    for bid in pruned_bundle_ids:
                        assert SnapshotRepository.get(ro, bid) is None, (
                            f"Snapshot {bid} still visible in SQLite before file unlink!"
                        )
                finally:
                    ro.close()
                return real_store.cleanup_pruned_and_orphan_files(
                    source_id,
                    pruned_bundle_ids,
                    remaining_bundle_ids,
                )

        fetcher = _ScriptedFixtureFetcher("v1")
        spy = _CommitCheckingSpyPublisher(db_path)
        runner = BuiltinExtractorRunner(create_default_builtin_registry(), real_store.open_reader)
        orch = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=_OrderCheckingStore(),
            sandbox_runner=runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=_AdvancingClock(),
        )

        res = await orch.run_source("src_prune_order")
        assert res.status == "ok"
        assert save_thread_ids and all(tid != loop_thread_id for tid in save_thread_ids)
        assert cleanup_thread_ids and all(tid != loop_thread_id for tid in cleanup_thread_ids)
        # 55 old + 1 new = 56 snapshots -> oldest 6 pruned (keep latest 50).
        assert len(pruned_ids_seen_at_cleanup) == 6
        for bid in pruned_ids_seen_at_cleanup:
            assert not (tmp_path / "snapshots" / "src_prune_order" / bid).exists()
        runner.close(wait=True)
    finally:
        await db.close()


class _SettableClock:
    def __init__(self) -> None:
        self.now = _T0

    def __call__(self) -> datetime:
        self.now += timedelta(milliseconds=1)
        return self.now


class _EmptyOkCanary:
    """Health Canary double: always ``empty_ok``; records which baseline it was given."""

    def __init__(self) -> None:
        self.baselines: list[str | None] = []
        self.outcome: HealthCanaryOutcome = "empty_ok"
        self.last_kwargs: dict[str, Any] = {}

    async def evaluate(self, **kwargs: Any) -> HealthCanaryResult:
        self.last_kwargs = kwargs
        baseline = kwargs.get("baseline_reader")
        self.baselines.append(baseline.bundle.bundle_id if baseline is not None else None)
        return HealthCanaryResult(
            outcome=self.outcome, dom_fingerprint="fp", extracted_count=0, detail="layout_changed"
        )


class _SwitchableRunner:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        return SandboxRunResult(
            status="ok",
            records=list(self.records),
            logs=[],
            exit_code=0,
            oom_killed=False,
            duration_s=0.01,
            stderr_tail="",
        )


_ROWS: list[dict[str, Any]] = [
    {
        "id": f"SCH-{i}",
        "title": f"Grant {i}",
        "deadline": "2027-01-15",
        "stipend": 1000 + i,
        "url": f"{_BASE_URL}/{i}",
    }
    for i in range(6)
]


async def _run_empty_scenario(
    tmp_path: Path,
    steps: Sequence[tuple[float, bool]],
    *,
    delete_snapshots: bool = False,
    drift_from_hour: float | None = None,
    repair_service: Any = None,
) -> tuple[list[SourceRow], list[str], _EmptyOkCanary]:
    """Run one source at the given hours (``True`` = page has records); return rows + incidents."""
    db = Database(tmp_path / "empty.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    clock, runner, canary = _SettableClock(), _SwitchableRunner(), _EmptyOkCanary()
    base = build_fixture_announcements_spec(_BASE_URL)
    spec = base.model_copy(
        update={"extractor": ExtractorCode(source="def extract(reader, log):\n    return []\n")}
    )
    rows: list[SourceRow] = []
    try:
        await _seed_source(db, "src-e", spec=spec)
        orch = SourceRunOrchestrator(
            db=db,
            fetcher=_ScriptedFixtureFetcher(),
            snapshot_store=store,
            sandbox_runner=runner,
            event_publisher=EventBus(),
            health_canary=canary,
            repair_service=repair_service,
            clock=clock,
        )
        for hour, populated in steps:
            clock.now = _T0 + timedelta(hours=hour)
            runner.records = list(_ROWS) if populated else []
            if drift_from_hour is not None and hour >= drift_from_hour:
                canary.outcome = "confirmed_drift"
            await orch.run_source("src-e")
            row = await db.run(lambda c: SourceRepository.get(c, "src-e"))
            assert row is not None
            rows.append(row)
            if delete_snapshots:
                shutil.rmtree(tmp_path / "snapshots")
        incidents = await db.run(
            lambda c: [
                str(r[0])
                for r in c.execute(
                    "SELECT json_extract(after_json, '$.reason') FROM change_events "
                    "WHERE source_id = 'src-e' AND kind = 'incident'"
                )
            ]
        )
        return rows, incidents, canary
    finally:
        await db.close()


async def test_source_empty_for_72_hours_escalates_exactly_once(tmp_path: Path) -> None:
    # Hourly-style empties in between push the rolling median to 0; that must not hide the streak.
    steps = [(0.0, True), *[(1.0 + 7 * i, False) for i in range(11)], (74.5, False), (75.5, False)]
    rows, incidents, _ = await _run_empty_scenario(tmp_path, steps)
    assert rows[0].empty_since is None
    assert rows[1].empty_since is not None
    # The first two empty answers are held back, the third is believed.
    assert [r.health_state for r in rows[:11]] == [
        "healthy",
        "suspect",
        "suspect",
        *["healthy"] * 8,
    ]
    assert [r.health_state for r in rows[-2:]] == ["needs_attention", "needs_attention"]
    assert incidents == ["empty_streak"]


async def test_returning_records_clear_the_empty_streak(tmp_path: Path) -> None:
    rows, incidents, _ = await _run_empty_scenario(
        tmp_path, [(0.0, True), (1.0, False), (50.0, True), (51.0, False), (100.0, False)]
    )
    assert rows[2].empty_since is None
    assert rows[-1].health_state == "suspect"
    assert incidents == []


async def test_recovery_after_empty_streak_incident(tmp_path: Path) -> None:
    rows, incidents, _ = await _run_empty_scenario(
        tmp_path, [(0.0, True), (1.0, False), (2.0, False), (80.0, False), (81.0, True)]
    )
    assert [r.health_state for r in rows] == [
        "healthy",
        *["suspect"] * 2,
        "needs_attention",
        "healthy",
    ]
    assert rows[-1].empty_since is None
    assert incidents == ["empty_streak"]


async def test_empty_runs_keep_the_last_populated_page_as_baseline(tmp_path: Path) -> None:
    rows, _, canary = await _run_empty_scenario(tmp_path, [(0.0, True), (1.0, False), (2.0, False)])
    populated = rows[0].last_healthy_bundle_id
    assert populated is not None
    assert [r.last_healthy_bundle_id for r in rows] == [populated] * 3
    assert canary.baselines == [populated, populated]


async def test_pruned_last_healthy_snapshot_is_tolerated(tmp_path: Path) -> None:
    rows, _, canary = await _run_empty_scenario(
        tmp_path, [(0.0, True), (1.0, False)], delete_snapshots=True
    )
    assert len(canary.baselines) == 1
    assert rows[-1].health_state == "suspect"


class _RecordingRepairService:
    def __init__(self) -> None:
        self.enqueued: list[str] = []

    def enqueue_repair(self, **kwargs: Any) -> bool:
        self.enqueued.append(str(kwargs["trigger_reason"]))
        return True

    def is_source_queued_or_repairing(self, source_id: str) -> bool:
        return False


async def test_redesign_after_an_empty_streak_alert_is_repaired(tmp_path: Path) -> None:
    service = _RecordingRepairService()
    rows, incidents, _ = await _run_empty_scenario(
        tmp_path,
        [(0.0, True), (1.0, False), (2.0, False), (80.0, False), (90.0, False)],
        drift_from_hour=90.0,
        repair_service=service,
    )
    assert [r.health_state for r in rows[-2:]] == ["needs_attention", "confirmed_drift"]
    assert rows[-1].empty_since is None
    assert service.enqueued == ["empty_drift"]
    assert incidents == ["empty_streak"]


async def test_two_empty_checks_far_apart_are_not_a_streak(tmp_path: Path) -> None:
    rows, incidents, _ = await _run_empty_scenario(
        tmp_path, [(0.0, True), (1.0, False), (169.0, False)]
    )
    assert rows[-1].health_state == "suspect"
    assert incidents == []


async def test_canary_gets_the_stored_and_the_extracted_keys(tmp_path: Path) -> None:
    _, _, canary = await _run_empty_scenario(tmp_path, [(0, True), (1, False)])
    assert canary.last_kwargs["stored_keys"] == {row["id"] for row in _ROWS}
    assert canary.last_kwargs["extracted_keys"] == frozenset()
    assert canary.last_kwargs["record_key"] == ["id"]
