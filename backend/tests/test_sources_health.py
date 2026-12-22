"""Pure L1 unit tests for the M1 health state machine."""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast, get_args

import pytest

import faren.sources as sources_pkg
from faren.radar.models import HealthState
from faren.sources.empty_streak import should_escalate_empty_streak
from faren.sources.health import (
    DEFAULT_SUSPECT_ESCALATION_THRESHOLD,
    HealthTransition,
    M1RunOutcome,
    compute_next_health,
)

ALL_HEALTH_STATES: tuple[HealthState, ...] = get_args(HealthState)
ALL_OUTCOMES: tuple[M1RunOutcome, ...] = get_args(M1RunOutcome)


@pytest.mark.parametrize(
    "state,count,outcome,exp_state,exp_count,exp_stale,exp_escalate",
    [
        ("healthy", 0, "healthy_run", "healthy", 0, False, False),
        ("healthy", 0, "bulk_rotation", "healthy", 0, False, False),
        ("healthy", 0, "fetch_error", "healthy", 0, False, False),
        ("suspect", 2, "fetch_error", "suspect", 2, True, False),
        ("healthy", 0, "low_record_suspect", "suspect", 1, True, False),
        ("suspect", 1, "extract_error", "suspect", 2, True, False),
        ("suspect", 2, "low_record_suspect", "needs_attention", 3, True, True),
        ("needs_attention", 3, "extract_error", "needs_attention", 4, True, False),
        ("healthy", 0, "key_drift", "needs_attention", 1, True, True),
        ("needs_attention", 1, "key_drift", "needs_attention", 2, True, False),
        ("suspect", 2, "healthy_run", "healthy", 0, False, False),
        ("needs_attention", 3, "healthy_run", "healthy", 0, False, False),
    ],
)
def test_m1_health_transition_table(
    state: HealthState,
    count: int,
    outcome: M1RunOutcome,
    exp_state: HealthState,
    exp_count: int,
    exp_stale: bool,
    exp_escalate: bool,
) -> None:
    result = compute_next_health(state, count, outcome=outcome)

    assert isinstance(result, HealthTransition)
    assert result.previous_state == state
    assert result.next_state == exp_state
    assert result.next_consecutive_suspect == exp_count
    assert result.is_stale is exp_stale
    assert result.state_changed is (exp_state != state)
    assert result.emit_escalation_event is exp_escalate
    assert isinstance(result.reason, str)
    assert result.reason.strip() != ""


@pytest.mark.parametrize(
    "state,count,outcome,exp_state,exp_count,exp_stale,exp_escalate",
    [
        ("healthy", 0, "extract_error", "suspect", 1, True, False),
        ("suspect", 1, "low_record_suspect", "suspect", 2, True, False),
        ("suspect", 2, "extract_error", "needs_attention", 3, True, True),
        ("needs_attention", 3, "low_record_suspect", "needs_attention", 4, True, False),
        ("needs_attention", 3, "fetch_error", "needs_attention", 3, True, False),
        ("needs_attention", 1, "extract_error", "needs_attention", 2, True, False),
        ("needs_attention", 1, "low_record_suspect", "needs_attention", 2, True, False),
        ("needs_attention", 0, "extract_error", "needs_attention", 1, True, False),
        ("suspect", 2, "key_drift", "needs_attention", 3, True, True),
        ("suspect", 2, "bulk_rotation", "healthy", 0, False, False),
        ("needs_attention", 3, "bulk_rotation", "healthy", 0, False, False),
        ("healthy", 2, "healthy_run", "healthy", 0, False, False),
        ("healthy", 2, "bulk_rotation", "healthy", 0, False, False),
    ],
)
def test_extended_m1_transitions_and_sticky_needs_attention(
    state: HealthState,
    count: int,
    outcome: M1RunOutcome,
    exp_state: HealthState,
    exp_count: int,
    exp_stale: bool,
    exp_escalate: bool,
) -> None:
    result = compute_next_health(state, count, outcome=outcome)

    assert result.previous_state == state
    assert result.next_state == exp_state
    assert result.next_consecutive_suspect == exp_count
    assert result.is_stale is exp_stale
    assert result.state_changed is (exp_state != state)
    assert result.emit_escalation_event is exp_escalate
    assert result.reason.strip() != ""


