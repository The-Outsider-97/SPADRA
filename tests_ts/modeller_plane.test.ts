import assert from "node:assert/strict";
import { test } from "node:test";
import type { Camera, Pt3 } from "../src/client/math3d.js";
import { standardViews } from "../src/client/view_presets.js";
import {
  clean, constructionFrame, frameFromNormal, fromPlane, heightOnAxis, hitPlane, pointerOnPlane, pointerRay, snapOnPlane, snapValue, squareToAxes, toPlane,
} from "../src/client/modeller_plane.js";

const W = 800, H = 600, EXTENT = 10;
const near = (a: number, b: number, tol = 1e-6): void => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
const nearPt = (a: readonly number[], b: readonly number[], tol = 1e-6): void => a.forEach((x, i) => near(x, b[i]!, tol));
const cam = (view: "top" | "front" | "right" | "left" | "back" | "bottom", ortho = true): Camera => {
  const v = standardViews().find((x) => x.id === view)!;
  return { yaw: v.yaw, pitch: v.pitch, distance: 10, target: [0, 0, 0], ortho };
};
const halfH = (c: Camera): number => c.distance * Math.tan(Math.PI / 8);

test("a pointer in the Top view lands where the pixel is, on the ground", () => {
  const c = cam("top"), f = constructionFrame(c);
  assert.equal(f.name, "Top plane");
  const ray = pointerRay(c, W, H, EXTENT, W / 2 + 100, H / 2 - 60)!;
  const hit = hitPlane(ray, f)!;
  const unit = halfH(c) / (H / 2);
  near(hit.point[0], 100 * unit, 1e-6); near(hit.point[1], 60 * unit, 1e-6); near(hit.point[2], 0, 1e-9);
});

test("a pointer in the Front view lands on the plane y = 0 with screen up as +z", () => {
  const c = cam("front"), f = constructionFrame(c);
  assert.equal(f.name, "Front plane");
  const ray = pointerRay(c, W, H, EXTENT, W / 2 - 50, H / 2 - 80)!;
  const hit = hitPlane(ray, f)!, unit = halfH(c) / (H / 2);
  near(hit.point[0], -50 * unit); near(hit.point[1], 0, 1e-9); near(hit.point[2], 80 * unit);
});

test("every axis view builds an orthonormal right-handed frame", () => {
  for (const v of ["top", "bottom", "front", "back", "left", "right"] as const) {
    const f = constructionFrame(cam(v));
    near(f.u[0] * f.v[0] + f.u[1] * f.v[1] + f.u[2] * f.v[2], 0);
    const c: Pt3 = [f.u[1] * f.v[2] - f.u[2] * f.v[1], f.u[2] * f.v[0] - f.u[0] * f.v[2], f.u[0] * f.v[1] - f.u[1] * f.v[0]];
    nearPt(c, f.n);
  }
});

test("a free view draws on the ground plane; a raised work plane moves it", () => {
  const free: Camera = { yaw: 0.6, pitch: 0.5, distance: 10, target: [0, 0, 0], ortho: false };
  const f = constructionFrame(free);
  assert.equal(f.name, "Ground plane"); nearPt(f.n, [0, 0, 1]);
  const raised = constructionFrame(free, { origin: [0, 0, 250], normal: [0, 0, 1] });
  near(raised.origin[2], 250);
  const top = constructionFrame(cam("top"), { origin: [0, 0, 250], normal: [0, 0, 1] });
  near(top.origin[2], 250);
});

test("a ray running along the plane, or hitting behind the eye, or far away is refused", () => {
  const f = frameFromNormal([0, 0, 0], [0, 0, 1]);
  assert.equal(hitPlane({ origin: [0, 0, 5], dir: [1, 0, 0] }, f), null);
  assert.equal(hitPlane({ origin: [0, 0, 5], dir: [0, 0, 1] }, f), null);
  assert.equal(hitPlane({ origin: [0, 0, 5], dir: [0, 0, -1] }, f, 1), null);
  assert.ok(hitPlane({ origin: [0, 0, 5], dir: [0, 0, -1] }, f, 10));
});

