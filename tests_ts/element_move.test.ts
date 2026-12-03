import assert from "node:assert/strict";
import test from "node:test";
import { canMove, groundOffset, isStill, liftOffset, moveLabel, snapStep } from "../src/client/element_move.js";

test("modelled shapes, walls and stairs offer the move handle; openings and gutters do not", () => {
  for (const c of ["generic", "structural", "stair", "wall", "floor", "roof"]) assert.equal(canMove(c), true, c);
  for (const c of ["door", "window", "gutter", "downpipe", "room", "array"]) assert.equal(canMove(c), false, c);
});

test("a sideways drag snaps the offset to the grid and keeps it level", () => {
  assert.deepEqual(groundOffset([1, 1], [1.26, 0.74], 0.1), [0.3, -0.3, 0]);
  assert.deepEqual(groundOffset([0, 0], [0.26, 0.04], 0.05), [0.25, 0.05, 0]);
});

test("with snapping off the offset follows the pointer exactly", () => {
  assert.deepEqual(groundOffset([0, 0], [0.123456, -0.2], null), [0.123456, -0.2, 0]);
});

test("three steps are exactly 0.3, not 0.30000000000000004", () => {
  assert.equal(snapStep(0.3000001, 0.1), 0.3);
  assert.equal(snapStep(0.29, 0.1), 0.3);
});

test("a lift up the screen raises the element and a lift down lowers it", () => {
  assert.deepEqual(liftOffset(100, 0.01, 0.05), [0, 0, 1]);
  assert.deepEqual(liftOffset(-52, 0.01, 0.05), [0, 0, -0.5]);
});

test("a tiny drag that snaps back to nothing counts as no move", () => {
  assert.equal(isStill(groundOffset([0, 0], [0.02, 0.01], 0.1)), true);
  assert.equal(isStill(groundOffset([0, 0], [0.06, 0], 0.1)), false);
});

test("the label speaks millimetres", () => {
  assert.equal(moveLabel([1.5, -0.25, 0]), "Move 1500, -250, 0 mm");
});
