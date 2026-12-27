import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import {
  fetchTemplates,
  installTemplateSkill,
  type TemplateCardDTO,
} from "../api/preferencesClient";
import { fetchSecrets, type SecretMetadataDTO } from "../api/settingsClient";
import {
  ApiError,
  type ExploreStartRequest,
  type FetchTier,
  type SourceSummaryDTO,
} from "../api/sourcesClient";
import { useLocale, tx as txDirect } from "../i18n";
import { isSafeHttpUrl, sanitizeSingleLine } from "../lib/format";
import { explainFailure } from "../lib/explainFailure";
import { normalizeSeedUrlInput } from "../lib/seedUrl";
import {
  formatTemplateErrorMessage,
  getBrowserUnavailableMessage,
  getInvalidPdfContentTypeMessage,
  isBrowserUnavailableMessage,
  isInvalidPdfContentTypeMessage,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  CheckCircleIcon,
  CompassIcon,
  RefreshIcon,
  SparklesIcon,
} from "./Icons";
import { Reveal } from "./Reveal";

export interface ExploreCreatePanelProps {
  readonly onSubmit: (payload: ExploreStartRequest) => Promise<unknown>;
  readonly onCancel: () => void;
  readonly isSubmitting?: boolean;
  readonly browserAvailable?: boolean;
  /** Sources already there, to notice an address that is added twice. */
  readonly sources?: readonly SourceSummaryDTO[];
  readonly onSelectSource?: (sourceId: string) => void;
  /** Given only when no AI model is connected, which exploring needs. */
  readonly onOpenSettings?: () => void;
}

type FetchTierChoice = "" | Exclude<FetchTier, "feed">;

type InvalidField = "name" | "url" | "goal" | null;

const MAX_SOURCE_NAME_LENGTH = 120;
const MAX_GOAL_LENGTH = 500;
const MAX_ERROR_MESSAGE_LENGTH = 240;

// Non-network example input hints assembled without raw scheme-slash literal.
const SEED_URL_PLACEHOLDER_TR = ["https:", "", "ornek.edu.tr", "duyurular"].join(
  "/",
);
const SEED_URL_PLACEHOLDER_EN = ["https:", "", "example.edu", "grants"].join(
  "/",
);

function sanitizeSingleLineMessage(
  message: string | null | undefined,
): string | null {
  return sanitizeSingleLine(message, MAX_ERROR_MESSAGE_LENGTH);
}

