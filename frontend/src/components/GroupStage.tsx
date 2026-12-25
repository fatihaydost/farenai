import { useEffect, useRef, type ReactNode } from "react";

import type { GroupNode } from "../lib/groupNodes";
import { createGroupScene, type GroupScene } from "../lib/groupScene";

export interface GroupStageProps {
  readonly nodes: readonly GroupNode[];
  readonly isRunning: boolean;
  readonly onSelectSource: (sourceId: string) => void;
  readonly children: ReactNode;
}

/**
 * Group page opening: a network of small radars around one centre, so it never reads as the
 * single radar of a source page. The drawing is decorative (`aria-hidden`); the same sources are
 * buttons in the list below it.
 */
export function GroupStage({ nodes, isRunning, onSelectSource, children }: GroupStageProps) {
  const stageRef = useRef<HTMLElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<GroupScene | null>(null);
  const openRef = useRef(onSelectSource);
  openRef.current = onSelectSource;

  useEffect(() => {
    if (stageRef.current === null || hostRef.current === null) {
      return;
    }
    const scene = createGroupScene(stageRef.current, hostRef.current, (key) =>
      openRef.current(key),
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

  return (
    <header ref={stageRef} className="page-head page-head--band stage stage--group radar-head">
      <div ref={hostRef} className="stage-scene" aria-hidden="true" />
      <div className="stage-copy">{children}</div>
    </header>
  );
}
