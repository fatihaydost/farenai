"""M7 Horizontal 4-Domain Starter Template Gallery & One-Click Built-In Skill Installer (P4, C4)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from faren.ids import new_ulid
from faren.skills.service import (
    SkillConflictError,
    SkillRadarNotFoundError,
    SkillRecord,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    AppSettingsRepository,
    AuditLogRepository,
    RadarRepository,
    SkillRepository,
    SkillRow,
    SkillSlugConflictError,
)
from faren.time import validate_utc_datetime

TemplateFetchTier = Literal["static_http", "browser"]


class TemplateNotFoundError(Exception):
    """Raised when a starter template ID is unknown (404)."""


@dataclass(frozen=True, slots=True)
class StarterTemplate:
    """Curated everyday horizontal watch template (zero devtools / zero trading)."""

    template_id: str
    category: str
    title_tr: str
    title_en: str
    summary_tr: str
    summary_en: str
    goal_tr: str
    goal_en: str
    recommended_fetch_tier: TemplateFetchTier
    recommended_interval_s: int
    starter_skill_slug: str
    starter_skill_name: str
    starter_skill_description: str
    starter_skill_instructions: str
    starter_skill_name_tr: str
    starter_skill_description_tr: str
    starter_skill_instructions_tr: str
    starter_skill_tags: tuple[str, ...]


STARTER_TEMPLATES: tuple[StarterTemplate, ...] = (
    StarterTemplate(
        template_id="scholarships_grants",
        category="scholarships",
        title_tr="Burs & Hibe İlanları",
        title_en="Scholarships & Grants",
        summary_tr=(
            "Başvuru tarihleri, burs miktarları ve yeni araştırma çağrılarını kaçırmadan izleyin."
        ),
        summary_en=(
            "Track application deadlines, funding amounts, and new fellowship calls without noise."
        ),
        goal_tr=(
            "Yeni burs ve hibe ilanlarını başlık, son başvuru tarihi, fon tutarı ve başvuru "
            "bağlantısıyla takip et."
        ),
        goal_en=(
            "Track new scholarship and grant calls with title, deadline, funding amount, and "
            "application link."
        ),
        recommended_fetch_tier="static_http",
        recommended_interval_s=21_600,
        starter_skill_slug="scholarships-grants-triage",
        starter_skill_name="Scholarships & Grants Triage",
        starter_skill_description=(
            "Prioritize approaching deadlines, funding amounts, and eligibility changes."
        ),
        starter_skill_instructions=(
            "Give high priority to newly opened fellowship or grant calls and deadlines within "
            "14 days. Highlight funding amounts and eligibility criteria concisely; keep routine "
            "FAQ or wording edits low priority."
        ),
        starter_skill_name_tr="Burs ve hibe önceliklendirme",
        starter_skill_description_tr=(
            "Yaklaşan son başvuru tarihlerini, tutarları ve başvuru koşulu değişikliklerini "
            "öne çıkarır."
        ),
        starter_skill_instructions_tr=(
            "Yeni açılan burs ve hibe çağrılarına ve son başvurusuna 14 günden az kalan "
            "ilanlara yüksek öncelik ver. Tutarı ve başvuru koşullarını kısaca belirt; olağan "
            "metin ve sık sorulan soru düzenlemelerini düşük öncelikte tut."
        ),
        starter_skill_tags=("grants", "scholarships", "deadlines"),
    ),
    StarterTemplate(
        template_id="price_stock_watch",
        category="price_stock",
        title_tr="Fiyat & Stok Takibi",
        title_en="Price & Stock Watch",
        summary_tr="Ürün fiyat düşüşlerini ve tekrar stoğa giren ürünleri anında yakalayın.",
        summary_en=("Catch price drops and back-in-stock alerts without refresh spam."),
        goal_tr="Ürün adı, güncel fiyat, para birimi, stok durumu ve ürün bağlantısını takip et.",
        goal_en=(
            "Track product title, current price, currency, stock availability, and product link."
        ),
        recommended_fetch_tier="browser",
        recommended_interval_s=3_600,
        starter_skill_slug="price-stock-signals",
        starter_skill_name="Price & Stock Signals",
        starter_skill_description="Highlight meaningful price drops and back-in-stock transitions.",
        starter_skill_instructions=(
            "Prioritize items that drop in price by at least 10% or move from out-of-stock to "
            "in-stock. Keep minor description tweaks or price increases low priority unless "
            "stock is nearly depleted."
        ),
        starter_skill_name_tr="Fiyat ve stok işaretleri",
        starter_skill_description_tr=(
            "Kayda değer fiyat düşüşlerini ve yeniden stoğa girenleri öne çıkarır."
        ),
        starter_skill_instructions_tr=(
            "Fiyatı en az %10 düşen ya da yeniden stoğa giren ürünlere öncelik ver. Küçük "
            "açıklama değişikliklerini ve stok tükenmek üzere değilse fiyat artışlarını düşük "
            "öncelikte tut."
        ),
        starter_skill_tags=("prices", "stock", "shopping"),
    ),
    StarterTemplate(
        template_id="competitor_catalog",
        category="catalog",
        title_tr="Rakip Katalog & Ürün Güncellemeleri",
        title_en="Competitor Catalog & Releases",
        summary_tr=(
            "Yeni çıkan ürünleri, paket/plan değişikliklerini ve katalog güncellemelerini izleyin."
        ),
        summary_en="Monitor new product launches, tier/pricing updates, and catalog additions.",
        goal_tr=(
            "Yeni ürün sürümleri, plan/fiyat değişiklikleri ve katalog eklemelerini başlık, özet "
            "ve bağlantısıyla izle."
        ),
        goal_en=(
            "Monitor new product releases, pricing or plan changes, and catalog entries with "
            "title, summary, and link."
        ),
        recommended_fetch_tier="static_http",
        recommended_interval_s=43_200,
        starter_skill_slug="catalog-release-focus",
        starter_skill_name="Catalog & Release Focus",
        starter_skill_description="Surface new launches, pricing tiers, and feature removals.",
        starter_skill_instructions=(
            "Flag newly added products, plan or pricing revisions, and discontinued offerings "
            "as high or medium priority. Group minor maintenance updates briefly at low priority."
        ),
        starter_skill_name_tr="Katalog ve sürüm odağı",
        starter_skill_description_tr=(
            "Yeni çıkanları, fiyat paketlerini ve kaldırılan özellikleri öne çıkarır."
        ),
        starter_skill_instructions_tr=(
            "Yeni eklenen ürünleri, paket ya da fiyat değişikliklerini ve satıştan kalkanları "
            "yüksek ya da orta öncelikle belirt. Küçük bakım güncellemelerini düşük öncelikte "
            "kısaca topla."
        ),
        starter_skill_tags=("catalog", "releases", "pricing"),
    ),
    StarterTemplate(
        template_id="official_announcements",
        category="official",
        title_tr="Belediye & Resmi Duyurular",
        title_en="Municipal & Official Announcements",
        summary_tr=(
            "İhale, imar, başvuru takvimi ve resmi PDF duyurularını tek yerden takip edin."
        ),
        summary_en=(
            "Watch tenders, zoning notices, public application windows, and official PDF notices."
        ),
        goal_tr=(
            "Resmi duyuruları, ihale ve başvuru ilanlarını başlık, yayın tarihi, kategori ve "
            "belge bağlantısıyla izle."
        ),
        goal_en=(
            "Track official notices, tenders, and public calls with title, publish date, "
            "category, and document link."
        ),
        recommended_fetch_tier="static_http",
        recommended_interval_s=21_600,
        starter_skill_slug="official-notice-triage",
        starter_skill_name="Official Notice Triage",
        starter_skill_description=(
            "Highlight tenders, zoning updates, public deadlines, and PDF attachments."
        ),
        starter_skill_instructions=(
            "Elevate tenders, zoning changes, public application deadlines, and newly published "
            "PDF directives. Summarize routine procedural notices concisely at low priority."
        ),
        starter_skill_name_tr="Resmî duyuru önceliklendirme",
        starter_skill_description_tr=(
            "İhaleleri, başvuru sürelerini ve yeni yayımlanan belgeleri öne çıkarır."
        ),
        starter_skill_instructions_tr=(
            "İhaleleri, imar değişikliklerini, halka açık başvuru sürelerini ve yeni "
            "yayımlanan PDF yönergelerini öne çıkar. Olağan usul duyurularını düşük öncelikte "
            "kısaca özetle."
        ),
        starter_skill_tags=("official", "municipal", "notices"),
    ),
)

_TEMPLATES_BY_ID: dict[str, StarterTemplate] = {t.template_id: t for t in STARTER_TEMPLATES}


def get_starter_template(template_id: str) -> StarterTemplate:
    cleaned = template_id.strip()
    template = _TEMPLATES_BY_ID.get(cleaned)
    if template is None:
        raise TemplateNotFoundError(f"Starter template not found: {template_id}")
    return template


async def list_starter_templates_with_install_state(
    db: Database,
) -> list[tuple[StarterTemplate, bool]]:
    """Return all curated templates alongside whether their starter Skill is already installed."""

    def _tx(conn: sqlite3.Connection) -> set[str]:
        return {row.slug for row in SkillRepository.list_all(conn)}

    installed_slugs = await db.run(_tx)
    return [(tmpl, tmpl.starter_skill_slug in installed_slugs) for tmpl in STARTER_TEMPLATES]


async def install_template_skill(
    db: Database,
    *,
    template_id: str,
    scope_radar_id: str | None = None,
    secrets_provider: Callable[[], Sequence[str]] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> SkillRecord:
    """Install a template's built-in starter Skill server-side with ``is_builtin=True`` (P4)."""
    template = get_starter_template(template_id)
    now = validate_utc_datetime(now_fn() if now_fn is not None else datetime.now(UTC))
    active_secrets = (
        tuple(s for s in secrets_provider() if isinstance(s, str) and s)
        if secrets_provider is not None
        else ()
    )

    def _tx(conn: sqlite3.Connection) -> SkillRecord:
        clean_radar = scope_radar_id.strip() if isinstance(scope_radar_id, str) else None
        clean_radar = clean_radar or None
        if clean_radar is not None and RadarRepository.get(conn, clean_radar) is None:
            raise SkillRadarNotFoundError(f"Radar not found: {clean_radar}")
        if SkillRepository.get_by_slug(conn, template.starter_skill_slug) is not None:
            raise SkillConflictError(
                f"Starter skill {template.starter_skill_slug!r} is already installed"
            )
        turkish = AppSettingsRepository.get_ui_locale(conn) == "tr"
        row = SkillRow(
            skill_id=f"skl_{new_ulid()}",
            slug=template.starter_skill_slug,
            name=(template.starter_skill_name_tr if turkish else template.starter_skill_name),
            description=(
                template.starter_skill_description_tr
                if turkish
                else template.starter_skill_description
            ),
            instructions=(
                template.starter_skill_instructions_tr
                if turkish
                else template.starter_skill_instructions
            ),
            tags_json=json.dumps(list(template.starter_skill_tags), ensure_ascii=False),
            scope_radar_id=clean_radar,
            enabled=True,
            is_builtin=True,
            created_at=now,
            updated_at=now,
        )
        try:
            persisted = SkillRepository.create(conn, row)
        except SkillSlugConflictError as exc:
            raise SkillConflictError(str(exc)) from exc
        AuditLogRepository.insert(
            conn,
            actor="user",
            action="skill.template_installed",
            resource_type="skill",
            resource_id=persisted.skill_id,
            detail={
                "template_id": template.template_id,
                "slug": persisted.slug,
                "scope_radar_id": persisted.scope_radar_id,
            },
            created_at=now,
            secrets=active_secrets,
        )
        return SkillRecord.from_row(persisted)

    return await db.run(_tx)


__all__ = [
    "STARTER_TEMPLATES",
    "StarterTemplate",
    "TemplateFetchTier",
    "TemplateNotFoundError",
    "get_starter_template",
    "install_template_skill",
    "list_starter_templates_with_install_state",
]
