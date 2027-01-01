import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";

import type { ProviderDTO, ProviderModelDTO } from "../api/providersClient";
import { useLocale } from "../i18n";
import type { Locale } from "../i18n";
import { foldForSearch } from "../lib/format";
import { CheckIcon, ChevronDownIcon, SearchIcon } from "./Icons";

/** Rows shown before the search has to narrow the list. */
const MAX_ROWS = 60;

export interface ModelOption {
  readonly provider: ProviderDTO;
  readonly model: ProviderModelDTO;
}

export interface ModelPickerProps {
  /** Names the button together with the current value. */
  readonly labelId: string;
  readonly value: string;
  /** Key of the current option, see `optionKey`. */
  readonly selectedKey: string | null;
  readonly options: readonly ModelOption[];
  /** A first row that stands for no choice of one's own. */
  readonly special?: { readonly label: string; readonly hint: string; readonly isActive: boolean };
  readonly freeOnly: boolean;
  readonly disabled?: boolean;
  readonly isLoading: boolean;
  readonly onPick: (option: ModelOption | null) => void;
}

/** One name for a model whichever way it is stored; OpenRouter has only one address. */
export function modelKey(isOpenRouter: boolean, baseUrl: string | null, model: string): string {
  return `${isOpenRouter ? "openrouter" : (baseUrl ?? "").replace(/\/+$/, "")} ${model}`;
}

export function optionKey({ provider, model }: ModelOption): string {
  return modelKey(provider.preset === "openrouter", provider.base_url, model.model);
}

function formatPrice(value: number, locale: Locale): string {
  return `$${value.toLocaleString(locale === "en" ? "en-US" : "tr-TR", { minimumFractionDigits: 2, maximumFractionDigits: 3 })}`;
}

function formatContext(tokens: number): string {
  return tokens >= 1_000_000 ? `${Math.round(tokens / 1_000_000)}M` : `${Math.round(tokens / 1000)}K`;
}

