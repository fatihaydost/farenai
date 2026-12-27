import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { LocaleProvider } from "../i18n";
import { applyTheme, readStoredTheme, THEME_STORAGE_KEY } from "../lib/theme";
import { ThemeSetting } from "./ThemeSetting";

describe("ThemeSetting", () => {
  afterEach(() => {
    window.localStorage.removeItem(THEME_STORAGE_KEY);
    applyTheme("system");
  });

  it("applies and remembers a theme, and forgets it when the system is followed again", () => {
    render(
      <LocaleProvider initialLocale="tr">
        <ThemeSetting />
      </LocaleProvider>,
    );
    expect(screen.getByRole("button", { name: "Sistem" })).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(screen.getByRole("button", { name: "Koyu" }));
    expect(document.documentElement.dataset["theme"]).toBe("dark");
    expect(readStoredTheme()).toBe("dark");

    fireEvent.click(screen.getByRole("button", { name: "Sistem" }));
    expect(document.documentElement.dataset["theme"]).toBeUndefined();
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
  });
});
