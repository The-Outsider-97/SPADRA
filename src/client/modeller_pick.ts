/** Selecting what the person points at: whole objects, or the vertices, edges and faces of a mesh, by clicking or by dragging a rectangle.
 *
 *  Nothing here knows about the DOM. The server sends a mesh as triangles plus the *logical* structure that matters to a person: ``face_ids`` (one per polygon, with
 *  ``tri_faces`` saying which polygon each triangle belongs to), ``vertex_ids`` and ``edges`` (the polygon edges, as pairs of vertex indices). A face is picked by
 *  the polygon, never by a render triangle; an edge by the polygon edge, never by a triangle diagonal; and a vertex or an edge that is hidden behind a nearer surface
 *  cannot be picked (a ray is cast through the point to find what is in front of it). A rectangle uses a depth map instead, so a thousand vertices cost one pass.
 *
 *  Edge ids are the server's: the two vertex ids in sorted order joined by "|". */
import { cameraMatrices, invert, rayTriangle, transform, type Camera, type Mat4, type Pt3, type Ray } from "./math3d.js";
import { depthMap, type RasterBody } from "./modeller_raster.js";
import type { PlacedBody } from "./modeller_scene.js";

import { boxSelect, isCrossing, segmentInBox, type BoxShape } from "./box_select.js";

export type SelectMode = "object" | "vertex" | "edge" | "face";
export const SELECT_MODES: readonly SelectMode[] = ["object", "vertex", "edge", "face"];
export const MODE_LABEL: Readonly<Record<SelectMode, string>> = { object: "Object", vertex: "Vertex", edge: "Edge", face: "Face" };
/** The keys that choose a level (with Alt, so typing in a field is never taken). */
export const MODE_KEY: Readonly<Record<SelectMode, string>> = { object: "0", vertex: "1", edge: "2", face: "3" };

export const edgeKey = (a: string, b: string): string => (a <= b ? `${a}|${b}` : `${b}|${a}`);

// ------------------------------------------------------------------------------------------------------------------ topology
export interface Topology {
  vertices: string[];
  faceVertices: Map<string, string[]>;
  /** The edges that bound each face (the polygon's outline, not the diagonals that triangulating it added). */
  faceEdges: Map<string, string[]>;
  edgeVertices: Map<string, [string, string]>;
  edgeFaces: Map<string, string[]>;
  vertexEdges: Map<string, string[]>;
  vertexFaces: Map<string, string[]>;
}
const cache = new WeakMap<PlacedBody, Topology>();

export function buildTopology(b: PlacedBody): Topology {
  const hit = cache.get(b); if (hit) return hit;
  const vid = (i: number): string => b.vertexIds[i] ?? `#${i}`;
  const logical = new Set<string>(), edgeVertices = new Map<string, [string, string]>();
  for (let e = 0; e + 1 < b.edges.length; e += 2) {
    const a = vid(b.edges[e]!), c = vid(b.edges[e + 1]!), k = edgeKey(a, c);
    logical.add(k); edgeVertices.set(k, a <= c ? [a, c] : [c, a]);
  }
  const fv = new Map<string, Set<string>>(), count = new Map<string, Map<string, number>>();
  for (let t = 0; t + 2 < b.indices.length; t += 3) {
    const face = b.faceIds[b.triFaces[t / 3]!]; if (face === undefined) continue;
    const ids = [vid(b.indices[t]!), vid(b.indices[t + 1]!), vid(b.indices[t + 2]!)];
    const set = fv.get(face) ?? new Set<string>(); ids.forEach((v) => set.add(v)); fv.set(face, set);
    const m = count.get(face) ?? new Map<string, number>(); count.set(face, m);
    for (let k = 0; k < 3; k++) { const key = edgeKey(ids[k]!, ids[(k + 1) % 3]!); m.set(key, (m.get(key) ?? 0) + 1); }
  }
  const faceVertices = new Map<string, string[]>(), faceEdges = new Map<string, string[]>(), edgeFaces = new Map<string, string[]>();
  const vertexEdges = new Map<string, string[]>(), vertexFaces = new Map<string, string[]>();
  const push = (m: Map<string, string[]>, k: string, v: string): void => { const l = m.get(k); if (l) { if (!l.includes(v)) l.push(v); } else m.set(k, [v]); };
  for (const [face, set] of fv) {
    faceVertices.set(face, [...set]); for (const v of set) push(vertexFaces, v, face);
    const edges: string[] = [];
    for (const [key, n] of count.get(face)!) if (n === 1 && (logical.size === 0 || logical.has(key))) { edges.push(key); push(edgeFaces, key, face); }
    faceEdges.set(face, edges);
  }
  for (const [key, [a, c]] of edgeVertices) { push(vertexEdges, a, key); push(vertexEdges, c, key); }
  const t: Topology = { vertices: [...b.vertexIds], faceVertices, faceEdges, edgeVertices, edgeFaces, vertexEdges, vertexFaces };
  cache.set(b, t);
  return t;
}

