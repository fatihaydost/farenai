"""Model providers the user connects in Settings: stored keys, connection check, model lists.

Records live in ``app_settings`` as one JSON value, with every key encrypted by the same
``SecretStore`` that guards site sign-ins. The table needs no migration, so an older FarenAI
still opens the database. The key from ``~/.config/faren/.env`` stays the fallback for OpenRouter.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Sequence
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from faren.llm.model_config import DEFAULT_OPENROUTER_BASE_URL, validate_target_base_url_security
from faren.llm.models import ModelTarget, ProviderKind, ResponseFormatMode
from faren.storage.repositories import AppSettingsRepository
from faren.storage.secrets import SecretDecryptionError, SecretStore

ProviderPreset = Literal["openrouter", "anthropic", "openai", "local", "custom"]

PROVIDERS_SETTING_KEY = "llm_providers"
OPENROUTER_PROVIDER_ID = "openrouter"
CHECK_TIMEOUT_S = 12.0
MAX_MODELS = 2000

PRESET_BASE_URLS: dict[ProviderPreset, str] = {
    "openrouter": DEFAULT_OPENROUTER_BASE_URL,
    "anthropic": "https://api.anthropic.com/v1",
    "openai": "https://api.openai.com/v1",
    "local": "http://127.0.0.1:11434/v1",
}
PRESET_KEY_URLS: dict[ProviderPreset, str] = {
    "openrouter": "https://openrouter.ai/settings/keys",
    "anthropic": "https://platform.claude.com/settings/keys",
    "openai": "https://platform.openai.com/api-keys",
}
PRESET_NAMES: dict[ProviderPreset, str] = {
    "openrouter": "OpenRouter",
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "local": "Ollama",
    "custom": "Custom",
}


class ProviderRecord(BaseModel):
    """One connected provider; ``ciphertext`` is the Fernet-encrypted key, if any."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    provider_id: str = Field(..., min_length=1, max_length=64)
    preset: ProviderPreset
    name: str = Field(..., min_length=1, max_length=80)
    base_url: str = Field(..., min_length=1, max_length=500)
    ciphertext: str | None = None


