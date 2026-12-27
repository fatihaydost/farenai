"""Host-side clamping for Explorer-proposed Expectations and single-page static FetchPlan."""

from __future__ import annotations

import copy
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from faren.records.models import Expectations, FieldDef, is_valid_http_url
from faren.sources.models import BrowserAction, FetchPlan, FetchTier, SourceSpec

MAX_EXPLORER_CHURN_RATIO: float = 0.7
MAX_EXPLORER_DROP_RATIO: float = 0.7
MIN_EXPLORER_KEY_OVERLAP: float = 0.6
MIN_EXPLORER_FILL_RATE: float = 0.8
MAX_EXPECTATIONS_SAMPLE_RECORDS: int = 5


def build_clamped_fetch_plan(
    seed_url: str,
    *,
    tier: FetchTier = "static_http",
    actions: Sequence[BrowserAction] | None = None,
    secret_header_refs: Mapping[str, str] | None = None,
) -> FetchPlan:
    """Build a single-page ``FetchPlan`` pinned strictly to ``seed_url`` and ``tier``.

    Rejects non-HTTP(S) URLs, malformed URLs, and URLs containing userinfo credentials.
    """
    if not is_valid_http_url(seed_url):
        raise ValueError(f"seed_url {seed_url!r} must be an absolute http:// or https:// URL")

    parsed = urlsplit(seed_url)
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("seed_url must not contain URL userinfo")
    if "\\" in parsed.netloc:
        raise ValueError("seed_url authority must not contain backslashes")
    if parsed.netloc.endswith(":"):
        raise ValueError("seed_url authority must not contain an empty port")

    return FetchPlan(
        seed_urls=[seed_url],
        tier=tier,
        pagination=None,
        max_pages=1,
        detail_link_selector=None,
        actions=list(actions) if actions is not None else [],
        secret_header_refs=dict(secret_header_refs or {}),
    )


def clamp_explorer_expectations(
    proposed: Expectations,
    *,
    sample_records: Sequence[Mapping[str, Any]],
    allow_empty_confirmed: bool = False,
) -> Expectations:
    """Clamp Explorer-proposed expectations to host-enforced safety floors and ceilings."""
    if not isinstance(proposed, Expectations):
        raise TypeError(f"Expected Expectations, got {type(proposed).__name__}")
    if not isinstance(allow_empty_confirmed, bool):
        raise TypeError(
            f"allow_empty_confirmed must be a bool, got {type(allow_empty_confirmed).__name__}"
        )
    if not isinstance(sample_records, Sequence) or isinstance(
        sample_records, (str, bytes, bytearray)
    ):
        raise TypeError(
            f"sample_records must be a sequence of mappings, got {type(sample_records).__name__}"
        )
    for idx, record in enumerate(sample_records):
        if not isinstance(record, Mapping):
            raise TypeError(f"sample_records[{idx}] must be a mapping, got {type(record).__name__}")

    can_be_empty = proposed.can_be_empty if allow_empty_confirmed else False
    max_churn_ratio = min(proposed.max_churn_ratio, MAX_EXPLORER_CHURN_RATIO)
    max_drop_ratio = min(proposed.max_drop_ratio, MAX_EXPLORER_DROP_RATIO)
    min_key_overlap = max(proposed.min_key_overlap, MIN_EXPLORER_KEY_OVERLAP)
    min_fill_rate = max(proposed.min_fill_rate, MIN_EXPLORER_FILL_RATE)

    sample_count = len(sample_records)
    if sample_count == 0:
        min_records = 0 if can_be_empty else 1
    elif not can_be_empty:
        # m11: never lock min_records near sample_count, or a 1-item dip reads as drift.
        half_sample_cap = max(1, sample_count // 2)
        if proposed.min_records < 1:
            min_records = half_sample_cap
        else:
            min_records = min(proposed.min_records, half_sample_cap)
    else:
        min_records = min(max(proposed.min_records, 0), sample_count)

    clamped_samples: list[dict[str, Any]] = [
        copy.deepcopy(dict(record)) for record in sample_records[:MAX_EXPECTATIONS_SAMPLE_RECORDS]
    ]

    return Expectations(
        min_records=min_records,
        can_be_empty=can_be_empty,
        max_drop_ratio=max_drop_ratio,
        max_churn_ratio=max_churn_ratio,
        min_key_overlap=min_key_overlap,
        min_fill_rate=min_fill_rate,
        sample_records=clamped_samples,
    )


_GOAL_EXCLUSION_RE = re.compile(
    r"\b(?:izleme|izlenmesin|haric|disinda|yok say|onemseme|ignore|except|without|skip|not)\b"
)


def _fold(text: str) -> str:
    """Lowercase without Turkish or accent marks, so ``Tutarı`` meets ``tutari``."""
    lowered = text.replace("İ", "i").replace("I", "i").replace("ı", "i").lower()
    decomposed = unicodedata.normalize("NFD", lowered)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def track_goal_fields(spec: SourceSpec, goal: str) -> SourceSpec:
    """Track every field the user asked for by name, whatever the model proposed.

    A goal that also says what to leave out is not interpreted; the user decides on approval.
    """
    folded = _fold(goal)
    if _GOAL_EXCLUSION_RE.search(folded):
        return spec
    wanted = [word for word in re.findall(r"[a-z0-9]+", folded) if len(word) >= 4]

    def _asked_for(field: FieldDef) -> bool:
        words = re.findall(
            r"[a-z0-9]+", _fold(f"{field.name.replace('_', ' ')} {field.label or ''}")
        )
        return any(
            len(word) >= 4 and (word.startswith(want) or want.startswith(word))
            for word in words
            for want in wanted
        )

    fields = [
        field.model_copy(update={"track_changes": True})
        if not field.track_changes and _asked_for(field)
        else field
        for field in spec.record_schema.fields
    ]
    schema = spec.record_schema.model_copy(update={"fields": fields})
    return spec.model_copy(update={"record_schema": schema})


__all__ = [
    "MAX_EXPECTATIONS_SAMPLE_RECORDS",
    "MAX_EXPLORER_CHURN_RATIO",
    "MAX_EXPLORER_DROP_RATIO",
    "MIN_EXPLORER_FILL_RATE",
    "MIN_EXPLORER_KEY_OVERLAP",
    "build_clamped_fetch_plan",
    "clamp_explorer_expectations",
    "track_goal_fields",
]
