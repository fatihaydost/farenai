import { beforeEach, describe, expect, it, vi } from "vitest";

import { MAX_GIVE, createOrbit, type Orbit } from "./orbit";

let stage: HTMLElement;
let calm = false;
const onTurned = vi.fn();
const onStart = vi.fn();

function send(
  type: string,
  x: number,
  y: number,
  at: number,
  pointerType = "mouse",
  pointerId = 1,
): void {
  const event = new MouseEvent(type, { clientX: x, clientY: y, button: 0, bubbles: true });
  Object.defineProperties(event, {
    pointerId: { value: pointerId },
    pointerType: { value: pointerType },
    timeStamp: { value: at },
  });
  stage.dispatchEvent(event);
}

function make(): Orbit {
  return createOrbit(stage, {
    radius: () => 100,
    minPitch: -0.3,
    maxPitch: 0.5,
    isCalm: () => calm,
    onStart,
    onChange: () => {},
    onTurned,
  });
}

function settle(orbit: Orbit): void {
  for (let i = 0; i < 600 && orbit.isMoving; i += 1) {
    orbit.step(1 / 60);
  }
}

beforeEach(() => {
  stage = document.createElement("div");
  calm = false;
  onTurned.mockClear();
  onStart.mockClear();
});

describe("createOrbit", () => {
  it("leaves a press that hardly moves to the click", () => {
    const orbit = make();
    send("pointerdown", 0, 0, 0);
    send("pointermove", 2, 2, 10);
    send("pointerup", 2, 2, 20);
    expect(orbit.wasDrag).toBe(false);
    expect(orbit.yaw).toBe(0);
    expect(onStart).not.toHaveBeenCalled();
  });

  it("follows the pointer one to one and stops where a resting hand lets go", () => {
    const orbit = make();
    send("pointerdown", 0, 0, 0);
    send("pointermove", 10, 0, 10);
    send("pointermove", 60, 20, 30);
    expect(orbit.yaw).toBeCloseTo(-0.5);
    expect(orbit.pitch).toBeCloseTo(0.2);
    send("pointerup", 60, 20, 400);
    settle(orbit);
    expect(orbit.yaw).toBeCloseTo(-0.5);
    expect(orbit.wasDrag).toBe(true);
    expect(onTurned).toHaveBeenCalledWith(true);
  });

  it("carries on after a flick, and a new press catches it", () => {
    const orbit = make();
    send("pointerdown", 0, 0, 0);
    send("pointermove", 10, 0, 10);
    send("pointermove", 40, 0, 40);
    send("pointerup", 40, 0, 45);
    const released = orbit.yaw;
    orbit.step(0.1);
    expect(orbit.yaw).toBeLessThan(released);
    send("pointerdown", 0, 0, 200);
    const caught = orbit.yaw;
    orbit.step(0.1);
    expect(orbit.yaw).toBe(caught);
  });

  it("resists beyond the limit and returns to it", () => {
    const orbit = make();
    send("pointerdown", 0, 0, 0);
    send("pointermove", 0, 10, 10);
    send("pointermove", 0, 160, 30);
    expect(orbit.pitch).toBeGreaterThan(0.5);
    expect(orbit.pitch).toBeLessThan(0.5 + MAX_GIVE);
    send("pointerup", 0, 160, 400);
    settle(orbit);
    expect(orbit.pitch).toBe(0.5);
  });

  it("never goes past a limit by more than the give, however far or fast it is pulled", () => {
    const orbit = make();
    for (const y of [40_000, -40_000]) {
      send("pointerdown", 0, 0, 0);
      send("pointermove", 0, Math.sign(y) * 10, 10);
      send("pointermove", 0, y, 20);
      expect(orbit.pitch).toBeLessThan(0.5 + MAX_GIVE);
      expect(orbit.pitch).toBeGreaterThan(-0.3 - MAX_GIVE);
      send("pointerup", 0, y, 25);
      settle(orbit);
    }
    // A flick from the middle runs into the limit and stops there.
    orbit.reset();
    settle(orbit);
    send("pointerdown", 0, 0, 0);
    send("pointermove", 0, 10, 10);
    send("pointermove", 0, 40, 14);
    send("pointerup", 0, 40, 16);
    for (let i = 0; i < 40; i += 1) {
      orbit.step(0.05);
      expect(orbit.pitch).toBeLessThanOrEqual(0.5);
    }
  });

  it("goes back to the resting view the short way", () => {
    const orbit = make();
    send("pointerdown", 0, 0, 0);
    send("pointermove", 10, 0, 10);
    send("pointermove", 660, 0, 30);
    send("pointerup", 660, 0, 400);
    orbit.reset();
    expect(Math.abs(orbit.yaw)).toBeLessThan(Math.PI);
    settle(orbit);
    expect([orbit.yaw, orbit.pitch]).toEqual([0, 0]);
    expect(onTurned).toHaveBeenLastCalledWith(false);
  });

  it("only turns sideways under a finger and never drifts with reduced motion", () => {
    calm = true;
    const orbit = make();
    send("pointerdown", 0, 0, 0, "touch");
    send("pointermove", 10, 0, 10, "touch");
    send("pointermove", 40, 30, 40, "touch");
    send("pointerup", 40, 30, 45, "touch");
    expect(orbit.pitch).toBe(0);
    expect(orbit.isMoving).toBe(false);
  });

  it("ignores a second pointer mid-drag and recovers cleanly from lostpointercapture and window blur", () => {
    const orbit = make();
    send("pointerdown", 0, 0, 0, "touch", 1);
    send("pointermove", 10, 0, 10, "touch", 1);
    send("pointermove", 50, 0, 20, "touch", 1);
    const yawBeforeSecondFinger = orbit.yaw;

    // A second finger landing and moving must not hijack or cancel the first drag.
    send("pointerdown", 200, 0, 25, "touch", 2);
    send("pointermove", 320, 0, 30, "touch", 2);
    send("pointerup", 320, 0, 35, "touch", 2);
    expect(orbit.yaw).toBeCloseTo(yawBeforeSecondFinger);
    expect(stage.classList.contains("is-dragging")).toBe(true);

    // Losing capture ends the drag cleanly so the very next drag works.
    send("lostpointercapture", 50, 0, 40, "touch", 1);
    expect(stage.classList.contains("is-dragging")).toBe(false);

    send("pointerdown", 0, 0, 100, "mouse", 3);
    send("pointermove", 20, 0, 110, "mouse", 3);
    expect(stage.classList.contains("is-dragging")).toBe(true);

    // Window blur mid-drag clears dragging state and unlocks pointer tracking.
    window.dispatchEvent(new Event("blur"));
    expect(stage.classList.contains("is-dragging")).toBe(false);

    const yawAfterBlur = orbit.yaw;
    send("pointerdown", 0, 0, 200, "mouse", 4);
    send("pointermove", 10, 0, 210, "mouse", 4);
    send("pointermove", 35, 0, 220, "mouse", 4);
    send("pointerup", 35, 0, 260, "mouse", 4);
    expect(orbit.yaw).not.toBeCloseTo(yawAfterBlur);
    orbit.destroy();
  });
});
