"""Tests for async SQLite WAL database and idempotent SQL migration runner."""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import threading
from datetime import UTC
from pathlib import Path

import pytest

from faren.storage.db import (
    DEFAULT_MIGRATIONS_DIR,
    Database,
    get_journal_mode,
    get_schema_version,
    open_connection,
    resolve_default_db_path,
    run_migrations,
)
from faren.time import parse_sqlite_utc


def test_resolve_default_db_path_is_independent_of_cwd_and_respects_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dir_a = tmp_path / "cwd_a"
    dir_b = tmp_path / "cwd_b"
    dir_a.mkdir()
    dir_b.mkdir()

    monkeypatch.delenv("FAREN_DB_PATH", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    monkeypatch.chdir(dir_a)
    path_from_a = resolve_default_db_path()
    monkeypatch.chdir(dir_b)
    path_from_b = resolve_default_db_path()

    expected_default = Path.home() / ".local" / "share" / "faren" / "faren.db"
    assert path_from_a == expected_default
    assert path_from_b == expected_default
    assert path_from_a.is_absolute()

    # Empty or relative XDG_DATA_HOME must not re-introduce cwd dependence.
    monkeypatch.setenv("XDG_DATA_HOME", "")
    assert resolve_default_db_path() == expected_default
    monkeypatch.setenv("XDG_DATA_HOME", "relative/xdg")
    assert resolve_default_db_path() == expected_default

    # Absolute XDG_DATA_HOME is respected regardless of cwd.
    xdg_dir = tmp_path / "xdg_data"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_dir))
    monkeypatch.chdir(dir_a)
    assert resolve_default_db_path() == xdg_dir / "faren" / "faren.db"

    # FAREN_DB_PATH overrides XDG_DATA_HOME and expands ~.
    override_path = tmp_path / "custom" / "override.db"
    monkeypatch.setenv("FAREN_DB_PATH", str(override_path))
    assert resolve_default_db_path() == override_path

    monkeypatch.setenv("FAREN_DB_PATH", "~/faren-custom/test.db")
    assert resolve_default_db_path() == Path.home() / "faren-custom" / "test.db"


