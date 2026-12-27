"""L1 tests for the claim-before-run asyncio ``RadarScheduler`` (C1, C10)."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from faren.radar.models import (
    GraduationState,
    HealthState,
    RunResult,
    RunStatus,
    RunTriggerKind,
    ScheduledRunExecutor,
)
from faren.radar.scheduler import RadarScheduler
from faren.sources.orchestrator import RunAlreadyInProgressError, SourceNotFoundError
from faren.sources.probation import SourceNotReadyError
from faren.storage.db import Database
from faren.storage.repositories import RadarRepository, RadarRow, SourceRepository, SourceRow

_T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
_CREATED = _T0 - timedelta(days=1)
_INTERVAL_S = 1800


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


RunBehavior = Callable[[str], Awaitable[RunResult]]


class FakeExecutor:
    """In-memory ``ScheduledRunExecutor`` with per-source locks and pluggable behavior."""

    def __init__(self, behavior: RunBehavior | None = None) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self.calls: list[tuple[str, RunTriggerKind]] = []
        self.behavior: RunBehavior = behavior or self._ok
        self.active = 0
        self.peak_active = 0

    def get_source_lock(self, source_id: str) -> asyncio.Lock:
        return self._locks.setdefault(source_id, asyncio.Lock())

    async def run_source(
        self,
        source_id: str,
        *,
        trigger: RunTriggerKind = "manual",
        defer_analyst_dispatch: bool = False,
    ) -> RunResult:
        self.calls.append((source_id, trigger))
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        try:
            return await self.behavior(source_id)
        finally:
            self.active -= 1

    @staticmethod
    async def _ok(source_id: str) -> RunResult:
        return _result(source_id, "ok")

    @property
    def called_ids(self) -> list[str]:
        return [source_id for source_id, _ in self.calls]


def _result(source_id: str, status: RunStatus) -> RunResult:
    return RunResult(
        run_id=f"run_{source_id}",
        source_id=source_id,
        spec_version=1,
        status=status,
        started_at=_T0,
        finished_at=_T0,
        duration_ms=0.0,
    )


def _source(
    source_id: str,
    *,
    graduation_state: GraduationState = "scripted",
    health_state: HealthState = "healthy",
    schedule_enabled: bool = True,
    next_run_at: datetime | None = _T0 - timedelta(minutes=1),
    radar_id: str | None = None,
    interval_s: int = _INTERVAL_S,
) -> SourceRow:
    return SourceRow(
        source_id=source_id,
        name=f"Source {source_id}",
        seed_url=f"https://example.com/{source_id}",
        active_spec_version=1,
        graduation_state=graduation_state,
        health_state=health_state,
        baseline_established=True,
        radar_id=radar_id,
        schedule_enabled=schedule_enabled,
        schedule_interval_s=interval_s,
        next_run_at=next_run_at,
        created_at=_CREATED,
        updated_at=_CREATED,
    )


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = Database(tmp_path / "scheduler.db")
    await database.initialize()
    try:
        yield database
    finally:
        await database.close()


async def _insert(db: Database, *sources: SourceRow, radars: tuple[RadarRow, ...] = ()) -> None:
    def _do(conn: sqlite3.Connection) -> None:
        for radar in radars:
            RadarRepository.insert(conn, radar)
        for source in sources:
            SourceRepository.insert(conn, source)

    await db.run(_do)


async def _next_run_at(db: Database, source_id: str) -> datetime | None:
    row = await db.run(lambda conn: SourceRepository.get(conn, source_id))
    assert row is not None
    return row.next_run_at


def _make_scheduler(
    db: Database,
    executor: ScheduledRunExecutor,
    clock: _Clock,
    **kwargs: object,
) -> RadarScheduler:
    return RadarScheduler(db=db, executor=executor, now_fn=clock, **kwargs)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- construction


def test_fake_executor_satisfies_protocol() -> None:
    assert isinstance(FakeExecutor(), ScheduledRunExecutor)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"tick_interval_s": 0.0},
        {"tick_interval_s": -1.0},
        {"tick_interval_s": float("nan")},
        {"tick_interval_s": float("inf")},
        {"tick_interval_s": True},
        {"tick_interval_s": "5"},
        {"max_concurrent_runs": 0},
        {"max_concurrent_runs": -2},
        {"max_concurrent_runs": True},
        {"max_concurrent_runs": 1.5},
    ],
)
async def test_constructor_rejects_invalid_config(db: Database, kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        _make_scheduler(db, FakeExecutor(), _Clock(_T0), **kwargs)


# --------------------------------------------------------------------------- due selection


async def test_due_selection_runs_only_eligible_sources(db: Database) -> None:
    active_radar = RadarRow(radar_id="rad_on", name="On", created_at=_CREATED, updated_at=_CREATED)
    paused_radar = RadarRow(
        radar_id="rad_off", name="Off", status="paused", created_at=_CREATED, updated_at=_CREATED
    )
    await _insert(
        db,
        _source("src_scripted_healthy"),
        _source("src_scripted_suspect", health_state="suspect"),
        _source("src_probation", graduation_state="probation", health_state="probation"),
        _source("src_null_next", next_run_at=None),
        _source("src_active_radar", radar_id="rad_on"),
        _source("src_disabled", schedule_enabled=False),
        _source("src_future", next_run_at=_T0 + timedelta(minutes=5)),
        _source("src_exploring", graduation_state="exploring"),
        _source("src_needs_attention", health_state="needs_attention"),
        _source("src_paused_radar", radar_id="rad_off"),
        radars=(active_radar, paused_radar),
    )
    executor = FakeExecutor()
    scheduler = _make_scheduler(db, executor, _Clock(_T0), max_concurrent_runs=10)
    try:
        launched = await scheduler.run_once()
        await scheduler.wait_active_runs()
    finally:
        await scheduler.close()

    expected = {
        "src_scripted_healthy",
        "src_scripted_suspect",
        "src_probation",
        "src_null_next",
        "src_active_radar",
        "src_needs_attention",
    }
    assert set(launched) == expected
    assert len(launched) == len(expected)
    assert sorted(executor.called_ids) == sorted(expected)
    assert all(trigger == "scheduled" for _, trigger in executor.calls)
    # Ineligible sources are never claimed.
    assert await _next_run_at(db, "src_disabled") == _T0 - timedelta(minutes=1)
    assert await _next_run_at(db, "src_future") == _T0 + timedelta(minutes=5)
    assert await _next_run_at(db, "src_exploring") == _T0 - timedelta(minutes=1)
    assert await _next_run_at(db, "src_paused_radar") == _T0 - timedelta(minutes=1)


# --------------------------------------------------------------------------- claim-before-run


async def test_claim_is_persisted_before_run_source_finishes(db: Database) -> None:
    await _insert(db, _source("src_a"))
    started = asyncio.Event()
    release = asyncio.Event()
    observed: list[datetime | None] = []

    async def _behavior(source_id: str) -> RunResult:
        observed.append(await _next_run_at(db, source_id))
        started.set()
        await release.wait()
        return _result(source_id, "ok")

    executor = FakeExecutor(_behavior)
    scheduler = _make_scheduler(db, executor, _Clock(_T0))
    try:
        assert await scheduler.run_once() == ["src_a"]
        # Claim already visible in SQLite immediately after the tick, before the run completes.
        assert await _next_run_at(db, "src_a") == _T0 + timedelta(seconds=_INTERVAL_S)
        await asyncio.wait_for(started.wait(), timeout=2.0)
        assert observed == [_T0 + timedelta(seconds=_INTERVAL_S)]
        release.set()
        await scheduler.wait_active_runs()
    finally:
        release.set()
        await scheduler.close()


async def test_claim_uses_jitter_fn(db: Database) -> None:
    await _insert(db, _source("src_a"))
    scheduler = _make_scheduler(db, FakeExecutor(), _Clock(_T0), jitter_fn=lambda: 7.0)
    try:
        assert await scheduler.run_once() == ["src_a"]
        await scheduler.wait_active_runs()
    finally:
        await scheduler.close()
    assert await _next_run_at(db, "src_a") == _T0 + timedelta(seconds=_INTERVAL_S + 7)


async def test_claim_race_returning_false_skips_cleanly(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _insert(db, _source("src_a"))

    def _lost_claim(
        conn: sqlite3.Connection, source_id: str, *, next_run_at: datetime, updated_at: datetime
    ) -> bool:
        return False

    monkeypatch.setattr(SourceRepository, "claim_scheduled_run", staticmethod(_lost_claim))
    executor = FakeExecutor()
    scheduler = _make_scheduler(db, executor, _Clock(_T0))
    try:
        assert await scheduler.run_once() == []
        await scheduler.wait_active_runs()
    finally:
        await scheduler.close()
    assert executor.calls == []


# --------------------------------------------------------------------------- hot-loop prevention


async def _assert_no_relaunch(db: Database, behavior: RunBehavior) -> FakeExecutor:
    await _insert(db, _source("src_a"))
    executor = FakeExecutor(behavior)
    clock = _Clock(_T0)
    scheduler = _make_scheduler(db, executor, clock)
    try:
        assert await scheduler.run_once() == ["src_a"]
        await scheduler.wait_active_runs()
        assert await scheduler.run_once() == []
        clock.now = _T0 + timedelta(seconds=5)
        assert await scheduler.run_once() == []
        await scheduler.wait_active_runs()
    finally:
        await scheduler.close()
    assert executor.called_ids == ["src_a"]
    assert await _next_run_at(db, "src_a") == _T0 + timedelta(seconds=_INTERVAL_S)
    return executor


async def test_no_hot_loop_after_sandbox_unavailable(db: Database) -> None:
    async def _sandbox_unavailable(source_id: str) -> RunResult:
        return _result(source_id, "sandbox_unavailable")

    await _assert_no_relaunch(db, _sandbox_unavailable)


async def test_no_hot_loop_after_run_exception(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    async def _boom(source_id: str) -> RunResult:
        raise RuntimeError("sandbox exploded")

    with caplog.at_level(logging.DEBUG, logger="faren.radar.scheduler"):
        await _assert_no_relaunch(db, _boom)
    # Unexpected failures are logged, but do not crash the scheduler.
    assert any(
        record.levelno >= logging.ERROR and "src_a" in record.getMessage()
        for record in caplog.records
    )


# --------------------------------------------------------------------------- lock skips (C1.3)


async def test_locked_source_is_skipped_without_touching_next_run_at(db: Database) -> None:
    original_next = _T0 - timedelta(minutes=1)
    await _insert(db, _source("src_a", next_run_at=original_next), _source("src_b"))
    executor = FakeExecutor()
    scheduler = _make_scheduler(db, executor, _Clock(_T0))
    lock = executor.get_source_lock("src_a")
    try:
        async with lock:
            launched = await scheduler.run_once()
            await scheduler.wait_active_runs()
            assert launched == ["src_b"]
            assert await _next_run_at(db, "src_a") == original_next
        # Once the manual run releases the lock, the next tick picks it up.
        assert await scheduler.run_once() == ["src_a"]
        await scheduler.wait_active_runs()
    finally:
        await scheduler.close()
    assert executor.called_ids == ["src_b", "src_a"]


async def test_in_flight_source_is_not_relaunched_even_when_due_again(db: Database) -> None:
    await _insert(db, _source("src_a"))
    release = asyncio.Event()

    async def _slow(source_id: str) -> RunResult:
        await release.wait()
        return _result(source_id, "ok")

    executor = FakeExecutor(_slow)
    clock = _Clock(_T0)
    scheduler = _make_scheduler(db, executor, clock)
    try:
        assert await scheduler.run_once() == ["src_a"]
        await asyncio.sleep(0)
        # Jump past the claimed next_run_at while the first run is still in flight.
        clock.now = _T0 + timedelta(seconds=_INTERVAL_S * 2)
        claimed = await _next_run_at(db, "src_a")
        assert await scheduler.run_once() == []
        assert await _next_run_at(db, "src_a") == claimed
        release.set()
        await scheduler.wait_active_runs()
    finally:
        release.set()
        await scheduler.close()
    assert executor.called_ids == ["src_a"]


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda source_id: RunAlreadyInProgressError(source_id),
        lambda source_id: SourceNotReadyError(source_id, "exploring"),
        lambda source_id: SourceNotFoundError(source_id),
    ],
    ids=["run_already_in_progress", "source_not_ready", "source_not_found"],
)
async def test_clean_skip_exceptions_do_not_log_errors(
    db: Database,
    caplog: pytest.LogCaptureFixture,
    exc_factory: Callable[[str], Exception],
) -> None:
    await _insert(db, _source("src_a"))

    async def _raise(source_id: str) -> RunResult:
        raise exc_factory(source_id)

    executor = FakeExecutor(_raise)
    scheduler = _make_scheduler(db, executor, _Clock(_T0))
    with caplog.at_level(logging.DEBUG):
        try:
            assert await scheduler.run_once() == ["src_a"]
            await scheduler.wait_active_runs()
            assert await scheduler.run_once() == []
        finally:
            await scheduler.close()
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert executor.called_ids == ["src_a"]


# --------------------------------------------------------------------------- concurrency cap


async def test_concurrency_cap_never_exceeds_two(db: Database) -> None:
    ids = [f"src_{i}" for i in range(4)]
    await _insert(db, *(_source(source_id) for source_id in ids))
    release = asyncio.Event()

    async def _blocking(source_id: str) -> RunResult:
        await release.wait()
        return _result(source_id, "ok")

    executor = FakeExecutor(_blocking)
    scheduler = _make_scheduler(db, executor, _Clock(_T0))
    try:
        first = await scheduler.run_once()
        assert len(first) == 2
        for _ in range(5):
            await asyncio.sleep(0)
        assert executor.active == 2
        # A second tick while both slots are busy launches nothing.
        assert await scheduler.run_once() == []
        release.set()
        await scheduler.wait_active_runs()
        second = await scheduler.run_once()
        await scheduler.wait_active_runs()
    finally:
        release.set()
        await scheduler.close()
    assert sorted(first + second) == ids
    assert executor.peak_active <= 2
    assert sorted(executor.called_ids) == ids


async def _free_permits(semaphore: asyncio.Semaphore) -> int:
    """Count currently free permits without blocking (acquire until locked, then release)."""
    taken = 0
    while not semaphore.locked():
        await semaphore.acquire()
        taken += 1
    for _ in range(taken):
        semaphore.release()
    return taken


async def test_shared_semaphore_limits_claims_and_picks_up_rest_later(db: Database) -> None:
    ids = [f"src_{i}" for i in range(4)]
    await _insert(db, *(_source(source_id) for source_id in ids))
    release = asyncio.Event()

    async def _blocking(source_id: str) -> RunResult:
        await release.wait()
        return _result(source_id, "ok")

    executor = FakeExecutor(_blocking)
    semaphore = asyncio.BoundedSemaphore(2)
    scheduler = _make_scheduler(
        db, executor, _Clock(_T0), concurrency_semaphore=semaphore, max_concurrent_runs=4
    )
    try:
        first = await scheduler.run_once()
        assert len(first) == 2
        for _ in range(5):
            await asyncio.sleep(0)
        assert executor.active == 2
        assert await _free_permits(semaphore) == 0
        # Zero over-claiming: sources without a permit keep their original next_run_at.
        for source_id in set(ids) - set(first):
            assert await _next_run_at(db, source_id) == _T0 - timedelta(minutes=1)
        release.set()
        await scheduler.wait_active_runs()
        assert await _free_permits(semaphore) == 2
        second = await scheduler.run_once()
        await scheduler.wait_active_runs()
    finally:
        release.set()
        await scheduler.close()
    assert sorted(first + second) == ids
    assert executor.peak_active == 2
    assert sorted(executor.called_ids) == ids
    assert await _free_permits(semaphore) == 2


async def test_fully_held_shared_semaphore_claims_nothing(db: Database) -> None:
    ids = [f"src_{i}" for i in range(3)]
    await _insert(db, *(_source(source_id) for source_id in ids))
    semaphore = asyncio.BoundedSemaphore(2)
    # Simulates a C4 Radar batch currently holding every shared permit.
    await semaphore.acquire()
    await semaphore.acquire()
    release = asyncio.Event()

    async def _blocking(source_id: str) -> RunResult:
        await release.wait()
        return _result(source_id, "ok")

    executor = FakeExecutor(_blocking)
    scheduler = _make_scheduler(
        db, executor, _Clock(_T0), concurrency_semaphore=semaphore, max_concurrent_runs=2
    )
    try:
        assert await scheduler.run_once() == []
        for source_id in ids:
            assert await _next_run_at(db, source_id) == _T0 - timedelta(minutes=1)
        assert executor.calls == []
        semaphore.release()
        semaphore.release()
        launched = await scheduler.run_once()
        release.set()
        await scheduler.wait_active_runs()
    finally:
        release.set()
        await scheduler.close()
    assert len(launched) == 2
    assert sorted(executor.called_ids) == sorted(launched)
    assert executor.peak_active == 2
    assert await _free_permits(semaphore) == 2


async def test_half_held_shared_semaphore_claims_only_one(db: Database) -> None:
    ids = [f"src_{i}" for i in range(3)]
    await _insert(db, *(_source(source_id) for source_id in ids))
    semaphore = asyncio.BoundedSemaphore(2)
    await semaphore.acquire()
    release = asyncio.Event()

    async def _blocking(source_id: str) -> RunResult:
        await release.wait()
        return _result(source_id, "ok")

    executor = FakeExecutor(_blocking)
    scheduler = _make_scheduler(
        db, executor, _Clock(_T0), concurrency_semaphore=semaphore, max_concurrent_runs=2
    )
    try:
        launched = await scheduler.run_once()
        assert len(launched) == 1
        claimed = [source_id for source_id in ids if source_id in launched]
        for source_id in set(ids) - set(claimed):
            assert await _next_run_at(db, source_id) == _T0 - timedelta(minutes=1)
        assert await _free_permits(semaphore) == 0
        release.set()
        await scheduler.wait_active_runs()
        # Only the scheduler's permit came back; the batch still holds its own.
        assert await _free_permits(semaphore) == 1
    finally:
        release.set()
        await scheduler.close()
    semaphore.release()
    assert await _free_permits(semaphore) == 2


async def test_lost_claim_releases_permit(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    await _insert(db, _source("src_a"), _source("src_b"))

    def _lost_claim(
        conn: sqlite3.Connection, source_id: str, *, next_run_at: datetime, updated_at: datetime
    ) -> bool:
        return False

    monkeypatch.setattr(SourceRepository, "claim_scheduled_run", staticmethod(_lost_claim))
    semaphore = asyncio.BoundedSemaphore(2)
    executor = FakeExecutor()
    scheduler = _make_scheduler(db, executor, _Clock(_T0), concurrency_semaphore=semaphore)
    try:
        assert await scheduler.run_once() == []
    finally:
        await scheduler.close()
    assert executor.calls == []
    assert await _free_permits(semaphore) == 2


async def test_claim_exception_releases_permit(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _insert(db, _source("src_a"))

    def _broken_claim(
        conn: sqlite3.Connection, source_id: str, *, next_run_at: datetime, updated_at: datetime
    ) -> bool:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(SourceRepository, "claim_scheduled_run", staticmethod(_broken_claim))
    semaphore = asyncio.BoundedSemaphore(2)
    executor = FakeExecutor()
    scheduler = _make_scheduler(db, executor, _Clock(_T0), concurrency_semaphore=semaphore)
    try:
        with pytest.raises(sqlite3.OperationalError):
            await scheduler.run_once()
        assert scheduler.in_flight == frozenset()
    finally:
        await scheduler.close()
    assert executor.calls == []
    assert await _free_permits(semaphore) == 2


async def test_cancellation_during_claim_releases_permit(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _insert(db, _source("src_a"))
    entered = threading.Event()
    unblock = threading.Event()
    original = SourceRepository.claim_scheduled_run

    def _slow_claim(
        conn: sqlite3.Connection, source_id: str, *, next_run_at: datetime, updated_at: datetime
    ) -> bool:
        entered.set()
        unblock.wait(timeout=5.0)
        return original(conn, source_id, next_run_at=next_run_at, updated_at=updated_at)

    monkeypatch.setattr(SourceRepository, "claim_scheduled_run", staticmethod(_slow_claim))
    semaphore = asyncio.BoundedSemaphore(2)
    executor = FakeExecutor()
    scheduler = _make_scheduler(db, executor, _Clock(_T0), concurrency_semaphore=semaphore)
    tick = asyncio.create_task(scheduler.run_once())
    try:
        assert await asyncio.to_thread(entered.wait, 5.0)
        assert await _free_permits(semaphore) == 1
        tick.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tick
        assert await _free_permits(semaphore) == 2
    finally:
        unblock.set()
        await scheduler.close()
    assert executor.calls == []


async def test_run_cancelled_before_start_releases_permit(db: Database) -> None:
    await _insert(db, _source("src_a"))
    semaphore = asyncio.BoundedSemaphore(2)
    executor = FakeExecutor()
    before = _scheduler_tasks()
    scheduler = _make_scheduler(db, executor, _Clock(_T0), concurrency_semaphore=semaphore)
    assert await scheduler.run_once() == ["src_a"]
    # Close without yielding: the run tasks are cancelled before their coroutines start.
    await scheduler.close(timeout_s=1.0)
    assert executor.calls == []
    assert scheduler.in_flight == frozenset()
    assert await _free_permits(semaphore) == 2
    assert _scheduler_tasks() - before == set()


# --------------------------------------------------------------------------- clock and jitter


@pytest.mark.parametrize("bad_jitter", [-1.0, float("nan"), float("inf"), True])
async def test_invalid_jitter_raises_and_claims_nothing(db: Database, bad_jitter: float) -> None:
    await _insert(db, _source("src_a"))
    semaphore = asyncio.BoundedSemaphore(2)
    executor = FakeExecutor()
    scheduler = _make_scheduler(
        db,
        executor,
        _Clock(_T0),
        concurrency_semaphore=semaphore,
        jitter_fn=lambda: bad_jitter,
    )
    try:
        with pytest.raises(ValueError):
            await scheduler.run_once()
    finally:
        await scheduler.close()
    assert executor.calls == []
    assert await _next_run_at(db, "src_a") == _T0 - timedelta(minutes=1)
    assert await _free_permits(semaphore) == 2


async def test_naive_now_fn_raises_and_claims_nothing(db: Database) -> None:
    await _insert(db, _source("src_a"))
    executor = FakeExecutor()
    naive = _Clock(_T0.replace(tzinfo=None))
    scheduler = _make_scheduler(db, executor, naive)
    try:
        with pytest.raises(ValueError):
            await scheduler.run_once()
    finally:
        await scheduler.close()
    assert executor.calls == []
    assert await _next_run_at(db, "src_a") == _T0 - timedelta(minutes=1)


async def test_non_utc_now_fn_is_normalized_to_utc(db: Database) -> None:
    await _insert(db, _source("src_a"))
    istanbul_now = _T0.astimezone(timezone(timedelta(hours=3)))
    scheduler = _make_scheduler(db, FakeExecutor(), _Clock(istanbul_now))
    try:
        assert await scheduler.run_once() == ["src_a"]
        await scheduler.wait_active_runs()
    finally:
        await scheduler.close()
    next_run_at = await _next_run_at(db, "src_a")
    assert next_run_at == _T0 + timedelta(seconds=_INTERVAL_S)
    assert next_run_at is not None and next_run_at.utcoffset() == timedelta(0)


# --------------------------------------------------------------------------- no catch-up burst


async def test_long_overdue_source_runs_once_without_catch_up_burst(db: Database) -> None:
    old_next = _T0 - timedelta(hours=10)
    await _insert(db, _source("src_a", next_run_at=old_next))
    executor = FakeExecutor()
    clock = _Clock(_T0)
    scheduler = _make_scheduler(db, executor, clock)
    try:
        assert await scheduler.run_once() == ["src_a"]
        await scheduler.wait_active_runs()
        for offset_s in (0, 1, 60, _INTERVAL_S - 1):
            clock.now = _T0 + timedelta(seconds=offset_s)
            assert await scheduler.run_once() == []
        await scheduler.wait_active_runs()
    finally:
        await scheduler.close()
    assert executor.called_ids == ["src_a"]
    assert await _next_run_at(db, "src_a") == _T0 + timedelta(seconds=_INTERVAL_S)
    assert await _next_run_at(db, "src_a") != old_next + timedelta(seconds=_INTERVAL_S)


# --------------------------------------------------------------------------- lifecycle


def _scheduler_tasks() -> set[asyncio.Task[object]]:
    current = asyncio.current_task()
    return {task for task in asyncio.all_tasks() if task is not current and not task.done()}


async def test_start_runs_background_ticks_and_close_leaks_nothing(db: Database) -> None:
    await _insert(db, _source("src_a"))
    ran = asyncio.Event()

    async def _behavior(source_id: str) -> RunResult:
        ran.set()
        return _result(source_id, "ok")

    executor = FakeExecutor(_behavior)
    before = _scheduler_tasks()
    scheduler = _make_scheduler(db, executor, _Clock(_T0), tick_interval_s=0.01)
    scheduler.start()
    scheduler.start()  # idempotent
    assert len(_scheduler_tasks() - before) == 1
    await asyncio.wait_for(ran.wait(), timeout=2.0)
    await scheduler.close()
    assert _scheduler_tasks() - before == set()
    assert executor.called_ids == ["src_a"]
    # Closing again is a no-op; start() after close() does nothing.
    await scheduler.close()
    scheduler.start()
    assert _scheduler_tasks() - before == set()
    assert await scheduler.run_once() == []


async def test_close_cancels_hanging_runs_within_timeout(db: Database) -> None:
    await _insert(db, _source("src_a"), _source("src_b"))
    cancelled: list[str] = []

    async def _hang(source_id: str) -> RunResult:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(source_id)
            raise
        raise AssertionError("unreachable")

    executor = FakeExecutor(_hang)
    before = _scheduler_tasks()
    scheduler = _make_scheduler(db, executor, _Clock(_T0), tick_interval_s=60.0)
    scheduler.start()
    launched = await scheduler.run_once()
    assert sorted(launched) == ["src_a", "src_b"]
    for _ in range(5):
        await asyncio.sleep(0)
    await asyncio.wait_for(scheduler.close(timeout_s=1.0), timeout=3.0)
    assert sorted(cancelled) == ["src_a", "src_b"]
    assert _scheduler_tasks() - before == set()


async def test_tick_loop_survives_tick_failures(
    db: Database, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await _insert(db, _source("src_a"))
    calls = 0
    original = SourceRepository.list_due_for_schedule

    def _flaky(conn: sqlite3.Connection, *, now: datetime, limit: int = 20) -> list[SourceRow]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise sqlite3.OperationalError("database is locked")
        return original(conn, now=now, limit=limit)

    monkeypatch.setattr(SourceRepository, "list_due_for_schedule", staticmethod(_flaky))
    ran = asyncio.Event()

    async def _behavior(source_id: str) -> RunResult:
        ran.set()
        return _result(source_id, "ok")

    scheduler = _make_scheduler(db, FakeExecutor(_behavior), _Clock(_T0), tick_interval_s=0.01)
    with caplog.at_level(logging.DEBUG, logger="faren.radar.scheduler"):
        scheduler.start()
        try:
            await asyncio.wait_for(ran.wait(), timeout=2.0)
        finally:
            await scheduler.close()
    assert calls >= 2
    assert any("tick" in record.getMessage().lower() for record in caplog.records)


async def test_close_timeout_validation(db: Database) -> None:
    scheduler = _make_scheduler(db, FakeExecutor(), _Clock(_T0))
    with pytest.raises(ValueError):
        await scheduler.close(timeout_s=-1.0)
    await scheduler.close()


async def test_close_uses_single_deadline_and_warns_on_stubborn_runs(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    await _insert(db, _source("src_a"))
    finish = asyncio.Event()

    async def _stubborn(source_id: str) -> RunResult:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await finish.wait()  # ignores cancellation until the test lets it go
        return _result(source_id, "ok")

    scheduler = _make_scheduler(db, FakeExecutor(_stubborn), _Clock(_T0), tick_interval_s=60.0)
    scheduler.start()
    assert await scheduler.run_once() == ["src_a"]
    for _ in range(5):
        await asyncio.sleep(0)
    loop = asyncio.get_running_loop()
    started = loop.time()
    with caplog.at_level(logging.WARNING, logger="faren.radar.scheduler"):
        await scheduler.close(timeout_s=0.2)
    assert loop.time() - started < 1.0
    assert any("timed out" in record.getMessage() for record in caplog.records)
    finish.set()
    await scheduler.wait_active_runs()


async def test_external_cancellation_of_close_propagates(db: Database) -> None:
    await _insert(db, _source("src_a"))
    finish = asyncio.Event()

    async def _stubborn(source_id: str) -> RunResult:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await finish.wait()
        return _result(source_id, "ok")

    scheduler = _make_scheduler(db, FakeExecutor(_stubborn), _Clock(_T0), tick_interval_s=60.0)
    scheduler.start()
    assert await scheduler.run_once() == ["src_a"]
    for _ in range(5):
        await asyncio.sleep(0)
    closer = asyncio.create_task(scheduler.close(timeout_s=30.0))
    for _ in range(5):
        await asyncio.sleep(0)
    closer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closer
    assert closer.cancelled()
    finish.set()
    await scheduler.wait_active_runs()


async def test_assertion_error_propagates_from_wait_active_runs_and_close(db: Database) -> None:
    """C6: ForbiddenLLM / AssertionError in scheduled runs propagates and releases permits."""
    await _insert(db, _source("src_a"), _source("src_b"))

    async def _forbidden(source_id: str) -> RunResult:
        raise AssertionError(f"ForbiddenLLM invoked for {source_id}")

    semaphore = asyncio.Semaphore(2)
    clock = _Clock(_T0)
    scheduler = RadarScheduler(
        db=db,
        executor=FakeExecutor(_forbidden),
        concurrency_semaphore=semaphore,
        tick_interval_s=60.0,
        max_concurrent_runs=2,
        now_fn=clock,
    )
    launched = await scheduler.run_once()
    assert sorted(launched) == ["src_a", "src_b"]

    with pytest.raises(AssertionError, match="ForbiddenLLM invoked"):
        await scheduler.wait_active_runs()

    # Semaphore permits and in_flight state are fully released after the AssertionError.
    assert scheduler.in_flight == frozenset()
    assert not semaphore.locked()
    await semaphore.acquire()
    await semaphore.acquire()
    semaphore.release()
    semaphore.release()

    # Trigger another due run and verify close() also propagates AssertionError uncaught.
    clock.now += timedelta(seconds=3600)
    launched_2 = await scheduler.run_once()
    assert sorted(launched_2) == ["src_a", "src_b"]
    for _ in range(5):
        await asyncio.sleep(0)

    with pytest.raises(AssertionError, match="ForbiddenLLM invoked"):
        await scheduler.close()
    assert scheduler.in_flight == frozenset()
