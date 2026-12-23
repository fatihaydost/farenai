"""Tests for LLMRouter models, circuit breaker, reserve-then-settle budget, and guards."""

from __future__ import annotations

import ast
import json
import math
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

from faren.errors import ModelCorrectableError
from faren.llm import (
    AttemptRecord,
    AttemptStatus,
    BudgetExceededError,
    CircuitBreaker,
    CircuitBreakerConfig,
    LLMChainExhaustedError,
    LLMRouterError,
    LLMTruncationError,
    LLMValidationError,
    ModelTarget,
    ProviderKind,
    ResponseFormatMode,
    RoleName,
    RouterConfig,
    RouterResult,
    TokenBudgetTracker,
    estimate_messages_tokens,
    extract_json_payload,
    is_truncated_reason,
    normalize_finish_reason,
)
from faren.llm import guards as llm_guards
from faren.llm import models as llm_models


class _DummyStructuredOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    count: int


def _sample_target(**overrides: Any) -> ModelTarget:
    defaults: dict[str, Any] = {
        "name": "openrouter-primary",
        "provider": "openrouter",
        "model": "meta/muse-ember-1.1:free",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": SecretStr("sk-or-test-secret-value"),
        "extra_body": {"reasoning": {"effort": "low"}},
        "supports_structured_output": True,
        "response_format_mode": "json_object",
        "timeout_s": 30.0,
        "max_tokens": 4096,
    }
    defaults.update(overrides)
    return ModelTarget(**defaults)


