/** Modeller's software renderer: draws the evaluated triangles into a pixel buffer in the five display modes SPADRA's 3D view offers. It takes the same ``Visual``
 *  and the same ``renderPlan`` as the WebGL view (visual_shading.ts), so Wireframe, Lined, Realistic, Colored and Gray mean here exactly what they mean there:
 *
 *    wireframe  edges only, nothing filled, no hidden-line removal, no shadows
 *    lined      pale flat faces, strong edges (1.5x to 3x the baseline), hidden edges removed, shadows optional
 *    realistic  lit by the sun (ambient + direct), shadows always, no edges
 *    colored    each body's colour as it is, baseline edges, shadows optional
 *    gray       the luminance of that colour, baseline edges, shadows optional
 *
 *  The same arithmetic as the shader's (MESH_FS) is used per face: linear colour, ambient from the sky term, direct light from the sun, a face in shadow keeping
 *  ``FLAT_SHADOW_KEEP`` of its colour in the flat modes. Pure code over typed arrays (no canvas), so tests_ts/modeller_raster.test.ts checks the pixels. */
import { cameraMatrices, lookAt, multiply, ortho, type Camera, type Mat4, type Pt3 } from "./math3d.js";
import { edgePixels, fitLight, FLAT_SHADOW_KEEP, renderPlan, type RenderPlan, type Visual } from "./visual_shading.js";

export type Rgb = [number, number, number];
export interface RasterBody {
  id: string; world: Float64Array; indices: Uint32Array; edges: Uint32Array; colour: Rgb;
  /** Per triangle: 0 plain, 1 selected, 2 hovered (drawn in the tint colours). */
  triTint?: Uint8Array;
  /** Triangle indices for which a shadow is not cast or received (none by default). */
  hidden?: boolean;
}
export interface RasterOptions {
  bodies: readonly RasterBody[]; camera: Camera; width: number; height: number; extent: number; visual: Visual;
  background: Rgb; edgeColour: Rgb; selectedColour: Rgb; hoverColour: Rgb;
  /** Draw every n-th triangle (while the view is moving and the model is large). */
  decimate?: number; shadowSize?: number;
  /** Extra 3D lines (the grid, the axes, a selection's edges) and points (selected vertices), drawn after the faces and hidden by nearer surfaces unless ``depthTest`` is false. */
  lines?: ReadonlyArray<{ a: Pt3; b: Pt3; colour: Rgb; width: number; alpha?: number; depthTest?: boolean }>;
  points?: ReadonlyArray<{ p: Pt3; colour: Rgb; size: number; depthTest?: boolean }>;
}
export interface RasterResult { pixels: Uint8ClampedArray; width: number; height: number; triangles: number; edges: number; shadows: boolean; plan: RenderPlan }

const lin = (c: number): number => Math.pow(Math.min(1, Math.max(0, c)), 2.2);
const enc = (c: number): number => Math.pow(Math.min(1, Math.max(0, c)), 1 / 2.2);
const LUM: Rgb = [0.2126, 0.7152, 0.0722];

/** The colour of a face for a mode, the way the fragment shader computes it. ``lit`` is 1 in the light and 0 in shadow; ``n`` points at the viewer. */
export function faceColour(plan: RenderPlan, base: Rgb, n: Pt3, lit: number): Rgb {
  const sun = plan.sun, diffuse = Math.max(n[0] * sun[0] + n[1] * sun[1] + n[2] * sun[2], 0);
  const a: Rgb = [lin(base[0]), lin(base[1]), lin(base[2])];
  let c: Rgb;
  if (plan.shaderMode === 0) {
    const sky = 0.5 + 0.5 * n[2];
    const amb: Rgb = [0.30 + (0.50 - 0.30) * sky, 0.29 + (0.55 - 0.29) * sky, 0.28 + (0.62 - 0.28) * sky];
    const dir: Rgb = [1.0 * 1.55 * diffuse * lit, 0.96 * 1.55 * diffuse * lit, 0.88 * 1.55 * diffuse * lit];
    c = [a[0] * (amb[0] + dir[0]), a[1] * (amb[1] + dir[1]), a[2] * (amb[2] + dir[2])];
  } else {
    let q: Rgb = a;
    if (plan.shaderMode === 2) { const l = a[0] * LUM[0] + a[1] * LUM[1] + a[2] * LUM[2]; q = [l, l, l]; }
    if (plan.shaderMode === 3) { const k = 0.93 + 0.07 * diffuse; q = [(1 + (a[0] - 1) * 0.22) * k, (1 + (a[1] - 1) * 0.22) * k, (1 + (a[2] - 1) * 0.22) * k]; }
    const keep = FLAT_SHADOW_KEEP + (1 - FLAT_SHADOW_KEEP) * lit;
    c = [q[0] * keep, q[1] * keep, q[2] * keep];
  }
  return [enc(c[0]), enc(c[1]), enc(c[2])];
}

