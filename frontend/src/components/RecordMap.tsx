import { useEffect, useRef, type ReactNode } from "react";

import { useLocale } from "../i18n";
import { keyAt, lightRows, rowsOf } from "../lib/mapLink";
import type { RadarMark } from "../lib/radarMarks";
import { createRadarScene, type RadarBand, type RadarScene } from "../lib/radarScene";

export interface RecordMapProps {
  readonly marks: readonly RadarMark[];
  readonly bands: readonly RadarBand[];
  readonly isRunning: boolean;
  /** Makes sure the list is the open tab before a record is looked up in it. */
  readonly onShowRecords: () => void;
  readonly children: ReactNode;
}

/**
 * Source page: the radar fills the page like a map and the records lie over it in a panel. A row
 * and its point are the same thing, so pointing at one lights the other.
 *
 * The drawing is decorative (`aria-hidden`); everything on it is also in the panel.
 */
export function RecordMap({ marks, bands, isRunning, onShowRecords, children }: RecordMapProps) {
  const { tx } = useLocale();
  const stageRef = useRef<HTMLDivElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const paneRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<RadarScene | null>(null);
  const showRef = useRef(onShowRecords);
  showRef.current = onShowRecords;

  const changedLabel = tx("Değişti", "Changed");
  const addedLabel = tx("Yeni", "New");
  const removedLabel = tx("Kalktı", "Removed");

  useEffect(() => {
    const pane = paneRef.current;
    if (stageRef.current === null || hostRef.current === null || pane === null) {
      return;
    }
    const reveal = (key: string): void => {
      showRef.current();
      // The list may have to be put on the page first.
      requestAnimationFrame(() => {
        const row = rowsOf(pane, key).find((item) => item.getClientRects().length > 0);
        const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        row?.scrollIntoView({ block: "center", behavior: calm ? "auto" : "smooth" });
        lightRows(pane, key);
      });
    };
    const scene = createRadarScene(stageRef.current, hostRef.current, reveal, {
      pane,
      onHover: (key) => lightRows(pane, key),
    });
    sceneRef.current = scene;
    return () => {
      scene?.destroy();
      sceneRef.current = null;
    };
  }, []);

  useEffect(() => {
    sceneRef.current?.setMarks(
      marks,
      { changed: changedLabel, added: addedLabel, removed: removedLabel },
      bands,
    );
  }, [marks, bands, changedLabel, addedLabel, removedLabel]);

  useEffect(() => {
    sceneRef.current?.setRunning(isRunning);
  }, [isRunning]);

  const pointAt = (target: EventTarget): void => {
    sceneRef.current?.setPointed(keyAt(target));
  };

  return (
    <div className="map">
      <div ref={stageRef} className="map-stage">
        <div ref={hostRef} className="stage-scene" aria-hidden="true" />
      </div>
      <div
        ref={paneRef}
        className="map-pane"
        onPointerOver={(event) => {
          if (event.pointerType !== "touch") {
            pointAt(event.target);
          }
        }}
        onPointerLeave={() => sceneRef.current?.setPointed(null)}
        onFocus={(event) => pointAt(event.target)}
        onBlur={() => sceneRef.current?.setPointed(null)}
      >
        {children}
      </div>
    </div>
  );
}
