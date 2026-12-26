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

/** Width a panel takes from the left of a stage; 0 when it lies below. */
export function coveredLeft(stage: HTMLElement, pane: HTMLElement | undefined): number {
  if (pane === undefined) {
    return 0;
  }
  const own = stage.getBoundingClientRect();
  const other = pane.getBoundingClientRect();
  const beside = other.top < own.top + own.height / 2 && other.right < own.right;
  return beside ? Math.max(0, other.right - own.left) : 0;
}
