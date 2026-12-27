"""Fields the user asked for are tracked, and silenced records stay out of Today."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest

from faren.agent.expectations import track_goal_fields
from faren.notify.preferences import is_record_silenced
from faren.radar.today import _published
from faren.records.models import FieldDef, RecordSchema
from faren.storage.repositories import PreferenceRuleRow
from tests.test_api_m4a_repair import _build_code_spec

_NOW = datetime(2026, 12, 27, tzinfo=UTC)


@pytest.mark.parametrize(
    ("goal", "tracked"),
    [
        ("Burs başlıkları, son başvuru tarihleri ve aylık tutarları", True),
        ("Yalnızca başlıklar", False),
        ("Başlıklar; tutarı izleme", False),
    ],
)
def test_a_field_named_in_the_goal_is_tracked(goal: str, tracked: bool) -> None:
    spec = _build_code_spec()
    schema = RecordSchema(
        fields=[
            FieldDef(name="title", type="str", required=True),
            FieldDef(name="amount", type="str", label="Tutar", track_changes=False),
        ]
    )
    result = track_goal_fields(spec.model_copy(update={"record_schema": schema}), goal)
    assert result.record_schema.fields[1].track_changes is tracked


def _rule(kind: Any, pattern: str, source_id: str | None = None) -> PreferenceRuleRow:
    return PreferenceRuleRow(
        rule_id=f"prf_{kind}_{pattern}",
        kind=kind,
        pattern=pattern,
        source_id=source_id,
        created_at=_NOW,
        updated_at=_NOW,
    )


@pytest.mark.parametrize(
    ("rules", "silenced"),
    [
        ([], False),
        ([_rule("mute", "yemek")], True),
        ([_rule("mute", "yemek", "other")], False),
        ([_rule("keyword_filter", "burs")], True),
        ([_rule("keyword_filter", "listesi")], False),
        ([_rule("boost", "yemek")], False),
    ],
)
def test_silenced_records(rules: list[PreferenceRuleRow], silenced: bool) -> None:
    data = {"title": "Yemek listesi"}
    assert (
        is_record_silenced(data, rules, record_key="k", source_id="src", radar_id=None) is silenced
    )


def test_a_deadline_is_not_shown_as_the_date_of_the_record() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="son_basvuru", type="date"),
            FieldDef(name="calendar_day", type="date"),
        ]
    )
    data = {"son_basvuru": "2027-02-01", "calendar_day": "2026-12-20"}
    assert _published(data, schema) == date(2026, 12, 20)
    assert _published({"son_basvuru": "2027-02-01"}, schema) is None
