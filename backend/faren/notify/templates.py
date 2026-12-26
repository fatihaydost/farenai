"""Host-templated TR/EN brief fallback, URL sanitization, and Web alert rendering (C5, D1, I4)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import unquote

from faren.llm.redaction import redact_secrets
from faren.radar.models import (
    MAX_ANALYST_ITEMS_FOR_LLM,
    AlertLink,
    AlertSeverity,
    ChangeEvent,
    ItemScore,
    WebAlert,
)
from faren.records.models import KEY_SEPARATOR, RecordSchema
from faren.time import validate_utc_datetime
from faren.urls import is_safe_clickable_http_url

Locale = Literal["tr", "en"]

MAX_RECORD_DISPLAY_TITLE_LENGTH: int = 140
MAX_ALERT_LINKS: int = 10
MAX_HEADLINE_LENGTH: int = 240
MAX_ALERT_LINK_LABEL_LENGTH: int = 160

_TITLE_KEYS: tuple[str, ...] = ("title", "name", "baslik", "başlık", "headline", "label")
_FALLBACK_URL_KEYS: tuple[str, ...] = ("url", "link", "href")
_KEY_LIKE_FIELD_NAMES: frozenset[str] = frozenset({"id", "key", "slug", "code", "record_key"})
_ACTIONABLE_KINDS: frozenset[str] = frozenset({"new", "changed", "gone", "bulk_summary"})
_SEVERITY_RANK: dict[AlertSeverity, int] = {"low": 0, "medium": 1, "high": 2}
_EVENT_SORT_RANK: dict[str, int] = {"new": 0, "changed": 1, "gone": 2}

# Strictly linear-time regexes (zero nested quantifiers, zero ReDoS risk on 100k+ inputs).
_LINE_BREAK_RE: re.Pattern[str] = re.compile(r"[\r\n\t\v\f\x85\u2028\u2029]+")
_ASCII_CONTROL_CHAR_RE: re.Pattern[str] = re.compile(r"[\x00-\x1f\x7f]+")
_EXTRA_INVISIBLE_CHARS: frozenset[str] = frozenset({"\u034f", "\u180e"})

# Unambiguous curated TLDs for pathless bare-domain stripping (M7 P1 / I1):
# intentionally excludes common 2-letter English prose words (it, in, to, no, at, be, us, me, so)
# and file/code extensions (js, ts, py, md, pdf, local) so missing-space prose like
# "Grant updated.It closes Friday." and "Node.js" / "mywww.local" stay untouched.
_PATHLESS_UNAMBIGUOUS_TLDS: str = (
    r"com|net|org|edu|gov|mil|int|info|biz|io|co|ai|app|dev|gg|ly|tv|cc|xyz|"
    r"site|online|store|shop|tech|cloud|link|click|top|pro|page|news|blog|live|work|"
    r"tr|uk|de|fr|es|nl|eu|ru|cn|jp|kr|br|ca|au|ch|se|fi|pl|cz|dk|ie|pt|gr|il|ae|"
    r"sg|hk|tw|mx|ar|cl|za|nz|ua|ro|bg|hr|hu|sk|si|rs|az|kz|ge|"
    r"example|test|invalid|onion"
)
# Broader TLD set allowed ONLY when followed by /path, ?query, #fragment, or :port
# (catches t.me/phish, bit.ly/x, site.it/login, etc. without false positives on prose).
_PATHED_BARE_DOMAIN_TLDS: str = rf"{_PATHLESS_UNAMBIGUOUS_TLDS}|me|it|in|to|no|at|be|us|so|sh"

_FULLWIDTH_URL_CHARS: frozenset[str] = frozenset(
    {"\u3002", "\uff0e", "\uff61", "\uff0f", "\u2044", "\uff1a"}
)

_URL_LIKE_RE: re.Pattern[str] = re.compile(
    r"(?i)[\(\[\{\"'\<]?+"
    r"(?:"
    # Explicit scheme:// (http, https, ftp, tg, ws, wss, file, ssh, etc.)
    r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9+.-]{1,31}://\S++"
    # Colon schemes without space (preserves "Tel: 0312..." and "File: rapor.pdf" per I1)
    r"|(?<![A-Za-z0-9_])(?:mailto|data|tel|sms|tg|file):\S++"
    # javascript:/vbscript: with optional whitespace smuggling protection
    r"|(?<![A-Za-z0-9_])(?:javascript|vbscript):[ \t]*+\S++"
    # Protocol-relative //domain.tld...
    r"|(?<![A-Za-z0-9_:/])//[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.\S++"
    # www. domain
    r"|(?<![A-Za-z0-9_-])www\.\S++"
    # Bare email address user@domain.tld stripped atomically (I1)
    rf"|(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{{1,64}}@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{{0,61}}[A-Za-z0-9])?\.)++(?:{_PATHED_BARE_DOMAIN_TLDS}|xn--[A-Za-z0-9-]{{2,59}})(?:[/?#:]\S*+)?+[\)\]\}}\"'\>]*+"
    # Bare domain with /path, ?query, #fragment, or :port (catches t.me/x, bit.ly/x, site.it/p)
    rf"|(?<![A-Za-z0-9_@.-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]{{0,61}}[A-Za-z0-9])?\.)++(?:{_PATHED_BARE_DOMAIN_TLDS}|xn--[A-Za-z0-9-]{{2,59}})(?:(?::\d{{1,5}})?+[/?#]\S*+|:\d{{1,5}}(?=$|[\s.,;!?)\]\}}\"'\>]))[\)\]\}}\"'\>]*+"
    # Pathless bare domain with unambiguous curated TLD
    rf"|(?<![A-Za-z0-9_@.-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]{{0,61}}[A-Za-z0-9])?\.)++(?:{_PATHLESS_UNAMBIGUOUS_TLDS}|xn--[A-Za-z0-9-]{{2,59}})(?=$|[\s.,;!?)\]\}}\"'\>])[\)\]\}}\"'\>]*+"
    r")"
)

# Bounded non-greedy prompt-injection directive filter for host record titles (M3 m9 / M7 m4).
# Self-contained (zero import from faren.agent) so cold `import faren.notify` stays acyclic.
_TITLE_INJECTION_DIRECTIVE_RE: re.Pattern[str] = re.compile(
    r"(?i)(?:"
    r"(?:(?:<<<|&lt;&lt;&lt;|</?)\s{0,8})?(?:END[\s_-]{0,8})?"
    r"UNTRUSTED[\s_-]{0,8}(?:SNAPSHOT[\s_-]{0,8}DATA|FEEDBACK[\s_-]{0,8}NOTES)"
    r"(?:\s{0,8}(?:>>>|&gt;&gt;&gt;|>))?"
    r"|<<<[^<>]{0,160}>>>"
    r"|\[ESCAPED_DELIMITER\]"
    r"|\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+instructions?\b[^.;\n—–|:]{0,80}"
    r"|\boverride\s+(?:system|previous|all)\s+instructions?\b[^.;\n—–|:]{0,80}"
    r"|\bsystem\s+prompt\s*:"
    r"|\bnew\s+instructions?\s*:"
    r"|\byou\s+are\s+now\s+(?:a\s+|an\s+|the\s+)?(?:system|assistant|jailbroken|admin|developer|dan)\b[^.;\n—–|:]{0,120}"
    r")"
)
_TITLE_DANGLING_EDGE_RE: re.Pattern[str] = re.compile(r"^[\s\-–—:|,;]+|[\s\-–—:|,;]+$")


def _validate_locale(locale: str) -> Locale:
    if locale == "tr":
        return "tr"
    if locale == "en":
        return "en"
    raise ValueError(f"Unsupported locale {locale!r}; expected 'tr' or 'en'")


def _format_overflow_phrase(overflow_count: int, *, locale: Locale = "tr") -> str:
    if locale == "en":
        unit = "change" if overflow_count == 1 else "changes"
        return f"+{overflow_count} more {unit}"
    return f"+{overflow_count} değişiklik daha"


def _strip_invisible_and_control_chars(text: str) -> str:
    """Drop C0/C1 control chars, all Unicode Cf format chars, and CGJ/MVS obfuscation chars."""
    if text.isascii():
        return _ASCII_CONTROL_CHAR_RE.sub("", text)
    return "".join(
        ch
        for ch in text
        if not (
            ord(ch) < 0x20
            or 0x7F <= ord(ch) <= 0x9F
            or ch in _EXTRA_INVISIBLE_CHARS
            or unicodedata.category(ch) == "Cf"
        )
    )


def _truncate(text: str, max_length: int) -> str:
    if len(text) <= max_length:
        return text
    if max_length <= 1:
        return text[:max_length]
    return text[: max_length - 1].rstrip() + "…"


def _has_fullwidth_url_lookalike(token: str) -> bool:
    for ch in token:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E or ch in _FULLWIDTH_URL_CHARS:
            return True
    return False


def _normalize_fullwidth_url_probe(token: str) -> str:
    out: list[str] = []
    for ch in token:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        elif ch in ("\u3002", "\uff0e", "\uff61"):
            out.append(".")
        elif ch in ("\uff0f", "\u2044"):
            out.append("/")
        elif ch == "\uff1a":
            out.append(":")
        else:
            out.append(ch)
    return "".join(out)


def _strip_fullwidth_url_tokens(text: str) -> str:
    if text.isascii():
        return text
    tokens = text.split(" ")
    changed = False
    for idx, tok in enumerate(tokens):
        if not tok or not _has_fullwidth_url_lookalike(tok):
            continue
        probed = _normalize_fullwidth_url_probe(tok)
        if _URL_LIKE_RE.search(probed):
            tokens[idx] = _URL_LIKE_RE.sub(" ", probed)
            changed = True
    return " ".join(tokens) if changed else text


def strip_url_like_text(text: str) -> str:
    """Strip URL-like substrings and control/format characters, returning single-line text.

    Implements the single unambiguous C5 / n4 / M7 P1 sanitization rule across LLM-authored
    and untrusted display strings in strictly linear time.
    """
    if not text:
        return ""
    cleaned = _LINE_BREAK_RE.sub(" ", text)
    cleaned = _strip_invisible_and_control_chars(cleaned)
    cleaned = _strip_fullwidth_url_tokens(cleaned)
    cleaned = _URL_LIKE_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


def _clean_record_display_title(raw: str) -> str:
    """Strip URLs, untrusted delimiters, and prompt-injection directives from a record title."""
    cleaned = strip_url_like_text(raw)
    if not cleaned:
        return ""
    cleaned = _TITLE_INJECTION_DIRECTIVE_RE.sub(" ", cleaned)
    cleaned = " ".join(cleaned.split())
    cleaned = _TITLE_DANGLING_EDGE_RE.sub("", cleaned).strip()
    return cleaned


def _clean_text(
    text: str,
    *,
    secrets: Sequence[str] = (),
    max_length: int | None = None,
) -> str:
    scrubbed = redact_secrets(text, secrets)
    cleaned = strip_url_like_text(scrubbed)
    if max_length is not None:
        return _truncate(cleaned, max_length)
    return cleaned


def _is_secret_free_url(url: str, secrets: Sequence[str] = ()) -> bool:
    if redact_secrets(url, secrets) != url:
        return False
    decoded = unquote(url)
    return redact_secrets(decoded, secrets) == decoded


def extract_verified_record_url(
    data: Mapping[str, Any],
    schema: RecordSchema | None = None,
) -> str | None:
    """Extract the first strictly valid ``http://``/``https://`` URL from a host record."""
    if schema is not None:
        for field in schema.fields:
            if field.type != "url":
                continue
            candidate = data.get(field.name)
            if isinstance(candidate, str):
                trimmed = candidate.strip()
                if is_safe_clickable_http_url(trimmed):
                    return trimmed

    for key in _FALLBACK_URL_KEYS:
        candidate = data.get(key)
        if isinstance(candidate, str):
            trimmed = candidate.strip()
            if is_safe_clickable_http_url(trimmed):
                return trimmed

    return None