def test_custom_suspect_escalation_thresholds() -> None:
    # Threshold = 1 escalates immediately on the first suspect run
    t1_low = compute_next_health(
        "healthy", 0, outcome="low_record_suspect", suspect_escalation_threshold=1
    )
    assert t1_low.next_state == "needs_attention"
    assert t1_low.next_consecutive_suspect == 1
    assert t1_low.is_stale is True
    assert t1_low.state_changed is True
    assert t1_low.emit_escalation_event is True

    t1_ext = compute_next_health(
        "healthy", 0, outcome="extract_error", suspect_escalation_threshold=1
    )
    assert t1_ext.next_state == "needs_attention"
    assert t1_ext.next_consecutive_suspect == 1
    assert t1_ext.emit_escalation_event is True

    # Already in needs_attention with threshold=1 never floods escalation events
    t1_repeat = compute_next_health(
        "needs_attention", 1, outcome="extract_error", suspect_escalation_threshold=1
    )
    assert t1_repeat.next_state == "needs_attention"
    assert t1_repeat.next_consecutive_suspect == 2
    assert t1_repeat.state_changed is False
    assert t1_repeat.emit_escalation_event is False

    # Threshold = 5 keeps suspect until count reaches 5
    t5_before = compute_next_health(
        "suspect", 3, outcome="low_record_suspect", suspect_escalation_threshold=5
    )
    assert t5_before.next_state == "suspect"
    assert t5_before.next_consecutive_suspect == 4
    assert t5_before.state_changed is False
    assert t5_before.emit_escalation_event is False

    t5_at = compute_next_health(
        "suspect", 4, outcome="extract_error", suspect_escalation_threshold=5
    )
    assert t5_at.next_state == "needs_attention"
    assert t5_at.next_consecutive_suspect == 5
    assert t5_at.state_changed is True
    assert t5_at.emit_escalation_event is True

    # key_drift escalates immediately regardless of high threshold
    t5_drift = compute_next_health(
        "healthy", 0, outcome="key_drift", suspect_escalation_threshold=5
    )
    assert t5_drift.next_state == "needs_attention"
    assert t5_drift.next_consecutive_suspect == 1
    assert t5_drift.emit_escalation_event is True

    # suspect with count already >= threshold still escalates cleanly
    t_over = compute_next_health(
        "suspect", 5, outcome="extract_error", suspect_escalation_threshold=3
    )
    assert t_over.next_state == "needs_attention"
    assert t_over.next_consecutive_suspect == 6
    assert t_over.state_changed is True
    assert t_over.emit_escalation_event is True

    # Raising threshold while already needs_attention must NOT downgrade to suspect on error
    t_sticky = compute_next_health(
        "needs_attention", 3, outcome="extract_error", suspect_escalation_threshold=10
    )
    assert t_sticky.next_state == "needs_attention"
    assert t_sticky.next_consecutive_suspect == 4
    assert t_sticky.state_changed is False
    assert t_sticky.emit_escalation_event is False


