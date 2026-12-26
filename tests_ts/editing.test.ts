// Selecting with a box, moving an element, and the curve tools.
import assert from "node:assert/strict";
import test from "node:test";
import { describe, it } from "node:test";
import { boxSelect, combine, onScreen, ringSegments, segmentInBox, type BoxShape } from "../src/client/box_select.js";
import { canMove, groundOffset, isStill, liftOffset, moveLabel, snapStep } from "../src/client/element_move.js";
import { arcPoints, entityBounds, entityDistance, entityOutline, gripAt, grips, hatchContains, hatchLoops, snapPoint } from "../src/client/geom2d.js";
import { HOME_VIEW, cameraMatrices, type Camera, type Pt3 } from "../src/client/math3d.js";
import type { Entity, Pt } from "../src/client/types.js";

// ----------------------------------------------------------------------------------------------------
{ // box select
  const rect = (id: string, x: number, y: number, w: number, h: number): BoxShape => ({ id, segments: ringSegments([[x, y], [x + w, y], [x + w, y + h], [x, y + h]]) });
  const walls = [rect("south", 0, 0, 100, 2), rect("east", 98, 0, 2, 80), rect("desk", 20, 20, 10, 10), rect("floor", 0, 0, 100, 80)];

  describe("the selection box", () => {
    it("dragged to the right takes only what is wholly inside, whichever way it goes up or down", () => {
      assert.deepEqual(boxSelect(walls, [10, 10], [40, 40]), ["desk"]);
      assert.deepEqual(boxSelect(walls, [10, 40], [40, 10]), ["desk"]);
      assert.deepEqual(boxSelect(walls, [-1, -1], [101, 5]), ["south"]);
      assert.deepEqual(boxSelect(walls, [-1, -1], [101, 81]), ["south", "east", "desk", "floor"]);
    });
    it("dragged to the left takes what it touches, but not a floor that only surrounds it", () => {
      assert.deepEqual(boxSelect(walls, [40, 40], [25, 25]), ["desk"]);
      assert.deepEqual(boxSelect(walls, [105, 30], [25, 25]), ["east", "desk", "floor"]);
      assert.deepEqual(boxSelect(walls, [70, 60], [60, 50]), []);
    });
    it("treats an element in several pieces as one", () => {
      const wall = [rect("w", 0, 0, 10, 2), rect("w", 20, 0, 10, 2)];
      assert.deepEqual(boxSelect(wall, [-1, -1], [12, 5]), [], "half a wall is not a wall");
      assert.deepEqual(boxSelect(wall, [12, 5], [5, -1]), ["w"]);
      assert.deepEqual(boxSelect(wall, [-1, -1], [31, 5]), ["w"]);
    });
    it("finds a line that crosses the box without an end in it", () => {
      assert.ok(segmentInBox([[-10, 5], [20, 5]], [0, 0], [10, 10]));
      assert.ok(segmentInBox([[-5, 5], [5, 15]], [0, 0], [10, 10]));
      assert.ok(!segmentInBox([[-10, 5], [5, 25]], [0, 0], [10, 10]), "its bounds overlap the box, the line does not");
      assert.ok(!segmentInBox([[20, 0], [20, 10]], [0, 0], [10, 10]));
    });
    it("adds with Shift and replaces without, with nothing twice", () => {
      assert.deepEqual(combine(["a", "b"], ["b", "c"], true), ["a", "b", "c"]);
      assert.deepEqual(combine(["a", "b"], ["c"], false), ["c"]);
    });
    it("takes lines, circles, texts and hatches of a drawing by what is drawn", () => {
      const e = (kind: string, geometry: Record<string, unknown>): Entity => ({ id: kind, kind, layer: "0", geometry } as Entity);
      const take = (en: Entity, a: Pt, b: Pt): boolean => boxSelect([{ id: en.id, segments: entityOutline(en) }], a, b).length === 1;
      const circle = e("circle", { center: [50, 50], radius: 10 });
      assert.ok(take(circle, [39, 39], [61, 61])); assert.ok(!take(circle, [45, 45], [61, 61])); assert.ok(take(circle, [61, 61], [45, 45]));
      assert.ok(!take(circle, [53, 53], [47, 47]), "inside the circle, touching nothing");
      const text = e("text", { position: [0, 0], height: 10, text: "AB" });
      assert.ok(take(text, [-1, -1], [13, 11])); assert.ok(!take(text, [-1, -1], [8, 11])); assert.ok(take(text, [8, 5], [-1, -1]));
      assert.ok(take(e("line", { start: [0, 0], end: [10, 10] }), [6, 6], [4, 4]));
    });
    it("sees the model as the camera does, and never encloses what is partly behind it", () => {
      const camera: Camera = { ...HOME_VIEW, target: [0, 0, 0], distance: 10, yaw: 0, pitch: 0, ortho: false };
      const m = cameraMatrices(camera, 800, 600, 10).viewProjection;
      const cube: Array<readonly [Pt3, Pt3]> = [[[-1, 0, -1], [1, 0, -1]], [[1, 0, -1], [1, 0, 1]], [[1, 0, 1], [-1, 0, 1]], [[-1, 0, 1], [-1, 0, -1]]];
      const seen = onScreen(cube, m, 800, 600);
      assert.ok(seen.whole);
      const xs = seen.segments.flat().map((p) => p[0]), ys = seen.segments.flat().map((p) => p[1]);
      assert.ok(Math.abs(Math.min(...xs) + Math.max(...xs) - 800) < 1e-3 && Math.abs(Math.min(...ys) + Math.max(...ys) - 600) < 1e-3, "a square about the target is in the middle of the picture");
      const through = onScreen([[[0, -50, 0], [0, 50, 1]]], m, 800, 600);
      assert.equal(through.whole, false);
      assert.equal(through.segments.length, 1, "the part in front is still there to be touched");
      assert.ok(through.segments.flat().flat().every(Number.isFinite));
      assert.equal(onScreen([[[0, 50, 0], [0, 60, 1]], [[0, -50, 0], [0, -60, 1]]], m, 800, 600).segments.length, 1, "what is wholly behind the camera is not there");
    });
  });
}

