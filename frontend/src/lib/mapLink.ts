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
  if (getComputedStyle(pane).position !== "absolute") {
    row.scrollIntoView({ block: "center", behavior });
    return;
  }
  const own = pane.getBoundingClientRect();
  const target = row.getBoundingClientRect();
  const top = pane.scrollTop + target.top - own.top - (own.height - target.height) / 2;
  pane.scrollTo({ top, behavior });
}

/** Width a panel takes from the left of its stage; 0 when it lies below or is put away. */
export function coveredLeft(pane: HTMLElement | undefined): number {
  if (
    pane === undefined ||
    pane.dataset["closed"] !== undefined ||
    getComputedStyle(pane).position !== "absolute"
  ) {
    return 0;
  }
  // Layout values, not the painted box: the panel may still be sliding.
  return pane.offsetLeft + pane.offsetWidth;
}

/** Part of the stage that labels leave to the panel, or to the button that brings it back. */
export function paneArea(stage: HTMLElement, pane: HTMLElement): Box {
  const covered = coveredLeft(pane);
  if (covered > 0) {
    return [0, 0, covered + 14, stage.clientHeight];
  }
  if (pane.dataset["closed"] !== undefined) {
    return [0, 0, 400, 70];
  }
  return [0, pane.offsetTop - stage.offsetTop - 4, stage.clientWidth, stage.clientHeight];
}
