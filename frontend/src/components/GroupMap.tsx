import { useEffect, useRef, type ReactNode } from "react";

import type { GroupNode } from "../lib/groupNodes";
import { createGroupScene, type GroupScene } from "../lib/groupScene";
import { keyAt, lightRows } from "../lib/mapLink";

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
export function GroupMap({ nodes, isRunning, onSelectSource, children }: GroupMapProps) {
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
      pane,
      (key) => lightRows(pane, key),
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

  const pointAt = (target: EventTarget): void => {
    sceneRef.current?.setPointed(keyAt(target));
  };

  return (
    <div className="map map--group">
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
