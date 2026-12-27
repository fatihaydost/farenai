"""Tests for SQLite migration 0006_repair_attempts.sql and M4a-2 repair/canary repositories."""

from __future__ import annotations

import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from faren.storage.db import (
    DEFAULT_MIGRATIONS_DIR,
    get_schema_version,
    open_connection,
    run_migrations,
)
from faren.storage.repositories import (
    HealthCanaryCheckRepository,
    HealthCanaryCheckRow,
    RepairAttemptRepository,
    RepairAttemptRow,
    SourceRepository,
    SourceRow,
)
from faren.time import format_sqlite_utc

_TS0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
_TS1 = datetime(2026, 12, 11, 10, 15, 0, tzinfo=UTC)
_TS2 = datetime(2026, 12, 11, 10, 30, 0, tzinfo=UTC)
_TS_NEXT_DAY = datetime(2026, 12, 12, 1, 0, 0, tzinfo=UTC)
_TS0_STR = format_sqlite_utc(_TS0)
_TS1_STR = format_sqlite_utc(_TS1)


def _copy_migrations_up_to_0005(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name in (
        "0001_initial.sql",
        "0002_core_tables.sql",
        "0003_llm_budget.sql",
        "0004_graduation_explorer.sql",
        "0005_radar_analyst_scheduler.sql",
    ):
        shutil.copy2(DEFAULT_MIGRATIONS_DIR / name, dest / name)
    return dest


def _make_source(
    source_id: str,
    *,
    graduation_state: str = "scripted",
    health_state: str = "healthy",
    schedule_enabled: bool = True,
    next_run_at: datetime | None = _TS0,
    repair_attempts_for_incident: int = 0,
) -> SourceRow:
    return SourceRow.model_validate(
        {
            "source_id": source_id,
            "name": f"Source {source_id}",
            "seed_url": f"https://example.org/{source_id}",
            "active_spec_version": 1,
            "graduation_state": graduation_state,
            "health_state": health_state,
            "baseline_established": True,
            "consecutive_suspect_runs": 0,
            "schema_locked": True,
            "probation_verified_runs": 2 if graduation_state == "scripted" else 0,
            "probation_required_runs": 2,
            "schedule_enabled": schedule_enabled,
            "schedule_interval_s": 1800,
            "next_run_at": next_run_at,
            "repair_attempts_for_incident": repair_attempts_for_incident,
            "created_at": _TS0,
            "updated_at": _TS0,
        }
    )


def test_migration_0006_preserves_existing_sources_and_enforces_single_running_partial_unique_index(
    tmp_path: Path,
) -> None:
    """0006 upgrades a populated 0005 DB natively and enforces ux_repair_attempts_single_running."""
    migration_path = DEFAULT_MIGRATIONS_DIR / "0006_repair_attempts.sql"
    assert migration_path.is_file()
    sql = migration_path.read_text(encoding="utf-8")
    assert "faren:foreign_keys_off" not in sql

    db_path = tmp_path / "upgrade_0005_to_0006.db"
    migs_0005 = _copy_migrations_up_to_0005(tmp_path / "migs_0005")
    conn = open_connection(db_path)
    try:
        assert run_migrations(conn, migrations_dir=migs_0005) == [
            "0001_initial.sql",
            "0002_core_tables.sql",
            "0003_llm_budget.sql",
            "0004_graduation_explorer.sql",
            "0005_radar_analyst_scheduler.sql",
        ]
        conn.execute(
            """
            INSERT INTO sources (
                source_id, name, seed_url, active_spec_version, graduation_state, health_state,
                baseline_established, consecutive_suspect_runs, schema_locked,
                probation_verified_runs, probation_required_runs, schedule_enabled,
                schedule_interval_s, next_run_at, created_at, updated_at
            ) VALUES (
                'src-legacy', 'Legacy', 'https://example.org/legacy', 1, 'scripted', 'healthy',
                1, 0, 1, 2, 2, 1, 1800, ?, ?, ?
            )
            """,
            (_TS0_STR, _TS0_STR, _TS0_STR),
        )
        conn.execute(
            """
            INSERT INTO runs (
                run_id, source_id, spec_version, status, started_at, finished_at, duration_ms
            ) VALUES ('run-1', 'src-legacy', 1, 'extract_error', ?, ?, 10.0)
            """,
            (_TS0_STR, _TS1_STR),
        )
        conn.commit()

        applied = run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)
        assert applied == [
            "0006_repair_attempts.sql",
            "0007_m5_xray_secrets_audit.sql",
            "0008_m6a_mcp_servers.sql",
            "0009_m6b_hitl_actions_skills.sql",
            "0010_m7_preferences_telegram.sql",
            "0011_record_position.sql",
            "0012_source_empty_since.sql",
            "0013_explore_sign_in.sql",
        ]
        assert get_schema_version(conn) == "0013_explore_sign_in.sql"
        assert run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR) == []
        assert int(conn.execute("PRAGMA foreign_keys;").fetchone()[0]) == 1
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
        assert not (tmp_path / "upgrade_0005_to_0006.db.pre-0006.bak").exists()

        legacy = SourceRepository.get(conn, "src-legacy")
        assert legacy is not None
        assert legacy.repair_attempts_for_incident == 0

        # CHECK constraint on sources.repair_attempts_for_incident >= 0.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE sources SET repair_attempts_for_incident = -1 "
                "WHERE source_id = 'src-legacy'"
            )
        conn.rollback()

        # Partial unique index ux_repair_attempts_single_running enforces <= 1 running per source.
        first_running = RepairAttemptRow(
            attempt_id="att-1",
            source_id="src-legacy",
            run_id="run-1",
            from_spec_version=1,
            trigger_reason="extract_error",
            attempt_number=1,
            status="running",
            started_at=_TS1,
        )
        RepairAttemptRepository.insert(conn, first_running)
        conn.commit()

        second_running = RepairAttemptRow(
            attempt_id="att-2",
            source_id="src-legacy",
            run_id="run-1",
            from_spec_version=1,
            trigger_reason="extract_error",
            attempt_number=2,
            status="running",
            started_at=_TS2,
        )
        with pytest.raises(sqlite3.IntegrityError):
            RepairAttemptRepository.insert(conn, second_running)
        conn.rollback()

        # Transitioning first attempt to non-running allows a new running attempt and multiple
        # historical non-running rows for the same source.
        RepairAttemptRepository.update(
            conn,
            first_running.model_copy(
                update={
                    "status": "rejected_shadow",
                    "shadow_overlap_score": 0.4,
                    "shadow_fill_rate": 0.9,
                    "shadow_record_count": 3,
                    "detail": "overlap_below_threshold",
                    "finished_at": _TS2,
                }
            ),
        )
        RepairAttemptRepository.insert(conn, second_running)
        conn.commit()

        # Deleting the run sets repair_attempts.run_id = NULL (ON DELETE SET NULL).
        conn.execute("DELETE FROM runs WHERE run_id = 'run-1'")
        conn.commit()
        loaded_att2 = RepairAttemptRepository.get(conn, "att-2")
        assert loaded_att2 is not None
        assert loaded_att2.run_id is None

        # Scheduler eligibility: excludes confirmed_drift and repairing;
        # keeps healthy, suspect, needs_attention, and post-repair probation due!
        for sid, hstate in (
            ("src-healthy", "healthy"),
            ("src-suspect", "suspect"),
            ("src-probation", "probation"),
            ("src-drift", "confirmed_drift"),
            ("src-repairing", "repairing"),
            ("src-attention", "needs_attention"),
        ):
            SourceRepository.insert(conn, _make_source(sid, health_state=hstate))
        conn.commit()

        due = SourceRepository.list_due_for_schedule(conn, now=_TS1, limit=20)
        due_ids = {s.source_id for s in due}
        assert {
            "src-legacy",
            "src-healthy",
            "src-suspect",
            "src-probation",
            "src-attention",
        } == due_ids
        assert {"src-drift", "src-repairing"}.isdisjoint(due_ids)

        assert (
            SourceRepository.claim_scheduled_run(
                conn, "src-probation", next_run_at=_TS2, updated_at=_TS1
            )
            is True
        )
        assert (
            SourceRepository.claim_scheduled_run(
                conn, "src-drift", next_run_at=_TS2, updated_at=_TS1
            )
            is False
        )
        assert (
            SourceRepository.claim_scheduled_run(
                conn, "src-repairing", next_run_at=_TS2, updated_at=_TS1
            )
            is False
        )
        conn.commit()

        # Deleting source cascades repair_attempts and health_canary_checks cleanly.
        HealthCanaryCheckRepository.insert(
            conn,
            HealthCanaryCheckRow(
                check_id="hc-del",
                source_id="src-legacy",
                spec_version=1,
                dom_fingerprint="fp-del",
                outcome="empty_ok",
                extracted_count=0,
                estimated_count=0,
                llm_calls=1,
                total_tokens=200,
                checked_at=_TS1,
            ),
        )
        conn.commit()
        conn.execute("DELETE FROM sources WHERE source_id = 'src-legacy'")
        conn.commit()
        assert RepairAttemptRepository.get(conn, "att-1") is None
        assert RepairAttemptRepository.get(conn, "att-2") is None
        assert conn.execute("SELECT COUNT(*) FROM health_canary_checks").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn.close()


