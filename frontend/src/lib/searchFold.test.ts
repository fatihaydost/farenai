import { describe, expect, it } from "vitest";

import { foldForSearch } from "./format";

describe("foldForSearch", () => {
  it.each([
    ["YÖK duyuruları", "yok"],
    ["ÖSYM: sınav takvimi", "SINAV"],
    ["Isparta İlanları", "ilan"],
    ["Karabük Üniversitesi", "karabuk uni"],
    ["CRISPR Gene Editing", "cris"],
    ["NVIDIA Nemotron Super", "nvidia"],
    ["OpenAI GPT-4o-mini", "openai"],
    ["Yapay zekâ", "zeka"],
    ["كتاب فارسی", "کتاب فارسي"],
  ])("finds %s with %s", (name, query) => {
    expect(foldForSearch(name)).toContain(foldForSearch(query));
  });

  it("preserves Zero-Width Non-Joiner (U+200C) in Persian/Kurdish compound words", () => {
    const compound = "می\u200Cخواهم";
    expect(foldForSearch(compound)).toContain("\u200C");
  });
});