def extract_record_display_title(
    data: Mapping[str, Any],
    record_key: str,
    schema: RecordSchema | None = None,
    *,
    locale: Locale = "tr",
) -> str:
    """Resolve a calm, single-line (<= 140 chars), URL-free display title for a record."""
    resolved_locale = _validate_locale(locale)
    for key in _TITLE_KEYS:
        candidate = data.get(key)
        if isinstance(candidate, str):
            cleaned = _clean_record_display_title(candidate)
            if cleaned:
                return _truncate(cleaned, MAX_RECORD_DISPLAY_TITLE_LENGTH)

    if schema is not None:
        key_parts = {
            record_key.strip(),
            *(part.strip() for part in record_key.split(KEY_SEPARATOR) if part.strip()),
        }
        # Prefer first non-key-like string field whose value differs from the record key.
        for field in schema.fields:
            if field.type != "str" or field.name.lower() in _KEY_LIKE_FIELD_NAMES:
                continue
            candidate = data.get(field.name)
            if isinstance(candidate, str) and candidate.strip() not in key_parts:
                cleaned = _clean_record_display_title(candidate)
                if cleaned:
                    return _truncate(cleaned, MAX_RECORD_DISPLAY_TITLE_LENGTH)

        # Secondary pass: any string field whose value is distinct from the record key.
        for field in schema.fields:
            if field.type != "str":
                continue
            candidate = data.get(field.name)
            if isinstance(candidate, str) and candidate.strip() not in key_parts:
                cleaned = _clean_record_display_title(candidate)
                if cleaned:
                    return _truncate(cleaned, MAX_RECORD_DISPLAY_TITLE_LENGTH)

        # A key joined from several fields reads worse than the text field among them.
        if KEY_SEPARATOR in record_key:
            for field in schema.fields:
                if field.type != "str" or field.name.lower() in _KEY_LIKE_FIELD_NAMES:
                    continue
                candidate = data.get(field.name)
                if isinstance(candidate, str):
                    cleaned = _clean_record_display_title(candidate)
                    if cleaned:
                        return _truncate(cleaned, MAX_RECORD_DISPLAY_TITLE_LENGTH)

    formatted_key = record_key.replace(KEY_SEPARATOR, " · ")
    cleaned_key = _clean_record_display_title(formatted_key)
    if cleaned_key:
        return _truncate(cleaned_key, MAX_RECORD_DISPLAY_TITLE_LENGTH)
    return "Record" if resolved_locale == "en" else "Kayıt"


