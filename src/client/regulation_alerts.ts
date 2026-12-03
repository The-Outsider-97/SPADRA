/** Derived viewport alerts: no model objects, no rule evaluation, no persistent display state. */
import type { Report } from "./regulation_ui.js";
import type { Pt3 } from "./types.js";
export type AlertKind = "verified_rule" | "screening";

/** An oriented box: a rectangle in the plan turned by `u`, extruded over `z`. It follows the element's own direction instead of the world axes. */
export interface AlertBox {
  centre: Pt3;
  /** Unit direction of the box's first plan axis; the second is `u` turned a quarter turn counter-clockwise. */
  u: [number, number];
  /** Half the size along `u`, along its quarter turn, and along Z (already including the padding). */
  half: Pt3;
  /** Axis-aligned bounds of the whole box, for cheap rejection. */
  lo: Pt3; hi: Pt3;
  triangles: number[]; edges: number[];
}

/** The one place the overlay look is set; both viewers read it, so changing it here changes 2D and 3D together.
 *  The requirement words the fill both as "25% opaque" and "25% transparent". This implements 25% opaque (alpha 0.25, so 75% see-through) in both views:
 *  a provisional reading that is documented and kept here so it can be changed without touching either viewer. */
export const ALERT_STYLE = {
  fillAlpha: 0.25,
  outlineAlpha: 0.95,
  /** The outline where the model is in front of it (3D). */
  hiddenAlpha: 0.7,
  colours: { verified_rule: "#ffd400", screening: "#c47b00" } as Record<AlertKind, string>,
  labels: { verified_rule: "Rule-checked flag", screening: "Unverified screening flag" } as Record<AlertKind, string>,
  hint: "click to inspect",
};

/** The fill opacity both viewers use, kept inside what still shows the model underneath. */
export function alertFillAlpha(): number {
  const a = ALERT_STYLE.fillAlpha;
  return Number.isFinite(a) ? Math.min(0.9, Math.max(0.02, a)) : 0.25;
}

export function regulationAlerts(report: Report | null, revision: number): Map<string, AlertKind> {
  const out = new Map<string, AlertKind>();
  if (!report || report.revision !== revision || report.state !== "ok" || !report.config.enabled) return out;
  for (const f of report.findings) {
    if (f.status !== "non_compliant" || !f.element || !Number.isFinite(f.value) || !Number.isFinite(f.limit)) continue;
    const kind = f.evidence_grade === "official" ? "verified_rule" : "screening";
    if (out.get(f.element) !== "verified_rule") out.set(f.element, kind);
  }
  return out;
}

export function alertColor(kind: AlertKind): string {
  return ALERT_STYLE.colours[kind];
}

type P2 = [number, number];

/** The convex hull of plan points (Andrew's monotone chain), counter-clockwise; fewer than three points come back as they are. */
function hull(points: readonly P2[]): P2[] {
  const pts = [...points].sort((a, b) => a[0] - b[0] || a[1] - b[1]).filter((p, i, all) => i === 0 || p[0] !== all[i - 1]![0] || p[1] !== all[i - 1]![1]);
  if (pts.length < 3) return pts;
  const cross = (o: P2, a: P2, b: P2): number => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const build = (list: P2[]): P2[] => {
    const out: P2[] = [];
    for (const p of list) {
      while (out.length >= 2 && cross(out[out.length - 2]!, out[out.length - 1]!, p) <= 0) out.pop();
      out.push(p);
    }
    out.pop();
    return out;
  };
  return [...build(pts), ...build([...pts].reverse())];
}

/** The direction (unit vector) of the smallest rectangle that holds the plan points. Ties go to the one nearest the world axes, so an axis-aligned element gets (1, 0). */
function bestDirection(points: readonly P2[]): P2 {
  const h = hull(points);
  const candidates: P2[] = [[1, 0]];
  for (let i = 0; i < h.length; i++) {
    const a = h[i]!, b = h[(i + 1) % h.length]!;
    const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
    if (len > 1e-12) candidates.push([(b[0] - a[0]) / len, (b[1] - a[1]) / len]);
  }
  let best: P2 = [1, 0], area = Infinity, turn = Infinity;
  for (const u of candidates) {
    let lo0 = Infinity, hi0 = -Infinity, lo1 = Infinity, hi1 = -Infinity;
    for (const p of points) {
      const s = p[0] * u[0] + p[1] * u[1], t = -p[0] * u[1] + p[1] * u[0];
      if (s < lo0) lo0 = s; if (s > hi0) hi0 = s; if (t < lo1) lo1 = t; if (t > hi1) hi1 = t;
    }
    const a = (hi0 - lo0) * (hi1 - lo1);
    let ang = Math.atan2(u[1], u[0]) % (Math.PI / 2);
    if (ang < 0) ang += Math.PI / 2;
    const off = Math.min(ang, Math.PI / 2 - ang);
    if (a < area - 1e-9 * Math.max(1, area) || (Math.abs(a - area) <= 1e-9 * Math.max(1, area) && off < turn - 1e-12)) { best = u; area = a; turn = off; }
  }
  return best;
}

