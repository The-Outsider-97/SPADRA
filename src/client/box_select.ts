/** What a selection box holds, for every view of the model: no DOM and no view of its own. The plan and section views give flat points, the 3D view gives points on the screen.
 *  One rule everywhere, the same as on sheets and in the Profiler: dragged to the right, the box takes what lies wholly inside it; dragged to the left, it takes what it touches.
 *  "Touches" is about outlines, so a floor that surrounds the whole box, or the wall behind the windows you box in an elevation, is not taken along. */
import type { Pt } from "./types.js";
import { transform, type Mat4, type Pt3 } from "./math3d.js";

export type Segment = readonly [Pt, Pt];
/** An element may have several shapes with the same id (a wall cut in pieces by its doors): it is inside when all of them are, and touched when one of them is. */
export interface BoxShape { id: string; segments: readonly Segment[] }

export const isCrossing = (from: Pt, to: Pt): boolean => to[0] < from[0];

/** The closed ring through ``points`` as segments; ``open`` leaves the last side out. */
export function ringSegments(points: readonly Pt[], open = false): Segment[] {
  const out: Segment[] = [];
  for (let i = 0; i + 1 < points.length; i++) out.push([points[i] as Pt, points[i + 1] as Pt]);
  if (!open && points.length > 2) out.push([points[points.length - 1] as Pt, points[0] as Pt]);
  return out;
}

/** Whether any part of the segment lies in the rectangle (Liang and Barsky's clipping). */
export function segmentInBox([a, b]: Segment, lo: Pt, hi: Pt): boolean {
  let t0 = 0, t1 = 1;
  for (const k of [0, 1] as const) {
    const d = b[k] - a[k];
    if (d === 0) { if (a[k] < lo[k] || a[k] > hi[k]) return false; continue; }
    const p = (lo[k] - a[k]) / d, q = (hi[k] - a[k]) / d;
    t0 = Math.max(t0, Math.min(p, q)); t1 = Math.min(t1, Math.max(p, q));
    if (t0 > t1) return false;
  }
  return true;
}

/** The ids the box from ``from`` to ``to`` selects, each once, in the order they were given. */
export function boxSelect(shapes: Iterable<BoxShape>, from: Pt, to: Pt): string[] {
  const lo: Pt = [Math.min(from[0], to[0]), Math.min(from[1], to[1])], hi: Pt = [Math.max(from[0], to[0]), Math.max(from[1], to[1])];
  const inside = (p: Pt): boolean => p[0] >= lo[0] && p[0] <= hi[0] && p[1] >= lo[1] && p[1] <= hi[1];
  const crossing = isCrossing(from, to), found = new Map<string, boolean>();
  for (const s of shapes) {
    if (!s.segments.length) continue;
    const hit = crossing ? s.segments.some((g) => segmentInBox(g, lo, hi)) : s.segments.every(([a, b]) => inside(a) && inside(b));
    const old = found.get(s.id);
    found.set(s.id, old === undefined ? hit : crossing ? old || hit : old && hit);
  }
  return [...found].filter(([, hit]) => hit).map(([id]) => id);
}

/** Lines in the model as the camera shows them, in pixels. What is behind the camera is cut off; ``whole`` is false when something was, because such an element cannot be wholly inside a box. */
export function onScreen(lines: Iterable<readonly [Pt3, Pt3]>, viewProjection: Mat4, width: number, height: number): { segments: Segment[]; whole: boolean } {
  const NEAR = 1e-6, segments: Segment[] = [];
  let whole = true;
  const pixel = (x: number, y: number, w: number): Pt => [((x / w + 1) / 2) * width, ((1 - y / w) / 2) * height];
  for (const [p, q] of lines) {
    let [ax, ay, , aw] = transform(viewProjection, p), [bx, by, , bw] = transform(viewProjection, q);
    if (aw <= NEAR || bw <= NEAR) whole = false;
    if (aw <= NEAR && bw <= NEAR) continue;
    if (aw <= NEAR) { const t = (NEAR - aw) / (bw - aw); ax += (bx - ax) * t; ay += (by - ay) * t; aw = NEAR; }
    else if (bw <= NEAR) { const t = (NEAR - bw) / (aw - bw); bx += (ax - bx) * t; by += (ay - by) * t; bw = NEAR; }
    segments.push([pixel(ax, ay, aw), pixel(bx, by, bw)]);
  }
  return { segments, whole };
}

/** The new selection: a plain box replaces the old one, Shift adds to it. */
export const combine = (current: readonly string[], found: readonly string[], add: boolean): string[] => (add ? [...new Set([...current, ...found])] : [...found]);

/** What the status bar says after a box. */
export function boxStatus(count: number, crossing: boolean): string {
  if (!count) return crossing ? "The box touches nothing." : "Nothing lies wholly inside the box. Drag to the left instead to take everything the box touches.";
  return `${count} ${count === 1 ? "element" : "elements"} selected. Shift+drag adds more, Esc clears.`;
}