def test_multistep_outage_fetch_interleaving_and_recovery_sequences() -> None:
    # Sequence A: suspect buildup with interleaved fetch_error -> N=3 escalation -> recovery
    steps_a: list[tuple[M1RunOutcome, HealthState, int, bool, bool, bool]] = [
        ("low_record_suspect", "suspect", 1, True, True, False),
        ("fetch_error", "suspect", 1, True, False, False),
        ("extract_error", "suspect", 2, True, False, False),
        ("fetch_error", "suspect", 2, True, False, False),
        ("low_record_suspect", "needs_attention", 3, True, True, True),
        ("fetch_error", "needs_attention", 3, True, False, False),
        ("extract_error", "needs_attention", 4, True, False, False),
        ("healthy_run", "healthy", 0, False, True, False),
        ("low_record_suspect", "suspect", 1, True, True, False),
    ]
    state: HealthState = "healthy"
    count = 0
    for outcome, exp_state, exp_count, exp_stale, exp_changed, exp_escalate in steps_a:
        transition = compute_next_health(state, count, outcome=outcome)
        assert transition.previous_state == state
        assert transition.next_state == exp_state
        assert transition.next_consecutive_suspect == exp_count
        assert transition.is_stale is exp_stale
        assert transition.state_changed is exp_changed
        assert transition.emit_escalation_event is exp_escalate
        state = transition.next_state
        count = transition.next_consecutive_suspect

    # Sequence B: key_drift followed by mixed failures emits <= 1 escalation until bulk_rotation
    steps_b: list[tuple[M1RunOutcome, HealthState, int, bool]] = [
        ("key_drift", "needs_attention", 1, True),
        ("key_drift", "needs_attention", 2, False),
        ("extract_error", "needs_attention", 3, False),
        ("low_record_suspect", "needs_attention", 4, False),
        ("fetch_error", "needs_attention", 4, False),
        ("bulk_rotation", "healthy", 0, False),
        ("key_drift", "needs_attention", 1, True),
    ]
    state = "healthy"
    count = 0
    escalations = 0
    for outcome, exp_state, exp_count, exp_escalate in steps_b:
        transition = compute_next_health(state, count, outcome=outcome)
        assert transition.next_state == exp_state
        assert transition.next_consecutive_suspect == exp_count
        assert transition.emit_escalation_event is exp_escalate
        if transition.emit_escalation_event:
            escalations += 1
        state = transition.next_state
        count = transition.next_consecutive_suspect
    assert escalations == 2  # Exactly one per distinct outage episode

    # Sequence C: recovery before threshold resets consecutive suspect counter
    t1 = compute_next_health("healthy", 0, outcome="extract_error")
    t2 = compute_next_health(t1.next_state, t1.next_consecutive_suspect, outcome="extract_error")
    t3 = compute_next_health(t2.next_state, t2.next_consecutive_suspect, outcome="healthy_run")
    t4 = compute_next_health(
        t3.next_state, t3.next_consecutive_suspect, outcome="low_record_suspect"
    )
    assert t2.next_state == "suspect" and t2.next_consecutive_suspect == 2
    assert t3.next_state == "healthy" and t3.next_consecutive_suspect == 0
    assert t4.next_state == "suspect" and t4.next_consecutive_suspect == 1
    assert t4.emit_escalation_event is False