/** The oriented box around rendered world-space vertices (Z up), not nominal dimensions; `pad` is added on every side. Null for no or invalid vertices. */
export function alertBox(verts: readonly Pt3[], pad = 0.005): AlertBox | null {
  if (!verts.length || !Number.isFinite(pad) || pad < 0) return null;
  for (const v of verts) if (v.length !== 3 || !v.every(Number.isFinite)) return null;
  const u = bestDirection(verts.map((v): P2 => [v[0], v[1]]));
  let lo0 = Infinity, hi0 = -Infinity, lo1 = Infinity, hi1 = -Infinity, loZ = Infinity, hiZ = -Infinity;
  for (const v of verts) {
    const s = v[0] * u[0] + v[1] * u[1], t = -v[0] * u[1] + v[1] * u[0];
    if (s < lo0) lo0 = s; if (s > hi0) hi0 = s; if (t < lo1) lo1 = t; if (t > hi1) hi1 = t;
    if (v[2] < loZ) loZ = v[2]; if (v[2] > hiZ) hiZ = v[2];
  }
  const s = (lo0 + hi0) / 2, t = (lo1 + hi1) / 2;
  const centre: Pt3 = [s * u[0] - t * u[1], s * u[1] + t * u[0], (loZ + hiZ) / 2];
  const half: Pt3 = [(hi0 - lo0) / 2 + pad, (hi1 - lo1) / 2 + pad, (hiZ - loZ) / 2 + pad];
  if (![...centre, ...half].every(Number.isFinite)) return null;
  const corner = (sx: number, sy: number, sz: number): Pt3 => {
    const a = sx * half[0], b = sy * half[1];
    return [centre[0] + a * u[0] - b * u[1], centre[1] + a * u[1] + b * u[0], centre[2] + sz * half[2]];
  };
  const p: Pt3[] = [corner(-1,-1,-1), corner(1,-1,-1), corner(1,1,-1), corner(-1,1,-1), corner(-1,-1,1), corner(1,-1,1), corner(1,1,1), corner(-1,1,1)];
  // Faces wound counter-clockwise seen from outside (u, its quarter turn and Z are right-handed), so back-face culling keeps only the near side.
  const faces = [[0,3,2,1],[4,5,6,7],[0,1,5,4],[1,2,6,5],[2,3,7,6],[3,0,4,7]];
  const triangles: number[] = [], edges: number[] = [];
  for (const [a,b,c,d] of faces) triangles.push(...p[a!]!,...p[b!]!,...p[c!]!,...p[a!]!,...p[c!]!,...p[d!]!);
  for (const [a,b] of [[0,1],[1,2],[2,3],[3,0],[4,5],[5,6],[6,7],[7,4],[0,4],[1,5],[2,6],[3,7]]) edges.push(...p[a!]!,...p[b!]!);
  const lo: Pt3 = [Math.min(...p.map(q => q[0])), Math.min(...p.map(q => q[1])), Math.min(...p.map(q => q[2]))];
  const hi: Pt3 = [Math.max(...p.map(q => q[0])), Math.max(...p.map(q => q[1])), Math.max(...p.map(q => q[2]))];
  return { centre, u, half, lo, hi, triangles, edges };
}

/** Ray/box slab intersection in the box's own frame, in the same world units as the existing model picker. Null for a miss or a box behind the ray. */
export function alertDistance(origin: Pt3, dir: Pt3, box: AlertBox): number | null {
  if (![...origin,...dir].every(Number.isFinite) || Math.hypot(...dir) < 1e-12) return null;
  const [ux, uy] = box.u;
  const rel = [origin[0] - box.centre[0], origin[1] - box.centre[1], origin[2] - box.centre[2]];
  const o: Pt3 = [rel[0]! * ux + rel[1]! * uy, -rel[0]! * uy + rel[1]! * ux, rel[2]!];
  const d: Pt3 = [dir[0] * ux + dir[1] * uy, -dir[0] * uy + dir[1] * ux, dir[2]];
  let enter = 0, exit = Infinity;
  for (const i of [0,1,2] as const) {
    const h = box.half[i];
    if (Math.abs(d[i]) < 1e-12) { if (o[i] < -h || o[i] > h) return null; continue; }
    const a = (-h - o[i]) / d[i], b = (h - o[i]) / d[i];
    enter = Math.max(enter, Math.min(a,b)); exit = Math.min(exit, Math.max(a,b));
    if (enter > exit) return null;
  }
  return Number.isFinite(enter) ? enter : null;
}
