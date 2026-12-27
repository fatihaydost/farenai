"""A watched source must keep being checked, and the user must hear when it stops working."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from faren.agent.health_canary import HealthCanary, HealthCanaryVerdict
from faren.fetch.snapshot_store import SnapshotStore
from faren.sources.locks import SourceLockRegistry
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.storage.db import Database
from faren.storage.repositories import (
    AlertRepository,
    AppSettingsRepository,
    ChangeEventRepository,
    RecordRepository,
    SourceRepository,
)
from faren.testing.fixture_app import render_fixture_html
from tests.test_api_m4a_repair import (
    _T0,
    _AdvancingClock,
    _ControllableFetcher,
    _EventCollector,
    _LocalCodeSandboxRunner,
    _ScriptedRouter,
    _seed_code_source,
)

_SOURCE_ID = "src_watch"


def _empty_verdict() -> HealthCanaryVerdict:
    return HealthCanaryVerdict(
        items_present=False, estimated_item_count=0, sample_evidence=[], reason="No items listed"
    )


class _World:
    def __init__(self, db: Database, tmp_path: Path, clock: _AdvancingClock) -> None:
        store = SnapshotStore(tmp_path / "snapshots")
        self.db = db
        self.fetcher = _ControllableFetcher(render_fixture_html("v1").encode())
        self.orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=self.fetcher,
            snapshot_store=store,
            sandbox_runner=_LocalCodeSandboxRunner(store),
            event_publisher=_EventCollector(),
            lock_registry=SourceLockRegistry(),
            health_canary=HealthCanary(
                llm=_ScriptedRouter(canary_responses=[_empty_verdict()] * 4), db=db, now=clock
            ),
            clock=clock,
        )

    def show(self, mode: str) -> None:
        self.fetcher.payload = render_fixture_html(mode).encode()  # type: ignore[arg-type]

    async def active(self) -> int:
        rows = await self.db.run(
            lambda conn: RecordRepository.list_all(conn, _SOURCE_ID, status="active")
        )
        return len(rows)


async def _world(tmp_path: Path, *, hours_between_reads: float) -> _World:
    db = Database(tmp_path / "watch.db")
    await db.initialize()
    await db.run(lambda conn: _seed_code_source(conn, source_id=_SOURCE_ID, schedule_enabled=True))
    return _World(db, tmp_path, _AdvancingClock(step_seconds=hours_between_reads * 3600))


async def test_one_empty_answer_keeps_the_records_and_brings_no_false_news(tmp_path: Path) -> None:
    world = await _world(tmp_path, hours_between_reads=0.01)
    try:
        await world.orchestrator.run_source(_SOURCE_ID)
        world.show("v3_empty")
        held = await world.orchestrator.run_source(_SOURCE_ID)

        assert held.status == "quarantined"
        assert held.error_message is not None and held.error_message.startswith("empty_held")
        assert await world.active() == 6
        source = await world.db.run(lambda conn: SourceRepository.get(conn, _SOURCE_ID))
        assert source is not None and source.health_state == "suspect" and source.is_stale

        world.show("v1")
        back = await world.orchestrator.run_source(_SOURCE_ID)
        assert back.status == "ok"
        assert back.changes_detected == 0
        assert back.health_metrics is not None and back.health_metrics.health_state == "healthy"
    finally:
        await world.db.close()


async def test_empty_page_is_believed_after_three_checks_over_an_hour(tmp_path: Path) -> None:
    world = await _world(tmp_path, hours_between_reads=0.5)
    try:
        await world.orchestrator.run_source(_SOURCE_ID)
        world.show("v3_empty")
        statuses = [(await world.orchestrator.run_source(_SOURCE_ID)).status for _ in range(3)]
        assert statuses == ["quarantined", "quarantined", "ok"]
        assert await world.active() == 0
    finally:
        await world.db.close()


async def test_three_quick_empty_checks_are_not_enough(tmp_path: Path) -> None:
    world = await _world(tmp_path, hours_between_reads=0.001)
    try:
        await world.orchestrator.run_source(_SOURCE_ID)
        world.show("v3_empty")
        for _ in range(4):
            run = await world.orchestrator.run_source(_SOURCE_ID)
            assert run.status == "quarantined"
            assert run.health_metrics is not None
            assert run.health_metrics.health_state == "suspect"
        assert await world.active() == 6
    finally:
        await world.db.close()


@pytest.mark.parametrize(("locale", "word"), [("tr", "ilgilenmeniz"), ("en", "attention")])
async def test_a_source_that_needs_the_user_raises_one_alert(
    tmp_path: Path, locale: str, word: str
) -> None:
    world = await _world(tmp_path, hours_between_reads=0.01)
    try:
        await world.db.run(
            lambda conn: AppSettingsRepository.set_ui_locale(conn, locale)  # type: ignore[arg-type]
        )
        await world.orchestrator.run_source(_SOURCE_ID)
        world.show("v3_keydrift")
        for _ in range(2):
            run = await world.orchestrator.run_source(_SOURCE_ID)
            assert run.status == "needs_attention"

        def _alerts(conn: sqlite3.Connection) -> list[tuple[str, str, str | None]]:
            return [(a.title, a.body, a.source_id) for a in AlertRepository.list_page(conn)[0]]

        alerts = await world.db.run(_alerts)
        assert len(alerts) == 1
        assert "Burs Duyurulari" in alerts[0][0]
        assert word in alerts[0][0]
        assert alerts[0][2] == _SOURCE_ID
    finally:
        await world.db.close()


async def test_a_source_that_needs_the_user_is_still_scheduled_and_can_recover(
    tmp_path: Path,
) -> None:
    world = await _world(tmp_path, hours_between_reads=0.01)
    try:
        await world.orchestrator.run_source(_SOURCE_ID)
        world.show("v3_keydrift")
        await world.orchestrator.run_source(_SOURCE_ID)
        broken = await world.db.run(lambda conn: SourceRepository.get(conn, _SOURCE_ID))
        assert broken is not None and broken.health_state == "needs_attention"
        assert broken.next_run_at is not None and broken.last_run_at is not None
        assert broken.next_run_at - broken.last_run_at >= timedelta(hours=1)
        due_at = broken.next_run_at
        due = await world.db.run(
            lambda conn: SourceRepository.list_due_for_schedule(conn, now=due_at)
        )
        assert [row.source_id for row in due] == [_SOURCE_ID]

        world.show("v1")
        healed = await world.orchestrator.run_source(_SOURCE_ID, trigger="scheduled")
        assert healed.status == "ok"
        events = await world.db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, healed.run_id)
        )
        assert events == []
    finally:
        await world.db.close()


def test_retry_of_a_broken_source_is_never_faster_than_hourly() -> None:
    from faren.sources.orchestrator import _compute_post_run_schedule_outcome
    from faren.storage.repositories import SourceRow

    source = SourceRow(
        source_id="s",
        name="S",
        seed_url="https://example.com",
        active_spec_version=1,
        graduation_state="scripted",
        health_state="healthy",
        schedule_enabled=True,
        schedule_interval_s=300,
        created_at=_T0,
        updated_at=_T0,
    )
    _, slow = _compute_post_run_schedule_outcome(
        source, run_status="needs_attention", finished_at=_T0
    )
    _, normal = _compute_post_run_schedule_outcome(source, run_status="ok", finished_at=_T0)
    assert slow == _T0 + timedelta(hours=1)
    assert normal == _T0 + timedelta(minutes=5)