interface CV { c: [number, number, number, number]; w: Pt3 }                       // a clip-space vertex with its world position
const NEAR_EPS = 1e-6;

/** The triangle clipped against the near plane (z + w >= 0): zero to four vertices. */
function clipNear(a: CV, b: CV, c: CV): CV[] {
  const out: CV[] = [], list = [a, b, c];
  const d = (v: CV): number => v.c[2] + v.c[3];
  for (let i = 0; i < 3; i++) {
    const p = list[i]!, q = list[(i + 1) % 3]!, dp = d(p), dq = d(q);
    if (dp >= NEAR_EPS) out.push(p);
    if ((dp >= NEAR_EPS) !== (dq >= NEAR_EPS)) {
      const t = (NEAR_EPS - dp) / (dq - dp);
      out.push({ c: [p.c[0] + (q.c[0] - p.c[0]) * t, p.c[1] + (q.c[1] - p.c[1]) * t, p.c[2] + (q.c[2] - p.c[2]) * t, p.c[3] + (q.c[3] - p.c[3]) * t],
        w: [p.w[0] + (q.w[0] - p.w[0]) * t, p.w[1] + (q.w[1] - p.w[1]) * t, p.w[2] + (q.w[2] - p.w[2]) * t] });
    }
  }
  return out;
}
const clipOf = (m: Mat4, p: Pt3): [number, number, number, number] => [
  m[0]! * p[0] + m[4]! * p[1] + m[8]! * p[2] + m[12]!, m[1]! * p[0] + m[5]! * p[1] + m[9]! * p[2] + m[13]!,
  m[2]! * p[0] + m[6]! * p[1] + m[10]! * p[2] + m[14]!, m[3]! * p[0] + m[7]! * p[1] + m[11]! * p[2] + m[15]!,
];
const cvAt = (m: Mat4, w: Float64Array, i: number): CV => { const p: Pt3 = [w[i * 3]!, w[i * 3 + 1]!, w[i * 3 + 2]!]; return { c: clipOf(m, p), w: p }; };

interface SV { x: number; y: number; z: number; iw: number; w: Pt3 }
const toScreen = (v: CV, W: number, H: number): SV => { const iw = 1 / v.c[3]; return { x: (v.c[0] * iw * 0.5 + 0.5) * W, y: (1 - (v.c[1] * iw * 0.5 + 0.5)) * H, z: v.c[2] * iw, iw, w: v.w }; };

/** Visit every pixel centre inside a screen triangle with its barycentric weights (screen-linear), top-left rule not needed for flat colour. */
function scan(a: SV, b: SV, c: SV, W: number, H: number, fn: (x: number, y: number, l0: number, l1: number, l2: number) => void): void {
  const minX = Math.max(0, Math.floor(Math.min(a.x, b.x, c.x))), maxX = Math.min(W - 1, Math.ceil(Math.max(a.x, b.x, c.x)));
  const minY = Math.max(0, Math.floor(Math.min(a.y, b.y, c.y))), maxY = Math.min(H - 1, Math.ceil(Math.max(a.y, b.y, c.y)));
  const den = (b.y - c.y) * (a.x - c.x) + (c.x - b.x) * (a.y - c.y);
  if (Math.abs(den) < 1e-12) return;
  const id = 1 / den, eps = -1e-9;
  for (let y = minY; y <= maxY; y++) {
    const py = y + 0.5;
    for (let x = minX; x <= maxX; x++) {
      const px = x + 0.5;
      const l0 = ((b.y - c.y) * (px - c.x) + (c.x - b.x) * (py - c.y)) * id, l1 = ((c.y - a.y) * (px - c.x) + (a.x - c.x) * (py - c.y)) * id, l2 = 1 - l0 - l1;
      if (l0 < eps || l1 < eps || l2 < eps) continue;
      fn(x, y, l0, l1, l2);
    }
  }
}

