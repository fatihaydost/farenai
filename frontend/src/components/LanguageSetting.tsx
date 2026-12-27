import { useId } from "react";

import { useLocale, type Locale } from "../i18n";

export interface LanguageSettingProps {
  /** Called after an explicit user choice, e.g. to sync `/api/preferences`. */
  readonly onLocaleChange?: (next: Locale) => void;
}

const OPTIONS: ReadonlyArray<{ readonly value: Locale; readonly label: string }> = [
  { value: "tr", label: "Türkçe" },
  { value: "en", label: "English" },
];

/**
 * Interface language control (M8: lives in Settings, not in the shell). Each option names its
 * language in that language, so a user who cannot read the current one still finds their own.
 */
export function LanguageSetting({ onLocaleChange }: LanguageSettingProps) {
  const { locale, setLocale, tx } = useLocale();
  const headingId = useId();
  const hintId = useId();

  const choose = (next: Locale): void => {
    if (next === locale) {
      return;
    }
    setLocale(next);
    onLocaleChange?.(next);
  };

  return (
    <section
      className="setting-row"
      aria-labelledby={headingId}
      data-language-setting="true"
    >
      <div className="setting-text">
        <h2 id={headingId} className="setting-name">
          {tx("Arayüz dili", "Interface language")}
        </h2>
        <p id={hintId} className="setting-hint">
          {tx(
            "Menüler, tarihler ve değişiklik özetleri bu dilde gösterilir.",
            "Menus, dates and change summaries use this language.",
          )}
        </p>
      </div>

      <div
        className="seg"
        role="group"
        aria-labelledby={headingId}
        aria-describedby={hintId}
      >
        {OPTIONS.map((option) => (
          <button
            key={option.value}
            type="button"
            lang={option.value}
            className={locale === option.value ? "seg-btn is-active" : "seg-btn"}
            aria-pressed={locale === option.value}
            data-locale-btn={option.value}
            onClick={() => choose(option.value)}
          >
            {option.label}
          </button>
        ))}
      </div>
    </section>
  );
}
