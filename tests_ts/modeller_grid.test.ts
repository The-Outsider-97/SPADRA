import assert from "node:assert/strict";
import { test } from "node:test";
import type { Camera } from "../src/client/math3d.js";
import { constructionFrame } from "../src/client/modeller_plane.js";
import { displaySpacing, formatGridSize, gridLines, gridSpacing, MAX_LINES, snapIncrement, unitsPerPixelAtTarget } from "../src/client/modeller_grid.js";

const near = (a: number, b: number, tol = 1e-9): void => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
const top: Camera = { yaw: 0, pitch: Math.PI / 2, distance: 1000, target: [0, 0, 0], ortho: true };

test("the spacing is the fixed one in the model's unit, or the 3D ground's 100 mm when automatic", () => {
  const auto = gridSpacing({ fixedMm: null }, "mm"); assert.equal(auto.step, 100); assert.equal(auto.auto, true);
  assert.equal(gridSpacing({ fixedMm: null }, "m").step, 0.1);
  const fixed = gridSpacing({ fixedMm: 250 }, "cm"); assert.equal(fixed.step, 25); assert.equal(fixed.auto, false);
  assert.equal(gridSpacing({ fixedMm: 50 }, "furlong").step, 50);                      // an unknown unit is read as millimetres, never as NaN
});

test("the readout is SPADRA's own text", () => {
  assert.equal(formatGridSize(100, "mm"), "100.0 mm");
  assert.equal(formatGridSize(0.1, "m"), "0.1 m");
  assert.equal(`Grid = ${formatGridSize(12.5, "cm")}`, "Grid = 12.5 cm");
});

test("lines that can be told apart are drawn at the step itself", () => {
  assert.deepEqual(displaySpacing(100, 5), { display: 100, collapsed: false });         // 20 px apart
  assert.deepEqual(displaySpacing(100, 12.5), { display: 100, collapsed: false });      // exactly 8 px apart
});

test("lines that would crowd are drawn at the step times 1, 2, 5, 10 ... and always a whole multiple of it", () => {
  assert.deepEqual(displaySpacing(100, 50), { display: 500, collapsed: true });         // 2 px apart: x5 gives 10 px
  assert.deepEqual(displaySpacing(100, 20), { display: 200, collapsed: true });         // 5 px apart: x2 gives 10 px
  for (const upp of [3, 7, 13, 31, 77, 130, 999, 12345]) {
    const d = displaySpacing(30, upp);
    near(d.display / 30, Math.round(d.display / 30), 1e-9);
    assert.ok(d.display / upp >= 8 - 1e-9, `${d.display} at ${upp}`);
  }
});

test("bad numbers never produce NaN or a zero spacing", () => {
  for (const [s, u] of [[0, 1], [-5, 1], [NaN, 1], [100, 0], [100, NaN], [Infinity, 1]] as const) {
    const d = displaySpacing(s, u); assert.ok(Number.isFinite(d.display) && d.display > 0, `${s},${u}`);
  }
});

test("the pointer snaps to what is drawn", () => {
  assert.equal(snapIncrement(100, 5), 100);
  assert.equal(snapIncrement(100, 50), 500);
});

test("one pixel spans the same distance in the two projections at the target", () => {
  near(unitsPerPixelAtTarget({ distance: 1000 }, 600), (2 * 1000 * Math.tan(Math.PI / 8)) / 600);
});

test("the lines lie on the construction plane, count from the world origin, and mark every tenth", () => {
  const f = constructionFrame(top), lines = gridLines(f, top, 800, 600, 100);
  assert.ok(lines.length > 0 && lines.length <= 2 * (MAX_LINES + 2));
  for (const l of lines) { near(l.a[2], 0); near(l.b[2], 0); }
  const v = lines.filter((l) => l.along === "v");
  for (const l of v) near(l.a[0] / 100, Math.round(l.a[0] / 100));                    // every vertical line is at a multiple of 100 in x
  const zero = v.find((l) => Math.abs(l.a[0]) < 1e-9)!; assert.equal(zero.major, true);
  assert.equal(v.find((l) => Math.abs(l.a[0] - 100) < 1e-9)!.major, false);
});

test("a raised work plane carries the grid with it, and an axis view's plane is the one looked at", () => {
  const f = constructionFrame(top, { origin: [0, 0, 250], normal: [0, 0, 1] });
  for (const l of gridLines(f, top, 800, 600, 100)) near(l.a[2], 250);
  const front: Camera = { yaw: 0, pitch: 0, distance: 1000, target: [0, 0, 0], ortho: true };
  for (const l of gridLines(constructionFrame(front), front, 800, 600, 100)) { near(l.a[1], 0); near(l.b[1], 0); }
});

test("a far zoom-out keeps the line count bounded", () => {
  const far: Camera = { ...top, distance: 1e7 };
  assert.ok(gridLines(constructionFrame(far), far, 800, 600, 100).length <= 2 * (MAX_LINES + 2));
  assert.deepEqual(gridLines(constructionFrame(top), top, 800, 600, 0), []);
});