// ------------------------------------------------------------------------------------------------------------------ rays and projection
interface Caster { vp: Mat4; inv: Mat4 | null; ray(x: number, y: number): Ray | null }
function caster(camera: Camera, w: number, h: number, extent: number): Caster {
  const vp = cameraMatrices(camera, w, h, extent).viewProjection, inv = invert(vp);
  const ray = (x: number, y: number): Ray | null => {
    if (!inv) return null;
    const un = (z: number): Pt3 => { const [a, b, c, d] = transform(inv, [(x / w) * 2 - 1, 1 - (y / h) * 2, z]); const k = d === 0 ? 1 : d; return [a / k, b / k, c / k]; };
    const o = un(-1), f = un(1), dir: Pt3 = [f[0] - o[0], f[1] - o[1], f[2] - o[2]], l = Math.hypot(dir[0], dir[1], dir[2]) || 1;
    return { origin: o, dir: [dir[0] / l, dir[1] / l, dir[2] / l] };
  };
  return { vp, inv, ray };
}
interface Proj { x: number; y: number; w: number; ok: boolean }
const project = (vp: Mat4, p: Pt3, w: number, h: number): Proj => {
  const [x, y, z, cw] = transform(vp, p);
  if (cw <= 1e-9 || z + cw < 1e-6) return { x: 0, y: 0, w: cw, ok: false };
  return { x: (x / cw * 0.5 + 0.5) * w, y: (1 - (y / cw * 0.5 + 0.5)) * h, w: cw, ok: true };
};
const at = (b: PlacedBody, i: number): Pt3 => [b.world[i * 3]!, b.world[i * 3 + 1]!, b.world[i * 3 + 2]!];
const shown = (b: PlacedBody): boolean => b.visible && b.objectVisible;

/** Nearest triangle along a ray over every shown body: the body, the triangle's index in the body, and the distance along the ray. */
export function nearestTriangle(bodies: readonly PlacedBody[], ray: Ray): { body: PlacedBody; tri: number; distance: number } | null {
  let best: { body: PlacedBody; tri: number; distance: number } | null = null;
  for (const b of bodies) {
    if (!shown(b) || !rayHitsBounds(ray, b.bounds)) continue;
    for (let t = 0; t + 2 < b.indices.length; t += 3) {
      const d = rayTriangle(ray, at(b, b.indices[t]!), at(b, b.indices[t + 1]!), at(b, b.indices[t + 2]!));
      if (d !== null && (!best || d < best.distance)) best = { body: b, tri: t / 3, distance: d };
    }
  }
  return best;
}
function rayHitsBounds(ray: Ray, bounds: [Pt3, Pt3] | null): boolean {
  if (!bounds) return false;
  let t0 = -Infinity, t1 = Infinity;
  for (let k = 0; k < 3; k++) {
    const lo = bounds[0][k]! - 1e-6, hi = bounds[1][k]! + 1e-6, o = ray.origin[k]!, d = ray.dir[k]!;
    if (Math.abs(d) < 1e-15) { if (o < lo || o > hi) return false; continue; }
    let a = (lo - o) / d, c = (hi - o) / d; if (a > c) [a, c] = [c, a];
    t0 = Math.max(t0, a); t1 = Math.min(t1, c); if (t0 > t1) return false;
  }
  return true;
}

