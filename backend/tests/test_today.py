"""Today page: findings come from stored rows, and change summaries can be switched off."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from faren.agent import AnalystService
from faren.api.app import create_app
from faren.notify.templates import extract_record_display_title
from faren.radar.models import ChangeEvent, ChangeKind
from faren.radar.today import SourceFindings, load_source_findings
from faren.records.models import KEY_SEPARATOR, Expectations, FieldDef, Record, RecordSchema
from faren.sources.models import BuiltinExtractorRef, FetchPlan, SourceSpec
from faren.storage import (
    ChangeEventRepository,
    Database,
    RecordRepository,
    RunRepository,
    RunRow,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.storage.repositories import AppSettingsRepository
from faren.testing.forbidden_llm import ForbiddenLLM
from faren.time import format_sqlite_utc

_MIDNIGHT = datetime(2026, 12, 25, 21, 0, tzinfo=UTC)
_YESTERDAY = _MIDNIGHT - timedelta(hours=5)
_MORNING = _MIDNIGHT + timedelta(hours=8)
_NOON = _MIDNIGHT + timedelta(hours=12)
_TODAY = date(2026, 12, 26)


def _seed_source(conn: sqlite3.Connection, source_id: str = "src") -> None:
    SourceRepository.insert(
        conn,
        SourceRow(
            source_id=source_id,
            name="Duyurular",
            seed_url=f"https://example.edu.tr/{source_id}",
            active_spec_version=1,
            graduation_state="scripted",
            health_state="healthy",
            baseline_established=True,
            schema_locked=True,
            probation_verified_runs=2,
            probation_required_runs=2,
            created_at=_YESTERDAY,
            updated_at=_YESTERDAY,
        ),
    )
    schema = RecordSchema(
        fields=[
            FieldDef(name="title", type="str", required=True, track_changes=True),
            FieldDef(name="tarih", type="date", required=False, track_changes=True),
            FieldDef(name="url", type="url", required=False, track_changes=False),
        ]
    )
    SourceSpecRepository.insert(
        conn,
        source_id,
        SourceSpec(
            version=1,
            fetch_plan=FetchPlan(seed_urls=["https://example.edu.tr/duyurular"]),
            record_schema=schema,
            record_key=["title"],
            expectations=Expectations(min_records=1),
            extractor=BuiltinExtractorRef(builtin_id="kbu_announcements"),
            author="manual",
            summary="Test",
        ),
        created_at=_YESTERDAY,
    )
    RunRepository.insert(
        conn,
        RunRow(
            run_id=f"run_{source_id}",
            source_id=source_id,
            spec_version=1,
            status="ok",
            started_at=_YESTERDAY,
            finished_at=_YESTERDAY,
            duration_ms=1.0,
            records_extracted=1,
            changes_detected=1,
        ),
    )


def _add_record(
    conn: sqlite3.Connection, key: str, published: str, seen: datetime, *, gone: bool = False
) -> None:
    RecordRepository.insert(
        conn,
        "src",
        Record(
            record_key=key,
            data={"title": key, "tarih": published, "url": f"https://example.edu.tr/{key}"},
            status="gone" if gone else "active",
            first_seen=seen,
            last_seen=seen,
        ),
    )


def _add_event(
    conn: sqlite3.Connection,
    event_id: str,
    kind: ChangeKind,
    key: str | None,
    at: datetime,
    *,
    quarantined: bool = False,
) -> ChangeEvent:
    event = ChangeEvent(
        event_id=event_id,
        source_id="src",
        run_id="run_src",
        record_key=key,
        kind=kind,
        changed_fields=["title"] if kind == "changed" else [],
        before={"title": "eski"} if kind == "changed" else None,
        after={"new_count": 2} if kind == "bulk_summary" else ({"title": key} if key else None),
        quarantined=quarantined,
        created_at=at,
    )
    ChangeEventRepository.insert(conn, event)
    return event


def _load(conn: sqlite3.Connection) -> SourceFindings:
    return load_source_findings(conn, "src", since=_MIDNIGHT, today=_TODAY)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = Database(tmp_path / "today.db")
    await database.initialize()
    await database.run(_seed_source)
    yield database
    await database.close()


async def test_newest_first_and_a_record_that_arrived_today_stays_new(db: Database) -> None:
    def _check(conn: sqlite3.Connection) -> None:
        _add_record(conn, "eski", "2026-12-01", _YESTERDAY)
        _add_record(conn, "sabah", "2026-12-24", _MORNING)
        _add_record(conn, "sabah-2", "2026-12-26", _MORNING)
        _add_record(conn, "gitti", "2026-12-26", _MORNING, gone=True)
        _add_event(conn, "e0", "new", "eski", _YESTERDAY)
        _add_event(conn, "e1", "new", "sabah", _MORNING)
        _add_event(conn, "e2", "new", "sabah-2", _MORNING)
        _add_event(conn, "e3", "new", "gitti", _MORNING)
        _add_event(conn, "e4", "changed", "eski", _MORNING, quarantined=True)
        found = _load(conn)
        assert [(i.record_key, i.kind) for i in found.items] == [
            ("sabah-2", "new"),
            ("sabah", "new"),
        ]
        assert found.items[0].url == "https://example.edu.tr/sabah-2"
        assert found.items[0].published == date(2026, 12, 26)

        _add_event(conn, "e5", "changed", "sabah", _NOON)
        _add_event(conn, "e6", "changed", "eski", _NOON)
        found = _load(conn)
        assert [(i.record_key, i.kind) for i in found.items] == [
            ("sabah", "new"),
            ("eski", "changed"),
            ("sabah-2", "new"),
        ]
        assert (found.new_count, found.changed_count, found.latest) == (2, 1, None)

    await db.run(_check)


async def test_a_list_that_turned_over_names_its_new_records(db: Database) -> None:
    def _check(conn: sqlite3.Connection) -> None:
        _add_record(conn, "kaldi", "2026-12-01", _YESTERDAY)
        _add_record(conn, "a", "2026-12-25", _MORNING)
        _add_record(conn, "b", "2026-12-26", _MORNING)
        _add_event(conn, "bulk", "bulk_summary", None, _MORNING)
        assert [i.record_key for i in _load(conn).items] == ["b", "a"]

    await db.run(_check)


async def test_a_quiet_source_tells_its_latest_record_but_not_a_future_date(db: Database) -> None:
    def _check(conn: sqlite3.Connection) -> None:
        _add_record(conn, "gecen", "2026-12-20", _YESTERDAY)
        _add_record(conn, "sinav", "2027-03-28", _YESTERDAY)
        found = _load(conn)
        assert found.items == []
        assert found.latest is not None
        assert (found.latest.title, found.latest.published) == ("gecen", date(2026, 12, 20))

    await db.run(_check)


async def test_only_reasons_a_model_wrote_are_shown(db: Database) -> None:
    def _check(conn: sqlite3.Connection) -> None:
        _add_record(conn, "a", "2026-12-26", _MORNING)
        _add_event(conn, "e1", "new", "a", _MORNING)
        item = {
            "source_id": "src",
            "record_key": "a",
            "event_id": "e1",
            "reason": "Çağrı açıldı.",
        }
        conn.execute(
            "INSERT INTO radar_briefs (brief_id, source_id, items_json, source_ids_json, status, "
            "created_at) VALUES ('b1', 'src', ?, '[\"src\"]', 'fallback_host', ?)",
            (json.dumps([item]), format_sqlite_utc(_MORNING)),
        )
        assert _load(conn).items[0].reason is None
        conn.execute("UPDATE radar_briefs SET status = 'ok'")
        assert _load(conn).items[0].reason == "Çağrı açıldı."

    await db.run(_check)


async def test_switching_summaries_off_keeps_the_analyst_away_from_the_model(db: Database) -> None:
    service = AnalystService(
        db=db, llm=ForbiddenLLM(), summaries_enabled=AppSettingsRepository.get_summarize_changes
    )

    def _seed(conn: sqlite3.Connection) -> str:
        AppSettingsRepository.set_summarize_changes(conn, False)
        _add_record(conn, "a", "2026-12-26", _MORNING)
        event = _add_event(conn, "e1", "new", "a", _MORNING)
        brief = service.create_pending_brief_in_tx(
            conn, radar_id=None, source_id="src", run_id="run_src", events=[event]
        )
        assert brief is not None
        return brief.brief_id

    brief_id = await db.run(_seed)
    result = await service.finalize_pending_brief(brief_id)
    assert result is not None
    assert (result.status, result.llm_calls) == ("fallback_host", 0)

    # The default still asks the model.
    await db.run(lambda conn: AppSettingsRepository.set_summarize_changes(conn, True))

    def _seed_again(conn: sqlite3.Connection) -> str:
        event = _add_event(conn, "e2", "changed", "a", _NOON)
        brief = service.create_pending_brief_in_tx(
            conn, radar_id=None, source_id="src", run_id=None, events=[event]
        )
        assert brief is not None
        return brief.brief_id

    second = await db.run(_seed_again)
    with pytest.raises(AssertionError):
        await service.finalize_pending_brief(second)


async def test_today_route_reads_without_a_model(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "route.db", llm=ForbiddenLLM())
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client,
    ):

        def _seed(conn: sqlite3.Connection) -> None:
            _seed_source(conn)
            _add_record(conn, "a", "2026-12-26", _MORNING)
            _add_event(conn, "e1", "new", "a", _MORNING)

        await app.state.db.run(_seed)
        params = {"since": "2026-12-25T21:00:00Z", "today": "2026-12-26"}
        body = (await client.get("/api/today", params=params)).json()
        assert [s["source_id"] for s in body["sources"]] == ["src"]
        assert body["sources"][0]["items"][0]["title"] == "a"
        assert body["sources"][0]["new_count"] == 1
        naive = {**params, "since": "2026-12-25T21:00:00"}
        assert (await client.get("/api/today", params=naive)).status_code == 422


def test_title_comes_from_the_text_field_of_a_joined_key() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="surum_adi", type="str", required=True, track_changes=True),
            FieldDef(name="tarih", type="date", required=True, track_changes=True),
        ]
    )
    data = {"surum_adi": "PHP 8.6.1", "tarih": "2026-12-17"}
    key = KEY_SEPARATOR.join(data.values())
    assert extract_record_display_title(data, key, schema) == "PHP 8.6.1"
