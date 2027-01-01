import type { components } from "../api/generated";
import { getActiveLocale, type Locale } from "../i18n";

type FieldDef = components["schemas"]["FieldDef"];

const CONTROL_OR_WHITESPACE_RE = /[\s\u0000-\u001F\u007F]/;
const HTTP_SCHEME_PREFIX_RE = /^https?:\/\//i;
const ISO_DATE_ONLY_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const ISO_UTC_OR_OFFSET_TS_RE =
  /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})$/i;
const ISO_NAIVE_DATETIME_RE =
  /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?$/;

const DATE_UTC_FORMATTERS: Record<Locale, Intl.DateTimeFormat> = {
  tr: new Intl.DateTimeFormat("tr-TR", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }),
  en: new Intl.DateTimeFormat("en-US", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }),
};

const DATE_LOCAL_FORMATTERS: Record<Locale, Intl.DateTimeFormat> = {
  tr: new Intl.DateTimeFormat("tr-TR", {
    day: "numeric",
    month: "short",
    year: "numeric",
  }),
  en: new Intl.DateTimeFormat("en-US", {
    day: "numeric",
    month: "short",
    year: "numeric",
  }),
};

const DAY_MONTH_LOCAL_FORMATTERS: Record<Locale, Intl.DateTimeFormat> = {
  tr: new Intl.DateTimeFormat("tr-TR", {
    day: "numeric",
    month: "short",
  }),
  en: new Intl.DateTimeFormat("en-US", {
    day: "numeric",
    month: "short",
  }),
};

const DAY_MONTH_UTC_FORMATTERS: Record<Locale, Intl.DateTimeFormat> = {
  tr: new Intl.DateTimeFormat("tr-TR", {
    day: "numeric",
    month: "short", timeZone: "UTC",
  }),
  en: new Intl.DateTimeFormat("en-US", {
    day: "numeric",
    month: "short", timeZone: "UTC",
  }),
};

const TIME_LOCAL_FORMATTERS: Record<Locale, Intl.DateTimeFormat> = {
  tr: new Intl.DateTimeFormat("tr-TR", {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }),
  en: new Intl.DateTimeFormat("en-US", {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }),
};

const INT_FORMATTERS: Record<Locale, Intl.NumberFormat> = {
  tr: new Intl.NumberFormat("tr-TR", { maximumFractionDigits: 0 }),
  en: new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 }),
};

const FLOAT_FORMATTERS: Record<Locale, Intl.NumberFormat> = {
  tr: new Intl.NumberFormat("tr-TR", { maximumFractionDigits: 4 }),
  en: new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 }),
};

/**
 * Formats an integer count using the active locale's grouping separator.
 */
export function formatCount(
  count: number,
  locale: Locale = getActiveLocale(),
): string {
  return INT_FORMATTERS[locale].format(count);
}

const MS_PER_DAY = 86_400_000;

export interface ParsedTimestampParts {
  readonly epochMs: number;
  readonly subMs: string;
}

function isValidCalendarDate(year: number, month: number, day: number): boolean {
  if (month < 1 || month > 12 || day < 1 || day > 31) {
    return false;
  }
  const candidate = new Date(Date.UTC(year, month - 1, day));
  return (
    candidate.getUTCFullYear() === year &&
    candidate.getUTCMonth() === month - 1 &&
    candidate.getUTCDate() === day
  );
}

