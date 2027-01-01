import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";

import {
  checkProvider,
  deleteProvider,
  fetchProviderModels,
  fetchProviders,
  resetRoleModels,
  setFreeOnly,
  type ProviderCheckResponse,
  type ProviderDTO,
  type ProvidersListResponse,
} from "../api/providersClient";
import {
  fetchModelConfigs,
  updateRoleModelConfig,
  type ModelTargetDTO,
  type RoleModelConfigDTO,
  type RoleName,
} from "../api/settingsClient";
import { ApiError } from "../api/sourcesClient";
import { useLocale, type Locale } from "../i18n";
import { AlertTriangleIcon, CheckCircleIcon, PlusIcon, RefreshIcon } from "./Icons";
import { ModelPicker, modelKey, optionKey, type ModelOption } from "./ModelPicker";
import { ProviderDialog, describeCheck, getProviderMark } from "./ProviderDialog";
import { SummarySetting } from "./SummarySetting";

const ROLES: ReadonlyArray<{
  readonly role: RoleName;
  readonly name: readonly [tr: string, en: string];
  readonly hint: readonly [tr: string, en: string];
}> = [
  { role: "explorer", name: ["Keşif", "Discovery"], hint: ["Yeni bir sayfayı inceler ve programını yazar.", "Reads a new page and writes its program."] },
  { role: "canary", name: ["Doğrulama", "Verification"], hint: ["Programın sonucunu sayfayla karşılaştırır.", "Compares the program's result with the page."] },
  { role: "repairer", name: ["Onarım", "Repair"], hint: ["Site yenilenince sayfayı yeniden okur.", "Reads the page again after a redesign."] },
  { role: "analyst", name: ["Özetleme", "Summaries"], hint: ["Bulunan değişiklikleri kısaca anlatır.", "Explains the changes in a sentence or two."] },
];

/** Models offer several names; this one comes from the slug when no list knows better. */
function shortName(model: string): string {
  return (model.split("/").at(-1) ?? model).replace(/:free$/, "");
}

function keyOf(target: ModelTargetDTO): string {
  return modelKey(target.provider === "openrouter", target.base_url ?? null, target.model);
}

function toTarget(option: ModelOption, name: string, priority: number): ModelTargetDTO {
  const { provider, model } = option;
  return {
    target_name: name,
    priority,
    provider: provider.preset === "openrouter" ? "openrouter" : "openai_compat",
    model: model.model,
    base_url: provider.preset === "openrouter" ? null : provider.base_url,
    extra_body: model.extra_body ?? {},
    supports_structured_output: true,
    response_format_mode: model.response_format_mode ?? "json_object",
    timeout_s: model.timeout_s ?? 60,
    max_tokens: model.max_tokens ?? 8192,
    enabled: true,
  };
}

function describeError(reason: unknown, locale: Locale): string {
  const en = locale === "en";
  if (reason instanceof ApiError && reason.status === 409) {
    const roles = ROLES.filter(({ role }) => reason.detail.includes(role)).map(({ name }) => name[en ? 1 : 0]);
    if (roles.length > 0) {
      return en
        ? `Still in use for: ${roles.join(", ")}. Pick another model there first.`
        : `Şu işlerde kullanılıyor: ${roles.join(", ")}. Önce orada başka bir model seçin.`;
    }
  }
  return en ? "Could not be saved. Try again." : "Kaydedilemedi. Yeniden deneyin.";
}

