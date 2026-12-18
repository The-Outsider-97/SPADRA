/** Modeller's viewport arithmetic with no DOM: bodies placed in the world, the camera that frames them, the nearest face under a pixel, and flat shading. Kept
 *  separate so it is tested on its own (tests_ts/modeller_scene.test.ts). The server sends each body's triangles in the body's own coordinates and the object's
 *  4x4 matrix (row-major, translation in the last column); nothing here edits geometry. */
import { cameraMatrices, HOME_VIEW, rayThrough, rayTriangle, transform, type Camera, type Mat4, type Pt3, type Ray } from "./math3d.js";
import type { MdBody, MdObject, MdScene } from "./modeller_api.js";

export interface PlacedBody { id: string; object: string; name: string; visible: boolean; world: Float64Array; indices: Uint32Array; triFaces: Uint32Array; faceIds: string[]; vertexIds: string[]; matrix: readonly number[]; edges: Uint32Array; bounds: [Pt3, Pt3] | null; objectVisible: boolean; colour?: [number, number, number] | null }

/** ``#rrggbb`` (as a material's colour arrives from the server) as 0..1 red, green and blue; anything else is null so the viewer falls back to its own palette. */
export function parseHexColour(text: string | null | undefined): [number, number, number] | null {
  if (typeof text !== "string" || !/^#[0-9a-fA-F]{6}$/.test(text)) return null;
  return [parseInt(text.slice(1, 3), 16) / 255, parseInt(text.slice(3, 5), 16) / 255, parseInt(text.slice(5, 7), 16) / 255];
}

/** Apply a row-major 4x4 (as the server flattens it) to a point. */
export function applyRowMajor(m: readonly number[], p: Pt3): Pt3 {
  const g = (i: number): number => m[i] ?? 0;
  return [g(0) * p[0] + g(1) * p[1] + g(2) * p[2] + g(3), g(4) * p[0] + g(5) * p[1] + g(6) * p[2] + g(7), g(8) * p[0] + g(9) * p[1] + g(10) * p[2] + g(11)];
}

/** Every body with its vertices moved into the world and its bounds recomputed from them (the server's bounds are in body coordinates). */
export function placeBodies(scene: MdScene): PlacedBody[] {
  const objects = new Map<string, MdObject>(scene.objects.map((o) => [o.id, o]));
  const out: PlacedBody[] = [];
  for (const b of scene.bodies) {
    const o = objects.get(b.object);
    const pos = b.positions ?? [];
    const world = new Float64Array(pos.length);
    let lo: Pt3 = [Infinity, Infinity, Infinity], hi: Pt3 = [-Infinity, -Infinity, -Infinity];
    for (let i = 0; i + 2 < pos.length; i += 3) {
      const p = o ? applyRowMajor(o.matrix, [pos[i]!, pos[i + 1]!, pos[i + 2]!]) : [pos[i]!, pos[i + 1]!, pos[i + 2]!] as Pt3;
      world[i] = p[0]; world[i + 1] = p[1]; world[i + 2] = p[2];
      lo = [Math.min(lo[0], p[0]), Math.min(lo[1], p[1]), Math.min(lo[2], p[2])]; hi = [Math.max(hi[0], p[0]), Math.max(hi[1], p[1]), Math.max(hi[2], p[2])];
    }
    out.push({ id: b.id, object: b.object, name: b.name, visible: b.visible, world, indices: Uint32Array.from(b.indices ?? []), triFaces: Uint32Array.from(b.tri_faces ?? []), faceIds: b.face_ids ?? [], vertexIds: b.vertex_ids ?? [], matrix: o?.matrix ?? [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0],
      edges: Uint32Array.from(b.edges ?? []), bounds: pos.length ? [lo, hi] : null, objectVisible: o?.visible ?? true, colour: parseHexColour(b.colour ?? o?.colour) });
  }
  return out;
}

export function sceneBounds(bodies: readonly PlacedBody[]): [Pt3, Pt3] | null {
  let lo: Pt3 = [Infinity, Infinity, Infinity], hi: Pt3 = [-Infinity, -Infinity, -Infinity], any = false;
  for (const b of bodies) {
    if (!b.bounds || !b.visible || !b.objectVisible) continue;
    any = true;
    lo = [Math.min(lo[0], b.bounds[0][0]), Math.min(lo[1], b.bounds[0][1]), Math.min(lo[2], b.bounds[0][2])];
    hi = [Math.max(hi[0], b.bounds[1][0]), Math.max(hi[1], b.bounds[1][1]), Math.max(hi[2], b.bounds[1][2])];
  }
  return any ? [lo, hi] : null;
}

/** A camera that sees the whole box in an isometric view. An empty scene gets a camera looking at a 10-unit box so the first object is not off screen. */
export function frameCamera(bounds: [Pt3, Pt3] | null, ortho = false): Camera {
  const [lo, hi] = bounds ?? [[-5, -5, 0], [5, 5, 5]] as [Pt3, Pt3];
  const centre: Pt3 = [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2];
  const radius = Math.max(Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2, 1e-6);
  return { yaw: HOME_VIEW.yaw, pitch: HOME_VIEW.pitch, distance: radius / Math.tan(Math.PI / 8) * 1.1, target: centre, ortho };
}

export const extentOf = (bounds: [Pt3, Pt3] | null): number => bounds ? Math.hypot(bounds[1][0] - bounds[0][0], bounds[1][1] - bounds[0][1], bounds[1][2] - bounds[0][2]) : 10;

export interface Projected { x: number; y: number; depth: number; ok: boolean }

/** Pixel position of every vertex of a body (``ok`` false behind the eye). */
export function projectBody(b: PlacedBody, viewProjection: Mat4, width: number, height: number): Projected[] {
  const out: Projected[] = [];
  for (let i = 0; i + 2 < b.world.length; i += 3) {
    const [x, y, z, w] = transform(viewProjection, [b.world[i]!, b.world[i + 1]!, b.world[i + 2]!]);
    if (w <= 1e-9) { out.push({ x: 0, y: 0, depth: Infinity, ok: false }); continue; }
    out.push({ x: (x / w * 0.5 + 0.5) * width, y: (1 - (y / w * 0.5 + 0.5)) * height, depth: z / w, ok: true });
  }
  return out;
}

/** Brightness 0.25–1 for a triangle from its normal and a light that sits above the viewer's left shoulder; two-sided, so an open surface seen from behind is not black. */
export function shade(a: Pt3, b: Pt3, c: Pt3, light: Pt3 = [-0.4, -0.5, 0.77]): number {
  const e1: Pt3 = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], e2: Pt3 = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
  const n: Pt3 = [e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0]];
  const l = Math.hypot(n[0], n[1], n[2]); if (l < 1e-18) return 0.25;
  const ll = Math.hypot(light[0], light[1], light[2]);
  return 0.25 + 0.75 * Math.abs((n[0] * light[0] + n[1] * light[1] + n[2] * light[2]) / (l * ll));
}

