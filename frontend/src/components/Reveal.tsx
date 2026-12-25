import type { ReactNode } from "react";

import { PlusIcon } from "./Icons";

export interface RevealProps {
  readonly label: string;
  /** `add` looks like a button; `more` is a quiet line for rarely needed fields. */
  readonly kind?: "add" | "more";
  readonly children: ReactNode;
}

/** Keeps a form out of the way until it is asked for. Native `<details>`, so keys and search work. */
export function Reveal({ label, kind = "add", children }: RevealProps) {
  return (
    <details className={`reveal reveal--${kind}`}>
      <summary>
        {kind === "add" ? <PlusIcon /> : null}
        <span>{label}</span>
      </summary>
      <div className="reveal-body">{children}</div>
    </details>
  );
}