export interface PickHit { kind: SelectMode; body: string; object: string; id: string; point: Pt3; /** pixels from the pointer (0 for a face or an object) */ pixels: number }
export interface PickOptions { vertexRadius?: number; edgeRadius?: number; xray?: boolean }
const DEFAULT_RADIUS = { vertex: 10, edge: 7 };

/** Whether a world point is the first thing the eye sees along its own ray (nothing nearer in front of it). */
export function pointVisible(bodies: readonly PlacedBody[], c: Caster, camera: Camera, w: number, h: number, extent: number, p: Pt3): boolean {
  const pr = project(c.vp, p, w, h); if (!pr.ok) return false;
  const ray = c.ray(pr.x, pr.y); if (!ray) return false;
  const d = (p[0] - ray.origin[0]) * ray.dir[0] + (p[1] - ray.origin[1]) * ray.dir[1] + (p[2] - ray.origin[2]) * ray.dir[2];
  const hit = nearestTriangle(bodies, ray);
  void camera;
  return !hit || hit.distance >= d - Math.max(extent * 1e-4, 1e-9);
}

/** What a click at (x, y) selects at the given level, or null. */
export function pickAt(bodies: readonly PlacedBody[], camera: Camera, w: number, h: number, extent: number, x: number, y: number, mode: SelectMode, opt: PickOptions = {}): PickHit | null {
  const c = caster(camera, w, h, extent), ray = c.ray(x, y); if (!ray) return null;
  if (mode === "object" || mode === "face") {
    const hit = nearestTriangle(bodies, ray); if (!hit) return null;
    const point: Pt3 = [ray.origin[0] + ray.dir[0] * hit.distance, ray.origin[1] + ray.dir[1] * hit.distance, ray.origin[2] + ray.dir[2] * hit.distance];
    if (mode === "object") return { kind: "object", body: hit.body.id, object: hit.body.object, id: hit.body.object, point, pixels: 0 };
    const face = hit.body.faceIds[hit.body.triFaces[hit.tri]!]; if (face === undefined) return null;
    return { kind: "face", body: hit.body.id, object: hit.body.object, id: face, point, pixels: 0 };
  }
  let best: PickHit | null = null, bestScore = Infinity;
  const visible = (p: Pt3): boolean => opt.xray || pointVisible(bodies, c, camera, w, h, extent, p);
  if (mode === "vertex") {
    const r = opt.vertexRadius ?? DEFAULT_RADIUS.vertex;
    const near: Array<{ b: PlacedBody; i: number; d: number; p: Pt3 }> = [];
    for (const b of bodies) {
      if (!shown(b)) continue;
      for (let i = 0; i < b.vertexIds.length; i++) {
        const p = at(b, i), pr = project(c.vp, p, w, h); if (!pr.ok) continue;
        const d = Math.hypot(pr.x - x, pr.y - y); if (d <= r) near.push({ b, i, d, p });
      }
    }
    // points that fall on the same pixel (a box seen straight on has its top and bottom corners there) are tried nearest to the eye first
    const along = (p: Pt3): number => (p[0] - ray.origin[0]) * ray.dir[0] + (p[1] - ray.origin[1]) * ray.dir[1] + (p[2] - ray.origin[2]) * ray.dir[2];
    near.sort((a, q) => (Math.round(a.d * 4) - Math.round(q.d * 4)) || (along(a.p) - along(q.p)));
    for (const n of near) {
      if (!visible(n.p)) continue;
      if (n.d < bestScore) { bestScore = n.d; best = { kind: "vertex", body: n.b.id, object: n.b.object, id: n.b.vertexIds[n.i]!, point: n.p, pixels: n.d }; }
      break;
    }
    return best;
  }
  const r = opt.edgeRadius ?? DEFAULT_RADIUS.edge;
  const cand: Array<{ b: PlacedBody; a: number; z: number; d: number; t: number; pa: Proj; pb: Proj }> = [];
  for (const b of bodies) {
    if (!shown(b)) continue;
    for (let e = 0; e + 1 < b.edges.length; e += 2) {
      const ia = b.edges[e]!, ib = b.edges[e + 1]!, pa = project(c.vp, at(b, ia), w, h), pb = project(c.vp, at(b, ib), w, h);
      if (!pa.ok || !pb.ok) continue;
      const dx = pb.x - pa.x, dy = pb.y - pa.y, l2 = dx * dx + dy * dy;
      const s = l2 < 1e-12 ? 0 : Math.max(0, Math.min(1, ((x - pa.x) * dx + (y - pa.y) * dy) / l2));
      const d = Math.hypot(pa.x + dx * s - x, pa.y + dy * s - y);
      if (d <= r) cand.push({ b, a: ia, z: ib, d, t: s, pa, pb });
    }
  }
  const depthOf = (k: (typeof cand)[number]): number => { const A = at(k.b, k.a), Z = at(k.b, k.z), m: Pt3 = [(A[0] + Z[0]) / 2, (A[1] + Z[1]) / 2, (A[2] + Z[2]) / 2]; return (m[0] - ray.origin[0]) * ray.dir[0] + (m[1] - ray.origin[1]) * ray.dir[1] + (m[2] - ray.origin[2]) * ray.dir[2]; };
  cand.sort((a, q) => (Math.round(a.d * 4) - Math.round(q.d * 4)) || (depthOf(a) - depthOf(q)));
  for (const k of cand) {
    // the point on the edge itself: the screen-linear parameter carried back to the world line (perspective-correct)
    const tw = k.pa.w * k.t / (k.pb.w * (1 - k.t) + k.pa.w * k.t), A = at(k.b, k.a), Z = at(k.b, k.z);
    const p: Pt3 = [A[0] + (Z[0] - A[0]) * tw, A[1] + (Z[1] - A[1]) * tw, A[2] + (Z[2] - A[2]) * tw];
    if (!visible(p)) continue;
    best = { kind: "edge", body: k.b.id, object: k.b.object, id: edgeKey(k.b.vertexIds[k.a]!, k.b.vertexIds[k.z]!), point: p, pixels: k.d };
    break;
  }
  return best;
}

