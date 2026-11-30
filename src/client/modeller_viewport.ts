/** The Modeller viewport: a 2D-canvas renderer of the evaluated triangles (no WebGL, so it runs anywhere SPADRA's window does). Orbit with the left button,
 *  pan with the right or middle button, zoom with the wheel; a click selects the face under the pointer. All arithmetic lives in modeller_scene.ts. */
import { h } from "../../../tools/web/src/dom.js";
import { cameraMatrices, orbitAbout, zoomAt, type Camera, type Pt3 } from "./math3d.js";
import type { MdScene } from "./modeller_api.js";
import { extentOf, frameCamera, pickFace, placeBodies, projectBody, sceneBounds, shade, type FaceHit, type PlacedBody } from "./modeller_scene.js";

/** Drawing more triangles than this per frame makes orbiting sluggish: beyond it the viewport draws every n-th face while the pointer is moving and says so. */
export const MAX_TRIANGLES_LIVE = 60_000;

export interface ViewportHooks { pick: (hit: FaceHit | null, additive: boolean) => void; hover: (hit: FaceHit | null) => void }

export class ModellerViewport {
  readonly el = h("div", { class: "md-viewport" });
  private readonly canvas = h("canvas", { class: "md-canvas", tabIndex: 0, attrs: { "aria-label": "3D view of the model. Drag to orbit, right-drag to pan, scroll to zoom." } });
  private readonly ctx: CanvasRenderingContext2D | null;
  hooks: ViewportHooks = { pick: () => undefined, hover: () => undefined };
  camera: Camera = frameCamera(null);
  bodies: PlacedBody[] = [];
  selected = new Set<string>();                     // "<body>|<face>"
  wire = true; private dirty = false; private drag: { x: number; y: number; button: number; moved: boolean } | null = null; private live = false;
  private size = { w: 640, h: 400 };

