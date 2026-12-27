import { describe, expect, it } from "vitest";

import { foldForSearch } from "./format";

describe("foldForSearch", () => {
  it.each([
    ["YÖK duyuruları", "yok"],
    ["ÖSYM: sınav takvimi", "SINAV"],
    ["Isparta İlanları", "ilan"],
    ["Karabük Üniversitesi", "karabuk uni"],
  ])("finds %s with %s", (name, query) => {
    expect(foldForSearch(name)).toContain(foldForSearch(query));
  });
});