@pytest.mark.parametrize("state", ["confirmed_drift", "repairing", "probation"])
def test_non_m1_health_states_handled_deterministically(state: HealthState) -> None:
    # fetch_error preserves exact non-M1 state and counter
    t_fetch = compute_next_health(state, 2, outcome="fetch_error")
    assert t_fetch.previous_state == state
    assert t_fetch.next_state == state
    assert t_fetch.next_consecutive_suspect == 2
    assert t_fetch.is_stale is True
    assert t_fetch.state_changed is False
    assert t_fetch.emit_escalation_event is False

    # healthy_run / bulk_rotation / empty_ok / count_ok recover any state back to healthy
    for ok_outcome in ("healthy_run", "bulk_rotation", "empty_ok", "count_ok"):
        t_ok = compute_next_health(state, 2, outcome=ok_outcome)
        assert t_ok.next_state == "healthy"
        assert t_ok.next_consecutive_suspect == 0
        assert t_ok.is_stale is False
        assert t_ok.state_changed is True
        assert t_ok.emit_escalation_event is False

    # key_drift escalates immediately to needs_attention with incident emission
    t_drift = compute_next_health(state, 1, outcome="key_drift")
    assert t_drift.next_state == "needs_attention"
    assert t_drift.next_consecutive_suspect == 2
    assert t_drift.is_stale is True
    assert t_drift.state_changed is True
    assert t_drift.emit_escalation_event is True

    # C5(e): confirmed_drift and repairing NEVER regress to suspect on extract/low-count;
    # probation transitions normally to suspect (below threshold) or needs_attention (at threshold).
    t_sub = compute_next_health(state, 1, outcome="extract_error", suspect_escalation_threshold=3)
    if state in ("confirmed_drift", "repairing"):
        assert t_sub.next_state == state
        assert t_sub.next_consecutive_suspect == 1
        assert t_sub.is_stale is True
        assert t_sub.state_changed is False
        assert t_sub.emit_escalation_event is False
    else:
        assert t_sub.next_state == "suspect"
        assert t_sub.next_consecutive_suspect == 2
        assert t_sub.is_stale is True
        assert t_sub.state_changed is True
        assert t_sub.emit_escalation_event is False

    t_esc = compute_next_health(
        state, 2, outcome="low_record_suspect", suspect_escalation_threshold=3
    )
    if state in ("confirmed_drift", "repairing"):
        assert t_esc.next_state == state
        assert t_esc.next_consecutive_suspect == 2
        assert t_esc.is_stale is True
        assert t_esc.state_changed is False
        assert t_esc.emit_escalation_event is False
    else:
        assert t_esc.next_state == "needs_attention"
        assert t_esc.next_consecutive_suspect == 3
        assert t_esc.is_stale is True
        assert t_esc.state_changed is True
        assert t_esc.emit_escalation_event is True


def test_compute_next_health_m4a2_states_and_never_regresses_to_suspect() -> None:
    # confirmed_drift from healthy/suspect/probation -> confirmed_drift (no incident yet)
    drift_sources: tuple[HealthState, ...] = ("healthy", "suspect", "probation")
    for src_state in drift_sources:
        t = compute_next_health(src_state, 1, outcome="confirmed_drift")
        assert t.next_state == "confirmed_drift"
        assert t.next_consecutive_suspect == 2
        assert t.is_stale is True
        assert t.state_changed is True
        assert t.emit_escalation_event is False

    # confirmed_drift while already confirmed_drift or repairing preserves exact state and counter
    locked_states: tuple[HealthState, ...] = ("confirmed_drift", "repairing")
    for locked_state in locked_states:
        t = compute_next_health(locked_state, 2, outcome="confirmed_drift")
        assert t.next_state == locked_state
        assert t.next_consecutive_suspect == 2
        assert t.state_changed is False
        assert t.emit_escalation_event is False
        soft_outcomes: tuple[M1RunOutcome, ...] = ("extract_error", "low_record_suspect")
        for soft_err in soft_outcomes:
            t_err = compute_next_health(locked_state, 0, outcome=soft_err)
            assert t_err.next_state == locked_state
            assert t_err.next_consecutive_suspect == 0

    # confirmed_drift when already needs_attention stays needs_attention without duplicate incident
    t_na = compute_next_health("needs_attention", 2, outcome="confirmed_drift")
    assert t_na.next_state == "needs_attention"
    assert t_na.next_consecutive_suspect == 3
    assert t_na.emit_escalation_event is False

    # repair_exhausted escalates to needs_attention with incident unless already needs_attention
    exhaust_sources: tuple[HealthState, ...] = (
        "healthy",
        "suspect",
        "confirmed_drift",
        "repairing",
        "probation",
    )
    for src_state in exhaust_sources:
        t_ex = compute_next_health(src_state, 1, outcome="repair_exhausted")
        assert t_ex.next_state == "needs_attention"
        assert t_ex.next_consecutive_suspect == 2
        assert t_ex.emit_escalation_event is True
    t_ex_na = compute_next_health("needs_attention", 2, outcome="repair_exhausted")
    assert t_ex_na.next_state == "needs_attention"
    assert t_ex_na.emit_escalation_event is False

    # empty_ok and count_ok both recover cleanly to healthy and reset consecutive_suspect_runs
    ok_outcomes: tuple[M1RunOutcome, ...] = ("empty_ok", "count_ok")
    recovery_sources: tuple[HealthState, ...] = (
        "suspect",
        "probation",
        "needs_attention",
        "confirmed_drift",
    )
    for ok_outcome in ok_outcomes:
        for src_state in recovery_sources:
            t_rec = compute_next_health(src_state, 3, outcome=ok_outcome)
            assert t_rec.next_state == "healthy"
            assert t_rec.next_consecutive_suspect == 0
            assert t_rec.is_stale is False
            assert t_rec.emit_escalation_event is False