async def test_database_enables_wal_foreign_keys_and_runs_on_single_writer_thread(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "nested" / "dir" / "faren.db"
    db = Database(db_path)

    with pytest.raises(RuntimeError, match="not initialized"):
        await db.run(lambda conn: get_journal_mode(conn))

    applied = await db.initialize()
    try:
        assert applied == [
            "0001_initial.sql",
            "0002_core_tables.sql",
            "0003_llm_budget.sql",
            "0004_graduation_explorer.sql",
            "0005_radar_analyst_scheduler.sql",
            "0006_repair_attempts.sql",
            "0007_m5_xray_secrets_audit.sql",
            "0008_m6a_mcp_servers.sql",
            "0009_m6b_hitl_actions_skills.sql",
            "0010_m7_preferences_telegram.sql",
            "0011_record_position.sql",
            "0012_source_empty_since.sql",
            "0013_explore_sign_in.sql",
        ]
        assert db_path.exists()
        assert await db.journal_mode() == "wal"
        assert await db.schema_version() == "0013_explore_sign_in.sql"

        def read_pragmas(conn: sqlite3.Connection) -> tuple[int, int]:
            fk_row = conn.execute("PRAGMA foreign_keys;").fetchone()
            timeout_row = conn.execute("PRAGMA busy_timeout;").fetchone()
            assert fk_row is not None
            assert timeout_row is not None
            return int(fk_row[0]), int(timeout_row[0])

        foreign_keys, busy_timeout = await db.run(read_pragmas)
        assert foreign_keys == 1
        assert busy_timeout == 5000

        main_thread_id = threading.get_ident()

        async def run_write(idx: int) -> tuple[int, str, str]:
            def _op(conn: sqlite3.Connection) -> tuple[int, str, str]:
                key = f"concurrent_key_{idx}"
                conn.execute(
                    """
                    INSERT INTO app_metadata (key, value, updated_at)
                    VALUES (?, ?, datetime('now'))
                    """,
                    (key, str(idx)),
                )
                return (
                    threading.get_ident(),
                    threading.current_thread().name,
                    key,
                )

            return await db.run(_op)

        results = await asyncio.gather(*(run_write(i) for i in range(16)))
        thread_ids = {tid for tid, _, _ in results}
        thread_names = {name for _, name, _ in results}

        assert len(thread_ids) == 1
        assert next(iter(thread_ids)) != main_thread_id
        assert len(thread_names) == 1
        assert next(iter(thread_names)).startswith("faren-sqlite")

        def count_concurrent_rows(conn: sqlite3.Connection) -> int:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM app_metadata WHERE key LIKE 'concurrent_key_%'"
            ).fetchone()
            assert row is not None
            return int(row["cnt"])

        assert await db.run(count_concurrent_rows) == 16

        # A failing callback rolls back cleanly and leaves the connection usable.
        def failing_write(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO app_metadata (key, value, updated_at)
                VALUES ('should_rollback', '1', datetime('now'))
                """
            )
            raise ValueError("simulated failure")

        with pytest.raises(ValueError, match="simulated failure"):
            await db.run(failing_write)

        def check_rolled_back(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                "SELECT 1 FROM app_metadata WHERE key = 'should_rollback'"
            ).fetchone()
            return row is None

        assert await db.run(check_rolled_back) is True

        # Subsequent writes continue working normally after a rolled-back callback.
        def write_after_rollback(conn: sqlite3.Connection) -> str:
            conn.execute(
                """
                INSERT INTO app_metadata (key, value, updated_at)
                VALUES ('after_rollback', 'ok', datetime('now'))
                """
            )
            row = conn.execute(
                "SELECT value FROM app_metadata WHERE key = 'after_rollback'"
            ).fetchone()
            assert row is not None
            return str(row["value"])

        assert await db.run(write_after_rollback) == "ok"
    finally:
        await db.close()

    # Closing twice is idempotent; running after close raises RuntimeError.
    await db.close()
    with pytest.raises(RuntimeError, match="closed"):
        await db.journal_mode()


async def test_migrations_apply_in_order_and_are_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "migrations.db"
    db = Database(db_path)

    try:
        first_applied = await db.initialize()
        assert first_applied == [
            "0001_initial.sql",
            "0002_core_tables.sql",
            "0003_llm_budget.sql",
            "0004_graduation_explorer.sql",
            "0005_radar_analyst_scheduler.sql",
            "0006_repair_attempts.sql",
            "0007_m5_xray_secrets_audit.sql",
            "0008_m6a_mcp_servers.sql",
            "0009_m6b_hitl_actions_skills.sql",
            "0010_m7_preferences_telegram.sql",
            "0011_record_position.sql",
            "0012_source_empty_since.sql",
            "0013_explore_sign_in.sql",
        ]
        assert await db.schema_version() == "0013_explore_sign_in.sql"

        def inspect_initial_state(
            conn: sqlite3.Connection,
        ) -> tuple[set[str], dict[str, str], list[tuple[str, str]]]:
            table_rows = conn.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                """
            ).fetchall()
            tables = {str(row["name"]) for row in table_rows}

            meta_rows = conn.execute("SELECT key, value FROM app_metadata").fetchall()
            metadata = {str(row["key"]): str(row["value"]) for row in meta_rows}

            mig_rows = conn.execute(
                "SELECT version, applied_at FROM schema_migrations ORDER BY version"
            ).fetchall()
            migrations = [(str(row["version"]), str(row["applied_at"])) for row in mig_rows]
            return tables, metadata, migrations

        tables, metadata, migrations = await db.run(inspect_initial_state)

        # M0..M6a core, LLM, graduation/explorer, radar/analyst, self-healing, xray/secrets, MCP.
        assert tables == {
            "app_metadata",
            "schema_migrations",
            "radars",
            "sources",
            "source_specs",
            "snapshots",
            "records",
            "change_events",
            "runs",
            "llm_budget_ledger",
            "model_configs",
            "explore_sessions",
            "probation_verifications",
            "radar_briefs",
            "alerts",
            "feedback",
            "repair_attempts",
            "health_canary_checks",
            "secrets",
            "run_events",
            "audit_log",
            "app_settings",
            "mcp_servers",
            "mcp_tool_calls",
            "pending_actions",
            "skills",
            "preference_rules",
            "telegram_callback_tokens",
        }

        assert metadata["schema_ready"] == "1"
        assert [version for version, _ in migrations] == [
            "0001_initial.sql",
            "0002_core_tables.sql",
            "0003_llm_budget.sql",
            "0004_graduation_explorer.sql",
            "0005_radar_analyst_scheduler.sql",
            "0006_repair_attempts.sql",
            "0007_m5_xray_secrets_audit.sql",
            "0008_m6a_mcp_servers.sql",
            "0009_m6b_hitl_actions_skills.sql",
            "0010_m7_preferences_telegram.sql",
            "0011_record_position.sql",
            "0012_source_empty_since.sql",
            "0013_explore_sign_in.sql",
        ]
        for _, applied_at_raw in migrations:
            assert len(applied_at_raw) == 27
            assert applied_at_raw.endswith("Z")
            parsed_ts = parse_sqlite_utc(applied_at_raw)
            assert parsed_ts.tzinfo is UTC

        # Re-running migrations is strictly idempotent.
        assert await db.initialize() == []
        assert await db.run(run_migrations) == []

        # Copy migrations directory and add a next numbered migration.
        copied_dir = tmp_path / "migrations_copy"
        shutil.copytree(DEFAULT_MIGRATIONS_DIR, copied_dir)
        (copied_dir / "0099_test.sql").write_text(
            """
            CREATE TABLE test_notes (
                id INTEGER PRIMARY KEY,
                body TEXT NOT NULL
            );
            INSERT INTO test_notes (id, body) VALUES (1, 'hello');
            """,
            encoding="utf-8",
        )

        second_applied = await db.initialize(migrations_dir=copied_dir)
        assert second_applied == ["0099_test.sql"]
        assert await db.schema_version() == "0099_test.sql"

        def read_test_note(conn: sqlite3.Connection) -> str:
            row = conn.execute("SELECT body FROM test_notes WHERE id = 1").fetchone()
            assert row is not None
            return str(row["body"])

        assert await db.run(read_test_note) == "hello"

        # Re-running against the extended directory applies nothing.
        assert await db.initialize(migrations_dir=copied_dir) == []
    finally:
        await db.close()


