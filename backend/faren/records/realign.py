"""Carry stored records over to the addresses a redesigned page gives them.

Many sites change their link addresses together with the layout. The address is often the record
key, so without this step a repaired source would report every known entry as new.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from faren.records.models import Record, RecordSchema


def _folded(value: Any) -> str:
    return " ".join(unicodedata.normalize("NFC", str(value or "")).split()).casefold()


def _identity(data: Mapping[str, Any], schema: RecordSchema) -> tuple[str, ...] | None:
    """Title and dates; None without a title."""
    texts = [f.name for f in schema.fields if f.type == "str"]
    title = "title" if "title" in texts else next(iter(texts), None)
    if title is None or not _folded(data.get(title)):
        return None
    dates = (str(data.get(f.name) or "") for f in schema.fields if f.type == "date")
    return (_folded(data[title]), *dates)


def realign_records(
    active: Sequence[Record], found: Sequence[tuple[str, dict[str, Any]]], schema: RecordSchema
) -> list[Record]:
    """Changed rows for the store: known entries under their new key, with their new links.

    All other values stay as stored, so the next check still reports what really changed. An
    entry moves only if its title and dates name exactly one old and one new record.
    """
    links = [f.name for f in schema.fields if f.type == "url"]
    new = dict(found)
    stored_keys = {record.record_key for record in active}
    lost = {r.record_key: _identity(r.data, schema) for r in active if r.record_key not in new}
    free = {key: _identity(data, schema) for key, data in found if key not in stored_keys}
    lost_counts, free_counts = Counter(lost.values()), Counter(free.values())
    target = {
        identity: key
        for key, identity in free.items()
        if identity is not None and free_counts[identity] == 1 and lost_counts[identity] == 1
    }
    out: list[Record] = []
    for record in active:
        key = record.record_key if record.record_key in new else None
        identity = lost.get(record.record_key)
        if key is None and identity is not None:
            key = target.get(identity)
        if key is None:
            continue
        data = {**record.data, **{name: new[key].get(name) for name in links}}
        if key == record.record_key and data == record.data:
            continue
        out.append(record.model_copy(update={"record_key": key, "data": data}))
        if key != record.record_key:
            out.append(record.model_copy(update={"status": "gone"}))
    return out


__all__ = ["realign_records"]
