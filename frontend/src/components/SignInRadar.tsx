import { useEffect, useRef } from "react";

import { useLocale } from "../i18n";
import type { RadarMark } from "../lib/radarMarks";
import { createRadarScene } from "../lib/radarScene";

/** The app's radar with made-up records, next to the password. Decorative and out of reach. */
export function SignInRadar() {
  const { tx } = useLocale();
  const stageRef = useRef<HTMLDivElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (stageRef.current === null || hostRef.current === null) {
      return;
    }
    const scene = createRadarScene(stageRef.current, hostRef.current, () => undefined);
    const mark = (index: number, rest: Partial<RadarMark> = {}): RadarMark => ({
      key: `example-${index}`,
      title: "",
      url: null,
      value: "",
      before: null,
      after: null,
      kind: null,
      weight: 0,
      reason: null,
      ...rest,
    });
    const quiet = Array.from({ length: 34 }, (_, index) => mark(index + 3));
    scene?.setMarks(
      [
        mark(0, {
          title: tx("Burs başvurusu", "Scholarship"),
          kind: "changed",
          before: tx("12 Ocak", "12 Jan"),
          after: tx("19 Ocak", "19 Jan"),
          weight: 1,
        }),
        ...quiet.slice(0, 12),
        mark(1, { title: tx("Sınav takvimi", "Exam dates"), kind: "new", weight: 0.9 }),
        ...quiet.slice(12, 22),
        mark(2, {
          title: tx("Kütüphane saati", "Library hours"),
          kind: "changed",
          before: "18:00",
          after: "22:00",
          weight: 0.8,
        }),
        ...quiet.slice(22),
      ],
      {
        changed: tx("Değişti", "Changed"),
        added: tx("Yeni", "New"),
        removed: tx("Kalktı", "Removed"),
      },
    );
    return () => scene?.destroy();
  }, [tx]);

  return (
    <div ref={stageRef} className="map-stage sign-in-stage" aria-hidden="true">
      <div ref={hostRef} className="stage-scene" />
    </div>
  );
}
