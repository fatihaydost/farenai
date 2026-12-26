import { useEffect, useId, useState } from "react";

import { fetchPreferences, updatePreferences } from "../api/settingsClient";
import { useLocale } from "../i18n";

/** Whether a model writes the change summaries. Finding the changes never needs one. */
export function SummarySetting() {
  const { tx } = useLocale();
  const headingId = useId();
  const hintId = useId();
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    fetchPreferences(controller.signal)
      .then((prefs) => {
        if (!controller.signal.aborted) {
          setEnabled(prefs.summarize_changes);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setFailed(true);
        }
      });
    return () => controller.abort();
  }, []);

  const choose = (next: boolean): void => {
    if (next === enabled || busy) {
      return;
    }
    setBusy(true);
    setFailed(false);
    updatePreferences({ summarize_changes: next })
      .then((prefs) => setEnabled(prefs.summarize_changes))
      .catch(() => setFailed(true))
      .finally(() => setBusy(false));
  };

  return (
    <section className="setting-row" aria-labelledby={headingId} data-summary-setting="true">
      <div className="setting-text">
        <h3 id={headingId} className="setting-name">
          {tx("Değişiklikleri yapay zekâyla özetle", "Summarize changes with AI")}
        </h3>
        <p id={hintId} className="setting-hint">
          {tx(
            "Kapalıyken yenilikler yine bulunur ve bildirilir; yalnız açıklama cümlesi, önem puanı ve dış araç önerisi yazılmaz.",
            "When off, changes are still found and reported; only the explanation, the importance score and external tool suggestions are left out.",
          )}
        </p>
        {failed ? (
          <p className="setting-hint" role="alert">
            {tx("Ayar okunamadı ya da kaydedilemedi.", "The setting could not be read or saved.")}
          </p>
        ) : null}
      </div>
      <div className="seg" role="group" aria-labelledby={headingId} aria-describedby={hintId}>
        {[true, false].map((value) => (
          <button
            key={String(value)}
            type="button"
            className={enabled === value ? "seg-btn is-active" : "seg-btn"}
            aria-pressed={enabled === value}
            disabled={enabled === null || busy}
            onClick={() => choose(value)}
          >
            {value ? tx("Açık", "On") : tx("Kapalı", "Off")}
          </button>
        ))}
      </div>
    </section>
  );
}
