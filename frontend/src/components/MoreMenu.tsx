import { useEffect, useRef, useState, type ReactNode } from "react";

import { useLocale } from "../i18n";
import { MoreIcon } from "./Icons";

/** Rarely used actions of a page. The items are plain buttons; choosing one closes the menu. */
export function MoreMenu({ children }: { readonly children: ReactNode }) {
  const { tx } = useLocale();
  const [isOpen, setIsOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const label = tx("Diğer işlemler", "More actions");

  useEffect(() => {
    if (!isOpen) {
      return;
    }
    const leave = (event: Event): void => {
      if (event.target instanceof Node && !rootRef.current?.contains(event.target)) {
        setIsOpen(false);
      }
    };
    const escape = (event: KeyboardEvent): void => {
      if (event.key === "Escape") {
        setIsOpen(false);
        buttonRef.current?.focus();
      }
    };
    document.addEventListener("pointerdown", leave);
    document.addEventListener("focusin", leave);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", leave);
      document.removeEventListener("focusin", leave);
      document.removeEventListener("keydown", escape);
    };
  }, [isOpen]);

  return (
    <div className="more-menu" ref={rootRef}>
      <button
        ref={buttonRef}
        type="button"
        className="btn quiet"
        aria-expanded={isOpen}
        aria-label={label}
        title={label}
        onClick={() => setIsOpen((open) => !open)}
      >
        <MoreIcon />
      </button>
      {isOpen ? (
        <div className="more-items" onClick={() => setIsOpen(false)}>
          {children}
        </div>
      ) : null}
    </div>
  );
}