  constructor() {
    this.ctx = this.canvas.getContext("2d");
    this.el.append(this.canvas);
    new ResizeObserver(() => this.resize()).observe(this.el);
    this.canvas.addEventListener("pointerdown", (e) => this.down(e));
    this.canvas.addEventListener("pointermove", (e) => this.move(e));
    this.canvas.addEventListener("pointerup", (e) => this.up(e));
    this.canvas.addEventListener("pointercancel", () => { this.drag = null; this.live = false; this.schedule(); });
    this.canvas.addEventListener("wheel", (e) => { e.preventDefault(); const r = this.canvas.getBoundingClientRect(); this.zoom(e.deltaY > 0 ? 1.12 : 1 / 1.12, e.clientX - r.left, e.clientY - r.top); }, { passive: false });
    this.canvas.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  /** Show a new scene. ``fit`` re-frames the camera (the first scene, or "Fit"); otherwise the camera stays where the person put it. */
  setScene(scene: MdScene, fit: boolean): void {
    this.bodies = placeBodies(scene);
    if (fit) this.fit();
    this.schedule();
  }
  fit(): void { this.camera = frameCamera(sceneBounds(this.bodies), this.camera.ortho); this.schedule(); }
  setOrtho(on: boolean): void { this.camera.ortho = on; this.schedule(); }
  viewFrom(yaw: number, pitch: number): void { this.camera.yaw = yaw; this.camera.pitch = pitch; this.schedule(); }
  private extent(): number { return extentOf(sceneBounds(this.bodies)); }
  private resize(): void {
    const r = this.el.getBoundingClientRect(); const dpr = window.devicePixelRatio || 1;
    this.size = { w: Math.max(50, Math.round(r.width)), h: Math.max(50, Math.round(r.height)) };
    this.canvas.width = Math.round(this.size.w * dpr); this.canvas.height = Math.round(this.size.h * dpr);
    this.canvas.style.setProperty("width", `${this.size.w}px`); this.canvas.style.setProperty("height", `${this.size.h}px`);
    this.ctx?.setTransform(dpr, 0, 0, dpr, 0, 0); this.schedule();
  }
  private zoom(f: number, x: number, y: number): void { zoomAt(this.camera, f, (x / this.size.w) * 2 - 1, 1 - (y / this.size.h) * 2, this.size.w, this.size.h, this.extent()); this.schedule(); }
  private down(e: PointerEvent): void { this.canvas.setPointerCapture(e.pointerId); this.canvas.focus(); this.drag = { x: e.clientX, y: e.clientY, button: e.button, moved: false }; }
  private move(e: PointerEvent): void {
    const r = this.canvas.getBoundingClientRect();
    if (!this.drag) { this.hooks.hover(pickFace(this.bodies, this.camera, this.size.w, this.size.h, e.clientX - r.left, e.clientY - r.top, this.extent())); return; }
    const dx = e.clientX - this.drag.x, dy = e.clientY - this.drag.y;
    if (!this.drag.moved && Math.hypot(dx, dy) < 4) return;
    this.drag.moved = true; this.live = true; this.drag.x = e.clientX; this.drag.y = e.clientY;
    if (this.drag.button === 0) orbitAbout(this.camera, this.camera.target, -dx * 0.008, dy * 0.008, 1.5);
    else { const k = (this.camera.distance * Math.tan(Math.PI / 8) * 2) / this.size.h; const s = Math.sin(this.camera.yaw), c = Math.cos(this.camera.yaw);
      const t = this.camera.target; this.camera.target = [t[0] - (dx * c) * k + (dy * s * Math.sin(this.camera.pitch)) * k, t[1] - (dx * s) * k - (dy * c * Math.sin(this.camera.pitch)) * k, t[2] + dy * Math.cos(this.camera.pitch) * k] as Pt3; }
    this.schedule();
  }
  private up(e: PointerEvent): void {
    const d = this.drag; this.drag = null; this.live = false;
    if (d && !d.moved && d.button === 0) { const r = this.canvas.getBoundingClientRect(); this.hooks.pick(pickFace(this.bodies, this.camera, this.size.w, this.size.h, e.clientX - r.left, e.clientY - r.top, this.extent()), e.shiftKey || e.ctrlKey); }
    this.schedule();
  }

  schedule(): void { if (this.dirty) return; this.dirty = true; window.requestAnimationFrame(() => { this.dirty = false; this.draw(); }); }

  /** Painter's algorithm over every visible triangle, far to near, then the feature edges on top. */
  private draw(): void {
    const g = this.ctx; if (!g) return;
    const { w, h: ht } = this.size;
    g.clearRect(0, 0, w, ht);
    const css = getComputedStyle(this.el);
    const bg = css.getPropertyValue("--md-bg").trim() || "#eef1f5", line = css.getPropertyValue("--md-edge").trim() || "#2a3441", pick = css.getPropertyValue("--md-pick").trim() || "#e8590c";
    g.fillStyle = bg; g.fillRect(0, 0, w, ht);
    const { viewProjection } = cameraMatrices(this.camera, w, ht, this.extent());
    const tris: Array<{ z: number; p: [number, number, number, number, number, number]; c: number; sel: boolean }> = [];
    let total = 0; for (const b of this.bodies) total += b.indices.length / 3;
    const step = this.live && total > MAX_TRIANGLES_LIVE ? Math.ceil(total / MAX_TRIANGLES_LIVE) : 1;
    const proj = new Map<string, ReturnType<typeof projectBody>>();
    for (const b of this.bodies) {
      if (!b.visible || !b.objectVisible) continue;
      const P = projectBody(b, viewProjection, w, ht); proj.set(b.id, P);
      for (let t = 0; t + 2 < b.indices.length; t += 3 * step) {
        const ia = b.indices[t]!, ib = b.indices[t + 1]!, ic = b.indices[t + 2]!;
        const a = P[ia]!, bb = P[ib]!, c = P[ic]!; if (!a.ok || !bb.ok || !c.ok) continue;
        const wa: Pt3 = [b.world[ia * 3]!, b.world[ia * 3 + 1]!, b.world[ia * 3 + 2]!], wb: Pt3 = [b.world[ib * 3]!, b.world[ib * 3 + 1]!, b.world[ib * 3 + 2]!], wc: Pt3 = [b.world[ic * 3]!, b.world[ic * 3 + 1]!, b.world[ic * 3 + 2]!];
        tris.push({ z: (a.depth + bb.depth + c.depth) / 3, p: [a.x, a.y, bb.x, bb.y, c.x, c.y], c: shade(wa, wb, wc), sel: this.selected.has(`${b.id}|${b.faceIds[b.triFaces[t / 3]!] ?? ""}`) });
      }
    }
    tris.sort((p, q) => q.z - p.z);
    for (const t of tris) {
      const v = Math.round(60 + 170 * t.c);
      g.fillStyle = t.sel ? pick : `rgb(${v - 12},${v},${Math.min(255, v + 18)})`;
      g.strokeStyle = g.fillStyle; g.lineWidth = 0.6;
      g.beginPath(); g.moveTo(t.p[0], t.p[1]); g.lineTo(t.p[2], t.p[3]); g.lineTo(t.p[4], t.p[5]); g.closePath(); g.fill(); g.stroke();
    }
    if (this.wire && !this.live) {
      g.strokeStyle = line; g.globalAlpha = 0.55; g.lineWidth = 0.8; g.beginPath();
      for (const b of this.bodies) {
        const P = proj.get(b.id); if (!P) continue;
        for (let e = 0; e + 1 < b.edges.length; e += 2) { const a = P[b.edges[e]!], c = P[b.edges[e + 1]!]; if (a?.ok && c?.ok) { g.moveTo(a.x, a.y); g.lineTo(c.x, c.y); } }
      }
      g.stroke(); g.globalAlpha = 1;
    }
    this.axes(g, viewProjection, w, ht);
    if (!this.bodies.length) { g.fillStyle = line; g.font = "14px system-ui, sans-serif"; g.textAlign = "center"; g.fillText("Nothing here yet. Use Create in the ribbon to add a shape.", w / 2, ht / 2); }
    if (step > 1) { g.fillStyle = line; g.font = "12px system-ui, sans-serif"; g.textAlign = "left"; g.fillText(`Showing every ${step}th face while you move the view (${Math.round(total).toLocaleString()} faces).`, 8, ht - 8); }
  }
  private axes(g: CanvasRenderingContext2D, vp: ReturnType<typeof cameraMatrices>["viewProjection"], w: number, ht: number): void {
    const o: Pt3 = this.camera.target, len = this.extent() / 8;
    const at = (p: Pt3): [number, number] | null => { const P = projectBody({ world: Float64Array.from(p) } as PlacedBody, vp, w, ht)[0]; return P?.ok ? [P.x, P.y] : null; };
    const a0 = at(o); if (!a0) return;
    for (const [axis, colour] of [[[len, 0, 0], "#d9480f"], [[0, len, 0], "#2f9e44"], [[0, 0, len], "#1c7ed6"]] as Array<[Pt3, string]>) {
      const p = at([o[0] + axis[0], o[1] + axis[1], o[2] + axis[2]]); if (!p) continue;
      g.strokeStyle = colour; g.lineWidth = 1.5; g.beginPath(); g.moveTo(a0[0], a0[1]); g.lineTo(p[0], p[1]); g.stroke();
    }
  }
}
