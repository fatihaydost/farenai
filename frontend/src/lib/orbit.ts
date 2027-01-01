/**
 * Turning a drawing by hand. While the pointer is down the view follows it one to one; once it
 * lifts, momentum finishes the move. A new press catches the drawing at any moment.
 *
 * The scene stays in charge of its own loop: it reads `yaw` and `pitch`, and calls `step` per frame.
 */
export interface OrbitOptions {
  /** Drawn radius in pixels: the near edge moves as far as the pointer does. */
  readonly radius: () => number;
  /** Limits of `pitch` in radians, measured from the resting view. */
  readonly minPitch: number;
  readonly maxPitch: number;
  /** Reduced motion: the hand still turns the view, nothing moves on its own. */
  readonly isCalm: () => boolean;
  readonly onStart: () => void;
  /** The view changed outside of a frame; scenes that stand still draw here. */
  readonly onChange: () => void;
  readonly onTurned: (isTurned: boolean) => void;
}

export interface Orbit {
  readonly yaw: number;
  readonly pitch: number;
  /** A drag or its momentum is under way. */
  readonly isMoving: boolean;
  /** The press that just ended was a drag, so its click means nothing. */
  readonly wasDrag: boolean;
  /** Moves on by some seconds; true while the view changes. */
  step(seconds: number): boolean;
  reset(): void;
  destroy(): void;
}

const TAU = Math.PI * 2;
/** Pixels before a press counts as a drag. */
const SLOP = 4;
/** The most a limit gives way, in radians, however far the pointer goes: the view can never flip. */
export const MAX_GIVE = 0.05;
const SAMPLE_MS = 90;
const YAW_FRICTION = 2.8;
const PITCH_FRICTION = 5;
const RETURN_RATE = 13;
const RESET_RATE = 8;
const MAX_SPEED = 7;
const REST = 0.004;

interface Sample {
  readonly at: number;
  readonly x: number;
  readonly y: number;
}

