import assert from "node:assert/strict";
import { test } from "node:test";
import { hasGlyph } from "../../tools/web/src/icons.js";
import { registerSpadraGlyphs } from "../src/client/icons.js";
import { shapePaths, swingPath } from "../src/client/projection.js";
import type { PlanSymbol } from "../src/client/types.js";

const TYPES = ["fixed", "casement", "tilt_turn", "awning", "hopper", "sliding_h", "sliding_v"];

test("each of the seven window types has its own picture, under the name the server sends", () => {
  registerSpadraGlyphs();
  for (const t of TYPES) assert.ok(hasGlyph(`window-${t}`), t);
});

test("a window's sliding sash draws its leaf, its track and its arrow with the same dashes as a door's", () => {
  const sym: PlanSymbol = {
    kind: "window",
    shapes: [
      { t: "poly", p: [[0, 0], [600, 0], [600, 40], [0, 40]], role: "leaf", dash: false },
      { t: "poly", p: [[600, 0], [1200, 0], [1200, 40], [600, 40]], role: "pocket", dash: true },
      { t: "line", p: [[0, -20], [1200, -20]], role: "track", dash: true },
      { t: "arrow", p: [[300, 80], [900, 80]], role: "arrow", dash: false },
    ] as PlanSymbol["shapes"],
  };
  const paths = shapePaths(sym);
  assert.equal(paths.length, 4);
  assert.deepEqual(paths.map((x) => x.dash), ["", "5 4", "10 3 2 3", ""]);
  assert.ok(paths[0]!.d.endsWith("Z"));                                  // a leaf is closed
  assert.ok(!paths[2]!.d.endsWith("Z"));                                 // a track is a line
  assert.equal((paths[3]!.d.match(/M/g) ?? []).length, 3);               // the arrow: its shaft and the two strokes of its head
});

test("a paired casement draws one swing per sash: the first in the symbol, the second in `more`", () => {
  const one = { hinge: [0, 0] as [number, number], leaf_end: [500, 0] as [number, number], radius: 500, start_angle: 0, end_angle: Math.PI / 2 };
  const sym: PlanSymbol = { kind: "window", ...one, more: [{ hinge: [1000, 0], leaf_end: [500, 0], radius: 500, start_angle: Math.PI / 2, end_angle: Math.PI }] };
  const d = swingPath(sym);
  assert.equal((d.match(/A/g) ?? []).length, 2);
  assert.equal(swingPath({ kind: "window" }), "");                         // a fixed window has no swing, and says nothing
});
