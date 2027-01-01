import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";

import type { components } from "../api/generated";
import {
  createPreferenceRule,
  deletePreferenceRule,
  distillPreferenceRules,
  fetchPreferenceRules,
  fetchTelegramStatus,
  sendTelegramTest,
  updatePreferenceRule,
  updateTelegramSettings,
  type PreferenceRuleDTO,
  type TelegramStatusDTO,
} from "../api/preferencesClient";
import { ApiError } from "../api/sourcesClient";
import { useLocale, type Locale } from "../i18n";
import { formatTimestampTr } from "../lib/format";
import {
  formatPreferenceErrorMessage,
  formatTelegramErrorMessage,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  BellIcon,
  CheckCircleIcon,
  PlusIcon,
  ShieldCheckIcon,
  SparklesIcon,
  XIcon,
} from "./Icons";
import { Reveal } from "./Reveal";

type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];
type RuleKind = PreferenceRuleDTO["kind"];

export interface PreferencesTabProps {
  readonly radars?: readonly RadarSummaryDTO[];
  readonly now?: Date;
}

function getRuleKindLabel(kind: RuleKind, locale: Locale): string {
  switch (kind) {
    case "mute":
      return locale === "en" ? "Mute ($0)" : "Sessize al ($0)";
    case "boost":
      return locale === "en" ? "Boost priority" : "Öne çıkar";
    case "keyword_filter":
      return locale === "en" ? "Keyword filter ($0)" : "Anahtar kelime ($0)";
  }
}

