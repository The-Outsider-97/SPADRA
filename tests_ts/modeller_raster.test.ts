import assert from "node:assert/strict";
import { test } from "node:test";
import type { Camera } from "../src/client/math3d.js";
import { bodyColour, faceColour, renderFrame, type RasterBody, type Rgb } from "../src/client/modeller_raster.js";
import { MODES, renderPlan, updatedVisual, defaultVisual, type Mode } from "../src/client/visual_shading.js";

const W = 400, H = 300, BG: Rgb = [0.08, 0.09, 0.14], EDGE: Rgb = [0.9, 0.1, 0.1];
const top: Camera = { yaw: 0, pitch: Math.PI / 2, distance: 10, target: [0, 0, 0], ortho: true };
const UNIT = (10 * Math.tan(Math.PI / 8)) / (H / 2);                     // world units per pixel

function box(id: string, lo: [number, number, number], hi: [number, number, number]): RasterBody {
  const v: number[] = [];
  for (const z of [lo[2], hi[2]]) for (const [x, y] of [[lo[0], lo[1]], [hi[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]]] as const) v.push(x, y, z);
  const f = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]];
  const idx: number[] = []; for (const q of f) idx.push(q[0]!, q[1]!, q[2]!, q[0]!, q[2]!, q[3]!);
  const e = [0, 1, 1, 2, 2, 3, 3, 0, 4, 5, 5, 6, 6, 7, 7, 4, 0, 4, 1, 5, 2, 6, 3, 7];
  return { id, world: Float64Array.from(v), indices: Uint32Array.from(idx), edges: Uint32Array.from(e), colour: bodyColour(id) };
}
function slab(id: string, half: number, z = 0): RasterBody {
  return { id, world: Float64Array.from([-half, -half, z, half, -half, z, half, half, z, -half, half, z]), indices: Uint32Array.from([0, 1, 2, 0, 2, 3]), edges: Uint32Array.from([0, 1, 1, 2, 2, 3, 3, 0]), colour: [0.8, 0.8, 0.8] };
}
const render = (bodies: RasterBody[], mode: Mode, cam: Camera = top, extra: Partial<Parameters<typeof renderFrame>[0]> = {}, visual = updatedVisual(defaultVisual(), { mode })) =>
  renderFrame({ bodies, camera: cam, width: W, height: H, extent: 8, visual, background: BG, edgeColour: EDGE, selectedColour: [1, 0.5, 0], hoverColour: [1, 1, 0], ...extra });
const px = (r: ReturnType<typeof render>, x: number, y: number): [number, number, number] => { const i = (y * r.width + x) * 4; return [r.pixels[i]!, r.pixels[i + 1]!, r.pixels[i + 2]!]; };
const same = (a: number[], b: number[], tol = 2): boolean => a.every((v, i) => Math.abs(v - b[i]!) <= tol);
const bgPx = BG.map((c) => Math.round(c * 255)), edgePx = EDGE.map((c) => Math.round(c * 255));
const CX = W / 2, CY = H / 2;

test("the five modes are the registry's five, and each draws what it promises", () => {
  const cube = [box("a", [-1, -1, 0], [1, 1, 2])];
  const out = Object.fromEntries(MODES.map((m) => [m, render(cube, m)])) as Record<Mode, ReturnType<typeof render>>;
  // wireframe: nothing filled (the centre of the top face is still the background), the edges are there
  assert.ok(same(px(out.wireframe, CX, CY), bgPx)); assert.ok(out.wireframe.edges > 0); assert.equal(out.wireframe.triangles, 0);
  // lined: pale face
  const lined = px(out.lined, CX, CY); assert.ok(lined.every((c) => c > 200), `lined ${lined}`);
  // realistic: lit face, no edges at all
  assert.equal(out.realistic.edges, 0); assert.ok(!same(px(out.realistic, CX, CY), bgPx));
  // colored shows the body's plain colour; gray its luminance
  const colored = px(out.colored, CX, CY), gray = px(out.gray, CX, CY);
  assert.ok(Math.abs(gray[0] - gray[1]) <= 1 && Math.abs(gray[1] - gray[2]) <= 1, `gray ${gray}`);
  assert.ok(!(Math.abs(colored[0] - colored[1]) <= 1 && Math.abs(colored[1] - colored[2]) <= 1), `colored ${colored}`);
  const want = bodyColour("a").map((c) => Math.round(c * 255));
  assert.ok(same(colored, want, 3), `colored ${colored} vs ${want}`);
  // the modes differ from one another where it matters
  const keys = new Set([lined, px(out.realistic, CX, CY), colored, gray].map((p) => p.join(",")));
  assert.equal(keys.size, 4);
});

