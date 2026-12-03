import assert from "node:assert/strict";
import { test } from "node:test";
import { DEFAULT_WORLD, hexOf, loadWorld, otherWorld, saveWorld, WORLD_IDS, WORLD_KEY, WORLDS } from "../src/client/modeller_world.js";

const luma = (c: readonly number[]): number => 0.2126 * c[0]! + 0.7152 * c[1]! + 0.0722 * c[2]!;

test("Modeller opens in the dark world, and the switch goes to the other one and back", () => {
  assert.equal(DEFAULT_WORLD, "dark");
  assert.equal(otherWorld("dark"), "light"); assert.equal(otherWorld("light"), "dark");
  assert.deepEqual([...WORLD_IDS].sort(), ["dark", "light"]);
});

test("the dark world is as dark as 3ds Max's (a mid-dark grey) and the light one is light; lines stay readable on each", () => {
  const dark = WORLDS.dark, light = WORLDS.light;
  assert.ok(luma(dark.background) < 0.3 && luma(dark.background) > 0.12, "dark grey, not black");
  assert.ok(luma(light.background) > 0.85);
  for (const w of [dark, light]) {
    assert.ok(Math.abs(luma(w.edge) - luma(w.background)) > 0.45, `${w.id}: edges contrast with the background`);
    assert.ok(Math.abs(luma(w.gridMajor) - luma(w.background)) > 0.08, `${w.id}: major grid lines can be seen`);
    assert.ok(Math.abs(luma(w.gridMajor) - luma(w.background)) >= Math.abs(luma(w.gridMinor) - luma(w.background)), `${w.id}: major lines are the stronger ones`);
    assert.ok(w.gridMajorAlpha >= w.gridMinorAlpha);
  }
});

test("the axes keep their usual colours in both worlds: x reddish, y greenish, z bluish", () => {
  for (const w of Object.values(WORLDS)) {
    assert.ok(w.axisX[0] > w.axisX[1] && w.axisX[0] > w.axisX[2], `${w.id} x`);
    assert.ok(w.axisY[1] > w.axisY[0] && w.axisY[1] > w.axisY[2], `${w.id} y`);
    assert.ok(w.axisZ[2] > w.axisZ[0] && w.axisZ[2] > w.axisZ[1], `${w.id} z`);
  }
});

test("the choice is remembered, and a missing, damaged or unavailable store falls back to dark", () => {
  const mem = new Map<string, string>();
  assert.equal(loadWorld((k) => mem.get(k) ?? null), "dark");
  assert.equal(saveWorld("light", (k, v) => { mem.set(k, v); }), true);
  assert.equal(mem.get(WORLD_KEY), "light");
  assert.equal(loadWorld((k) => mem.get(k) ?? null), "light");
  mem.set(WORLD_KEY, "purple"); assert.equal(loadWorld((k) => mem.get(k) ?? null), "dark");
  assert.equal(loadWorld(() => { throw new Error("no storage"); }), "dark");
  assert.equal(saveWorld("dark", () => { throw new Error("full"); }), false);
});

test("hexOf writes a palette colour for CSS", () => {
  assert.equal(hexOf([1, 0, 0.5]), "#ff0080");
  assert.equal(hexOf(WORLDS.dark.background), "#373737");
});
