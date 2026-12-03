/** Moving a selected element in the 3D view: which elements offer the move handle, and how a drag becomes a snapped offset in metres.
 *  Pure, so it is tested without a browser; ``view3d.ts`` supplies the pointer positions and sends the result as ``model.move``. */
import type { Pt3 } from "./types.js";

/** Element kinds that carry the move handle. The server stays the judge: an element that cannot be moved on its own (a gutter, an array, a panel made by a
 *  procedural group) answers with the reason, which is shown as it is. Doors and windows have their own elevation grip and are left out. */
export const MOVABLE: ReadonlySet<string> = new Set(["generic", "structural", "stair", "wall", "floor", "roof", "foundation", "curtainwall", "extrusion", "sweep"]);

export const canMove = (category: string): boolean => MOVABLE.has(category);

/** Metres to the nearest whole multiple of ``step`` (a step of 0 or less leaves the value alone). Integer multiples keep 3 steps exactly 0.3. */
export function snapStep(value: number, step: number | null): number {
  if (!step || !(step > 0)) return Math.round(value * 1e6) / 1e6 + 0;                   // + 0 turns a negative zero into 0
  return Math.round(Math.round(value / step) * step * 1e6) / 1e6 + 0;
}

/** The sideways offset from where the pointer first touched the ground plane to where it is now. ``step`` is the grid spacing in metres, or null when snapping is off. */
export function groundOffset(start: readonly [number, number], now: readonly [number, number], step: number | null): Pt3 {
  return [snapStep(now[0] - start[0], step), snapStep(now[1] - start[1], step), 0];
}

/** The up-and-down offset for a pointer that moved ``pixels`` up the screen (negative: down), given how many metres one pixel stands for at the element. */
export function liftOffset(pixels: number, metresPerPixel: number, step: number | null): Pt3 {
  return [0, 0, snapStep(pixels * metresPerPixel, step)];
}

export const isStill = (d: readonly number[]): boolean => d.every((v) => v === 0);

/** The words on the ghost box and the grip's tooltip, in millimetres, as the rest of the 3D view speaks. */
export function moveLabel(d: readonly number[]): string {
  const part = (v: number | undefined): string => `${Math.round((v ?? 0) * 1000)}`;
  return `Move ${part(d[0])}, ${part(d[1])}, ${part(d[2])} mm`;
}