// ------------------------------------------------------------------------------------------------------------------ rectangle
export interface Rect { x0: number; y0: number; x1: number; y1: number }
export type Picked = Map<string, Set<string>>;                                   // body id -> ids at the selection level

const toRaster = (b: PlacedBody): RasterBody => ({ id: b.id, world: b.world, indices: b.indices, edges: b.edges, colour: [0.5, 0.5, 0.5], hidden: !shown(b) });

/** Window requires containment, crossing touches polygon outlines. X-ray bypasses component depth tests. */
export function pickRegion(bodies: readonly PlacedBody[], camera: Camera, w: number, h: number, extent: number, rect: Rect, mode: SelectMode, opt: { xray?: boolean } = {}): Picked {
  const out: Picked = new Map();
  const lo = { x: Math.min(rect.x0, rect.x1), y: Math.min(rect.y0, rect.y1) }, hi = { x: Math.max(rect.x0, rect.x1), y: Math.max(rect.y0, rect.y1) };
  const inside = (p: { x: number; y: number }): boolean => p.x >= lo.x && p.x <= hi.x && p.y >= lo.y && p.y <= hi.y;
  const vp = cameraMatrices(camera, w, h, extent).viewProjection;
  const shownBodies = bodies.filter(shown);
  const dm = opt.xray ? null : depthMap(shownBodies.map(toRaster), camera, w, h, extent);
  const see = (p: Pt3): boolean => !dm || dm.visible(p);
  const add = (b: PlacedBody, id: string): void => { const s = out.get(b.id) ?? new Set<string>(); s.add(id); out.set(b.id, s); };
  const from: [number, number] = [rect.x0, rect.y0], to: [number, number] = [rect.x1, rect.y1];
  const crossing = isCrossing(from, to);
  const touches = (a: Proj, b: Proj) => segmentInBox([[a.x,a.y],[b.x,b.y]], [lo.x,lo.y], [hi.x,hi.y]);
  const shapes: BoxShape[] = [];
  for (const b of shownBodies) {
    const pr = new Map<number, Proj>(); const P = (i: number): Proj => { let q = pr.get(i); if (!q) { q = project(vp, at(b, i), w, h); pr.set(i, q); } return q; };
    if (mode === "object") {
      const segments: [ [number, number], [number, number] ][] = [];
      for (let i = 0; i < b.edges.length; i += 2) {
        const a = P(b.edges[i]!), z = P(b.edges[i+1]!);
        if (a.ok && z.ok) segments.push([[a.x,a.y],[z.x,z.y]]);
      }
      shapes.push({ id:b.object, segments });
    } else if (mode === "vertex") {
      for (let i = 0; i < b.vertexIds.length; i++) { const p = P(i); if (p.ok && inside(p) && see(at(b, i))) add(b, b.vertexIds[i]!); }
    } else if (mode === "edge") {
      for (let e = 0; e + 1 < b.edges.length; e += 2) {
        const ia = b.edges[e]!, ib = b.edges[e + 1]!, pa = P(ia), pb = P(ib);
        if (!pa.ok || !pb.ok || !(crossing ? touches(pa,pb) : inside(pa) && inside(pb))) continue;
        const A = at(b, ia), Z = at(b, ib), mid: Pt3 = [(A[0] + Z[0]) / 2, (A[1] + Z[1]) / 2, (A[2] + Z[2]) / 2];
        if (see(mid)) add(b, edgeKey(b.vertexIds[ia]!, b.vertexIds[ib]!));
      }
    } else {
      const outside = new Set<string>(), seen = new Set<string>(), touched = new Set<string>();
      const topo = buildTopology(b);
      for (let t = 0; t + 2 < b.indices.length; t += 3) {
        const face = b.faceIds[b.triFaces[t / 3]!]; if (face === undefined) continue;
        const ia = b.indices[t]!, ib = b.indices[t + 1]!, ic = b.indices[t + 2]!;
        const pa = P(ia), pb = P(ib), pc = P(ic);
        if (!pa.ok || !pb.ok || !pc.ok) { outside.add(face); continue; }
        if (!inside(pa) || !inside(pb) || !inside(pc)) outside.add(face);
        if (crossing) {
          const hit = (i: number,j: number) => topo.edgeVertices.has(edgeKey(b.vertexIds[i]!,b.vertexIds[j]!)) && touches(P(i),P(j));
          if (hit(ia,ib) || hit(ib,ic) || hit(ic,ia)) touched.add(face);
        }
        const A = at(b, ia), B = at(b, ib), C = at(b, ic);
        if (see([(A[0] + B[0] + C[0]) / 3, (A[1] + B[1] + C[1]) / 3, (A[2] + B[2] + C[2]) / 3])) seen.add(face);
      }
      for (const face of seen) if (crossing ? touched.has(face) : !outside.has(face)) add(b, face);
    }
  }
  if (mode === "object") {
    const ids = new Set(boxSelect(shapes, from, to));
    for (const b of shownBodies) if (ids.delete(b.object)) add(b, b.object);
  }
  return out;
}

