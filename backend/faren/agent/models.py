"""Closed Explorer action union, turn telemetry, outcome models, and feedback sanitizers."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator, model_validator

from faren.agent.dom_inspector import escape_untrusted_delimiters
from faren.llm.redaction import redact_secrets
from faren.records.models import Expectations, RecordSchema
from faren.sources.models import MAX_SUMMARY_LENGTH, SourceSpec

MAX_EXPLORER_TURNS: int = 8
MAX_EXPLORER_TOTAL_TOKENS: int = 120_000
MAX_EXPLORER_DEADLINE_S: float = 180.0
DEFAULT_EXPLORER_TURN_DEADLINE_S: float = 45.0
MAX_USER_NOTE_CHARS: int = 500
MAX_PREVIEW_RECORDS: int = 10
MAX_AGENT_FEEDBACK_CHARS: int = 1200

ExplorerTraceAction = Literal["inspect", "propose_spec", "finish", "give_up", "error"]

_FEEDBACK_TRUNCATED_SUFFIX: str = "\n... [truncated]"
_LINE_BREAK_CHARS: frozenset[str] = frozenset({"\r", "\n", "\t", "\u2028", "\u2029"})


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _reject_bool_and_non_finite(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for numeric field")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Numeric field must be finite")
    return value


def _require_positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be an integer >= 1, got {value!r}")
    return value


def _is_stripped_control_char(ch: str) -> bool:
    code = ord(ch)
    if code < 0x20 or 0x7F <= code <= 0x9F:
        return True
    return unicodedata.category(ch) in {"Cc", "Zl", "Zp"}


def _collapse_single_line(text: str) -> str:
    chars: list[str] = []
    for ch in text:
        if ch in _LINE_BREAK_CHARS:
            chars.append(" ")
        elif _is_stripped_control_char(ch):
            continue
        else:
            chars.append(ch)
    return " ".join("".join(chars).split())


def sanitize_user_note(
    note: str | None,
    *,
    field_name: str = "note",
    max_chars: int = MAX_USER_NOTE_CHARS,
) -> str | None:
    """Validate and single-line sanitize a user-provided goal or feedback note (A4, C6)."""
    limit = _require_positive_int(max_chars, "max_chars")
    if note is None:
        return None
    if not isinstance(note, str):
        raise ValueError(f"{field_name} must be a string, got {type(note).__name__}")
    if len(note) > limit:
        raise ValueError(
            f"{field_name} exceeds maximum length of {limit} characters (got {len(note)})"
        )
    collapsed = _collapse_single_line(note)
    if not collapsed:
        return None
    return escape_untrusted_delimiters(collapsed)


def sanitize_single_line_summary(
    text: str,
    *,
    secrets: Sequence[str] = (),
    max_chars: int = MAX_SUMMARY_LENGTH,
) -> str:
    """Scrub secrets, collapse to a single control-free line, escape delimiters, and truncate."""
    limit = _require_positive_int(max_chars, "max_chars")
    if not text:
        return ""
    scrubbed = redact_secrets(text, secrets)
    collapsed = _collapse_single_line(scrubbed)
    # Re-redact after control-char stripping in case control chars split a secret token.
    rescrubbed = redact_secrets(collapsed, secrets)
    escaped = escape_untrusted_delimiters(rescrubbed)
    if len(escaped) <= limit:
        return escaped
    if limit <= 3:
        return escaped[:limit]
    return f"{escaped[: limit - 3].rstrip()}..."


def sanitize_agent_feedback(
    text: str,
    *,
    secrets: Sequence[str] = (),
    max_chars: int = MAX_AGENT_FEEDBACK_CHARS,
) -> str:
    """Scrub secrets, strip control chars, escape untrusted delimiters, and bound size (m8)."""
    limit = _require_positive_int(max_chars, "max_chars")
    if not text:
        return ""
    scrubbed = redact_secrets(text, secrets)
    normalized = (
        scrubbed.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\u2028", "\n")
        .replace("\u2029", "\n")
    )
    cleaned = "".join(
        ch for ch in normalized if ch in ("\n", "\t") or not _is_stripped_control_char(ch)
    )
    rescrubbed = redact_secrets(cleaned, secrets)
    escaped = escape_untrusted_delimiters(rescrubbed)
    if len(escaped) <= limit:
        return escaped
    if limit <= len(_FEEDBACK_TRUNCATED_SUFFIX):
        return escaped[:limit]
    prefix_budget = limit - len(_FEEDBACK_TRUNCATED_SUFFIX)
    return f"{escaped[:prefix_budget].rstrip()}{_FEEDBACK_TRUNCATED_SUFFIX}"


class InspectAction(BaseModel):
    """Read-only bounded snapshot inspection action (no network access)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["inspect"] = "inspect"
    selector: str | None = None
    text_range: tuple[int, int] | None = None
    doc_index: int = Field(default=0, ge=0)
    xhr_index: int | None = Field(default=None, ge=0)

    @field_validator("doc_index", "xhr_index", mode="before")
    @classmethod
    def _validate_doc_index_not_bool(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("index fields must be integers, not booleans")
        return value

    @field_validator("text_range", mode="before")
    @classmethod
    def _validate_text_range(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, (tuple, list)) or len(value) != 2:
            raise ValueError("text_range must be a (start, end) pair of integers")
        start, end = value
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, int)
            or not isinstance(end, int)
        ):
            raise ValueError("text_range bounds must be integers (not booleans)")
        if start < 0 or end < start:
            raise ValueError(f"text_range must satisfy 0 <= start <= end, got ({start}, {end})")
        return (start, end)


