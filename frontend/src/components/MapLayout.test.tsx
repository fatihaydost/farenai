import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SIDE_STORAGE_KEY, useMapPanel } from "../hooks/useMapPanel";
import { SPLIT_STORAGE_KEY, clampShare } from "../hooks/usePaneSplit";
import { LocaleProvider } from "../i18n";
import { MapLayout } from "./MapLayout";

const onFit = vi.fn();
const refs = {
  stageRef: createRef<HTMLDivElement>(),
  hostRef: createRef<HTMLDivElement>(),
  paneRef: createRef<HTMLDivElement>(),
};

function Page() {
  return (
    <MapLayout
      panel={useMapPanel()}
      {...refs}
      onPoint={() => {}}
      onFit={onFit}
      isTurned={false}
      onResetView={() => {}}
      sideHead={<b>Radar</b>}
    >
      <h1>YDS</h1>
    </MapLayout>
  );
}

function show(isBeside: boolean): void {
  vi.stubGlobal("matchMedia", () => ({
    matches: isBeside,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  render(
    <LocaleProvider initialLocale="tr">
      <Page />
    </LocaleProvider>,
  );
}

beforeEach(() => {
  window.localStorage.clear();
  onFit.mockClear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("MapLayout", () => {
  it("puts the side pane away, remembers it, and brings it back with the focus in place", () => {
    show(true);
    fireEvent.click(screen.getByRole("button", { name: "Yan paneli kapat" }));
    expect(refs.stageRef.current?.parentElement).toHaveAttribute("hidden");
    expect(window.localStorage.getItem(SIDE_STORAGE_KEY)).toBe("closed");
    expect(screen.getByRole("heading", { name: "YDS" })).toBeVisible();

    const open = screen.getByRole("button", { name: "Yan paneli aç" });
    expect(open).toHaveFocus();
    fireEvent.click(open);
    expect(refs.stageRef.current?.parentElement).not.toHaveAttribute("hidden");
    expect(window.localStorage.getItem(SIDE_STORAGE_KEY)).toBeNull();
    expect(onFit).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Yan paneli kapat" })).toHaveFocus();
  });

  it("moves the line between the panes, remembers it and goes back on double-click", () => {
    show(true);
    const line = screen.getByRole("separator", { name: "Panel genişliği" });
    expect(line).toHaveAttribute("aria-valuenow", "36");
    fireEvent.keyDown(line, { key: "ArrowRight" });
    expect(line).toHaveAttribute("aria-valuenow", "38");
    expect(window.localStorage.getItem(SPLIT_STORAGE_KEY)).toBe("38.00");
    fireEvent.doubleClick(line);
    expect(line).toHaveAttribute("aria-valuenow", "36");
    expect(window.localStorage.getItem(SPLIT_STORAGE_KEY)).toBeNull();
    // Neither pane can be dragged out of use.
    expect(clampShare(5, 1000)).toBe(34);
    expect(clampShare(95, 1000)).toBe(58);
  });

  it("always shows the radar when it stands above the list", () => {
    window.localStorage.setItem(SIDE_STORAGE_KEY, "closed");
    show(false);
    expect(refs.stageRef.current?.parentElement).not.toHaveAttribute("hidden");
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByText("Radar")).toBeNull();
  });
});