def test_failed_multi_statement_migration_rolls_back_atomically(tmp_path: Path) -> None:
    db_path = tmp_path / "atomic_rollback.db"
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()

    (migrations_dir / "0001_baseline.sql").write_text(
        """
        CREATE TABLE baseline (id INTEGER PRIMARY KEY, label TEXT NOT NULL);
        INSERT INTO baseline (id, label) VALUES (1, 'ok');
        """,
        encoding="utf-8",
    )
    (migrations_dir / "0002_failing.sql").write_text(
        """
        CREATE TABLE partial_should_not_exist (id INTEGER PRIMARY KEY);
        INSERT INTO partial_should_not_exist (id) VALUES (1);
        INSERT INTO missing_table_boom (id) VALUES (2);
        """,
        encoding="utf-8",
    )

    conn = open_connection(db_path)
    try:
        assert get_journal_mode(conn) == "wal"
        assert get_schema_version(conn) is None

        with pytest.raises(sqlite3.OperationalError, match="missing_table_boom"):
            run_migrations(conn, migrations_dir=migrations_dir)

        assert get_schema_version(conn) == "0001_baseline.sql"

        tables = {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert "baseline" in tables
        assert "partial_should_not_exist" not in tables

        # Fixing 0002_failing.sql and re-running applies cleanly with zero leftover DDL state.
        (migrations_dir / "0002_failing.sql").write_text(
            """
            CREATE TABLE partial_should_not_exist (id INTEGER PRIMARY KEY);
            INSERT INTO partial_should_not_exist (id) VALUES (42);
            """,
            encoding="utf-8",
        )
        applied_retry = run_migrations(conn, migrations_dir=migrations_dir)
        assert applied_retry == ["0002_failing.sql"]
        assert get_schema_version(conn) == "0002_failing.sql"
        row = conn.execute("SELECT id FROM partial_should_not_exist").fetchone()
        assert row is not None
        assert int(row["id"]) == 42
    finally:
        conn.close()


def test_apply_migration_requires_pep249_autocommit_false(tmp_path: Path) -> None:
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    (migrations_dir / "0001_baseline.sql").write_text(
        "CREATE TABLE baseline (id INTEGER PRIMARY KEY);",
        encoding="utf-8",
    )

    # autocommit=True connection is rejected before mutating schema_migrations.
    autocommit_conn = sqlite3.connect(tmp_path / "autocommit_true.db", autocommit=True)
    try:
        with pytest.raises(RuntimeError, match="autocommit=False"):
            run_migrations(autocommit_conn, migrations_dir=migrations_dir)
        assert get_schema_version(autocommit_conn) is None
    finally:
        autocommit_conn.close()

    # Legacy sqlite3.connect() (LEGACY_TRANSACTION_CONTROL) is also rejected.
    legacy_conn = sqlite3.connect(tmp_path / "legacy.db")
    try:
        assert legacy_conn.autocommit == sqlite3.LEGACY_TRANSACTION_CONTROL
        with pytest.raises(RuntimeError, match="autocommit=False"):
            run_migrations(legacy_conn, migrations_dir=migrations_dir)
        assert get_schema_version(legacy_conn) is None
    finally:
        legacy_conn.close()

    # PEP 249 autocommit=False connection via open_connection() succeeds with fixed-width UTC.
    pep249_conn = open_connection(tmp_path / "pep249.db")
    try:
        assert pep249_conn.autocommit is False
        assert run_migrations(pep249_conn, migrations_dir=migrations_dir) == ["0001_baseline.sql"]
        row = pep249_conn.execute(
            "SELECT applied_at FROM schema_migrations WHERE version = '0001_baseline.sql'"
        ).fetchone()
        assert row is not None
        applied_at = str(row["applied_at"])
        assert len(applied_at) == 27
        assert applied_at.endswith("Z")
        assert parse_sqlite_utc(applied_at).tzinfo is UTC
    finally:
        pep249_conn.close()
