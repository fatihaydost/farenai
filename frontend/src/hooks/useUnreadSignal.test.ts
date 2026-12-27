import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AlertDTO } from "../api/sourcesClient";
import { canNotify } from "../lib/desktopNotify";
import { useUnreadSignal } from "./useUnreadSignal";

const alert = (id: string): AlertDTO => ({ alert_id: id, title: id, body: "b" }) as AlertDTO;

describe("useUnreadSignal", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  it("counts in the title and notifies only about alerts newer than the first list", () => {
    const shown = vi.fn();
    class FakeNotification {
      static permission = "granted";
      constructor(title: string) {
        shown(title);
      }
    }
    vi.stubGlobal("Notification", FakeNotification);
    window.localStorage.setItem("faren.notify", "on");
    vi.spyOn(document, "hidden", "get").mockReturnValue(true);

    const { rerender, unmount } = renderHook(
      ({ unread, id }) => useUnreadSignal(unread, id === null ? null : alert(id)),
      { initialProps: { unread: 0, id: null as string | null } },
    );
    rerender({ unread: 2, id: "a2" });
    expect(document.title).toBe("(2) FarenAI");
    expect(shown).not.toHaveBeenCalled();
    rerender({ unread: 3, id: "a3" });
    expect(shown).toHaveBeenCalledExactlyOnceWith("a3");
    rerender({ unread: 3, id: "a1" });
    rerender({ unread: 3, id: "a3" });
    expect(shown).toHaveBeenCalledTimes(1);
    unmount();
    expect(document.title).toBe("FarenAI");
  });

  it("survives a browser that refuses to create a notification", () => {
    class Refusing {
      static permission = "granted";
      constructor() {
        throw new TypeError("Illegal constructor");
      }
    }
    vi.stubGlobal("Notification", Refusing);
    window.localStorage.setItem("faren.notify", "on");
    vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    const { rerender } = renderHook(({ id }) => useUnreadSignal(1, alert(id)), {
      initialProps: { id: "a1" },
    });
    expect(() => rerender({ id: "a2" })).not.toThrow();
  });

  it("does not offer notifications on Android", () => {
    vi.stubGlobal("Notification", class {});
    expect(canNotify()).toBe(true);
    vi.spyOn(window.navigator, "userAgent", "get").mockReturnValue("Mozilla/5.0 (Linux; Android 16)");
    expect(canNotify()).toBe(false);
  });
});
