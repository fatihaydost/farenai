import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { useMapPanel } from "../hooks/useMapPanel";
import type { GroupNode } from "../lib/groupNodes";
import { createGroupScene, type GroupScene } from "../lib/groupScene";
import { lightRows } from "../lib/mapLink";
import { useLocale } from "../i18n";
import { MapLayout } from "./MapLayout";

export interface GroupMapProps {
  readonly nodes: readonly GroupNode[];
  readonly isRunning: boolean;
  readonly onSelectSource: (sourceId: string) => void;
  readonly children: ReactNode;
}

/**
 * Group page: a dome over the sources where a source page has the ground radar, so the two never
 * read as the same page. The panel lists the same sources as buttons; the drawing is decorative
 * (`aria-hidden`).
 */
export function GroupMap({
  nodes,
  isRunning,
  onSelectSource,
  children,
}: GroupMapProps) {
  const { tx } = useLocale();
  const panel = useMapPanel();
  const [isTurned, setIsTurned] = useState(false);
  const stageRef = useRef<HTMLDivElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const paneRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<GroupScene | null>(null);
  const openRef = useRef(onSelectSource);
  openRef.current = onSelectSource;

  useEffect(() => {
    const pane = paneRef.current;
    if (stageRef.current === null || hostRef.current === null || pane === null) {
      return;
    }
    const scene = createGroupScene(
      stageRef.current,
      hostRef.current,
      (key) => openRef.current(key),
      { pane, onHover: (key) => lightRows(pane, key), onTurned: setIsTurned },
    );
    sceneRef.current = scene;
    return () => {
      scene?.destroy();
      sceneRef.current = null;
    };
  }, []);

  useEffect(() => {
    sceneRef.current?.setNodes(nodes);
  }, [nodes]);

  useEffect(() => {
    sceneRef.current?.setRunning(isRunning);
  }, [isRunning]);

  const pointAt = useCallback((key: string | null) => sceneRef.current?.setPointed(key), []);
  const fit = useCallback(() => sceneRef.current?.fit(), []);
  const resetView = useCallback(() => sceneRef.current?.resetView(), []);

  return (
    <MapLayout
      panel={panel}
      stageRef={stageRef}
      hostRef={hostRef}
      paneRef={paneRef}
      onPoint={pointAt}
      onFit={fit}
      isTurned={isTurned}
      onResetView={resetView}
      sideHead={<span className="side-name">{tx("Grup haritası", "Group map")}</span>}
    >
      {children}
    </MapLayout>
  );
}