/** Searchable list of the models the connected providers offer. */
export function ModelPicker({
  labelId,
  value,
  selectedKey,
  options,
  special,
  freeOnly,
  disabled = false,
  isLoading,
  onPick,
}: ModelPickerProps) {
  const { locale, tx } = useLocale();
  const id = useId();
  const [isOpen, setIsOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [cursor, setCursor] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const popRef = useRef<HTMLDivElement>(null);

  const found = useMemo(() => {
    const words = foldForSearch(query).split(/\s+/).filter(Boolean);
    return options.filter(({ provider, model }) => {
      const text = foldForSearch(`${model.name} ${model.model} ${provider.name}`);
      return words.every((word) => text.includes(word));
    });
  }, [options, query]);
  const shown = found.slice(0, MAX_ROWS);
  const hasSpecial = special !== undefined && query.trim() === "";
  const rowCount = shown.length + (hasSpecial ? 1 : 0);
  const optionAt = (row: number): ModelOption | null | undefined =>
    hasSpecial ? (row === 0 ? null : shown[row - 1]) : shown[row];
  const isBlocked = (option: ModelOption | null | undefined): boolean =>
    freeOnly && option != null && !option.model.is_free;

  useEffect(() => {
    if (!isOpen) {
      return;
    }
    const closeOutside = (event: Event): void => {
      if (event.target instanceof Node && !rootRef.current?.contains(event.target)) {
        setIsOpen(false);
      }
    };
    popRef.current?.scrollIntoView?.({ block: "nearest" });
    document.addEventListener("pointerdown", closeOutside);
    return () => document.removeEventListener("pointerdown", closeOutside);
  }, [isOpen]);

  useEffect(() => {
    if (isOpen) {
      const row = document.getElementById(`${id}-${cursor}`);
      row?.scrollIntoView?.({ block: "nearest" });
    }
  }, [isOpen, cursor, id]);

  const close = (): void => {
    setIsOpen(false);
    buttonRef.current?.focus();
  };

  const open = (): void => {
    setQuery("");
    const at = options.findIndex((o) => optionKey(o) === selectedKey);
    const row = at + (special === undefined ? 0 : 1);
    setCursor(special?.isActive === true || at < 0 || at >= MAX_ROWS ? 0 : row);
    setIsOpen(true);
  };

  const pick = (row: number): void => {
    const option = optionAt(row);
    if (option === undefined || isBlocked(option)) {
      return;
    }
    close();
    onPick(option);
  };

  const handleKey = (event: KeyboardEvent): void => {
    switch (event.key) {
      case "ArrowDown":
        setCursor((row) => Math.min(rowCount - 1, row + 1));
        break;
      case "ArrowUp":
        setCursor((row) => Math.max(0, row - 1));
        break;
      case "Enter":
        pick(cursor);
        break;
      case "Escape":
        close();
        break;
      case "Tab":
        setIsOpen(false);
        return;
      default:
        return;
    }
    event.preventDefault();
    event.stopPropagation();
  };

  const groupOf = (option: ModelOption): string =>
    `${option.model.is_free ? tx("Ücretsiz", "Free") : option.model.prompt_usd_per_m === null ? tx("Modeller", "Models") : tx("Ücretli", "Paid")} · ${option.provider.name}`;

  return (
    <div className="picker" ref={rootRef}>
      <button
        ref={buttonRef}
        id={`${id}-button`}
        type="button"
        className="picker-button"
        aria-haspopup="listbox"
        aria-expanded={isOpen}
        aria-labelledby={`${labelId} ${id}-button`}
        disabled={disabled}
        onClick={() => (isOpen ? setIsOpen(false) : open())}
      >
        <span>{value}</span>
        <ChevronDownIcon />
      </button>
      {isOpen ? (
        <div ref={popRef} className="picker-pop">
          <div className="picker-search">
            <SearchIcon />
            <input
              autoFocus
              name="model-search"
              type="text"
              autoComplete="off"
              role="combobox"
              aria-expanded="true"
              aria-controls={`${id}-list`}
              aria-activedescendant={rowCount > 0 ? `${id}-${cursor}` : undefined}
              aria-label={tx("Model ara", "Search models")}
              placeholder={tx("Model ara", "Search models")}
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
                setCursor(0);
              }}
              onKeyDown={handleKey}
            />
          </div>
          <div id={`${id}-list`} className="picker-list" role="listbox" aria-labelledby={labelId}>
            {Array.from({ length: rowCount }, (_, row) => {
              const option = optionAt(row);
              if (option === undefined) {
                return null;
              }
              const before = row > 0 ? optionAt(row - 1) : null;
              const heading =
                option !== null && (before == null || groupOf(before) !== groupOf(option))
                  ? groupOf(option)
                  : null;
              const isSelected =
                option === null
                  ? special?.isActive === true
                  : special?.isActive !== true &&
                    optionKey(option) === selectedKey;
              const context = option?.model.context_length ?? null;
              const { prompt_usd_per_m: input = null, completion_usd_per_m: output = null } =
                option?.model ?? {};
              return (
                <div key={option === null ? "special" : optionKey(option)} role="presentation">
                  {heading !== null ? <p className="picker-group">{heading}</p> : null}
                  <div
                    id={`${id}-${row}`}
                    role="option"
                    className={row === cursor ? "picker-row is-active" : "picker-row"}
                    aria-selected={isSelected}
                    aria-disabled={isBlocked(option)}
                    onPointerMove={() => setCursor(row)}
                    onClick={() => pick(row)}
                  >
                    <span className="picker-name">
                      {option === null ? special?.label : option.model.name}
                      <small>
                        {option === null
                          ? special?.hint
                          : context !== null
                            ? tx(`${formatContext(context)} bağlam`, `${formatContext(context)} context`)
                            : option.model.model}
                      </small>
                    </span>
                    {option !== null && option.model.is_free ? (
                      <span className="tag-free">{tx("Ücretsiz", "Free")}</span>
                    ) : input != null && output != null ? (
                      <span className="picker-price num">
                        {formatPrice(input, locale)} / {formatPrice(output, locale)}
                        <small>{tx("1M token, girdi / çıktı", "1M tokens, in / out")}</small>
                      </span>
                    ) : null}
                    {isSelected ? <CheckIcon /> : null}
                  </div>
                </div>
              );
            })}
            {rowCount === 0 ? (
              <p className="picker-note">
                {isLoading
                  ? tx("Modeller yükleniyor…", "Loading models…")
                  : tx("Eşleşen model yok.", "No matching model.")}
              </p>
            ) : null}
            {found.length > shown.length ? (
              <p className="picker-note">
                {tx(
                  `${found.length - shown.length} model daha var, aramayla daraltın.`,
                  `${found.length - shown.length} more, search to narrow the list.`,
                )}
              </p>
            ) : null}
          </div>
          {freeOnly && options.some((o) => !o.model.is_free) ? (
            <p className="picker-foot">
              {tx(
                "Ücretliler için “Yalnız ücretsiz modeller” ayarını kapatın.",
                "Turn off “Free models only” to use paid ones.",
              )}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