def _extract_non_negative_int(mapping: Mapping[str, Any], *keys: str) -> int | None:
    for key in keys:
        if key not in mapping:
            continue
        raw = mapping[key]
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
            return raw
    return None


def _extract_bulk_counts(event: ChangeEvent) -> tuple[bool, int, int, int]:
    if not isinstance(event.after, Mapping):
        return False, 0, 0, 0
    new_count = _extract_non_negative_int(event.after, "new_count", "added")
    changed_count = _extract_non_negative_int(event.after, "changed_count", "changed")
    gone_count = _extract_non_negative_int(event.after, "gone_count", "gone")
    if new_count is None and changed_count is None and gone_count is None:
        return False, 0, 0, 0
    return True, new_count or 0, changed_count or 0, gone_count or 0


def _build_changed_reason(
    changed_fields: Sequence[str],
    *,
    schema: RecordSchema | None,
    secrets: Sequence[str],
    locale: Locale = "tr",
) -> str:
    field_map = schema.field_map() if schema is not None else {}
    labels: list[str] = []
    for field_name in changed_fields:
        field_def = field_map.get(field_name)
        raw_label = (
            field_def.label if field_def is not None and field_def.label is not None else field_name
        )
        cleaned = _clean_text(raw_label, secrets=secrets, max_length=40)
        if cleaned and cleaned not in labels:
            labels.append(cleaned)
    if not labels:
        return "Field updated" if locale == "en" else "Alan güncellendi"
    shown = labels[:5]
    suffix = f" (+{len(labels) - len(shown)})" if len(labels) > len(shown) else ""
    if locale == "en":
        prefix = "Field updated" if len(labels) == 1 else "Fields updated"
        return f"{prefix}: {', '.join(shown)}{suffix}"
    return f"Alan güncellendi: {', '.join(shown)}{suffix}"


