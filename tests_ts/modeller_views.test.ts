import assert from "node:assert/strict";
import { test } from "node:test";
import { cameraMatrices, cameraUp, transform, type Camera, type Pt3 } from "../src/client/math3d.js";
import { HOME, standardViews, viewLabel, viewOf } from "../src/client/view_presets.js";
import { renderFrame } from "../src/client/modeller_raster.js";
import { MODES, defaultVisual, updatedVisual } from "../src/client/visual_shading.js";
import { SELECT_TITLE, gridReadout } from "../src/client/modeller_grid.js";

const W = 800, H = 600, EXTENT = 4000;
const near = (a: number, b: number, tol = 1e-6): void => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
const screen = (cam: Camera, p: Pt3): [number, number] => { const [x, y, , w] = transform(cameraMatrices(cam, W, H, EXTENT).viewProjection, p); return [(x / w * 0.5 + 0.5) * W, (1 - (y / w * 0.5 + 0.5)) * H]; };
const camOf = (id: string, ortho: boolean): Camera => { const v = standardViews().find((x) => x.id === id)!; return { yaw: v.yaw, pitch: v.pitch, distance: 4000, target: [0, 0, 0], ortho }; };

test("every standard view puts its own right and up axes on the screen's right and up, in orthographic and in perspective", () => {
  assert.deepEqual(standardViews().map((v) => v.id).sort(), ["back", "bottom", "front", "left", "right", "top"]);
  for (const ortho of [true, false]) for (const v of standardViews()) {
    const cam = camOf(v.id, ortho), o = screen(cam, [0, 0, 0]);
    const r = screen(cam, [v.u[0] * 100, v.u[1] * 100, v.u[2] * 100]), u = screen(cam, [v.v[0] * 100, v.v[1] * 100, v.v[2] * 100]);
    assert.ok(r[0] - o[0] > 1 && Math.abs(r[1] - o[1]) < 1e-6, `${v.id} (${ortho ? "ortho" : "persp"}): the right axis runs to the right`);
    assert.ok(o[1] - u[1] > 1 && Math.abs(u[0] - o[0]) < 1e-6, `${v.id} (${ortho ? "ortho" : "persp"}): the up axis runs up`);
    assert.equal(viewOf(cam)?.id, v.id); assert.equal(viewLabel(cam), v.name);
  }
});

test("Top and Front are the views SPADRA's 3D view has: Top shows +X right and +Y up, Front shows +X right and +Z up", () => {
  const top = camOf("top", true), o = screen(top, [0, 0, 0]);
  assert.ok(screen(top, [100, 0, 0])[0] > o[0]); assert.ok(screen(top, [0, 100, 0])[1] < o[1]);
  const front = camOf("front", true), f = screen(front, [0, 0, 0]);
  assert.ok(screen(front, [100, 0, 0])[0] > f[0]); assert.ok(screen(front, [0, 0, 100])[1] < f[1]);
});

test("switching projection at the target keeps the apparent size there", () => {
  const a = camOf("front", true), b = { ...a, ortho: false };
  const wa = screen(a, [500, 0, 0])[0] - screen(a, [0, 0, 0])[0], wb = screen(b, [500, 0, 0])[0] - screen(b, [0, 0, 0])[0];
  near(wa, wb, 1e-6);
});

test("straight over or under the model the up vector is defined (no flip at the pole) and the view is Top or Bottom", () => {
  for (const pitch of [Math.PI / 2, -Math.PI / 2]) for (const yaw of [0, 0.7, 2.1]) {
    const up = cameraUp({ yaw, pitch });
    near(Math.hypot(up[0], up[1], up[2]), 1, 1e-9); assert.ok(up.every(Number.isFinite));
  }
  assert.equal(viewLabel({ yaw: 0.3, pitch: Math.PI / 2 }), "Free", "a yawed top-down view is a free view, not Top");
  assert.equal(viewLabel(HOME), "Home");
});

test("the five display modes are SPADRA's, and each one changes what the rasterizer draws", () => {
  assert.deepEqual([...MODES], ["wireframe", "lined", "realistic", "colored", "gray"]);
  const cube = { id: "a", world: Float64Array.from([-1, -1, 0, 1, -1, 0, 1, 1, 0, -1, 1, 0, -1, -1, 2, 1, -1, 2, 1, 1, 2, -1, 1, 2]),
    indices: Uint32Array.from([0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 1, 2, 6, 1, 6, 5, 2, 3, 7, 2, 7, 6, 3, 0, 4, 3, 4, 7]),
    edges: Uint32Array.from([0, 1, 1, 2, 2, 3, 3, 0, 4, 5, 5, 6, 6, 7, 7, 4, 0, 4, 1, 5, 2, 6, 3, 7]), colour: [0.4, 0.6, 0.8] as [number, number, number] };
  const cam: Camera = { yaw: 0.6, pitch: 0.5, distance: 9, target: [0, 0, 1], ortho: false };
  const frames = new Map(MODES.map((m) => [m, renderFrame({ bodies: [cube], camera: cam, width: 120, height: 90, extent: 4, visual: updatedVisual(defaultVisual(), { mode: m }), background: [1, 1, 1], edgeColour: [0, 0, 0], selectedColour: [1, 0, 0], hoverColour: [0, 0, 1] })] as const));
  const sig = (m: (typeof MODES)[number]): string => { const f = frames.get(m)!; let h = 0; for (let i = 0; i < f.pixels.length; i += 7) h = (h * 31 + f.pixels[i]!) | 0; return String(h); };
  assert.equal(new Set(MODES.map(sig)).size, 5, "no two display modes draw the same picture");
  assert.equal(frames.get("wireframe")!.triangles, 0, "wireframe draws no faces");
  assert.ok(frames.get("wireframe")!.edges > 0); assert.ok(frames.get("lined")!.edges > 0); assert.equal(frames.get("realistic")!.edges, 0);
  assert.equal(frames.get("realistic")!.shadows, true);
});

test("the bottom bar's strings: the selection levels have tooltips and the grid readout reads like SPADRA's", () => {
  assert.deepEqual(Object.keys(SELECT_TITLE), ["object", "vertex", "edge", "face"]);
  assert.equal(gridReadout(100, "mm"), "Grid = 100.0 mm");
});
