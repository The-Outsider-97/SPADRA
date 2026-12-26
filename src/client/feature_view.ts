/** The 3D picture of a recovered part: every feature in its own colour, the one under the pointer and the chosen one marked, turned by dragging or with the arrow keys. It draws with
 *  Modeller's own rasterizer and picks with Modeller's own ray test, so what is highlighted is what is really in front. The mesh and the owner of every triangle come from the server. */
import { h } from "../../../tools/web/src/dom.js";
import { orbitAbout, type Camera, type Pt3 } from "./math3d.js";
import { renderFrame, type RasterBody, type Rgb } from "./modeller_raster.js";
import { frameCamera, pickFace, type PlacedBody } from "./modeller_scene.js";
import { defaultVisual, type Visual } from "./visual_shading.js";

export interface FeatureMesh { vertices: number[][]; triangles: number[][]; triangle_features: string[] }
export type Role = "base" | "add" | "cut";
export interface FeatureBody { feature: string; placed: PlacedBody; raster: RasterBody }

export const ROLE_COLOUR: Readonly<Record<Role, Rgb>> = { base: [0.70, 0.73, 0.77], add: [0.47, 0.70, 0.45], cut: [0.40, 0.60, 0.84] };
const SIZE = 100;                                                    // the part is drawn at this size whatever its unit, so the camera's limits suit a watch wheel and a bridge
const SHARP = Math.cos((25 * Math.PI) / 180);

/** One drawable body per feature, all at one scale about the part's centre. An edge is drawn where the surface turns sharply or where two features meet. */
export function featureBodies(mesh: FeatureMesh, role: (feature: string) => Role): FeatureBody[] {
  const n = mesh.vertices.length; if (!n || !mesh.triangles.length) return [];
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (const v of mesh.vertices) for (let i = 0; i < 3; i++) { lo[i] = Math.min(lo[i]!, v[i] ?? 0); hi[i] = Math.max(hi[i]!, v[i] ?? 0); }
  const diagonal = Math.hypot(hi[0]! - lo[0]!, hi[1]! - lo[1]!, hi[2]! - lo[2]!) || 1, k = SIZE / diagonal;
  const world = new Float64Array(n * 3);
  mesh.vertices.forEach((v, j) => { for (let i = 0; i < 3; i++) world[j * 3 + i] = ((v[i] ?? 0) - (lo[i]! + hi[i]!) / 2) * k; });
  const normal = (t: number[]): Pt3 => {
    const p = (j: number): Pt3 => [world[j * 3]!, world[j * 3 + 1]!, world[j * 3 + 2]!], a = p(t[0]!), b = p(t[1]!), c = p(t[2]!);
    const u: Pt3 = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], w: Pt3 = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
    const x: Pt3 = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]], l = Math.hypot(...x) || 1;
    return [x[0] / l, x[1] / l, x[2] / l];
  };
  const seen = new Map<string, { n: Pt3; f: string }>(), tris = new Map<string, number[]>(), edges = new Map<string, number[]>();
  const push = (m: Map<string, number[]>, f: string, ...x: number[]): void => { const a = m.get(f); if (a) a.push(...x); else m.set(f, [...x]); };
  mesh.triangles.forEach((t, i) => {
    if (t.length !== 3 || t.some((j) => !(j >= 0 && j < n))) return;
    const f = mesh.triangle_features[i] ?? "base", nn = normal(t);
    push(tris, f, t[0]!, t[1]!, t[2]!);
    for (let e = 0; e < 3; e++) {
      const a = t[e]!, b = t[(e + 1) % 3]!, key = a < b ? `${a},${b}` : `${b},${a}`, other = seen.get(key);
      if (!other) { seen.set(key, { n: nn, f }); continue; }
      if (other.f !== f || other.n[0] * nn[0] + other.n[1] * nn[1] + other.n[2] * nn[2] < SHARP) push(edges, f, a, b);
    }
  });
  const box: [Pt3, Pt3] = [[lo[0]!, lo[1]!, lo[2]!].map((c, i) => (c - (lo[i]! + hi[i]!) / 2) * k) as Pt3, [hi[0]!, hi[1]!, hi[2]!].map((c, i) => (c - (lo[i]! + hi[i]!) / 2) * k) as Pt3];
  return [...tris.entries()].map(([feature, list]) => {
    const indices = Uint32Array.from(list), e = Uint32Array.from(edges.get(feature) ?? []);
    return { feature, raster: { id: feature, world, indices, edges: e, colour: ROLE_COLOUR[role(feature)] },
      placed: { id: feature, object: feature, name: feature, visible: true, world, indices, triFaces: new Uint32Array(indices.length / 3), faceIds: [feature], vertexIds: [], matrix: [], edges: e, bounds: box, objectVisible: true, colour: null } };
  });
}

