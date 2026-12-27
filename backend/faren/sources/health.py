"""Pure L1 health state machine with M1 N=3 escalation and M4a-2 self-healing states (C5(e))."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, get_args

from faren.radar.models import HealthState

DEFAULT_SUSPECT_ESCALATION_THRESHOLD: int = 3

M1RunOutcome = Literal[
    "healthy_run",
    "fetch_error",
    "extract_error",
    "low_record_suspect",
    "key_drift",
    "bulk_rotation",
    "confirmed_drift",
    "empty_ok",
    "count_ok",
    "repair_exhausted",
    "empty_streak",
    "empty_held",
]
HealthRunOutcome = M1RunOutcome

_VALID_HEALTH_STATES: frozenset[str] = frozenset(get_args(HealthState))
_VALID_OUTCOMES: frozenset[str] = frozenset(get_args(M1RunOutcome))


@dataclass(frozen=True, slots=True)
class HealthTransition:
    """Immutable deterministic result of a single M1 source health transition."""

    previous_state: HealthState
    next_state: HealthState
    next_consecutive_suspect: int
    is_stale: bool
    state_changed: bool
    emit_escalation_event: bool
    reason: str


def _validate_int_bound(value: object, field_name: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an int (not bool), got {type(value).__name__}")
    if value < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}, got {value!r}")
    return value


def _validate_literal_str(value: object, valid_values: frozenset[str], field_name: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a str, got {type(value).__name__}")
    if value not in valid_values:
        allowed = ", ".join(sorted(valid_values))
        raise ValueError(f"Invalid {field_name} {value!r}; expected one of: {allowed}")


def _build_transition(
    previous_state: HealthState,
    next_state: HealthState,
    next_consecutive_suspect: int,
    *,
    emit_escalation_event: bool,
    reason: str,
) -> HealthTransition:
    return HealthTransition(
        previous_state=previous_state,
        next_state=next_state,
        next_consecutive_suspect=next_consecutive_suspect,
        is_stale=next_state != "healthy",
        state_changed=next_state != previous_state,
        emit_escalation_event=emit_escalation_event,
        reason=reason,
    )


def compute_next_health(
    current_state: HealthState,
    consecutive_suspect_runs: int,
    *,
    outcome: M1RunOutcome,
    suspect_escalation_threshold: int = DEFAULT_SUSPECT_ESCALATION_THRESHOLD,
) -> HealthTransition:
    """Compute the next M1 source health state purely in memory.

    Transition rules (architecture spec §3.6, M1 subset):
    - ``is_stale`` is always ``next_state != "healthy"``.
    - ``state_changed`` is always ``next_state != current_state``.
    - ``fetch_error``: preserves ``current_state`` and ``consecutive_suspect_runs`` unchanged
      (``emit_escalation_event=False``; transport failures never trigger drift).
    - ``healthy_run`` or ``bulk_rotation``: transitions any state to ``"healthy"``, resets
      ``next_consecutive_suspect`` to ``0``, and sets ``emit_escalation_event=False``
      (explicit M1 recovery path out of ``suspect`` and ``needs_attention``).
    - ``key_drift``: immediately transitions to ``"needs_attention"``, increments the consecutive
      suspect count, and sets ``emit_escalation_event = (current_state != "needs_attention")``
      so repeated broken runs never flood incidents.
    - ``empty_streak``: same escalation for a once-populated source that stayed empty too long.
    - ``empty_held``: an empty page that is not believed yet; lands in ``"suspect"`` and never
      escalates (records stay until the emptiness is confirmed).
    - ``extract_error`` or ``low_record_suspect``: increments the consecutive suspect count;
      if ``current_state == "needs_attention"`` or ``next_count >= suspect_escalation_threshold``,
      lands in ``"needs_attention"`` with
      ``emit_escalation_event = (current_state != "needs_attention")``
      (preserving monotonic ``needs_attention`` stickiness until a healthy recovery run);
      otherwise transitions to ``"suspect"`` with ``emit_escalation_event=False``.
    """
    _validate_literal_str(current_state, _VALID_HEALTH_STATES, "current_state")
    validated_count = _validate_int_bound(
        consecutive_suspect_runs, "consecutive_suspect_runs", minimum=0
    )
    _validate_literal_str(outcome, _VALID_OUTCOMES, "outcome")
    validated_threshold = _validate_int_bound(
        suspect_escalation_threshold, "suspect_escalation_threshold", minimum=1
    )

    if outcome == "fetch_error":
        return _build_transition(
            previous_state=current_state,
            next_state=current_state,
            next_consecutive_suspect=validated_count,
            emit_escalation_event=False,
            reason="fetch_error_state_preserved",
        )

    if outcome in ("healthy_run", "bulk_rotation", "empty_ok", "count_ok"):
        reason = (
            f"recovered_from_{current_state}_via_{outcome}"
            if current_state != "healthy"
            else f"{outcome}_ok"
        )
        return _build_transition(
            previous_state=current_state,
            next_state="healthy",
            next_consecutive_suspect=0,
            emit_escalation_event=False,
            reason=reason,
        )

    if outcome == "confirmed_drift":
        if current_state in ("confirmed_drift", "repairing"):
            return _build_transition(
                previous_state=current_state,
                next_state=current_state,
                next_consecutive_suspect=validated_count,
                emit_escalation_event=False,
                reason=f"confirmed_drift_preserved_{current_state}",
            )
        if current_state == "needs_attention":
            return _build_transition(
                previous_state=current_state,
                next_state="needs_attention",
                next_consecutive_suspect=validated_count + 1,
                emit_escalation_event=False,
                reason="confirmed_drift_already_needs_attention",
            )
        return _build_transition(
            previous_state=current_state,
            next_state="confirmed_drift",
            next_consecutive_suspect=validated_count + 1,
            emit_escalation_event=False,
            reason=f"confirmed_drift_from_{current_state}",
        )

    next_count = validated_count + 1

    if outcome == "repair_exhausted":
        escalated = current_state != "needs_attention"
        reason = (
            "repair_exhausted_escalated_to_needs_attention"
            if escalated
            else "repair_exhausted_already_needs_attention"
        )
        return _build_transition(
            previous_state=current_state,
            next_state="needs_attention",
            next_consecutive_suspect=next_count,
            emit_escalation_event=escalated,
            reason=reason,
        )

    if outcome in ("key_drift", "empty_streak"):
        escalated = current_state != "needs_attention"
        reason = (
            f"{outcome}_escalated_to_needs_attention"
            if escalated
            else f"{outcome}_already_needs_attention"
        )
        return _build_transition(
            previous_state=current_state,
            next_state="needs_attention",
            next_consecutive_suspect=next_count,
            emit_escalation_event=escalated,
            reason=reason,
        )

    if outcome == "empty_held":
        sticky = current_state in ("needs_attention", "confirmed_drift", "repairing")
        return _build_transition(
            previous_state=current_state,
            next_state=current_state if sticky else "suspect",
            next_consecutive_suspect=next_count,
            emit_escalation_event=False,
            reason=f"empty_held_{next_count}",
        )

    # C5(e): confirmed_drift and repairing MUST NOT accidentally regress to suspect.
    if current_state in ("confirmed_drift", "repairing"):
        return _build_transition(
            previous_state=current_state,
            next_state=current_state,
            next_consecutive_suspect=validated_count,
            emit_escalation_event=False,
            reason=f"{outcome}_preserved_{current_state}",
        )

    if current_state == "needs_attention" or next_count >= validated_threshold:
        escalated = current_state != "needs_attention"
        reason = (
            f"{outcome}_escalated_to_needs_attention_at_{next_count}_of_{validated_threshold}"
            if escalated
            else f"{outcome}_persisted_needs_attention_at_{next_count}"
        )
        return _build_transition(
            previous_state=current_state,
            next_state="needs_attention",
            next_consecutive_suspect=next_count,
            emit_escalation_event=escalated,
            reason=reason,
        )

    return _build_transition(
        previous_state=current_state,
        next_state="suspect",
        next_consecutive_suspect=next_count,
        emit_escalation_event=False,
        reason=f"{outcome}_suspect_{next_count}_of_{validated_threshold}",
    )


__all__ = [
    "DEFAULT_SUSPECT_ESCALATION_THRESHOLD",
    "HealthRunOutcome",
    "HealthTransition",
    "M1RunOutcome",
    "compute_next_health",
]