test("snapping is absolute on a plane square to the axes, including negative coordinates", () => {
  const f = frameFromNormal([0, 0, 0], [0, 0, 1]);
  assert.ok(squareToAxes(f));
  const p = snapOnPlane(f, -149, 251, { on: true, step: 100 });
  nearPt(p.point, [-100, 300, 0]);
  const half = snapOnPlane(f, -150, 150, { on: true, step: 100 });
  nearPt(half.point, [-200, 200, 0]);                       // halves round away from zero, symmetrically
  const off = snapOnPlane(f, -149.123, 251.5, { on: false, step: 100 });
  nearPt(off.point, [-149.123, 251.5, 0]);
});

test("a raised plane snaps in x and y, and its height is kept", () => {
  const f = frameFromNormal([0, 0, 300], [0, 0, 1]);
  const p = snapOnPlane(f, 130, -40, { on: true, step: 100 });
  nearPt(p.point, [100, 0, 300]);
});

test("a plane that is not square to the axes snaps from its own origin", () => {
  const s = Math.SQRT1_2;
  const f = frameFromNormal([50, 0, 0], [s, 0, s]);
  assert.ok(!squareToAxes(f));
  const p = snapOnPlane(f, 130, 70, { on: true, step: 100 });
  near(p.s, 100); near(p.t, 100);
});

test("scalar values snap symmetrically and never give negative zero", () => {
  assert.equal(snapValue(149, { on: true, step: 100 }), 100);
  assert.equal(snapValue(-151, { on: true, step: 100 }), -200);
  assert.ok(Object.is(snapValue(-10, { on: true, step: 100 }), 0));
  assert.equal(snapValue(12.3456789012, { on: false, step: 100 }), 12.345678901);
  assert.equal(snapValue(77, { on: true, step: 0 }), 77);           // an invalid step is ignored, not divided by
  assert.equal(snapValue(77, { on: true, step: NaN }), 77);
  assert.equal(clean(-0), 0);
});

test("to and from plane coordinates agree", () => {
  const f = frameFromNormal([10, 20, 30], [1, 1, 1]);
  const p = fromPlane(f, 3, -4, 5), c = toPlane(f, p);
  near(c.s, 3); near(c.t, -4); near(c.h, 5);
});

test("height from a ray: a worked example, and the along-the-axis case", () => {
  // eye at (10, 0, 0) looking along -x at the line x=0,y=0 (base at the origin, axis +z): the ray through height 7 returns 7
  near(heightOnAxis({ origin: [10, 0, 0], dir: [-1, 0, 0] }, [0, 0, 0], [0, 0, 1])!, 0);
  const d: Pt3 = [-10, 0, 7]; const len = Math.hypot(...d);
  near(heightOnAxis({ origin: [10, 0, 0], dir: [d[0] / len, 0, d[2] / len] }, [0, 0, 0], [0, 0, 1])!, 7);
  const d2: Pt3 = [-10, 0, -4]; const l2 = Math.hypot(...d2);
  near(heightOnAxis({ origin: [10, 0, 0], dir: [d2[0] / l2, 0, d2[2] / l2] }, [0, 0, 0], [0, 0, 1])!, -4);
  assert.equal(heightOnAxis({ origin: [0, 0, 10], dir: [0, 0, -1] }, [0, 0, 0], [0, 0, 1]), null);
});

test("pointerOnPlane returns the snapped hit or null", () => {
  const c = cam("top"), f = constructionFrame(c);
  const ray = pointerRay(c, W, H, EXTENT, W / 2, H / 2)!;
  const hit = pointerOnPlane(ray, f, { on: true, step: 100 })!;
  nearPt(hit.point, [0, 0, 0]);
  assert.equal(pointerOnPlane({ origin: [0, 0, 1], dir: [1, 0, 0] }, f, { on: true, step: 100 }), null);
});