class ProviderModel(BaseModel):
    """A model a provider offers, with the call settings that suit it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str
    name: str
    context_length: int | None = None
    is_free: bool = False
    prompt_usd_per_m: float | None = None
    completion_usd_per_m: float | None = None
    extra_body: dict[str, Any] = Field(default_factory=dict)
    response_format_mode: ResponseFormatMode = "json_object"
    timeout_s: float = 60.0
    max_tokens: int = 8192


class ProviderUnreachableError(Exception):
    """The provider could not be reached or refused the key; the message is safe to show."""

    def __init__(self, reason: Literal["key", "address", "timeout", "answer"], detail: str) -> None:
        self.reason = reason
        super().__init__(detail)


def normalize_base_url(base_url: str) -> str:
    return base_url.strip().rstrip("/")


def provider_kind(preset: ProviderPreset) -> ProviderKind:
    return "openrouter" if preset == "openrouter" else "openai_compat"


def assert_base_url_allowed(
    preset: ProviderPreset, base_url: str, *, self_bind_port: int | None
) -> None:
    """Apply the same address guard as model targets, so no key leaves for a private host."""
    validate_target_base_url_security(
        ModelTarget(
            name="provider", provider=provider_kind(preset), model="any", base_url=base_url
        ),
        self_bind_port=self_bind_port,
    )


class ProviderRepository:
    """Reads and writes the provider list (caller owns the transaction)."""

    @staticmethod
    def load(conn: sqlite3.Connection) -> list[ProviderRecord]:
        raw = AppSettingsRepository.get(conn, PROVIDERS_SETTING_KEY)
        if raw is None:
            return []
        items = json.loads(raw)
        return [ProviderRecord.model_validate(item) for item in items]

    @staticmethod
    def save(conn: sqlite3.Connection, records: Sequence[ProviderRecord]) -> None:
        AppSettingsRepository.set(
            conn,
            PROVIDERS_SETTING_KEY,
            json.dumps([record.model_dump() for record in records], ensure_ascii=False),
        )


class ProviderKeys:
    """Finds the key for a model target: a stored one first, then the key from the ``.env`` file."""

    def __init__(
        self, records: Sequence[ProviderRecord], store: SecretStore | None, env_key: str | None
    ) -> None:
        self._openrouter = env_key or None
        self._by_url: dict[str, str] = {}
        for record in records:
            if record.ciphertext is None or store is None:
                continue
            try:
                key = store.decrypt(record.ciphertext)
            except SecretDecryptionError:
                continue  # Another master key: the provider shows up as "without a key".
            if record.preset == "openrouter":
                self._openrouter = key
            else:
                self._by_url[normalize_base_url(record.base_url)] = key

    @property
    def openrouter(self) -> str | None:
        return self._openrouter

    def resolve(self, provider: ProviderKind, base_url: str | None) -> str | None:
        if provider == "openrouter":
            return self._openrouter
        return self._by_url.get(normalize_base_url(base_url)) if base_url else None

    def values(self) -> tuple[str, ...]:
        found = [*self._by_url.values(), *([self._openrouter] if self._openrouter else [])]
        return tuple(dict.fromkeys(found))


def _price(raw: Any) -> float | None:
    try:
        value = float(raw) * 1_000_000
    except (TypeError, ValueError):
        return None
    return round(value, 4) if value >= 0 else None


def _openrouter_model(item: dict[str, Any]) -> ProviderModel | None:
    model = item.get("id")
    # A leading "~" is a moving alias and other suffixes are billing variants of a listed model.
    if not isinstance(model, str) or model.startswith("~"):
        return None
    slug, _, variant = model.partition(":")
    if variant not in ("", "free") or "/" not in slug:
        return None
    outputs = (item.get("architecture") or {}).get("output_modalities") or ["text"]
    if outputs != ["text"]:
        return None
    pricing = item.get("pricing") or {}
    supported = item.get("supported_parameters") or []
    extra: dict[str, Any] = {}
    if "reasoning" in supported:
        # Nemotron answers in seconds without reasoning; others may insist on it.
        is_nemotron = model.startswith("nvidia/nemotron")
        extra = {"reasoning": {"enabled": False} if is_nemotron else {"effort": "low"}}
    length = item.get("context_length")
    name = str(item.get("name") or model).partition(": ")[2] or str(item.get("name") or model)
    return ProviderModel(
        model=model,
        name=name.replace(" (free)", ""),
        context_length=length if isinstance(length, int) else None,
        is_free=variant == "free",
        prompt_usd_per_m=_price(pricing.get("prompt")),
        completion_usd_per_m=_price(pricing.get("completion")),
        extra_body=extra,
        response_format_mode="json_object" if "response_format" in supported else "prompt_fenced",
    )


def _plain_model(item: dict[str, Any], preset: ProviderPreset) -> ProviderModel | None:
    model = item.get("id")
    if not isinstance(model, str) or not model.strip():
        return None
    return ProviderModel(
        model=model,
        name=str(item.get("display_name") or model),
        is_free=preset == "local",
        # Anthropic's compatible endpoint ignores response_format.
        response_format_mode="prompt_fenced" if preset == "anthropic" else "json_object",
    )


def _headers(preset: ProviderPreset, api_key: str | None) -> dict[str, str]:
    if not api_key:
        return {}
    if preset == "anthropic":
        return {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {api_key}"}


async def _get_json(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> Any:
    try:
        response = await client.get(url, headers=headers)
    except httpx.TimeoutException as exc:
        raise ProviderUnreachableError("timeout", "no answer in time") from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise ProviderUnreachableError("address", type(exc).__name__) from exc
    if response.status_code in (401, 403):
        raise ProviderUnreachableError("key", f"HTTP {response.status_code}")
    if response.status_code != 200:
        raise ProviderUnreachableError("answer", f"HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError as exc:
        raise ProviderUnreachableError("answer", "not JSON") from exc


async def fetch_models(
    preset: ProviderPreset,
    base_url: str,
    api_key: str | None,
    *,
    check_key: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[list[ProviderModel], int]:
    """Read the model list and return it with the time taken in milliseconds.

    Costs no tokens. OpenRouter's list is public, so ``check_key`` also asks about the key itself.
    """
    base = normalize_base_url(base_url)
    headers = _headers(preset, api_key)
    started = time.monotonic()
    async with httpx.AsyncClient(
        timeout=CHECK_TIMEOUT_S, trust_env=False, follow_redirects=False, transport=transport
    ) as client:
        if check_key and preset == "openrouter":
            if not api_key:
                raise ProviderUnreachableError("key", "no key")
            await _get_json(client, f"{base}/key", headers)
        suffix = "?limit=1000" if preset == "anthropic" else ""
        body = await _get_json(client, f"{base}/models{suffix}", headers)
    items = body.get("data") if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise ProviderUnreachableError("answer", "no model list")
    models: list[ProviderModel] = []
    for item in items[:MAX_MODELS]:
        if isinstance(item, dict):
            model = (
                _openrouter_model(item) if preset == "openrouter" else _plain_model(item, preset)
            )
            if model is not None:
                models.append(model)
    models.sort(key=lambda m: (not m.is_free, m.name.lower()))
    return models, round((time.monotonic() - started) * 1000)
