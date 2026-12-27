"""Tests for SQLite migration 0005_radar_analyst_scheduler.sql and SourceRepository M3 methods."""

from __future__ import annotations

import shutil
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from faren.storage.db import (
    DEFAULT_MIGRATIONS_DIR,
    Database,
    get_schema_version,
    open_connection,
    run_migrations,
)
from faren.storage.repositories import SourceRepository, SourceRow
from faren.time import format_sqlite_utc

_TS0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
_TS1 = datetime(2026, 12, 11, 10, 15, 0, tzinfo=UTC)
_TS2 = datetime(2026, 12, 11, 10, 30, 0, tzinfo=UTC)
_TS0_STR = format_sqlite_utc(_TS0)
_TS1_STR = format_sqlite_utc(_TS1)
_TS2_STR = format_sqlite_utc(_TS2)


def _copy_migrations_up_to_0004(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name in (
        "0001_initial.sql",
        "0002_core_tables.sql",
        "0003_llm_budget.sql",
        "0004_graduation_explorer.sql",
    ):
        shutil.copy2(DEFAULT_MIGRATIONS_DIR / name, dest / name)
    return dest


def _read_fk_pragma(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA foreign_keys;").fetchone()
    assert row is not None
    return int(row[0])


def _read_table_counts(conn: sqlite3.Connection, tables: tuple[str, ...]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in tables:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        assert row is not None
        counts[table] = int(row[0])
    return counts


def _insert_radar(
    conn: sqlite3.Connection,
    radar_id: str,
    *,
    name: str = "Scholarship Watch",
    description: str = "Track grants and deadlines",
    status: str = "active",
    created_at: str = _TS0_STR,
    updated_at: str = _TS0_STR,
) -> None:
    conn.execute(
        """
        INSERT INTO radars (radar_id, name, description, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (radar_id, name, description, status, created_at, updated_at),
    )


def _make_source(
    source_id: str,
    *,
    name: str = "Source",
    seed_url: str = "https://example.org/items",
    active_spec_version: int | None = 1,
    graduation_state: str = "scripted",
    health_state: str = "healthy",
    radar_id: str | None = None,
    schedule_enabled: bool = False,
    schedule_interval_s: int = 1800,
    next_run_at: datetime | None = None,
    consecutive_fetch_errors: int = 0,
    notify_on_gone: bool = False,
    created_at: datetime = _TS0,
    updated_at: datetime | None = None,
) -> SourceRow:
    return SourceRow.model_validate(
        {
            "source_id": source_id,
            "name": name,
            "seed_url": seed_url,
            "active_spec_version": active_spec_version,
            "graduation_state": graduation_state,
            "health_state": health_state,
            "baseline_established": graduation_state != "exploring",
            "consecutive_suspect_runs": 1 if health_state == "suspect" else 0,
            "schema_locked": graduation_state != "exploring",
            "probation_verified_runs": 2 if graduation_state == "scripted" else 0,
            "probation_required_runs": 2,
            "radar_id": radar_id,
            "schedule_enabled": schedule_enabled,
            "schedule_interval_s": schedule_interval_s,
            "next_run_at": next_run_at,
            "consecutive_fetch_errors": consecutive_fetch_errors,
            "notify_on_gone": notify_on_gone,
            "created_at": created_at,
            "updated_at": updated_at if updated_at is not None else created_at,
        }
    )


def _populate_0004_database(conn: sqlite3.Connection) -> dict[str, int]:
    """Seed linked rows across all 0004 domain tables before applying 0005."""
    conn.execute(
        """
        INSERT INTO sources (
            source_id, name, seed_url, active_spec_version, graduation_state, health_state,
            baseline_established, consecutive_suspect_runs, schema_locked,
            probation_verified_runs, probation_required_runs, last_healthy_bundle_id,
            last_run_at, last_healthy_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "src-1",
            "Scholarships",
            "https://example.org/scholarships",
            1,
            "scripted",
            "healthy",
            1,
            0,
            1,
            2,
            2,
            "bnd-1",
            _TS1_STR,
            _TS1_STR,
            _TS0_STR,
            _TS1_STR,
        ),
    )
    conn.execute(
        """
        INSERT INTO sources (
            source_id, name, seed_url, active_spec_version, graduation_state, health_state,
            baseline_established, consecutive_suspect_runs, schema_locked,
            probation_verified_runs, probation_required_runs, last_healthy_bundle_id,
            last_run_at, last_healthy_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "src-2",
            "Faculty News",
            "https://example.org/news",
            1,
            "probation",
            "suspect",
            0,
            1,
            1,
            1,
            2,
            None,
            _TS1_STR,
            None,
            _TS0_STR,
            _TS1_STR,
        ),
    )
    conn.execute(
        """
        INSERT INTO source_specs (source_id, version, spec_json, created_at)
        VALUES ('src-1', 1, '{"version": 1}', ?), ('src-2', 1, '{"version": 1}', ?)
        """,
        (_TS0_STR, _TS0_STR),
    )
    conn.execute(
        """
        INSERT INTO snapshots (bundle_id, source_id, fetched_at, bundle_json, pinned)
        VALUES ('bnd-1', 'src-1', ?, '{}', 1), ('bnd-2', 'src-2', ?, '{}', 0)
        """,
        (_TS1_STR, _TS1_STR),
    )
    conn.execute(
        """
        INSERT INTO records (source_id, record_key, data_json, status, first_seen, last_seen)
        VALUES
            ('src-1', 'SCH-1', '{"id":"SCH-1","title":"Grant A"}', 'active', ?, ?),
            ('src-2', 'NEWS-1', '{"id":"NEWS-1","title":"Notice 1"}', 'active', ?, ?)
        """,
        (_TS0_STR, _TS1_STR, _TS0_STR, _TS1_STR),
    )
    conn.execute(
        """
        INSERT INTO runs (
            run_id, source_id, spec_version, status, started_at, finished_at, duration_ms
        ) VALUES
            ('run-1', 'src-1', 1, 'ok', ?, ?, 100.0),
            ('run-2', 'src-2', 1, 'ok', ?, ?, 150.0)
        """,
        (_TS0_STR, _TS1_STR, _TS0_STR, _TS1_STR),
    )
    conn.execute(
        """
        INSERT INTO change_events (
            event_id, source_id, run_id, record_key, kind, changed_fields_json,
            before_json, after_json, quarantined, created_at
        ) VALUES
            ('evt-1', 'src-1', 'run-1', 'SCH-1', 'new', '[]', NULL, '{"id":"SCH-1"}', 0, ?),
            ('evt-2', 'src-2', 'run-2', 'NEWS-1', 'new', '[]', NULL, '{"id":"NEWS-1"}', 0, ?)
        """,
        (_TS1_STR, _TS1_STR),
    )
    conn.execute(
        """
        INSERT INTO explore_sessions (
            session_id, source_id, state, seed_url, snapshot_bundle_id, created_at, updated_at
        ) VALUES ('sess-1', 'src-2', 'approved', 'https://example.org/news', 'bnd-2', ?, ?)
        """,
        (_TS0_STR, _TS1_STR),
    )
    conn.execute(
        """
        INSERT INTO probation_verifications (
            verification_id, source_id, spec_version, run_id, bundle_id,
            record_set_fingerprint, outcome, overlap_score, grounded_canary_count, created_at
        ) VALUES ('pv-1', 'src-2', 1, 'run-2', 'bnd-2', 'fp-1', 'verified', 1.0, 5, ?)
        """,
        (_TS1_STR,),
    )
    conn.commit()
    return {
        "sources": 2,
        "source_specs": 2,
        "snapshots": 2,
        "records": 2,
        "runs": 2,
        "change_events": 2,
        "explore_sessions": 1,
        "probation_verifications": 1,
    }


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


def test_migration_0005_sql_uses_native_alter_without_foreign_keys_off() -> None:
    migration_path = DEFAULT_MIGRATIONS_DIR / "0005_radar_analyst_scheduler.sql"
    assert migration_path.is_file(), "0005_radar_analyst_scheduler.sql must exist"
    sql = migration_path.read_text(encoding="utf-8")
    assert "faren:foreign_keys_off" not in sql


def test_migration_0005_fresh_db_schema_indexes_and_constraints(tmp_path: Path) -> None:
    conn = open_connection(tmp_path / "fresh_0005.db")
    try:
        applied = run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)
        assert applied[:5] == [
            "0001_initial.sql",
            "0002_core_tables.sql",
            "0003_llm_budget.sql",
            "0004_graduation_explorer.sql",
            "0005_radar_analyst_scheduler.sql",
        ]
        assert get_schema_version(conn) in {
            "0005_radar_analyst_scheduler.sql",
            "0006_repair_attempts.sql",
            "0007_m5_xray_secrets_audit.sql",
            "0008_m6a_mcp_servers.sql",
            "0009_m6b_hitl_actions_skills.sql",
            "0010_m7_preferences_telegram.sql",
            "0011_record_position.sql",
            "0012_source_empty_since.sql",
            "0013_explore_sign_in.sql",
        }
        assert run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR) == []
        assert _read_fk_pragma(conn) == 1
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []

        tables = {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert {"radars", "radar_briefs", "alerts", "feedback"}.issubset(tables)

        source_cols = {
            str(row["name"]) for row in conn.execute("PRAGMA table_info(sources);").fetchall()
        }
        assert {
            "radar_id",
            "schedule_enabled",
            "schedule_interval_s",
            "next_run_at",
            "consecutive_fetch_errors",
            "notify_on_gone",
        }.issubset(source_cols)

        indexes = {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        expected_indexes = {
            "idx_radar_briefs_unique_run",
            "idx_sources_due_schedule",
            "idx_sources_radar_id",
            "idx_radar_briefs_radar_created",
            "idx_radar_briefs_source_created",
            "idx_radar_briefs_pending",
            "idx_alerts_unread_created",
            "idx_alerts_radar_created",
            "idx_feedback_source_updated",
        }
        assert expected_indexes.issubset(indexes)

        # Verify idx_radar_briefs_unique_run is UNIQUE.
        idx_list = conn.execute("PRAGMA index_list(radar_briefs);").fetchall()
        unique_flags = {str(r["name"]): int(r["unique"]) for r in idx_list}
        assert unique_flags["idx_radar_briefs_unique_run"] == 1

        # Seed valid parent radar + source for constraint checks.
        _insert_radar(conn, "rad-1")
        SourceRepository.insert(conn, _make_source("src-1", radar_id="rad-1"))
        conn.commit()

        # radars CHECK constraints.
        with pytest.raises(sqlite3.IntegrityError):
            _insert_radar(conn, "rad-blank", name="   ")
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            _insert_radar(conn, "rad-bad-status", status="archived")
        conn.rollback()

        # sources new column CHECK & FK constraints.
        for sql, params in (
            (
                "UPDATE sources SET schedule_enabled = 2 WHERE source_id = 'src-1'",
                (),
            ),
            (
                "UPDATE sources SET schedule_interval_s = 59 WHERE source_id = 'src-1'",
                (),
            ),
            (
                "UPDATE sources SET schedule_interval_s = 86401 WHERE source_id = 'src-1'",
                (),
            ),
            (
                "UPDATE sources SET consecutive_fetch_errors = -1 WHERE source_id = 'src-1'",
                (),
            ),
            (
                "UPDATE sources SET notify_on_gone = 2 WHERE source_id = 'src-1'",
                (),
            ),
            (
                "UPDATE sources SET radar_id = 'rad-missing' WHERE source_id = 'src-1'",
                (),
            ),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(sql, params)
            conn.rollback()

        # radar_briefs CHECK constraints (both radar_id and source_id NULL rejected; bad status).
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO radar_briefs (brief_id, radar_id, source_id, status, created_at)
                VALUES ('brf-neither', NULL, NULL, 'pending', ?)
                """,
                (_TS0_STR,),
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO radar_briefs (brief_id, radar_id, status, created_at)
                VALUES ('brf-bad-status', 'rad-1', 'errored', ?)
                """,
                (_TS0_STR,),
            )
        conn.rollback()

        # alerts CHECK constraints (neither radar nor source, blank title/body, invalid severity).
        for alert_sql, alert_params in (
            (
                """
                INSERT INTO alerts (
                    alert_id, radar_id, source_id, severity, title, body, created_at
                )
                VALUES ('al-neither', NULL, NULL, 'high', 'Title', 'Body', ?)
                """,
                (_TS0_STR,),
            ),
            (
                """
                INSERT INTO alerts (alert_id, radar_id, severity, title, body, created_at)
                VALUES ('al-sev', 'rad-1', 'critical', 'Title', 'Body', ?)
                """,
                (_TS0_STR,),
            ),
            (
                """
                INSERT INTO alerts (alert_id, radar_id, severity, title, body, created_at)
                VALUES ('al-title', 'rad-1', 'low', '   ', 'Body', ?)
                """,
                (_TS0_STR,),
            ),
            (
                """
                INSERT INTO alerts (alert_id, radar_id, severity, title, body, created_at)
                VALUES ('al-body', 'rad-1', 'low', 'Title', '  ', ?)
                """,
                (_TS0_STR,),
            ),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(alert_sql, alert_params)
            conn.rollback()

        # feedback CHECK & UNIQUE(source_id, record_key) constraints.
        conn.execute(
            """
            INSERT INTO feedback (
                feedback_id, source_id, record_key, vote, note, created_at, updated_at
            ) VALUES ('fb-1', 'src-1', 'REC-1', 'up', ?, ?, ?)
            """,
            ("x" * 280, _TS0_STR, _TS0_STR),
        )
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO feedback (
                    feedback_id, source_id, record_key, vote, created_at, updated_at
                ) VALUES ('fb-dup', 'src-1', 'REC-1', 'down', ?, ?)
                """,
                (_TS0_STR, _TS0_STR),
            )
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO feedback (
                    feedback_id, source_id, record_key, vote, created_at, updated_at
                ) VALUES ('fb-bad-vote', 'src-1', 'REC-2', 'maybe', ?, ?)
                """,
                (_TS0_STR, _TS0_STR),
            )
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO feedback (
                    feedback_id, source_id, record_key, vote, note, created_at, updated_at
                ) VALUES ('fb-long-note', 'src-1', 'REC-2', 'up', ?, ?, ?)
                """,
                ("x" * 281, _TS0_STR, _TS0_STR),
            )
        conn.rollback()
    finally:
        conn.close()


def test_migration_0005_upgrades_populated_0004_db_preserving_rows_and_defaults(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "upgrade_0004_to_0005.db"
    migs_0004 = _copy_migrations_up_to_0004(tmp_path / "migs_0004")

    conn = open_connection(db_path)
    try:
        assert run_migrations(conn, migrations_dir=migs_0004) == [
            "0001_initial.sql",
            "0002_core_tables.sql",
            "0003_llm_budget.sql",
            "0004_graduation_explorer.sql",
        ]
        expected_counts = _populate_0004_database(conn)
        tables = tuple(expected_counts.keys())
        assert _read_table_counts(conn, tables) == expected_counts

        migs_0005 = _copy_migrations_up_to_0005(tmp_path / "migs_0005")
        applied = run_migrations(conn, migrations_dir=migs_0005)
        assert applied == ["0005_radar_analyst_scheduler.sql"]
        assert get_schema_version(conn) == "0005_radar_analyst_scheduler.sql"
        assert _read_fk_pragma(conn) == 1
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
        # Native ALTER TABLE does not require a foreign_keys_off pre-migration backup.
        assert not (tmp_path / "upgrade_0004_to_0005.db.pre-0005.bak").exists()

        # Every existing row across all 8 tables is preserved verbatim.
        assert _read_table_counts(conn, tables) == expected_counts

        # Apply latest migration so SourceRepository (with 0006 columns) loads cleanly.
        run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)

        for sid in ("src-1", "src-2"):
            loaded = SourceRepository.get(conn, sid)
            assert loaded is not None
            assert loaded.radar_id is None
            assert loaded.schedule_enabled is False
            assert loaded.schedule_interval_s == 1800
            assert loaded.next_run_at is None
            assert loaded.consecutive_fetch_errors == 0
            assert loaded.notify_on_gone is False
    finally:
        conn.close()


def test_migration_0005_delete_radar_cascade_and_fk_integrity_c2_n5(tmp_path: Path) -> None:
    """C2 + n5: DELETE radar cascades radar-scoped briefs/alerts and preserves sources & records."""
    conn = open_connection(tmp_path / "cascade_0005.db")
    try:
        run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)
        assert _read_fk_pragma(conn) == 1

        _insert_radar(conn, "rad-1", name="Grants Radar")
        SourceRepository.insert(conn, _make_source("src-member", radar_id="rad-1"))
        SourceRepository.insert(conn, _make_source("src-standalone", radar_id=None))

        # Records on both sources.
        conn.execute(
            """
            INSERT INTO records (source_id, record_key, data_json, status, first_seen, last_seen)
            VALUES
                ('src-member', 'MEM-1', '{"id":"MEM-1"}', 'active', ?, ?),
                ('src-member', 'MEM-2', '{"id":"MEM-2"}', 'active', ?, ?),
                ('src-standalone', 'STD-1', '{"id":"STD-1"}', 'active', ?, ?)
            """,
            (_TS0_STR, _TS0_STR, _TS0_STR, _TS0_STR, _TS0_STR, _TS0_STR),
        )
        # Runs & change_events for both sources.
        conn.execute(
            """
            INSERT INTO runs (
                run_id, source_id, spec_version, status, started_at, finished_at, duration_ms
            ) VALUES
                ('run-member', 'src-member', 1, 'ok', ?, ?, 50.0),
                ('run-standalone', 'src-standalone', 1, 'ok', ?, ?, 50.0)
            """,
            (_TS0_STR, _TS1_STR, _TS0_STR, _TS1_STR),
        )
        conn.execute(
            """
            INSERT INTO change_events (
                event_id, source_id, run_id, record_key, kind, changed_fields_json,
                quarantined, created_at
            ) VALUES ('evt-member', 'src-member', 'run-member', 'MEM-1', 'new', '[]', 0, ?)
            """,
            (_TS1_STR,),
        )

        # (a) Radar batch brief & batch alert (source_id IS NULL, radar_id = 'rad-1').
        conn.execute(
            """
            INSERT INTO radar_briefs (
                brief_id, radar_id, source_id, run_id, headline, summary, status, created_at
            ) VALUES ('brf-batch', 'rad-1', NULL, NULL, 'Batch', 'Combined summary', 'ok', ?)
            """,
            (_TS1_STR,),
        )
        conn.execute(
            """
            INSERT INTO alerts (
                alert_id, brief_id, radar_id, source_id, run_id, severity, title, body, created_at
            ) VALUES (
                'al-batch', 'brf-batch', 'rad-1', NULL, NULL, 'high', 'Batch Alert', 'Details', ?
            )
            """,
            (_TS1_STR,),
        )

        # (b) Member-source brief & alert carrying radar_id = 'rad-1'.
        conn.execute(
            """
            INSERT INTO radar_briefs (
                brief_id, radar_id, source_id, run_id, headline, summary, status, created_at
            ) VALUES (
                'brf-member', 'rad-1', 'src-member', 'run-member', 'Member', 'Member summary',
                'ok', ?
            )
            """,
            (_TS1_STR,),
        )
        conn.execute(
            """
            INSERT INTO alerts (
                alert_id, brief_id, radar_id, source_id, run_id, severity, title, body, created_at
            ) VALUES (
                'al-member', 'brf-member', 'rad-1', 'src-member', 'run-member',
                'medium', 'Member Alert', 'Member details', ?
            )
            """,
            (_TS1_STR,),
        )

        # (c) Standalone brief & alert (radar_id IS NULL) for another source.
        conn.execute(
            """
            INSERT INTO radar_briefs (
                brief_id, radar_id, source_id, run_id, headline, summary, status, created_at
            ) VALUES (
                'brf-standalone', NULL, 'src-standalone', 'run-standalone',
                'Standalone', 'Standalone summary', 'ok', ?
            )
            """,
            (_TS1_STR,),
        )
        conn.execute(
            """
            INSERT INTO alerts (
                alert_id, brief_id, radar_id, source_id, run_id, severity, title, body, created_at
            ) VALUES (
                'al-standalone', 'brf-standalone', NULL, 'src-standalone', 'run-standalone',
                'low', 'Standalone Alert', 'Standalone details', ?
            )
            """,
            (_TS1_STR,),
        )

        # Feedback referencing member brief & change event (brief_id must SET NULL on cascade).
        conn.execute(
            """
            INSERT INTO feedback (
                feedback_id, source_id, record_key, event_id, brief_id, vote, created_at, updated_at
            ) VALUES (
                'fb-member', 'src-member', 'MEM-1', 'evt-member', 'brf-member', 'up', ?, ?
            )
            """,
            (_TS1_STR, _TS1_STR),
        )
        conn.commit()

        # Execute DELETE FROM radars WHERE radar_id = 'rad-1' with PRAGMA foreign_keys = ON.
        conn.execute("DELETE FROM radars WHERE radar_id = 'rad-1'")
        conn.commit()

        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []

        # Batch AND member-source briefs/alerts carrying rad-1 are cascaded away.
        remaining_briefs = {
            str(r["brief_id"]) for r in conn.execute("SELECT brief_id FROM radar_briefs").fetchall()
        }
        assert remaining_briefs == {"brf-standalone"}

        remaining_alerts = {
            str(r["alert_id"]) for r in conn.execute("SELECT alert_id FROM alerts").fetchall()
        }
        assert remaining_alerts == {"al-standalone"}

        # Member source is preserved with radar_id = NULL, and ALL its records remain intact.
        member_after = SourceRepository.get(conn, "src-member")
        assert member_after is not None
        assert member_after.radar_id is None
        member_record_keys = {
            str(r["record_key"])
            for r in conn.execute(
                "SELECT record_key FROM records WHERE source_id = 'src-member'"
            ).fetchall()
        }
        assert member_record_keys == {"MEM-1", "MEM-2"}

        # Feedback survives with brief_id = NULL (ON DELETE SET NULL).
        fb_row = conn.execute(
            "SELECT brief_id, event_id FROM feedback WHERE feedback_id = 'fb-member'"
        ).fetchone()
        assert fb_row is not None
        assert fb_row["brief_id"] is None
        assert fb_row["event_id"] == "evt-member"

        # Deleting change_events sets feedback.event_id = NULL (ON DELETE SET NULL).
        conn.execute("DELETE FROM change_events WHERE event_id = 'evt-member'")
        conn.commit()
        fb_after_evt_delete = conn.execute(
            "SELECT brief_id, event_id FROM feedback WHERE feedback_id = 'fb-member'"
        ).fetchone()
        assert fb_after_evt_delete is not None
        assert fb_after_evt_delete["brief_id"] is None
        assert fb_after_evt_delete["event_id"] is None

        # Deleting run-standalone sets run_id = NULL on standalone brief & alert without deleting.
        conn.execute("DELETE FROM runs WHERE run_id = 'run-standalone'")
        conn.commit()
        brf_s = conn.execute(
            "SELECT run_id FROM radar_briefs WHERE brief_id = 'brf-standalone'"
        ).fetchone()
        al_s = conn.execute("SELECT run_id FROM alerts WHERE alert_id = 'al-standalone'").fetchone()
        assert brf_s is not None and brf_s["run_id"] is None
        assert al_s is not None and al_s["run_id"] is None

        # Deleting sources cascades their briefs, alerts, and feedback cleanly.
        conn.execute("DELETE FROM sources WHERE source_id IN ('src-member', 'src-standalone')")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM radar_briefs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn.close()


def test_migration_0005_unique_run_id_partial_index(tmp_path: Path) -> None:
    conn = open_connection(tmp_path / "unique_run.db")
    try:
        run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)
        _insert_radar(conn, "rad-1")
        SourceRepository.insert(conn, _make_source("src-1", radar_id="rad-1"))
        conn.execute(
            """
            INSERT INTO runs (
                run_id, source_id, spec_version, status, started_at, finished_at, duration_ms
            ) VALUES ('run-1', 'src-1', 1, 'ok', ?, ?, 25.0)
            """,
            (_TS0_STR, _TS1_STR),
        )

        # First brief bound to run-1 succeeds.
        conn.execute(
            """
            INSERT INTO radar_briefs (
                brief_id, radar_id, source_id, run_id, status, created_at
            ) VALUES ('brf-1', 'rad-1', 'src-1', 'run-1', 'pending', ?)
            """,
            (_TS1_STR,),
        )
        conn.commit()

        # Duplicate non-NULL run_id is rejected by idx_radar_briefs_unique_run.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO radar_briefs (
                    brief_id, radar_id, source_id, run_id, status, created_at
                ) VALUES ('brf-dup-run', 'rad-1', 'src-1', 'run-1', 'pending', ?)
                """,
                (_TS1_STR,),
            )
        conn.rollback()

        # Multiple rows with run_id IS NULL are permitted cleanly.
        conn.execute(
            """
            INSERT INTO radar_briefs (
                brief_id, radar_id, source_id, run_id, status, created_at
            ) VALUES
                ('brf-null-1', 'rad-1', NULL, NULL, 'ok', ?),
                ('brf-null-2', 'rad-1', NULL, NULL, 'ok', ?)
            """,
            (_TS1_STR, _TS2_STR),
        )
        conn.commit()
        null_count = conn.execute(
            "SELECT COUNT(*) FROM radar_briefs WHERE run_id IS NULL"
        ).fetchone()[0]
        assert null_count == 2
    finally:
        conn.close()


async def test_source_row_m3_validation_and_persistence_roundtrip(tmp_path: Path) -> None:
    # Backwards-compatible defaults when omitting M3 fields.
    default_src = SourceRow(
        source_id="src-default",
        name="Defaults",
        seed_url="https://example.org/default",
        created_at=_TS0,
        updated_at=_TS0,
    )
    assert default_src.radar_id is None
    assert default_src.schedule_enabled is False
    assert default_src.schedule_interval_s == 1800
    assert default_src.next_run_at is None
    assert default_src.consecutive_fetch_errors == 0
    assert default_src.notify_on_gone is False

    # Validation guards on new SourceRow fields.
    with pytest.raises(ValidationError):
        _make_source("bad-interval-low", schedule_interval_s=59)
    with pytest.raises(ValidationError):
        _make_source("bad-interval-high", schedule_interval_s=86401)
    with pytest.raises(ValidationError):
        SourceRow.model_validate({**default_src.model_dump(), "schedule_interval_s": True})
    with pytest.raises(ValidationError):
        _make_source("bad-errors-neg", consecutive_fetch_errors=-1)
    with pytest.raises(ValidationError):
        SourceRow.model_validate({**default_src.model_dump(), "consecutive_fetch_errors": False})
    with pytest.raises(ValidationError):
        _make_source("bad-radar-blank", radar_id="   ")
    with pytest.raises(ValidationError):
        _make_source("bad-naive-next", next_run_at=datetime(2026, 12, 11, 12, 0, 0))

    db = Database(tmp_path / "source_roundtrip.db")
    await db.initialize()
    try:
        tz_plus3 = timezone(timedelta(hours=3))
        next_with_tz = datetime(2026, 12, 11, 14, 0, 0, tzinfo=tz_plus3)  # 11:00:00Z

        def _roundtrip(conn: sqlite3.Connection) -> None:
            _insert_radar(conn, "rad-1")
            src = _make_source(
                "src-full",
                radar_id="rad-1",
                schedule_enabled=True,
                schedule_interval_s=300,
                next_run_at=next_with_tz,
                consecutive_fetch_errors=2,
                notify_on_gone=True,
                created_at=_TS0,
                updated_at=_TS1,
            )
            assert src.next_run_at == datetime(2026, 12, 11, 11, 0, 0, tzinfo=UTC)

            SourceRepository.insert(conn, src)
            loaded = SourceRepository.get(conn, "src-full")
            assert loaded == src
            assert SourceRepository.list_all(conn) == [src]
            assert SourceRepository.list_by_radar(conn, "rad-1") == [src]

            updated = src.model_copy(
                update={
                    "radar_id": None,
                    "schedule_enabled": False,
                    "schedule_interval_s": 3600,
                    "next_run_at": None,
                    "consecutive_fetch_errors": 0,
                    "notify_on_gone": False,
                    "updated_at": _TS2,
                }
            )
            SourceRepository.update(conn, updated)
            reloaded = SourceRepository.get(conn, "src-full")
            assert reloaded == updated
            assert SourceRepository.list_by_radar(conn, "rad-1") == []

        await db.run(_roundtrip)
    finally:
        await db.close()


async def test_list_due_for_schedule_filters_and_orders_deterministically(tmp_path: Path) -> None:
    db = Database(tmp_path / "due_schedule.db")
    await db.initialize()
    try:
        now = _TS1

        def _exercise(conn: sqlite3.Connection) -> None:
            _insert_radar(conn, "rad-active", name="Active Radar", status="active")
            _insert_radar(conn, "rad-paused", name="Paused Radar", status="paused")

            # Eligible sources:
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-null-next",
                    graduation_state="scripted",
                    health_state="healthy",
                    schedule_enabled=True,
                    next_run_at=None,
                    radar_id=None,
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-probation-active-radar",
                    graduation_state="probation",
                    health_state="healthy",
                    schedule_enabled=True,
                    next_run_at=now - timedelta(minutes=5),
                    radar_id="rad-active",
                ),
            )
            # Same next_run_at tie broken deterministically by source_id ASC.
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-tie-b",
                    graduation_state="scripted",
                    health_state="healthy",
                    schedule_enabled=True,
                    next_run_at=now - timedelta(minutes=1),
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-tie-a",
                    graduation_state="scripted",
                    health_state="healthy",
                    schedule_enabled=True,
                    next_run_at=now - timedelta(minutes=1),
                ),
            )
            # Exact boundary next_run_at == now AND health_state == 'suspect' MUST be included.
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-suspect-exact",
                    graduation_state="scripted",
                    health_state="suspect",
                    schedule_enabled=True,
                    next_run_at=now,
                    radar_id=None,
                ),
            )

            # Excluded sources:
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-disabled",
                    graduation_state="scripted",
                    health_state="healthy",
                    schedule_enabled=False,
                    next_run_at=now - timedelta(minutes=10),
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-future",
                    graduation_state="scripted",
                    health_state="healthy",
                    schedule_enabled=True,
                    next_run_at=now + timedelta(seconds=1),
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-exploring",
                    graduation_state="exploring",
                    active_spec_version=None,
                    health_state="healthy",
                    schedule_enabled=True,
                    next_run_at=now - timedelta(minutes=10),
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-needs-attention",
                    graduation_state="scripted",
                    health_state="needs_attention",
                    schedule_enabled=True,
                    next_run_at=now - timedelta(minutes=10),
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-paused-radar",
                    graduation_state="scripted",
                    health_state="healthy",
                    schedule_enabled=True,
                    next_run_at=now - timedelta(minutes=10),
                    radar_id="rad-paused",
                ),
            )

            due = SourceRepository.list_due_for_schedule(conn, now=now)
            assert [s.source_id for s in due] == [
                "src-null-next",
                "src-needs-attention",
                "src-probation-active-radar",
                "src-tie-a",
                "src-tie-b",
                "src-suspect-exact",
            ]

            # Timezone-aware non-UTC `now` resolves identically to UTC.
            now_plus3 = now.astimezone(timezone(timedelta(hours=3)))
            due_tz = SourceRepository.list_due_for_schedule(conn, now=now_plus3, limit=3)
            assert [s.source_id for s in due_tz] == [
                "src-null-next",
                "src-needs-attention",
                "src-probation-active-radar",
            ]

            # Invalid now / limit rejected cleanly.
            with pytest.raises(ValueError, match="timezone-aware"):
                SourceRepository.list_due_for_schedule(conn, now=datetime(2026, 12, 11, 10, 15, 0))
            for bad_limit in (0, -2, True):
                with pytest.raises(ValueError, match="limit"):
                    SourceRepository.list_due_for_schedule(conn, now=now, limit=bad_limit)

        await db.run(_exercise)
    finally:
        await db.close()


async def test_update_schedule_claim_set_members_and_outcome(tmp_path: Path) -> None:
    db = Database(tmp_path / "schedule_ops.db")
    await db.initialize()
    try:

        def _exercise(conn: sqlite3.Connection) -> None:
            _insert_radar(conn, "rad-1", name="Radar One")
            _insert_radar(conn, "rad-2", name="Radar Two")
            SourceRepository.insert(conn, _make_source("src-1", created_at=_TS0))
            SourceRepository.insert(conn, _make_source("src-2", created_at=_TS0))
            SourceRepository.insert(conn, _make_source("src-3", created_at=_TS0))

            # update_schedule returns None for unknown source_id.
            assert (
                SourceRepository.update_schedule(
                    conn, "src-missing", schedule_enabled=True, now=_TS1
                )
                is None
            )

            # n1: toggling schedule_enabled False -> True initializes next_run_at = now + interval.
            enabled = SourceRepository.update_schedule(
                conn,
                "src-1",
                schedule_enabled=True,
                schedule_interval_s=300,
                notify_on_gone=True,
                radar_id="rad-1",
                now=_TS1,
            )
            assert enabled is not None
            assert enabled.schedule_enabled is True
            assert enabled.schedule_interval_s == 300
            assert enabled.notify_on_gone is True
            assert enabled.radar_id == "rad-1"
            assert enabled.next_run_at == _TS1 + timedelta(seconds=300)
            assert enabled.updated_at == _TS1

            # Omitting radar_id and next_run_at (_UNSET) preserves both when editing other fields
            # or passing the same schedule_interval_s while already enabled.
            tweaked = SourceRepository.update_schedule(
                conn,
                "src-1",
                schedule_interval_s=300,
                notify_on_gone=False,
                now=_TS1 + timedelta(seconds=10),
            )
            assert tweaked is not None
            assert tweaked.radar_id == "rad-1"
            assert tweaked.next_run_at == _TS1 + timedelta(seconds=300)
            assert tweaked.notify_on_gone is False

            # Changing schedule_interval_s while already enabled recomputes next_run_at = now + new.
            resized_at = _TS1 + timedelta(seconds=15)
            resized = SourceRepository.update_schedule(
                conn,
                "src-1",
                schedule_interval_s=900,
                now=resized_at,
            )
            assert resized is not None
            assert resized.schedule_interval_s == 900
            assert resized.next_run_at == resized_at + timedelta(seconds=900)
            assert resized.radar_id == "rad-1"

            # Explicit radar_id=None detaches radar; explicit next_run_at=None clears next_run_at.
            cleared = SourceRepository.update_schedule(
                conn,
                "src-1",
                radar_id=None,
                next_run_at=None,
                now=_TS1 + timedelta(seconds=20),
            )
            assert cleared is not None
            assert cleared.radar_id is None
            assert cleared.next_run_at is None
            assert cleared.schedule_enabled is True

            # Claiming scheduled run advances next_run_at atomically (C1.1) so it is no longer due.
            claim_at = _TS1 + timedelta(seconds=30)
            claimed_next = claim_at + timedelta(seconds=300)
            assert SourceRepository.claim_scheduled_run(
                conn, "src-1", next_run_at=claimed_next, updated_at=claim_at
            )
            assert (
                SourceRepository.claim_scheduled_run(
                    conn, "src-missing", next_run_at=claimed_next, updated_at=claim_at
                )
                is False
            )
            after_claim = SourceRepository.get(conn, "src-1")
            assert after_claim is not None
            assert after_claim.next_run_at == claimed_next
            assert after_claim.updated_at == claim_at
            assert SourceRepository.list_due_for_schedule(conn, now=claim_at) == []

            # Toggling schedule_enabled True -> False clears next_run_at = None.
            disabled = SourceRepository.update_schedule(
                conn, "src-1", schedule_enabled=False, now=_TS2
            )
            assert disabled is not None
            assert disabled.schedule_enabled is False
            assert disabled.next_run_at is None

            # Explicit next_run_at on False -> True overrides default now + interval.
            explicit_next = _TS2 + timedelta(seconds=42)
            re_enabled = SourceRepository.update_schedule(
                conn,
                "src-1",
                schedule_enabled=True,
                next_run_at=explicit_next,
                now=_TS2,
            )
            assert re_enabled is not None
            assert re_enabled.next_run_at == explicit_next

            # update_run_schedule_outcome persists fetch error count & recomputed next_run_at.
            backoff_next = _TS2 + timedelta(seconds=600)
            SourceRepository.update_run_schedule_outcome(
                conn,
                "src-1",
                consecutive_fetch_errors=1,
                next_run_at=backoff_next,
                updated_at=_TS2,
            )
            after_outcome = SourceRepository.get(conn, "src-1")
            assert after_outcome is not None
            assert after_outcome.consecutive_fetch_errors == 1
            assert after_outcome.next_run_at == backoff_next

            with pytest.raises(LookupError):
                SourceRepository.update_run_schedule_outcome(
                    conn,
                    "src-missing",
                    consecutive_fetch_errors=0,
                    next_run_at=None,
                    updated_at=_TS2,
                )
            with pytest.raises(ValueError):
                SourceRepository.update_run_schedule_outcome(
                    conn,
                    "src-1",
                    consecutive_fetch_errors=-1,
                    next_run_at=None,
                    updated_at=_TS2,
                )
            with pytest.raises(ValueError):
                SourceRepository.update_run_schedule_outcome(
                    conn,
                    "src-1",
                    consecutive_fetch_errors=True,
                    next_run_at=None,
                    updated_at=_TS2,
                )

            # set_radar_members attaches, detaches, deduplicates, and rejects missing source_ids.
            SourceRepository.set_radar_members(conn, "rad-1", ["src-1", "src-2", "src-1"], now=_TS2)
            assert [s.source_id for s in SourceRepository.list_by_radar(conn, "rad-1")] == [
                "src-1",
                "src-2",
            ]

            # Missing source_id raises KeyError without mutating existing membership.
            with pytest.raises(KeyError):
                SourceRepository.set_radar_members(conn, "rad-1", ["src-3", "src-nope"], now=_TS2)
            assert [s.source_id for s in SourceRepository.list_by_radar(conn, "rad-1")] == [
                "src-1",
                "src-2",
            ]

            # Replacing members detaches src-1 and attaches src-3 cleanly.
            SourceRepository.set_radar_members(conn, "rad-1", ["src-2", "src-3"], now=_TS2)
            assert [s.source_id for s in SourceRepository.list_by_radar(conn, "rad-1")] == [
                "src-2",
                "src-3",
            ]
            src1_detached = SourceRepository.get(conn, "src-1")
            assert src1_detached is not None and src1_detached.radar_id is None

            # Moving src-3 to rad-2 updates membership cleanly; empty list detaches all.
            SourceRepository.set_radar_members(conn, "rad-2", ["src-3"], now=_TS2)
            assert [s.source_id for s in SourceRepository.list_by_radar(conn, "rad-1")] == ["src-2"]
            assert [s.source_id for s in SourceRepository.list_by_radar(conn, "rad-2")] == ["src-3"]

            SourceRepository.set_radar_members(conn, "rad-2", [], now=_TS2)
            assert SourceRepository.list_by_radar(conn, "rad-2") == []

            # Nonexistent radar_id raises LookupError upfront for both empty & non-empty lists.
            with pytest.raises(LookupError, match="Radar not found"):
                SourceRepository.set_radar_members(conn, "rad-missing", [], now=_TS2)
            with pytest.raises(LookupError, match="Radar not found"):
                SourceRepository.set_radar_members(conn, "rad-missing", ["src-1"], now=_TS2)
            src1_untouched = SourceRepository.get(conn, "src-1")
            assert src1_untouched is not None and src1_untouched.radar_id is None

        await db.run(_exercise)
    finally:
        await db.close()


async def test_claim_scheduled_run_race_guards_and_validation_edge_cases(tmp_path: Path) -> None:
    """Verify claim race guards, negative update_schedule inputs, UTC offsets, and >500 chunking."""
    db = Database(tmp_path / "edge_cases.db")
    await db.initialize()
    try:
        tz_plus3 = timezone(timedelta(hours=3))
        tz_minus5 = timezone(timedelta(hours=-5))
        naive_dt = datetime(2026, 12, 11, 12, 0, 0)

        def _exercise(conn: sqlite3.Connection) -> None:
            _insert_radar(conn, "rad-active", name="Active", status="active")
            _insert_radar(conn, "rad-paused", name="Paused", status="paused")

            # Sources covering every race-guard rejection condition plus valid probation/suspect.
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-disabled",
                    graduation_state="scripted",
                    health_state="healthy",
                    schedule_enabled=False,
                    next_run_at=_TS0,
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-exploring",
                    graduation_state="exploring",
                    active_spec_version=None,
                    health_state="healthy",
                    schedule_enabled=True,
                    next_run_at=_TS0,
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-needs-attention",
                    graduation_state="scripted",
                    health_state="needs_attention",
                    schedule_enabled=True,
                    next_run_at=_TS0,
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-paused-radar",
                    graduation_state="scripted",
                    health_state="healthy",
                    schedule_enabled=True,
                    next_run_at=_TS0,
                    radar_id="rad-paused",
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src-probation-ok",
                    graduation_state="probation",
                    health_state="suspect",
                    schedule_enabled=True,
                    next_run_at=_TS0,
                    radar_id="rad-active",
                ),
            )

            # claim_scheduled_run returns False without mutating next_run_at for unschedulable rows.
            for blocked_id in (
                "src-disabled",
                "src-exploring",
                "src-paused-radar",
            ):
                assert (
                    SourceRepository.claim_scheduled_run(
                        conn,
                        blocked_id,
                        next_run_at=_TS2,
                        updated_at=_TS1,
                    )
                    is False
                )
                reloaded = SourceRepository.get(conn, blocked_id)
                assert reloaded is not None
                assert reloaded.next_run_at == _TS0
                assert reloaded.updated_at == _TS0

            # Valid probation + suspect on active Radar claims cleanly and normalizes offset to UTC.
            next_plus3 = _TS2.astimezone(tz_plus3)
            upd_plus3 = _TS1.astimezone(tz_plus3)
            assert (
                SourceRepository.claim_scheduled_run(
                    conn,
                    "src-probation-ok",
                    next_run_at=next_plus3,
                    updated_at=upd_plus3,
                )
                is True
            )
            claimed = SourceRepository.get(conn, "src-probation-ok")
            assert claimed is not None
            assert claimed.next_run_at == _TS2
            assert claimed.updated_at == _TS1

            # Naive datetime rejection on claim_scheduled_run.
            with pytest.raises(ValueError, match="timezone-aware"):
                SourceRepository.claim_scheduled_run(
                    conn, "src-probation-ok", next_run_at=naive_dt, updated_at=_TS1
                )
            with pytest.raises(ValueError, match="timezone-aware"):
                SourceRepository.claim_scheduled_run(
                    conn, "src-probation-ok", next_run_at=_TS2, updated_at=naive_dt
                )

            # Naive datetime rejection & offset-to-UTC normalization on update_run_schedule_outcome.
            with pytest.raises(ValueError, match="timezone-aware"):
                SourceRepository.update_run_schedule_outcome(
                    conn,
                    "src-probation-ok",
                    consecutive_fetch_errors=1,
                    next_run_at=naive_dt,
                    updated_at=_TS1,
                )
            with pytest.raises(ValueError, match="timezone-aware"):
                SourceRepository.update_run_schedule_outcome(
                    conn,
                    "src-probation-ok",
                    consecutive_fetch_errors=1,
                    next_run_at=_TS2,
                    updated_at=naive_dt,
                )
            outcome_next_utc = _TS2 + timedelta(minutes=10)
            outcome_upd_utc = _TS2 + timedelta(seconds=5)
            SourceRepository.update_run_schedule_outcome(
                conn,
                "src-probation-ok",
                consecutive_fetch_errors=2,
                next_run_at=outcome_next_utc.astimezone(tz_minus5),
                updated_at=outcome_upd_utc.astimezone(tz_minus5),
            )
            after_outcome = SourceRepository.get(conn, "src-probation-ok")
            assert after_outcome is not None
            assert after_outcome.consecutive_fetch_errors == 2
            assert after_outcome.next_run_at == outcome_next_utc
            assert after_outcome.updated_at == outcome_upd_utc

            # Negative input validation on update_schedule.
            for bad_interval in (True, 59, 86401):
                with pytest.raises(ValueError):
                    SourceRepository.update_schedule(
                        conn,
                        "src-probation-ok",
                        schedule_interval_s=bad_interval,
                        now=_TS2,
                    )
            with pytest.raises(ValueError, match="radar_id"):
                SourceRepository.update_schedule(conn, "src-probation-ok", radar_id="   ", now=_TS2)
            with pytest.raises(ValueError, match="timezone-aware"):
                SourceRepository.update_schedule(
                    conn, "src-probation-ok", schedule_enabled=True, now=naive_dt
                )
            with pytest.raises(ValueError, match="timezone-aware"):
                SourceRepository.update_schedule(
                    conn,
                    "src-probation-ok",
                    schedule_enabled=True,
                    next_run_at=naive_dt,
                    now=_TS2,
                )

            # Chunking (>500 items exercising _DELETE_CHUNK_SIZE on validate, attach, and detach).
            bulk_ids = [f"src-bulk-{i:04d}" for i in range(520)]
            for sid in bulk_ids:
                SourceRepository.insert(conn, _make_source(sid, created_at=_TS0))
            SourceRepository.set_radar_members(conn, "rad-active", bulk_ids, now=_TS2)
            assert len(SourceRepository.list_by_radar(conn, "rad-active")) == 520

            # Replace with 5 members -> detaches 515 (>500) in chunks.
            kept = bulk_ids[:5]
            SourceRepository.set_radar_members(conn, "rad-active", kept, now=_TS2)
            assert [s.source_id for s in SourceRepository.list_by_radar(conn, "rad-active")] == kept
            detached_sample = SourceRepository.get(conn, bulk_ids[-1])
            assert detached_sample is not None and detached_sample.radar_id is None

        await db.run(_exercise)
    finally:
        await db.close()
