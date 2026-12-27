"""Tests for ModelConfigRepository, default :free chains, B-R1 guard, and .env loader."""

from __future__ import annotations

import io
import json
import logging
import os
import sqlite3
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

from faren.api.sse import EventBus, format_sse_frame
from faren.errors import ModelCorrectableError
from faren.events import make_health_changed_event, make_run_finished_event
from faren.llm.budget_store import SqliteTokenBudgetStore
from faren.llm.fake import FakeLLM
from faren.llm.model_config import (
    DEFAULT_OPENROUTER_BASE_URL,
    DEFAULT_SECRETS_ENV_PATH,
    FAREN_ALLOW_PAID_MODELS_ENV,
    FAREN_SECRETS_PATH_ENV,
    OPENROUTER_API_KEY_ENV,
    ModelConfigRepository,
    ModelConfigRow,
    PaidModelNotAllowedError,
    assert_target_billing_allowed,
    default_free_router_config,
    is_loopback_base_url,
    is_openrouter_host,
    load_openrouter_api_key,
    resolve_secrets_env_path,
)
from faren.llm.models import (
    CircuitBreakerConfig,
    LLMChainExhaustedError,
    LLMRouterError,
    LLMTruncationError,
    ModelTarget,
    ProviderKind,
    RouterConfig,
)
from faren.llm.openai_transport import OpenAICompatTransport
from faren.llm.rate_limit import KeyedRpmLimiter, LocalRpmLimitError
from faren.llm.redaction import (
    REDACTED_TOKEN,
    SecretRedactionFilter,
    install_log_record_redaction,
    install_secret_redaction_on_handler,
    redact_secrets,
)
from faren.llm.router import (
    LLMRouter,
    RawLLMOutcome,
    TransportConnectionError,
    TransportRateLimitError,
    TransportStatusError,
    TransportTimeoutError,
)
from faren.storage.db import Database
from tests.support.llm_stub_server import FaultInjectionLLMStub, RecordedStubRequest, StubResponse


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str


def _ok_outcome(answer: str = "ok") -> RawLLMOutcome:
    return RawLLMOutcome(
        text=f'{{"answer": "{answer}"}}',
        finish_reason="stop",
        prompt_tokens=20,
        completion_tokens=10,
        total_tokens=30,
    )


async def test_paid_model_guard_rejects_remote_non_free_and_bypasses_at_load_and_invoke_time() -> (
    None
):
    """B-R1 & R7d: guard rejects remote paid slugs, B-R1a/B-R1b bypasses, and post-init mutation."""
    assert issubclass(PaidModelNotAllowedError, LLMRouterError)

    rejected_targets: list[tuple[str, ModelTarget]] = [
        (
            "openrouter-paid-slug",
            ModelTarget(
                name="or-paid",
                provider="openrouter",
                model="openai/gpt-4o",
                base_url=DEFAULT_OPENROUTER_BASE_URL,
            ),
        ),
        (
            "openrouter-auto-router",
            ModelTarget(
                name="or-auto",
                provider="openrouter",
                model="openrouter/auto",
            ),
        ),
        (
            "openrouter-bare-free-suffix",
            ModelTarget(
                name="or-bare-free",
                provider="openrouter",
                model=":free",
            ),
        ),
        (
            "remote-openai-compat-with-free-suffix-b-r1a",
            ModelTarget(
                name="remote-compat-free",
                provider="openai_compat",
                model="foo:free",
                base_url="https://api.example.com/v1",
            ),
        ),
        (
            "remote-openai-compat-default-none-base-url",
            ModelTarget(
                name="remote-compat-none",
                provider="openai_compat",
                model="gpt-4o:free",
                base_url=None,
            ),
        ),
        (
            "openrouter-extra-body-models-mixed-paid-b-r1b",
            ModelTarget(
                name="or-models-mixed",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"models": ["meta/muse-ember-1.1:free", "openai/gpt-4o"]},
            ),
        ),
        (
            "openrouter-extra-body-models-empty-list",
            ModelTarget(
                name="or-models-empty",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"models": []},
            ),
        ),
        (
            "openrouter-extra-body-models-non-list",
            ModelTarget(
                name="or-models-str",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"models": "meta/muse-ember-1.1:free"},
            ),
        ),
        (
            "openrouter-extra-body-models-non-str-item",
            ModelTarget(
                name="or-models-int",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"models": [123]},
            ),
        ),
        (
            "openrouter-extra-body-route-override",
            ModelTarget(
                name="or-route",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"route": "fallback"},
            ),
        ),
        (
            "openrouter-extra-body-route-uppercase",
            ModelTarget(
                name="or-route-upper",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"ROUTE": "fallback"},
            ),
        ),
        (
            "openrouter-extra-body-model-override",
            ModelTarget(
                name="or-extra-model",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"model": "openai/gpt-4o"},
            ),
        ),
        (
            "openrouter-extra-body-model-uppercase",
            ModelTarget(
                name="or-extra-model-upper",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"MODEL": "openai/gpt-4o"},
            ),
        ),
        (
            "openrouter-extra-body-model-even-free",
            ModelTarget(
                name="or-extra-model-free",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"model": "meta/muse-ember-1.1:free"},
            ),
        ),
        (
            "openrouter-non-openrouter-proxy-host",
            ModelTarget(
                name="or-proxy",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url="https://proxy.example.com/v1",
            ),
        ),
        (
            "openrouter-subdomain-spoof",
            ModelTarget(
                name="or-subdomain",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url="https://evil.openrouter.ai/api/v1",
            ),
        ),
        (
            "openrouter-suffix-spoof",
            ModelTarget(
                name="or-suffix-spoof",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url="https://openrouter.ai.evil.com/api/v1",
            ),
        ),
        (
            "openrouter-loopback-host-rejected",
            ModelTarget(
                name="or-loopback",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url="http://127.0.0.1:11434/v1",
            ),
        ),
    ]

    for label, bad_target in rejected_targets:
        with pytest.raises(PaidModelNotAllowedError, match=r".+"):
            assert_target_billing_allowed(bad_target, env={})

        spy = FakeLLM(responses={bad_target.name: [_ok_outcome()]})
        with pytest.raises(PaidModelNotAllowedError):
            LLMRouter(RouterConfig(chains={"explorer": [bad_target]}), spy, env={})
        assert spy.invocations == [], f"Zero invocations expected on init rejection for {label}"

    def _mutate_to_remote_compat(target: ModelTarget) -> None:
        target.provider = "openai_compat"
        target.base_url = "https://api.example.com/v1"

    def _mutate_model_paid(target: ModelTarget) -> None:
        target.model = "openai/gpt-4o"

    def _mutate_extra_body_route(target: ModelTarget) -> None:
        target.extra_body["route"] = "fallback"

    def _mutate_extra_body_model(target: ModelTarget) -> None:
        target.extra_body["model"] = "openai/gpt-4o"

    def _mutate_extra_body_model_upper(target: ModelTarget) -> None:
        target.extra_body["MODEL"] = "openai/gpt-4o"

    def _mutate_extra_body_models(target: ModelTarget) -> None:
        target.extra_body["models"] = ["meta/muse-ember-1.1:free", "openai/gpt-4o"]

    def _mutate_base_url_proxy(target: ModelTarget) -> None:
        target.base_url = "https://proxy.example.com/v1"

    # Post-init mutation cases (R7d): valid at __init__, mutated before invoke -> 0 calls.
    mutation_cases: list[tuple[str, Callable[[ModelTarget], None]]] = [
        ("mutate-model-paid", _mutate_model_paid),
        ("mutate-extra-body-route", _mutate_extra_body_route),
        ("mutate-extra-body-model-paid", _mutate_extra_body_model),
        ("mutate-extra-body-model-upper", _mutate_extra_body_model_upper),
        ("mutate-extra-body-models-paid", _mutate_extra_body_models),
        ("mutate-base-url-proxy", _mutate_base_url_proxy),
        ("mutate-provider-remote-compat", _mutate_to_remote_compat),
    ]

    for label, mutate in mutation_cases:
        primary = ModelTarget(
            name="primary-free",
            provider="openrouter",
            model="meta/muse-ember-1.1:free",
            base_url=DEFAULT_OPENROUTER_BASE_URL,
            extra_body={"reasoning": {"effort": "low"}},
        )
        secondary = ModelTarget(
            name="secondary-free",
            provider="openrouter",
            model="nvidia/nemotron-3.5-super-vl:free",
            base_url=DEFAULT_OPENROUTER_BASE_URL,
            extra_body={"reasoning": {"enabled": False}},
        )
        spy = FakeLLM(
            responses={
                "primary-free": [_ok_outcome("p")],
                "secondary-free": [_ok_outcome("s")],
            }
        )
        router = LLMRouter(
            RouterConfig(chains={"explorer": [primary, secondary]}),
            spy,
            env={},
        )
        # Mutate secondary target after init: complete_structured must fail fast with 0 calls.
        mutate(secondary)

        with pytest.raises(PaidModelNotAllowedError):
            await router.complete_structured(
                role="explorer",
                messages=[{"role": "user", "content": "hi"}],
                response_model=_Reply,
                budget_key="src_mutate",
                daily_token_budget=10_000,
            )
        assert spy.invocations == [], f"0 transport calls expected for {label}"
        assert router.telemetry == [], f"0 attempts recorded expected for {label}"
        assert await router.budget_store.daily_total("source", "src_mutate") == 0


