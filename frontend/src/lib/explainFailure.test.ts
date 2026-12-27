import { describe, expect, it } from "vitest";

import { explainFailure } from "./explainFailure";

describe("explainFailure", () => {
  it.each([
    ["network_error for 'x': [Errno -2] Name or service not known", /bir site bulunamadı/],
    ["http_status (HTTP 404) for 'x': Unexpected HTTP status 404", /404/],
    ["http_status (HTTP 401) for 'x': Unexpected HTTP status 401", /site girişi/],
    ["http_status (HTTP 503) for 'x': Unexpected HTTP status 503", /hata veriyor/],
    ["timeout for 'x': timed out", /zamanında yanıt vermedi/],
    [
      "LLM router error: LLMChainExhaustedError: LLM chain exhausted for role 'explorer' after 4 attempt(s): LLM target 'a' timed out after 14.6s",
      /Ücretsiz modeller/,
    ],
    [
      "LLM router error: LLMChainExhaustedError: LLM chain exhausted for role 'explorer' after 4 attempt(s): 7 validation errors",
      /başka bir model/,
    ],
    ["No LLM provider is configured; set OPENROUTER_API_KEY", /anahtar ekleyin/],
    ["Another exploration session is already running", /başka bir sayfa inceleniyor/],
  ])("explains %s in Turkish", (message, expected) => {
    expect(explainFailure(message, "tr")).toMatch(expected);
  });

  it("leaves unknown messages to the caller", () => {
    expect(explainFailure("something new", "en")).toBeNull();
    expect(explainFailure(null)).toBeNull();
  });
});