// ------------------------------------------------------------------------------------------------------------------ conversions
/** The selection carried to another level, the way a sub-object level change does: vertices to the edges and faces they completely contain, edges and faces to the
 *  vertices they touch, a face to its outline. From the object level nothing is carried (a level starts empty); to the object level the bodies involved are. */
export function convertSelection(picked: Picked, from: SelectMode, to: SelectMode, bodies: readonly PlacedBody[]): Picked {
  const out: Picked = new Map();
  if (from === to) { for (const [k, v] of picked) out.set(k, new Set(v)); return out; }
  if (from === "object") return out;
  const byId = new Map(bodies.map((b) => [b.id, b]));
  for (const [bodyId, ids] of picked) {
    const b = byId.get(bodyId); if (!b || ids.size === 0) continue;
    if (to === "object") { out.set(bodyId, new Set([b.object])); continue; }
    const t = buildTopology(b), res = new Set<string>();
    if (from === "vertex") {
      if (to === "edge") for (const [e, [a, c]] of t.edgeVertices) { if (ids.has(a) && ids.has(c)) res.add(e); }
      else for (const [f, vs] of t.faceVertices) { if (vs.length > 0 && vs.every((v) => ids.has(v))) res.add(f); }
    } else if (from === "edge") {
      if (to === "vertex") for (const e of ids) { const v = t.edgeVertices.get(e); if (v) { res.add(v[0]); res.add(v[1]); } }
      else for (const [f, es] of t.faceEdges) { if (es.length > 0 && es.every((e) => ids.has(e))) res.add(f); }
    } else {
      if (to === "vertex") for (const f of ids) for (const v of t.faceVertices.get(f) ?? []) res.add(v);
      else for (const f of ids) for (const e of t.faceEdges.get(f) ?? []) res.add(e);
    }
    if (res.size) out.set(bodyId, res);
  }
  return out;
}

