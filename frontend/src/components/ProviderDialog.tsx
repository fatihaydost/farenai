import { useId, useRef, useState, type FormEvent } from "react";

import {
  checkProvider,
  saveProvider,
  type ProviderCheckResponse,
  type ProviderDTO,
  type ProviderPreset,
  type ProviderSaveResponse,
  type ProvidersListResponse,
} from "../api/providersClient";
import { ApiError } from "../api/sourcesClient";
import { useDialogFocus } from "../hooks/useDialogFocus";
import { useLocale, type Locale } from "../i18n";
import { formatCount } from "../lib/format";
import { AlertTriangleIcon, CheckCircleIcon, RefreshIcon, XIcon } from "./Icons";
import { Reveal } from "./Reveal";

interface Preset {
  readonly preset: ProviderPreset;
  readonly name: string;
  readonly mark: string;
  readonly hint: readonly [tr: string, en: string];
}

export const PROVIDER_PRESETS: readonly Preset[] = [
  { preset: "openrouter", name: "OpenRouter", mark: "O", hint: ["Tek anahtarla yüzlerce model, ücretsizleri de var", "Hundreds of models with one key, some free"] },
  { preset: "anthropic", name: "Anthropic", mark: "A", hint: ["Claude modelleri", "Claude models"] },
  { preset: "openai", name: "OpenAI", mark: "AI", hint: ["GPT modelleri", "GPT models"] },
  { preset: "local", name: "Ollama", mark: "L", hint: ["Bu bilgisayarda çalışır, anahtar istemez", "Runs on this computer, needs no key"] },
  { preset: "custom", name: "", mark: "+", hint: ["OpenAI uyumlu herhangi bir adres", "Any OpenAI-compatible address"] },
];

export function getProviderMark(preset: ProviderPreset): string {
  return PROVIDER_PRESETS.find((item) => item.preset === preset)?.mark ?? "+";
}

export function describeCheck(result: ProviderCheckResponse, locale: Locale): string {
  const en = locale === "en";
  if (result.ok) {
    const count = formatCount(result.model_count, locale);
    const free = formatCount(result.free_count, locale);
    if (result.free_count > 0 && result.free_count < result.model_count) {
      return en ? `${count} models found, ${free} of them free.` : `${count} model bulundu, ${free} tanesi ücretsiz.`;
    }
    return en ? `${count} models found.` : `${count} model bulundu.`;
  }
  switch (result.reason) {
    case "key":
      return en ? "The key was refused. Check that you copied all of it." : "Anahtar kabul edilmedi. Tamamını kopyaladığınızdan emin olun.";
    case "address":
      return en ? "Nothing answers at this address. Is the server running?" : "Bu adreste yanıt veren yok. Sunucu açık mı?";
    case "timeout":
      return en ? "No answer in time. Try again." : "Zamanında yanıt gelmedi. Yeniden deneyin.";
    default:
      return en ? "There is an answer, but no model list. Check the address." : "Yanıt geldi ama model listesi yok. Adresi kontrol edin.";
  }
}

export interface ProviderDialogProps {
  /** The provider to change, or `null` to add one. */
  readonly provider: ProviderDTO | null;
  readonly presets: ProvidersListResponse["presets"];
  readonly taken: readonly ProviderPreset[];
  readonly onClose: () => void;
  readonly onSaved: (response: ProviderSaveResponse) => void;
}

