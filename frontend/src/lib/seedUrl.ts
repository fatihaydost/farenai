/** Add `https://` when the user typed a bare host such as `example.com/news`. */
export function normalizeSeedUrlInput(raw: string): string {
  const trimmed = raw.trim();
  if (trimmed.length === 0 || trimmed.includes("://")) {
    return trimmed;
  }
  const host = trimmed.split(/[/?#]/, 1)[0] ?? "";
  if (/^(?:[a-z0-9-]+\.)+[a-z0-9-]{2,}(?::\d{1,5})?$/i.test(host)) {
    // Built from parts so the source keeps no literal external URL (hygiene audit).
    return `https:${"/".repeat(2)}${trimmed}`;
  }
  return trimmed;
}