_FIELD_NAME_RE: re.Pattern[str] = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Letters that Unicode does not split into a base letter and a mark.
_PLAIN_LETTERS = str.maketrans({"ı": "i", "ß": "ss", "ø": "o", "Ø": "O", "æ": "ae", "Æ": "Ae"})


def _ascii_field_name(name: str) -> str:
    """``sürüm_adı`` -> ``surum_adi``; a name that still breaks the rule is returned unchanged."""
    decomposed = unicodedata.normalize("NFKD", name.translate(_PLAIN_LETTERS))
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return plain if _FIELD_NAME_RE.fullmatch(plain) else name


class ProposeSpecAction(BaseModel):
    """Propose a candidate SourceSpec; host runs AST, dry-run, and memorization checks in-turn."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["propose_spec"] = "propose_spec"
    record_schema: RecordSchema
    record_key: list[str] = Field(..., min_length=1)
    expectations: Expectations = Field(default_factory=Expectations)
    extractor_code: str = Field(..., min_length=1)
    summary: str = Field(default="", max_length=MAX_SUMMARY_LENGTH)
    promoted_xhr_url: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _plain_field_names(cls, data: Any) -> Any:
        """Models name fields in the user's language; spell those names in ASCII everywhere."""
        if not isinstance(data, dict) or not isinstance(data.get("record_schema"), dict):
            return data
        schema = data["record_schema"]
        fields = schema.get("fields")
        if not isinstance(fields, list):
            return data
        names = [
            field["name"]
            for field in fields
            if isinstance(field, dict) and isinstance(field.get("name"), str)
        ]
        renamed = {name: _ascii_field_name(name) for name in names}
        # Two names that would become one stay as they are and fail validation.
        if all(old == new for old, new in renamed.items()) or len(set(renamed.values())) != len(
            names
        ):
            return data

        def rename(value: Any) -> Any:
            return renamed.get(value, value) if isinstance(value, str) else value

        result = dict(data)
        result["record_schema"] = {
            **schema,
            "fields": [
                {**field, "name": rename(field.get("name"))} if isinstance(field, dict) else field
                for field in fields
            ],
        }
        if isinstance(data.get("record_key"), list):
            result["record_key"] = [rename(item) for item in data["record_key"]]
        if isinstance(data.get("extractor_code"), str):
            code = data["extractor_code"]
            for old, new in renamed.items():
                if old != new:
                    code = re.sub(rf"(?<!\w){re.escape(old)}(?!\w)", new, code)
            result["extractor_code"] = code
        return result

    @field_validator("extractor_code")
    @classmethod
    def _validate_extractor_code_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "extractor_code")