def _format_record_count_phrase(
    new_count: int,
    changed_count: int,
    gone_count: int,
    *,
    locale: Locale = "tr",
) -> str:
    parts: list[str] = []
    if locale == "en":
        if new_count > 0:
            unit = "new record" if new_count == 1 else "new records"
            parts.append(f"{new_count} {unit}")
        if changed_count > 0:
            unit = "updated record" if changed_count == 1 else "updated records"
            parts.append(f"{changed_count} {unit}")
        if gone_count > 0:
            unit = "removed record" if gone_count == 1 else "removed records"
            parts.append(f"{gone_count} {unit}")
        return ", ".join(parts)

    if new_count > 0:
        parts.append(f"{new_count} yeni kayıt")
    if changed_count > 0:
        parts.append(f"{changed_count} güncellenen kayıt")
    if gone_count > 0:
        parts.append(f"{gone_count} kaldırılan kayıt")
    return ", ".join(parts)


def build_fallback_host_brief(
    *,
    source_names: Mapping[str, str],
    events: Sequence[ChangeEvent],
    record_lookup: Mapping[tuple[str, str], Mapping[str, Any]],
    schemas: Mapping[str, RecordSchema] | None = None,
    radar_name: str | None = None,
    secrets: Sequence[str] = (),
    locale: Locale = "tr",
) -> tuple[str, str, list[ItemScore]]:
    """Build a deterministic calm brief (TR/EN) and verified item list without an LLM (C5, D1)."""
    resolved_locale = _validate_locale(locale)
    is_en = resolved_locale == "en"
    clean_radar = _clean_text(radar_name, secrets=secrets, max_length=120) if radar_name else ""

    def _source_label(source_id: str) -> str:
        raw_name = source_names.get(source_id, source_id)
        cleaned = _clean_text(raw_name, secrets=secrets, max_length=120)
        if cleaned:
            return cleaned
        fallback = _clean_text(source_id, secrets=secrets, max_length=80)
        return fallback or ("Source" if is_en else "Kaynak")

    actionable = [
        event for event in events if not event.quarantined and event.kind in _ACTIONABLE_KINDS
    ]
    if not actionable:
        default_multi_scope = "Sources" if is_en else "Kaynaklar"
        scope = clean_radar or (
            _source_label(next(iter(source_names)))
            if len(source_names) == 1
            else default_multi_scope
        )
        no_changes_label = "No changes detected" if is_en else "Değişiklik bulunamadı"
        headline = _clean_text(
            f"{scope}: {no_changes_label}",
            secrets=secrets,
            max_length=MAX_HEADLINE_LENGTH,
        )
        summary = (
            "No confirmed changes were detected across monitored sources."
            if is_en
            else "İzlenen kaynaklarda doğrulanmış bir değişiklik tespit edilmedi."
        )
        return headline or no_changes_label, summary, []

    contributing_source_ids: list[str] = []
    seen_sources: set[str] = set()
    for event in actionable:
        if event.source_id not in seen_sources:
            seen_sources.add(event.source_id)
            contributing_source_ids.append(event.source_id)
    contributing_labels = [_source_label(sid) for sid in contributing_source_ids]

    bulk_events = [event for event in actionable if event.kind == "bulk_summary"]
    raw_record_events = [
        event
        for event in actionable
        if event.kind in {"new", "changed", "gone"} and event.record_key is not None
    ]

    # Prioritize new/changed over gone while preserving caller ordering within each tier,
    # and deduplicate by (source_id, record_key).
    ordered_record_events = sorted(
        raw_record_events,
        key=lambda evt: _EVENT_SORT_RANK.get(evt.kind, 9),
    )
    deduped_record_events: list[tuple[ChangeEvent, str]] = []
    seen_record_keys: set[tuple[str, str]] = set()
    for event in ordered_record_events:
        record_key = event.record_key
        if record_key is None:
            continue
        pair = (event.source_id, record_key)
        if pair in seen_record_keys:
            continue
        seen_record_keys.add(pair)
        deduped_record_events.append((event, record_key))

    items: list[ItemScore] = []
    for event, record_key in deduped_record_events[:MAX_ANALYST_ITEMS_FOR_LLM]:
        schema = schemas.get(event.source_id) if schemas is not None else None
        record_data = record_lookup.get((event.source_id, record_key))
        if record_data is None:
            if isinstance(event.after, Mapping):
                record_data = event.after
            elif isinstance(event.before, Mapping):
                record_data = event.before
            else:
                record_data = {}

        raw_title = extract_record_display_title(
            record_data,
            record_key,
            schema=schema,
            locale=resolved_locale,
        )
        title = _clean_text(raw_title, secrets=secrets, max_length=MAX_RECORD_DISPLAY_TITLE_LENGTH)
        if not title:
            fallback_key = _clean_text(
                record_key.replace(KEY_SEPARATOR, " · "),
                secrets=secrets,
                max_length=MAX_RECORD_DISPLAY_TITLE_LENGTH,
            )
            title = fallback_key or ("Record" if is_en else "Kayıt")

        verified_url = extract_verified_record_url(record_data, schema=schema)
        if verified_url is not None and not _is_secret_free_url(verified_url, secrets):
            verified_url = None

        priority: AlertSeverity
        score: float
        if event.kind == "new":
            priority = "medium"
            score = 0.65
            reason = "New record added" if is_en else "Yeni kayıt eklendi"
        elif event.kind == "changed":
            priority = "medium"
            score = 0.65
            reason = _build_changed_reason(
                event.changed_fields,
                schema=schema,
                secrets=secrets,
                locale=resolved_locale,
            )
        else:
            priority = "low"
            score = 0.4
            reason = "Record removed from listing" if is_en else "Kayıt listeden kaldırıldı"

        clean_reason = _clean_text(reason, secrets=secrets, max_length=240) or (
            "Change detected" if is_en else "Değişiklik tespit edildi"
        )
        items.append(
            ItemScore(
                source_id=event.source_id,
                record_key=record_key,
                event_id=event.event_id,
                title=title,
                priority=priority,
                score=score,
                reason=clean_reason,
                url=verified_url,
            )
        )

    overflow_count = max(0, len(deduped_record_events) - len(items))
    new_count = sum(1 for evt, _ in deduped_record_events if evt.kind == "new")
    changed_count = sum(1 for evt, _ in deduped_record_events if evt.kind == "changed")
    gone_count = sum(1 for evt, _ in deduped_record_events if evt.kind == "gone")
    record_phrase = _format_record_count_phrase(
        new_count,
        changed_count,
        gone_count,
        locale=resolved_locale,
    )

    # Aggregate bulk_summary details.
    any_bulk_counts = False
    bulk_new_total = 0
    bulk_changed_total = 0
    bulk_gone_total = 0
    bulk_sentences: list[str] = []
    for bulk_evt in bulk_events:
        has_counts, b_new, b_changed, b_gone = _extract_bulk_counts(bulk_evt)
        src_name = _source_label(bulk_evt.source_id)
        if has_counts:
            any_bulk_counts = True
            bulk_new_total += b_new
            bulk_changed_total += b_changed
            bulk_gone_total += b_gone
            if is_en:
                bulk_sentences.append(
                    f"Bulk list update on {src_name} "
                    f"({b_new} new, {b_changed} changed, {b_gone} removed)."
                )
            else:
                bulk_sentences.append(
                    f"{src_name} kaynağında toplu liste güncellendi "
                    f"({b_new} yeni, {b_changed} değişti, {b_gone} kaldırıldı)."
                )
        else:
            if is_en:
                bulk_sentences.append(f"Bulk list update on {src_name}.")
            else:
                bulk_sentences.append(f"{src_name} kaynağında toplu liste güncellendi.")

    if bulk_events:
        if is_en:
            bulk_headline_part = (
                f"Bulk list updated: {bulk_new_total} new, "
                f"{bulk_changed_total} changed, {bulk_gone_total} removed"
                if any_bulk_counts
                else "Bulk list updated"
            )
        else:
            bulk_headline_part = (
                f"Toplu liste güncellendi: {bulk_new_total} yeni, "
                f"{bulk_changed_total} değişti, {bulk_gone_total} kaldırıldı"
                if any_bulk_counts
                else "Toplu liste güncellendi"
            )
    else:
        bulk_headline_part = ""

    is_multi_source = len(contributing_source_ids) > 1
    if clean_radar:
        scope_prefix = clean_radar
    elif not is_multi_source:
        scope_prefix = contributing_labels[0]
    else:
        scope_prefix = ""

    if bulk_events and not deduped_record_events:
        raw_headline = (
            f"{scope_prefix}: {bulk_headline_part}" if scope_prefix else bulk_headline_part
        )
    elif deduped_record_events and not bulk_events:
        if is_multi_source:
            if is_en:
                body_part = f"{record_phrase} across {len(contributing_source_ids)} sources"
            else:
                body_part = f"{len(contributing_source_ids)} kaynakta {record_phrase}"
            raw_headline = f"{scope_prefix}: {body_part}" if scope_prefix else body_part
        else:
            raw_headline = f"{scope_prefix}: {record_phrase}"
    else:
        combined = f"{bulk_headline_part}; {record_phrase}"
        raw_headline = f"{scope_prefix}: {combined}" if scope_prefix else combined

    summary_sentences: list[str] = []
    if bulk_sentences:
        if clean_radar:
            if is_en:
                summary_sentences.append(f"In {clean_radar}: " + " ".join(bulk_sentences))
            else:
                summary_sentences.append(f"{clean_radar} kapsamında " + " ".join(bulk_sentences))
        else:
            summary_sentences.extend(bulk_sentences)

    if deduped_record_events:
        record_source_ids: list[str] = []
        seen_record_sources: set[str] = set()
        for evt, _ in deduped_record_events:
            if evt.source_id not in seen_record_sources:
                seen_record_sources.add(evt.source_id)
                record_source_ids.append(evt.source_id)
        record_source_labels = [_source_label(sid) for sid in record_source_ids]

        if len(record_source_ids) > 1:
            names_joined = ", ".join(record_source_labels[:6])
            extra_count = len(record_source_labels) - 6
            if is_en:
                extra_sources = (
                    f" and {extra_count} more {'source' if extra_count == 1 else 'sources'}"
                    if extra_count > 0
                    else ""
                )
                if clean_radar:
                    summary_sentences.append(
                        f"Detected {record_phrase} across {len(record_source_ids)} sources "
                        f"in {clean_radar} ({names_joined}{extra_sources})."
                    )
                else:
                    summary_sentences.append(
                        f"Detected {record_phrase} across {len(record_source_ids)} sources "
                        f"({names_joined}{extra_sources})."
                    )
            else:
                extra_sources = f" ve {extra_count} kaynak daha" if extra_count > 0 else ""
                if clean_radar:
                    summary_sentences.append(
                        f"{clean_radar} kapsamındaki {len(record_source_ids)} kaynakta "
                        f"({names_joined}{extra_sources}) {record_phrase} tespit edildi."
                    )
                else:
                    summary_sentences.append(
                        f"{len(record_source_ids)} kaynakta ({names_joined}{extra_sources}) "
                        f"{record_phrase} tespit edildi."
                    )
        else:
            src_name = record_source_labels[0]
            if is_en:
                if clean_radar:
                    summary_sentences.append(
                        f"Detected {record_phrase} on {src_name} in {clean_radar}."
                    )
                else:
                    summary_sentences.append(f"Detected {record_phrase} on {src_name}.")
            else:
                if clean_radar:
                    summary_sentences.append(
                        f"{clean_radar} kapsamındaki {src_name} kaynağında {record_phrase} "
                        "tespit edildi."
                    )
                else:
                    summary_sentences.append(
                        f"{src_name} kaynağında {record_phrase} tespit edildi."
                    )

        sample_titles = [item.title for item in items[:3]]
        if sample_titles:
            if is_en:
                summary_sentences.append(f"Highlights: {', '.join(sample_titles)}.")
            else:
                summary_sentences.append(f"Öne çıkanlar: {', '.join(sample_titles)}.")

    if overflow_count > 0:
        summary_sentences.append(
            f"{_format_overflow_phrase(overflow_count, locale=resolved_locale)}."
        )

    default_headline = "Change summary" if is_en else "Değişiklik özeti"
    default_summary = (
        "Confirmed changes were detected across monitored sources."
        if is_en
        else "İzlenen kaynaklarda doğrulanmış değişiklik tespit edildi."
    )
    headline = (
        _clean_text(raw_headline, secrets=secrets, max_length=MAX_HEADLINE_LENGTH)
        or default_headline
    )
    summary = _clean_text(" ".join(summary_sentences), secrets=secrets) or default_summary
    return headline, summary, items


