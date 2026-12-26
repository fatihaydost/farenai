import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { useMapPanel } from "../hooks/useMapPanel";
import { useLocale } from "../i18n";
import { lightRows, rowsOf, scrollToRow } from "../lib/mapLink";
import type { RadarMark } from "../lib/radarMarks";
import { createRadarScene, type RadarBand, type RadarScene } from "../lib/radarScene";
import { MapLayout } from "./MapLayout";

export interface RecordMapProps {
  readonly title: string;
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
export function RecordMap({
  title,
  marks,
  bands,
  isRunning,
  onShowRecords,
  children,
}: RecordMapProps) {
  const { tx } = useLocale();
  const panel = useMapPanel();
  const [isTurned, setIsTurned] = useState(false);
  const stageRef = useRef<HTMLDivElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const paneRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<RadarScene | null>(null);
  const showRef = useRef(onShowRecords);
  showRef.current = () => {
    if (!panel.isOpen) {
      panel.setOpen(true);
    }
    onShowRecords();
  };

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
        if (row !== undefined) {
          scrollToRow(pane, row, calm ? "auto" : "smooth");
        }
        lightRows(pane, key);
      });
    };
    const scene = createRadarScene(stageRef.current, hostRef.current, reveal, {
      pane,
      onHover: (key) => lightRows(pane, key),
      onTurned: setIsTurned,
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

  const pointAt = useCallback((key: string | null) => sceneRef.current?.setPointed(key), []);
  const fit = useCallback(() => sceneRef.current?.fit(), []);
  const resetView = useCallback(() => sceneRef.current?.resetView(), []);

  return (
    <MapLayout
      title={title}
      panel={panel}
      stageRef={stageRef}
      hostRef={hostRef}
      paneRef={paneRef}
      onPoint={pointAt}
      onFit={fit}
      isTurned={isTurned}
      onResetView={resetView}
    >
      {children}
    </MapLayout>
  );
}
