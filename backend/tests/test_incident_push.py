"""The "needs attention" alert also goes to Telegram, once, and never blocks the event."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from faren.events import make_health_changed_event
from faren.notify.incidents import IncidentNotifyingPublisher
from faren.radar.models import ChangeEvent, HealthState
from faren.sources.incident_alerts import insert_incident_alert_in_tx
from faren.storage.db import Database
from faren.storage.repositories import RunRepository, RunRow
from tests.test_api_m4a_repair import _T0, _EventCollector, _seed_code_source


class _Telegram:
    configured = True

    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send_alert_now(self, *, brief: Any, alert: Any, locale: str) -> bool:
        self.sent.append((brief, alert.title, locale))
        return True


@pytest.mark.parametrize(("state", "count"), [("needs_attention", 1), ("suspect", 0)])
async def test_push_follows_the_stored_alert(
    tmp_path: Path, state: HealthState, count: int
) -> None:
    db = Database(tmp_path / "push.db")
    await db.initialize()
    try:
        event = ChangeEvent(
            event_id="e1",
            source_id="src",
            run_id="run_1",
            record_key=None,
            kind="incident",
            after={"reason": "key_drift"},
            quarantined=True,
            created_at=_T0,
        )
        await db.run(lambda conn: _seed_code_source(conn, source_id="src"))
        await db.run(
            lambda conn: RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_1",
                    source_id="src",
                    spec_version=1,
                    status="needs_attention",
                    started_at=_T0,
                    finished_at=_T0,
                ),
            )
        )
        await db.run(lambda conn: insert_incident_alert_in_tx(conn, event))
        inner, telegram = _EventCollector(), _Telegram()
        publisher = IncidentNotifyingPublisher(inner, db=db, telegram=telegram)  # type: ignore[arg-type]
        publisher.publish(
            make_health_changed_event(
                "src",
                "run_1",
                previous_state="healthy",
                new_state=state,
                reason="x",
                consecutive_suspect_runs=1,
            )
        )
        assert len(inner.events) == 1
        for _ in range(50):
            await asyncio.sleep(0.01)
            if telegram.sent:
                break
        assert len(telegram.sent) == count
        if count:
            assert telegram.sent[0][0] is None
            assert "ilgilenmeniz gerekiyor" in telegram.sent[0][1]
    finally:
        await db.close()
