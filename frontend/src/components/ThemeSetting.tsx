import { useId, useState } from "react";

import { useLocale } from "../i18n";
import { readStoredTheme, storeTheme, type Theme } from "../lib/theme";

export function ThemeSetting() {
  const { tx } = useLocale();
  const headingId = useId();
  const [theme, setTheme] = useState<Theme>(readStoredTheme);
  const options: ReadonlyArray<{ readonly value: Theme; readonly label: string }> = [
    { value: "system", label: tx("Sistem", "System") },
    { value: "light", label: tx("Açık", "Light") },
    { value: "dark", label: tx("Koyu", "Dark") },
  ];

  return (
    <section className="setting-row" aria-labelledby={headingId}>
      <div className="setting-text">
        <h2 id={headingId} className="setting-name">
          {tx("Görünüm", "Appearance")}
        </h2>
        <p className="setting-hint">
          {tx(
            "Sistem seçiliyken bilgisayarınızın temasını izler.",
            "System follows the theme of your computer.",
          )}
        </p>
      </div>
      <div className="seg" role="group" aria-labelledby={headingId}>
        {options.map((option) => (
          <button
            key={option.value}
            type="button"
            className={theme === option.value ? "seg-btn is-active" : "seg-btn"}
            aria-pressed={theme === option.value}
            data-theme-btn={option.value}
            onClick={() => {
              storeTheme(option.value);
              setTheme(option.value);
            }}
          >
            {option.label}
          </button>
        ))}
      </div>
    </section>
  );
}