function parseIsoDateOnlyUtc(value: string): Date | null {
  const match = ISO_DATE_ONLY_RE.exec(value);
  if (match === null) {
    return null;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (!isValidCalendarDate(year, month, day)) {
    return null;
  }
  return new Date(Date.UTC(year, month - 1, day));
}

export function parseUtcTimestampParts(value: string): ParsedTimestampParts | null {
  const match = ISO_UTC_OR_OFFSET_TS_RE.exec(value.trim());
  if (match === null) {
    return null;
  }

  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = Number(match[6]);
  const frac = match[7] ?? "";
  const tz = match[8];

  if (
    tz === undefined ||
    !isValidCalendarDate(year, month, day) ||
    hour < 0 ||
    hour > 23 ||
    minute < 0 ||
    minute > 59 ||
    second < 0 ||
    second > 59
  ) {
    return null;
  }

  let offsetMinutes = 0;
  if (tz.toUpperCase() !== "Z") {
    const sign = tz.startsWith("-") ? -1 : 1;
    const digits = tz.slice(1).replace(":", "");
    const tzHours = Number(digits.slice(0, 2));
    const tzMinutes = Number(digits.slice(2, 4));
    if (tzHours > 23 || tzMinutes > 59) {
      return null;
    }
    offsetMinutes = sign * (tzHours * 60 + tzMinutes);
  }

  const ms = Number(frac.slice(0, 3).padEnd(3, "0"));
  const subMs = frac.slice(3).replace(/0+$/, "");
  const epochMs =
    Date.UTC(year, month - 1, day, hour, minute, second, ms) -
    offsetMinutes * 60_000;

  if (!Number.isFinite(epochMs)) {
    return null;
  }

  return { epochMs, subMs };
}

function parseTimestampDate(value: string): Date | null {
  const trimmed = value.trim();
  const utcParts = parseUtcTimestampParts(trimmed);
  if (utcParts !== null) {
    return new Date(utcParts.epochMs);
  }

  const naiveMatch = ISO_NAIVE_DATETIME_RE.exec(trimmed);
  if (naiveMatch !== null) {
    const year = Number(naiveMatch[1]);
    const month = Number(naiveMatch[2]);
    const day = Number(naiveMatch[3]);
    const hour = Number(naiveMatch[4]);
    const minute = Number(naiveMatch[5]);
    const second = naiveMatch[6] !== undefined ? Number(naiveMatch[6]) : 0;
    const frac = naiveMatch[7] ?? "";
    if (
      !isValidCalendarDate(year, month, day) ||
      hour > 23 ||
      minute > 59 ||
      second > 59
    ) {
      return null;
    }
    const ms = Number(frac.slice(0, 3).padEnd(3, "0"));
    return new Date(year, month - 1, day, hour, minute, second, ms);
  }

  return null;
}

/**
 * Strictly validates that a value is an absolute http or https URL without userinfo,
 * matching backend is_safe_clickable_http_url (n4).
 */
export function isSafeHttpUrl(value: unknown): value is string {
  if (typeof value !== "string" || value.length === 0) {
    return false;
  }
  if (CONTROL_OR_WHITESPACE_RE.test(value)) {
    return false;
  }
  if (!HTTP_SCHEME_PREFIX_RE.test(value)) {
    return false;
  }

  // Reject userinfo (including empty "@" authority) before path, query, or fragment.
  const schemeSep = "://";
  const schemeEnd = value.indexOf(schemeSep);
  if (schemeEnd === -1) {
    return false;
  }
  const afterScheme = value.slice(schemeEnd + schemeSep.length);
  const authorityEnd = afterScheme.search(/[/?#]/);
  const authority =
    authorityEnd === -1 ? afterScheme : afterScheme.slice(0, authorityEnd);
  if (authority.includes("@")) {
    return false;
  }

  try {
    const parsed = new URL(value);
    return (
      (parsed.protocol === "http:" || parsed.protocol === "https:") &&
      parsed.hostname.length > 0 &&
      parsed.username.length === 0 &&
      parsed.password.length === 0
    );
  } catch {
    return false;
  }
}

/**
 * Formats an http(s) URL into a compact host + path (+ query) display string without scheme.
 */
export function formatDisplayUrl(url: string): string {
  const trimmed = url.trim();
  if (trimmed.length === 0) {
    return "";
  }

  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return trimmed;
    }
    const cleanPath = parsed.pathname.replace(/\/+$/, "");
    return `${parsed.host}${cleanPath}${parsed.search}`;
  } catch {
    return trimmed;
  }
}

/**
 * Formats an ISO date (YYYY-MM-DD) or ISO timestamp into a locale short date
 * (e.g., "15 Ara 2026" in TR or "Dec 15, 2026" in EN).
 */
export function formatDateTr(
  isoDateOrTimestamp: string,
  locale: Locale = getActiveLocale(),
): string {
  const trimmed = isoDateOrTimestamp.trim();
  if (trimmed.length === 0) {
    return "—";
  }

  const dateOnly = parseIsoDateOnlyUtc(trimmed);
  if (dateOnly !== null) {
    return DATE_UTC_FORMATTERS[locale].format(dateOnly);
  }

  const timestampDate = parseTimestampDate(trimmed);
  if (timestampDate !== null) {
    return DATE_LOCAL_FORMATTERS[locale].format(timestampDate);
  }

  return trimmed;
}

/** A calendar day without its year while the year is the current one ("24 Ara", "16 Oca 2027"). */
export function formatDayMonth(
  isoDate: string,
  now: Date,
  locale: Locale = getActiveLocale(),
): string {
  const date = parseIsoDateOnlyUtc(isoDate.trim());
  if (date === null || date.getUTCFullYear() !== now.getFullYear()) {
    return formatDateTr(isoDate, locale);
  }
  return DAY_MONTH_UTC_FORMATTERS[locale].format(date);
}

/**
 * Formats an ISO timestamp into a calm relative/clock label in the active locale
 * (e.g., "bugün 09:42" / "today 09:42", "dün 14:15" / "yesterday 14:15").
 */
export function formatTimestampTr(
  isoTimestamp: string,
  now?: Date,
  locale: Locale = getActiveLocale(),
): string {
  const trimmed = isoTimestamp.trim();
  if (trimmed.length === 0) {
    return "—";
  }

  const target = parseTimestampDate(trimmed);
  if (target === null) {
    return trimmed;
  }

  const reference = now ?? new Date();
  const targetDayUtc = Date.UTC(
    target.getFullYear(),
    target.getMonth(),
    target.getDate(),
  );
  const referenceDayUtc = Date.UTC(
    reference.getFullYear(),
    reference.getMonth(),
    reference.getDate(),
  );
  const dayDiff = Math.round((referenceDayUtc - targetDayUtc) / MS_PER_DAY);
  const timeText = TIME_LOCAL_FORMATTERS[locale].format(target);

  if (dayDiff === 0) {
    return locale === "en" ? `today ${timeText}` : `bugün ${timeText}`;
  }
  if (dayDiff === 1) {
    return locale === "en" ? `yesterday ${timeText}` : `dün ${timeText}`;
  }
  if (target.getFullYear() === reference.getFullYear()) {
    return `${DAY_MONTH_LOCAL_FORMATTERS[locale].format(target)} ${timeText}`;
  }
  return `${DATE_LOCAL_FORMATTERS[locale].format(target)} ${timeText}`;
}

/**
 * Formats a schema-typed record field value for display without inventing units or currency.
 */
export function formatFieldValue(
  value: unknown,
  field: FieldDef,
  locale: Locale = getActiveLocale(),
): string {
  if (value === null || value === undefined) {
    return "—";
  }

  switch (field.type) {
    case "int": {
      if (typeof value === "number") {
        return Number.isFinite(value)
          ? INT_FORMATTERS[locale].format(value)
          : "—";
      }
      if (typeof value === "string") {
        const trimmed = value.trim();
        return trimmed.length === 0 ? "—" : trimmed;
      }
      return String(value);
    }
    case "float": {
      if (typeof value === "number") {
        return Number.isFinite(value)
          ? FLOAT_FORMATTERS[locale].format(value)
          : "—";
      }
      if (typeof value === "string") {
        const trimmed = value.trim();
        return trimmed.length === 0 ? "—" : trimmed;
      }
      return String(value);
    }
    case "date": {
      if (typeof value === "string") {
        const trimmed = value.trim();
        return trimmed.length === 0 ? "—" : formatDateTr(trimmed, locale);
      }
      return String(value);
    }
    case "bool": {
      if (typeof value === "boolean") {
        if (locale === "en") {
          return value ? "Yes" : "No";
        }
        return value ? "Evet" : "Hayır";
      }
      if (typeof value === "string") {
        const trimmed = value.trim();
        return trimmed.length === 0 ? "—" : trimmed;
      }
      return String(value);
    }
    case "url": {
      if (typeof value === "string") {
        const trimmed = value.trim();
        if (trimmed.length === 0) {
          return "—";
        }
        return isSafeHttpUrl(trimmed) ? formatDisplayUrl(trimmed) : trimmed;
      }
      return String(value);
    }
    case "str": {
      if (typeof value === "string") {
        const trimmed = value.trim();
        return trimmed.length === 0 ? "—" : trimmed;
      }
      if (typeof value === "number") {
        return Number.isFinite(value) ? String(value) : "—";
      }
      if (typeof value === "boolean") {
        return String(value);
      }
      return JSON.stringify(value);
    }
  }
}

/**
 * Compares two persisted run/event timestamps with sub-millisecond precision so
 * ChangeEvent.created_at matches Source.last_run_at across formatting variants
 * (.000000Z vs Z, +00:00 vs Z) while distinguishing runs even 1 microsecond apart.
 */
export function areTimestampsSameRun(
  a: string | null | undefined,
  b: string | null | undefined,
): boolean {
  if (typeof a !== "string" || typeof b !== "string") {
    return false;
  }
  const left = a.trim();
  const right = b.trim();
  if (left.length === 0 || right.length === 0) {
    return false;
  }
  if (left === right) {
    return true;
  }

  const parsedLeft = parseUtcTimestampParts(left);
  const parsedRight = parseUtcTimestampParts(right);
  if (parsedLeft === null || parsedRight === null) {
    return false;
  }

  return (
    parsedLeft.epochMs === parsedRight.epochMs &&
    parsedLeft.subMs === parsedRight.subMs
  );
}

/**
 * Compares two ISO timestamps in descending (newest-first) order.
 */
export function compareTimestampsDesc(a: string, b: string): number {
  const parsedA = parseUtcTimestampParts(a);
  const parsedB = parseUtcTimestampParts(b);

  if (parsedA !== null && parsedB !== null) {
    if (parsedA.epochMs !== parsedB.epochMs) {
      return parsedB.epochMs - parsedA.epochMs;
    }
    if (parsedA.subMs !== parsedB.subMs) {
      const maxLen = Math.max(parsedA.subMs.length, parsedB.subMs.length);
      const normA = parsedA.subMs.padEnd(maxLen, "0");
      const normB = parsedB.subMs.padEnd(maxLen, "0");
      if (normA !== normB) {
        return normB > normA ? 1 : -1;
      }
    }
    return 0;
  }

  if (a === b) {
    return 0;
  }
  return b > a ? 1 : -1;
}

/**
 * Collapses control characters, line breaks, and repeated whitespace into a bounded
 * single-line string safe for UI banners, cards, and error callouts.
 */
export function sanitizeSingleLine(
  value: unknown,
  maxLength = 240,
): string | null {
  if (typeof value !== "string") {
    return null;
  }

  const normalized = value
    .replace(/[\r\n\t\u000B\u000C\u0085\u2028\u2029]+/g, " ")
    .replace(/[\u0000-\u001F\u007F-\u009F]/g, "")
    .replace(/\s+/g, " ")
    .trim();

  if (normalized.length === 0) {
    return null;
  }

  const limit = Math.max(2, Math.trunc(maxLength));
  const codePoints = Array.from(normalized);
  if (codePoints.length <= limit) {
    return normalized;
  }

  return `${codePoints.slice(0, limit - 1).join("")}…`;
}

/**
 * Formats a byte size in a compact, locale-aware human string (B / KB / MB).
 */
export function formatBytes(
  bytes: number,
  locale: Locale = getActiveLocale(),
): string {
  const safe = Number.isFinite(bytes) && bytes >= 0 ? bytes : 0;
  if (safe < 1024) {
    return `${formatCount(Math.round(safe), locale)} B`;
  }
  const kb = safe / 1024;
  if (kb < 1024) {
    const formatted = new Intl.NumberFormat(
      locale === "en" ? "en-US" : "tr-TR",
      { maximumFractionDigits: 1 },
    ).format(kb);
    return `${formatted} KB`;
  }
  const mb = kb / 1024;
  const formatted = new Intl.NumberFormat(
    locale === "en" ? "en-US" : "tr-TR",
    { maximumFractionDigits: 2 },
  ).format(mb);
  return `${formatted} MB`;
}

/** Case- and diacritic-insensitive form, so `yok` finds `YÖK`, `cris` finds `CRISPR`, and Arabic/Persian Yeh/Kaf match while preserving ZWNJ. */
export function foldForSearch(text: string): string {
  return text
    .trim()
    .replace(/[İIı]/g, "i")
    .replace(/\u064A/g, "\u06CC")
    .replace(/\u0643/g, "\u06A9")
    .toLowerCase()
    .normalize("NFD")
    .replace(/\p{Diacritic}/gu, "");
}
