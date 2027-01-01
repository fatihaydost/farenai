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

  it("ignores a second pointer mid-drag, clears dragging on blur or lostpointercapture, and supports Home/End", () => {
    show(true);
    const line = screen.getByRole("separator", { name: "Panel genişliği" });
    const mapRoot = line.closest(".map") as HTMLElement;
    vi.spyOn(mapRoot, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      right: 1000,
      bottom: 600,
      width: 1000,
      height: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    vi.spyOn(mapRoot, "clientWidth", "get").mockReturnValue(1000);
    vi.spyOn(line, "getBoundingClientRect").mockReturnValue({
      left: 355,
      top: 0,
      right: 365,
      bottom: 600,
      width: 10,
      height: 600,
      x: 355,
      y: 0,
      toJSON: () => ({}),
    });

    const firePointer = (type: string, pointerId: number, clientX: number): void => {
      const event = new MouseEvent(type, { clientX, button: 0, bubbles: true });
      Object.defineProperty(event, "pointerId", { value: pointerId });
      fireEvent(line, event);
    };

    firePointer("pointerdown", 1, 360);
    expect(mapRoot).toHaveAttribute("data-dragging");
    firePointer("pointermove", 1, 440);
    expect(line).toHaveAttribute("aria-valuenow", "44");

    // Second pointer must not hijack or jump the active drag.
    firePointer("pointerdown", 2, 560);
    firePointer("pointermove", 2, 580);
    firePointer("pointerup", 2, 580);
    expect(line).toHaveAttribute("aria-valuenow", "44");
    expect(mapRoot).toHaveAttribute("data-dragging");

    // Window blur clears the dragging lock so subsequent drags work without reload.
    fireEvent(window, new Event("blur"));
    expect(mapRoot).not.toHaveAttribute("data-dragging");

    firePointer("pointerdown", 3, 440);
    expect(mapRoot).toHaveAttribute("data-dragging");
    firePointer("lostpointercapture", 3, 440);
    expect(mapRoot).not.toHaveAttribute("data-dragging");

    // Home and End snap cleanly to clamped bounds.
    fireEvent.keyDown(line, { key: "Home" });
    expect(line).toHaveAttribute("aria-valuenow", "34");
    fireEvent.keyDown(line, { key: "End" });
    expect(line).toHaveAttribute("aria-valuenow", "58");
  });

  it("always shows the radar when it stands above the list", () => {
    window.localStorage.setItem(SIDE_STORAGE_KEY, "closed");
    show(false);
    expect(refs.stageRef.current?.parentElement).not.toHaveAttribute("hidden");
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByText("Radar")).toBeNull();
  });
});
