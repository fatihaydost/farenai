import { useLayoutEffect, useRef, type ReactNode, type RefObject } from "react";

import type { MapPanel } from "../hooks/useMapPanel";
import { usePaneSplit } from "../hooks/usePaneSplit";
import { useLocale } from "../i18n";
import { keyAt } from "../lib/mapLink";
import { PanelCloseIcon, PanelOpenIcon, ResetViewIcon } from "./Icons";

export interface MapLayoutProps {
  readonly panel: MapPanel;
  readonly stageRef: RefObject<HTMLDivElement | null>;
  readonly hostRef: RefObject<HTMLDivElement | null>;
  readonly paneRef: RefObject<HTMLDivElement | null>;
  /** The row under the pointer or the focus, `null` when there is none. */
  readonly onPoint: (key: string | null) => void;
  /** The room for the drawing changed because its pane came or went. */
  readonly onFit: () => void;
  /** The drawing was turned by hand; a button brings its first view back. */
  readonly isTurned: boolean;
  readonly onResetView: () => void;
  /** Head of the right pane: its tabs, or the name of the drawing. */
  readonly sideHead?: ReactNode;
  /** What the right pane shows instead of the drawing. */
  readonly sideBody?: ReactNode;
  readonly isStageShown?: boolean;
  readonly children: ReactNode;
}

/**
 * The list on the left, a pane with the drawing on the right that can be put away. On a narrow
 * window the drawing stands above the list instead.
 */
export function MapLayout({
  panel,
  stageRef,
  hostRef,
  paneRef,
  onPoint,
  onFit,
  isTurned,
  onResetView,
  sideHead,
  sideBody,
  isStageShown = true,
  children,
}: MapLayoutProps) {
  const { tx } = useLocale();
  const { isOpen, canClose, setOpen } = panel;
  const rootRef = useRef<HTMLDivElement>(null);
  const { isDragging, lineProps } = usePaneSplit(rootRef);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const shownRef = useRef(`${isOpen}|${isStageShown}`);
  const keepFocusRef = useRef(false);

  useLayoutEffect(() => {
    const shown = `${isOpen}|${isStageShown}`;
    if (shownRef.current === shown) {
      return;
    }
    shownRef.current = shown;
    if (isOpen && isStageShown) {
      onFit();
    }
    // The pressed button is gone; its counterpart takes over so the keyboard keeps its place.
    if (keepFocusRef.current) {
      keepFocusRef.current = false;
      buttonRef.current?.focus({ preventScroll: true });
    }
  }, [isOpen, isStageShown, onFit]);

  const toggle = (): void => {
    keepFocusRef.current = true;
    setOpen(!isOpen);
  };
  const toggleLabel = isOpen
    ? tx("Yan paneli kapat", "Hide side panel")
    : tx("Yan paneli aç", "Show side panel");

  return (
    <div
      ref={rootRef}
      className="map"
      data-side={isOpen ? "open" : "closed"}
      data-dragging={isDragging ? "true" : undefined}
    >
      <div
        ref={paneRef}
        className="map-pane"
        onPointerOver={(event) => {
          if (event.pointerType !== "touch") {
            onPoint(keyAt(event.target));
          }
        }}
        onPointerLeave={() => onPoint(null)}
        onFocus={(event) => onPoint(keyAt(event.target))}
        onBlur={() => onPoint(null)}
      >
        {children}
      </div>

      {canClose && isOpen ? (
        <div
          {...lineProps}
          className="split-line"
          aria-label={tx("Panel genişliği", "Panel width")}
          title={tx("Sürükleyin; çift tıklayınca eski hâline döner", "Drag; double-click to reset")}
        />
      ) : null}

      <div className="map-side" hidden={!isOpen}>
        {canClose ? <div className="side-head">{sideHead}</div> : null}
        <div ref={stageRef} className="map-stage" hidden={!isStageShown}>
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
        {sideBody}
      </div>

      {canClose ? (
        <button
          key={String(isOpen)}
          ref={buttonRef}
          type="button"
          className="icon-button side-toggle"
          aria-label={toggleLabel}
          title={toggleLabel}
          onClick={toggle}
        >
          {isOpen ? <PanelCloseIcon size={18} /> : <PanelOpenIcon size={18} />}
        </button>
      ) : null}
    </div>
  );
}