export function createOrbit(stage: HTMLElement, options: OrbitOptions): Orbit {
  const { minPitch, maxPitch } = options;
  let yaw = 0;
  let pitch = 0;
  let yawSpeed = 0;
  let pitchSpeed = 0;
  let pointer: number | null = null;
  let dragging = false;
  let wasDrag = false;
  let resetting = false;
  let changed = false;
  let turned = false;
  let start: Sample = { at: 0, x: 0, y: 0 };
  let startYaw = 0;
  let startPitch = 0;
  let samples: Sample[] = [];

  const clamp = (value: number): number => Math.min(maxPitch, Math.max(minPitch, value));
  /** Gives less and less past a limit and stops short of `MAX_GIVE`. */
  const resist = (value: number): number => {
    const inside = clamp(value);
    const over = Math.abs(value - inside);
    return inside + Math.sign(value - inside) * ((MAX_GIVE * over) / (MAX_GIVE * 4 + over));
  };

  function report(): void {
    const next = Math.abs(yaw) > 0.02 || Math.abs(pitch) > 0.02;
    if (next !== turned) {
      turned = next;
      options.onTurned(next);
    }
  }

  function changeNow(): void {
    changed = true;
    report();
    options.onChange();
  }

  const handleDown = (event: PointerEvent): void => {
    if (pointer !== null || event.button !== 0) {
      return;
    }
    pointer = event.pointerId;
    wasDrag = false;
    resetting = false;
    yawSpeed = 0;
    pitchSpeed = 0;
    start = { at: event.timeStamp, x: event.clientX, y: event.clientY };
    samples = [start];
  };

  const handleMove = (event: PointerEvent): void => {
    if (event.pointerId !== pointer) {
      return;
    }
    if (!dragging) {
      if (Math.hypot(event.clientX - start.x, event.clientY - start.y) < SLOP) {
        return;
      }
      dragging = true;
      wasDrag = true;
      // Starting from here keeps the first frame of the drag from jumping by the slop.
      start = { at: event.timeStamp, x: event.clientX, y: event.clientY };
      startYaw = yaw;
      startPitch = pitch;
      stage.setPointerCapture?.(event.pointerId);
      stage.classList.add("is-dragging");
      options.onStart();
    }
    samples = [
      ...samples.filter((sample) => event.timeStamp - sample.at < SAMPLE_MS),
      { at: event.timeStamp, x: event.clientX, y: event.clientY },
    ];
    const radius = Math.max(1, options.radius());
    yaw = startYaw - (event.clientX - start.x) / radius;
    // A finger moves the page up and down, so it only turns the drawing sideways.
    if (event.pointerType !== "touch") {
      pitch = resist(startPitch + (event.clientY - start.y) / radius);
    }
    changeNow();
  };

  const handleEnd = (event: PointerEvent): void => {
    if (event.pointerId !== pointer) {
      return;
    }
    pointer = null;
    if (!dragging) {
      return;
    }
    dragging = false;
    stage.classList.remove("is-dragging");
    const first = samples.find((sample) => event.timeStamp - sample.at < SAMPLE_MS);
    const last = samples.at(-1);
    if (options.isCalm()) {
      pitch = clamp(pitch);
    } else if (
      event.type === "pointerup" &&
      first !== undefined &&
      last !== undefined &&
      last.at > first.at
    ) {
      const seconds = (last.at - first.at) / 1000;
      const radius = Math.max(1, options.radius());
      const limit = (speed: number): number => Math.min(MAX_SPEED, Math.max(-MAX_SPEED, speed));
      yawSpeed = limit(-(last.x - first.x) / radius / seconds);
      pitchSpeed =
        event.pointerType === "touch" ? 0 : limit((last.y - first.y) / radius / seconds);
    }
    changeNow();
  };

  const cancelGesture = (): void => {
    if (pointer === null && !dragging) {
      return;
    }
    const held = pointer;
    pointer = null;
    const wasDragging = dragging;
    dragging = false;
    samples = [];
    stage.classList.remove("is-dragging");
    if (held !== null) {
      try {
        if (stage.hasPointerCapture?.(held)) {
          stage.releasePointerCapture(held);
        }
      } catch {
        // Capture may already have been released by the browser.
      }
    }
    if (wasDragging) {
      if (options.isCalm()) {
        pitch = clamp(pitch);
      }
      changeNow();
    }
  };

  const handleLostCapture = (event: PointerEvent): void => {
    if (event.pointerId === pointer) {
      cancelGesture();
    }
  };

  stage.addEventListener("pointerdown", handleDown);
  stage.addEventListener("pointermove", handleMove);
  stage.addEventListener("pointerup", handleEnd);
  stage.addEventListener("pointercancel", handleEnd);
  stage.addEventListener("lostpointercapture", handleLostCapture);
  window.addEventListener("blur", cancelGesture);

  return {
    get yaw() {
      return yaw;
    },
    get pitch() {
      return pitch;
    },
    get isMoving() {
      return dragging || resetting || yawSpeed !== 0 || pitchSpeed !== 0 || pitch !== clamp(pitch);
    },
    get wasDrag() {
      return wasDrag;
    },
    step(seconds) {
      let moved = changed;
      changed = false;
      if (dragging) {
        return moved;
      }
      if (resetting) {
        const rest = Math.exp(-seconds * RESET_RATE);
        yaw *= rest;
        pitch *= rest;
        if (Math.abs(yaw) < REST && Math.abs(pitch) < REST) {
          yaw = 0;
          pitch = 0;
          resetting = false;
        }
        moved = true;
      } else {
        if (yawSpeed !== 0) {
          yaw += yawSpeed * seconds;
          yawSpeed *= Math.exp(-seconds * YAW_FRICTION);
          yawSpeed = Math.abs(yawSpeed) < 0.02 ? 0 : yawSpeed;
          moved = true;
        }
        const inside = clamp(pitch);
        if (pitch !== inside) {
          // Past a limit the way back is quick, whatever speed was left.
          pitchSpeed = 0;
          pitch = inside + (pitch - inside) * Math.exp(-seconds * RETURN_RATE);
          pitch = Math.abs(pitch - inside) < REST ? inside : pitch;
          moved = true;
        } else if (pitchSpeed !== 0) {
          const next = pitch + pitchSpeed * seconds;
          pitch = clamp(next);
          // Momentum ends at a limit; only a hand can lean on it.
          pitchSpeed = pitch === next ? pitchSpeed * Math.exp(-seconds * PITCH_FRICTION) : 0;
          pitchSpeed = Math.abs(pitchSpeed) < 0.02 ? 0 : pitchSpeed;
          moved = true;
        }
      }
      if (moved) {
        report();
      }
      return moved;
    },
    reset() {
      yawSpeed = 0;
      pitchSpeed = 0;
      // The short way round, however often it was turned.
      yaw -= Math.round(yaw / TAU) * TAU;
      resetting = !options.isCalm();
      if (!resetting) {
        yaw = 0;
        pitch = 0;
      }
      changeNow();
    },
    destroy() {
      cancelGesture();
      stage.removeEventListener("pointerdown", handleDown);
      stage.removeEventListener("pointermove", handleMove);
      stage.removeEventListener("pointerup", handleEnd);
      stage.removeEventListener("pointercancel", handleEnd);
      stage.removeEventListener("lostpointercapture", handleLostCapture);
      window.removeEventListener("blur", cancelGesture);
    },
  };
}
