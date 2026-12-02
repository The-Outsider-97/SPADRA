/** Derived viewport alerts: no model objects, no rule evaluation, no persistent display state. */
import type { Report } from "./regulation_ui.js";
import type { Pt3 } from "./types.js";
export type AlertKind = "verified_rule" | "screening";
export interface AlertBox { lo: Pt3; hi: Pt3; triangles: number[]; edges: number[] }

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
  return kind === "verified_rule" ? "#ffd400" : "#c47b00";
}

/** Compute an enclosing box from rendered world-space vertices, not nominal dimensions. */
export function alertBox(verts: readonly Pt3[], pad = 0.005): AlertBox | null {
  if (!verts.length || !Number.isFinite(pad) || pad < 0) return null;
  const lo: Pt3 = [Infinity, Infinity, Infinity], hi: Pt3 = [-Infinity, -Infinity, -Infinity];
  for (const v of verts) {
    if (v.length !== 3 || !v.every(Number.isFinite)) return null;
    lo[0] = Math.min(lo[0], v[0]); lo[1] = Math.min(lo[1], v[1]); lo[2] = Math.min(lo[2], v[2]);
    hi[0] = Math.max(hi[0], v[0]); hi[1] = Math.max(hi[1], v[1]); hi[2] = Math.max(hi[2], v[2]);
  }
  lo[0] -= pad; lo[1] -= pad; lo[2] -= pad;
  hi[0] += pad; hi[1] += pad; hi[2] += pad;
  if (![...lo, ...hi].every(Number.isFinite)) return null;
  const [x,y,z] = lo, [X,Y,Z] = hi;
  const p: Pt3[] = [[x,y,z],[X,y,z],[X,Y,z],[x,Y,z],[x,y,Z],[X,y,Z],[X,Y,Z],[x,Y,Z]];
  const faces = [[0,3,2,1],[4,5,6,7],[0,1,5,4],[1,2,6,5],[2,3,7,6],[3,0,4,7]];
  const triangles: number[] = [], edges: number[] = [];
  for (const [a,b,c,d] of faces) triangles.push(...p[a!]!,...p[b!]!,...p[c!]!,...p[a!]!,...p[c!]!,...p[d!]!);
  for (const [a,b] of [[0,1],[1,2],[2,3],[3,0],[4,5],[5,6],[6,7],[7,4],[0,4],[1,5],[2,6],[3,7]]) edges.push(...p[a!]!,...p[b!]!);
  return { lo, hi, triangles, edges };
}

/** Ray/box slab intersection in the same world units as the existing model picker. */
export function alertDistance(origin: Pt3, dir: Pt3, box: AlertBox): number | null {
  if (![...origin,...dir].every(Number.isFinite) || Math.hypot(...dir) < 1e-12) return null;
  let enter = 0, exit = Infinity;
  for (const i of [0,1,2] as const) {
    const o = origin[i], d = dir[i], lo = box.lo[i], hi = box.hi[i];
    if (Math.abs(d) < 1e-12) { if (o < lo || o > hi) return null; continue; }
    const a = (lo-o)/d, b = (hi-o)/d;
    enter = Math.max(enter, Math.min(a,b)); exit = Math.min(exit, Math.max(a,b));
    if (enter > exit) return null;
  }
  return Number.isFinite(enter) ? enter : null;
}
