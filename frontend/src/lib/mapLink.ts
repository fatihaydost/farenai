import type { Box } from "./radarLayout";

/**
 * Links rows of a panel to points of a drawing. Runs on the DOM: moving over a list must not
 * render it again. Rows carry `data-map-key`, or `data-record-key` where they already have one.
 */
const ROW = "[data-map-key], [data-record-key]";

function keyOf(row: HTMLElement): string | undefined {
  return row.dataset["mapKey"] ?? row.dataset["recordKey"];
}

export function keyAt(target: EventTarget): string | null {
  const row = target instanceof Element ? target.closest<HTMLElement>(ROW) : null;
  return row === null ? null : (keyOf(row) ?? null);
}

export function rowsOf(pane: HTMLElement | null, key: string): readonly HTMLElement[] {
  return Array.from(pane?.querySelectorAll<HTMLElement>(ROW) ?? []).filter(
    (row) => keyOf(row) === key,
  );
}

export function lightRows(pane: HTMLElement | null, key: string | null): void {
  for (const row of pane?.querySelectorAll<HTMLElement>("[data-lit]") ?? []) {
    delete row.dataset["lit"];
  }
  if (key !== null) {
    for (const row of rowsOf(pane, key)) {
      row.dataset["lit"] = "true";
    }
  }
}

/** Brings a row to the middle of its panel, or of the page when the panel is part of it. */
export function scrollToRow(pane: HTMLElement, row: HTMLElement, behavior: ScrollBehavior): void {
  if (getComputedStyle(pane).overflowY !== "auto") {
    row.scrollIntoView({ block: "center", behavior });
    return;
  }
  const own = pane.getBoundingClientRect();
  const target = row.getBoundingClientRect();
  const top = pane.scrollTop + target.top - own.top - (own.height - target.height) / 2;
  pane.scrollTo({ top, behavior });
}

/** The list stands beside the stage, not below it. */
export function isListBeside(stage: HTMLElement, pane: HTMLElement | undefined): boolean {
  if (pane === undefined) {
    return false;
  }
  const list = pane.getBoundingClientRect();
  return list.width > 0 && list.right <= stage.getBoundingClientRect().left + 2;
}

/** Part of the stage that the list covers; labels keep out of it. */
export function paneArea(stage: HTMLElement, pane: HTMLElement): Box {
  if (isListBeside(stage, pane)) {
    return [0, 0, 0, 0];
  }
  const top = pane.getBoundingClientRect().top - stage.getBoundingClientRect().top;
  return [0, top - 4, stage.clientWidth, stage.clientHeight];
}