def test_model_target_and_router_config_reject_invalid_bounds() -> None:
    # Verify exact contract literals and defaults.
    assert set(get_args(RoleName)) == {"explorer", "repairer", "analyst", "canary"}
    assert set(get_args(ProviderKind)) == {"openai_compat", "openrouter", "fake"}
    assert set(get_args(ResponseFormatMode)) == {"json_object", "json_schema", "prompt_fenced"}
    assert set(get_args(AttemptStatus)) == {
        "ok",
        "rate_limited",
        "rate_limited_local",
        "server_error",
        "timeout",
        "connection_error",
        "provider_error",
        "truncated",
        "validation_error",
        "client_error",
        "circuit_open",
    }

    target = _sample_target()
    assert target.provider == "openrouter"
    assert target.timeout_s == 30.0
    assert target.max_tokens == 4096
    assert target.supports_structured_output is True
    assert target.response_format_mode == "json_object"
    assert target.uses_fenced_fallback is False
    # SecretStr must never expose plaintext in repr/str.
    assert "sk-or-test-secret-value" not in repr(target)
    assert "sk-or-test-secret-value" not in str(target)
    assert target.api_key.get_secret_value() == "sk-or-test-secret-value"

    # Capability flag or prompt_fenced mode activates fenced JSON fallback.
    assert _sample_target(supports_structured_output=False).uses_fenced_fallback is True
    assert _sample_target(response_format_mode="prompt_fenced").uses_fenced_fallback is True

    # Invalid timeout_s bounds (<= 0, non-finite, bool).
    for bad_timeout in (0, 0.0, -1.5, math.nan, math.inf, -math.inf, True, False):
        with pytest.raises(ValidationError):
            _sample_target(timeout_s=bad_timeout)

    # Invalid max_tokens bounds (< 64, bool).
    for bad_max_tokens in (0, -10, 63, True, False):
        with pytest.raises(ValidationError):
            _sample_target(max_tokens=bad_max_tokens)

    # Boundary max_tokens=64 succeeds.
    assert _sample_target(max_tokens=64).max_tokens == 64

    # Invalid blank identifiers, bad base_url, and extra fields on ModelTarget.
    with pytest.raises(ValidationError):
        _sample_target(name="   ")
    with pytest.raises(ValidationError):
        _sample_target(model="")
    with pytest.raises(ValidationError):
        _sample_target(base_url="ftp://invalid.example/v1")
    with pytest.raises(ValidationError):
        _sample_target(base_url="   ")
    with pytest.raises(ValidationError):
        _sample_target(unknown_extra_field="boom")

    # CircuitBreakerConfig validation.
    default_cb = CircuitBreakerConfig()
    assert default_cb.failure_threshold == 2
    assert default_cb.cooldown_seconds == 60.0
    for bad_threshold in (0, -1, True):
        with pytest.raises(ValidationError):
            CircuitBreakerConfig(failure_threshold=bad_threshold)
    for bad_cooldown in (0.0, -5.0, math.nan, math.inf, False):
        with pytest.raises(ValidationError):
            CircuitBreakerConfig(cooldown_seconds=bad_cooldown)
    with pytest.raises(ValidationError):
        CircuitBreakerConfig(extra_field=1)  # type: ignore[call-arg]

    # RouterConfig defaults and invalid bounds (including ADR-002 R2 call_deadline_s).
    cfg = RouterConfig(chains={"repairer": [target]})
    assert cfg.call_deadline_s == 60.0
    assert cfg.pass_backoff_s >= 0.0
    assert cfg.max_self_corrections_per_call >= 0

    for bad_deadline in (0, 0.0, -10.0, math.nan, math.inf, True):
        with pytest.raises(ValidationError):
            RouterConfig(call_deadline_s=bad_deadline)
    for bad_backoff in (-0.1, math.nan, math.inf, True):
        with pytest.raises(ValidationError):
            RouterConfig(pass_backoff_s=bad_backoff)
    for bad_corrections in (-1, True):
        with pytest.raises(ValidationError):
            RouterConfig(max_self_corrections_per_call=bad_corrections)
    with pytest.raises(ValidationError):
        RouterConfig(unexpected="field")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        RouterConfig.model_validate({"chains": {"unknown_role": [target]}})

    # AttemptRecord enforces C5 budget_key (no source_id) and extra="forbid".
    attempt = AttemptRecord(
        role="repairer",
        budget_key="source:src_1",
        target_name="openrouter-primary",
        provider="openrouter",
        model="meta/muse-ember-1.1:free",
        attempt_number=1,
        status="ok",
        latency_ms=125.4,
        prompt_tokens=400,
        completion_tokens=150,
        total_tokens=550,
        reasoning_tokens=40,
        finish_reason="stop",
        http_status=200,
        used_fenced_fallback=False,
        timestamp=datetime(2026, 12, 9, 19, 0, 0, tzinfo=UTC),
    )
    assert AttemptRecord.model_validate_json(attempt.model_dump_json()) == attempt
    with pytest.raises(ValidationError):
        AttemptRecord(
            role="repairer",
            budget_key="source:src_1",
            source_id="src_1",  # type: ignore[call-arg]
            target_name="openrouter-primary",
            provider="openrouter",
            model="meta/muse-ember-1.1:free",
            attempt_number=1,
            status="ok",
        )
    with pytest.raises(ValidationError):
        AttemptRecord(
            role="repairer",
            budget_key="   ",
            target_name="openrouter-primary",
            provider="openrouter",
            model="meta/muse-ember-1.1:free",
            attempt_number=1,
            status="ok",
        )

    # RouterResult[T] generic validation and extra="forbid".
    result = RouterResult[_DummyStructuredOutput](
        parsed=_DummyStructuredOutput(summary="ok", count=3),
        raw_text='{"summary": "ok", "count": 3}',
        role="repairer",
        budget_key="source:src_1",
        target_name="openrouter-primary",
        provider="openrouter",
        model="meta/muse-ember-1.1:free",
        attempts=[attempt],
        used_fenced_fallback=False,
        prompt_tokens=400,
        completion_tokens=150,
        total_tokens=550,
        reasoning_tokens=40,
        total_latency_ms=125.4,
    )
    assert result.parsed.count == 3
    assert len(result.attempts) == 1
    with pytest.raises(ValidationError):
        RouterResult[_DummyStructuredOutput](
            parsed=_DummyStructuredOutput(summary="ok", count=3),
            role="repairer",
            budget_key="source:src_1",
            target_name="openrouter-primary",
            provider="openrouter",
            model="meta/muse-ember-1.1:free",
            rogue="nope",  # type: ignore[call-arg]
        )

    # Error hierarchy & C5 dual inheritance for LLMValidationError.
    assert issubclass(BudgetExceededError, LLMRouterError)
    assert issubclass(LLMTruncationError, LLMRouterError)
    assert issubclass(LLMValidationError, LLMRouterError)
    assert issubclass(LLMValidationError, ModelCorrectableError)
    assert issubclass(LLMChainExhaustedError, LLMRouterError)

    val_err = LLMValidationError("bad schema", raw_text="{broken}")
    assert isinstance(val_err, LLMRouterError)
    assert isinstance(val_err, ModelCorrectableError)
    assert val_err.raw_text == "{broken}"

    exhausted = LLMChainExhaustedError("repairer", [attempt], "all targets failed")
    assert exhausted.role == "repairer"
    assert len(exhausted.attempts) == 1
    assert exhausted.last_error == "all targets failed"

    # C5 & ADR-002 decoupling: faren.llm must NOT import faren.sources, anthropic, aiohttp,
    # langchain, or urllib.request; only openai_transport.py may import the openai/httpx SDKs.
    llm_dir = Path(llm_models.__file__).parent
    assert Path(llm_guards.__file__).parent == llm_dir
    always_forbidden_roots = {"anthropic", "aiohttp", "langchain"}
    sdk_transport_only_roots = {"openai", "httpx", "httpx2"}
    sdk_transport_files = {"openai_transport.py"}
    for py_file in sorted(llm_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        disallowed_roots = (
            always_forbidden_roots
            if py_file.name in sdk_transport_files
            else always_forbidden_roots | sdk_transport_only_roots
        )
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("faren.sources"), (
                        f"{py_file.name} imports {alias.name}"
                    )
                    assert alias.name.split(".")[0] not in disallowed_roots, (
                        f"{py_file.name} imports {alias.name}"
                    )
                    assert alias.name != "urllib.request"
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                assert not node.module.startswith("faren.sources"), (
                    f"{py_file.name} imports from {node.module}"
                )
                assert node.module.split(".")[0] not in disallowed_roots, (
                    f"{py_file.name} imports from {node.module}"
                )
                assert node.module != "urllib.request"


def test_circuit_breaker_trips_at_threshold_opens_immediately_on_permanent_4xx_and_recovers() -> (
    None
):
    now = 100.0

    def fake_clock() -> float:
        return now

    cb = CircuitBreaker(
        CircuitBreakerConfig(failure_threshold=2, cooldown_seconds=60.0),
        clock=fake_clock,
    )

    # Closed initially.
    assert cb.is_open("primary") is False
    assert cb.remaining_cooldown("primary") == 0.0

    # Failure 1 does not trip yet (threshold=2).
    assert cb.record_failure("primary") is False
    assert cb.is_open("primary") is False
    assert cb.remaining_cooldown("primary") == 0.0

    # Failure 2 trips circuit for full cooldown_seconds.
    assert cb.record_failure("primary") is True
    assert cb.is_open("primary") is True
    assert cb.remaining_cooldown("primary") == pytest.approx(60.0)

    # Other keys remain independent.
    assert cb.is_open("secondary") is False

    # Midway through cooldown, still open with accurate remaining_cooldown.
    now = 125.0
    assert cb.is_open("primary") is True
    assert cb.remaining_cooldown("primary") == pytest.approx(35.0)

    # At exact cooldown boundary, circuit permits half-open probe.
    now = 160.0
    assert cb.is_open("primary") is False
    assert cb.remaining_cooldown("primary") == 0.0

    # If the half-open probe fails, circuit re-opens immediately.
    assert cb.record_failure("primary") is True
    assert cb.is_open("primary") is True
    assert cb.remaining_cooldown("primary") == pytest.approx(60.0)

    # After cooldown elapses again, a successful probe resets consecutive failures.
    now = 220.0
    assert cb.is_open("primary") is False
    cb.record_success("primary")
    assert cb.is_open("primary") is False
    assert cb.remaining_cooldown("primary") == 0.0
    # Needs full failure_threshold again to re-trip after recovery.
    assert cb.record_failure("primary") is False
    assert cb.is_open("primary") is False

    # Permanent 401/402/404 opens circuit immediately on a single event (ADR-002 R2).
    now = 300.0
    cb.open_immediately("bad-key-target")
    assert cb.is_open("bad-key-target") is True
    assert cb.remaining_cooldown("bad-key-target") == pytest.approx(60.0)

    # Permanent-open target also permits recovery after cooldown + success.
    now = 360.0
    assert cb.is_open("bad-key-target") is False
    assert cb.remaining_cooldown("bad-key-target") == 0.0
    cb.record_success("bad-key-target")
    assert cb.record_failure("bad-key-target") is False


def test_token_budget_reserve_then_settle_blocks_concurrent_overspend() -> None:
    current_day = date(2026, 12, 9)

    tracker = TokenBudgetTracker(today_fn=lambda: current_day)

    assert tracker.used_today("source:src_1") == 0
    assert tracker.reserved_today("source:src_1") == 0

    # Reserve 600 out of 1000 for source:src_1.
    res1 = tracker.reserve("source:src_1", estimated_tokens=600, daily_limit=1000)
    assert isinstance(res1, str) and len(res1) > 0
    assert tracker.used_today("source:src_1") == 0
    assert tracker.reserved_today("source:src_1") == 600

    # Concurrent reservation of 500 for same key would hit 1100 > 1000 -> blocked!
    with pytest.raises(BudgetExceededError) as exc_info:
        tracker.reserve("source:src_1", estimated_tokens=500, daily_limit=1000)
    assert exc_info.value.budget_key == "source:src_1"
    assert exc_info.value.used == 0
    assert exc_info.value.reserved == 600
    assert exc_info.value.requested == 500
    assert exc_info.value.daily_limit == 1000
    # Failed reservation must not alter reserved_today.
    assert tracker.reserved_today("source:src_1") == 600

    # Separate budget_key="radar:rad_1" is tracked independently.
    radar_res = tracker.reserve("radar:rad_1", estimated_tokens=900, daily_limit=1000)
    assert tracker.reserved_today("radar:rad_1") == 900
    assert tracker.reserved_today("source:src_1") == 600

    # Settling res1 to 100 frees 500 of the 600 estimate so 500 reservation now succeeds.
    settled_first = tracker.settle(res1, actual_tokens=100)
    assert settled_first == 100
    assert tracker.used_today("source:src_1") == 100
    assert tracker.reserved_today("source:src_1") == 0

    # Duplicate settle is idempotent (no double-counting).
    assert tracker.settle(res1, actual_tokens=100) == 0
    assert tracker.used_today("source:src_1") == 100

    res2 = tracker.reserve("source:src_1", estimated_tokens=500, daily_limit=1000)
    assert tracker.reserved_today("source:src_1") == 500

    # Settling to 0 on transport failure releases full reservation cleanly.
    assert tracker.settle(res2, actual_tokens=0) == 0
    assert tracker.used_today("source:src_1") == 100
    assert tracker.reserved_today("source:src_1") == 0

    # Negative actual_tokens is clamped to 0.
    res_neg = tracker.reserve("source:src_1", estimated_tokens=200, daily_limit=1000)
    assert tracker.settle(res_neg, actual_tokens=-42) == 0
    assert tracker.used_today("source:src_1") == 100

    # Reaching exact daily_limit succeeds, then any further reservation (even 0) is blocked.
    res_exact = tracker.reserve("source:src_1", estimated_tokens=900, daily_limit=1000)
    assert tracker.reserved_today("source:src_1") == 900
    with pytest.raises(BudgetExceededError):
        tracker.reserve("source:src_1", estimated_tokens=0, daily_limit=1000)
    tracker.settle(res_exact, actual_tokens=900)
    assert tracker.used_today("source:src_1") == 1000
    with pytest.raises(BudgetExceededError):
        tracker.reserve("source:src_1", estimated_tokens=0, daily_limit=1000)

    # Next UTC day starts fresh; settling prior day's radar reservation credits prior day only.
    current_day = date(2026, 12, 10)
    assert tracker.used_today("source:src_1") == 0
    assert tracker.reserved_today("radar:rad_1") == 0
    assert tracker.settle(radar_res, actual_tokens=250) == 250
    assert tracker.used_today("radar:rad_1") == 0

    # Invalid inputs rejected.
    with pytest.raises(ValueError):
        tracker.reserve("   ", estimated_tokens=10, daily_limit=100)
    with pytest.raises(ValueError):
        tracker.reserve("source:src_1", estimated_tokens=-1, daily_limit=100)
    with pytest.raises(ValueError):
        tracker.reserve("source:src_1", estimated_tokens=True, daily_limit=100)
    with pytest.raises(ValueError):
        tracker.settle("res_any", actual_tokens=True)


def test_truncation_reason_normalizes_openai_and_anthropic() -> None:
    # OpenAI, Anthropic, and gateway truncation tokens normalize to "length" -> True.
    for truncated in ("length", "LENGTH", " max_tokens ", "max_tokens", "model_length"):
        assert normalize_finish_reason(truncated) == "length"
        assert is_truncated_reason(truncated) is True

    # Normal completion tokens and None -> False.
    for normal in ("stop", "STOP", "end_turn", " end_turn ", "stop_sequence"):
        assert normalize_finish_reason(normal) == "stop"
        assert is_truncated_reason(normal) is False

    assert normalize_finish_reason("tool_use") == "tool_calls"
    assert is_truncated_reason("tool_use") is False

    assert normalize_finish_reason("content_filter") == "content_filter"
    assert is_truncated_reason("content_filter") is False

    assert normalize_finish_reason(None) is None
    assert is_truncated_reason(None) is False
    assert normalize_finish_reason("   ") is None
    assert is_truncated_reason("   ") is False

    # Token estimation is deterministic, zero for empty, and monotonically increasing.
    assert estimate_messages_tokens([]) == 0
    short_est = estimate_messages_tokens([{"role": "user", "content": "hi"}])
    long_est = estimate_messages_tokens(
        [
            {"role": "system", "content": "Return strict JSON matching the schema."},
            {"role": "user", "content": "Öğrenci bursu duyuruları " * 40},
        ]
    )
    assert short_est > 0
    assert long_est > short_est


def test_extract_json_payload_handles_raw_fenced_and_prose_wrapped_and_rejects_garbage() -> None:
    # 1. Raw JSON object and array (including BOM and surrounding whitespace).
    raw_obj = '  {"summary": "ok", "count": 2}  '
    assert json.loads(extract_json_payload(raw_obj)) == {"summary": "ok", "count": 2}

    bom_obj = '\ufeff{"summary": "bom", "count": 1}'
    assert json.loads(extract_json_payload(bom_obj)) == {"summary": "bom", "count": 1}

    raw_arr = '[{"id": 1}, {"id": 2}]'
    assert json.loads(extract_json_payload(raw_arr)) == [{"id": 1}, {"id": 2}]

    # 2. Fenced JSON (```json, ```JSON, untagged ```).
    fenced_json = '```json\n{"summary": "fenced", "count": 4}\n```'
    assert json.loads(extract_json_payload(fenced_json)) == {"summary": "fenced", "count": 4}

    fenced_upper = '```JSON\n{"summary": "upper", "count": 5}\n```'
    assert json.loads(extract_json_payload(fenced_upper)) == {"summary": "upper", "count": 5}

    fenced_bare = '```\n{"summary": "bare", "count": 6}\n```'
    assert json.loads(extract_json_payload(fenced_bare)) == {"summary": "bare", "count": 6}

    # 3. Prose-wrapped with fence (including an earlier non-JSON code fence).
    multi_fence = (
        "Here is what broke in Python:\n"
        "```python\n"
        'example = {"not_the_payload": True}\n'
        "```\n"
        "And here is the structured patch:\n"
        "```json\n"
        '{"summary": "fixed", "count": 7}\n'
        "```\n"
        "Let me know if you need more."
    )
    assert json.loads(extract_json_payload(multi_fence)) == {"summary": "fixed", "count": 7}

    # 4. Prose-wrapped WITHOUT fence, including braces/backticks inside JSON strings & citations.
    prose_unwrapped = (
        "Based on note [1] and replacing {old_selector}, here is the output:\n"
        '{"summary": "braces } { and ``` inside string", "count": 8}\n'
        "All done!"
    )
    assert json.loads(extract_json_payload(prose_unwrapped)) == {
        "summary": "braces } { and ``` inside string",
        "count": 8,
    }

    # Fenced JSON containing embedded triple backticks inside a string value.
    fenced_with_backticks = '```json\n{"code": "```markdown```", "ok": true}\n```'
    assert json.loads(extract_json_payload(fenced_with_backticks)) == {
        "code": "```markdown```",
        "ok": True,
    }

    # Prose-wrapped JSON array without any top-level object.
    prose_array = 'Extracted rows: [{"id": "a"}, {"id": "b"}] (end of list)'
    assert json.loads(extract_json_payload(prose_array)) == [{"id": "a"}, {"id": "b"}]

    # Words like NaN/Infinity inside quoted JSON strings remain valid JSON.
    quoted_constants = '{"note": "NaN and Infinity inside quotes are fine"}'
    assert json.loads(extract_json_payload(quoted_constants)) == {
        "note": "NaN and Infinity inside quotes are fine"
    }

    # 5. Garbage, truncated JSON (even with complete nested sub-objects), non-finite JSON,
    # and JSON primitives are rejected.
    garbage_samples = [
        "",
        "   \n\t  ",
        "Sorry, I cannot help with that request.",
        '{"summary": "truncated", "count":',
        '{"summary": "truncated", "nested": {"ok": true}, "trailing": ',
        'Here is the patch:\n{"summary": "cut", "nested": {"ok": true}, "count":',
        '```json\n{"summary": "cut", "nested": {"ok": true}, "count":\n```',
        "```json\n{not: valid json}\n```",
        "{'single': 'quotes'}",
        '{"value": NaN}',
        '{"value": NaN, "nested": {"ok": true}}',
        '{"value": Infinity}',
        "42",
        "true",
        "null",
        '"just a quoted string"',
        "[" * 10_000 + "]" * 10_000,
    ]
    for sample in garbage_samples:
        with pytest.raises(LLMValidationError) as exc_info:
            extract_json_payload(sample)
        assert isinstance(exc_info.value, ModelCorrectableError)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Gemini 2.5 Flash Lite closes the string and one object, then stops.
        ('{"a": {"ops": [{"code": "x = {1: [2]}"}', {"a": {"ops": [{"code": "x = {1: [2]}"}]}}),
        # A closer is missing in the middle: "ops" is never closed before its parent is.
        ('{"a": {"ops": [{"code": "y"}}}', {"a": {"ops": [{"code": "y"}]}}),
        ('```json\n{"a": [1, 2}\n```', {"a": [1, 2]}),
    ],
)
def test_extract_json_payload_adds_missing_closing_brackets(raw: str, expected: object) -> None:
    assert json.loads(extract_json_payload(raw)) == expected


@pytest.mark.parametrize(
    "raw",
    [
        '{"a": {"code": "cut off in the mid',  # inside a string: content is lost, not brackets
        '{"a": [1, 2,',  # a value is missing
        '{"a": ',
    ],
)
def test_extract_json_payload_does_not_invent_lost_content(raw: str) -> None:
    with pytest.raises(LLMValidationError):
        extract_json_payload(raw)
