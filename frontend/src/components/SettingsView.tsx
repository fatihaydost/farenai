import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
} from "react";

import type { components } from "../api/generated";
import {
  createSecret,
  deleteSecret,
  fetchSecrets,
  fetchWorkspaceUsage,
  updateSecret,
  type SecretKind,
  type SecretMetadataDTO,
  type WorkspaceUsageResponse,
} from "../api/settingsClient";
import { ApiError } from "../api/sourcesClient";
import { useBackToClose } from "../hooks/useBackToClose";
import { useIsPhone } from "../hooks/useIsPhone";
import { useDialogFocus } from "../hooks/useDialogFocus";
import { useLocale, type Locale } from "../i18n";
import { foldForSearch, formatCount, formatTimestampTr } from "../lib/format";
import { formatSettingsErrorMessage } from "../lib/recordView";
import { AiModelsTab } from "./AiModelsTab";
import {
  ArrowLeftIcon,
  ChevronRightIcon,
  AlertOctagonIcon,
  BellIcon,
  CheckCircleIcon,
  FileTextIcon,
  GaugeIcon,
  KeyIcon,
  PlugIcon,
  PlusIcon,
  SlidersIcon,
  SparklesIcon,
  SearchIcon,
  XIcon,
} from "./Icons";
import { LanguageSetting } from "./LanguageSetting";
import { McpServersTab } from "./McpServersTab";
import { PreferencesTab } from "./PreferencesTab";
import { Reveal } from "./Reveal";
import { SignOutSetting } from "./SignOutSetting";
import { SkillsTab } from "./SkillsTab";
import { NotificationSetting } from "./NotificationSetting";
import { ThemeSetting } from "./ThemeSetting";

type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

type SettingsTab =
  | "general"
  | "preferences"
  | "usage"
  | "models"
  | "secrets"
  | "mcp"
  | "skills";

/** Everyday settings first; the second block is about how FarenAI thinks and what it may reach. */
const SETTINGS_TAB_ORDER: readonly SettingsTab[] = [
  "general",
  "preferences",
  "usage",
  "models",
  "mcp",
  "skills",
  "secrets",
];

export interface SettingsViewProps {
  readonly radars?: readonly RadarSummaryDTO[];
  readonly now?: Date;
  readonly onLocaleChange?: (next: Locale) => void;
  readonly onClose?: () => void;
}

function getSecretKindLabel(kind: SecretKind, locale: Locale): string {
  switch (kind) {
    case "cookie":
      return locale === "en" ? "Cookie" : "Çerez (Cookie)";
    case "mcp_token":
      return locale === "en" ? "MCP Token" : "MCP Belirteci";
    case "header":
      return locale === "en" ? "HTTP Header" : "HTTP Başlığı";
  }
}

