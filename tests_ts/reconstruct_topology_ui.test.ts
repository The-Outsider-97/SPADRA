import { test } from "node:test";
import assert from "node:assert/strict";
import { changeText, wallStateStyle } from "../src/client/reconstruct_ui.js";

test("every recorded change of a wall reads as words, with its size", () => {
  assert.equal(changeText({ change: "joined", end: "a", to: "w1", moved_mm: 10.0332, junction: "L" }), "start joined to w1 (moved 10.03 mm, L junction)");
  assert.equal(changeText({ change: "joined", end: "b", to: "w3", moved_mm: 0, junction: "T" }), "end joined to w3 (moved 0 mm, T junction)");
  assert.equal(changeText({ change: "axis_aligned", axis: "vertical", rotated_deg: 0.3807 }), "straightened onto the vertical axis (turned 0.38°)");
  assert.equal(changeText({ change: "shared_line", shifted_mm: 12 }), "moved 12 mm onto the line of a parallel wall");
  assert.equal(changeText({ change: "merged", with_wall: "w9", offset_mm: 3 }), "merged with w9 (same line, overlapping)");
  assert.equal(changeText({ change: "something_new", amount: 2 }), "change something_new, amount 2");
});

test("wall states differ by line pattern, not only by colour", () => {
  const patterns = ["observed", "reconstructed", "inferred"].map((s) => wallStateStyle(s).dash);
  assert.deepEqual(patterns, ["solid", "dashed", "dotted"]);
  assert.notEqual(wallStateStyle("inferred").colour, wallStateStyle("observed").colour);
  assert.equal(wallStateStyle(undefined).label, "as drawn");
  assert.equal(wallStateStyle("unresolved_end").label, "an end meets nothing");
});