async def test_paid_model_guard_allows_loopback_openai_compat_and_fake_and_explicit_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Loopback openai_compat, fake, valid :free openrouter, and FAREN_ALLOW_PAID_MODELS=1 pass."""
    # Host helper truth table
    assert is_loopback_base_url("http://127.0.0.1:11434/v1") is True
    assert is_loopback_base_url("http://localhost:8000/v1") is True
    assert is_loopback_base_url("HTTP://LOCALHOST:8000/v1") is True
    assert is_loopback_base_url("http://[::1]:11434/v1") is True
    assert is_loopback_base_url("https://127.0.0.1/v1") is True
    assert is_loopback_base_url(None) is False
    assert is_loopback_base_url("") is False
    assert is_loopback_base_url("https://api.example.com/v1") is False
    assert is_loopback_base_url("http://127.0.0.1.evil.com/v1") is False
    assert is_loopback_base_url("http://127.0.0.1@evil.com/v1") is False
    assert is_loopback_base_url("ftp://127.0.0.1/v1") is False
    assert is_loopback_base_url("http://[::1") is False
    assert is_loopback_base_url("http://localhost:notaport/v1") is False

    assert is_openrouter_host(None) is True
    assert is_openrouter_host("https://openrouter.ai/api/v1") is True
    assert is_openrouter_host("https://OPENROUTER.AI/api/v1") is True
    assert is_openrouter_host("http://openrouter.ai/api/v1") is False
    assert is_openrouter_host("HTTP://OPENROUTER.AI/api/v1") is False
    assert is_openrouter_host("http://127.0.0.1:11434/v1") is False
    assert is_openrouter_host("https://evil.openrouter.ai/api/v1") is False
    assert is_openrouter_host("https://openrouter.ai.evil.com/api/v1") is False
    assert is_openrouter_host("https://openrouter.ai@evil.com/api/v1") is False
    assert is_openrouter_host("") is False
    assert is_openrouter_host("ftp://openrouter.ai/api/v1") is False

    # 1. Loopback openai_compat (Ollama / local stub) allowed without FAREN_ALLOW_PAID_MODELS.
    for url in (
        "http://127.0.0.1:11434/v1",
        "http://localhost:11434/v1",
        "http://[::1]:11434/v1",
    ):
        ollama_target = ModelTarget(
            name="local-ollama",
            provider="openai_compat",
            model="llama3.2",
            base_url=url,
        )
        assert_target_billing_allowed(ollama_target, env={})

    # 2. provider="fake" is always allowed even with paid slug and route override.
    fake_target = ModelTarget(
        name="fake-any",
        provider="fake",
        model="openai/gpt-4o",
        base_url="https://api.example.com/v1",
        extra_body={"route": "fallback"},
    )
    assert_target_billing_allowed(fake_target, env={})

    # 3. Valid OpenRouter :free target with all-:free extra_body.models passes.
    valid_or_target = ModelTarget(
        name="or-free-models",
        provider="openrouter",
        model="meta/muse-ember-1.1:free",
        base_url=None,
        extra_body={
            "reasoning": {"effort": "low"},
            "models": ["meta/muse-ember-1.1:free", "nvidia/nemotron-3.5-super-vl:free"],
        },
    )
    assert_target_billing_allowed(valid_or_target, env={})

    # 4. OpenRouter pointing at loopback is rejected without FAREN_ALLOW_PAID_MODELS=1.
    or_loopback = ModelTarget(
        name="or-loopback",
        provider="openrouter",
        model="llama3.2",
        base_url="http://127.0.0.1:11434/v1",
    )
    with pytest.raises(PaidModelNotAllowedError):
        assert_target_billing_allowed(or_loopback, env={})

    # 5. Non-"1" env values do NOT unlock paid models.
    paid_or = ModelTarget(
        name="or-paid",
        provider="openrouter",
        model="openai/gpt-4o",
        base_url=DEFAULT_OPENROUTER_BASE_URL,
        extra_body={"route": "fallback"},
    )
    remote_compat = ModelTarget(
        name="remote-compat",
        provider="openai_compat",
        model="gpt-4o",
        base_url="https://api.example.com/v1",
    )
    for falsy_value in ("0", "true", "TRUE", "yes", "1 ", ""):
        with pytest.raises(PaidModelNotAllowedError):
            assert_target_billing_allowed(paid_or, env={FAREN_ALLOW_PAID_MODELS_ENV: falsy_value})
        with pytest.raises(PaidModelNotAllowedError):
            assert_target_billing_allowed(
                remote_compat, env={FAREN_ALLOW_PAID_MODELS_ENV: falsy_value}
            )

    # 6. Explicit FAREN_ALLOW_PAID_MODELS="1" unlocks both remote openrouter & openai_compat.
    assert_target_billing_allowed(paid_or, env={FAREN_ALLOW_PAID_MODELS_ENV: "1"})
    assert_target_billing_allowed(remote_compat, env={FAREN_ALLOW_PAID_MODELS_ENV: "1"})

    # Also test process os.environ fallback when env=None on LLMRouter.
    monkeypatch.setenv(FAREN_ALLOW_PAID_MODELS_ENV, "1")
    fake = FakeLLM(responses={"or-paid": [_ok_outcome("unlocked")]})
    router = LLMRouter(RouterConfig(chains={"analyst": [paid_or]}), fake)
    res = await router.complete_structured(
        role="analyst",
        messages=[{"role": "user", "content": "hi"}],
        response_model=_Reply,
        budget_key="src_paid_ok",
    )
    assert res.parsed.answer == "unlocked"

    # Unsetting env var dynamically causes invoke-time guard on the same router to block!
    monkeypatch.delenv(FAREN_ALLOW_PAID_MODELS_ENV, raising=False)
    with pytest.raises(PaidModelNotAllowedError):
        await router.complete_structured(
            role="analyst",
            messages=[{"role": "user", "content": "hi again"}],
            response_model=_Reply,
            budget_key="src_paid_blocked",
        )
    assert len(fake.invocations) == 1


def test_default_free_router_config_sets_reasoning_extra_body_and_distinct_canary_primary() -> None:
    """default_free_router_config sets :free slugs, reasoning caps, and distinct canary primary."""
    synthetic_key = "sk-or-v1-SYNTHETIC-DEFAULT-CONFIG-KEY"
    cfg = default_free_router_config(api_key=synthetic_key)

    assert set(cfg.chains.keys()) == {"explorer", "repairer", "analyst", "canary"}

    seen_models: dict[str, dict[str, Any]] = {}
    for role, chain in cfg.chains.items():
        assert len(chain) >= 2, f"Role {role} must have primary + fallback"
        for target in chain:
            assert target.provider == "openrouter"
            assert target.base_url == DEFAULT_OPENROUTER_BASE_URL
            assert target.model.endswith(":free")
            assert target.api_key.get_secret_value() == synthetic_key
            assert "reasoning" in target.extra_body
            assert_target_billing_allowed(target, env={})
            seen_models[target.model] = target.extra_body

    # ADR-002 Spike 2 verified reasoning caps:
    assert seen_models == {
        "nvidia/nemotron-3.5-super-vl:free": {"reasoning": {"enabled": False}},
        "nvidia/nemotron-3.5-lightning:free": {"reasoning": {"enabled": False}},
    }

    # Explorer vs Canary MUST use distinct primary targets for independent verification.
    explorer_primary = cfg.chains["explorer"][0]
    canary_primary = cfg.chains["canary"][0]
    assert explorer_primary.model != canary_primary.model
    assert explorer_primary.name != canary_primary.name

    # Router accepts unmodified default_free_router_config under default strict guard (env={}).
    router = LLMRouter(cfg, FakeLLM(), env={})
    assert len(router.config.chains) == 4

    # Mutating one role's target extra_body must not leak into another role's target.
    cfg.chains["explorer"][0].extra_body["custom_flag"] = True
    assert "custom_flag" not in cfg.chains["repairer"][0].extra_body
    with pytest.raises(PaidModelNotAllowedError):
        assert_target_billing_allowed(cfg.chains["explorer"][0], env={})
    assert_target_billing_allowed(cfg.chains["repairer"][0], env={})


async def test_paid_model_guard_enforces_extra_body_allowlist_strict_slug_and_https_openrouter(
    tmp_path: Path,
) -> None:
    """I1: enforce extra_body allowlist, strict single-colon :free slug regex, and https host."""
    fable_probes: list[tuple[str, ModelTarget]] = [
        (
            "extra-body-plugins",
            ModelTarget(
                name="or-plugins",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url=DEFAULT_OPENROUTER_BASE_URL,
                extra_body={"plugins": [{"id": "web"}]},
            ),
        ),
        (
            "extra-body-web-search-options",
            ModelTarget(
                name="or-web-search",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url=DEFAULT_OPENROUTER_BASE_URL,
                extra_body={"web_search_options": {"search_context_size": "low"}},
            ),
        ),
        (
            "extra-body-preset",
            ModelTarget(
                name="or-preset",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url=DEFAULT_OPENROUTER_BASE_URL,
                extra_body={"preset": "@preset/my-paid-preset"},
            ),
        ),
        (
            "multi-colon-online-free-model",
            ModelTarget(
                name="or-online-free",
                provider="openrouter",
                model="a/b:online:free",
                base_url=DEFAULT_OPENROUTER_BASE_URL,
            ),
        ),
        (
            "multi-colon-online-free-in-extra-body-models",
            ModelTarget(
                name="or-models-online-free",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url=DEFAULT_OPENROUTER_BASE_URL,
                extra_body={"models": ["a/b:online:free"]},
            ),
        ),
        (
            "http-cleartext-openrouter-base-url",
            ModelTarget(
                name="or-http",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url="http://openrouter.ai/api/v1",
            ),
        ),
    ]

    extra_rejected_variants: list[tuple[str, ModelTarget]] = [
        (
            "extra-body-plugins-padded-upper",
            ModelTarget(
                name="or-plugins-upper",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={" PLUGINS ": [{"id": "web"}]},
            ),
        ),
        (
            "extra-body-unknown-key",
            ModelTarget(
                name="or-unknown-key",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"transforms": ["middle-out"]},
            ),
        ),
        (
            "slug-missing-vendor-slash",
            ModelTarget(
                name="or-no-slash",
                provider="openrouter",
                model="foo:free",
            ),
        ),
        (
            "slug-multi-colon-nitro",
            ModelTarget(
                name="or-nitro-free",
                provider="openrouter",
                model="a/b:nitro:free",
            ),
        ),
        (
            "slug-extra-slash",
            ModelTarget(
                name="or-extra-slash",
                provider="openrouter",
                model="a/b/c:free",
            ),
        ),
        (
            "slug-trailing-newline",
            ModelTarget(
                name="or-trailing-nl",
                provider="openrouter",
                model="a/b:free\n",
            ),
        ),
        (
            "slug-leading-whitespace",
            ModelTarget(
                name="or-leading-ws",
                provider="openrouter",
                model=" a/b:free",
            ),
        ),
        (
            "slug-uppercase-free",
            ModelTarget(
                name="or-upper-free",
                provider="openrouter",
                model="a/b:FREE",
            ),
        ),
        (
            "extra-body-models-no-slash",
            ModelTarget(
                name="or-models-no-slash",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"models": ["meta/muse-ember-1.1:free", "foo:free"]},
            ),
        ),
        (
            "extra-body-models-upper-multi-colon",
            ModelTarget(
                name="or-models-upper-online",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"MODELS": ["a/b:online:free"]},
            ),
        ),
        (
            "extra-body-models-padded-paid",
            ModelTarget(
                name="or-models-padded-paid",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={" models ": ["openai/gpt-4o"]},
            ),
        ),
    ]

    # 1. All 5 Fable probes + edge variants are BLOCKED under default env={} at load/init time.
    for label, bad_target in [*fable_probes, *extra_rejected_variants]:
        with pytest.raises(PaidModelNotAllowedError, match=r".+"):
            assert_target_billing_allowed(bad_target, env={})

        spy = FakeLLM(responses={bad_target.name: [_ok_outcome()]})
        with pytest.raises(PaidModelNotAllowedError):
            LLMRouter(RouterConfig(chains={"explorer": [bad_target]}), spy, env={})
        assert spy.invocations == [], f"0 calls expected on init rejection for {label}"

    # 2. All 5 Fable probes are BLOCKED on SQLite load (ModelConfigRepository.list_chains)
    #    with env={}, and ALLOWED with FAREN_ALLOW_PAID_MODELS="1".
    db = Database(tmp_path / "i1_probes.db")
    await db.initialize()
    try:
        for label, probe_target in fable_probes:

            def _seed_probe(
                conn: sqlite3.Connection,
                target_to_seed: ModelTarget = probe_target,
            ) -> None:
                conn.execute("DELETE FROM model_configs")
                ModelConfigRepository.upsert_targets(conn, "explorer", [target_to_seed])

            await db.run(_seed_probe)
            with pytest.raises(PaidModelNotAllowedError):
                await db.run(lambda conn: ModelConfigRepository.list_chains(conn, env={}))

            if label == "http-cleartext-openrouter-base-url":
                # M5 C1: Cleartext http://openrouter.ai MUST remain blocked even when paid models
                # are unlocked (prevents OPENROUTER_API_KEY cleartext exposure).
                with pytest.raises(PaidModelNotAllowedError):
                    await db.run(
                        lambda conn: ModelConfigRepository.list_chains(
                            conn, env={FAREN_ALLOW_PAID_MODELS_ENV: "1"}
                        )
                    )
            else:
                unlocked_cfg = await db.run(
                    lambda conn: ModelConfigRepository.list_chains(
                        conn, env={FAREN_ALLOW_PAID_MODELS_ENV: "1"}
                    )
                )
                assert [t.name for t in unlocked_cfg.chains["explorer"]] == [probe_target.name], (
                    label
                )
    finally:
        await db.close()

    # 3. All 5 Fable probes are BLOCKED at invoke time after post-init mutation (0 calls/budget).
    def _mut_plugins(target: ModelTarget) -> None:
        target.extra_body["plugins"] = [{"id": "web"}]

    def _mut_web_search(target: ModelTarget) -> None:
        target.extra_body["web_search_options"] = {"search_context_size": "low"}

    def _mut_preset(target: ModelTarget) -> None:
        target.extra_body["preset"] = "@preset/my-paid-preset"

    def _mut_online_slug(target: ModelTarget) -> None:
        target.model = "a/b:online:free"

    def _mut_models_online_slug(target: ModelTarget) -> None:
        target.extra_body["models"] = ["a/b:online:free"]

    def _mut_http_base_url(target: ModelTarget) -> None:
        target.base_url = "http://openrouter.ai/api/v1"

    def _mut_non_str_extra_key(target: ModelTarget) -> None:
        raw_extra: dict[Any, Any] = target.extra_body
        raw_extra[123] = "non-str"

    invoke_mutations: list[tuple[str, Callable[[ModelTarget], None]]] = [
        ("mutate-plugins", _mut_plugins),
        ("mutate-web-search-options", _mut_web_search),
        ("mutate-preset", _mut_preset),
        ("mutate-online-slug", _mut_online_slug),
        ("mutate-models-online-slug", _mut_models_online_slug),
        ("mutate-http-base-url", _mut_http_base_url),
        ("mutate-non-str-extra-key", _mut_non_str_extra_key),
    ]
    for label, mutate in invoke_mutations:
        target = ModelTarget(
            name="invoke-guard-target",
            provider="openrouter",
            model="meta/muse-ember-1.1:free",
            base_url=DEFAULT_OPENROUTER_BASE_URL,
            extra_body={"reasoning": {"effort": "low"}},
        )
        spy = FakeLLM(responses={"invoke-guard-target": [_ok_outcome("blocked")]})
        router = LLMRouter(RouterConfig(chains={"explorer": [target]}), spy, env={})
        mutate(target)

        with pytest.raises(PaidModelNotAllowedError):
            await router.complete_structured(
                role="explorer",
                messages=[{"role": "user", "content": "hi"}],
                response_model=_Reply,
                budget_key="src_i1_invoke_guard",
                daily_token_budget=10_000,
            )
        assert spy.invocations == [], f"0 transport calls expected for {label}"
        assert router.telemetry == [], f"0 telemetry records expected for {label}"
        assert await router.budget_store.daily_total("source", "src_i1_invoke_guard") == 0

    # 4. Paid-model probes are ALLOWED when FAREN_ALLOW_PAID_MODELS="1", while cleartext
    #    http://openrouter.ai MUST remain blocked unconditionally (M5 C1).
    for label, probe_target in fable_probes:
        if label == "http-cleartext-openrouter-base-url":
            with pytest.raises(PaidModelNotAllowedError):
                assert_target_billing_allowed(probe_target, env={FAREN_ALLOW_PAID_MODELS_ENV: "1"})
            continue
        assert_target_billing_allowed(probe_target, env={FAREN_ALLOW_PAID_MODELS_ENV: "1"})
        spy = FakeLLM(responses={probe_target.name: [_ok_outcome(f"ok-{label}")]})
        unlocked_router = LLMRouter(
            RouterConfig(chains={"analyst": [probe_target]}),
            spy,
            env={FAREN_ALLOW_PAID_MODELS_ENV: "1"},
        )
        result = await unlocked_router.complete_structured(
            role="analyst",
            messages=[{"role": "user", "content": "allowed with override"}],
            response_model=_Reply,
            budget_key=f"src_i1_allowed_{label}",
        )
        assert result.parsed == _Reply(answer=f"ok-{label}")

    # 5. All 5 allowlisted extra_body keys + default_free_router_config remain ALLOWED under env={}.
    allowlisted_target = ModelTarget(
        name="or-allowlist-all",
        provider="openrouter",
        model="meta/muse-ember-1.1:free",
        base_url=DEFAULT_OPENROUTER_BASE_URL,
        extra_body={
            "reasoning": {"effort": "low"},
            "include_reasoning": False,
            "usage": {"include": True},
            "provider": {"allow_fallbacks": True},
            "models": ["meta/muse-ember-1.1:free", "nvidia/nemotron-3.5-super-vl:free"],
        },
    )
    assert_target_billing_allowed(allowlisted_target, env={})
    allow_spy = FakeLLM(responses={"or-allowlist-all": [_ok_outcome("allowlist-ok")]})
    allow_router = LLMRouter(
        RouterConfig(chains={"explorer": [allowlisted_target]}), allow_spy, env={}
    )
    allow_res = await allow_router.complete_structured(
        role="explorer",
        messages=[{"role": "user", "content": "allowlist check"}],
        response_model=_Reply,
        budget_key="src_i1_allowlist",
    )
    assert allow_res.parsed == _Reply(answer="allowlist-ok")

    default_cfg = default_free_router_config(api_key="sk-or-v1-SYNTHETIC-I1-DEFAULT")
    default_router = LLMRouter(default_cfg, FakeLLM(), env={})
    assert len(default_router.config.chains) == 4


async def test_model_config_repository_round_trip_and_disabled_filtering(tmp_path: Path) -> None:
    """ModelConfigRepository persists, orders, filters disabled rows, hides keys, guards load."""
    db = Database(tmp_path / "faren.db")
    await db.initialize()
    secret_in_mem = "sk-or-v1-SYNTHETIC-NEVER-PERSIST-9999"
    fixed_now = datetime(2026, 12, 10, 8, 30, 0, tzinfo=UTC)

    explorer_primary = ModelTarget(
        name="or-muse",
        provider="openrouter",
        model="meta/muse-ember-1.1:free",
        base_url=DEFAULT_OPENROUTER_BASE_URL,
        api_key=SecretStr(secret_in_mem),
        extra_body={"reasoning": {"effort": "low"}},
        supports_structured_output=True,
        response_format_mode="json_object",
        timeout_s=25.0,
        max_tokens=2048,
    )
    explorer_fallback = ModelTarget(
        name="or-nemotron",
        provider="openrouter",
        model="nvidia/nemotron-3.5-super-vl:free",
        base_url=DEFAULT_OPENROUTER_BASE_URL,
        api_key=SecretStr(secret_in_mem),
        extra_body={"reasoning": {"enabled": False}},
        supports_structured_output=False,
        response_format_mode="prompt_fenced",
        timeout_s=40.0,
        max_tokens=4096,
    )
    canary_local = ModelTarget(
        name="local-ollama",
        provider="openai_compat",
        model="llama3.2",
        base_url="http://127.0.0.1:11434/v1",
        api_key=SecretStr("local-key-never-stored"),
        extra_body={},
        timeout_s=15.0,
        max_tokens=1024,
    )
    disabled_paid = ModelTarget(
        name="paid-disabled",
        provider="openrouter",
        model="openai/gpt-4o",
        base_url=DEFAULT_OPENROUTER_BASE_URL,
    )

    try:
        # 1. Upsert targets across roles (and verify duplicate names in one batch are rejected).
        def _seed(conn: sqlite3.Connection) -> None:
            ModelConfigRepository.upsert_targets(
                conn,
                "explorer",
                [explorer_primary, explorer_fallback],
                now=fixed_now,
            )
            ModelConfigRepository.upsert_targets(
                conn,
                "canary",
                [canary_local],
                now=fixed_now,
            )
            ModelConfigRepository.upsert_targets(
                conn,
                "analyst",
                [disabled_paid],
                enabled=False,
                now=fixed_now,
            )

        await db.run(_seed)

        # Verify raw DB never stores any API key.
        def _inspect_raw_db(conn: sqlite3.Connection) -> list[str]:
            rows = conn.execute("SELECT * FROM model_configs").fetchall()
            return ["|".join(str(cell) for cell in tuple(row)) for row in rows]

        raw_dump = "\n".join(await db.run(_inspect_raw_db))
        assert secret_in_mem not in raw_dump
        assert "local-key-never-stored" not in raw_dump

        # 2. Load chains with resolver and strict env={}: disabled paid target is filtered cleanly.
        resolved_calls: list[tuple[ProviderKind, str]] = []

        def _resolver(provider: ProviderKind, target_name: str) -> str:
            resolved_calls.append((provider, target_name))
            if provider == "openrouter":
                return "sk-or-v1-SYNTHETIC-RESOLVED-KEY"
            return ""

        loaded = await db.run(
            lambda conn: ModelConfigRepository.list_chains(
                conn,
                api_key_resolver=_resolver,
                env={},
            )
        )
        assert set(loaded.chains.keys()) == {"explorer", "canary"}
        assert [t.name for t in loaded.chains["explorer"]] == ["or-muse", "or-nemotron"]
        assert loaded.chains["explorer"][0].model == "meta/muse-ember-1.1:free"
        assert loaded.chains["explorer"][0].extra_body == {"reasoning": {"effort": "low"}}
        assert loaded.chains["explorer"][0].timeout_s == 25.0
        assert loaded.chains["explorer"][0].max_tokens == 2048
        assert loaded.chains["explorer"][0].api_key.get_secret_value() == (
            "sk-or-v1-SYNTHETIC-RESOLVED-KEY"
        )
        assert loaded.chains["explorer"][1].supports_structured_output is False
        assert loaded.chains["explorer"][1].response_format_mode == "prompt_fenced"
        assert loaded.chains["explorer"][1].extra_body == {"reasoning": {"enabled": False}}
        assert loaded.chains["canary"][0].provider == "openai_compat"
        assert loaded.chains["canary"][0].base_url == "http://127.0.0.1:11434/v1"
        assert loaded.chains["canary"][0].api_key.get_secret_value() == ""
        assert ("openrouter", "or-muse") in resolved_calls

        # 3. Re-upsert reverses priority and updates fields idempotently; disable one target.
        def _update_and_disable(conn: sqlite3.Connection) -> None:
            reordered = [
                explorer_fallback.model_copy(update={"max_tokens": 3072}),
                explorer_primary,
            ]
            ModelConfigRepository.upsert_targets(conn, "explorer", reordered, now=fixed_now)
            updated = ModelConfigRepository.set_enabled(
                conn,
                "explorer",
                "or-muse",
                False,
                now=fixed_now,
            )
            assert updated is True
            missing = ModelConfigRepository.set_enabled(
                conn,
                "explorer",
                "does-not-exist",
                False,
                now=fixed_now,
            )
            assert missing is False

        await db.run(_update_and_disable)

        loaded_after = await db.run(lambda conn: ModelConfigRepository.list_chains(conn, env={}))
        assert [t.name for t in loaded_after.chains["explorer"]] == ["or-nemotron"]
        assert loaded_after.chains["explorer"][0].max_tokens == 3072

        all_explorer_rows = await db.run(
            lambda conn: ModelConfigRepository.list_rows(
                conn, role="explorer", include_disabled=True
            )
        )
        assert [(r.target_name, r.priority, r.enabled) for r in all_explorer_rows] == [
            ("or-nemotron", 0, True),
            ("or-muse", 1, False),
        ]

        # 4. Enabling a paid target causes list_chains(env={}) to raise PaidModelNotAllowedError,
        #    while FAREN_ALLOW_PAID_MODELS="1" permits loading it.
        await db.run(
            lambda conn: ModelConfigRepository.set_enabled(
                conn, "analyst", "paid-disabled", True, now=fixed_now
            )
        )
        with pytest.raises(PaidModelNotAllowedError):
            await db.run(lambda conn: ModelConfigRepository.list_chains(conn, env={}))

        unlocked = await db.run(
            lambda conn: ModelConfigRepository.list_chains(
                conn,
                env={FAREN_ALLOW_PAID_MODELS_ENV: "1"},
            )
        )
        assert [t.model for t in unlocked.chains["analyst"]] == ["openai/gpt-4o"]

        # 5. Duplicate target names in a single upsert_targets call fail loudly.
        with pytest.raises(ValueError, match="Duplicate target name"):
            await db.run(
                lambda conn: ModelConfigRepository.upsert_targets(
                    conn,
                    "repairer",
                    [explorer_primary, explorer_primary],
                )
            )

        # 6. Corrupt enum/JSON persisted directly in SQLite fails Pydantic validation on read (b3).
        def _insert_bad_row(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO model_configs (
                    role, priority, target_name, provider, model, extra_body_json, updated_at
                ) VALUES ('explorer', 99, 'bad-json', 'openrouter', 'm:free', '[1, 2]', ?)
                """,
                ("2026-12-10T08:30:00.000000Z",),
            )

        await db.run(_insert_bad_row)
        with pytest.raises((ValueError, ValidationError)):
            await db.run(lambda conn: ModelConfigRepository.list_rows(conn, role="explorer"))

        # Verify ModelConfigRow model validation rejects unknown role / provider too.
        with pytest.raises(ValidationError):
            ModelConfigRow.model_validate(
                {
                    "role": "unknown_role",
                    "priority": 0,
                    "target_name": "x",
                    "provider": "openrouter",
                    "model": "m:free",
                    "updated_at": fixed_now,
                }
            )

        # 7. Round-trip default_free_router_config via upsert_router_config into a fresh DB.
        db_defaults = Database(tmp_path / "defaults.db")
        await db_defaults.initialize()
        try:
            default_cfg = default_free_router_config(api_key="sk-or-v1-SYNTHETIC-DEFAULT-ONLY")
            await db_defaults.run(
                lambda conn: ModelConfigRepository.upsert_router_config(
                    conn, default_cfg, now=fixed_now
                )
            )
            reloaded_defaults = await db_defaults.run(
                lambda conn: ModelConfigRepository.list_chains(
                    conn,
                    env={OPENROUTER_API_KEY_ENV: "sk-or-v1-SYNTHETIC-FROM-ENV"},
                )
            )
            assert set(reloaded_defaults.chains.keys()) == {
                "explorer",
                "repairer",
                "analyst",
                "canary",
            }
            assert (
                reloaded_defaults.chains["explorer"][0].model
                != reloaded_defaults.chains["canary"][0].model
            )
            assert reloaded_defaults.chains["explorer"][0].extra_body == {
                "reasoning": {"enabled": False}
            }
            assert reloaded_defaults.chains["canary"][0].extra_body == {
                "reasoning": {"enabled": False}
            }
            assert (
                reloaded_defaults.chains["explorer"][0].api_key.get_secret_value()
                == "sk-or-v1-SYNTHETIC-FROM-ENV"
            )
        finally:
            await db_defaults.close()
    finally:
        await db.close()