/** The vertices an edit at this level moves: the vertices themselves, the ends of the edges, the corners of the faces. */
export function verticesOf(b: PlacedBody, mode: SelectMode, ids: ReadonlySet<string>): string[] {
  const t = buildTopology(b), out = new Set<string>();
  if (mode === "vertex") ids.forEach((v) => out.add(v));
  else if (mode === "edge") for (const e of ids) { const v = t.edgeVertices.get(e); if (v) { out.add(v[0]); out.add(v[1]); } }
  else if (mode === "face") for (const f of ids) for (const v of t.faceVertices.get(f) ?? []) out.add(v);
  return [...out];
}

/** The centre of the vertices an edit would move, in world coordinates (where a move starts from). */
export function centreOfSelection(b: PlacedBody, mode: SelectMode, ids: ReadonlySet<string>): Pt3 | null {
  const vs = new Set(verticesOf(b, mode, ids)); if (!vs.size) return null;
  let n = 0, sx = 0, sy = 0, sz = 0;
  b.vertexIds.forEach((v, i) => { if (vs.has(v)) { n++; sx += b.world[i * 3]!; sy += b.world[i * 3 + 1]!; sz += b.world[i * 3 + 2]!; } });
  return n ? [sx / n, sy / n, sz / n] : null;
}

/** A world-space displacement as the body's own: ``move_vertices`` works in the body's coordinates, and the object may be turned or scaled. */
export function worldDeltaToLocal(matrix: readonly number[], d: Pt3): Pt3 | null {
  const m = (i: number): number => matrix[i] ?? 0;
  const a = m(0), b = m(1), c = m(2), e = m(4), f = m(5), g = m(6), h = m(8), i = m(9), j = m(10);
  const det = a * (f * j - g * i) - b * (e * j - g * h) + c * (e * i - f * h);
  if (!Number.isFinite(det) || Math.abs(det) < 1e-12) return null;
  const inv = [(f * j - g * i), (c * i - b * j), (b * g - c * f), (g * h - e * j), (a * j - c * h), (c * e - a * g), (e * i - f * h), (b * h - a * i), (a * f - b * e)].map((x) => x / det);
  const out: Pt3 = [inv[0]! * d[0] + inv[1]! * d[1] + inv[2]! * d[2], inv[3]! * d[0] + inv[4]! * d[1] + inv[5]! * d[2], inv[6]! * d[0] + inv[7]! * d[1] + inv[8]! * d[2]];
  return out.map((x) => { const r = +x.toFixed(9); return r === 0 ? 0 : r; }) as Pt3;
}

export interface EditOp { op: string; args: Record<string, unknown> }
/** The operation that moves the selected sub-elements by a world displacement. */
export function moveOp(b: PlacedBody, mode: SelectMode, ids: ReadonlySet<string>, worldDelta: Pt3): EditOp | { problem: string } {
  const vs = verticesOf(b, mode, ids);
  if (!vs.length) return { problem: "Nothing is selected to move." };
  const local = worldDeltaToLocal(b.matrix, worldDelta);
  if (!local) return { problem: "This object is scaled flat, so a move cannot be carried into its own coordinates." };
  if (local.every((x) => x === 0)) return { problem: "The move is zero." };
  return { op: "move_vertices", args: { body: b.id, vertices: vs, delta: local } };
}

