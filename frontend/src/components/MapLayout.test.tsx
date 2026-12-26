import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MAP_PANEL_STORAGE_KEY, useMapPanel } from "../hooks/useMapPanel";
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
    <MapLayout title="YDS" panel={useMapPanel()} {...refs} onPoint={() => {}} onFit={onFit} isTurned={false} onResetView={() => {}}>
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
  it("puts the panel away, remembers it, and brings it back with the focus in place", () => {
    show(true);
    fireEvent.click(screen.getByRole("button", { name: "Paneli kapat" }));

    expect(refs.paneRef.current).toHaveAttribute("inert");
    expect(window.localStorage.getItem(MAP_PANEL_STORAGE_KEY)).toBe("closed");
    expect(onFit).toHaveBeenCalledTimes(1);
    const open = screen.getByRole("button", { name: /YDS.*paneli aç/ });
    expect(open).toHaveFocus();

    fireEvent.click(open);
    expect(refs.paneRef.current).not.toHaveAttribute("inert");
    expect(window.localStorage.getItem(MAP_PANEL_STORAGE_KEY)).toBeNull();
    expect(screen.getByRole("button", { name: "Paneli kapat" })).toHaveFocus();
  });

  it("starts closed when it was left closed", () => {
    window.localStorage.setItem(MAP_PANEL_STORAGE_KEY, "closed");
    show(true);
    expect(refs.paneRef.current).toHaveAttribute("inert");
    expect(onFit).not.toHaveBeenCalled();
  });

  it("always shows the panel when it lies below the radar", () => {
    window.localStorage.setItem(MAP_PANEL_STORAGE_KEY, "closed");
    show(false);
    expect(refs.paneRef.current).not.toHaveAttribute("inert");
    expect(screen.queryByRole("button")).toBeNull();
  });
});
