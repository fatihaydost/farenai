"""Tests for LLMRouter engine and deterministic FakeLLM transport (ADR-002 R1/R2/R5, C5)."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from faren.agent.canary import CanaryExtractionResponse
from faren.agent.explorer import ExplorerActionEnvelope
from faren.agent.health_canary import HealthCanaryVerdict
from faren.agent.repairer import RepairActionEnvelope
from faren.llm.fake import FakeInvocation, FakeLLM, FakeScriptedStep
from faren.llm.guards import TokenBudgetTracker, estimate_messages_tokens
from faren.llm.models import (
    BudgetExceededError,
    CircuitBreakerConfig,
    LLMChainExhaustedError,
    LLMTruncationError,
    ModelTarget,
    ProviderKind,
    ResponseFormatMode,
    RouterConfig,
    RouterResult,
)
from faren.llm.router import (
    LLMRouter,
    LLMTransport,
    RawLLMOutcome,
    TransportConnectionError,
    TransportProviderError,
    TransportRateLimitError,
    TransportStatusError,
    TransportTimeoutError,
    _build_response_format,
)
from faren.sources.patch import PatchSyntaxError


class _SampleOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    count: int


def _make_target(
    name: str,
    *,
    provider: ProviderKind = "fake",
    model: str | None = None,
    supports_structured_output: bool = True,
    response_format_mode: ResponseFormatMode = "json_object",
    timeout_s: float = 30.0,
    max_tokens: int = 1024,
) -> ModelTarget:
    return ModelTarget(
        name=name,
        provider=provider,
        model=model or f"fake/{name}",
        supports_structured_output=supports_structured_output,
        response_format_mode=response_format_mode,
        timeout_s=timeout_s,
        max_tokens=max_tokens,
    )


def _ok_outcome(
    summary: str = "ok",
    count: int = 1,
    *,
    finish_reason: str | None = "stop",
    prompt_tokens: int = 100,
    completion_tokens: int = 40,
    total_tokens: int | None = None,
    reasoning_tokens: int = 0,
) -> RawLLMOutcome:
    resolved_total = prompt_tokens + completion_tokens if total_tokens is None else total_tokens
    return RawLLMOutcome(
        text=json.dumps({"summary": summary, "count": count}),
        finish_reason=finish_reason,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=resolved_total,
        reasoning_tokens=reasoning_tokens,
    )


async def test_429_primary_fails_over_deterministically_to_secondary_without_network() -> None:
    primary = _make_target("primary", provider="openrouter", model="meta/muse-ember-1.1:free")
    secondary = _make_target("secondary", provider="openrouter", model="nvidia/nemotron:free")
    config = RouterConfig(
        chains={"repairer": [primary, secondary]},
        pass_backoff_s=0.05,
    )
    fake = FakeLLM(
        responses={
            "primary": [TransportRateLimitError("HTTP 429 upstream saturated")],
            "secondary": [
                _ok_outcome(
                    summary="recovered",
                    count=2,
                    prompt_tokens=120,
                    completion_tokens=30,
                    total_tokens=150,
                    reasoning_tokens=12,
                )
            ],
        }
    )
    assert isinstance(fake, LLMTransport)

    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    budget = TokenBudgetTracker()
    router = LLMRouter(config, fake, budget_tracker=budget, sleep_fn=fake_sleep)

    original_messages = [{"role": "user", "content": "Repair selector"}]
    messages_snapshot = [dict(m) for m in original_messages]

    result = await router.complete_structured(
        role="repairer",
        messages=original_messages,
        response_model=_SampleOutput,
        budget_key="source:src_429",
        daily_token_budget=10_000,
    )

    assert isinstance(result, RouterResult)
    assert result.parsed == _SampleOutput(summary="recovered", count=2)
    assert result.role == "repairer"
    assert result.budget_key == "source:src_429"
    assert result.target_name == "secondary"
    assert result.provider == "openrouter"
    assert result.model == "nvidia/nemotron:free"
    assert result.used_fenced_fallback is False
    assert result.prompt_tokens == 120
    assert result.completion_tokens == 30
    assert result.total_tokens == 150
    assert result.reasoning_tokens == 12

    # Immediate pass-1 failover with zero sleep and exact 2 transport invocations.
    assert sleep_calls == []
    assert fake.call_count == 2
    assert len(result.attempts) == 2
    assert result.attempts[0].target_name == "primary"
    assert result.attempts[0].status == "rate_limited"
    assert result.attempts[0].http_status == 429
    assert result.attempts[0].attempt_number == 1
    assert result.attempts[1].target_name == "secondary"
    assert result.attempts[1].status == "ok"
    assert result.attempts[1].http_status == 200
    assert result.attempts[1].attempt_number == 2

    # Budget settled conservatively (primary 429 settles to estimated_prompt_tokens per R7b + 150)
    # and caller messages untouched.
    expected_prompt_tokens = estimate_messages_tokens(original_messages)
    assert budget.used_today("source:src_429") == 150 + expected_prompt_tokens
    assert budget.reserved_today("source:src_429") == 0
    assert original_messages == messages_snapshot


async def test_provider_error_empty_choices_or_200_error_body_fails_over_and_logs_status() -> None:
    gw_empty = _make_target("gw-empty")
    gw_body_err = _make_target("gw-body-err")
    healthy = _make_target("healthy")
    config = RouterConfig(
        chains={"explorer": [gw_empty, gw_body_err, healthy]},
        circuit_breaker=CircuitBreakerConfig(failure_threshold=2, cooldown_seconds=60.0),
    )
    fake = FakeLLM(
        responses={
            "gw-empty": [
                TransportProviderError("HTTP 200 response had empty choices", status_code=200),
                TransportProviderError("HTTP 200 response had empty choices (2)", status_code=200),
            ],
            "gw-body-err": [
                RawLLMOutcome(
                    text="",
                    finish_reason=None,
                    prompt_tokens=50,
                    completion_tokens=0,
                    total_tokens=50,
                    reasoning_tokens=0,
                    provider_error="Provider returned error: upstream overloaded",
                ),
            ],
            "healthy": [
                _ok_outcome(
                    summary="from-healthy",
                    count=4,
                    prompt_tokens=100,
                    completion_tokens=40,
                    total_tokens=140,
                ),
            ],
        }
    )

    validator_calls = 0

    async def validator(parsed: _SampleOutput) -> str:
        nonlocal validator_calls
        validator_calls += 1
        return f"validated:{parsed.summary}"

    budget = TokenBudgetTracker()
    router = LLMRouter(config, fake, budget_tracker=budget)

    result = await router.complete_structured(
        role="explorer",
        messages=[{"role": "user", "content": "Explore target"}],
        response_model=_SampleOutput,
        budget_key="source:src_provider_err",
        daily_token_budget=10_000,
        validator=validator,
    )

    assert result.parsed == _SampleOutput(summary="from-healthy", count=4)
    assert result.target_name == "healthy"
    assert result.validator_result == "validated:from-healthy"
    assert validator_calls == 1

    assert len(result.attempts) == 3
    assert result.attempts[0].target_name == "gw-empty"
    assert result.attempts[0].status == "provider_error"
    assert result.attempts[0].http_status == 200
    assert result.attempts[0].total_tokens == 0
    assert "empty choices" in (result.attempts[0].error_message or "")

    assert result.attempts[1].target_name == "gw-body-err"
    assert result.attempts[1].status == "provider_error"
    assert result.attempts[1].http_status == 200
    assert result.attempts[1].total_tokens == 50
    assert result.attempts[1].error_message == "Provider returned error: upstream overloaded"

    assert result.attempts[2].target_name == "healthy"
    assert result.attempts[2].status == "ok"
    assert result.total_tokens == 190
    # gw-empty raised TransportProviderError without usage -> settles to estimated_prompt_tokens
    # per Spec v1.4 R7b; gw-body-err settled 50 + healthy settled 140.
    expected_explorer_prompt = estimate_messages_tokens(
        [{"role": "user", "content": "Explore target"}]
    )
    assert budget.used_today("source:src_provider_err") == 190 + expected_explorer_prompt
    assert len(router.telemetry) == 3

    # Verify provider_error recorded a circuit-breaker failure (1 more failure trips threshold=2).
    assert router.circuit_breaker.is_open("gw-empty") is False
    assert router.circuit_breaker.record_failure("gw-empty") is True
    assert router.circuit_breaker.is_open("gw-empty") is True
    assert router.circuit_breaker.is_open("gw-body-err") is False
    assert router.circuit_breaker.record_failure("gw-body-err") is True
    assert router.circuit_breaker.is_open("gw-body-err") is True


async def test_permanent_401_402_404_opens_circuit_immediately_and_skips_subsequent_call() -> None:
    now = 100.0

    def fake_clock() -> float:
        return now

    bad_401 = _make_target("bad-401")
    bad_402 = _make_target("bad-402")
    bad_404 = _make_target("bad-404")
    healthy = _make_target("healthy")

    config = RouterConfig(
        chains={"analyst": [bad_401, bad_402, bad_404, healthy]},
        # High threshold=3 proves permanent 4xx opens circuit immediately on first failure.
        circuit_breaker=CircuitBreakerConfig(failure_threshold=3, cooldown_seconds=60.0),
    )
    fake = FakeLLM(
        responses={
            "bad-401": [
                TransportStatusError(401, "Invalid API key"),
                _ok_outcome(summary="recovered-after-cooldown", count=9),
            ],
            "bad-402": [TransportStatusError(402, "Insufficient credits")],
            "bad-404": [TransportStatusError(404, "Model slug removed")],
            "healthy": [
                _ok_outcome(summary="first-ok", count=1),
                _ok_outcome(summary="second-ok", count=2),
            ],
        }
    )

    router = LLMRouter(config, fake, clock=fake_clock)

    # Call 1: 401, 402, 404 each open circuit immediately and fail over to healthy.
    res1 = await router.complete_structured(
        role="analyst",
        messages=[{"role": "user", "content": "Analyze diff"}],
        response_model=_SampleOutput,
        budget_key="radar:rad_4xx",
    )
    assert res1.target_name == "healthy"
    assert res1.parsed == _SampleOutput(summary="first-ok", count=1)
    assert [a.status for a in res1.attempts] == [
        "client_error",
        "client_error",
        "client_error",
        "ok",
    ]
    assert [a.http_status for a in res1.attempts] == [401, 402, 404, 200]
    assert router.circuit_breaker.is_open("bad-401") is True
    assert router.circuit_breaker.is_open("bad-402") is True
    assert router.circuit_breaker.is_open("bad-404") is True

    # Call 2 within cooldown: all three permanent-error targets skipped with 0 network calls.
    now = 115.0
    res2 = await router.complete_structured(
        role="analyst",
        messages=[{"role": "user", "content": "Analyze diff 2"}],
        response_model=_SampleOutput,
        budget_key="radar:rad_4xx",
    )
    assert res2.target_name == "healthy"
    assert res2.parsed == _SampleOutput(summary="second-ok", count=2)
    assert [a.status for a in res2.attempts] == [
        "circuit_open",
        "circuit_open",
        "circuit_open",
        "ok",
    ]
    assert len(fake.invocations_for("bad-401")) == 1
    assert len(fake.invocations_for("bad-402")) == 1
    assert len(fake.invocations_for("bad-404")) == 1
    assert len(fake.invocations_for("healthy")) == 2

    # Call 3 after cooldown elapses: half-open probe on bad-401 succeeds and closes circuit.
    now = 160.0
    res3 = await router.complete_structured(
        role="analyst",
        messages=[{"role": "user", "content": "Analyze diff 3"}],
        response_model=_SampleOutput,
        budget_key="radar:rad_4xx",
    )
    assert res3.target_name == "bad-401"
    assert res3.parsed == _SampleOutput(summary="recovered-after-cooldown", count=9)
    assert router.circuit_breaker.is_open("bad-401") is False


async def test_call_deadline_exceeded_aborts_chain_and_raises_exhausted() -> None:
    now = 500.0

    def fake_clock() -> float:
        return now

    def advance(delta: float) -> Any:
        def _hook(_invocation: FakeInvocation) -> None:
            nonlocal now
            now += delta

        return _hook

    slow_primary = _make_target("slow-primary", timeout_s=30.0)
    secondary = _make_target("secondary", timeout_s=30.0)
    tertiary = _make_target("tertiary", timeout_s=30.0)
    config = RouterConfig(
        chains={"repairer": [slow_primary, secondary, tertiary]},
        call_deadline_s=10.0,
        pass_backoff_s=0.5,
    )
    fake = FakeLLM(
        responses={
            "slow-primary": [
                FakeScriptedStep(
                    result=TransportTimeoutError("primary timed out"),
                    on_invoke=advance(4.0),
                )
            ],
            "secondary": [
                FakeScriptedStep(
                    result=TransportStatusError(503, "secondary unavailable"),
                    on_invoke=advance(7.0),
                )
            ],
            "tertiary": [_ok_outcome(summary="should-never-be-called", count=99)],
        }
    )

    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    router = LLMRouter(config, fake, clock=fake_clock, sleep_fn=fake_sleep)

    with pytest.raises(LLMChainExhaustedError) as exc_info:
        await router.complete_structured(
            role="repairer",
            messages=[{"role": "user", "content": "Repair slowly"}],
            response_model=_SampleOutput,
            budget_key="source:src_deadline",
            call_deadline_s=10.0,
        )

    err = exc_info.value
    assert err.role == "repairer"
    assert len(err.attempts) == 2
    assert err.attempts[0].status == "timeout"
    assert err.attempts[0].latency_ms == pytest.approx(4_000.0)
    assert err.attempts[1].status == "server_error"
    assert err.attempts[1].latency_ms == pytest.approx(7_000.0)
    assert err.last_error is not None
    assert "deadline" in err.last_error.lower()

    # Attempt timeouts were clamped to remaining call deadline, and tertiary was never called.
    assert fake.call_count == 2
    assert fake.invocations[0].timeout_s == pytest.approx(10.0)
    assert fake.invocations[1].timeout_s == pytest.approx(6.0)
    assert fake.invocations_for("tertiary") == []
    assert sleep_calls == []

    # Pass-2 sleep clamping: when remaining < pass_backoff_s, sleep is clamped to remaining
    # and advancing clock during sleep aborts before Pass-2 network attempts.
    now2 = 1_000.0
    sleep_calls2: list[float] = []

    def fake_clock2() -> float:
        return now2

    async def advancing_sleep(seconds: float) -> None:
        nonlocal now2
        sleep_calls2.append(seconds)
        now2 += seconds

    def advance2(delta: float) -> Any:
        def _hook(_invocation: FakeInvocation) -> None:
            nonlocal now2
            now2 += delta

        return _hook

    solo_cfg = RouterConfig(
        chains={"canary": [_make_target("solo", timeout_s=30.0)]},
        call_deadline_s=5.0,
        pass_backoff_s=2.0,
    )
    solo_fake = FakeLLM(
        responses={
            "solo": [
                FakeScriptedStep(
                    result=TransportStatusError(503, "pass1 503"),
                    on_invoke=advance2(4.5),
                ),
                _ok_outcome(summary="should-not-run-in-pass2", count=1),
            ]
        }
    )
    solo_router = LLMRouter(solo_cfg, solo_fake, clock=fake_clock2, sleep_fn=advancing_sleep)
    with pytest.raises(LLMChainExhaustedError) as solo_exc:
        await solo_router.complete_structured(
            role="canary",
            messages=[{"role": "user", "content": "Check pass2 clamp"}],
            response_model=_SampleOutput,
            budget_key="source:src_deadline_pass2",
        )
    assert solo_fake.call_count == 1
    assert sleep_calls2 == [pytest.approx(0.5)]
    assert solo_exc.value.last_error is not None
    assert "deadline" in solo_exc.value.last_error.lower()


async def test_truncation_never_invokes_validator_and_fails_over() -> None:
    openai_trunc = _make_target("openai-trunc")
    anthropic_trunc = _make_target("anthropic-trunc")
    healthy = _make_target("healthy")
    config = RouterConfig(chains={"repairer": [openai_trunc, anthropic_trunc, healthy]})
    fake = FakeLLM(
        responses={
            "openai-trunc": [
                RawLLMOutcome(
                    # Even if text looks valid JSON, finish_reason="length" must abort before parse.
                    text='{"summary": "looks-valid-but-truncated", "count": 1}',
                    finish_reason="length",
                    prompt_tokens=300,
                    completion_tokens=4096,
                    total_tokens=4396,
                    reasoning_tokens=1000,
                )
            ],
            "anthropic-trunc": [
                RawLLMOutcome(
                    text='{"summary": "cut-off',
                    finish_reason="max_tokens",
                    prompt_tokens=300,
                    completion_tokens=2048,
                    total_tokens=2348,
                    reasoning_tokens=0,
                )
            ],
            "healthy": [
                _ok_outcome(
                    summary="complete",
                    count=3,
                    finish_reason="stop",
                    prompt_tokens=300,
                    completion_tokens=100,
                    total_tokens=400,
                )
            ],
        }
    )

    validated_summaries: list[str] = []

    async def validator(parsed: _SampleOutput) -> None:
        validated_summaries.append(parsed.summary)

    budget = TokenBudgetTracker()
    router = LLMRouter(config, fake, budget_tracker=budget)

    result = await router.complete_structured(
        role="repairer",
        messages=[{"role": "user", "content": "Patch extractor"}],
        response_model=_SampleOutput,
        budget_key="source:src_trunc",
        daily_token_budget=20_000,
        validator=validator,
    )

    assert result.parsed == _SampleOutput(summary="complete", count=3)
    assert validated_summaries == ["complete"]
    assert [a.status for a in result.attempts] == ["truncated", "truncated", "ok"]
    assert [a.finish_reason for a in result.attempts] == ["length", "length", "stop"]
    assert result.total_tokens == 4396 + 2348 + 400
    assert budget.used_today("source:src_trunc") == 7144

    # When every attempt truncates, validator is never invoked and last_exception is truncation.
    solo_config = RouterConfig(
        chains={"canary": [_make_target("solo-trunc")]},
        pass_backoff_s=0.0,
    )
    solo_fake = FakeLLM(
        responses={
            "solo-trunc": [
                RawLLMOutcome(
                    text='{"summary": "cut1"',
                    finish_reason="length",
                    prompt_tokens=100,
                    completion_tokens=500,
                    total_tokens=600,
                    reasoning_tokens=0,
                ),
                RawLLMOutcome(
                    text='{"summary": "cut2"',
                    finish_reason="max_tokens",
                    prompt_tokens=100,
                    completion_tokens=500,
                    total_tokens=600,
                    reasoning_tokens=0,
                ),
            ]
        }
    )
    solo_validator_calls = 0

    async def solo_validator(_parsed: _SampleOutput) -> None:
        nonlocal solo_validator_calls
        solo_validator_calls += 1

    solo_router = LLMRouter(solo_config, solo_fake)
    with pytest.raises(LLMChainExhaustedError) as solo_exc:
        await solo_router.complete_structured(
            role="canary",
            messages=[{"role": "user", "content": "Canary"}],
            response_model=_SampleOutput,
            budget_key="source:src_trunc_solo",
            validator=solo_validator,
        )
    assert solo_validator_calls == 0
    assert len(solo_exc.value.attempts) == 2
    assert isinstance(solo_exc.value.last_exception, LLMTruncationError)


async def test_attempt_cap_enforces_chain_len_times_two_and_accounts_all_tokens() -> None:
    primary = _make_target("primary")
    secondary = _make_target("secondary")
    config = RouterConfig(
        chains={"repairer": [primary, secondary]},
        circuit_breaker=CircuitBreakerConfig(failure_threshold=2, cooldown_seconds=60.0),
        pass_backoff_s=0.0,
    )
    # Provide 3 failing outcomes per target (6 total) and request max_total_attempts=10.
    # Router MUST enforce hard_cap = min(10, 2 * 2) == 4 and account every consumed token.
    fake = FakeLLM(
        responses={
            "primary": [
                # Attempt 1: truncated with total_tokens=0 -> falls back to prompt+completion (700).
                RawLLMOutcome(
                    text='{"summary": "cut',
                    finish_reason="length",
                    prompt_tokens=200,
                    completion_tokens=500,
                    total_tokens=0,
                    reasoning_tokens=0,
                ),
                # Attempt 3: server 503 (0 tokens).
                TransportStatusError(503, "upstream 503"),
                # Extra scripted response that must never be reached.
                _ok_outcome(summary="unreachable-1", count=1),
            ],
            "secondary": [
                # Attempt 2: invalid JSON (150+100=250 tokens).
                RawLLMOutcome(
                    text="not json at all",
                    finish_reason="stop",
                    prompt_tokens=150,
                    completion_tokens=100,
                    total_tokens=250,
                    reasoning_tokens=0,
                ),
                # Attempt 4: truncated (180+420=600 tokens).
                RawLLMOutcome(
                    text='{"summary": "cut2',
                    finish_reason="max_tokens",
                    prompt_tokens=180,
                    completion_tokens=420,
                    total_tokens=600,
                    reasoning_tokens=0,
                ),
                # Extra scripted response that must never be reached.
                _ok_outcome(summary="unreachable-2", count=2),
            ],
        }
    )

    budget = TokenBudgetTracker()
    router = LLMRouter(config, fake, budget_tracker=budget)

    with pytest.raises(LLMChainExhaustedError) as exc_info:
        await router.complete_structured(
            role="repairer",
            messages=[{"role": "user", "content": "Repair"}],
            response_model=_SampleOutput,
            budget_key="source:src_cap",
            daily_token_budget=50_000,
            allow_self_correction=False,
            max_total_attempts=10,
        )

    err = exc_info.value
    assert fake.call_count == 4
    assert len(err.attempts) == 4
    assert [a.status for a in err.attempts] == [
        "truncated",
        "validation_error",
        "server_error",
        "truncated",
    ]
    assert [a.total_tokens for a in err.attempts] == [700, 250, 0, 600]
    assert sum(a.total_tokens for a in err.attempts) == 1550
    # Attempt 3 (HTTP 503 without usage) settles conservatively to estimated_prompt_tokens (R7b).
    expected_cap_prompt = estimate_messages_tokens([{"role": "user", "content": "Repair"}])
    assert budget.used_today("source:src_cap") == 1550 + expected_cap_prompt
    assert budget.reserved_today("source:src_cap") == 0
    assert len(router.telemetry) == 4

    # Explicit smaller max_total_attempts=2 caps below chain_len * 2.
    fake2 = FakeLLM(
        responses={
            "primary": [TransportStatusError(500, "err1"), _ok_outcome()],
            "secondary": [TransportStatusError(500, "err2"), _ok_outcome()],
        }
    )
    router2 = LLMRouter(config, fake2)
    with pytest.raises(LLMChainExhaustedError) as exc_info2:
        await router2.complete_structured(
            role="repairer",
            messages=[{"role": "user", "content": "Repair capped at 2"}],
            response_model=_SampleOutput,
            budget_key="source:src_cap_2",
            max_total_attempts=2,
        )
    assert fake2.call_count == 2
    assert len(exc_info2.value.attempts) == 2


async def test_fenced_json_fallback_when_supports_structured_output_is_false() -> None:
    fenced_target = _make_target(
        "fenced-model",
        supports_structured_output=False,
        response_format_mode="json_object",
    )
    prompt_fenced_target = _make_target(
        "prompt-fenced-model",
        supports_structured_output=True,
        response_format_mode="prompt_fenced",
    )
    native_target = _make_target(
        "native-model",
        supports_structured_output=True,
        response_format_mode="json_object",
    )
    config = RouterConfig(
        chains={
            "explorer": [fenced_target],
            "analyst": [prompt_fenced_target],
            "canary": [native_target],
        }
    )
    fenced_reply = (
        "Sure! Here is the structured result:\n"
        "```json\n"
        '{"summary": "from-fence", "count": 7}\n'
        "```\n"
        "Hope that helps."
    )
    fake = FakeLLM(
        responses={
            "fenced-model": [
                RawLLMOutcome(
                    text=fenced_reply,
                    finish_reason="stop",
                    prompt_tokens=90,
                    completion_tokens=45,
                    total_tokens=135,
                    reasoning_tokens=0,
                )
            ],
            "prompt-fenced-model": [
                RawLLMOutcome(
                    text='```json\n{"summary": "prompt-mode", "count": 8}\n```',
                    finish_reason="stop",
                    prompt_tokens=80,
                    completion_tokens=30,
                    total_tokens=110,
                    reasoning_tokens=0,
                )
            ],
            "native-model": [_ok_outcome(summary="native", count=9)],
        }
    )

    router = LLMRouter(config, fake)
    caller_messages = [{"role": "user", "content": "Extract summary and count."}]
    caller_snapshot = [dict(m) for m in caller_messages]

    # 1. supports_structured_output=False disables response_format and enables fenced fallback.
    res_fenced = await router.complete_structured(
        role="explorer",
        messages=caller_messages,
        response_model=_SampleOutput,
        budget_key="source:src_fenced",
    )
    assert res_fenced.parsed == _SampleOutput(summary="from-fence", count=7)
    assert res_fenced.used_fenced_fallback is True
    assert res_fenced.attempts[0].used_fenced_fallback is True
    fenced_inv = fake.invocations_for("fenced-model")[0]
    assert fenced_inv.response_format is None
    assert any("```json" in m["content"] and "summary" in m["content"] for m in fenced_inv.messages)
    assert caller_messages == caller_snapshot

    # 2. response_format_mode="prompt_fenced" also activates fenced fallback (response_format=None).
    res_prompt_fenced = await router.complete_structured(
        role="analyst",
        messages=[{"role": "system", "content": "Be concise."}, {"role": "user", "content": "Go"}],
        response_model=_SampleOutput,
        budget_key="source:src_fenced_mode",
    )
    assert res_prompt_fenced.parsed == _SampleOutput(summary="prompt-mode", count=8)
    assert res_prompt_fenced.used_fenced_fallback is True
    prompt_inv = fake.invocations_for("prompt-fenced-model")[0]
    assert prompt_inv.response_format is None
    assert prompt_inv.messages[0]["role"] == "system"
    assert "Be concise." in prompt_inv.messages[0]["content"]
    assert "```json" in prompt_inv.messages[0]["content"]

    # 3. Native structured output sends wire response_format and sets used_fenced_fallback=False.
    res_native = await router.complete_structured(
        role="canary",
        messages=caller_messages,
        response_model=_SampleOutput,
        budget_key="source:src_native",
    )
    assert res_native.used_fenced_fallback is False
    assert res_native.attempts[0].used_fenced_fallback is False
    assert fake.invocations_for("native-model")[0].response_format == {"type": "json_object"}


async def test_async_validator_correctable_error_triggers_self_correction_while_infra_error_propagates() -> (  # noqa: E501
    None
):
    primary = _make_target("primary")
    secondary = _make_target("secondary")
    config = RouterConfig(
        chains={"repairer": [primary, secondary]},
        max_self_corrections_per_call=1,
    )

    # Part 1: PatchSyntaxError (ModelCorrectableError subclass) triggers self-correction & succeeds.
    fake_correctable = FakeLLM(
        responses={
            "primary": [
                _ok_outcome(
                    summary="broken-syntax",
                    count=1,
                    prompt_tokens=200,
                    completion_tokens=80,
                    total_tokens=280,
                ),
                _ok_outcome(
                    summary="fixed-syntax",
                    count=2,
                    prompt_tokens=260,
                    completion_tokens=90,
                    total_tokens=350,
                ),
            ]
        }
    )
    budget_a = TokenBudgetTracker()
    router_a = LLMRouter(config, fake_correctable, budget_tracker=budget_a)

    validator_attempts = 0

    async def patch_validator(parsed: _SampleOutput) -> dict[str, Any]:
        nonlocal validator_attempts
        validator_attempts += 1
        if parsed.summary == "broken-syntax":
            raise PatchSyntaxError("Extractor syntax error at line 3: expected ')'")
        return {"validated": True, "summary": parsed.summary}

    result = await router_a.complete_structured(
        role="repairer",
        messages=[{"role": "user", "content": "Generate patch"}],
        response_model=_SampleOutput,
        budget_key="source:src_self_correct",
        daily_token_budget=10_000,
        validator=patch_validator,
    )

    assert result.parsed == _SampleOutput(summary="fixed-syntax", count=2)
    assert result.validator_result == {"validated": True, "summary": "fixed-syntax"}
    assert validator_attempts == 2
    assert fake_correctable.call_count == 2
    assert len(result.attempts) == 2
    assert result.attempts[0].status == "validation_error"
    assert result.attempts[0].error_type == "PatchSyntaxError"
    assert result.attempts[1].status == "ok"
    assert result.total_tokens == 630
    assert budget_a.used_today("source:src_self_correct") == 630
    assert budget_a.reserved_today("source:src_self_correct") == 0

    # Verify the syntax error message was fed back to the model on the retry prompt.
    retry_messages = fake_correctable.invocations[1].messages
    assert any(
        "Extractor syntax error at line 3: expected ')'" in m["content"] for m in retry_messages
    )

    # Part 2: Infra error (OSError) propagates immediately after 1 LLM call (no retry/failover).
    fake_infra = FakeLLM(
        responses={
            "primary": [
                _ok_outcome(
                    summary="valid-payload",
                    count=1,
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                ),
                _ok_outcome(summary="should-never-retry", count=2),
            ],
            "secondary": [_ok_outcome(summary="should-never-failover", count=3)],
        }
    )
    budget_b = TokenBudgetTracker()
    router_b = LLMRouter(config, fake_infra, budget_tracker=budget_b)

    async def broken_sandbox_validator(_parsed: _SampleOutput) -> None:
        raise OSError("docker socket gone")

    with pytest.raises(OSError, match="docker socket gone"):
        await router_b.complete_structured(
            role="repairer",
            messages=[{"role": "user", "content": "Generate patch"}],
            response_model=_SampleOutput,
            budget_key="source:src_infra_err",
            daily_token_budget=10_000,
            allow_self_correction=True,
            validator=broken_sandbox_validator,
        )

    assert fake_infra.call_count == 1
    assert fake_infra.invocations_for("secondary") == []
    assert budget_b.reserved_today("source:src_infra_err") == 0
    assert budget_b.used_today("source:src_infra_err") == 150

    # RuntimeError inside validator also propagates immediately without retry.
    fake_runtime = FakeLLM(responses={"primary": [_ok_outcome(summary="rt", count=1)]})
    router_c = LLMRouter(config, fake_runtime)

    async def runtime_crash_validator(_parsed: _SampleOutput) -> None:
        raise RuntimeError("database handle closed")

    with pytest.raises(RuntimeError, match="database handle closed"):
        await router_c.complete_structured(
            role="repairer",
            messages=[{"role": "user", "content": "Generate patch"}],
            response_model=_SampleOutput,
            budget_key="source:src_rt_err",
            validator=runtime_crash_validator,
        )
    assert fake_runtime.call_count == 1


async def test_concurrent_calls_respect_reserve_then_settle_daily_budget() -> None:
    primary = _make_target("primary", max_tokens=400)
    secondary = _make_target("secondary", max_tokens=400)
    config = RouterConfig(
        chains={"analyst": [primary, secondary]},
        pass_backoff_s=0.0,
    )

    # Part 1: Two concurrent tasks launched with asyncio.gather sharing budget_key="radar:rad_1".
    # Task 1 holds an active in-flight reservation inside FakeLLM gated by asyncio.Event;
    # Task 2 hits BudgetExceededError with 0 extra FakeLLM invocations.
    started = asyncio.Event()
    release = asyncio.Event()

    fake = FakeLLM(
        responses={
            "primary": [
                FakeScriptedStep(
                    result=_ok_outcome(
                        summary="first-concurrent",
                        count=1,
                        prompt_tokens=80,
                        completion_tokens=40,
                        total_tokens=120,
                    ),
                    started_event=started,
                    release_event=release,
                ),
                _ok_outcome(
                    summary="after-settlement",
                    count=2,
                    prompt_tokens=60,
                    completion_tokens=40,
                    total_tokens=100,
                ),
            ]
        }
    )
    budget = TokenBudgetTracker()
    router = LLMRouter(config, fake, budget_tracker=budget)

    async def first_call() -> RouterResult[_SampleOutput]:
        return await router.complete_structured(
            role="analyst",
            messages=[{"role": "user", "content": "Task 1"}],
            response_model=_SampleOutput,
            budget_key="radar:rad_1",
            daily_token_budget=600,
            max_tokens=400,
        )

    async def second_call() -> RouterResult[_SampleOutput]:
        await started.wait()
        try:
            return await router.complete_structured(
                role="analyst",
                messages=[{"role": "user", "content": "Task 2"}],
                response_model=_SampleOutput,
                budget_key="radar:rad_1",
                daily_token_budget=600,
                max_tokens=400,
            )
        finally:
            release.set()

    res1, res2 = await asyncio.gather(first_call(), second_call(), return_exceptions=True)

    assert isinstance(res1, RouterResult)
    assert res1.parsed == _SampleOutput(summary="first-concurrent", count=1)
    assert isinstance(res2, BudgetExceededError)
    assert res2.budget_key == "radar:rad_1"
    assert res2.reserved >= 400
    assert res2.daily_limit == 600
    assert fake.call_count == 1
    assert budget.reserved_today("radar:rad_1") == 0
    assert budget.used_today("radar:rad_1") == 120

    # Once Task 1 settled to 120 (< 400 reserved), a subsequent call fits within 600 and succeeds.
    res3 = await router.complete_structured(
        role="analyst",
        messages=[{"role": "user", "content": "Task 3"}],
        response_model=_SampleOutput,
        budget_key="radar:rad_1",
        daily_token_budget=600,
        max_tokens=400,
    )
    assert res3.parsed == _SampleOutput(summary="after-settlement", count=2)
    assert budget.used_today("radar:rad_1") == 220
    assert budget.reserved_today("radar:rad_1") == 0

    # Part 2: Transport failure settles conservatively to estimated_prompt_tokens (R7b),
    # freeing unused completion headroom so failover still fits within daily_token_budget.
    fake_fail = FakeLLM(
        responses={
            "primary": [TransportConnectionError("connection reset by peer")],
            "secondary": [
                _ok_outcome(
                    summary="settled-zero-then-ok",
                    count=3,
                    prompt_tokens=50,
                    completion_tokens=40,
                    total_tokens=90,
                )
            ],
        }
    )
    budget_fail = TokenBudgetTracker()
    router_fail = LLMRouter(config, fake_fail, budget_tracker=budget_fail)

    failover_messages = [{"role": "user", "content": "Recover after reset"}]
    res_failover = await router_fail.complete_structured(
        role="analyst",
        messages=failover_messages,
        response_model=_SampleOutput,
        budget_key="radar:rad_2",
        daily_token_budget=500,
        max_tokens=400,
    )
    assert res_failover.target_name == "secondary"
    assert res_failover.parsed == _SampleOutput(summary="settled-zero-then-ok", count=3)
    assert budget_fail.reserved_today("radar:rad_2") == 0
    assert budget_fail.used_today("radar:rad_2") == 90 + estimate_messages_tokens(failover_messages)

    # Full chain transport failure settles every in-flight attempt conservatively to
    # estimated_prompt_tokens (zero stranded reservations; R7b).
    fake_all_fail = FakeLLM(
        responses={
            "primary": [
                TransportConnectionError("reset 1"),
                TransportConnectionError("reset 2"),
            ],
            "secondary": [
                TransportConnectionError("reset 3"),
                TransportConnectionError("reset 4"),
            ],
        }
    )
    budget_all_fail = TokenBudgetTracker()
    router_all_fail = LLMRouter(config, fake_all_fail, budget_tracker=budget_all_fail)
    all_fail_messages = [{"role": "user", "content": "All fail"}]
    with pytest.raises(LLMChainExhaustedError):
        await router_all_fail.complete_structured(
            role="analyst",
            messages=all_fail_messages,
            response_model=_SampleOutput,
            budget_key="radar:rad_3",
            daily_token_budget=500,
            max_tokens=400,
        )
    assert budget_all_fail.reserved_today("radar:rad_3") == 0
    assert budget_all_fail.used_today("radar:rad_3") == 4 * estimate_messages_tokens(
        all_fail_messages
    )


async def test_hanging_transport_enforces_asyncio_timeout_with_failover_and_deadline_exhaustion() -> (  # noqa: E501
    None
):
    """I2(a): hanging FakeLLM triggers real asyncio.timeout -> failover / exhaustion in < 0.5s."""

    async def hanging_step(_invocation: FakeInvocation) -> RawLLMOutcome:
        await asyncio.sleep(5.0)
        return _ok_outcome(summary="too-late", count=99)

    # Part 1: Primary target times out under asyncio.timeout, settles conservatively to
    # estimated_prompt_tokens (R7b), records CB failure, and fails over cleanly to secondary.
    primary = _make_target("hang-primary", timeout_s=0.08)
    secondary = _make_target("fast-secondary", timeout_s=1.0)
    config_failover = RouterConfig(
        chains={"repairer": [primary, secondary]},
        circuit_breaker=CircuitBreakerConfig(failure_threshold=2, cooldown_seconds=60.0),
        call_deadline_s=1.0,
        pass_backoff_s=0.0,
    )
    fake_failover = FakeLLM(
        responses={
            "hang-primary": [hanging_step],
            "fast-secondary": [
                _ok_outcome(
                    summary="recovered-after-hang",
                    count=5,
                    prompt_tokens=60,
                    completion_tokens=40,
                    total_tokens=100,
                )
            ],
        }
    )
    budget_failover = TokenBudgetTracker()
    router_failover = LLMRouter(config_failover, fake_failover, budget_tracker=budget_failover)

    hang_failover_messages = [{"role": "user", "content": "Repair"}]
    t0 = time.monotonic()
    result = await router_failover.complete_structured(
        role="repairer",
        messages=hang_failover_messages,
        response_model=_SampleOutput,
        budget_key="source:src_hang_failover",
        daily_token_budget=5_000,
    )
    elapsed_failover = time.monotonic() - t0

    assert elapsed_failover < 0.5
    assert result.target_name == "fast-secondary"
    assert result.parsed == _SampleOutput(summary="recovered-after-hang", count=5)
    assert [a.status for a in result.attempts] == ["timeout", "ok"]
    assert budget_failover.reserved_today("source:src_hang_failover") == 0
    assert budget_failover.used_today("source:src_hang_failover") == 100 + estimate_messages_tokens(
        hang_failover_messages
    )
    # One more failure opens circuit breaker (threshold=2), proving timeout recorded a CB failure.
    assert router_failover.circuit_breaker.is_open("hang-primary") is False
    assert router_failover.circuit_breaker.record_failure("hang-primary") is True
    assert router_failover.circuit_breaker.is_open("hang-primary") is True

    # Part 2: Hanging transport exceeds call_deadline_s=0.1 -> exhausts in < 0.5s with conservative
    # estimated_prompt_tokens settlement (zero stranded reservation; R7b) and skips secondary.
    slow_a = _make_target("hang-deadline-a", timeout_s=30.0)
    slow_b = _make_target("hang-deadline-b", timeout_s=30.0)
    config_deadline = RouterConfig(
        chains={"repairer": [slow_a, slow_b]},
        circuit_breaker=CircuitBreakerConfig(failure_threshold=2, cooldown_seconds=60.0),
        call_deadline_s=0.1,
        pass_backoff_s=0.0,
    )
    fake_deadline = FakeLLM(
        responses={
            "hang-deadline-a": [hanging_step],
            "hang-deadline-b": [_ok_outcome(summary="unreachable", count=1)],
        }
    )
    budget_deadline = TokenBudgetTracker()
    router_deadline = LLMRouter(config_deadline, fake_deadline, budget_tracker=budget_deadline)

    hang_deadline_messages = [{"role": "user", "content": "Repair under tight deadline"}]
    t1 = time.monotonic()
    with pytest.raises(LLMChainExhaustedError) as exc_info:
        await router_deadline.complete_structured(
            role="repairer",
            messages=hang_deadline_messages,
            response_model=_SampleOutput,
            budget_key="source:src_hang_deadline",
            daily_token_budget=5_000,
            call_deadline_s=0.1,
        )
    elapsed_deadline = time.monotonic() - t1

    assert elapsed_deadline < 0.5
    assert fake_deadline.call_count == 1
    assert fake_deadline.invocations_for("hang-deadline-b") == []
    assert len(exc_info.value.attempts) == 1
    assert exc_info.value.attempts[0].status == "timeout"
    assert budget_deadline.reserved_today("source:src_hang_deadline") == 0
    assert budget_deadline.used_today("source:src_hang_deadline") == estimate_messages_tokens(
        hang_deadline_messages
    )
    assert router_deadline.circuit_breaker.record_failure("hang-deadline-a") is True
    assert router_deadline.circuit_breaker.is_open("hang-deadline-a") is True


async def test_hanging_async_validator_propagates_timeout_error_directly_without_retry() -> None:
    """I2(b): slow async validator exceeds call_deadline_s -> TimeoutError propagates (1 call)."""
    primary = _make_target("primary", timeout_s=30.0)
    secondary = _make_target("secondary", timeout_s=30.0)
    config = RouterConfig(
        chains={"repairer": [primary, secondary]},
        max_self_corrections_per_call=1,
        call_deadline_s=0.1,
        pass_backoff_s=0.0,
    )
    fake = FakeLLM(
        responses={
            "primary": [
                _ok_outcome(
                    summary="valid-json",
                    count=1,
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                ),
                _ok_outcome(summary="should-never-retry", count=2),
            ],
            "secondary": [_ok_outcome(summary="should-never-failover", count=3)],
        }
    )
    budget = TokenBudgetTracker()
    router = LLMRouter(config, fake, budget_tracker=budget)

    async def hanging_validator(_parsed: _SampleOutput) -> None:
        await asyncio.sleep(5.0)

    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        await router.complete_structured(
            role="repairer",
            messages=[{"role": "user", "content": "Generate patch"}],
            response_model=_SampleOutput,
            budget_key="source:src_val_timeout",
            daily_token_budget=10_000,
            allow_self_correction=True,
            call_deadline_s=0.1,
            validator=hanging_validator,
        )
    elapsed_s = time.monotonic() - t0

    assert elapsed_s < 0.5
    assert fake.call_count == 1
    assert fake.invocations_for("secondary") == []
    assert budget.reserved_today("source:src_val_timeout") == 0
    assert budget.used_today("source:src_val_timeout") == 150

    # Also verify remaining_after_invoke <= 0 raises TimeoutError before entering validator.
    now = 100.0

    def fake_clock() -> float:
        return now

    def advance_past_deadline(_inv: FakeInvocation) -> None:
        nonlocal now
        now += 10.0

    fake_expired = FakeLLM(
        responses={
            "primary": [
                FakeScriptedStep(
                    result=_ok_outcome(
                        summary="done-at-deadline",
                        count=1,
                        prompt_tokens=70,
                        completion_tokens=30,
                        total_tokens=100,
                    ),
                    on_invoke=advance_past_deadline,
                )
            ]
        }
    )
    budget_expired = TokenBudgetTracker()
    router_expired = LLMRouter(
        config,
        fake_expired,
        budget_tracker=budget_expired,
        clock=fake_clock,
    )
    validator_entered = False

    async def should_not_run(_parsed: _SampleOutput) -> None:
        nonlocal validator_entered
        validator_entered = True

    with pytest.raises(TimeoutError):
        await router_expired.complete_structured(
            role="repairer",
            messages=[{"role": "user", "content": "Generate patch"}],
            response_model=_SampleOutput,
            budget_key="source:src_val_expired",
            daily_token_budget=10_000,
            call_deadline_s=5.0,
            validator=should_not_run,
        )

    assert validator_entered is False
    assert fake_expired.call_count == 1
    assert budget_expired.reserved_today("source:src_val_expired") == 0
    assert budget_expired.used_today("source:src_val_expired") == 100


async def test_router_telemetry_is_bounded_to_1000_records() -> None:
    """MINOR (1): LLMRouter retains at most 1000 telemetry records while keeping list API."""
    target = _make_target("primary")
    config = RouterConfig(chains={"canary": [target]})
    total_calls = 1005
    fake = FakeLLM(
        responses={
            "primary": [_ok_outcome(summary=f"call-{idx}", count=idx) for idx in range(total_calls)]
        }
    )
    router = LLMRouter(config, fake)

    for idx in range(total_calls):
        await router.complete_structured(
            role="canary",
            messages=[{"role": "user", "content": f"ping {idx}"}],
            response_model=_SampleOutput,
            budget_key=f"canary:{idx}",
        )

    snapshot = router.telemetry
    assert isinstance(snapshot, list)
    assert len(snapshot) == 1000
    assert snapshot[0].budget_key == "canary:5"
    assert snapshot[-1].budget_key == "canary:1004"


def test_attempt_record_rejects_naive_timestamp_and_normalizes_utc() -> None:
    """AttemptRecord.timestamp enforces shared UtcDatetime contract across all models."""
    from datetime import UTC, datetime, timedelta, timezone

    from pydantic import ValidationError

    from faren.llm.models import AttemptRecord

    with pytest.raises(ValidationError):
        AttemptRecord(
            role="canary",
            budget_key="canary:1",
            target_name="primary",
            provider="fake",
            model="fake/model",
            attempt_number=1,
            status="ok",
            timestamp=datetime(2026, 1, 1, 0, 0, 0),
        )

    offset_dt = datetime(2026, 1, 1, 3, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    record = AttemptRecord(
        role="canary",
        budget_key="canary:1",
        target_name="primary",
        provider="fake",
        model="fake/model",
        attempt_number=1,
        status="ok",
        timestamp=offset_dt,
    )
    assert record.timestamp == datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    assert record.timestamp.tzinfo == UTC


async def test_complete_structured_exclude_target_names_skips_excluded_and_preserves_order() -> (
    None
):
    """Keyword-only exclude_target_names skips excluded targets while preserving chain order."""
    first = _make_target("canary-first", model="fake/model-a")
    second = _make_target("canary-second", model="fake/model-b")
    third = _make_target("canary-third", model="fake/model-c")
    config = RouterConfig(chains={"canary": [first, second, third]})

    fake = FakeLLM(
        responses={
            "canary-first": [_ok_outcome(summary="should-not-run", count=99)],
            "canary-second": [
                TransportRateLimitError("HTTP 429 on second"),
                _ok_outcome(summary="from-second", count=2),
            ],
            "canary-third": [_ok_outcome(summary="from-third", count=3)],
        }
    )
    router = LLMRouter(config, fake)

    # Excluding canary-first starts at canary-second, then fails over to canary-third (never first).
    res1 = await router.complete_structured(
        role="canary",
        messages=[{"role": "user", "content": "Check page"}],
        response_model=_SampleOutput,
        budget_key="source:src_exclude_1",
        exclude_target_names=frozenset({"canary-first"}),
    )
    assert res1.target_name == "canary-third"
    assert res1.parsed == _SampleOutput(summary="from-third", count=3)
    assert [att.target_name for att in res1.attempts] == ["canary-second", "canary-third"]
    assert fake.invocations_for("canary-first") == []

    # Plain set[str] is also accepted cleanly; excluding first and third hits second.
    res2 = await router.complete_structured(
        role="canary",
        messages=[{"role": "user", "content": "Check page again"}],
        response_model=_SampleOutput,
        budget_key="source:src_exclude_2",
        exclude_target_names={"canary-first", "canary-third"},
    )
    assert res2.target_name == "canary-second"
    assert res2.parsed == _SampleOutput(summary="from-second", count=2)
    assert fake.invocations_for("canary-first") == []


async def test_complete_structured_exclude_all_targets_raises_and_redacts_secrets() -> None:
    """Excluding all targets raises LLMChainExhaustedError and keeps excluded secrets redacted."""
    from pydantic import SecretStr

    excluded_secret = "sk-or-v1-EXCLUDED-TARGET-SECRET-777777"
    t1 = ModelTarget(
        name="canary-a",
        provider="fake",
        model="fake/a",
        api_key=SecretStr(excluded_secret),
    )
    t2 = ModelTarget(
        name="canary-b",
        provider="fake",
        model="fake/b",
        api_key=SecretStr(""),
    )
    config = RouterConfig(chains={"canary": [t1, t2]})
    fake = FakeLLM(
        responses={"canary-b": [TransportStatusError(500, f"upstream echoed {excluded_secret}")]}
    )
    router = LLMRouter(config, fake)

    # Excluding t1 still redacts t1's secret if an error echoes it.
    with pytest.raises(LLMChainExhaustedError) as err_partial:
        await router.complete_structured(
            role="canary",
            messages=[{"role": "user", "content": "Check redaction"}],
            response_model=_SampleOutput,
            budget_key="source:src_exclude_redact",
            max_total_attempts=1,
            exclude_target_names=frozenset({"canary-a"}),
        )
    assert excluded_secret not in str(err_partial.value)
    assert fake.invocations_for("canary-a") == []

    # Excluding ALL configured targets raises dedicated message with 0 attempts / 0 wire calls.
    calls_before = fake.call_count
    with pytest.raises(LLMChainExhaustedError) as err_all:
        await router.complete_structured(
            role="canary",
            messages=[{"role": "user", "content": "Check all excluded"}],
            response_model=_SampleOutput,
            budget_key="source:src_exclude_all",
            exclude_target_names=frozenset({"canary-a", "canary-b"}),
        )
    assert err_all.value.role == "canary"
    assert err_all.value.attempts == []
    assert "All model targets configured for role 'canary' were excluded" in str(err_all.value)
    assert fake.call_count == calls_before

    # Unconfigured role still raises the original "No model targets configured" error.
    with pytest.raises(LLMChainExhaustedError) as err_empty:
        await router.complete_structured(
            role="analyst",
            messages=[{"role": "user", "content": "No targets"}],
            response_model=_SampleOutput,
            budget_key="source:src_empty_role",
            exclude_target_names=frozenset({"nonexistent"}),
        )
    assert "No model targets configured for role 'analyst'" in str(err_empty.value)


async def test_complete_structured_exclude_target_names_rejects_invalid_types() -> None:
    """Bare str, bytes, lists, and non-string entries are rejected with TypeError."""
    config = RouterConfig(chains={"canary": [_make_target("primary")]})
    router = LLMRouter(config, FakeLLM(responses={"primary": [_ok_outcome()]}))

    invalid_values: list[Any] = [
        "primary",
        b"primary",
        bytearray(b"primary"),
        ["primary"],
        ("primary",),
        123,
        None,
        {"primary", 42},
    ]
    for bad in invalid_values:
        with pytest.raises(TypeError, match=r"must be a set|must all be strings"):
            await router.complete_structured(
                role="canary",
                messages=[{"role": "user", "content": "Invalid exclude"}],
                response_model=_SampleOutput,
                budget_key="source:src_bad_exclude",
                exclude_target_names=bad,
            )


# ---------------------------------------------------------------------------
# Strict json_schema mode
# ---------------------------------------------------------------------------

_SCHEMA_REJECTION = TransportStatusError(400, "Invalid schema for response_format 'X'")


def _walk_schema(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            found.extend(_walk_schema(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_walk_schema(value))
    return found


def _schema_router(fake: FakeLLM, **kwargs: Any) -> LLMRouter:
    target = _make_target("strict", response_format_mode="json_schema")
    return LLMRouter(RouterConfig(chains={"explorer": [target]}, **kwargs), fake)


async def _ask[T: BaseModel](router: LLMRouter, model: type[T]) -> RouterResult[T]:
    return await router.complete_structured(
        role="explorer",
        messages=[{"role": "user", "content": "go"}],
        response_model=model,
        budget_key="k",
    )


@pytest.mark.parametrize(
    "model", [ExplorerActionEnvelope, RepairActionEnvelope, HealthCanaryVerdict]
)
def test_json_schema_mode_sends_strict_compatible_schema(model: type[BaseModel]) -> None:
    target = _make_target("strict", response_format_mode="json_schema")
    sent = _build_response_format(target, model)
    assert sent is not None
    assert sent["type"] == "json_schema"
    assert sent["json_schema"]["strict"] is True
    nodes = _walk_schema(sent["json_schema"]["schema"])
    objects = [n for n in nodes if n.get("type") == "object"]
    assert objects
    for node in objects:
        assert node["additionalProperties"] is False
        assert set(node["required"]) == set(node["properties"])
    assert all("oneOf" not in n and "discriminator" not in n for n in nodes)


def test_open_ended_records_use_json_object_instead_of_an_impossible_schema() -> None:
    target = _make_target("strict", response_format_mode="json_schema")
    assert _build_response_format(target, CanaryExtractionResponse) == {"type": "json_object"}


async def test_strict_schema_rejection_retries_once_in_json_object_mode() -> None:
    fake = FakeLLM(responses={"strict": [_SCHEMA_REJECTION, _ok_outcome(), _ok_outcome()]})
    router = _schema_router(fake, circuit_breaker=CircuitBreakerConfig(failure_threshold=1))
    result = await _ask(router, _SampleOutput)
    assert result.parsed == _SampleOutput(summary="ok", count=1)
    formats = [inv.response_format for inv in fake.invocations]
    assert [f and f["type"] for f in formats] == ["json_schema", "json_object"]
    assert [a.response_format_fallback for a in result.attempts] == [False, True]

    # The rejection is remembered: the next call does not pay for it again.
    await _ask(router, _SampleOutput)
    assert fake.call_count == 3
    last = fake.invocations[-1].response_format
    assert last == {"type": "json_object"}


async def test_second_schema_rejection_is_not_retried_again() -> None:
    fake = FakeLLM(default_responses=[_SCHEMA_REJECTION] * 6)
    with pytest.raises(LLMChainExhaustedError):
        await _ask(_schema_router(fake), _SampleOutput)
    modes = [inv.response_format and inv.response_format["type"] for inv in fake.invocations]
    assert modes.count("json_schema") == 1


async def test_401_is_not_retried_in_another_mode() -> None:
    fake = FakeLLM(default_responses=[TransportStatusError(401, "Invalid API key")] * 6)
    with pytest.raises(LLMChainExhaustedError):
        await _ask(_schema_router(fake), _SampleOutput)
    assert fake.call_count == 1


async def test_union_root_reply_is_unwrapped_in_json_schema_mode() -> None:
    action = {"action": "give_up", "reason": "The page has no listing to extract."}
    wrapped = RawLLMOutcome(text=json.dumps({"response": action}), finish_reason="stop")
    fake = FakeLLM(responses={"strict": [wrapped]})
    result = await _ask(_schema_router(fake), ExplorerActionEnvelope)
    assert result.parsed == ExplorerActionEnvelope.model_validate(action)


async def test_generic_400_on_json_schema_also_falls_back() -> None:
    fake = FakeLLM(
        responses={"strict": [TransportStatusError(400, "Provider returned error"), _ok_outcome()]}
    )
    result = await _ask(_schema_router(fake), _SampleOutput)
    assert result.parsed == _SampleOutput(summary="ok", count=1)


async def test_schema_fallback_does_not_use_up_the_self_correction_attempt() -> None:
    invalid = RawLLMOutcome(text='{"summary": 1}', finish_reason="stop")
    fake = FakeLLM(responses={"strict": [_SCHEMA_REJECTION, invalid, _ok_outcome()]})
    result = await _ask(_schema_router(fake), _SampleOutput)
    assert result.parsed == _SampleOutput(summary="ok", count=1)


def test_strict_schema_keeps_the_inspect_text_range() -> None:
    target = _make_target("strict", response_format_mode="json_schema")
    for model in (ExplorerActionEnvelope, RepairActionEnvelope):
        assert "text_range" in json.dumps(_build_response_format(target, model))