/** The operation that moves whole objects by a world displacement (one operation, so one undo step; the server carries it into a turned parent). */
export function moveObjectsOp(objects: Iterable<string>, worldDelta: Pt3): EditOp | { problem: string } {
  const ids = [...new Set(objects)];
  if (!ids.length) return { problem: "Nothing is selected to move." };
  const delta = worldDelta.map((x) => { const r = +x.toFixed(9); return r === 0 ? 0 : r; }) as Pt3;
  if (delta.every((x) => x === 0)) return { problem: "The move is zero." };
  return { op: "move_objects", args: { objects: ids, delta } };
}

/** A copy of the body's world vertices with every vertex moved by ``d`` (a whole object being carried), for the picture while the pointer drags. */
export function shiftedBody(b: PlacedBody, d: Pt3): Float64Array {
  const out = Float64Array.from(b.world);
  for (let i = 0; i + 2 < out.length; i += 3) { out[i] = out[i]! + d[0]; out[i + 1] = out[i + 1]! + d[1]; out[i + 2] = out[i + 2]! + d[2]; }
  return out;
}
/** A copy of the body's world vertices with the vertices an edit at this level moves displaced by ``d``, or null when none of this body's vertices moves. */
export function shiftedVertices(b: PlacedBody, mode: SelectMode, ids: ReadonlySet<string>, d: Pt3): Float64Array | null {
  const vs = new Set(verticesOf(b, mode, ids)); if (!vs.size) return null;
  const out = Float64Array.from(b.world);
  b.vertexIds.forEach((v, i) => { if (vs.has(v)) { out[i * 3] = out[i * 3]! + d[0]; out[i * 3 + 1] = out[i * 3 + 1]! + d[1]; out[i * 3 + 2] = out[i * 3 + 2]! + d[2]; } });
  return out;
}
/** The middle of the box around the bodies that belong to these objects, in world coordinates (where a move of whole objects starts from), or null. */
export function centreOfObjects(bodies: readonly PlacedBody[], objects: ReadonlySet<string>): Pt3 | null {
  let lo: Pt3 = [Infinity, Infinity, Infinity], hi: Pt3 = [-Infinity, -Infinity, -Infinity], any = false;
  for (const b of bodies) {
    if (!objects.has(b.object) || !b.bounds) continue;
    any = true; lo = [Math.min(lo[0], b.bounds[0][0]), Math.min(lo[1], b.bounds[0][1]), Math.min(lo[2], b.bounds[0][2])]; hi = [Math.max(hi[0], b.bounds[1][0]), Math.max(hi[1], b.bounds[1][1]), Math.max(hi[2], b.bounds[1][2])];
  }
  return any ? [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2] : null;
}

/** What the person can do to a selection at each level (every one is an operation the server has). */
export interface SubOp { op: string; label: string; key: "vertices" | "edges" | "faces"; needs?: Array<{ key: string; label: string; value: string }>; note?: string }
export const SUB_OPS: Readonly<Record<Exclude<SelectMode, "object">, readonly SubOp[]>> = {
  vertex: [{ op: "connect_vertices", label: "Connect vertices", key: "vertices" }, { op: "merge_vertices", label: "Merge", key: "vertices", note: "Weld the selected vertices into one" }],
  edge: [{ op: "split_edge", label: "Split edge", key: "edges" }, { op: "extrude_edges", label: "Extrude", key: "edges", needs: [{ key: "distance", label: "Distance", value: "100" }], note: "Pull new faces out of open edges" },
    { op: "bevel_edges", label: "Bevel", key: "edges", needs: [{ key: "size", label: "Size", value: "20" }] }],
  face: [{ op: "extrude_faces", label: "Extrude", key: "faces", needs: [{ key: "distance", label: "Distance", value: "100" }] },
    { op: "inset_faces", label: "Inset", key: "faces", needs: [{ key: "distance", label: "Distance", value: "50" }] },
    { op: "subdivide_faces", label: "Subdivide", key: "faces" }, { op: "flip_faces", label: "Flip", key: "faces" },
    { op: "detach_faces", label: "Detach", key: "faces" }, { op: "delete_faces", label: "Delete", key: "faces" }],
};

