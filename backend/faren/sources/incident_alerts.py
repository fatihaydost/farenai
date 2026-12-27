"""Plain-language alert for a source that stopped working and now waits for the user."""

from __future__ import annotations

import sqlite3

from faren.ids import new_ulid
from faren.radar.models import ChangeEvent
from faren.storage.repositories import (
    AlertRepository,
    AlertRow,
    AppSettingsRepository,
    SourceRepository,
)

_BODY_BY_REASON: dict[str, tuple[str, str]] = {
    "key_drift": (
        "Sitedeki bütün kayıt kimlikleri birden değişti. Önceki kayıtlar korunuyor. Kaynağı açıp "
        "güncel listeyi yeni başlangıç noktası yapabilirsiniz.",
        "Every record ID on the site changed at once. The previous records are kept. Open the "
        "source to accept the current list as the new starting point.",
    ),
    "empty_streak": (
        "Sayfada günlerdir hiç kayıt görünmüyor. Sayfa taşınmış ya da listesi boşalmış olabilir.",
        "The page has shown no records for days. It may have moved, or its list may be empty.",
    ),
    "consecutive_suspect_escalation": (
        "Sayfa art arda okunamadı. Son sağlıklı kayıtlar korunuyor.",
        "The page could not be read several times in a row. The last good records are kept.",
    ),
}
_REPAIR_BODY: tuple[str, str] = (
    "Sayfanın düzeni değişti ve otomatik onarım sonuç vermedi. Son sağlıklı kayıtlar korunuyor.",
    "The page layout changed and the automatic repair did not succeed. The last good records "
    "are kept.",
)


def insert_incident_alert_in_tx(conn: sqlite3.Connection, event: ChangeEvent) -> AlertRow | None:
    """Store one alert for an escalation ``incident``; other events are ignored."""
    if event.kind != "incident" or not event.quarantined:
        return None
    source = SourceRepository.get(conn, event.source_id)
    if source is None:
        return None
    reason = str((event.after or {}).get("reason", ""))
    body_tr, body_en = _BODY_BY_REASON.get(reason, _REPAIR_BODY)
    is_en = AppSettingsRepository.get_ui_locale(conn) == "en"
    return AlertRepository.insert(
        conn,
        AlertRow(
            alert_id=f"alt_{new_ulid(int(event.created_at.timestamp() * 1000))}",
            radar_id=source.radar_id,
            source_id=source.source_id,
            run_id=event.run_id,
            severity="high",
            title=(
                f"{source.name}: needs your attention"
                if is_en
                else f"{source.name}: ilgilenmeniz gerekiyor"
            ),
            body=body_en if is_en else body_tr,
            created_at=event.created_at,
        ),
    )


__all__ = ["insert_incident_alert_in_tx"]
