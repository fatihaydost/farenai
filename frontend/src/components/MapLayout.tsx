import { useLayoutEffect, useRef, type ReactNode, type RefObject } from "react";

import type { MapPanel } from "../hooks/useMapPanel";
import { useLocale } from "../i18n";
import { keyAt } from "../lib/mapLink";
import { PanelCloseIcon, PanelOpenIcon, ResetViewIcon } from "./Icons";

export interface MapLayoutProps {
  /** Names the page while its panel is away. */
  readonly title: string;
  readonly panel: MapPanel;
  readonly stageRef: RefObject<HTMLDivElement | null>;
  readonly hostRef: RefObject<HTMLDivElement | null>;
  readonly paneRef: RefObject<HTMLDivElement | null>;
  /** The row under the pointer or the focus, `null` when there is none. */
  readonly onPoint: (key: string | null) => void;
  /** The room for the drawing changed because the panel came or went. */
  readonly onFit: () => void;
  /** The drawing was turned by hand; a button brings its first view back. */
  readonly isTurned: boolean;
  readonly onResetView: () => void;
  readonly children: ReactNode;
}

/** A drawing that fills the page and a panel over it that can be put away. */
export function MapLayout({
  title,
  panel,
  stageRef,
  hostRef,
  paneRef,
  onPoint,
  onFit,
  isTurned,
  onResetView,
  children,
}: MapLayoutProps) {
  const { tx } = useLocale();
  const { isOpen, canClose, setOpen } = panel;
  const buttonRef = useRef<HTMLButtonElement>(null);
  const shownRef = useRef(isOpen);
  const keepFocusRef = useRef(false);

  useLayoutEffect(() => {
    if (shownRef.current === isOpen) {
      return;
    }
    shownRef.current = isOpen;
    onFit();
    // The pressed button is gone; its counterpart takes over so the keyboard keeps its place.
    if (keepFocusRef.current) {
      keepFocusRef.current = false;
      buttonRef.current?.focus({ preventScroll: true });
    }
  }, [isOpen, onFit]);

  const toggle = (): void => {
    keepFocusRef.current = true;
    setOpen(!isOpen);
  };

  return (
    <div className="map" data-panel={isOpen ? "open" : "closed"}>
      <div ref={stageRef} className="map-stage">
        <div ref={hostRef} className="stage-scene" aria-hidden="true" />
        {isTurned ? (
          <button
            type="button"
            className="map-reset"
            aria-label={tx("Görünümü sıfırla", "Reset view")}
            title={tx("Görünümü sıfırla", "Reset view")}
            onPointerDown={(event) => event.stopPropagation()}
            onClick={(event) => {
              event.stopPropagation();
              onResetView();
            }}
          >
            <ResetViewIcon size={18} />
          </button>
        ) : null}
      </div>

      {isOpen ? null : (
        <button ref={buttonRef} type="button" className="map-open" onClick={toggle}>
          <PanelOpenIcon size={18} />
          <span className="map-open-title">{title}</span>
          <span className="sr-only">{tx(", paneli aç", ", show panel")}</span>
        </button>
      )}

      <div
        ref={paneRef}
        className="map-pane"
        data-closed={isOpen ? undefined : "true"}
        inert={!isOpen}
        onPointerOver={(event) => {
          if (event.pointerType !== "touch") {
            onPoint(keyAt(event.target));
          }
        }}
        onPointerLeave={() => onPoint(null)}
        onFocus={(event) => onPoint(keyAt(event.target))}
        onBlur={() => onPoint(null)}
      >
        {canClose && isOpen ? (
          <div className="pane-tools">
            <button
              ref={buttonRef}
              type="button"
              className="pane-close"
              aria-label={tx("Paneli kapat", "Hide panel")}
              title={tx("Paneli kapat", "Hide panel")}
              onClick={toggle}
            >
              <PanelCloseIcon size={18} />
            </button>
          </div>
        ) : null}
        {children}
      </div>
    </div>
  );
}