// ------------------------------------------------------------------------------------------------------------------ the selection
export type Combine = "replace" | "add" | "toggle" | "remove";

/** The current selection: one level, and the ids chosen at that level in each body. Changing the level carries the selection across (``convertSelection``). */
export class Selection {
  mode: SelectMode = "object";
  picked: Picked = new Map();
  /** The body edits apply to (the last one picked in). */
  active: string | null = null;

  setMode(mode: SelectMode, bodies: readonly PlacedBody[]): void {
    if (mode === this.mode) return;
    const carried = convertSelection(this.picked, this.mode, mode, bodies);
    this.mode = mode; this.picked = carried;
    if (this.active && mode !== "object" && !this.picked.has(this.active)) { /* the body stays the one being edited */ }
  }
  clear(): void { this.picked = new Map(); }
  count(): number { let n = 0; for (const s of this.picked.values()) n += s.size; return n; }
  has(body: string, id: string): boolean { return this.picked.get(body)?.has(id) ?? false; }
  ids(body: string): ReadonlySet<string> { return this.picked.get(body) ?? new Set(); }
  /** The objects picked at the Object level (empty at any other level). */
  objects(): Set<string> {
    const out = new Set<string>();
    if (this.mode === "object") for (const s of this.picked.values()) for (const o of s) out.add(o);
    return out;
  }

  apply(hit: { body: string; id: string } | null, how: Combine): void {
    if (!hit) { if (how === "replace") this.clear(); return; }
    this.active = hit.body;
    if (how === "replace") { this.picked = new Map([[hit.body, new Set([hit.id])]]); return; }
    const s = this.picked.get(hit.body) ?? new Set<string>();
    if (how === "add") s.add(hit.id); else if (how === "remove") s.delete(hit.id); else if (s.has(hit.id)) s.delete(hit.id); else s.add(hit.id);
    if (s.size) this.picked.set(hit.body, s); else this.picked.delete(hit.body);
  }
  applyRegion(region: Picked, how: Combine): void {
    if (how === "replace") this.picked = new Map();
    for (const [body, ids] of region) {
      this.active = body;
      const s = this.picked.get(body) ?? new Set<string>();
      for (const id of ids) { if (how === "remove") s.delete(id); else if (how === "toggle" && s.has(id)) s.delete(id); else s.add(id); }
      if (s.size) this.picked.set(body, s); else this.picked.delete(body);
    }
  }
  /** Drop what no longer exists after the model changed (an id the server removed). */
  prune(bodies: readonly PlacedBody[]): void {
    const byId = new Map(bodies.map((b) => [b.id, b]));
    for (const [id, set] of [...this.picked]) {
      const b = byId.get(id); if (!b || !shown(b)) { this.picked.delete(id); continue; }
      if (this.mode === "object") { if (!set.has(b.object)) this.picked.delete(id); continue; }
      const t = buildTopology(b), live = this.mode === "vertex" ? new Set(t.vertices) : this.mode === "edge" ? new Set(t.edgeVertices.keys()) : new Set(t.faceVertices.keys());
      for (const x of [...set]) if (!live.has(x)) set.delete(x);
      if (!set.size) this.picked.delete(id);
    }
    if (this.active && !byId.has(this.active)) this.active = null;
  }
  /** "3 faces selected" for the status bar. */
  describe(): string {
    const n = this.count(), noun = this.mode === "object" ? "object" : this.mode;
    return n === 0 ? `Nothing selected (${MODE_LABEL[this.mode]} level)` : `${n} ${noun}${n === 1 ? "" : "s"} selected`;
  }
}
