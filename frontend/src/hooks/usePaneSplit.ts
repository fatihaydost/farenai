import { useCallback, useLayoutEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type RefObject } from "react";

export const SPLIT_STORAGE_KEY = "faren.split";
/** Share of the room the list takes until somebody drags the line. */
const USUAL = 36;
const MIN_LIST = 340;
const MIN_SIDE = 420;
const STEP = 2;

function readShare(): number {
  try {
    const stored = Number(window.localStorage.getItem(SPLIT_STORAGE_KEY));
    return stored >= 10 && stored <= 90 ? stored : USUAL;
  } catch {
    return USUAL;
  }
}

function storeShare(share: number): void {
  try {
    if (share === USUAL) {
      window.localStorage.removeItem(SPLIT_STORAGE_KEY);
    } else {
      window.localStorage.setItem(SPLIT_STORAGE_KEY, share.toFixed(2));
    }
  } catch {
    // The width still holds until the page is closed.
  }
}

/** Keeps both panes usable in the room there is. */
export function clampShare(share: number, room: number): number {
  if (room <= MIN_LIST + MIN_SIDE) {
    return share;
  }
  return Math.min(100 - (MIN_SIDE / room) * 100, Math.max((MIN_LIST / room) * 100, share));
}

/** The line between list and side pane: drag it, use the arrow keys, double-click to reset. */
export function usePaneSplit(rootRef: RefObject<HTMLElement | null>) {
  const [share, setShare] = useState(readShare);
  const [isDragging, setIsDragging] = useState(false);
  const shareRef = useRef(share);
  /** Distance between the pointer and the line, so the line does not jump when it is grabbed. */
  const gripRef = useRef(0);
  shareRef.current = share;

  useLayoutEffect(() => {
    const root = rootRef.current;
    if (share !== USUAL) {
      root?.style.setProperty("--list-share", `${share}%`);
    } else if (root?.hasAttribute("style")) {
      // The style sheet knows the usual width.
      root.removeAttribute("style");
    }
  }, [rootRef, share]);

  const move = useCallback(
    (next: number): void => {
      const clamped = clampShare(next, rootRef.current?.clientWidth ?? 0);
      shareRef.current = clamped;
      setShare(clamped);
    },
    [rootRef],
  );

  const stop = (): void => {
    if (isDragging) {
      setIsDragging(false);
      storeShare(shareRef.current);
    }
  };

  return {
    isDragging,
    lineProps: {
      role: "separator",
      tabIndex: 0,
      "aria-orientation": "vertical" as const,
      "aria-valuemin": 10,
      "aria-valuemax": 90,
      "aria-valuenow": Math.round(share),
      onPointerDown: (event: PointerEvent<HTMLElement>): void => {
        if (event.button !== 0) {
          return;
        }
        const line = event.currentTarget.getBoundingClientRect();
        gripRef.current = event.clientX - (line.left + line.width / 2);
        event.currentTarget.setPointerCapture?.(event.pointerId);
        setIsDragging(true);
      },
      onPointerMove: (event: PointerEvent<HTMLElement>): void => {
        const root = rootRef.current?.getBoundingClientRect();
        if (isDragging && root !== undefined && root.width > 0) {
          move(((event.clientX - gripRef.current - root.left) / root.width) * 100);
        }
      },
      onPointerUp: stop,
      onPointerCancel: stop,
      onDoubleClick: (): void => {
        move(USUAL);
        storeShare(USUAL);
      },
      onKeyDown: (event: KeyboardEvent<HTMLElement>): void => {
        const step = event.key === "ArrowRight" ? STEP : event.key === "ArrowLeft" ? -STEP : 0;
        if (step !== 0) {
          event.preventDefault();
          move(shareRef.current + step);
          storeShare(shareRef.current);
        }
      },
    },
  };
}
