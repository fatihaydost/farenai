import { afterEach, describe, expect, it } from "vitest";

import { setActiveLocale } from "../i18n";
import { normalizeSeedUrlInput } from "../lib/seedUrl";
import { localizeExploreValidationDetail } from "./ExploreCreatePanel";

describe("normalizeSeedUrlInput", () => {
  it("adds https:// to a bare host with or without a path", () => {
    expect(normalizeSeedUrlInput("ornek.edu.tr/duyurular")).toBe(
      "https://ornek.edu.tr/duyurular",
    );
    expect(normalizeSeedUrlInput("  news.example.com  ")).toBe("https://news.example.com");
    expect(normalizeSeedUrlInput("example.com:8443/x?y=1")).toBe(
      "https://example.com:8443/x?y=1",
    );
  });

  it("leaves explicit schemes and non-host input untouched", () => {
    expect(normalizeSeedUrlInput("http://example.com")).toBe("http://example.com");
    expect(normalizeSeedUrlInput("javascript:alert(1)")).toBe("javascript:alert(1)");
    expect(normalizeSeedUrlInput("/duyurular")).toBe("/duyurular");
    expect(normalizeSeedUrlInput("localhost")).toBe("localhost");
    expect(normalizeSeedUrlInput("")).toBe("");
  });
});

describe("localizeExploreValidationDetail", () => {
  afterEach(() => setActiveLocale("tr", { persist: false }));

  it("maps SSRF blocks to calm copy in both locales", () => {
    const detail = "seed_url IP 169.254.169.254 is blocked by SSRF policy: link-local address";
    setActiveLocale("tr", { persist: false });
    expect(localizeExploreValidationDetail(detail)).toMatch(/yerel ağa/);
    setActiveLocale("en", { persist: false });
    expect(localizeExploreValidationDetail(detail)).toMatch(/local network/);
  });

  it("maps other seed_url and name errors, and ignores unrelated text", () => {
    setActiveLocale("tr", { persist: false });
    expect(localizeExploreValidationDetail("Unsupported seed_url scheme 'ftp'")).toMatch(
      /http:\/\//,
    );
    expect(localizeExploreValidationDetail("Invalid hostname in seed_url: 'a b'")).toMatch(
      /Sayfa adresi geçersiz/,
    );
    expect(localizeExploreValidationDetail("name must not be empty or whitespace-only")).toMatch(
      /Kaynak adı/,
    );
    expect(localizeExploreValidationDetail("something else")).toBeNull();
  });
});