// ----------------------------------------------------------------------------------------------------
{ // element move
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
}

// ----------------------------------------------------------------------------------------------------
{ // modify
  const arc: Entity = { id: "a", kind: "arc", layer: "0", geometry: { center: [0, 0], radius: 10, start_angle: 0, end_angle: Math.PI / 2 } };
  const rect = (id: string, x: number, y: number, w: number, h: number): Entity => ({ id, kind: "polyline", layer: "0", geometry: { points: [[x, y], [x + w, y], [x + w, y + h], [x, y + h]], closed: true } });
  const hatchOf = (loops: Array<Record<string, unknown>>): Entity => ({ id: "h", kind: "hatch", layer: "0", geometry: { boundary: loops, pattern: "solid" } });

  describe("arcs", () => {
    it("samples from the start angle to the end angle counter-clockwise", () => {
      const pts = arcPoints(arc.geometry);
      assert.deepEqual(pts[0]?.map(Math.round), [10, 0]);
      const last = pts[pts.length - 1]!;
      assert.ok(Math.abs(last[0]) < 1e-9 && Math.abs(last[1] - 10) < 1e-9);
      assert.ok(pts.every((p) => Math.abs(Math.hypot(p[0], p[1]) - 10) < 1e-9));
    });
    it("wraps an end angle below the start angle round a full turn", () => {
      const pts = arcPoints({ center: [0, 0], radius: 1, start_angle: 3 * Math.PI / 2, end_angle: Math.PI / 2 });
      const last = pts[pts.length - 1]!;
      assert.ok(Math.abs(last[1] - 1) < 1e-9);
      assert.ok(pts.some((p) => p[0] > 0.99), "passes through angle 0 on the way");
    });
    it("is hit near the arc but not on the missing part of the circle", () => {
      assert.ok(entityDistance(arc, [7.07, 7.07]) < 0.1);
      assert.ok(entityDistance(arc, [-10, 0]) > 10);
    });
    it("has bounds of its own sweep, and snaps to its ends and centre", () => {
      const b = entityBounds(arc)!;
      assert.ok(Math.abs(b[0][0]) < 1e-9 && Math.abs(b[1][0] - 10) < 1e-9 && Math.abs(b[1][1] - 10) < 1e-9);
      assert.equal(snapPoint([10.2, 0.1], [arc], 1, null).kind, "end");
      assert.equal(snapPoint([0.1, 0.1], [arc], 1, null).kind, "center");
    });
  });

  describe("hatches", () => {
    const outer = { kind: "polygon", points: [[0, 0], [10, 0], [10, 10], [0, 10]] };
    const hole = { kind: "polygon", points: [[4, 4], [6, 4], [6, 6], [4, 6]] };
    it("contains points by the even-odd rule, leaving holes open", () => {
      const h = hatchOf([outer, hole]);
      assert.equal(hatchContains(h, [1, 1]), true);
      assert.equal(hatchContains(h, [5, 5]), false);
      assert.equal(hatchContains(h, [11, 5]), false);
    });
    it("reads circle outlines and is picked only by its fill", () => {
      const h = hatchOf([{ kind: "circle", center: [0, 0], radius: 5 }]);
      assert.equal(hatchLoops(h)[0]?.length, 64);
      assert.equal(entityDistance(h, [1, 1]), 0);
      assert.equal(entityDistance(h, [9, 0]), Infinity);
    });
    it("has the bounds of its outline", () => {
      assert.deepEqual(entityBounds(hatchOf([outer])), [[0, 0], [10, 10]]);
    });
  });

  describe("grips", () => {
    it("gives a line two ends that each move only themselves", () => {
      const e: Entity = { id: "l", kind: "line", layer: "0", geometry: { start: [0, 0], end: [10, 0] } };
      const g = grips(e);
      assert.equal(g.length, 2);
      assert.deepEqual(g[0]!.geometry([1, 2]), { start: [1, 2], end: [10, 0] });
      assert.deepEqual(g[1]!.geometry([3, 4]), { start: [0, 0], end: [3, 4] });
    });
    it("gives a polyline a grip per vertex, replacing just that vertex", () => {
      const g = grips(rect("r", 0, 0, 4, 2));
      assert.equal(g.length, 4);
      assert.deepEqual(g[2]!.geometry([9, 9]), { points: [[0, 0], [4, 0], [9, 9], [0, 2]] });
    });
    it("gives a circle a centre grip and a radius grip", () => {
      const e: Entity = { id: "c", kind: "circle", layer: "0", geometry: { center: [5, 5], radius: 3 } };
      const g = grips(e);
      assert.deepEqual(g[0]!.geometry([6, 7]), { center: [6, 7], radius: 3 });
      assert.deepEqual(g[1]!.at, [8, 5]);
      assert.deepEqual(g[1]!.geometry([5, 9]), { center: [5, 5], radius: 4 });
    });
    it("has none for shapes it cannot edit, and finds the nearest within a tolerance", () => {
      assert.deepEqual(grips(arc), []);
      assert.deepEqual(grips(hatchOf([])), []);
      const g = grips({ id: "l", kind: "line", layer: "0", geometry: { start: [0, 0], end: [10, 0] } });
      assert.equal(gripAt(g, [9.5, 0.3], 1), 1);
      assert.equal(gripAt(g, [5, 0], 1), -1);
    });
  });
}