test("the edges are the plan's: baseline in Colored, thicker in Lined when asked, none in Realistic", () => {
  assert.equal(renderPlan(updatedVisual(defaultVisual(), { mode: "colored" })).edges!.factor, 1);
  const thin = renderPlan(updatedVisual(defaultVisual(), { mode: "lined", edge_boost: 50 })).edges!.factor;
  const thick = renderPlan(updatedVisual(defaultVisual(), { mode: "lined", edge_boost: 200 })).edges!.factor;
  assert.ok(thick > thin);
  const cube = [box("a", [-1, -1, 0], [1, 1, 2])];
  const count = (r: ReturnType<typeof render>): number => { let n = 0; for (let i = 0; i < r.pixels.length; i += 4) if (same([r.pixels[i]!, r.pixels[i + 1]!, r.pixels[i + 2]!], edgePx, 1)) n++; return n; };
  const a = count(render(cube, "lined", top, {}, updatedVisual(defaultVisual(), { mode: "lined", edge_boost: 50 })));
  const b = count(render(cube, "lined", top, {}, updatedVisual(defaultVisual(), { mode: "lined", edge_boost: 200 })));
  assert.ok(b > a, `${b} should be more than ${a}`);
  assert.equal(count(render(cube, "realistic")), 0);
});

test("hidden edges are removed in Lined and Colored but a wireframe shows every edge", () => {
  const big = box("big", [-1, -1, 0], [1, 1, 2]), small = box("small", [-0.5, -0.5, -3], [0.5, 0.5, -2]);
  const x = Math.floor(CX - 0.5 / UNIT), y = Math.round(CY);          // the small box's left edge, straight below the big one's top face
  assert.ok(same(px(render([big, small], "wireframe"), x, y), edgePx), "the wireframe shows the hidden edge");
  const lined = render([big, small], "lined");
  assert.ok(!same(px(lined, x, y), edgePx), "Lined hides it");
  assert.ok(same(px(lined, x, y), px(lined, CX, CY), 3), "and shows the big box's pale face there instead");
  assert.ok(!same(px(render([big, small], "colored"), x, y), edgePx));
});

test("a nearer body hides a farther one in the filled modes", () => {
  const near = box("near", [-1, -1, 1], [1, 1, 2]), far = box("far", [-1, -1, -2], [1, 1, -1]);
  const r = render([far, near], "colored");
  assert.ok(same(px(r, CX + 10, CY + 10), bodyColour("near").map((c) => Math.round(c * 255)), 3));
});

test("Realistic casts a shadow from the sun; Colored does so only when asked", () => {
  const scene = [slab("floor", 5), box("a", [-1, -1, 0], [1, 1, 2])];
  const at = (wx: number, wy: number): [number, number] => [Math.round(CX + wx / UNIT), Math.round(CY - wy / UNIT)];
  const real = render(scene, "realistic");
  assert.equal(real.shadows, true);
  const [sx, sy] = at(1.7, 1.7), [lx, ly] = at(-3, -3);                // sun comes from the south-west, so the shadow falls to the north-east
  const shaded = px(real, sx, sy), lit = px(real, lx, ly);
  assert.ok(shaded[0] + shaded[1] + shaded[2] < (lit[0] + lit[1] + lit[2]) * 0.8, `shadow ${shaded} lit ${lit}`);
  const flat = render(scene, "colored");
  assert.equal(flat.shadows, false);
  assert.ok(same(px(flat, sx, sy), px(flat, lx, ly), 1));
  const withShadow = render(scene, "colored", top, {}, updatedVisual(defaultVisual(), { mode: "colored", shadows: { colored: true } }));
  assert.equal(withShadow.shadows, true);
  const a = px(withShadow, sx, sy), b = px(withShadow, lx, ly);
  assert.ok(a[0] + a[1] + a[2] < (b[0] + b[1] + b[2]) * 0.9);
  assert.equal(render(scene, "wireframe").shadows, false);
});

test("the shader arithmetic: lit faces are brighter than faces in shadow, gray is neutral, Lined is pale", () => {
  const sun = renderPlan(defaultVisual()).sun, base: Rgb = [0.4, 0.6, 0.8];
  const plan = (mode: Mode) => renderPlan(updatedVisual(defaultVisual(), { mode }));
  const lit = faceColour(plan("realistic"), base, sun, 1), dark = faceColour(plan("realistic"), base, sun, 0);
  assert.ok(lit[0] > dark[0]);
  const g = faceColour(plan("gray"), base, sun, 1); assert.ok(Math.abs(g[0] - g[1]) < 1e-9 && Math.abs(g[1] - g[2]) < 1e-9);
  const l = faceColour(plan("lined"), base, sun, 1); assert.ok(l.every((c) => c > 0.85));
  const c1 = faceColour(plan("colored"), base, sun, 1), c0 = faceColour(plan("colored"), base, sun, 0);
  assert.ok(Math.abs(c1[0] - base[0]) < 1e-9);                          // colored in the light is the colour as it is
  assert.ok(c0[0] < c1[0]);
});

