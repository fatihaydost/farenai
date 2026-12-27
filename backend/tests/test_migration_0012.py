"""Migration 0012 adds ``sources.empty_since`` without touching existing rows."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

from faren.storage.db import DEFAULT_MIGRATIONS_DIR, open_connection, run_migrations
from faren.storage.repositories import SourceRepository, SourceRow

_TS = datetime(2026, 12, 22, 10, 0, 0, tzinfo=UTC)


def test_migration_0012_adds_nullable_empty_since(tmp_path: Path) -> None:
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    for path in DEFAULT_MIGRATIONS_DIR.glob("*.sql"):
        if path.name < "0012":
            shutil.copy2(path, old_dir / path.name)
    conn = open_connection(tmp_path / "upgrade.db")
    try:
        run_migrations(conn, migrations_dir=old_dir)
        conn.execute(
            "INSERT INTO sources (source_id, name, seed_url, graduation_state, health_state, "
            "created_at, updated_at) "
            "VALUES ('old', 'Old', 'https://example.org', 'scripted', 'healthy', ?, ?)",
            ("2026-12-01T00:00:00.000000Z", "2026-12-01T00:00:00.000000Z"),
        )
        conn.commit()
        assert run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR) == [
            "0012_source_empty_since.sql",
            "0013_explore_sign_in.sql",
        ]
        old = SourceRepository.get(conn, "old")
        assert old is not None
        assert old.empty_since is None

        SourceRepository.update(
            conn, old.model_copy(update={"empty_since": _TS, "updated_at": _TS})
        )
        stored = SourceRepository.get(conn, "old")
        assert stored is not None
        assert stored.empty_since == _TS

        SourceRepository.insert(
            conn,
            SourceRow(
                source_id="new",
                name="New",
                seed_url="https://example.org",
                empty_since=_TS,
                created_at=_TS,
                updated_at=_TS,
            ),
        )
        inserted = SourceRepository.get(conn, "new")
        assert inserted is not None
        assert inserted.empty_since == _TS
    finally:
        conn.close()