function normalOf(a: Pt3, b: Pt3, c: Pt3): Pt3 | null {
  const e1: Pt3 = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], e2: Pt3 = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
  const n: Pt3 = [e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0]];
  const l = Math.hypot(n[0], n[1], n[2]);
  return l < 1e-18 ? null : [n[0] / l, n[1] / l, n[2] / l];
}

function boundsOf(bodies: readonly RasterBody[]): [Pt3, Pt3] | null {
  let lo: Pt3 = [Infinity, Infinity, Infinity], hi: Pt3 = [-Infinity, -Infinity, -Infinity], any = false;
  for (const b of bodies) { if (b.hidden) continue; for (let i = 0; i + 2 < b.world.length; i += 3) { any = true; for (let k = 0; k < 3; k++) { lo[k] = Math.min(lo[k]!, b.world[i + k]!); hi[k] = Math.max(hi[k]!, b.world[i + k]!); } } }
  return any ? [lo, hi] : null;
}

interface ShadowMap { size: number; depth: Float32Array; vp: Mat4 }
function buildShadowMap(bodies: readonly RasterBody[], sun: Pt3, size: number): ShadowMap {
  const fit = fitLight(boundsOf(bodies), sun);
  const vp = multiply(ortho(fit.half, fit.half, fit.near, fit.far), lookAt(fit.eye, fit.target, fit.up));
  const depth = new Float32Array(size * size).fill(Infinity);
  for (const b of bodies) {
    if (b.hidden) continue;
    const cv: CV[] = []; for (let i = 0; i * 3 < b.world.length; i++) cv.push(cvAt(vp, b.world, i));
    for (let t = 0; t + 2 < b.indices.length; t += 3) {
      const poly = clipNear(cv[b.indices[t]!]!, cv[b.indices[t + 1]!]!, cv[b.indices[t + 2]!]!);
      if (poly.length < 3) continue;
      const s = poly.map((v) => toScreen(v, size, size));
      for (let k = 1; k + 1 < s.length; k++) scan(s[0]!, s[k]!, s[k + 1]!, size, size, (x, y, l0, l1, l2) => {
        const z = l0 * s[0]!.z + l1 * s[k]!.z + l2 * s[k + 1]!.z, i = y * size + x;
        if (z < depth[i]!) depth[i] = z;
      });
    }
  }
  return { size, depth, vp };
}
/** 1 in the light, 0 in shadow, averaged over a 3x3 neighbourhood like the shader's. ``slope`` is 1 - n.l. */
function lightAt(sm: ShadowMap, p: Pt3, slope: number): number {
  const [x, y, z, w] = clipOf(sm.vp, p);
  const u = (x / w) * 0.5 + 0.5, v = 1 - ((y / w) * 0.5 + 0.5), zz = z / w;
  if (u < 0 || u > 1 || v < 0 || v > 1 || zz > 1) return 1;
  const bias = 0.0016 + 0.008 * slope, px = Math.floor(u * sm.size), py = Math.floor(v * sm.size);
  let s = 0, n = 0;
  for (let j = -1; j <= 1; j++) for (let i = -1; i <= 1; i++) {
    const xx = px + i, yy = py + j; if (xx < 0 || yy < 0 || xx >= sm.size || yy >= sm.size) { s += 1; n++; continue; }
    s += zz - bias <= sm.depth[yy * sm.size + xx]! ? 1 : 0; n++;
  }
  return s / n;
}

/** ``top`` laid over ``under`` with ``alpha`` (both packed ABGR as the canvas stores them). */
function blend(under: number, top: number, alpha: number): number {
  const mix = (sh: number): number => Math.round(((under >>> sh) & 255) * (1 - alpha) + ((top >>> sh) & 255) * alpha);
  return ((255 << 24) | (mix(16) << 16) | (mix(8) << 8) | mix(0)) >>> 0 | 0;
}
/** The nearest depth in a 3x3 block, so a point on a silhouette is judged by what is beside it. */
function nearestAround(z: Float32Array, W: number, H: number, x: number, y: number): number {
  let best = Infinity;
  for (let j = -1; j <= 1; j++) for (let i = -1; i <= 1; i++) { const xx = x + i, yy = y + j; if (xx >= 0 && yy >= 0 && xx < W && yy < H) best = Math.min(best, z[yy * W + xx]!); }
  return best;
}
const pack = (c: Rgb): number => (255 << 24) | (Math.round(Math.min(1, Math.max(0, c[2])) * 255) << 16) | (Math.round(Math.min(1, Math.max(0, c[1])) * 255) << 8) | Math.round(Math.min(1, Math.max(0, c[0])) * 255);