/** Pick a provider, paste the key; it is checked before it is saved. */
export function ProviderDialog({ provider, presets, taken, onClose, onSaved }: ProviderDialogProps) {
  const { locale, tx } = useLocale();
  const id = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  useDialogFocus(rootRef, onClose);
  const free = PROVIDER_PRESETS.filter(
    ({ preset }) => preset === "custom" || preset === "local" || !taken.includes(preset),
  );
  const [preset, setPreset] = useState<ProviderPreset>(provider?.preset ?? free[0]?.preset ?? "custom");
  const [key, setKey] = useState("");
  const [name, setName] = useState(provider?.name ?? "");
  const [address, setAddress] = useState(
    provider !== null && (provider.preset === "local" || provider.preset === "custom")
      ? provider.base_url
      : "",
  );
  const [result, setResult] = useState<ProviderCheckResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const info = PROVIDER_PRESETS.find((item) => item.preset === preset);
  const { default_base_url: usualAddress = null, key_url: keyUrl = null } =
    presets.find((item) => item.preset === preset) ?? {};
  const hasAddress = preset === "local" || preset === "custom";
  const needsKey = !hasAddress && provider?.key_source !== "stored" && provider?.key_source !== "file";
  const isReady = (!needsKey || key.trim() !== "") && (preset !== "custom" || address.trim() !== "");

  const body = {
    preset,
    name: name.trim() || null,
    base_url: hasAddress && address.trim() !== "" ? address.trim() : null,
    api_key: key.trim() || null,
  };

  const forget = (): void => {
    setResult(null);
    setError(null);
  };

  const fail = (reason: unknown): void => {
    const status = reason instanceof ApiError ? reason.status : 0;
    setError(
      status === 409
        ? tx("Bu adres zaten bağlı ya da kullanımda.", "This address is already connected or in use.")
        : status === 422
          ? tx(
              "Bu adres kullanılamaz. Uzak adresler https ile başlamalı.",
              "This address cannot be used. Remote addresses must start with https.",
            )
          : tx("Kaydedilemedi. Yeniden deneyin.", "Could not save. Try again."),
    );
  };

  /** One button does both; a failed check asks before saving anyway. */
  const submit = async (event: FormEvent): Promise<void> => {
    event.preventDefault();
    if (!isReady || busy) {
      return;
    }
    const isInsisting = result !== null && !result.ok && result.reason !== "key";
    setBusy(true);
    setError(null);
    try {
      if (!isInsisting) {
        const checked = await checkProvider({ ...body, provider_id: provider?.provider_id ?? null });
        setResult(checked);
        if (!checked.ok) {
          return;
        }
      }
      const saved = await saveProvider(provider?.provider_id ?? null, body);
      setKey("");
      onSaved(saved);
    } catch (reason) {
      fail(reason);
    } finally {
      setBusy(false);
    }
  };

  const canInsist = result !== null && !result.ok && result.reason !== "key";

  return (
    <div className="dialog-scrim dialog-scrim--inner" onPointerDown={(event) => event.target === event.currentTarget && onClose()}>
      <div ref={rootRef} className="dialog dialog--form" role="dialog" aria-modal="true" aria-labelledby={`${id}-title`}>
        <header className="dialog-head">
          <h2 id={`${id}-title`}>
            {provider === null ? tx("Sağlayıcı ekle", "Add a provider") : provider.name}
          </h2>
          <button type="button" className="icon-button" aria-label={tx("Kapat", "Close")} onClick={onClose}>
            <XIcon />
          </button>
        </header>
        <form className="provider-form" onSubmit={(event) => void submit(event)}>
          {provider === null ? (
            <fieldset className="provider-cards">
              <legend>{tx("Hangisini bağlıyorsunuz?", "Which one are you connecting?")}</legend>
              {free.map((item) => (
                <label key={item.preset} className="provider-card">
                  <input
                    type="radio"
                    name={`${id}-preset`}
                    checked={preset === item.preset}
                    onChange={() => {
                      setPreset(item.preset);
                      setAddress("");
                      setName("");
                      forget();
                    }}
                  />
                  <span className="provider-mark" aria-hidden="true">{item.mark}</span>
                  <span>
                    {item.name || tx("Başka bir adres", "Another address")}
                    <small>{item.hint[locale === "en" ? 1 : 0]}</small>
                  </span>
                </label>
              ))}
            </fieldset>
          ) : null}

          {hasAddress ? (
            <div className="field">
              <label htmlFor={`${id}-url`}>{tx("Adres", "Address")}</label>
              <input
                id={`${id}-url`}
                name="provider-url"
                type="url"
                aria-invalid={error !== null ? true : undefined}
                aria-describedby={error !== null ? `${id}-error` : undefined}
                value={address}
                placeholder={usualAddress ?? tx("Sonu genellikle /v1 olur", "Usually ends in /v1")}
                onChange={(event) => {
                  setAddress(event.target.value);
                  forget();
                }}
              />
              {preset === "local" ? (
                <p>{tx("LM Studio kullanıyorsanız kapı numarasını 1234 yapın.", "For LM Studio, change the port to 1234.")}</p>
              ) : null}
            </div>
          ) : null}

          {preset !== "local" ? (
            <div className="field">
              <label htmlFor={`${id}-key`}>
                {tx("API anahtarı", "API key")}
                {hasAddress ? <span> {tx("(varsa)", "(if it has one)")}</span> : null}
              </label>
              <input
                id={`${id}-key`}
                name="provider-api-key"
                data-autofocus={provider !== null ? "" : undefined}
                type="password"
                autoComplete="off"
                spellCheck={false}
                aria-invalid={!hasAddress && error !== null ? true : undefined}
                aria-describedby={!hasAddress && error !== null ? `${id}-error` : `${id}-key-hint`}
                value={key}
                placeholder={provider !== null && provider.key_source !== "none" ? tx("Boş bırakırsanız kayıtlı anahtar kalır", "Leave empty to keep the saved key") : ""}
                onChange={(event) => {
                  setKey(event.target.value);
                  forget();
                }}
              />
              <p id={`${id}-key-hint`}>
                {tx("Bu bilgisayarda şifreli saklanır ve bir daha gösterilmez.", "Stored encrypted on this computer and never shown again.")}{" "}
                {keyUrl !== null ? (
                  <a href={keyUrl} target="_blank" rel="noopener noreferrer">
                    {tx("Anahtarı nereden alırım?", "Where do I get a key?")}
                  </a>
                ) : null}
              </p>
            </div>
          ) : null}

          <Reveal kind="more" label={tx("Gelişmiş", "Advanced")}>
            <div className="field">
              <label htmlFor={`${id}-name`}>{tx("Listede görünecek ad", "Name in the list")}</label>
              <input id={`${id}-name`} name="provider-name" type="text" maxLength={80} value={name} placeholder={info?.name} onChange={(event) => setName(event.target.value)} />
            </div>
          </Reveal>

          {result !== null ? (
            <div className={result.ok ? "check-result is-ok" : "check-result is-bad"} role="status">
              {result.ok ? <CheckCircleIcon /> : <AlertTriangleIcon />}
              <div>
                <strong>{result.ok ? tx("Bağlantı çalışıyor", "The connection works") : tx("Bağlanamadı", "Could not connect")}</strong>
                <p>{describeCheck(result, locale)}</p>
              </div>
            </div>
          ) : null}
          {error !== null ? <p id={`${id}-error`} className="form-error" role="alert">{error}</p> : null}

          <footer className="dialog-foot">
            <button type="button" className="btn quiet" onClick={onClose}>{tx("Vazgeç", "Cancel")}</button>
            <button type="submit" className="btn primary" disabled={!isReady || busy} aria-busy={busy}>
              {busy ? <RefreshIcon className="spin" /> : null}
              <span>
                {busy
                  ? tx("Sınanıyor…", "Checking…")
                  : canInsist
                    ? tx("Yine de kaydet", "Save anyway")
                    : tx("Sına ve kaydet", "Check and save")}
              </span>
            </button>
          </footer>
        </form>
      </div>
    </div>
  );
}