def test_load_openrouter_api_key_reads_tmp_env_file_without_logging(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """load_openrouter_api_key reads env or tmp .env without mutating os.environ or logging."""
    assert FAREN_ALLOW_PAID_MODELS_ENV == "FAREN_ALLOW_PAID_MODELS"
    assert OPENROUTER_API_KEY_ENV == "OPENROUTER_API_KEY"
    assert DEFAULT_OPENROUTER_BASE_URL == "https://openrouter.ai/api/v1"
    assert DEFAULT_SECRETS_ENV_PATH == Path("~/.config/faren/.env")

    env_before = dict(os.environ)
    synthetic_file_key = "sk-or-v1-SYNTHETIC-FILE-KEY-ABC=123=="
    synthetic_env_key = "sk-or-v1-SYNTHETIC-ENV-KEY-987654"

    env_file = tmp_path / "faren.env"
    env_file.write_text(
        "\n".join(
            [
                "# Leading comment",
                "UNRELATED_KEY=hello",
                "# OPENROUTER_API_KEY=sk-or-v1-COMMENTED-OUT",
                f'export OPENROUTER_API_KEY="{synthetic_file_key}"  # inline comment',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    with caplog.at_level(logging.DEBUG):
        # 1. Reads from tmp_path .env when not in env mapping.
        loaded_from_file = load_openrouter_api_key(env={}, secrets_path=env_file)
        assert loaded_from_file == synthetic_file_key

        # 2. Process env overrides file value.
        loaded_from_env = load_openrouter_api_key(
            env={OPENROUTER_API_KEY_ENV: f"  {synthetic_env_key}  "},
            secrets_path=env_file,
        )
        assert loaded_from_env == synthetic_env_key

        # 3. Blank env value falls back to file.
        loaded_blank_env = load_openrouter_api_key(
            env={OPENROUTER_API_KEY_ENV: "   "},
            secrets_path=env_file,
        )
        assert loaded_blank_env == synthetic_file_key

        # 4. Single-quoted and unquoted with inline comment.
        single_quoted = tmp_path / "single.env"
        single_quoted.write_text(
            "OPENROUTER_API_KEY='sk-or-v1-SYNTHETIC-SINGLE' # trailing\n",
            encoding="utf-8",
        )
        assert load_openrouter_api_key(env={}, secrets_path=single_quoted) == (
            "sk-or-v1-SYNTHETIC-SINGLE"
        )

        unquoted = tmp_path / "unquoted.env"
        unquoted.write_text(
            "OPENROUTER_API_KEY=sk-or-v1-SYNTHETIC-UNQUOTED   # comment\n",
            encoding="utf-8",
        )
        assert load_openrouter_api_key(env={}, secrets_path=unquoted) == (
            "sk-or-v1-SYNTHETIC-UNQUOTED"
        )

        # 5. Missing file and empty assignment return None.
        assert load_openrouter_api_key(env={}, secrets_path=tmp_path / "missing.env") is None
        blank_file = tmp_path / "blank.env"
        blank_file.write_text('OPENROUTER_API_KEY=""\n', encoding="utf-8")
        assert load_openrouter_api_key(env={}, secrets_path=blank_file) is None

    # os.environ must NEVER be mutated, and synthetic secrets must NEVER be logged or printed.
    assert dict(os.environ) == env_before
    captured = capsys.readouterr()
    combined_output = f"{captured.out}\n{captured.err}\n{caplog.text}"
    for secret in (
        synthetic_file_key,
        synthetic_env_key,
        "sk-or-v1-SYNTHETIC-SINGLE",
        "sk-or-v1-SYNTHETIC-UNQUOTED",
    ):
        assert secret not in combined_output


def test_load_openrouter_api_key_honors_faren_secrets_path_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAREN_SECRETS_PATH overrides the default secrets path; explicit secrets_path wins."""
    import faren.llm.model_config as model_config_mod

    assert FAREN_SECRETS_PATH_ENV == "FAREN_SECRETS_PATH"
    override_file = tmp_path / "override.env"
    override_file.write_text("OPENROUTER_API_KEY=sk-or-v1-SYNTHETIC-OVERRIDE\n", encoding="utf-8")
    default_file = tmp_path / "default.env"
    default_file.write_text("OPENROUTER_API_KEY=sk-or-v1-SYNTHETIC-DEFAULT\n", encoding="utf-8")
    explicit_file = tmp_path / "explicit.env"
    explicit_file.write_text("OPENROUTER_API_KEY=sk-or-v1-SYNTHETIC-EXPLICIT\n", encoding="utf-8")
    monkeypatch.setattr(model_config_mod, "DEFAULT_SECRETS_ENV_PATH", default_file)

    # Unset or blank override falls back to the default path.
    assert resolve_secrets_env_path(env={}) == default_file
    assert resolve_secrets_env_path(env={FAREN_SECRETS_PATH_ENV: "   "}) == default_file
    assert load_openrouter_api_key(env={}) == "sk-or-v1-SYNTHETIC-DEFAULT"
    assert (
        load_openrouter_api_key(env={FAREN_SECRETS_PATH_ENV: " "}) == "sk-or-v1-SYNTHETIC-DEFAULT"
    )

    # Non-blank override is used when no explicit path is passed.
    override_env = {FAREN_SECRETS_PATH_ENV: str(override_file)}
    assert resolve_secrets_env_path(env=override_env) == override_file
    assert load_openrouter_api_key(env=override_env) == "sk-or-v1-SYNTHETIC-OVERRIDE"

    # Explicit secrets_path wins over the override; OPENROUTER_API_KEY env wins over both.
    assert (
        load_openrouter_api_key(env=override_env, secrets_path=explicit_file)
        == "sk-or-v1-SYNTHETIC-EXPLICIT"
    )
    assert (
        load_openrouter_api_key(
            env={**override_env, OPENROUTER_API_KEY_ENV: "sk-or-v1-SYNTHETIC-ENV"},
        )
        == "sk-or-v1-SYNTHETIC-ENV"
    )

    # Missing override file yields None rather than falling back to the default file.
    missing_env = {FAREN_SECRETS_PATH_ENV: str(tmp_path / "missing.env")}
    assert load_openrouter_api_key(env=missing_env) is None

    # The process environment is honored when env is omitted.
    monkeypatch.setenv(FAREN_SECRETS_PATH_ENV, str(override_file))
    assert load_openrouter_api_key() == "sk-or-v1-SYNTHETIC-OVERRIDE"


async def test_invoke_time_guard_blocks_mutated_target_before_http_budget_or_rpm(
    tmp_path: Path,
) -> None:
    """R7d e2e: invoke-time guard blocks mutated target before RPM, SQLite budget, or HTTP."""
    db = Database(tmp_path / "guard.db")
    await db.initialize()
    budget_store = SqliteTokenBudgetStore(db)
    rpm_limiter = KeyedRpmLimiter(requests_per_minute=1.0)

    try:
        async with FaultInjectionLLMStub() as stub:
            stub.enqueue_completion('{"answer": "should-never-be-sent"}')
            target = ModelTarget(
                name="stub-local",
                provider="openai_compat",
                model="llama3.2",
                base_url=stub.base_url,
                api_key=SecretStr("sk-or-v1-SYNTHETIC-GUARD-TEST"),
                timeout_s=5.0,
                max_tokens=256,
            )
            async with OpenAICompatTransport() as transport:
                router = LLMRouter(
                    RouterConfig(chains={"explorer": [target]}),
                    transport,
                    budget_store=budget_store,
                    rpm_limiter=rpm_limiter,
                    env={},
                )
                # Post-init mutation flips loopback openai_compat to remote openai_compat (B-R1a).
                target.base_url = "https://api.example.com/v1"
                target.model = "fake-slug:free"

                with pytest.raises(PaidModelNotAllowedError):
                    await router.complete_structured(
                        role="explorer",
                        messages=[{"role": "user", "content": "probe"}],
                        response_model=_Reply,
                        budget_key="src_guard_e2e",
                        daily_token_budget=10_000,
                    )

                assert stub.requests == []
                assert router.telemetry == []
                assert rpm_limiter.tracked_keys == frozenset()
                assert await budget_store.daily_total("source", "src_guard_e2e") == 0
                assert router.circuit_breaker.is_open("stub-local") is False

                # Mid-call mutation during self-correction validator blocks attempt 2 before HTTP.
                target.base_url = stub.base_url
                target.model = "llama3.2"
                stub.reset()
                stub.enqueue_completion('{"answer": "bad"}')
                stub.enqueue_completion('{"answer": "should-never-be-reached"}')

                async def _mutating_validator(_parsed: _Reply) -> None:
                    target.base_url = "https://api.example.com/v1"
                    raise ModelCorrectableError("force self-correction retry")

                with pytest.raises(PaidModelNotAllowedError):
                    await router.complete_structured(
                        role="explorer",
                        messages=[{"role": "user", "content": "probe-mid-call"}],
                        response_model=_Reply,
                        budget_key="src_guard_midcall",
                        daily_token_budget=10_000,
                        validator=_mutating_validator,
                    )

                assert stub.request_count == 1
    finally:
        await db.close()


def test_redact_secrets_single_pass_alternation_does_not_corrupt_redacted_token() -> None:
    """Single-pass longest-first regex alternation prevents short secrets corrupting [REDACTED]."""
    long_secret = "sk-or-v1-SYNTHETIC-CANARY-998877665544"
    # Substrings of "[REDACTED]" would corrupt the replacement token under sequential .replace().
    raw = (
        f"header=Bearer {long_secret} code=RED status=ACT word=REDACTED "
        "prefix=Bearer foo-extended-token"
    )
    scrubbed = redact_secrets(raw, [long_secret, "RED", "ACT", "REDACTED", "foo"])

    assert long_secret not in scrubbed
    assert "foo-extended-token" not in scrubbed
    assert "[[REDACTED]" not in scrubbed
    assert "[RED[REDACTED]" not in scrubbed
    assert scrubbed == (
        f"header=Bearer {REDACTED_TOKEN} code={REDACTED_TOKEN} "
        f"status={REDACTED_TOKEN} word={REDACTED_TOKEN} prefix=Bearer {REDACTED_TOKEN}"
    )
    # Repeated redaction with short secrets remains strictly idempotent.
    assert redact_secrets(scrubbed, [long_secret, "RED", "ACT", "REDACTED", "foo"]) == scrubbed

    # Overlapping explicit secrets match the longest secret first without leaving trailing shards.
    overlap_scrubbed = redact_secrets(
        "token=custom-opaque-secret-long-999",
        ["custom-opaque", "custom-opaque-secret-long-999"],
    )
    assert overlap_scrubbed == f"token={REDACTED_TOKEN}"


async def test_synthetic_api_key_never_leaks_across_logs_child_loggers_telemetry_exceptions_and_sse(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Opus #15 / b1: synthetic key never leaks across logs, telemetry, errors, or SSE."""
    synthetic_key = "sk-or-v1-SYNTHETIC-CANARY-998877665544"
    opaque_cross_key = "opaque-cross-chain-secret-778899"
    original_factory = logging.getLogRecordFactory()

    # 1. Verify handler-level SecretRedactionFilter scrubs child loggers propagating to root
    #    even BEFORE install_log_record_redaction is enabled.
    handler_stream = io.StringIO()
    handler = logging.StreamHandler(handler_stream)
    handler.setFormatter(logging.Formatter("%(name)s:%(levelname)s:%(message)s"))
    redaction_filter = install_secret_redaction_on_handler(
        handler, [synthetic_key, opaque_cross_key]
    )
    assert isinstance(redaction_filter, SecretRedactionFilter)
    caplog_filter = install_secret_redaction_on_handler(
        caplog.handler, [synthetic_key, opaque_cross_key]
    )

    child_names = ("openai._base_client", "httpx._client", "faren.llm.openai_transport")
    child_loggers = [logging.getLogger(name) for name in child_names]
    saved_logger_states = [(lg, lg.level, lg.propagate) for lg in child_loggers]
    root_logger = logging.getLogger()
    saved_root_level = root_logger.level
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.DEBUG)
    for lg in child_loggers:
        lg.setLevel(logging.DEBUG)
        lg.propagate = True

    uninstall_factory: Callable[[], None] | None = None
    try:
        # Phase 1: Handler-level filter ONLY (no LogRecordFactory yet).
        with caplog.at_level(logging.DEBUG):
            logging.getLogger("openai._base_client").debug(
                "HTTP request Authorization: Bearer %s", synthetic_key
            )
            logging.getLogger("httpx._client").info(
                "Upstream echoed key=%s and cross=%s", synthetic_key, opaque_cross_key
            )
            try:
                raise RuntimeError(f"Connection failed for {synthetic_key} ({opaque_cross_key})")
            except RuntimeError:
                logging.getLogger("faren.llm.openai_transport").exception(
                    "Transport boom %s", synthetic_key
                )

        handler_output_before_factory = handler_stream.getvalue()
        assert synthetic_key not in handler_output_before_factory
        assert opaque_cross_key not in handler_output_before_factory
        assert REDACTED_TOKEN in handler_output_before_factory
        assert synthetic_key not in caplog.text
        assert opaque_cross_key not in caplog.text

        # Phase 2: Remove handler filter from caplog.handler and prove LogRecordFactory (b1)
        # scrubs child loggers process-wide even for handlers without filters.
        caplog.handler.removeFilter(caplog_filter)
        uninstall_factory = install_log_record_redaction([synthetic_key, opaque_cross_key])
        caplog.clear()

        with caplog.at_level(logging.DEBUG):
            logging.getLogger("openai._base_client").warning(
                "Child logger explicit canary: Authorization: Bearer %s", synthetic_key
            )
            logging.getLogger("httpx._client").debug(
                "HTTPX child logger canary: %s / %s", synthetic_key, opaque_cross_key
            )
            logging.getLogger("faren.llm.openai_transport").warning(
                "FarenAI transport canary: %s", synthetic_key
            )

            async with FaultInjectionLLMStub() as stub:
                # Part A: 401 echoing Authorization header -> 500 echoing key -> 200 fallback.
                stub.enqueue_echo_auth_error(401)
                stub.enqueue_status(
                    500,
                    body={
                        "error": {
                            "message": (
                                f"Server crash echoing {synthetic_key} and {opaque_cross_key}"
                            )
                        }
                    },
                )
                stub.enqueue_completion('{"answer": "fallback-recovered"}')

                primary = ModelTarget(
                    name="stub-primary-401",
                    provider="openai_compat",
                    model="llama3.2",
                    base_url=stub.base_url,
                    api_key=SecretStr(synthetic_key),
                    timeout_s=5.0,
                    max_tokens=256,
                )
                secondary = ModelTarget(
                    name="stub-secondary-500",
                    provider="openai_compat",
                    model="llama3.2",
                    base_url=stub.base_url,
                    api_key=SecretStr(synthetic_key),
                    timeout_s=5.0,
                    max_tokens=256,
                )
                fallback = ModelTarget(
                    name="stub-fallback-200",
                    provider="openai_compat",
                    model="llama3.2",
                    base_url=stub.base_url,
                    api_key=SecretStr(synthetic_key),
                    timeout_s=5.0,
                    max_tokens=256,
                )
                other_role_target = ModelTarget(
                    name="other-role-opaque",
                    provider="openai_compat",
                    model="llama3.2",
                    base_url=stub.base_url,
                    api_key=SecretStr(opaque_cross_key),
                    timeout_s=5.0,
                    max_tokens=256,
                )

                async with OpenAICompatTransport() as transport:
                    router = LLMRouter(
                        RouterConfig(
                            chains={
                                "explorer": [primary, secondary, fallback],
                                "canary": [other_role_target],
                            },
                            pass_backoff_s=0.0,
                        ),
                        transport,
                        env={},
                    )

                    result = await router.complete_structured(
                        role="explorer",
                        messages=[{"role": "user", "content": "audit redaction"}],
                        response_model=_Reply,
                        budget_key="src_redaction_failover",
                    )

                    assert result.parsed == _Reply(answer="fallback-recovered")
                    assert [a.status for a in result.attempts] == [
                        "client_error",
                        "server_error",
                        "ok",
                    ]
                    assert stub.request_count == 3

                    telemetry_json = json.dumps(
                        [a.model_dump(mode="json") for a in router.telemetry]
                    )
                    assert synthetic_key not in telemetry_json
                    assert opaque_cross_key not in telemetry_json
                    assert REDACTED_TOKEN in telemetry_json

                    # Part B: Solo failing chain -> LLMChainExhaustedError + SSE payloads.
                    stub.reset()

                    def _echo_both_401(req: RecordedStubRequest) -> StubResponse:
                        auth_header = req.headers.get("authorization", "")
                        return StubResponse(
                            status_code=401,
                            json_body={
                                "error": {
                                    "message": (
                                        f"Unauthorized {auth_header} / cross={opaque_cross_key}"
                                    ),
                                    "code": 401,
                                }
                            },
                        )

                    stub.enqueue(_echo_both_401)

                    solo_router = LLMRouter(
                        RouterConfig(
                            chains={
                                "analyst": [primary],
                                "canary": [other_role_target],
                            },
                            pass_backoff_s=0.0,
                        ),
                        transport,
                        env={},
                    )

                    with pytest.raises(LLMChainExhaustedError) as solo_exc_info:
                        await solo_router.complete_structured(
                            role="analyst",
                            messages=[{"role": "user", "content": "solo failing 401"}],
                            response_model=_Reply,
                            budget_key="src_redaction_solo_401",
                        )

                    exhausted_err = solo_exc_info.value
                    exhausted_tb = "".join(
                        traceback.format_exception(
                            type(exhausted_err), exhausted_err, exhausted_err.__traceback__
                        )
                    )
                    solo_telemetry_json = json.dumps(
                        [a.model_dump(mode="json") for a in solo_router.telemetry]
                    )
                    solo_attempts_json = json.dumps(
                        [a.model_dump(mode="json") for a in exhausted_err.attempts]
                    )

                    for surface in (
                        str(exhausted_err),
                        exhausted_err.last_error or "",
                        str(exhausted_err.last_exception or ""),
                        exhausted_tb,
                        solo_telemetry_json,
                        solo_attempts_json,
                    ):
                        assert synthetic_key not in surface
                        assert opaque_cross_key not in surface
                    assert REDACTED_TOKEN in str(exhausted_err)

                    # Part C: HTTP 200 schema-invalid JSON echoing synthetic key -> ValidationError.
                    stub.reset()
                    stub.enqueue_completion(
                        f'{{"wrong_field": "{synthetic_key}", "cross": "{opaque_cross_key}"}}'
                    )
                    val_router = LLMRouter(
                        RouterConfig(
                            chains={
                                "repairer": [primary],
                                "canary": [other_role_target],
                            },
                            max_self_corrections_per_call=0,
                            pass_backoff_s=0.0,
                        ),
                        transport,
                        env={},
                    )
                    with pytest.raises(LLMChainExhaustedError) as val_exc_info:
                        await val_router.complete_structured(
                            role="repairer",
                            messages=[{"role": "user", "content": "bad schema"}],
                            response_model=_Reply,
                            budget_key="src_redaction_validation",
                            allow_self_correction=False,
                            max_total_attempts=1,
                        )
                    val_err = val_exc_info.value
                    val_telemetry_json = json.dumps(
                        [a.model_dump(mode="json") for a in val_router.telemetry]
                    )
                    for surface in (
                        str(val_err),
                        val_err.last_error or "",
                        str(val_err.last_exception or ""),
                        val_telemetry_json,
                    ):
                        assert synthetic_key not in surface
                        assert opaque_cross_key not in surface
                    assert REDACTED_TOKEN in val_telemetry_json

                    # Part D: Serialized SSE event payloads via real EventBus.
                    bus = EventBus()
                    async with bus.subscribe(radar_id="rad_redaction") as sub:
                        health_event = make_health_changed_event(
                            "src_redaction_solo_401",
                            "run_redaction_1",
                            previous_state="healthy",
                            new_state="needs_attention",
                            reason=str(exhausted_err),
                            consecutive_suspect_runs=1,
                            radar_id="rad_redaction",
                        )
                        finished_event = make_run_finished_event(
                            "src_redaction_solo_401",
                            "run_redaction_1",
                            status="needs_attention",
                            records_extracted=0,
                            changes_detected=0,
                            health_state="needs_attention",
                            is_stale=True,
                            duration_ms=42.5,
                            radar_id="rad_redaction",
                        )
                        assert bus.publish(health_event) == 1
                        assert bus.publish(finished_event) == 1

                        received_health = await anext(sub)
                        received_finished = await anext(sub)
                        sse_payloads = "\n".join(
                            [
                                received_health.model_dump_json(),
                                format_sse_frame(received_health),
                                received_finished.model_dump_json(),
                                format_sse_frame(received_finished),
                            ]
                        )
                        assert synthetic_key not in sse_payloads
                        assert opaque_cross_key not in sse_payloads
                        assert REDACTED_TOKEN in sse_payloads

        # 3. Verify ZERO synthetic key occurrences across caplog and handler formatted logs.
        all_log_surfaces = "\n".join(
            [
                caplog.text,
                handler_stream.getvalue(),
                *[r.getMessage() for r in caplog.records],
                *[r.exc_text or "" for r in caplog.records],
            ]
        )
        assert synthetic_key not in all_log_surfaces
        assert opaque_cross_key not in all_log_surfaces
        assert REDACTED_TOKEN in caplog.text
        assert any(r.name == "openai._base_client" for r in caplog.records)
        assert any(r.name == "httpx._client" for r in caplog.records)
        assert any(r.name == "faren.llm.openai_transport" for r in caplog.records)
    finally:
        if uninstall_factory is not None:
            uninstall_factory()
        logging.setLogRecordFactory(original_factory)
        caplog.handler.removeFilter(caplog_filter)
        root_logger.removeHandler(handler)
        root_logger.setLevel(saved_root_level)
        for lg, prev_level, prev_propagate in saved_logger_states:
            lg.setLevel(prev_level)
            lg.propagate = prev_propagate


async def test_llm_router_redacts_all_error_paths_and_post_init_mutated_keys() -> None:
    """LLMRouter scrubs every AttemptRecord.error_message and exception path, even mutated keys."""
    initial_secret = "opaque-initial-router-secret-111"
    mutated_secret = "opaque-post-init-mutated-secret-222"
    bearer_secret = "sk-or-v1-SYNTHETIC-ROUTER-PATH-333"

    # 1. Post-init mutated api_key + transport/provider/validation errors + self-correction.
    target_a = ModelTarget(
        name="target-a",
        provider="fake",
        model="fake-a",
        api_key=SecretStr(initial_secret),
    )
    target_b = ModelTarget(
        name="target-b",
        provider="fake",
        model="fake-b",
        api_key=SecretStr(bearer_secret),
    )
    target_c = ModelTarget(
        name="target-c",
        provider="fake",
        model="fake-c",
        api_key=SecretStr("short-key"),
    )
    target_d = ModelTarget(
        name="target-d",
        provider="fake",
        model="fake-d",
        api_key=SecretStr("target-d-secret-999"),
    )

    fake = FakeLLM(
        responses={
            "target-a": [
                TransportStatusError(500, f"500 leak {mutated_secret} / {bearer_secret}"),
                TransportTimeoutError(f"timeout leak {mutated_secret}"),
            ],
            "target-b": [
                RawLLMOutcome(
                    text="",
                    provider_error=f"provider_error leak {mutated_secret} and {bearer_secret}",
                ),
                TransportConnectionError(f"conn leak {mutated_secret}"),
            ],
            "target-c": [
                TransportRateLimitError(
                    f"429 leak {mutated_secret} and {bearer_secret}",
                    retry_after_s=0.0,
                ),
                RawLLMOutcome(
                    text='{"answer": "ok"}',
                    finish_reason="stop",
                    prompt_tokens=10,
                    completion_tokens=5,
                    total_tokens=15,
                ),
                _ok_outcome("final-after-self-correction"),
            ],
            "target-d": [
                TransportStatusError(503, f"503 leak {mutated_secret}"),
            ],
        }
    )

    router = LLMRouter(
        RouterConfig(
            chains={"explorer": [target_a, target_b, target_c, target_d]},
            circuit_breaker=CircuitBreakerConfig(failure_threshold=5, cooldown_seconds=60.0),
            pass_backoff_s=0.0,
        ),
        fake,
    )
    # Post-init mutation of target_a.api_key MUST be dynamically collected and scrubbed.
    target_a.api_key = SecretStr(mutated_secret)

    # First trigger validation error via validator carrying mutated_secret, then succeed on pass 2.
    validator_calls = 0

    async def _validator(_parsed: _Reply) -> str:
        nonlocal validator_calls
        validator_calls += 1
        if validator_calls == 1:
            raise ModelCorrectableError(
                f"Validator rejected {mutated_secret} and Bearer {bearer_secret}"
            )
        return "valid"

    res = await router.complete_structured(
        role="explorer",
        messages=[{"role": "user", "content": "exercise all error paths"}],
        response_model=_Reply,
        budget_key="src_all_paths",
        validator=_validator,
    )
    assert res.parsed == _Reply(answer="final-after-self-correction")

    telemetry_json = json.dumps([a.model_dump(mode="json") for a in router.telemetry])
    for secret in (initial_secret, mutated_secret, bearer_secret):
        assert secret not in telemetry_json
    assert REDACTED_TOKEN in telemetry_json

    # Self-correction user feedback sent to target-c MUST also be scrubbed.
    target_c_invocations = fake.invocations_for("target-c")
    assert len(target_c_invocations) >= 2
    feedback_dump = json.dumps(target_c_invocations[-1].messages)
    assert mutated_secret not in feedback_dump
    assert bearer_secret not in feedback_dump

    # 2. Circuit-open + truncation + local RPM error paths all scrub configured secrets.
    secret_in_name = "opaque-target-secret-444"
    trunc_target = ModelTarget(
        name=f"trunc-{secret_in_name}",
        provider="fake",
        model="fake-trunc",
        api_key=SecretStr(secret_in_name),
    )
    trunc_fake = FakeLLM(
        responses={
            trunc_target.name: [
                RawLLMOutcome(text='{"answer": "cut', finish_reason="length", completion_tokens=64)
            ]
        }
    )
    trunc_router = LLMRouter(
        RouterConfig(chains={"analyst": [trunc_target]}, pass_backoff_s=0.0),
        trunc_fake,
    )
    with pytest.raises(LLMChainExhaustedError) as trunc_exc_info:
        await trunc_router.complete_structured(
            role="analyst",
            messages=[{"role": "user", "content": "truncate"}],
            response_model=_Reply,
            budget_key="src_trunc_redact",
            max_total_attempts=1,
        )
    assert isinstance(trunc_exc_info.value.last_exception, LLMTruncationError)
    assert secret_in_name not in str(trunc_exc_info.value)
    assert secret_in_name not in str(trunc_exc_info.value.last_exception)
    assert all(secret_in_name not in (a.error_message or "") for a in trunc_router.telemetry)

    # Circuit-open path scrubs error_message if target name contains a secret.
    trunc_router.circuit_breaker.open_immediately(trunc_target.name)
    with pytest.raises(LLMChainExhaustedError) as cb_exc_info:
        await trunc_router.complete_structured(
            role="analyst",
            messages=[{"role": "user", "content": "cb open"}],
            response_model=_Reply,
            budget_key="src_cb_redact",
        )
    assert secret_in_name not in str(cb_exc_info.value)
    assert all(secret_in_name not in (a.error_message or "") for a in trunc_router.telemetry)

    # Local RPM limiter error path scrubs any secret inside LocalRpmLimitError message.
    rpm_target = ModelTarget(
        name="rpm-target",
        provider="fake",
        model="fake-rpm",
        api_key=SecretStr(secret_in_name),
    )

    class _LeakyRpmLimiter(KeyedRpmLimiter):
        async def acquire(
            self,
            key_fingerprint: str,
            *,
            deadline: float | None = None,
        ) -> float:
            _ = (key_fingerprint, deadline)
            raise LocalRpmLimitError(
                10.0,
                key_fingerprint=secret_in_name,
                remaining_s=1.0,
                message=f"RPM denied for {secret_in_name}",
            )

    rpm_router = LLMRouter(
        RouterConfig(chains={"canary": [rpm_target]}, pass_backoff_s=0.0),
        FakeLLM(),
        rpm_limiter=_LeakyRpmLimiter(requests_per_minute=1.0),
    )
    with pytest.raises(LLMChainExhaustedError) as rpm_exc_info:
        await rpm_router.complete_structured(
            role="canary",
            messages=[{"role": "user", "content": "rpm"}],
            response_model=_Reply,
            budget_key="src_rpm_redact",
        )
    assert isinstance(rpm_exc_info.value.last_exception, LocalRpmLimitError)
    assert rpm_exc_info.value.last_exception.wait_s == pytest.approx(10.0)
    assert secret_in_name not in str(rpm_exc_info.value)
    assert secret_in_name not in str(rpm_exc_info.value.last_exception)
    assert secret_in_name not in json.dumps(
        [a.model_dump(mode="json") for a in rpm_router.telemetry]
    )

    # Plain LLMRouterError raised from validator is also scrubbed before escaping.
    class _ValidatorRaisingRouterError:
        async def __call__(self, _parsed: _Reply) -> None:
            raise LLMRouterError(f"Router failure with {secret_in_name}")

    err_router = LLMRouter(
        RouterConfig(chains={"explorer": [rpm_target]}, pass_backoff_s=0.0),
        FakeLLM(responses={rpm_target.name: [_ok_outcome("ok")]}),
    )
    with pytest.raises(LLMRouterError) as router_err_info:
        await err_router.complete_structured(
            role="explorer",
            messages=[{"role": "user", "content": "router err"}],
            response_model=_Reply,
            budget_key="src_router_err_redact",
            validator=_ValidatorRaisingRouterError(),
        )
    assert secret_in_name not in str(router_err_info.value)
    assert REDACTED_TOKEN in str(router_err_info.value)