def test_universal_invariants_across_full_state_outcome_grid() -> None:
    for state in ALL_HEALTH_STATES:
        for outcome in ALL_OUTCOMES:
            for count in (0, 1, 2, 3, 5):
                for threshold in (1, 3, 5):
                    t = compute_next_health(
                        state,
                        count,
                        outcome=outcome,
                        suspect_escalation_threshold=threshold,
                    )
                    assert t.previous_state == state
                    assert t.is_stale is (t.next_state != "healthy")
                    assert t.state_changed is (t.next_state != state)
                    assert t.next_consecutive_suspect >= 0
                    assert t.reason.strip() != ""
                    assert t.emit_escalation_event is (
                        state != "needs_attention" and t.next_state == "needs_attention"
                    )
                    if outcome == "fetch_error":
                        assert t.next_state == state
                        assert t.next_consecutive_suspect == count
                        assert t.state_changed is False
                        assert t.emit_escalation_event is False
                    elif outcome in ("healthy_run", "bulk_rotation", "empty_ok", "count_ok"):
                        assert t.next_state == "healthy"
                        assert t.next_consecutive_suspect == 0
                        assert t.is_stale is False
                        assert t.emit_escalation_event is False
                    elif state in ("confirmed_drift", "repairing") and outcome in (
                        "confirmed_drift",
                        "extract_error",
                        "low_record_suspect",
                    ):
                        assert t.next_state == state
                        assert t.next_consecutive_suspect == count
                        assert t.state_changed is False
                        assert t.emit_escalation_event is False
                    else:
                        assert t.next_consecutive_suspect == count + 1
                        if state == "needs_attention":
                            assert t.next_state == "needs_attention"
                            assert t.emit_escalation_event is False


def test_input_validation_and_keyword_only_signature() -> None:
    # Negative consecutive_suspect_runs
    for bad_count in (-1, -100):
        with pytest.raises(ValueError, match="consecutive_suspect_runs"):
            compute_next_health("healthy", bad_count, outcome="healthy_run")

    # Bool or non-int consecutive_suspect_runs
    for bad_type_count in (True, False, 1.0, "1", None):
        with pytest.raises(TypeError, match="consecutive_suspect_runs"):
            compute_next_health("healthy", cast(Any, bad_type_count), outcome="healthy_run")

    # Invalid suspect_escalation_threshold values (< 1)
    for bad_threshold in (0, -1, -3):
        with pytest.raises(ValueError, match="suspect_escalation_threshold"):
            compute_next_health(
                "healthy",
                0,
                outcome="healthy_run",
                suspect_escalation_threshold=bad_threshold,
            )

    # Bool or non-int suspect_escalation_threshold
    for bad_type_threshold in (True, False, 3.0, "3", None):
        with pytest.raises(TypeError, match="suspect_escalation_threshold"):
            compute_next_health(
                "healthy",
                0,
                outcome="healthy_run",
                suspect_escalation_threshold=cast(Any, bad_type_threshold),
            )

    # Invalid current_state strings and non-strings
    for bad_state in ("", " ", "broken", "HEALTHY", "stale"):
        with pytest.raises(ValueError, match="current_state"):
            compute_next_health(cast(Any, bad_state), 0, outcome="healthy_run")

    for bad_state_type in (None, 123, True):
        with pytest.raises(TypeError, match="current_state"):
            compute_next_health(cast(Any, bad_state_type), 0, outcome="healthy_run")

    # Invalid outcome strings and non-strings
    for bad_outcome in ("", " ", "clean", "ok", "HEALTHY_RUN"):
        with pytest.raises(ValueError, match="outcome"):
            compute_next_health("healthy", 0, outcome=cast(Any, bad_outcome))

    for bad_outcome_type in (None, 123, False):
        with pytest.raises(TypeError, match="outcome"):
            compute_next_health("healthy", 0, outcome=cast(Any, bad_outcome_type))

    # outcome and suspect_escalation_threshold must be keyword-only
    with pytest.raises(TypeError):
        cast(Any, compute_next_health)("healthy", 0, "healthy_run")