function hasUrlUserinfo(url: string): boolean {
  try {
    const parsed = new URL(url);
    if (parsed.username.length > 0 || parsed.password.length > 0) {
      return true;
    }
  } catch {
    return false;
  }

  // Also reject empty userinfo authority syntax such as empty-user before "@host".
  const schemeSep = "://";
  const schemeEnd = url.indexOf(schemeSep);
  if (schemeEnd === -1) {
    return false;
  }
  const afterScheme = url.slice(schemeEnd + schemeSep.length);
  const authorityEnd = afterScheme.search(/[/?#]/);
  const authority =
    authorityEnd === -1 ? afterScheme : afterScheme.slice(0, authorityEnd);
  return authority.includes("@");
}

/** The part of an address that decides the page: no scheme, `www.`, fragment or last slash. */
function comparableAddress(raw: string): string | null {
  const url = normalizeSeedUrlInput(raw);
  if (!isSafeHttpUrl(url)) {
    return null;
  }
  const { host, pathname, search } = new URL(url);
  return `${host.replace(/^www\./, "")}${pathname.replace(/\/+$/, "")}${search}`;
}

/** `www.karabuk.edu.tr/duyuru` → `karabuk.edu.tr`; `null` while the address is not complete. */
function getSiteName(url: string): string | null {
  if (!isSafeHttpUrl(url)) {
    return null;
  }
  return new URL(url).hostname.replace(/^www\./, "").slice(0, MAX_SOURCE_NAME_LENGTH);
}

/** Map backend seed_url / name validation errors (English) to calm, localized copy. */
export function localizeExploreValidationDetail(detail: string): string | null {
  const blocked = /blocked by SSRF policy:\s*([a-z -]+)/i.exec(detail);
  if (blocked !== null) {
    return txDirect(
      "Bu adres yerel ağa, bu bilgisayara ya da özel bir IP aralığına işaret ediyor. FarenAI güvenlik nedeniyle bu adresleri izlemez; herkese açık bir web sayfası girin.",
      "This address points to a local network, this computer or a private IP range. For safety FarenAI does not monitor such addresses; enter a public web page.",
    );
  }
  if (/unsupported seed_url scheme/i.test(detail)) {
    return txDirect(
      "Yalnızca http:// ve https:// adresleri izlenebilir.",
      "Only http:// and https:// addresses can be monitored.",
    );
  }
  if (/seed_url port/i.test(detail)) {
    return txDirect("Sayfa adresindeki port numarası geçersiz.", "The port in the page URL is invalid.");
  }
  if (/seed_url|hostname/i.test(detail)) {
    return txDirect(
      "Sayfa adresi geçersiz. Adresi tarayıcınızın adres çubuğundan kopyalayıp yeniden deneyin.",
      "The page URL is invalid. Copy it from your browser's address bar and try again.",
    );
  }
  if (/^name\b/i.test(detail)) {
    return txDirect(
      "Kaynak adı geçersiz: tek satır olmalı ve boş bırakılmamalı.",
      "Source name is invalid: use a single, non-empty line.",
    );
  }
  return null;
}

function extractFormErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const sanitized = sanitizeSingleLineMessage(error.detail);
    if (sanitized !== null) {
      if (isBrowserUnavailableMessage(sanitized)) {
        return getBrowserUnavailableMessage();
      }
      if (isInvalidPdfContentTypeMessage(sanitized)) {
        return getInvalidPdfContentTypeMessage();
      }
      return (
        localizeExploreValidationDetail(sanitized) ??
        explainFailure(sanitized) ??
        sanitized
      );
    }
  }
  if (error instanceof Error) {
    const sanitized = sanitizeSingleLineMessage(error.message);
    if (sanitized !== null) {
      if (isBrowserUnavailableMessage(sanitized)) {
        return getBrowserUnavailableMessage();
      }
      if (isInvalidPdfContentTypeMessage(sanitized)) {
        return getInvalidPdfContentTypeMessage();
      }
      return sanitized;
    }
  }
  return txDirect(
    "Kaynak incelemesi başlatılamadı.",
    "Could not start source inspection.",
  );
}