/** Render one frame. */
export function renderFrame(o: RasterOptions): RasterResult {
  const { width: W, height: H } = o, plan = renderPlan(o.visual);
  const pixels = new Uint8ClampedArray(W * H * 4), view32 = new Uint32Array(pixels.buffer);
  view32.fill(pack(o.background));
  const zbuf = new Float32Array(W * H).fill(Infinity);
  const { viewProjection } = cameraMatrices(o.camera, W, H, o.extent);
  const bodies = o.bodies.filter((b) => !b.hidden);
  const step = Math.max(1, Math.floor(o.decimate ?? 1));
  const eye = o.camera.ortho ? null : eyeOf(o.camera);
  const viewDir = viewDirOf(o.camera);
  let triangles = 0, edgeCount = 0;
  const sm = plan.shadows && plan.faces !== "none" ? buildShadowMap(bodies, plan.sun, o.shadowSize ?? 768) : null;

  if (plan.faces !== "none") {
    for (const b of bodies) {
      const cv: CV[] = []; for (let i = 0; i * 3 < b.world.length; i++) cv.push(cvAt(viewProjection, b.world, i));
      for (let t = 0, ti = 0; t + 2 < b.indices.length; t += 3, ti++) {
        if (step > 1 && ti % step) continue;
        const ia = b.indices[t]!, ib = b.indices[t + 1]!, ic = b.indices[t + 2]!;
        const wa = cv[ia]!.w, wb = cv[ib]!.w, wc = cv[ic]!.w;
        let n = normalOf(wa, wb, wc); if (!n) continue;
        const toEye: Pt3 = eye ? norm3([eye[0] - wa[0], eye[1] - wa[1], eye[2] - wa[2]]) : [-viewDir[0], -viewDir[1], -viewDir[2]];
        if (n[0] * toEye[0] + n[1] * toEye[1] + n[2] * toEye[2] < 0) n = [-n[0], -n[1], -n[2]];       // two-sided: lit on the side that is seen
        const poly = clipNear(cv[ia]!, cv[ib]!, cv[ic]!); if (poly.length < 3) continue;
        triangles++;
        const tint = b.triTint?.[ti] ?? 0;
        const flat = tint === 0 ? faceColour(plan, b.colour, n, 1) : null;
        const slope = 1 - Math.max(0, n[0] * plan.sun[0] + n[1] * plan.sun[1] + n[2] * plan.sun[2]);
        const s = poly.map((v) => toScreen(v, W, H));
        const lit0 = !sm ? 1 : -1;
        const flatPacked = flat && !sm ? pack(flat) : 0;
        const tinted = tint === 1 ? pack(o.selectedColour) : tint === 2 ? pack(o.hoverColour) : 0;
        for (let k = 1; k + 1 < s.length; k++) {
          const A = s[0]!, B = s[k]!, C = s[k + 1]!;
          scan(A, B, C, W, H, (x, y, l0, l1, l2) => {
            const z = l0 * A.z + l1 * B.z + l2 * C.z, i = y * W + x;
            if (z >= zbuf[i]! || z < -1) return;
            zbuf[i] = z;
            if (tint) { view32[i] = tinted; return; }
            if (lit0 === 1) { view32[i] = flatPacked; return; }
            const iw = l0 * A.iw + l1 * B.iw + l2 * C.iw, q0 = l0 * A.iw / iw, q1 = l1 * B.iw / iw, q2 = l2 * C.iw / iw;
            const p: Pt3 = [q0 * A.w[0] + q1 * B.w[0] + q2 * C.w[0], q0 * A.w[1] + q1 * B.w[1] + q2 * C.w[1], q0 * A.w[2] + q1 * B.w[2] + q2 * C.w[2]];
            view32[i] = pack(faceColour(plan, b.colour, n!, lightAt(sm!, p, slope)));
          });
        }
      }
    }
  }

  const testDepth = plan.faces !== "none";
  /** One depth-tested line of ``wpx`` pixels, optionally blended over what is there. */
  const drawSegment = (pa: CV, pb: CV, colour: number, wpx: number, alpha: number, depthTest: boolean): boolean => {
    const dp = pa.c[2] + pa.c[3], dq = pb.c[2] + pb.c[3];
    if (dp < NEAR_EPS && dq < NEAR_EPS) return false;
    let a = pa, c = pb;
    if (dp < NEAR_EPS) a = lerpCv(pa, pb, (NEAR_EPS - dp) / (dq - dp)); else if (dq < NEAR_EPS) c = lerpCv(pa, pb, (NEAR_EPS - dp) / (dq - dp));
    const sa = toScreen(a, W, H), sc = toScreen(c, W, H);
    const dx = sc.x - sa.x, dy = sc.y - sa.y, n = Math.min(4000, Math.ceil(Math.max(Math.abs(dx), Math.abs(dy))) + 1);
    if (!Number.isFinite(n)) return false;
    const r = Math.floor(wpx / 2);
    for (let k = 0; k <= n; k++) {
      const t = n === 0 ? 0 : k / n, x = Math.floor(sa.x + dx * t), y = Math.floor(sa.y + dy * t), z = sa.z + (sc.z - sa.z) * t;
      for (let yy = y - r; yy <= y + (wpx - 1 - r); yy++) for (let xx = x - r; xx <= x + (wpx - 1 - r); xx++) {
        if (xx < 0 || yy < 0 || xx >= W || yy >= H) continue;
        const i = yy * W + xx;
        if (depthTest && z > zbuf[i]! + 3e-4) continue;
        view32[i] = alpha >= 1 ? colour : blend(view32[i]!, colour, alpha);
      }
    }
    return true;
  };

  if (plan.edges) {
    const wpx = Math.max(1, Math.round(edgePixels(plan))), colour = pack(o.edgeColour);
    for (const b of bodies) {
      const cache = new Map<number, CV>();
      const at = (i: number): CV => { let v = cache.get(i); if (!v) { v = cvAt(viewProjection, b.world, i); cache.set(i, v); } return v; };
      for (let e = 0; e + 1 < b.edges.length; e += 2) if (drawSegment(at(b.edges[e]!), at(b.edges[e + 1]!), colour, wpx, 1, testDepth)) edgeCount++;
    }
  }
  // lines and points that are not part of a body (the grid, the axes, a selection): depth-tested against the faces, so a nearer surface hides them
  for (const l of o.lines ?? []) drawSegment({ c: clipOf(viewProjection, l.a), w: l.a }, { c: clipOf(viewProjection, l.b), w: l.b }, pack(l.colour), Math.max(1, Math.round(l.width)), l.alpha ?? 1, l.depthTest ?? true);
  for (const q of o.points ?? []) {
    const c = clipOf(viewProjection, q.p);
    if (c[3] <= 0 || c[2] + c[3] < NEAR_EPS) continue;
    const sv = toScreen({ c, w: q.p }, W, H), size = Math.max(1, Math.round(q.size)), r = Math.floor(size / 2), colour = pack(q.colour);
    const x0 = Math.floor(sv.x), y0 = Math.floor(sv.y);
    if (x0 < -size || y0 < -size || x0 > W + size || y0 > H + size) continue;
    if ((q.depthTest ?? true) && testDepth && sv.z > nearestAround(zbuf, W, H, x0, y0) + 6e-4) continue;
    for (let yy = y0 - r; yy <= y0 + (size - 1 - r); yy++) for (let xx = x0 - r; xx <= x0 + (size - 1 - r); xx++) if (xx >= 0 && yy >= 0 && xx < W && yy < H) view32[yy * W + xx] = colour;
  }
  return { pixels, width: W, height: H, triangles, edges: edgeCount, shadows: !!sm, plan };
}
const lerpCv = (p: CV, q: CV, t: number): CV => ({ c: [p.c[0] + (q.c[0] - p.c[0]) * t, p.c[1] + (q.c[1] - p.c[1]) * t, p.c[2] + (q.c[2] - p.c[2]) * t, p.c[3] + (q.c[3] - p.c[3]) * t], w: [p.w[0] + (q.w[0] - p.w[0]) * t, p.w[1] + (q.w[1] - p.w[1]) * t, p.w[2] + (q.w[2] - p.w[2]) * t] });
const norm3 = (v: Pt3): Pt3 => { const l = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0] / l, v[1] / l, v[2] / l]; };
function eyeOf(c: Camera): Pt3 { const cp = Math.cos(c.pitch); return [c.target[0] + c.distance * cp * Math.sin(c.yaw), c.target[1] - c.distance * cp * Math.cos(c.yaw), c.target[2] + c.distance * Math.sin(c.pitch)]; }
function viewDirOf(c: Camera): Pt3 { const e = eyeOf(c); return norm3([c.target[0] - e[0], c.target[1] - e[1], c.target[2] - e[2]]); }