/** The feature in front at a pixel, or null. */
export function featureAt(bodies: readonly FeatureBody[], camera: Camera, w: number, hgt: number, x: number, y: number): string | null {
  return pickFace(bodies.map((b) => b.placed), camera, w, hgt, x, y, SIZE)?.body ?? null;
}

const PITCH_LIMIT = Math.PI / 2 - 0.01;

export class FeatureView {
  readonly el: HTMLCanvasElement;
  camera: Camera = frameCamera([[-29, -29, -29], [29, 29, 29]], true);
  private bodies: FeatureBody[] = [];
  private picked: string | null = null;
  private hovered: string | null = null;
  private queued = false;
  private drag: { x: number; y: number; moved: boolean } | null = null;
  private readonly visual: Visual = { ...defaultVisual(), mode: "colored" };

  constructor(private readonly hooks: { pick(feature: string | null): void; hover(feature: string | null): void }, readonly width = 560, readonly height = 380) {
    this.visual.shadows = { ...this.visual.shadows, colored: false };
    this.el = h("canvas", { attrs: { width, height, tabindex: "0", role: "img", "aria-label": "Recovered part. Drag or use the arrow keys to turn it; click a feature to choose it." },
      css: { width: "100%", height: "auto", border: "1px solid var(--hairline)", "touch-action": "none", cursor: "grab", display: "block" } });
    const at = (e: PointerEvent): [number, number] => { const r = this.el.getBoundingClientRect(); return [(e.clientX - r.left) * (width / (r.width || width)), (e.clientY - r.top) * (height / (r.height || height))]; };
    this.el.addEventListener("pointerdown", (e) => { this.drag = { x: e.clientX, y: e.clientY, moved: false }; this.el.setPointerCapture(e.pointerId); });
    this.el.addEventListener("pointermove", (e) => {
      if (this.drag) {
        const dx = e.clientX - this.drag.x, dy = e.clientY - this.drag.y;
        if (!this.drag.moved && Math.hypot(dx, dy) < 4) return;
        this.drag = { x: e.clientX, y: e.clientY, moved: true }; this.turn(-dx * 0.01, dy * 0.01); return;
      }
      const f = featureAt(this.bodies, this.camera, width, height, ...at(e));
      if (f !== this.hovered) { this.hover(f); this.hooks.hover(f); }
    });
    this.el.addEventListener("pointerup", (e) => { const d = this.drag; this.drag = null; if (d && !d.moved) { const f = featureAt(this.bodies, this.camera, width, height, ...at(e)); this.select(f); this.hooks.pick(f); } });
    this.el.addEventListener("pointercancel", () => { this.drag = null; });
    this.el.addEventListener("pointerleave", () => { if (this.hovered) { this.hover(null); this.hooks.hover(null); } });
    this.el.addEventListener("keydown", (e) => {
      const by = { ArrowLeft: [0.15, 0], ArrowRight: [-0.15, 0], ArrowUp: [0, 0.15], ArrowDown: [0, -0.15] }[e.key]; if (!by) return;
      e.preventDefault(); this.turn(by[0]!, by[1]!);
    });
  }
  show(mesh: FeatureMesh | null, role: (feature: string) => Role): void { this.bodies = mesh ? featureBodies(mesh, role) : []; this.schedule(); }
  select(feature: string | null): void { this.picked = feature; this.schedule(); }
  hover(feature: string | null): void { this.hovered = feature; this.schedule(); }
  turn(yaw: number, pitch: number): void { orbitAbout(this.camera, this.camera.target, yaw, pitch, PITCH_LIMIT); this.schedule(); }
  private schedule(): void { if (this.queued) return; this.queued = true; window.requestAnimationFrame(() => { this.queued = false; this.draw(); }); }
  private draw(): void {
    const g = this.el.getContext("2d"); if (!g) return;
    const bodies = this.bodies.map((b) => {
      const mark = b.feature === this.picked ? 1 : b.feature === this.hovered ? 2 : 0;
      return mark ? { ...b.raster, triTint: new Uint8Array(b.raster.indices.length / 3).fill(mark) } : b.raster;
    });
    const f = renderFrame({ bodies, camera: this.camera, width: this.width, height: this.height, extent: SIZE, visual: this.visual, background: [0.97, 0.975, 0.985], edgeColour: [0.16, 0.19, 0.24],
      selectedColour: [0.91, 0.35, 0.05], hoverColour: [0.95, 0.72, 0.25] });
    g.putImageData(new ImageData(f.pixels as Uint8ClampedArray<ArrayBuffer>, f.width, f.height), 0, 0);
  }
}