function parseDomainsInput(raw: string): string[] {
  return raw
    .split(/[,\s]+/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

const ignore = (): void => {};

/** Settings lie over the page they were opened from. */
export function SettingsView({
  radars = [],
  now,
  onLocaleChange,
  onClose = ignore,
}: SettingsViewProps) {
  const { locale, tx } = useLocale();
  const localeRef = useRef<Locale>(locale);
  localeRef.current = locale;
  const headingId = useId();
  const secretNameId = useId();
  const secretKindId = useId();
  const secretDomainsId = useId();
  const secretValueId = useId();
  const secretErrorId = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  useDialogFocus(rootRef, onClose);
  const [search, setSearch] = useState("");
  const tabRefs = useRef<Partial<Record<SettingsTab, HTMLButtonElement | null>>>({});

  const [activeTab, setActiveTab] = useState<SettingsTab>("general");
  const isPhone = useIsPhone();
  /** On a phone the sections are a page of their own; choosing one opens it in their place. */
  const [isSectionOpen, setIsSectionOpen] = useState(false);
  const showsList = isPhone && !isSectionOpen;
  const leaveSection = (): void => setIsSectionOpen(false);
  useBackToClose(isPhone && isSectionOpen, leaveSection);

  // Secrets state
  const [secrets, setSecrets] = useState<readonly SecretMetadataDTO[]>([]);
  const [secretsLoading, setSecretsLoading] = useState(false);
  const [secretsError, setSecretsError] = useState<string | null>(null);
  const [secretInvalid, setSecretInvalid] = useState<{
    readonly name?: boolean;
    readonly domains?: boolean;
    readonly value?: boolean;
    readonly rotate?: boolean;
  } | null>(null);
  const [secretsNotice, setSecretsNotice] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [newKind, setNewKind] = useState<SecretKind>("header");
  const [newDomains, setNewDomains] = useState("");
  const [newValue, setNewValue] = useState("");
  const [creatingSecret, setCreatingSecret] = useState(false);

  // Rotate secret inline form
  const [rotatingName, setRotatingName] = useState<string | null>(null);
  const [rotateKind, setRotateKind] = useState<SecretKind>("header");
  const [rotateDomains, setRotateDomains] = useState("");
  const [rotateValue, setRotateValue] = useState("");
  const [savingRotate, setSavingRotate] = useState(false);

  // Delete secret two-step confirm
  const [confirmDeleteName, setConfirmDeleteName] = useState<string | null>(
    null,
  );
  const [deletingName, setDeletingName] = useState<string | null>(null);

  const [workspaceUsage, setWorkspaceUsage] =
    useState<WorkspaceUsageResponse | null>(null);
  const [usageLoading, setUsageLoading] = useState(true);
  const [usageError, setUsageError] = useState(false);

  const loadSecrets = useCallback((signal?: AbortSignal): void => {
    setSecretsLoading(true);
    setSecretsError(null);
    void fetchSecrets(signal)
      .then((res) => {
        if (!signal?.aborted) {
          setSecrets(res.items);
          setSecretsLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (signal?.aborted) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretsError(
          formatSettingsErrorMessage(status, msg, localeRef.current),
        );
        setSecretsLoading(false);
      });
  }, []);

  const loadUsage = useCallback((signal?: AbortSignal): void => {
    setUsageLoading(true);
    setUsageError(false);
    fetchWorkspaceUsage(signal)
      .then((usage) => {
        if (!signal?.aborted) {
          setWorkspaceUsage(usage);
          setUsageLoading(false);
        }
      })
      .catch(() => {
        if (!signal?.aborted) {
          setUsageError(true);
          setUsageLoading(false);
        }
      });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadSecrets(controller.signal);
    loadUsage(controller.signal);
    return () => controller.abort();
  }, [loadSecrets, loadUsage]);

  // Clear transient notices on live locale change (Public+i18n m2)
  useEffect(() => {
    setSecretsNotice(null);
  }, [locale]);

  const handleCreateSecret = (event: FormEvent): void => {
    event.preventDefault();
    if (creatingSecret) {
      return;
    }
    const trimmedName = newName.trim();
    const domains = parseDomainsInput(newDomains);
    const secretVal = newValue;
    // Always clear plaintext password input immediately on submit
    setNewValue("");
    if (
      trimmedName.length === 0 ||
      domains.length === 0 ||
      secretVal.length === 0
    ) {
      setSecretInvalid({
        name: trimmedName.length === 0,
        domains: domains.length === 0,
        value: secretVal.length === 0,
      });
      setSecretsError(
        tx(
          "Ad, en az bir alan adı ve gizli değer zorunludur.",
          "Name, at least one allowed domain, and a secret value are required.",
        ),
      );
      return;
    }
    setCreatingSecret(true);
    setSecretInvalid(null);
    setSecretsError(null);
    setSecretsNotice(null);
    void createSecret({
      name: trimmedName,
      kind: newKind,
      allowed_domains: domains,
      value: secretVal,
    })
      .then((created) => {
        setNewName("");
        setNewDomains("");
        setCreatingSecret(false);
        setSecretsNotice(
          tx(
            `"${created.name}" şifreli olarak kaydedildi.`,
            `Saved encrypted secret "${created.name}".`,
          ),
        );
        loadSecrets();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretInvalid({ name: true });
        setSecretsError(formatSettingsErrorMessage(status, msg, locale));
        setCreatingSecret(false);
      });
  };

  const handleStartRotate = (item: SecretMetadataDTO): void => {
    setRotatingName(item.name);
    setRotateKind(item.kind);
    setRotateDomains(item.allowed_domains.join(", "));
    setRotateValue("");
    setConfirmDeleteName(null);
    setSecretInvalid(null);
    setSecretsError(null);
    setSecretsNotice(null);
  };

  const handleSaveRotate = (name: string): void => {
    if (savingRotate) {
      return;
    }
    const domains = parseDomainsInput(rotateDomains);
    const nextVal = rotateValue;
    setRotateValue("");
    if (domains.length === 0 && nextVal.length === 0) {
      setSecretInvalid({ rotate: true });
      setSecretsError(
        tx(
          "Güncellemek için yeni bir değer veya alan adı girin.",
          "Provide a new value or allowed domains to update.",
        ),
      );
      return;
    }
    setSavingRotate(true);
    setSecretInvalid(null);
    setSecretsError(null);
    setSecretsNotice(null);
    void updateSecret(name, {
      kind: rotateKind,
      allowed_domains: domains.length > 0 ? domains : undefined,
      value: nextVal.length > 0 ? nextVal : undefined,
    })
      .then(() => {
        setRotatingName(null);
        setSavingRotate(false);
        setSecretsNotice(
          tx(
            `"${name}" güncellendi.`,
            `Updated secret "${name}".`,
          ),
        );
        loadSecrets();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretInvalid({ rotate: true });
        setSecretsError(formatSettingsErrorMessage(status, msg, locale));
        setSavingRotate(false);
      });
  };

  const handleDeleteSecret = (name: string): void => {
    if (deletingName !== null) {
      return;
    }
    setDeletingName(name);
    setSecretsError(null);
    setSecretsNotice(null);
    void deleteSecret(name)
      .then(() => {
        setConfirmDeleteName(null);
        setDeletingName(null);
        setSecretsNotice(
          tx(`"${name}" silindi.`, `Deleted secret "${name}".`),
        );
        loadSecrets();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretsError(formatSettingsErrorMessage(status, msg, locale));
        setDeletingName(null);
      });
  };

  const tabs: Readonly<
    Record<SettingsTab, { readonly label: string; readonly lead: string; readonly icon: ReactNode }>
  > = {
    general: {
      label: tx("Genel", "General"),
      lead: tx("Dil ve görünüm.", "Language and appearance."),
      icon: <SlidersIcon />,
    },
    preferences: {
      label: tx("Bildirimler", "Notifications"),
      lead: tx(
        "Nereden haber alacağınız ve neyin önemli olduğu.",
        "Where you hear about changes, and which ones matter.",
      ),
      icon: <BellIcon />,
    },
    usage: {
      label: tx("Kullanım", "Usage"),
      lead: tx(
        "Modellerin okuyup yazdığı metin, token olarak.",
        "Text the models read and wrote, in tokens.",
      ),
      icon: <GaugeIcon />,
    },
    models: {
      label: tx("Yapay zekâ", "AI models"),
      lead: tx(
        "Her günkü kontroller model kullanmaz.",
        "Everyday checks use no model.",
      ),
      icon: <SparklesIcon />,
    },
    secrets: {
      label: tx("Site girişleri", "Site sign-ins"),
      lead: tx(
        "Giriş isteyen sayfalar için. Bu bilgisayarda şifreli saklanır.",
        "For pages behind a sign-in. Encrypted on this computer.",
      ),
      icon: <KeyIcon />,
    },
    mcp: {
      label: tx("Araç bağlantıları", "Tool connections"),
      lead: tx(
        "Dış araçlar (MCP). Siz izin vermeden hiçbiri çalışmaz.",
        "Outside tools (MCP). None runs without your permission.",
      ),
      icon: <PlugIcon />,
    },
    skills: {
      label: tx("Yetenekler", "Skills"),
      lead: tx(
        "Özet yazarken uyulacak talimatlarınız.",
        "Your own instructions for the AI to follow when it writes summaries.",
      ),
      icon: <FileTextIcon />,
    },
  };

  const wantedSearch = foldForSearch(search);
  const isFound = (tab: SettingsTab): boolean =>
    wantedSearch === "" ||
    foldForSearch(`${tabs[tab].label} ${tabs[tab].lead}`).includes(wantedSearch);
  const visibleTabs = SETTINGS_TAB_ORDER.filter(isFound);
  const firstVisibleTab = visibleTabs[0] ?? null;

  useEffect(() => {
    if (firstVisibleTab !== null && !visibleTabs.includes(activeTab)) {
      setActiveTab(firstVisibleTab);
    }
  }, [activeTab, firstVisibleTab, wantedSearch]);

  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>): void => {
    if (visibleTabs.length === 0) {
      return;
    }
    const current = Math.max(0, visibleTabs.indexOf(activeTab));
    const count = visibleTabs.length;
    let nextIndex: number;
    // The list is vertical on a wide window and a wrapped row on a phone.
    switch (event.key) {
      case "ArrowDown":
      case "ArrowRight":
        nextIndex = (current + 1) % count;
        break;
      case "ArrowUp":
      case "ArrowLeft":
        nextIndex = (current - 1 + count) % count;
        break;
      case "Home":
        nextIndex = 0;
        break;
      case "End":
        nextIndex = count - 1;
        break;
      default:
        return;
    }
    event.preventDefault();
    const next = visibleTabs[nextIndex] ?? visibleTabs[0] ?? "general";
    setActiveTab(next);
    tabRefs.current[next]?.focus();
  };

  const renderPanelHead = (tab: SettingsTab): ReactNode => (
    <header className="settings-panel-head">
      <h2>{tabs[tab].label}</h2>
      <p>{tabs[tab].lead}</p>
    </header>
  );

  return (
    <div
      className="dialog-scrim"
      onPointerDown={(event) => event.target === event.currentTarget && onClose()}
    >
      <div
        ref={rootRef}
        className="dialog settings-view"
        data-phone-view={isPhone ? (showsList ? "list" : "section") : undefined}
        role="dialog"
        aria-modal="true"
        aria-labelledby={headingId}
        data-settings-view="true"
      >
      <header className="dialog-head">
        {isPhone ? (
          <button
            type="button"
            className="round-button"
            aria-label={showsList ? tx("Ayarları kapat", "Close settings") : tx("Geri", "Back")}
            onClick={showsList ? onClose : leaveSection}
          >
            <ArrowLeftIcon />
          </button>
        ) : null}
        <h1 id={headingId}>
          {isPhone && !showsList ? tabs[activeTab].label : tx("Ayarlar", "Settings")}
        </h1>
        {isPhone ? null : (
          <button
            type="button"
            className="icon-button"
            aria-label={tx("Ayarları kapat", "Close settings")}
            onClick={onClose}
          >
            <XIcon />
          </button>
        )}
      </header>
      <div className="settings-side" hidden={isPhone && !showsList}>
        <label className="settings-search">
          <SearchIcon />
          <input
            name="settings-search"
            type="search"
            autoComplete="off"
            aria-label={tx("Ayarlarda ara", "Search settings")}
            placeholder={tx("Ara", "Search")}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
        <div
          className="settings-nav"
          role="tablist"
          aria-orientation="vertical"
          aria-label={tx("Ayar bölümleri", "Settings sections")}
        >
          {SETTINGS_TAB_ORDER.map((tab) => (
            <button
              key={tab}
              ref={(node) => {
                tabRefs.current[tab] = node;
              }}
              id={`settings-tab-${tab}`}
              type="button"
              role="tab"
              className="settings-nav-item"
              aria-selected={activeTab === tab}
              aria-controls={`settings-panel-${tab}`}
              tabIndex={activeTab === tab ? 0 : -1}
              data-autofocus={activeTab === tab && !showsList ? "" : undefined}
              hidden={!isFound(tab)}
              onClick={() => {
                setActiveTab(tab);
                setIsSectionOpen(true);
              }}
              onKeyDown={handleTabKeyDown}
            >
              {tabs[tab].icon}
              <span>{tabs[tab].label}</span>
              {isPhone ? <ChevronRightIcon /> : null}
            </button>
          ))}
        </div>
        {visibleTabs.length === 0 ? (
          <p className="nav-empty" role="status">
            {tx("Eşleşen ayar yok.", "No matching setting.")}
          </p>
        ) : null}
      </div>

      <div className="settings-main" hidden={showsList}>
      <div
        id="settings-panel-general"
        role="tabpanel"
        aria-labelledby="settings-tab-general"
        tabIndex={activeTab === "general" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "general"}
      >
        {activeTab === "general" ? (
          <>
            {renderPanelHead("general")}
            <LanguageSetting onLocaleChange={onLocaleChange} />
            <ThemeSetting />
            <SignOutSetting />
          </>
        ) : null}
      </div>

      <div
        id="settings-panel-secrets"
        role="tabpanel"
        aria-labelledby="settings-tab-secrets"
        tabIndex={activeTab === "secrets" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "secrets"}
      >
        {activeTab === "secrets" ? (
          <div className="settings-stack" data-settings-panel="secrets">
            {renderPanelHead("secrets")}

            {secretsError !== null ? (
              <div
                id={secretErrorId}
                className="state-banner state-banner--danger"
                role="alert"
                data-settings-error="secrets"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{secretsError}</p>
                </div>
              </div>
            ) : null}

            {secretsNotice !== null ? (
              <div
                className="state-banner state-banner--ok"
                role="status"
                aria-live="polite"
                data-settings-notice="secrets"
              >
                <CheckCircleIcon />
                <div className="state-banner-body">
                  <p>{secretsNotice}</p>
                </div>
              </div>
            ) : null}

            <section
              className="xray-card"
              aria-label={tx("Kayıtlı site girişleri", "Saved site sign-ins")}
            >
              <header className="xray-card-head">
                <h2>{tx("Kayıtlı girişler", "Saved sign-ins")}</h2>
                <span className="xray-card-meta num">
                  {formatCount(secrets.length, locale)}
                </span>
              </header>

              {secretsLoading && secrets.length === 0 ? (
                <p className="xray-empty">
                  {tx("Yükleniyor…", "Loading…")}
                </p>
              ) : secrets.length === 0 ? (
                <p className="xray-empty">
                  {tx(
                    "Henüz kayıtlı giriş yok. Herkese açık sayfalar için gerekmez.",
                    "Nothing saved yet. Public pages do not need this.",
                  )}
                </p>
              ) : (
                <ul className="settings-secret-list" data-secrets-list="true">
                  {secrets.map((item) => {
                    const isRotating = rotatingName === item.name;
                    const isConfirmDelete = confirmDeleteName === item.name;
                    return (
                      <li
                        key={item.secret_id}
                        className="settings-secret-item"
                        data-secret-name={item.name}
                      >
                        <div className="xray-spec-item-top">
                          <div className="xray-spec-item-badges">
                            <strong>{item.name}</strong>
                            <span className="xray-chip">
                              {getSecretKindLabel(item.kind, locale)}
                            </span>
                            <span className="xray-chip num">
                              {tx(
                                `${formatCount(item.referenced_by_source_ids?.length ?? 0, locale)} kaynak`,
                                `${formatCount(item.referenced_by_source_ids?.length ?? 0, locale)} ${(item.referenced_by_source_ids?.length ?? 0) === 1 ? "source" : "sources"}`,
                              )}
                            </span>
                            {(item.referenced_by_mcp_server_ids?.length ?? 0) >
                            0 ? (
                              <span
                                className="xray-chip num"
                                data-secret-mcp-refs={item.name}
                              >
                                {tx(
                                  `${formatCount(item.referenced_by_mcp_server_ids?.length ?? 0, locale)} MCP`,
                                  `${formatCount(item.referenced_by_mcp_server_ids?.length ?? 0, locale)} MCP`,
                                )}
                              </span>
                            ) : null}
                          </div>
                          <time
                            className="xray-time num"
                            dateTime={item.updated_at}
                          >
                            {formatTimestampTr(item.updated_at, now, locale)}
                          </time>
                        </div>

                        <p className="xray-helper-text">
                          {tx("Alan adları:", "Allowed domains:")}{" "}
                          <code>{item.allowed_domains.join(", ")}</code>
                        </p>

                        <div className="xray-spec-actions">
                          <button
                            type="button"
                            className="btn quiet"
                            data-rotate-secret={item.name}
                            onClick={() => handleStartRotate(item)}
                          >
                            {tx("Değiştir", "Rotate")}
                          </button>

                          {!isConfirmDelete ? (
                            <button
                              type="button"
                              className="btn quiet"
                              data-delete-secret={item.name}
                              onClick={() => {
                                setConfirmDeleteName(item.name);
                                setRotatingName(null);
                              }}
                            >
                              {tx("Sil", "Delete")}
                            </button>
                          ) : null}
                        </div>

                        {isRotating ? (
                          <div
                            className="xray-inline-confirm"
                            data-rotate-form={item.name}
                          >
                            <div className="xray-field-grid">
                              <div className="xray-field">
                                <label htmlFor={`rotate-val-${item.secret_id}`}>
                                  {tx("Yeni değer (isteğe bağlı)", "New value (optional)")}
                                </label>
                                <input
                                  id={`rotate-val-${item.secret_id}`}
                                  name="rotate-secret-value"
                                  type="password"
                                  autoComplete="new-password"
                                  className="xray-input"
                                  aria-invalid={secretInvalid?.rotate ? true : undefined}
                                  aria-describedby={secretsError !== null && secretInvalid?.rotate ? secretErrorId : undefined}
                                  value={rotateValue}
                                  onChange={(e) => {
                                    setRotateValue(e.target.value);
                                    if (secretInvalid !== null) setSecretInvalid(null);
                                  }}
                                />
                              </div>
                              <div className="xray-field">
                                <label htmlFor={`rotate-dom-${item.secret_id}`}>
                                  {tx("İzin verilen alan adları", "Allowed domains")}
                                </label>
                                <input
                                  id={`rotate-dom-${item.secret_id}`}
                                  name="rotate-secret-domains"
                                  type="text"
                                  className="xray-input"
                                  aria-invalid={secretInvalid?.rotate ? true : undefined}
                                  aria-describedby={secretsError !== null && secretInvalid?.rotate ? secretErrorId : undefined}
                                  value={rotateDomains}
                                  onChange={(e) => {
                                    setRotateDomains(e.target.value);
                                    if (secretInvalid !== null) setSecretInvalid(null);
                                  }}
                                />
                              </div>
                            </div>
                            <div className="xray-inline-confirm-actions">
                              <button
                                type="button"
                                className="btn primary"
                                disabled={savingRotate}
                                onClick={() => handleSaveRotate(item.name)}
                              >
                                {tx("Güncelle", "Update")}
                              </button>
                              <button
                                type="button"
                                className="btn quiet"
                                disabled={savingRotate}
                                onClick={() => setRotatingName(null)}
                              >
                                {tx("Vazgeç", "Cancel")}
                              </button>
                            </div>
                          </div>
                        ) : null}

                        {isConfirmDelete ? (
                          <div
                            className="xray-inline-confirm"
                            data-delete-confirm={item.name}
                          >
                            <p>
                              {tx(
                                `"${item.name}" kalıcı olarak silinsin mi?`,
                                `Permanently delete "${item.name}"?`,
                              )}
                            </p>
                            <div className="xray-inline-confirm-actions">
                              <button
                                type="button"
                                className="btn primary"
                                disabled={deletingName === item.name}
                                data-confirm-delete-secret={item.name}
                                onClick={() => handleDeleteSecret(item.name)}
                              >
                                {tx("Silmeyi onayla", "Confirm delete")}
                              </button>
                              <button
                                type="button"
                                className="btn quiet"
                                disabled={deletingName === item.name}
                                onClick={() => setConfirmDeleteName(null)}
                              >
                                {tx("Vazgeç", "Cancel")}
                              </button>
                            </div>
                          </div>
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>

            <Reveal label={tx("Yeni giriş bilgisi ekle", "Add a sign-in")}>
            <form
              className="settings-form"
              onSubmit={handleCreateSecret}
              data-secret-create-form="true"
            >
              <div className="xray-field-grid">
                <div className="xray-field">
                  <label htmlFor={secretNameId}>
                    {tx("Ad", "Name")}
                  </label>
                  <input
                    id={secretNameId}
                    name="secret-name"
                    type="text"
                    className="xray-input"
                    placeholder="portal_token"
                    aria-invalid={secretInvalid?.name ? true : undefined}
                    aria-describedby={secretsError !== null && secretInvalid?.name ? secretErrorId : undefined}
                    value={newName}
                    onChange={(e) => {
                      setNewName(e.target.value);
                      if (secretInvalid !== null) setSecretInvalid(null);
                    }}
                    required
                  />
                </div>

                <div className="xray-field">
                  <label htmlFor={secretKindId}>{tx("Tür", "Kind")}</label>
                  <select
                    id={secretKindId}
                    name="secret-kind"
                    className="xray-select"
                    value={newKind}
                    onChange={(e) => setNewKind(e.target.value as SecretKind)}
                  >
                    <option value="header">
                      {getSecretKindLabel("header", locale)}
                    </option>
                    <option value="cookie">
                      {getSecretKindLabel("cookie", locale)}
                    </option>
                    <option value="mcp_token">
                      {getSecretKindLabel("mcp_token", locale)}
                    </option>
                  </select>
                </div>

                <div className="xray-field">
                  <label htmlFor={secretDomainsId}>
                    {tx(
                      "İzin verilen alan adları (virgülle)",
                      "Allowed domains (comma-separated)",
                    )}
                  </label>
                  <input
                    id={secretDomainsId}
                    name="secret-domains"
                    type="text"
                    className="xray-input"
                    placeholder="example.org, portal.example.org"
                    aria-invalid={secretInvalid?.domains ? true : undefined}
                    aria-describedby={secretsError !== null && secretInvalid?.domains ? secretErrorId : undefined}
                    value={newDomains}
                    onChange={(e) => {
                      setNewDomains(e.target.value);
                      if (secretInvalid !== null) setSecretInvalid(null);
                    }}
                    required
                  />
                </div>

                <div className="xray-field">
                  <label htmlFor={secretValueId}>
                    {tx("Değer", "Secret value")}
                  </label>
                  <input
                    id={secretValueId}
                    name="secret-value"
                    type="password"
                    autoComplete="new-password"
                    className="xray-input"
                    aria-invalid={secretInvalid?.value ? true : undefined}
                    aria-describedby={secretsError !== null && secretInvalid?.value ? secretErrorId : undefined}
                    value={newValue}
                    onChange={(e) => {
                      setNewValue(e.target.value);
                      if (secretInvalid !== null) setSecretInvalid(null);
                    }}
                    required
                  />
                </div>
              </div>

              <div className="xray-editor-actions">
                <button
                  type="submit"
                  className="btn primary"
                  disabled={creatingSecret}
                  aria-busy={creatingSecret}
                  data-action="create-secret"
                >
                  <PlusIcon />
                  <span>{tx("Kaydet", "Save")}</span>
                </button>
              </div>
            </form>
            </Reveal>
          </div>
        ) : null}
      </div>

      <div
        id="settings-panel-models"
        role="tabpanel"
        aria-labelledby="settings-tab-models"
        tabIndex={activeTab === "models" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "models"}
      >
        {activeTab === "models" ? (
          <>
            {renderPanelHead("models")}
            <AiModelsTab />
          </>
        ) : null}
      </div>

      <div
        id="settings-panel-usage"
        role="tabpanel"
        aria-labelledby="settings-tab-usage"
        tabIndex={activeTab === "usage" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "usage"}
      >
        {activeTab === "usage" ? (
          <>
            {renderPanelHead("usage")}
            {workspaceUsage !== null ? (
              <section
                className="xray-card"
                aria-label={tx("Çalışma alanı kullanımı", "Workspace usage")}
                data-workspace-usage="true"
              >
                <div className="xray-kpi-row">
                  <div className="xray-kpi">
                    <span className="xray-kpi-label">
                      {tx("Son 7 gün", "Last 7 days")}
                    </span>
                    <strong className="xray-kpi-value num">
                      {formatCount(workspaceUsage.total_tokens_7d, locale)}{" "}
                      {tx("token", "tokens")}
                    </strong>
                  </div>
                  <div className="xray-kpi">
                    <span className="xray-kpi-label">
                      {tx("Son 30 gün", "Last 30 days")}
                    </span>
                    <strong className="xray-kpi-value num">
                      {formatCount(workspaceUsage.total_tokens_30d, locale)}{" "}
                      {tx("token", "tokens")}
                    </strong>
                  </div>
                  <div className="xray-kpi">
                    <span className="xray-kpi-label">
                      {tx("Yapay zekâsız kontrol (30 gün)", "Checks without AI (30 days)")}
                    </span>
                    <strong className="xray-kpi-value num">
                      {(() => {
                        const pct = Number.isFinite(workspaceUsage.steady_state_zero_cost_ratio)
                          ? Math.round(workspaceUsage.steady_state_zero_cost_ratio * 100)
                          : 0;
                        return locale === "en" ? `${pct}%` : `%${pct}`;
                      })()}
                    </strong>
                  </div>
                </div>
              </section>
            ) : usageLoading ? (
              <p className="xray-empty">{tx("Yükleniyor…", "Loading…")}</p>
            ) : usageError ? (
              <div className="state-banner state-banner--danger" role="alert" data-settings-error="usage">
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{tx("Kullanım bilgileri okunamadı.", "Usage could not be read.")}</p>
                </div>
                <button type="button" className="btn quiet" onClick={() => loadUsage()}>
                  {tx("Yeniden dene", "Try again")}
                </button>
              </div>
            ) : (
              <p className="xray-empty">{tx("Henüz kullanım bilgisi yok.", "No usage yet.")}</p>
            )}
          </>
        ) : null}
      </div>

      <div
        id="settings-panel-mcp"
        role="tabpanel"
        aria-labelledby="settings-tab-mcp"
        tabIndex={activeTab === "mcp" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "mcp"}
      >
        {activeTab === "mcp" ? (
          <>
            {renderPanelHead("mcp")}
            <McpServersTab
              secrets={secrets}
              onSecretsMutated={loadSecrets}
              now={now}
            />
          </>
        ) : null}
      </div>

      <div
        id="settings-panel-skills"
        role="tabpanel"
        aria-labelledby="settings-tab-skills"
        tabIndex={activeTab === "skills" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "skills"}
      >
        {activeTab === "skills" ? (
          <>
            {renderPanelHead("skills")}
            <SkillsTab radars={radars} now={now} />
          </>
        ) : null}
      </div>

      <div
        id="settings-panel-preferences"
        role="tabpanel"
        aria-labelledby="settings-tab-preferences"
        tabIndex={activeTab === "preferences" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "preferences"}
      >
        {activeTab === "preferences" ? (
          <>
            {renderPanelHead("preferences")}
            <NotificationSetting />
            <PreferencesTab radars={radars} now={now} />
          </>
        ) : null}
      </div>
      </div>
      </div>
    </div>
  );
}