export function PreferencesTab({ radars = [], now }: PreferencesTabProps) {
  const { locale, tx } = useLocale();
  const localeRef = useRef<Locale>(locale);
  localeRef.current = locale;

  const kindId = useId();
  const patternId = useId();
  const fieldId = useId();
  const weightId = useId();
  const scopeId = useId();
  const rulesErrorId = useId();

  const [rules, setRules] = useState<readonly PreferenceRuleDTO[]>([]);
  const [rulesLoading, setRulesLoading] = useState(false);
  const [rulesError, setRulesError] = useState<string | null>(null);
  const [invalidRuleField, setInvalidRuleField] = useState<"pattern" | "weight" | null>(null);
  const [rulesNotice, setRulesNotice] = useState<string | null>(null);

  const [newKind, setNewKind] = useState<RuleKind>("mute");
  const [newPattern, setNewPattern] = useState("");
  const [newField, setNewField] = useState("");
  const [newWeight, setNewWeight] = useState("0.35");
  const [newScopeRadarId, setNewScopeRadarId] = useState("");
  const [creatingRule, setCreatingRule] = useState(false);
  const [distilling, setDistilling] = useState(false);
  const [busyRuleId, setBusyRuleId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const [telegram, setTelegram] = useState<TelegramStatusDTO | null>(null);
  const [tgLoading, setTgLoading] = useState(false);
  const [tgError, setTgError] = useState<string | null>(null);
  const [tgNotice, setTgNotice] = useState<string | null>(null);
  const [tgBusy, setTgBusy] = useState(false);

  const loadAll = useCallback((signal?: AbortSignal): void => {
    setRulesLoading(true);
    setTgLoading(true);
    setRulesError(null);
    setTgError(null);
    void fetchPreferenceRules(signal)
      .then((res) => {
        if (!signal?.aborted) {
          setRules(res.items ?? []);
          setRulesLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (signal?.aborted) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setRulesError(
          formatPreferenceErrorMessage(status, msg, localeRef.current),
        );
        setRulesLoading(false);
      });
    void fetchTelegramStatus(signal)
      .then((res) => {
        if (!signal?.aborted) {
          setTelegram(res);
          setTgLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (signal?.aborted) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setTgError(formatTelegramErrorMessage(status, msg, localeRef.current));
        setTgLoading(false);
      });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadAll(controller.signal);
    return () => controller.abort();
  }, [loadAll]);

  useEffect(() => {
    setRulesNotice(null);
    setTgNotice(null);
  }, [locale]);

  const radarNameById = new Map(radars.map((r) => [r.radar_id, r.name]));

  const handleCreateRule = (event: FormEvent): void => {
    event.preventDefault();
    const trimmedPattern = newPattern.trim();
    if (trimmedPattern.length < 2) {
      setInvalidRuleField("pattern");
      setRulesError(
        tx(
          "Anahtar ifade en az 2 karakter olmalıdır.",
          "Pattern must be at least 2 characters.",
        ),
      );
      return;
    }
    const parsedWeight =
      newKind === "boost" ? Number.parseFloat(newWeight) : 0.0;
    if (
      newKind === "boost" &&
      (!Number.isFinite(parsedWeight) || parsedWeight <= 0 || parsedWeight > 1)
    ) {
      setInvalidRuleField("weight");
      setRulesError(
        tx(
          "Öncelik ağırlığı 0,01 ile 1,00 arasında olmalıdır.",
          "Boost weight must be between 0.01 and 1.00.",
        ),
      );
      return;
    }

    setCreatingRule(true);
    setInvalidRuleField(null);
    setRulesError(null);
    setRulesNotice(null);
    void createPreferenceRule({
      kind: newKind,
      pattern: trimmedPattern,
      field_name: newField.trim() || null,
      weight: newKind === "boost" ? parsedWeight : 0.0,
      scope_radar_id: newScopeRadarId || null,
      enabled: true,
    })
      .then((created) => {
        setRules((prev) => [created, ...prev]);
        setNewPattern("");
        setNewField("");
        setCreatingRule(false);
        setRulesNotice(
          localeRef.current === "en"
            ? "Preference rule added."
            : "Tercih kuralı eklendi.",
        );
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setInvalidRuleField("pattern");
        setRulesError(
          formatPreferenceErrorMessage(status, msg, localeRef.current),
        );
        setCreatingRule(false);
      });
  };

  const handleDistill = (): void => {
    setDistilling(true);
    setRulesError(null);
    setRulesNotice(null);
    void distillPreferenceRules({
      scope_radar_id: newScopeRadarId || null,
      min_occurrences: 2,
      use_llm: false,
    })
      .then((res) => {
        const createdList = res.created ?? [];
        if (createdList.length > 0) {
          setRules((prev) => [...createdList, ...prev]);
        }
        setDistilling(false);
        setRulesNotice(
          createdList.length > 0
            ? localeRef.current === "en"
              ? `Analyzed ${res.analyzed_feedback_count} feedback entries and created ${createdList.length} new rule(s).`
              : `${res.analyzed_feedback_count} geri bildirim incelendi, ${createdList.length} yeni kural çıkarıldı.`
            : localeRef.current === "en"
              ? `Analyzed ${res.analyzed_feedback_count} feedback entries; no new recurring patterns found.`
              : `${res.analyzed_feedback_count} geri bildirim incelendi; yeni tekrarlayan kalıp bulunmadı.`,
        );
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setRulesError(
          formatPreferenceErrorMessage(status, msg, localeRef.current),
        );
        setDistilling(false);
      });
  };

  const handleToggleRule = (rule: PreferenceRuleDTO): void => {
    setBusyRuleId(rule.rule_id);
    setRulesError(null);
    setRulesNotice(null);
    void updatePreferenceRule(rule.rule_id, { enabled: !rule.enabled })
      .then((updated) => {
        setRules((prev) =>
          prev.map((item) =>
            item.rule_id === updated.rule_id ? updated : item,
          ),
        );
        setBusyRuleId(null);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setRulesError(
          formatPreferenceErrorMessage(status, msg, localeRef.current),
        );
        setBusyRuleId(null);
      });
  };

  const handleConfirmDelete = (ruleId: string): void => {
    setBusyRuleId(ruleId);
    setRulesError(null);
    setRulesNotice(null);
    void deletePreferenceRule(ruleId)
      .then(() => {
        setRules((prev) => prev.filter((item) => item.rule_id !== ruleId));
        setConfirmDeleteId(null);
        setBusyRuleId(null);
        setRulesNotice(
          localeRef.current === "en"
            ? "Preference rule deleted."
            : "Tercih kuralı silindi.",
        );
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setRulesError(
          formatPreferenceErrorMessage(status, msg, localeRef.current),
        );
        setBusyRuleId(null);
      });
  };

  const handleToggleTelegram = (): void => {
    if (!telegram) {
      return;
    }
    const nextEnabled = !telegram.enabled;
    setTgBusy(true);
    setTgError(null);
    setTgNotice(null);
    void updateTelegramSettings(nextEnabled)
      .then((updated) => {
        setTelegram(updated);
        setTgBusy(false);
        setTgNotice(
          updated.enabled
            ? localeRef.current === "en"
              ? "Telegram push alerts enabled."
              : "Telegram bildirimleri açıldı."
            : localeRef.current === "en"
              ? "Telegram push alerts disabled."
              : "Telegram bildirimleri kapatıldı.",
        );
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setTgError(formatTelegramErrorMessage(status, msg, localeRef.current));
        setTgBusy(false);
      });
  };

  const handleSendTelegramTest = (): void => {
    setTgBusy(true);
    setTgError(null);
    setTgNotice(null);
    void sendTelegramTest()
      .then((res) => {
        setTgBusy(false);
        setTelegram((prev) =>
          prev
            ? { ...prev, last_sent_at: res.sent_at, last_error: null }
            : prev,
        );
        setTgNotice(
          localeRef.current === "en"
            ? "Test message sent to your Telegram chat."
            : "Test mesajı Telegram sohbetinize gönderildi.",
        );
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setTgError(formatTelegramErrorMessage(status, msg, localeRef.current));
        setTgBusy(false);
      });
  };

  return (
    <div className="settings-stack" data-preferences-tab="true">
      <section className="xray-card telegram-card" data-telegram-card="true">
        <div className="pref-section-head">
          <div>
            <h2 className="telegram-card-title">
              <BellIcon />
              <span>{tx("Telegram", "Telegram")}</span>
            </h2>
            <p className="xray-muted">
              {tx(
                "Değişiklikler telefonunuza da gelir.",
                "Changes also reach your phone.",
              )}
            </p>
          </div>
          {telegram ? (
            <span className="xray-chip" data-telegram-configured={String(telegram.configured)}>
              <ShieldCheckIcon />
              <span>
                {telegram.configured
                  ? tx("Yapılandırıldı", "Configured")
                  : tx("Yapılandırılmadı", "Not configured")}
              </span>
            </span>
          ) : null}
        </div>

        {tgError !== null ? (
          <div className="explore-alert explore-alert--danger" role="alert">
            <AlertOctagonIcon />
            <p className="explore-alert-text">{tgError}</p>
          </div>
        ) : null}

        {tgNotice !== null ? (
          <div className="explore-alert explore-alert--info" role="status">
            <CheckCircleIcon />
            <p className="explore-alert-text">{tgNotice}</p>
          </div>
        ) : null}

        {tgLoading ? (
          <p className="xray-muted">
            {tx("Telegram durumu yükleniyor…", "Loading Telegram status…")}
          </p>
        ) : telegram ? (
          <div className="telegram-status-body">
            {telegram.configured ? (
              <p className="xray-muted">
                {tx("Sohbet kimliği:", "Chat ID:")}{" "}
                <code className="num">{telegram.masked_chat_id ?? "****"}</code>
                {telegram.last_sent_at ? (
                  <>
                    {" · "}
                    {tx("Son gönderim:", "Last sent:")}{" "}
                    <span className="num">
                      {formatTimestampTr(telegram.last_sent_at, now, locale)}
                    </span>
                  </>
                ) : null}
              </p>
            ) : (
              <p className="xray-muted">
                {tx(
                  "Etkinleştirmek için ~/.config/faren/.env dosyasına TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID ekleyip sunucuyu yeniden başlatın.",
                  "To enable, add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to ~/.config/faren/.env and restart the server.",
                )}
              </p>
            )}

            {telegram.last_error ? (
              <p className="xray-muted" data-telegram-last-error="true">
                {tx("Son teslimat uyarısı:", "Last delivery note:")}{" "}
                {telegram.last_error}
              </p>
            ) : null}

            <div className="telegram-actions">
              <button
                type="button"
                className={telegram.enabled ? "btn quiet" : "btn primary"}
                disabled={tgBusy || !telegram.configured}
                data-action="toggle-telegram"
                onClick={handleToggleTelegram}
              >
                {telegram.enabled
                  ? tx("Telegram bildirimlerini kapat", "Disable Telegram alerts")
                  : tx("Telegram bildirimlerini aç", "Enable Telegram alerts")}
              </button>
              <button
                type="button"
                className="btn quiet"
                disabled={tgBusy || !telegram.configured}
                data-action="send-telegram-test"
                onClick={handleSendTelegramTest}
              >
                {tx("Test mesajı gönder", "Send test message")}
              </button>
            </div>
          </div>
        ) : null}
      </section>

      <section className="xray-card">
        <div className="pref-section-head">
          <div>
            <h2 className="pref-section-title">
              {tx("Önem kuralları", "What matters")}
            </h2>
            <p className="xray-muted">
              {tx(
                "Bir ifadeyi susturun ya da öne çıkarın.",
                "Mute a phrase, or bring it to the front.",
              )}
            </p>
          </div>
          <button
            type="button"
            className="btn quiet"
            disabled={distilling}
            aria-busy={distilling}
            data-action="distill-preferences"
            onClick={handleDistill}
          >
            <SparklesIcon />
            <span>
              {distilling
                ? tx("Çıkarılıyor…", "Distilling…")
                : tx("Geri bildirimden kural çıkar", "Distill from feedback")}
            </span>
          </button>
        </div>

        {rulesError !== null ? (
          <div id={rulesErrorId} className="explore-alert explore-alert--danger" role="alert">
            <AlertOctagonIcon />
            <p className="explore-alert-text">{rulesError}</p>
          </div>
        ) : null}

        {rulesNotice !== null ? (
          <div className="explore-alert explore-alert--info" role="status">
            <CheckCircleIcon />
            <p className="explore-alert-text">{rulesNotice}</p>
          </div>
        ) : null}

        {rulesLoading ? (
          <p className="xray-muted">
            {tx("Kurallar yükleniyor…", "Loading rules…")}
          </p>
        ) : rules.length === 0 ? (
          <p className="xray-muted">
            {tx(
              "Henüz kural yok.",
              "No rules yet.",
            )}
          </p>
        ) : (
          <div className="pref-rules-list" data-pref-rules-list="true">
            {rules.map((rule) => {
              const isBusy = busyRuleId === rule.rule_id;
              const scopeName = rule.scope_radar_id
                ? (radarNameById.get(rule.scope_radar_id) ?? rule.scope_radar_id)
                : tx("Genel", "Global");
              return (
                <article
                  key={rule.rule_id}
                  className="pref-rule-card"
                  data-pref-rule-id={rule.rule_id}
                >
                  <div className="pref-rule-main">
                    <div className="pref-rule-badges">
                      <span className="xray-chip">
                        {getRuleKindLabel(rule.kind, locale)}
                      </span>
                      <span className="xray-chip">
                        {rule.origin === "distilled"
                          ? tx("Çıkarılmış", "Distilled")
                          : tx("Kullanıcı", "User")}
                      </span>
                      <span className="xray-chip">{scopeName}</span>
                      {rule.kind === "boost" ? (
                        <span className="xray-chip num">
                          +{rule.weight.toFixed(2)}
                        </span>
                      ) : null}
                    </div>
                    <p className="pref-rule-pattern">
                      <code>{rule.pattern}</code>
                      {rule.field_name ? (
                        <span className="xray-muted">
                          {" "}
                          · {rule.field_name}
                        </span>
                      ) : null}
                    </p>
                  </div>

                  <div className="pref-rule-actions">
                    <button
                      type="button"
                      className="btn quiet"
                      disabled={isBusy}
                      onClick={() => handleToggleRule(rule)}
                    >
                      {rule.enabled
                        ? tx("Devre dışı bırak", "Disable")
                        : tx("Etkinleştir", "Enable")}
                    </button>
                    {confirmDeleteId === rule.rule_id ? (
                      <>
                        <button
                          type="button"
                          className="btn danger"
                          disabled={isBusy}
                          onClick={() => handleConfirmDelete(rule.rule_id)}
                        >
                          {tx("Silmeyi onayla", "Confirm delete")}
                        </button>
                        <button
                          type="button"
                          className="btn quiet"
                          disabled={isBusy}
                          onClick={() => setConfirmDeleteId(null)}
                        >
                          <XIcon />
                          <span>{tx("Vazgeç", "Cancel")}</span>
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="btn quiet"
                        disabled={isBusy}
                        onClick={() => setConfirmDeleteId(rule.rule_id)}
                      >
                        {tx("Sil", "Delete")}
                      </button>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        )}

        <Reveal label={tx("Yeni kural", "New rule")}>
        <form className="pref-form" onSubmit={handleCreateRule}>
          <div className="pref-form-grid">
            <div className="xray-field">
              <label className="xray-field-label" htmlFor={kindId}>
                {tx("Kural türü", "Rule type")}
              </label>
              <select
                id={kindId}
                className="xray-select"
                value={newKind}
                onChange={(e) => setNewKind(e.target.value as RuleKind)}
                disabled={creatingRule}
              >
                <option value="mute">
                  {tx("Sessize al", "Mute")}
                </option>
                <option value="boost">
                  {tx("Öne çıkar", "Boost priority")}
                </option>
                <option value="keyword_filter">
                  {tx("Yalnız bunu geçenler", "Only with this phrase")}
                </option>
              </select>
            </div>

            <div className="xray-field">
              <label className="xray-field-label" htmlFor={patternId}>
                {tx("Eşleşecek ifade", "Match text")}
              </label>
              <input
                id={patternId}
                type="text"
                className="xray-input"
                maxLength={160}
                aria-invalid={invalidRuleField === "pattern" ? true : undefined}
                aria-describedby={rulesError !== null && invalidRuleField === "pattern" ? rulesErrorId : undefined}
                value={newPattern}
                onChange={(e) => {
                  setNewPattern(e.target.value);
                  if (invalidRuleField === "pattern") setInvalidRuleField(null);
                }}
                placeholder={tx("Örn: doktora bursu", "e.g. fellowship")}
                disabled={creatingRule}
              />
            </div>

            <div className="xray-field">
              <label className="xray-field-label" htmlFor={fieldId}>
                {tx("Alan (isteğe bağlı)", "Field (optional)")}
              </label>
              <input
                id={fieldId}
                type="text"
                className="xray-input"
                maxLength={64}
                value={newField}
                onChange={(e) => setNewField(e.target.value)}
                placeholder={tx("Tüm alanlar", "All fields")}
                disabled={creatingRule}
              />
            </div>

            {newKind === "boost" ? (
              <div className="xray-field">
                <label className="xray-field-label" htmlFor={weightId}>
                  {tx("Ağırlık (0,05–1,00)", "Boost weight (0.05–1.00)")}
                </label>
                <input
                  id={weightId}
                  type="number"
                  step="0.05"
                  min="0.05"
                  max="1"
                  className="xray-input"
                  aria-invalid={invalidRuleField === "weight" ? true : undefined}
                  aria-describedby={rulesError !== null && invalidRuleField === "weight" ? rulesErrorId : undefined}
                  value={newWeight}
                  onChange={(e) => {
                    setNewWeight(e.target.value);
                    if (invalidRuleField === "weight") setInvalidRuleField(null);
                  }}
                  disabled={creatingRule}
                />
              </div>
            ) : null}

            <div className="xray-field">
              <label className="xray-field-label" htmlFor={scopeId}>
                {tx("Kapsam", "Scope")}
              </label>
              <select
                id={scopeId}
                className="xray-select"
                value={newScopeRadarId}
                onChange={(e) => setNewScopeRadarId(e.target.value)}
                disabled={creatingRule}
              >
                <option value="">{tx("Tüm çalışma alanı", "All workspace")}</option>
                {radars.map((radar) => (
                  <option key={radar.radar_id} value={radar.radar_id}>
                    {radar.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="pref-form-actions">
            <button
              type="submit"
              className="btn primary"
              disabled={creatingRule}
              aria-busy={creatingRule}
            >
              <PlusIcon />
              <span>{tx("Kural ekle", "Add rule")}</span>
            </button>
          </div>
        </form>
        </Reveal>
      </section>
    </div>
  );
}
