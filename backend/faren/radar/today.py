"""What arrived on every source since a moment, read from stored rows only (never an LLM call)."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

from faren.notify.preferences import is_record_silenced
from faren.notify.templates import extract_record_display_title, extract_verified_record_url
from faren.records.models import RecordSchema
from faren.storage.repositories import (
    PreferenceRuleRepository,
    SourceRepository,
    SourceSpecRepository,
)
from faren.time import format_sqlite_utc, parse_sqlite_utc

FindingKind = Literal["new", "changed"]

MAX_TODAY_ITEMS_PER_SOURCE: int = 50


@dataclass(frozen=True)
class TodayItem:
    """One record that arrived or changed."""

    record_key: str
    kind: FindingKind
    title: str
    url: str | None
    seen_at: datetime
    published: date | None
    reason: str | None


@dataclass(frozen=True)
class LatestRecord:
    """The newest thing on a source with nothing to report."""

    title: str
    url: str | None
    published: date


@dataclass(frozen=True)
class SourceFindings:
    """Findings of one source, newest first."""

    source_id: str
    new_count: int = 0
    changed_count: int = 0
    items: list[TodayItem] = field(default_factory=list)
    latest: LatestRecord | None = None


def _load_object(raw: str | None) -> dict[str, Any]:
    if raw is None:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


_DEADLINE_NAME_RE = re.compile(
    r"deadline|expir|(?:^|[_\s])(?:due|end|ends|closes|closing)(?:[_\s]|$)"
    r"|son[_\s]?(?:basvuru|başvuru|tarih|gun|gün)|bitis|bitiş|kapanis|kapanış",
    re.IGNORECASE,
)


def _published(data: Mapping[str, Any], schema: RecordSchema | None) -> date | None:
    """The record's own date: the first date field that is not a deadline."""
    if schema is None:
        return None
    for column in schema.fields:
        value = data.get(column.name)
        if column.type != "date" or not isinstance(value, str):
            continue
        if _DEADLINE_NAME_RE.search(f"{column.name} {column.label or ''}"):
            continue
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            continue
    return None


def _written_reasons(
    conn: sqlite3.Connection, source_id: str, since: str
) -> dict[tuple[str, str], str]:
    """Reasons from summaries a model already wrote; template sentences would add nothing."""
    rows = conn.execute(
        """
        SELECT items_json FROM radar_briefs
        WHERE status = 'ok' AND created_at >= ?
          AND EXISTS (SELECT 1 FROM json_each(source_ids_json) WHERE json_each.value = ?)
        ORDER BY created_at DESC, brief_id DESC
        """,
        (since, source_id),
    ).fetchall()
    reasons: dict[tuple[str, str], str] = {}
    for row in rows:
        try:
            items = json.loads(row["items_json"])
        except ValueError:
            continue
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or item.get("source_id") != source_id:
                continue
            key, event_id, reason = item.get("record_key"), item.get("event_id"), item.get("reason")
            if isinstance(key, str) and isinstance(reason, str) and reason.strip():
                event = event_id if isinstance(event_id, str) else ""
                reasons.setdefault((key, event), reason.strip())
    return reasons


def load_source_findings(
    conn: sqlite3.Connection,
    source_id: str,
    *,
    since: datetime,
    today: date,
    locale: Literal["tr", "en"] = "tr",
    limit: int = MAX_TODAY_ITEMS_PER_SOURCE,
) -> SourceFindings:
    """Return what arrived on or changed on ``source_id`` since ``since``, newest first."""
    since_text = format_sqlite_utc(since)
    spec = SourceSpecRepository.get_active(conn, source_id)
    schema = spec.record_schema if spec is not None else None
    records = {
        str(row["record_key"]): (_load_object(row["data_json"]), str(row["first_seen"]))
        for row in conn.execute(
            "SELECT record_key, data_json, first_seen FROM records "
            "WHERE source_id = ? AND status = 'active'",
            (source_id,),
        )
    }

    # Oldest first, so the newest event wins while a record that arrived today stays "new".
    found: dict[str, tuple[FindingKind, str, str]] = {}
    for row in conn.execute(
        """
        SELECT event_id, record_key, kind, created_at FROM change_events
        WHERE source_id = ? AND created_at >= ? AND quarantined = 0
          AND kind IN ('new', 'changed', 'bulk_summary')
        ORDER BY created_at ASC, event_id ASC
        """,
        (source_id, since_text),
    ):
        event_id, created_at = str(row["event_id"]), str(row["created_at"])
        if row["kind"] == "bulk_summary":
            # One event stands for a list that turned over: its records were first seen with it.
            for key, (_data, first_seen) in records.items():
                if first_seen == created_at:
                    found[key] = ("new", created_at, event_id)
            continue
        key = row["record_key"]
        # A record that has left the page again is not news.
        if key is None or key not in records:
            continue
        arrived = row["kind"] == "new" or (key in found and found[key][0] == "new")
        found[key] = ("new" if arrived else "changed", created_at, event_id)

    rules = PreferenceRuleRepository.list_all(conn) if found else []
    if rules:
        # What the user silenced is still on the source's page, but it is not today's news.
        radar_id = source.radar_id if (source := SourceRepository.get(conn, source_id)) else None
        found = {
            key: entry
            for key, entry in found.items()
            if not is_record_silenced(
                records[key][0],
                rules,
                record_key=key,
                source_id=source_id,
                radar_id=radar_id,
            )
        }

    reasons = _written_reasons(conn, source_id, since_text) if found else {}

    def _title(key: str, data: Mapping[str, Any]) -> str:
        return extract_record_display_title(data, key, schema, locale=locale)

    items = []
    for key, (kind, created_at, event_id) in found.items():
        data = records[key][0]
        items.append(
            TodayItem(
                record_key=key,
                kind=kind,
                title=_title(key, data),
                url=extract_verified_record_url(data, schema),
                seen_at=parse_sqlite_utc(created_at),
                published=_published(data, schema),
                reason=reasons.get((key, event_id)) or reasons.get((key, "")),
            )
        )
    items.sort(key=lambda item: item.title)
    items.sort(key=lambda item: (item.seen_at, item.published or date.min), reverse=True)

    latest: LatestRecord | None = None
    if not items:
        # Dates ahead of today (an exam calendar) are plans, not the latest news.
        dated = [
            (published, key)
            for key, (data, _first_seen) in records.items()
            if (published := _published(data, schema)) is not None and published <= today
        ]
        if dated:
            published, key = max(dated)
            data = records[key][0]
            latest = LatestRecord(
                title=_title(key, data),
                url=extract_verified_record_url(data, schema),
                published=published,
            )

    new_count = sum(1 for item in items if item.kind == "new")
    return SourceFindings(
        source_id=source_id,
        new_count=new_count,
        changed_count=len(items) - new_count,
        items=items[:limit],
        latest=latest,
    )


def load_today(
    conn: sqlite3.Connection,
    *,
    since: datetime,
    today: date,
    locale: Literal["tr", "en"] = "tr",
) -> list[SourceFindings]:
    """Return the findings of every approved source."""
    return [
        load_source_findings(conn, source.source_id, since=since, today=today, locale=locale)
        for source in SourceRepository.list_all(conn)
        if source.active_spec_version is not None
    ]