/** A stable plain colour for a body, so Colored and Gray differ from each other and from Lined: eight muted hues chosen by the body's id. */
export const BODY_PALETTE: readonly Rgb[] = [[0.36, 0.55, 0.78], [0.78, 0.45, 0.33], [0.47, 0.70, 0.45], [0.80, 0.68, 0.30], [0.62, 0.48, 0.74], [0.35, 0.68, 0.70], [0.78, 0.46, 0.60], [0.58, 0.58, 0.62]];
export function bodyColour(id: string): Rgb {
  let h = 0; for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) >>> 0;
  return BODY_PALETTE[h % BODY_PALETTE.length]!;
}

// ------------------------------------------------------------------------------------------------------------------ depth map for visibility
/** The distance from the eye (in model units, along the view axis) of the nearest surface at every pixel, for deciding what a region selection can see. A point
 *  is visible when it is no farther than the surface at its pixel, within ``tolerance`` (a point that sits on a surface is exactly that deep, give or take the
 *  slope of the surface across half a pixel). */
export interface DepthMap {
  width: number; height: number; depth: Float32Array; tolerance: number;
  /** The pixel and the same distance for a world point, or null behind the eye. */
  at(p: Pt3): { x: number; y: number; d: number } | null;
  visible(p: Pt3): boolean;
}
export function depthMap(bodies: readonly RasterBody[], camera: Camera, W: number, H: number, extent: number): DepthMap {
  const { viewProjection } = cameraMatrices(camera, W, H, extent);
  const far = Math.max(camera.distance + extent * 4, 10), isOrtho = camera.ortho;
  const depth = new Float32Array(W * H).fill(Infinity);
  const metricOf = (v: CV): number => (isOrtho ? (v.c[2] / v.c[3]) * far : v.c[3]);
  for (const b of bodies) {
    if (b.hidden) continue;
    const cv: CV[] = []; for (let i = 0; i * 3 < b.world.length; i++) cv.push(cvAt(viewProjection, b.world, i));
    for (let t = 0; t + 2 < b.indices.length; t += 3) {
      const poly = clipNear(cv[b.indices[t]!]!, cv[b.indices[t + 1]!]!, cv[b.indices[t + 2]!]!);
      if (poly.length < 3) continue;
      const s = poly.map((v) => toScreen(v, W, H)), val = poly.map((v) => (isOrtho ? metricOf(v) : 1 / v.c[3]));
      for (let k = 1; k + 1 < s.length; k++) scan(s[0]!, s[k]!, s[k + 1]!, W, H, (x, y, l0, l1, l2) => {
        const q = l0 * val[0]! + l1 * val[k]! + l2 * val[k + 1]!, d = isOrtho ? q : 1 / q, i = y * W + x;
        if (d < depth[i]!) depth[i] = d;
      });
    }
  }
  const tolerance = Math.max(extent * 6e-3, 1e-6);
  const at = (p: Pt3): { x: number; y: number; d: number } | null => {
    const c = clipOf(viewProjection, p);
    if (c[2] + c[3] < NEAR_EPS || c[3] <= 0) return null;
    return { x: (c[0] / c[3] * 0.5 + 0.5) * W, y: (1 - (c[1] / c[3] * 0.5 + 0.5)) * H, d: isOrtho ? (c[2] / c[3]) * far : c[3] };
  };
  const visible = (p: Pt3): boolean => {
    const q = at(p); if (!q) return false;
    const x = Math.floor(q.x), y = Math.floor(q.y);
    if (x < 0 || y < 0 || x >= W || y >= H) return false;
    let best = Infinity;                                        // the nearest surface within one pixel: a point on a silhouette is judged by what is beside it too
    for (let j = -1; j <= 1; j++) for (let i = -1; i <= 1; i++) { const xx = x + i, yy = y + j; if (xx >= 0 && yy >= 0 && xx < W && yy < H) best = Math.min(best, depth[yy * W + xx]!); }
    return q.d <= best + tolerance;
  };
  return { width: W, height: H, depth, tolerance, at, visible };
}