class FinishAction(BaseModel):
    """Complete exploration after a passing propose_spec dry-run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["finish"] = "finish"
    reason: str = Field(..., min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def _validate_reason_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "reason")


class GiveUpAction(BaseModel):
    """Abort exploration cleanly without persisting any partial SourceSpec."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["give_up"] = "give_up"
    reason: str = Field(..., min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def _validate_reason_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "reason")


ExplorerAction = Annotated[
    InspectAction | ProposeSpecAction | FinishAction | GiveUpAction,
    Field(discriminator="action"),
]


class ExplorerActionEnvelope(RootModel[ExplorerAction]):
    """Top-level Pydantic v2 structured-output model wrapping the closed ExplorerAction union."""

    model_config = ConfigDict(frozen=True)


def locked_action_envelope(
    record_schema: RecordSchema, record_key: list[str]
) -> type[ExplorerActionEnvelope]:
    """Envelope for sessions whose schema is locked: the host fills schema and key in itself.

    The model may not change them, so a wrong copy must not cost a turn.
    """
    locked = {"record_schema": record_schema.model_dump(), "record_key": list(record_key)}

    class LockedExplorerActionEnvelope(ExplorerActionEnvelope):
        @model_validator(mode="before")
        @classmethod
        def _fill_in_lock(cls, data: Any) -> Any:
            if isinstance(data, dict) and data.get("action") == "propose_spec":
                return {**data, **locked}
            return data

    return LockedExplorerActionEnvelope


class ExplorerTurnTrace(BaseModel):
    """Compact telemetry trace recorded for a single Explorer Agent turn."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    turn: int = Field(..., ge=1)
    action: ExplorerTraceAction
    target_name: str | None = None
    model: str | None = None
    tokens: int = Field(default=0, ge=0)
    latency_ms: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    succeeded: bool
    detail: str = ""

    @field_validator("turn", "tokens", "latency_ms", mode="before")
    @classmethod
    def _validate_numeric_fields(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class ExplorerOutcome(BaseModel):
    """Terminal result returned by ``ExplorerAgent.explore``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    state: Literal["awaiting_approval", "failed"]
    candidate_spec: SourceSpec | None = None
    preview_records: list[dict[str, Any]] = Field(default_factory=list)
    preview_record_count: int = Field(default=0, ge=0)
    domain_changed: bool = False
    explorer_model: str | None = None
    turns_used: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    duration_s: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    failure_reason: str | None = None
    # A proposal that passed every check in a session that then ran out of turns or budget.
    unfinished_spec: SourceSpec | None = None
    traces: list[ExplorerTurnTrace] = Field(default_factory=list)

    @field_validator(
        "preview_record_count",
        "turns_used",
        "total_tokens",
        "duration_s",
        mode="before",
    )
    @classmethod
    def _validate_numeric_fields(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_state_invariants(self) -> ExplorerOutcome:
        if self.state == "failed":
            if self.candidate_spec is not None:
                raise ValueError("Failed ExplorerOutcome must not contain a candidate_spec")
            if self.preview_records or self.preview_record_count != 0:
                raise ValueError("Failed ExplorerOutcome must not contain preview_records")
            if self.failure_reason is None or not self.failure_reason.strip():
                raise ValueError("Failed ExplorerOutcome requires a non-empty failure_reason")
        else:
            if self.candidate_spec is None:
                raise ValueError("awaiting_approval ExplorerOutcome requires a candidate_spec")
            if self.failure_reason is not None:
                raise ValueError("awaiting_approval ExplorerOutcome must not set failure_reason")
        return self


__all__ = [
    "DEFAULT_EXPLORER_TURN_DEADLINE_S",
    "MAX_AGENT_FEEDBACK_CHARS",
    "MAX_EXPLORER_DEADLINE_S",
    "MAX_EXPLORER_TOTAL_TOKENS",
    "MAX_EXPLORER_TURNS",
    "MAX_PREVIEW_RECORDS",
    "MAX_USER_NOTE_CHARS",
    "ExplorerAction",
    "ExplorerActionEnvelope",
    "ExplorerOutcome",
    "ExplorerTraceAction",
    "ExplorerTurnTrace",
    "FinishAction",
    "GiveUpAction",
    "InspectAction",
    "ProposeSpecAction",
    "sanitize_agent_feedback",
    "sanitize_single_line_summary",
    "sanitize_user_note",
    "locked_action_envelope",
]