test("selected and hovered triangles are drawn in their tint", () => {
  const b = box("a", [-1, -1, 0], [1, 1, 2]);
  b.triTint = new Uint8Array(b.indices.length / 3).fill(0);
  for (let t = 0; t < b.triTint.length; t++) if (t >= 2 && t < 4) b.triTint[t] = 1;        // the +z face (second quad: triangles 2 and 3)
  const r = render([b], "colored");
  assert.ok(same(px(r, CX, CY), [255, 128, 0], 2), `${px(r, CX, CY)}`);
});

test("decimation draws fewer triangles, and a camera inside the geometry does not break the frame", () => {
  const cube = [box("a", [-1, -1, 0], [1, 1, 2])];
  assert.ok(render(cube, "colored", top, { decimate: 3 }).triangles < render(cube, "colored").triangles);
  const inside: Camera = { yaw: 0.5, pitch: 0.4, distance: 0.2, target: [0, 0, 1], ortho: false };
  for (const mode of MODES) { const r = render(cube, mode, inside); assert.equal(r.pixels.length, W * H * 4); }
  const empty = render([], "realistic"); assert.ok(same(px(empty, 3, 3), bgPx));
});

test("an orthographic view of a cube from the front is exactly its silhouette", () => {
  const front: Camera = { yaw: 0, pitch: 0, distance: 10, target: [0, 0, 1], ortho: true };
  const r = render([box("a", [-1, -1, 0], [1, 1, 2])], "colored", front);
  const inside = (wx: number, wz: number): [number, number] => [Math.round(CX + wx / UNIT), Math.round(CY - (wz - 1) / UNIT)];
  const [ix, iy] = inside(0.9, 1.9), [ox, oy] = inside(1.2, 1);
  assert.ok(!same(px(r, ix, iy), bgPx)); assert.ok(same(px(r, ox, oy), bgPx));
});

test("extra lines and points are hidden by a nearer surface and shown otherwise; alpha blends over the picture", () => {
  const cube = box("a", [-1, -1, 0], [1, 1, 2]);
  const line = (z: number, alpha = 1) => ({ a: [-3, 0, z] as [number, number, number], b: [3, 0, z] as [number, number, number], colour: [0, 1, 0] as Rgb, width: 1, alpha });
  const green = [0, 255, 0];
  const outside = Math.round(CX + 2 / UNIT), inside = CX;
  const under = render([cube], "colored", top, { lines: [line(-1)] });          // a line below the cube: hidden where the cube covers it
  assert.ok(same(px(under, outside, CY), green, 2) || same(px(under, outside, CY + 1), green, 2), "visible outside the cube");
  assert.ok(!same(px(under, inside, CY), green, 2) && !same(px(under, inside, CY + 1), green, 2), "hidden under the cube");
  const above = render([cube], "colored", top, { lines: [line(5)] });            // a line above it is seen across the top
  assert.ok(same(px(above, inside, CY), green, 2) || same(px(above, inside, CY + 1), green, 2));
  const xray = render([cube], "colored", top, { lines: [{ ...line(-1), depthTest: false }] });
  assert.ok(same(px(xray, inside, CY), green, 2) || same(px(xray, inside, CY + 1), green, 2));
  const faint = render([], "colored", top, { lines: [line(0, 0.5)] });
  const f = px(faint, CX, CY), g = px(faint, CX, CY + 1);
  assert.ok([f, g].some((p) => p[1] > 40 && p[1] < 200), `${f} ${g}`);              // neither the background nor full green
  const pt = render([cube], "colored", top, { points: [{ p: [0, 0, 2.01], colour: [1, 0, 1], size: 5 }, { p: [0.5, 0.5, -3], colour: [0, 0, 1], size: 5 }] });
  assert.ok(same(px(pt, CX, CY), [255, 0, 255], 2));
  const [bx, by] = [Math.round(CX + 0.5 / UNIT), Math.round(CY - 0.5 / UNIT)];
  assert.ok(!same(px(pt, bx, by), [0, 0, 255], 2), "the point under the cube is hidden");
});