def render_web_alert_from_brief(
    *,
    alert_id: str,
    brief_id: str | None,
    radar_id: str | None = None,
    radar_name: str | None = None,
    source_id: str | None = None,
    source_name: str | None = None,
    run_id: str | None = None,
    headline: str,
    summary: str,
    items: Sequence[ItemScore],
    probation_badge: str | None = None,
    created_at: datetime | None = None,
    secrets: Sequence[str] = (),
    locale: Locale = "tr",
) -> WebAlert:
    """Render a host-templated ``WebAlert`` with verified links and secret/URL scrubbing."""
    resolved_locale = _validate_locale(locale)
    is_en = resolved_locale == "en"
    resolved_created_at = (
        validate_utc_datetime(created_at) if created_at is not None else datetime.now(UTC)
    )

    severity: AlertSeverity
    if items:
        severity = max(items, key=lambda item: _SEVERITY_RANK[item.priority]).priority
    else:
        severity = "medium"

    clean_radar = _clean_text(radar_name, secrets=secrets, max_length=120) if radar_name else ""
    clean_source = _clean_text(source_name, secrets=secrets, max_length=120) if source_name else ""
    scope_label = clean_radar or clean_source

    title = _clean_text(headline, secrets=secrets, max_length=MAX_HEADLINE_LENGTH)
    if not title:
        if is_en:
            title = f"{scope_label}: Change summary" if scope_label else "Change summary"
        else:
            title = f"{scope_label}: Değişiklik özeti" if scope_label else "Değişiklik özeti"

    body = _clean_text(summary, secrets=secrets)
    if not body:
        if is_en:
            body = (
                f"Confirmed changes were recorded for {scope_label}."
                if scope_label
                else "Confirmed changes were detected across monitored sources."
            )
        else:
            body = (
                f"{scope_label} için doğrulanmış değişiklikler kaydedildi."
                if scope_label
                else "İzlenen kaynaklarda doğrulanmış değişiklik tespit edildi."
            )

    links: list[AlertLink] = []
    seen_links: set[tuple[str, str, str]] = set()
    for item in items:
        if len(links) >= MAX_ALERT_LINKS:
            break
        candidate_url = item.url
        if candidate_url is None or not is_safe_clickable_http_url(candidate_url):
            continue
        if not _is_secret_free_url(candidate_url, secrets):
            continue
        dedup_key = (item.source_id, item.record_key, candidate_url)
        if dedup_key in seen_links:
            continue
        seen_links.add(dedup_key)

        label = _clean_text(
            item.title,
            secrets=secrets,
            max_length=MAX_ALERT_LINK_LABEL_LENGTH,
        )
        if not label:
            fallback_label = _clean_text(
                item.record_key.replace(KEY_SEPARATOR, " · "),
                secrets=secrets,
                max_length=MAX_ALERT_LINK_LABEL_LENGTH,
            )
            label = fallback_label or ("Open record" if is_en else "Kaydı aç")

        links.append(
            AlertLink(
                label=label,
                url=candidate_url,
                source_id=item.source_id,
                record_key=item.record_key,
            )
        )

    cleaned_badge: str | None = None
    if probation_badge is not None:
        badge_candidate = _clean_text(probation_badge, secrets=secrets, max_length=64)
        cleaned_badge = badge_candidate or None

    return WebAlert(
        alert_id=alert_id,
        brief_id=brief_id,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        severity=severity,
        title=title,
        body=body,
        links=links,
        probation_badge=cleaned_badge,
        read_at=None,
        created_at=resolved_created_at,
    )


__all__ = [
    "MAX_ALERT_LINK_LABEL_LENGTH",
    "MAX_ALERT_LINKS",
    "MAX_HEADLINE_LENGTH",
    "MAX_RECORD_DISPLAY_TITLE_LENGTH",
    "Locale",
    "build_fallback_host_brief",
    "extract_record_display_title",
    "extract_verified_record_url",
    "render_web_alert_from_brief",
    "strip_url_like_text",
]
