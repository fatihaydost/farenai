import { useEffect, useRef, type RefObject } from "react";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Open dialogs, the newest last; only that one answers the keyboard. */
const stack: symbol[] = [];

/**
 * Keeps the keyboard inside a dialog, closes it with Escape, and gives the focus back at the end.
 */
export function useDialogFocus(ref: RefObject<HTMLElement | null>, onClose: () => void): void {
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    const id = Symbol("dialog");
    const before = document.activeElement;
    stack.push(id);
    const root = ref.current;
    const items = (): HTMLElement[] =>
      Array.from(root?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []).filter(
        (item) => item.tabIndex !== -1 && item.closest("[hidden]") === null,
      );
    if (root !== null && !root.contains(document.activeElement)) {
      (root.querySelector<HTMLElement>("[data-autofocus]") ?? items()[0])?.focus();
    }

    const handleKey = (event: KeyboardEvent): void => {
      if (stack.at(-1) !== id || event.defaultPrevented) {
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        closeRef.current();
        return;
      }
      if (event.key !== "Tab") {
        return;
      }
      const all = items();
      const edge = event.shiftKey ? all[0] : all.at(-1);
      const active = document.activeElement;
      if (active === edge || root === null || !root.contains(active)) {
        event.preventDefault();
        (event.shiftKey ? all.at(-1) : all[0])?.focus();
      }
    };
    document.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("keydown", handleKey);
      stack.splice(stack.indexOf(id), 1);
      if (before instanceof HTMLElement && before.isConnected) {
        before.focus();
      }
    };
  }, [ref]);
}