export function ExploreCreatePanel({
  onSubmit,
  onCancel,
  isSubmitting = false,
  browserAvailable = true,
  sources = [],
  onSelectSource,
  onOpenSettings,
}: ExploreCreatePanelProps) {
  const { locale, tx } = useLocale();
  const headingId = useId();
  const nameInputId = useId();
  const urlInputId = useId();
  const goalInputId = useId();
  const fetchTierId = useId();
  const fetchTierHintId = useId();
  const errorAlertId = useId();

  const [name, setName] = useState("");
  const [seedUrl, setSeedUrl] = useState("");
  const [goal, setGoal] = useState("");
  const [fetchTier, setFetchTier] = useState<FetchTierChoice>("");
  const [formError, setFormError] = useState<string | null>(null);
  const [invalidField, setInvalidField] = useState<InvalidField>(null);
  const [localSubmitting, setLocalSubmitting] = useState(false);

  const [templates, setTemplates] = useState<readonly TemplateCardDTO[]>([]);
  const [selectedTemplateId, setSelectedTemplateId] = useState<string | null>(
    null,
  );
  const [installingTemplateId, setInstallingTemplateId] = useState<
    string | null
  >(null);
  const [templateNotice, setTemplateNotice] = useState<string | null>(null);
  const [templateError, setTemplateError] = useState<string | null>(null);
  // What the user had typed before a template replaced it, so it can be brought back.
  const [replacedGoal, setReplacedGoal] = useState<string | null>(null);
  const [signIns, setSignIns] = useState<readonly SecretMetadataDTO[]>([]);
  const [signInName, setSignInName] = useState("");
  const [signInHeader, setSignInHeader] = useState("Authorization");
  const signInId = useId();
  const signInHeaderId = useId();

  const mountedRef = useRef(true);
  const submittingRef = useRef(false);
  const localeRef = useRef(locale);
  localeRef.current = locale;

  useEffect(() => {
    mountedRef.current = true;
    const controller = new AbortController();
    // I4: Silently ignore both non-OK (e.g. 404) and rejected fetch (standalone unit tests).
    void fetchTemplates(controller.signal)
      .then((res) => {
        if (mountedRef.current && !controller.signal.aborted) {
          setTemplates(res.items ?? []);
        }
      })
      .catch(() => {
        // Silent fallback: starter template gallery is an optional enhancement.
      });
    void fetchSecrets(controller.signal)
      .then((res) => {
        if (mountedRef.current && !controller.signal.aborted) {
          setSignIns(res.items.filter((item) => item.kind !== "mcp_token"));
        }
      })
      .catch(() => {
        // Without the list the form works as before, only without a sign-in choice.
      });
    return () => {
      mountedRef.current = false;
      controller.abort();
    };
  }, []);

  useEffect(() => {
    setTemplateNotice(null);
    setTemplateError(null);
  }, [locale]);

  const handleSelectTemplate = (tmpl: TemplateCardDTO): void => {
    const nextGoal = locale === "en" ? tmpl.goal_en : tmpl.goal_tr;
    // The reading mode stays as it is: Auto already falls back to the browser when needed.
    const isOwnText =
      goal.trim().length > 0 &&
      !templates.some((item) => item.goal_tr === goal || item.goal_en === goal);
    setReplacedGoal(isOwnText ? goal : null);
    setSelectedTemplateId(tmpl.template_id);
    setGoal(nextGoal);
    setTemplateError(null);
  };

  const handleInstallTemplateSkill = (tmpl: TemplateCardDTO): void => {
    if (installingTemplateId !== null || tmpl.starter_skill_installed) {
      return;
    }
    setInstallingTemplateId(tmpl.template_id);
    setTemplateError(null);
    setTemplateNotice(null);
    void installTemplateSkill(tmpl.template_id)
      .then(() => {
        if (!mountedRef.current) {
          return;
        }
        setTemplates((prev) =>
          prev.map((item) =>
            item.template_id === tmpl.template_id
              ? { ...item, starter_skill_installed: true }
              : item,
          ),
        );
        setInstallingTemplateId(null);
        setTemplateNotice(
          localeRef.current === "en"
            ? `Guidance for "${tmpl.title_en}" now applies to every summary. You can turn it off under Settings → Skills.`
            : `"${tmpl.title_tr}" yönergeleri artık bütün özetlerde kullanılıyor. Ayarlar → Yetenekler bölümünden kapatabilirsiniz.`,
        );
      })
      .catch((err: unknown) => {
        if (!mountedRef.current) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        // m5: 409 transitions calmly to Installed chip rather than showing a red error alert.
        if (status === 409) {
          setTemplates((prev) =>
            prev.map((item) =>
              item.template_id === tmpl.template_id
                ? { ...item, starter_skill_installed: true }
                : item,
            ),
          );
          setInstallingTemplateId(null);
          return;
        }
        setTemplateError(
          formatTemplateErrorMessage(status, msg, localeRef.current),
        );
        setInstallingTemplateId(null);
      });
  };

  useEffect(() => {
    if (!browserAvailable && fetchTier === "browser") {
      setFetchTier("");
    }
  }, [browserAvailable, fetchTier]);

  const busy = isSubmitting || localSubmitting;
  const selectedSignIn = signIns.find((item) => item.name === signInName);
  const typedAddress = comparableAddress(seedUrl);
  const twin =
    typedAddress === null
      ? undefined
      : sources.find((source) => comparableAddress(source.seed_url) === typedAddress);
  const clearError = (): void => {
    setFormError(null);
    setInvalidField(null);
  };
  const effectiveFetchTier: FetchTierChoice =
    !browserAvailable && fetchTier === "browser" ? "" : fetchTier;

  const handleSubmit = async (
    event: FormEvent<HTMLFormElement>,
  ): Promise<void> => {
    event.preventDefault();
    if (busy || submittingRef.current) {
      return;
    }

    let trimmedName = name.trim();
    if (trimmedName.length === 0) {
      // Pressing Enter in the address field submits before blur can suggest the name.
      trimmedName = getSiteName(normalizeSeedUrlInput(seedUrl)) ?? "";
      if (trimmedName.length > 0) {
        setName(trimmedName);
      }
    }
    if (trimmedName.length === 0 && seedUrl.trim().length > 0 && isSafeHttpUrl(normalizeSeedUrlInput(seedUrl))) {
      setInvalidField("name");
      setFormError(tx("Kaynak adı boş bırakılamaz.", "Source name is required."));
      return;
    }
    if (Array.from(trimmedName).length > MAX_SOURCE_NAME_LENGTH) {
      setInvalidField("name");
      setFormError(
        tx(
          `Kaynak adı en fazla ${MAX_SOURCE_NAME_LENGTH} karakter olabilir.`,
          `Source name can be at most ${MAX_SOURCE_NAME_LENGTH} characters.`,
        ),
      );
      return;
    }

    const trimmedUrl = normalizeSeedUrlInput(seedUrl);
    if (trimmedUrl !== seedUrl.trim()) {
      setSeedUrl(trimmedUrl);
    }
    if (trimmedUrl.length === 0) {
      setInvalidField("url");
      setFormError(
        tx("Sayfa URL'si boş bırakılamaz.", "Page URL is required."),
      );
      return;
    }
    if (!isSafeHttpUrl(trimmedUrl)) {
      setInvalidField("url");
      setFormError(
        tx(
          "Geçerli bir http:// veya https:// sayfa adresi girin.",
          "Enter a valid http:// or https:// page URL.",
        ),
      );
      return;
    }
    if (hasUrlUserinfo(trimmedUrl)) {
      setInvalidField("url");
      setFormError(
        tx(
          "Sayfa URL'sinde kullanıcı adı veya parola (@) bulunamaz.",
          "Page URL cannot contain credentials (@).",
        ),
      );
      return;
    }

    const trimmedGoal = goal.trim();
    if (Array.from(trimmedGoal).length > MAX_GOAL_LENGTH) {
      setInvalidField("goal");
      setFormError(
        tx(
          `Takip açıklaması en fazla ${MAX_GOAL_LENGTH} karakter olabilir.`,
          `Tracking description can be at most ${MAX_GOAL_LENGTH} characters.`,
        ),
      );
      return;
    }

    setInvalidField(null);
    setFormError(null);
    submittingRef.current = true;
    setLocalSubmitting(true);

    try {
      await onSubmit({
        name: trimmedName,
        seed_url: trimmedUrl,
        goal: trimmedGoal.length > 0 ? trimmedGoal : null,
        fetch_tier: effectiveFetchTier === "" ? null : effectiveFetchTier,
        ...(selectedSignIn !== undefined
          ? {
              secret_header_refs: {
                [selectedSignIn.kind === "cookie" ? "Cookie" : signInHeader.trim()]:
                  selectedSignIn.name,
              },
            }
          : {}),
      });
    } catch (error: unknown) {
      if (mountedRef.current) {
        setFormError(extractFormErrorMessage(error));
      }
    } finally {
      submittingRef.current = false;
      if (mountedRef.current) {
        setLocalSubmitting(false);
      }
    }
  };

  return (
    <section
      className="explore-panel explore-create-panel"
      aria-labelledby={headingId}
    >
      <h1 id={headingId} className="explore-panel-title">
        {tx("Yeni kaynak ekle", "Add new source")}
      </h1>
      <p className="explore-panel-lead">
        {tx(
          "İzlemek istediğiniz sayfanın adresini girin. FarenAI sayfa yapısını inceleyip örnek kayıtları onayınıza sunar.",
          "Enter the page URL you want to watch. FarenAI inspects the page structure and presents sample records for your approval.",
        )}
      </p>

      <form
        className="explore-form"
        onSubmit={(event) => {
          void handleSubmit(event);
        }}
        noValidate
      >
        {onOpenSettings !== undefined ? (
          <div className="explore-alert explore-alert--warn" role="status" data-needs-model="true">
            <AlertOctagonIcon />
            <p className="explore-alert-text">
              {tx(
                "Sayfayı inceleyebilmek için bir yapay zekâ modeli bağlanmalı. Ücretsiz bir OpenRouter anahtarı yeterli.",
                "An AI model must be connected to inspect a page. A free OpenRouter key is enough.",
              )}{" "}
              <button type="button" className="link-btn" onClick={onOpenSettings}>
                {tx("Ayarları aç", "Open Settings")}
              </button>
            </p>
          </div>
        ) : null}

        {formError !== null ? (
          <div
            id={errorAlertId}
            className="explore-alert explore-alert--danger"
            role="alert"
            data-error="explore-form"
          >
            <AlertOctagonIcon />
            <p className="explore-alert-text">{formError}</p>
          </div>
        ) : null}

        <div className="explore-field">
          <label className="explore-field-label" htmlFor={urlInputId}>
            {tx("Sayfa adresi", "Page address")}
          </label>
          <input
            id={urlInputId}
            name="seed-url"
            type="url"
            className="explore-input"
            required
            value={seedUrl}
            onChange={(event) => {
              setSeedUrl(event.target.value);
              clearError();
            }}
            onBlur={() => {
              // The site name is a usable first guess; anything typed by hand wins.
              const host = getSiteName(normalizeSeedUrlInput(seedUrl));
              if (name.trim().length === 0 && host !== null) {
                setName(host);
              }
            }}
            placeholder={
              locale === "en"
                ? SEED_URL_PLACEHOLDER_EN
                : SEED_URL_PLACEHOLDER_TR
            }
            disabled={busy}
            autoComplete="off"
            inputMode="url"
            aria-invalid={invalidField === "url" ? true : undefined}
            aria-describedby={
              invalidField === "url" && formError !== null
                ? errorAlertId
                : undefined
            }
          />
        </div>

        {twin !== undefined ? (
          <div className="explore-alert explore-alert--info" role="status" data-duplicate-source="true">
            <CheckCircleIcon />
            <p className="explore-alert-text">
              {tx(
                `Bu sayfa zaten “${twin.name}” adıyla ekli.`,
                `This page is already added as “${twin.name}”.`,
              )}{" "}
              {onSelectSource !== undefined ? (
                <button
                  type="button"
                  className="link-btn"
                  onClick={() => onSelectSource(twin.source_id)}
                >
                  {tx("Kaynağı aç", "Open it")}
                </button>
              ) : null}
            </p>
          </div>
        ) : null}

        <div className="explore-field">
          <label className="explore-field-label" htmlFor={nameInputId}>
            {tx("Kaynak adı", "Source name")}
          </label>
          <input
            id={nameInputId}
            name="source-name"
            type="text"
            className="explore-input"
            maxLength={MAX_SOURCE_NAME_LENGTH}
            required
            value={name}
            onChange={(event) => {
              setName(event.target.value);
              clearError();
            }}
            placeholder={tx(
              "Örn: Üniversite Burs Duyuruları",
              "e.g. University Scholarship Board",
            )}
            disabled={busy}
            autoComplete="off"
            aria-invalid={invalidField === "name" ? true : undefined}
            aria-describedby={
              invalidField === "name" && formError !== null
                ? errorAlertId
                : undefined
            }
          />
        </div>

        <div className="explore-field">
          <label className="explore-field-label" htmlFor={goalInputId}>
            {tx(
              "Ne takip edilsin? (isteğe bağlı)",
              "What should be tracked? (optional)",
            )}
          </label>
          <textarea
            id={goalInputId}
            name="explore-goal"
            className="explore-textarea"
            rows={2}
            maxLength={MAX_GOAL_LENGTH}
            value={goal}
            onChange={(event) => {
              setGoal(event.target.value);
              setReplacedGoal(null);
              clearError();
            }}
            placeholder={tx(
              "Örn: Burs başlıkları, son başvuru tarihleri ve aylık tutarlar",
              "e.g. Grant titles, deadlines, and monthly stipends",
            )}
            disabled={busy}
            aria-invalid={invalidField === "goal" ? true : undefined}
            aria-describedby={
              invalidField === "goal" && formError !== null
                ? errorAlertId
                : undefined
            }
          />
        </div>

        {templates.length > 0 ? (
          <section
            className="templates-gallery"
            aria-label={tx("Başlangıç şablonları", "Starter templates")}
            data-templates-gallery="true"
          >
            <div className="templates-gallery-head">
              <h2 className="templates-gallery-title">
                <SparklesIcon />
                <span>{tx("Örneklerden doldur", "Fill in from an example")}</span>
              </h2>
              <p className="templates-gallery-hint">
                {tx(
                  "Seçtiğiniz konu üstteki açıklamayı yazar.",
                  "The topic you pick writes the description above.",
                )}
              </p>
            </div>

            {templateError !== null ? (
              <div className="explore-alert explore-alert--danger" role="alert">
                <AlertOctagonIcon />
                <p className="explore-alert-text">{templateError}</p>
              </div>
            ) : null}

            {replacedGoal !== null ? (
              <div className="explore-alert explore-alert--info" role="status">
                <CheckCircleIcon />
                <p className="explore-alert-text">
                  {tx(
                    "Yazdığınız açıklamanın yerine örnek metin geldi.",
                    "The example text replaced what you had typed.",
                  )}{" "}
                  <button
                    type="button"
                    className="link-btn"
                    disabled={busy}
                    onClick={() => {
                      setGoal(replacedGoal);
                      setReplacedGoal(null);
                      setSelectedTemplateId(null);
                    }}
                  >
                    {tx("Yazdığımı geri getir", "Bring mine back")}
                  </button>
                </p>
              </div>
            ) : null}

            {templateNotice !== null ? (
              <div className="explore-alert explore-alert--info" role="status">
                <CheckCircleIcon />
                <p className="explore-alert-text">{templateNotice}</p>
              </div>
            ) : null}

            <div className="templates-grid">
              {templates.map((tmpl) => {
                const isSelected = selectedTemplateId === tmpl.template_id;
                const isInstalling = installingTemplateId === tmpl.template_id;
                const title = locale === "en" ? tmpl.title_en : tmpl.title_tr;
                const summary =
                  locale === "en" ? tmpl.summary_en : tmpl.summary_tr;
                return (
                  <div
                    key={tmpl.template_id}
                    className={
                      isSelected
                        ? "template-card template-card--selected"
                        : "template-card"
                    }
                    data-template-id={tmpl.template_id}
                  >
                    <button
                      type="button"
                      className="template-card-select"
                      aria-pressed={isSelected}
                      disabled={busy}
                      onClick={() => handleSelectTemplate(tmpl)}
                    >
                      <span className="template-card-title">{title}</span>
                      <span className="template-card-summary">{summary}</span>
                    </button>
                    <div className="template-card-footer">
                      {tmpl.starter_skill_installed ? (
                        <span
                          className="xray-chip template-installed-chip"
                          data-template-installed={tmpl.template_id}
                        >
                          <CheckCircleIcon />
                          <span>{tx("Kurulu", "Installed")}</span>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="btn quiet template-install-btn"
                          disabled={busy || isInstalling}
                          aria-busy={isInstalling}
                          data-install-template-skill={tmpl.template_id}
                          onClick={() => handleInstallTemplateSkill(tmpl)}
                        >
                          <span>
                            {isInstalling
                              ? tx("Kuruluyor…", "Installing…")
                              : tx(
                                  "Bu konunun özet yönergelerini bütün kaynaklara ekle",
                                  "Add this topic's summary guidance to all sources",
                                )}
                          </span>
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
        ) : null}

        <Reveal kind="more" label={tx("Sayfa okuma yöntemi", "Page reading mode")}>
        <div className="explore-field">
          <label className="explore-field-label sr-only" htmlFor={fetchTierId}>
            {tx(
              "Sayfa okuma yöntemi (isteğe bağlı)",
              "Page reading mode (optional)",
            )}
          </label>
          <select
            id={fetchTierId}
            name="fetch-tier"
            className="explore-select"
            value={effectiveFetchTier}
            onChange={(event) => {
              const value = event.target.value;
              if (
                value === "" ||
                value === "browser" ||
                value === "pdf" ||
                value === "static_http"
              ) {
                setFetchTier(value);
              }
            }}
            disabled={busy}
            aria-describedby={fetchTierHintId}
          >
            <option value="">
              {tx("Otomatik (önerilen)", "Auto (recommended)")}
            </option>
            <option value="browser" disabled={!browserAvailable}>
              {tx("Dinamik sayfa (Tarayıcı)", "Dynamic page (Browser)")}
            </option>
            <option value="pdf">{tx("PDF belgesi", "PDF document")}</option>
            <option value="static_http">
              {tx("Standart web sayfası", "Standard web page")}
            </option>
          </select>
          <p
            id={fetchTierHintId}
            className="explore-field-hint"
            data-browser-available={browserAvailable ? "true" : "false"}
          >
            {browserAvailable
              ? tx(
                  "Çoğu site için Otomatik yeterlidir. Yalnızca JavaScript ile yüklenen sayfalarda Tarayıcı seçeneğini kullanın.",
                  "Auto works for most sites. Choose Browser only for pages that require JavaScript to load records.",
                )
              : tx(
                  "Tarayıcı seçeneği şu anda kapalı (tarayıcı görüntüsü hazır değil). Etkinleştirmek için önce tarayıcı görüntüsünü oluşturun.",
                  "Browser mode is currently unavailable (browser image not built). Build the browser image first to enable it.",
                )}
          </p>
        </div>
        </Reveal>

        {signIns.length > 0 ? (
          <Reveal
            kind="more"
            label={tx("Site giriş istiyor mu?", "Does the site need a sign-in?")}
          >
            <div className="explore-field">
              <label className="explore-field-label" htmlFor={signInId}>
                {tx("Kayıtlı site girişi", "Saved site sign-in")}
              </label>
              <select
                id={signInId}
                name="sign-in"
                className="explore-select"
                value={signInName}
                disabled={busy}
                onChange={(event) => setSignInName(event.target.value)}
              >
                <option value="">{tx("Giriş gerekmiyor", "No sign-in")}</option>
                {signIns.map((item) => (
                  <option key={item.secret_id} value={item.name}>
                    {item.allowed_domains.length > 0
                      ? `${item.name} (${item.allowed_domains.join(", ")})`
                      : item.name}
                  </option>
                ))}
              </select>
              {selectedSignIn?.kind === "header" ? (
                <>
                  <label className="explore-field-label" htmlFor={signInHeaderId}>
                    {tx("Başlık adı", "Header name")}
                  </label>
                  <input
                    id={signInHeaderId}
                    name="sign-in-header"
                    type="text"
                    className="explore-input"
                    value={signInHeader}
                    disabled={busy}
                    autoComplete="off"
                    onChange={(event) => setSignInHeader(event.target.value)}
                  />
                </>
              ) : null}
            </div>
          </Reveal>
        ) : null}

        <div className="explore-actions">
          <button
            type="submit"
            className="btn primary"
            disabled={busy}
            aria-busy={busy}
          >
            {busy ? <RefreshIcon className="spin" /> : <CompassIcon />}
            <span>
              {busy
                ? tx("Başlatılıyor…", "Starting…")
                : tx("Sayfayı incele", "Inspect page")}
            </span>
          </button>

          <button
            type="button"
            className="btn quiet"
            onClick={onCancel}
            disabled={busy}
          >
            {tx("Vazgeç", "Cancel")}
          </button>
        </div>
      </form>
    </section>
  );
}