def test_repair_attempt_and_health_canary_repositories_daily_counts_cache_and_orphan_sweep(
    tmp_path: Path,
) -> None:
    """Verify RepairAttemptRepository and HealthCanaryCheckRepository CRUD, caps, cache & sweep."""
    # Pydantic validation guards.
    with pytest.raises(ValidationError):
        RepairAttemptRow(
            attempt_id="bad-num",
            source_id="src-1",
            from_spec_version=1,
            trigger_reason="extract_error",
            attempt_number=3,
            status="running",
            started_at=_TS0,
        )
    with pytest.raises(ValidationError):
        RepairAttemptRow(
            attempt_id="bad-ver",
            source_id="src-1",
            from_spec_version=2,
            to_spec_version=2,
            trigger_reason="extract_error",
            attempt_number=1,
            status="succeeded",
            started_at=_TS0,
        )

    conn = open_connection(tmp_path / "repos_0006.db")
    try:
        run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)
        SourceRepository.insert(conn, _make_source("src-1", health_state="repairing"))
        SourceRepository.insert(conn, _make_source("src-2", health_state="confirmed_drift"))
        SourceRepository.insert(conn, _make_source("src-3", health_state="probation"))
        conn.commit()

        att1 = RepairAttemptRow(
            attempt_id="att-01",
            source_id="src-1",
            from_spec_version=1,
            trigger_reason="extract_error",
            attempt_number=1,
            status="failed",
            llm_calls=2,
            total_tokens=1500,
            duration_ms=420.5,
            model="meta/test:free",
            detail="shadow_failed",
            started_at=_TS0,
            finished_at=_TS1,
        )
        att2 = RepairAttemptRow(
            attempt_id="att-02",
            source_id="src-1",
            from_spec_version=1,
            trigger_reason="extract_error",
            attempt_number=2,
            status="running",
            started_at=_TS1,
        )
        att_next_day = RepairAttemptRow(
            attempt_id="att-03",
            source_id="src-1",
            from_spec_version=1,
            to_spec_version=2,
            trigger_reason="manual",
            attempt_number=1,
            status="succeeded",
            shadow_overlap_score=0.95,
            shadow_fill_rate=1.0,
            shadow_record_count=6,
            llm_calls=1,
            total_tokens=900,
            started_at=_TS_NEXT_DAY,
            finished_at=_TS_NEXT_DAY + timedelta(seconds=5),
        )
        RepairAttemptRepository.insert(conn, att1)
        RepairAttemptRepository.insert(conn, att2)
        RepairAttemptRepository.insert(conn, att_next_day)
        conn.commit()

        assert (
            RepairAttemptRepository.count_for_day(conn, source_id="src-1", day_utc="2026-12-11")
            == 2
        )
        assert (
            RepairAttemptRepository.count_for_day(conn, source_id="src-1", day_utc="2026-12-12")
            == 1
        )
        running = RepairAttemptRepository.get_running_for_source(conn, "src-1")
        assert running is not None and running.attempt_id == "att-02"
        latest = RepairAttemptRepository.latest_for_source(conn, "src-1")
        assert latest is not None and latest.attempt_id == "att-03"

        # Startup orphan sweep fails running attempts and resets stuck confirmed_drift/repairing.
        swept_attempts = RepairAttemptRepository.fail_orphaned_running(
            conn, finished_at=_TS2, detail="interrupted_by_shutdown"
        )
        assert [row.attempt_id for row in swept_attempts] == ["att-02"]
        assert swept_attempts[0].status == "failed"
        assert swept_attempts[0].detail == "interrupted_by_shutdown"
        assert RepairAttemptRepository.get_running_for_source(conn, "src-1") is None

        reset_sources = SourceRepository.reset_stuck_repair_states(conn, updated_at=_TS2)
        assert set(reset_sources) == {"src-1", "src-2"}
        assert SourceRepository.get(conn, "src-1").health_state == "needs_attention"  # type: ignore[union-attr]
        assert SourceRepository.get(conn, "src-2").health_state == "needs_attention"  # type: ignore[union-attr]
        assert SourceRepository.get(conn, "src-3").health_state == "probation"  # type: ignore[union-attr]
        conn.commit()

        # HealthCanaryCheckRepository: daily LLM count, 24h positive cache, latest_for_day.
        old_check = HealthCanaryCheckRow(
            check_id="hc-old",
            source_id="src-1",
            spec_version=1,
            dom_fingerprint="fp-aaa",
            outcome="empty_ok",
            extracted_count=0,
            estimated_count=0,
            llm_calls=1,
            total_tokens=300,
            checked_at=_TS0 - timedelta(hours=25),
        )
        fresh_empty = HealthCanaryCheckRow(
            check_id="hc-1",
            source_id="src-1",
            spec_version=1,
            dom_fingerprint="fp-bbb",
            outcome="empty_ok",
            extracted_count=0,
            estimated_count=0,
            llm_calls=1,
            total_tokens=250,
            checked_at=_TS0,
        )
        fresh_zero_llm = HealthCanaryCheckRow(
            check_id="hc-2",
            source_id="src-1",
            spec_version=1,
            dom_fingerprint="fp-ccc",
            outcome="inconclusive",
            extracted_count=2,
            estimated_count=None,
            llm_calls=0,
            total_tokens=0,
            checked_at=_TS1,
        )
        fresh_count_ok = HealthCanaryCheckRow(
            check_id="hc-3",
            source_id="src-1",
            spec_version=1,
            dom_fingerprint="fp-ddd",
            outcome="count_ok",
            extracted_count=10,
            estimated_count=10,
            llm_calls=1,
            total_tokens=310,
            checked_at=_TS2,
        )
        for row in (old_check, fresh_empty, fresh_zero_llm, fresh_count_ok):
            HealthCanaryCheckRepository.insert(conn, row)
        conn.commit()

        # Only rows with llm_calls > 0 on 2026-12-11 count toward daily cap (hc-1 + hc-3 = 2).
        assert (
            HealthCanaryCheckRepository.count_llm_calls_for_day(
                conn, source_id="src-1", day_utc="2026-12-11"
            )
            == 2
        )
        # 24h cache lookup ignores >24h old row and ignores inconclusive.
        since_24h = _TS2 - timedelta(hours=24)
        assert (
            HealthCanaryCheckRepository.latest_cached_positive(
                conn,
                source_id="src-1",
                spec_version=1,
                dom_fingerprint="fp-aaa",
                since=since_24h,
            )
            is None
        )
        assert (
            HealthCanaryCheckRepository.latest_cached_positive(
                conn,
                source_id="src-1",
                spec_version=1,
                dom_fingerprint="fp-ccc",
                since=since_24h,
            )
            is None
        )
        cached_hit = HealthCanaryCheckRepository.latest_cached_positive(
            conn,
            source_id="src-1",
            spec_version=1,
            dom_fingerprint="fp-bbb",
            since=since_24h,
        )
        assert cached_hit is not None and cached_hit.check_id == "hc-1"

        # latest_for_day returns the newest same-UTC-day row for (source_id, spec_version).
        latest_today = HealthCanaryCheckRepository.latest_for_day(
            conn, source_id="src-1", spec_version=1, day_utc="2026-12-11"
        )
        assert latest_today is not None and latest_today.check_id == "hc-3"
        assert (
            HealthCanaryCheckRepository.latest_for_day(
                conn, source_id="src-1", spec_version=2, day_utc="2026-12-11"
            )
            is None
        )
    finally:
        conn.close()
