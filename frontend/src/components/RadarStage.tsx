import { useEffect, useRef, useState, type ReactNode } from "react";

import { useLocale } from "../i18n";
import type { RadarMark } from "../lib/radarMarks";
import { createRadarScene, type RadarScene } from "../lib/radarScene";

export interface RadarStageProps {
  readonly marks: readonly RadarMark[];
  readonly isRunning: boolean;
  readonly children: ReactNode;
}

/**
 * Source page opening: the text stands on the radar. The drawing is decorative (`aria-hidden`);
 * where a canvas is not available the text simply stays on the plain band.
 */
export function RadarStage({ marks, isRunning, children }: RadarStageProps) {
  const { tx } = useLocale();
  const stageRef = useRef<HTMLDivElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<RadarScene | null>(null);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);

  const changedLabel = tx("Değişti", "Changed");
  const addedLabel = tx("Yeni", "New");
  const removedLabel = tx("Kalktı", "Removed");

  useEffect(() => {
    if (stageRef.current === null || hostRef.current === null) {
      return;
    }
    const scene = createRadarScene(stageRef.current, hostRef.current, (key) => {
      setSelectedKey((current) => (current === key ? null : key));
    });
    sceneRef.current = scene;
    return () => {
      scene?.destroy();
      sceneRef.current = null;
    };
  }, []);

  useEffect(() => {
    sceneRef.current?.setMarks(marks, {
      changed: changedLabel,
      added: addedLabel,
      removed: removedLabel,
    });
  }, [marks, changedLabel, addedLabel, removedLabel]);

  useEffect(() => {
    sceneRef.current?.setRunning(isRunning);
  }, [isRunning]);

  const selected = marks.find((mark) => mark.key === selectedKey) ?? null;
  const activeKey = selected?.key ?? null;
  useEffect(() => {
    sceneRef.current?.setSelected(activeKey);
  }, [activeKey]);

  return (
    <div
      ref={stageRef}
      className="page-head page-head--band stage"
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          setSelectedKey(null);
        }
      }}
    >
      <div ref={hostRef} className="stage-scene" aria-hidden="true" />
      <div className="stage-copy">{children}</div>
      {selected !== null ? (
        <div className="stage-detail" data-stage-detail={selected.key}>
          <strong>{selected.title}</strong>
          {selected.reason !== null ? <p>{selected.reason}</p> : null}
          {selected.url !== null ? (
            <a href={selected.url} target="_blank" rel="noopener noreferrer">
              {tx("Kaydı aç", "Open record")}
            </a>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