export interface FaceHit { body: string; face: string; distance: number; point: Pt3 }

/** The face nearest the eye along the ray through a pixel, or null. Hidden bodies cannot be hit. */
export function pickFace(bodies: readonly PlacedBody[], camera: Camera, width: number, height: number, px: number, py: number, extent: number): FaceHit | null {
  const vp = cameraMatrices(camera, width, height, extent).viewProjection;
  const ray: Ray | null = rayThrough(vp, (px / width) * 2 - 1, 1 - (py / height) * 2);
  if (!ray) return null;
  let best: FaceHit | null = null;
  for (const b of bodies) {
    if (!b.visible || !b.objectVisible) continue;
    const w = b.world;
    for (let t = 0; t + 2 < b.indices.length; t += 3) {
      const i = b.indices[t]! * 3, j = b.indices[t + 1]! * 3, k = b.indices[t + 2]! * 3;
      const d = rayTriangle(ray, [w[i]!, w[i + 1]!, w[i + 2]!], [w[j]!, w[j + 1]!, w[j + 2]!], [w[k]!, w[k + 1]!, w[k + 2]!]);
      if (d !== null && (!best || d < best.distance)) best = { body: b.id, face: b.faceIds[b.triFaces[t / 3]!] ?? "", distance: d, point: [ray.origin[0] + ray.dir[0] * d, ray.origin[1] + ray.dir[1] * d, ray.origin[2] + ray.dir[2] * d] };
    }
  }
  return best;
}

/** A length in the model's unit written for a person: "12.5 m" for metres-sized values in mm, otherwise the unit as it is. */
export function formatLength(value: number, unit: string): string {
  if (!Number.isFinite(value)) return "—";
  const trim = (n: number): string => String(+n.toPrecision(6));
  if (Math.abs(value) < 1e-9) return `0 ${unit}`;                        // rounding residue from a transform, not a length
  if (unit === "mm" && Math.abs(value) >= 10000) return `${trim(value / 1000)} m`;
  return `${trim(value)} ${unit}`;
}

/** The one-line description of a body's state for the status bar and the Check panel. */
export function bodySummary(b: MdBody): string {
  const r = b.report; if (!r) return b.name;
  const cls = ({ closed_solid: "closed solid", open_surface: "open surface" } as Record<string, string>)[r.class ?? ""] ?? (r.class ?? "unchecked");
  return `${b.name}: ${cls}${r.volume != null && r.class === "closed_solid" ? `, volume ${+r.volume.toPrecision(6)}` : ""}${b.exact ? "" : ", approximated"}`;
}