/** Settings, AI: which providers are connected and which model does which job. */
export function AiModelsTab() {
  const { locale, tx } = useLocale();
  const id = useId();
  const [state, setState] = useState<ProvidersListResponse | null>(null);
  const [roles, setRoles] = useState<readonly RoleModelConfigDTO[]>([]);
  const [options, setOptions] = useState<Readonly<Record<string, readonly ModelOption[]>>>({});
  const [unlisted, setUnlisted] = useState<readonly string[]>([]);
  const [checks, setChecks] = useState<Readonly<Record<string, ProviderCheckResponse | "busy">>>({});
  const [dialog, setDialog] = useState<ProviderDTO | "new" | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ readonly text: string; readonly isError: boolean } | null>(null);
  const aliveRef = useRef(true);

  const loadModels = useCallback((providers: readonly ProviderDTO[]): void => {
    for (const provider of providers) {
      fetchProviderModels(provider.provider_id)
        .then(({ models }) => {
          if (aliveRef.current) {
            setOptions((all) => ({
              ...all,
              [provider.provider_id]: models.map((model) => ({ provider, model })),
            }));
            setUnlisted((all) => all.filter((item) => item !== provider.provider_id));
          }
        })
        .catch(() => {
          if (aliveRef.current) {
            setUnlisted((all) => [...new Set([...all, provider.provider_id])]);
          }
        });
    }
  }, []);

  const load = useCallback((): void => {
    Promise.all([fetchProviders(), fetchModelConfigs()])
      .then(([providers, configs]) => {
        if (aliveRef.current) {
          setState(providers);
          setRoles(configs.roles);
          loadModels(providers.items);
        }
      })
      .catch(() => {
        if (aliveRef.current) {
          setNote({ text: tx("Ayarlar okunamadı.", "The settings could not be read."), isError: true });
        }
      });
  }, [loadModels, tx]);

  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    aliveRef.current = true;
    loadRef.current();
    return () => {
      aliveRef.current = false;
    };
  }, []);

  const providers = state?.items ?? [];
  const freeOnly = state?.free_only ?? true;
  const allOptions = useMemo(
    () => {
      const known = providers.flatMap((provider) => options[provider.provider_id] ?? []);
      return [...known.filter((o) => o.model.is_free), ...known.filter((o) => !o.model.is_free)];
    },
    [providers, options],
  );
  const isLoadingModels = state === null || providers.some(
    ({ provider_id }) => options[provider_id] === undefined && !unlisted.includes(provider_id),
  );

  const nameOf = (target: ModelTargetDTO): string =>
    allOptions.find((o) => optionKey(o) === keyOf(target))?.model.name ??
    shortName(target.model);

  const run = async (work: () => Promise<string>): Promise<void> => {
    setBusy(true);
    setNote(null);
    try {
      const text = await work();
      if (aliveRef.current) {
        setNote({ text, isError: false });
      }
    } catch (reason) {
      if (aliveRef.current) {
        setNote({ text: describeError(reason, locale), isError: true });
      }
    } finally {
      if (aliveRef.current) {
        setBusy(false);
      }
    }
  };

  const store = (next: RoleModelConfigDTO): void =>
    setRoles((all) => all.map((item) => (item.role === next.role ? next : item)));

  const saveChain = async (
    role: RoleName,
    chain: readonly ModelTargetDTO[],
  ): Promise<boolean> => {
    const seen = new Set<string>();
    const targets = chain
      .filter((target) => !seen.has(keyOf(target)) && seen.add(keyOf(target)))
      .map((target, index) => ({
        ...target,
        target_name: index === 0 ? "main" : `backup-${index}`,
        priority: index + 1,
      }));
    const saved = await updateRoleModelConfig(role, { targets });
    store({ role: saved.role, source: saved.source, targets: saved.targets });
    return saved.reloaded;
  };

  const savedText = (isLive: boolean): string =>
    isLive
      ? tx("Kaydedildi, hemen geçerli.", "Saved and already in use.")
      : tx("Kaydedildi. Geçerli olması için FarenAI'ı yeniden başlatın.", "Saved. Restart FarenAI to use it.");

  const pickRole = (config: RoleModelConfigDTO, option: ModelOption | null): void =>
    void run(async () => {
      if (option === null) {
        store(await resetRoleModels(config.role));
        return savedText(true);
      }
      const backups = config.source === "default" ? config.targets : config.targets.slice(1);
      return savedText(await saveChain(config.role, [toTarget(option, "main", 1), ...backups.slice(0, 1)]));
    });

  const pickBackup = (option: ModelOption | null): void =>
    void run(async () => {
      let isLive = true;
      for (const config of roles) {
        const main = config.targets[0];
        if (main !== undefined) {
          const chain = option === null ? [main] : [main, toTarget(option, "backup-1", 2)];
          isLive = (await saveChain(config.role, chain)) && isLive;
        }
      }
      return savedText(isLive);
    });

  const backups = roles.map((config) => config.targets.slice(1, 2)[0]);
  const isBackupAutomatic = roles.length > 0 && roles.every((config) => config.source === "default");
  const chosenBackups = [...new Set(backups.map((t) => (t === undefined ? "" : keyOf(t))))];
  // A role whose own model is the backup has none; that is no disagreement.
  const spoken = chosenBackups.filter((key) => key !== "");
  const backupTarget = spoken.length === 1 ? backups.find((t) => t !== undefined) : undefined;
  const backupValue = isBackupAutomatic
    ? tx("Otomatik", "Automatic")
    : spoken.length === 0
      ? tx("Yok", "None")
      : backupTarget !== undefined
        ? nameOf(backupTarget)
        : tx("İşe göre değişiyor", "Differs by job");

  const explorerModel = roles.find((r) => r.role === "explorer")?.targets[0]?.model;

  const check = (provider: ProviderDTO): void => {
    if (checks[provider.provider_id] === "busy") {
      return;
    }
    setChecks((all) => ({ ...all, [provider.provider_id]: "busy" }));
    checkProvider({
      preset: provider.preset,
      base_url: provider.base_url,
      provider_id: provider.provider_id,
      name: null,
      api_key: null,
    })
      .catch((): ProviderCheckResponse => ({ ok: false, model_count: 0, free_count: 0, reason: "answer", detail: null, latency_ms: null }))
      .then((result) => {
        if (aliveRef.current) {
          setChecks((all) => ({ ...all, [provider.provider_id]: result }));
        }
      });
  };

  const remove = (provider: ProviderDTO): void => {
    setConfirming(null);
    void run(async () => {
      setState(await deleteProvider(provider.provider_id));
      return tx("Sağlayıcı kaldırıldı.", "Provider removed.");
    });
  };

  const describeProvider = (provider: ProviderDTO): string => {
    const key =
      provider.key_source === "stored"
        ? tx("Anahtar kayıtlı", "Key saved")
        : provider.key_source === "file"
          ? tx("Anahtar ayar dosyasından okunuyor", "Key read from the settings file")
          : provider.preset === "local"
            ? tx("Anahtar gerekmez", "No key needed")
            : tx("Anahtar yok", "No key");
    const count = options[provider.provider_id]?.length;
    return count === undefined ? key : `${key} · ${count} ${tx("model", count === 1 ? "model" : "models")}`;
  };

  return (
    <div className="ai-tab" data-settings-panel="models">
      <section aria-labelledby={`${id}-providers`}>
        <div className="set-head">
          <h3 id={`${id}-providers`}>{tx("Sağlayıcılar", "Providers")}</h3>
          <button type="button" className="btn quiet" data-action="add-provider" disabled={busy} onClick={() => setDialog("new")}>
            <PlusIcon />
            <span>{tx("Sağlayıcı ekle", "Add provider")}</span>
          </button>
        </div>
        {state !== null && providers.length === 0 ? (
          <p className="set-empty">
            {tx(
              "Henüz sağlayıcı yok. FarenAI yeni sayfaları okuyabilmek için bir modele ihtiyaç duyar; OpenRouter'ın ücretsiz modelleriyle başlayabilirsiniz.",
              "No provider yet. FarenAI needs a model to read new pages; OpenRouter's free models are a good start.",
            )}
          </p>
        ) : null}
        {providers.map((provider) => {
          const result = checks[provider.provider_id];
          const isConfirming = confirming === provider.provider_id;
          return (
            <div key={provider.provider_id} className="set-row" data-provider={provider.provider_id}>
              <span className="provider-mark" aria-hidden="true">{getProviderMark(provider.preset)}</span>
              <div className="set-text">
                <span className="set-name">{provider.name}</span>
                <p>{describeProvider(provider)}</p>
                {result !== undefined && result !== "busy" ? (
                  <p className={result.ok ? "check-line is-ok" : "check-line is-bad"} role="status">
                    {result.ok ? <CheckCircleIcon /> : <AlertTriangleIcon />}
                    <span>
                      {result.ok ? tx("Çalışıyor.", "Works.") : null} {describeCheck(result, locale)}
                    </span>
                  </p>
                ) : null}
              </div>
              <div className="set-actions">
                {isConfirming ? (
                  <>
                    <button type="button" className="btn quiet radar-btn-danger" disabled={busy} onClick={() => remove(provider)}>
                      {tx("Kaldır", "Remove")}
                    </button>
                    <button type="button" className="btn quiet" disabled={busy} onClick={() => setConfirming(null)}>
                      {tx("Vazgeç", "Cancel")}
                    </button>
                  </>
                ) : (
                  <>
                    <button type="button" className="btn quiet" disabled={result === "busy"} aria-label={`${provider.name}: ${tx("bağlantıyı sına", "check connection")}`} onClick={() => check(provider)}>
                      {result === "busy" ? <RefreshIcon className="spin" /> : null}
                      <span>{tx("Sına", "Check")}</span>
                    </button>
                    <button type="button" className="btn quiet" aria-label={`${provider.name}: ${tx("düzenle", "edit")}`} onClick={() => setDialog(provider)}>
                      {provider.key_source === "file" ? tx("Anahtar gir", "Enter key") : tx("Düzenle", "Edit")}
                    </button>
                    {provider.key_source !== "file" ? (
                      <button type="button" className="btn quiet" aria-label={`${provider.name}: ${tx("kaldır", "remove")}`} onClick={() => setConfirming(provider.provider_id)}>
                        {tx("Kaldır", "Remove")}
                      </button>
                    ) : null}
                  </>
                )}
              </div>
            </div>
          );
        })}
        <div className="set-row">
          <div className="set-text">
            <span id={`${id}-free`} className="set-name">{tx("Yalnız ücretsiz modeller", "Free models only")}</span>
            <p id={`${id}-free-hint`}>{tx("Açıkken para harcayabilecek bir model seçilemez.", "While on, no model that costs money can be picked.")}</p>
          </div>
          <button
            type="button"
            role="switch"
            className="switch-toggle"
            aria-checked={freeOnly}
            aria-labelledby={`${id}-free`}
            aria-describedby={`${id}-free-hint`}
            disabled={state === null || busy}
            onClick={() =>
              void run(async () => {
                const next = await setFreeOnly(!freeOnly);
                setState(next);
                return next.free_only
                  ? tx("Yalnız ücretsiz modeller kullanılacak.", "Only free models will be used.")
                  : tx("Ücretli modeller seçilebilir. Harcamayı sağlayıcınız hesabınıza yazar.", "Paid models can be picked. Your provider bills your account.");
              })
            }
          />
        </div>
      </section>

      <section aria-labelledby={`${id}-roles`}>
        <div className="set-head">
          <h3 id={`${id}-roles`}>{tx("Hangi işi hangi model yapsın?", "Which model does which job?")}</h3>
        </div>
        {roles.map((config) => {
          const info = ROLES.find((item) => item.role === config.role);
          const main = config.targets[0];
          if (info === undefined || main === undefined) {
            return null;
          }
          const isAutomatic = config.source === "default";
          const isSameAsExplorer = config.role === "canary" && main.model === explorerModel;
          return (
            <div key={config.role} className="set-row" data-role={config.role}>
              <div className="set-text">
                <span id={`${id}-${config.role}`} className="set-name">{info.name[locale === "en" ? 1 : 0]}</span>
                <p>{info.hint[locale === "en" ? 1 : 0]}</p>
                {isSameAsExplorer ? (
                  <p className="check-line is-bad">
                    <AlertTriangleIcon />
                    <span>{tx("Keşifle aynı model. Farklı bir model hataları daha iyi yakalar.", "Same model as discovery. A different one catches mistakes better.")}</span>
                  </p>
                ) : null}
              </div>
              <ModelPicker
                labelId={`${id}-${config.role}`}
                value={isAutomatic ? `${tx("Otomatik", "Automatic")} · ${nameOf(main)}` : nameOf(main)}
                selectedKey={isAutomatic ? null : keyOf(main)}
                options={allOptions}
                special={{
                  label: tx("Otomatik", "Automatic"),
                  hint: tx("FarenAI'ın denediği ücretsiz bir model", "A free model FarenAI was tested with"),
                  isActive: isAutomatic,
                }}
                freeOnly={freeOnly}
                isLoading={isLoadingModels}
                disabled={busy}
                onPick={(option) => pickRole(config, option)}
              />
            </div>
          );
        })}
        {roles.length > 0 ? (
          <div className="set-row" data-role="backup">
            <div className="set-text">
              <span id={`${id}-backup`} className="set-name">{tx("Yedek model", "Backup model")}</span>
              <p>{tx("Seçilen model yanıt vermezse dört işte de bu denenir.", "Tried for all four jobs when the chosen model does not answer.")}</p>
            </div>
            <ModelPicker
              labelId={`${id}-backup`}
              value={backupValue}
              selectedKey={isBackupAutomatic || backupTarget === undefined ? null : keyOf(backupTarget)}
              options={allOptions}
              special={{
                label: tx("Yok", "None"),
                hint: tx("Model yanıt vermezse iş ertelenir", "The job waits when the model does not answer"),
                isActive: !isBackupAutomatic && spoken.length === 0,
              }}
              freeOnly={freeOnly}
              isLoading={isLoadingModels}
              disabled={busy}
              onPick={pickBackup}
            />
          </div>
        ) : null}
        {unlisted.length > 0 ? (
          <p className="set-empty">
            {tx("Bir sağlayıcının model listesi alınamadı. Bağlantıyı sınayın.", "One provider's model list could not be read. Check the connection.")}
          </p>
        ) : null}
      </section>

      <SummarySetting />

      <p className={note?.isError === true ? "set-note is-bad" : "set-note"} role={note?.isError === true ? "alert" : "status"}>
        {note?.text}
      </p>

      {dialog !== null ? (
        <ProviderDialog
          provider={dialog === "new" ? null : dialog}
          presets={state?.presets ?? []}
          taken={providers.map((provider) => provider.preset)}
          onClose={() => setDialog(null)}
          onSaved={(saved) => {
            setDialog(null);
            setChecks({});
            load();
            setNote({
              text: saved.restart_required
                ? tx("Kaydedildi. Geçerli olması için FarenAI'ı yeniden başlatın.", "Saved. Restart FarenAI to use it.")
                : tx(`${saved.provider.name} bağlandı.`, `${saved.provider.name} is connected.`),
              isError: false,
            });
          }}
        />
      ) : null}
    </div>
  );
}