def test_health_transition_is_frozen_and_slotted_and_package_reexports() -> None:
    assert DEFAULT_SUSPECT_ESCALATION_THRESHOLD == 3
    assert sources_pkg.DEFAULT_SUSPECT_ESCALATION_THRESHOLD == 3
    assert sources_pkg.HealthTransition is HealthTransition
    assert sources_pkg.M1RunOutcome == M1RunOutcome
    assert sources_pkg.compute_next_health is compute_next_health

    transition = compute_next_health("healthy", 0, outcome="low_record_suspect")
    assert not hasattr(transition, "__dict__")
    with pytest.raises(FrozenInstanceError):
        cast(Any, transition).next_state = "healthy"
    with pytest.raises((AttributeError, TypeError)):
        cast(Any, transition).extra_field = "disallowed"


def test_health_module_is_pure_with_zero_io_or_forbidden_imports() -> None:
    health_path = Path(__file__).resolve().parents[1] / "faren" / "sources" / "health.py"
    source = health_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(health_path))

    imported_roots: set[str] = set()
    imported_full: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_full.add(alias.name)
                imported_roots.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_full.add(node.module)
            imported_roots.add(node.module.split(".", 1)[0])

    forbidden_roots = {
        "openai",
        "anthropic",
        "httpx",
        "sqlite3",
        "os",
        "pathlib",
        "io",
        "subprocess",
        "socket",
        "asyncio",
        "datetime",
        "time",
    }
    assert imported_roots.isdisjoint(forbidden_roots), (
        f"Forbidden imports found in health.py: {sorted(imported_roots & forbidden_roots)}"
    )
    forbidden_prefixes = (
        "faren.api",
        "faren.storage",
        "faren.fetch",
        "faren.sandbox",
        "faren.llm",
    )
    for mod in imported_full:
        assert not mod.startswith(forbidden_prefixes), (
            f"Forbidden domain import in health.py: {mod}"
        )


_NOW_STREAK = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("empty_for", "expected"),
    [(timedelta(hours=73), True), (timedelta(hours=72), True), (timedelta(hours=71), False)],
)
def test_empty_streak_escalates_only_after_the_window(empty_for: timedelta, expected: bool) -> None:
    assert (
        should_escalate_empty_streak(empty_since=_NOW_STREAK - empty_for, now=_NOW_STREAK)
        is expected
    )


def test_empty_streak_without_start_never_escalates() -> None:
    assert should_escalate_empty_streak(empty_since=None, now=_NOW_STREAK) is False


def test_empty_streak_outcome_escalates_once() -> None:
    first = compute_next_health("healthy", 0, outcome="empty_streak")
    assert (first.next_state, first.emit_escalation_event) == ("needs_attention", True)
    second = compute_next_health("needs_attention", 1, outcome="empty_streak")
    assert (second.next_state, second.emit_escalation_event) == ("needs_attention", False)
