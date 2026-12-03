import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { candidateHint, cycle, markerKind, parseValue, planSentence, stateTitle, type DimCandidate, type DimInfo, type DimRef } from "../src/client/dimension_ui.js";
import { edgeSnap, grips, guideSegments, textAnchor } from "../src/client/geom2d.js";
import type { Entity } from "../src/client/types.js";

const ref = (kind: DimRef["kind"]): DimRef => ({ kind, label: `${kind} ref`, element: kind === "free" ? null : "w1", point: [0, 0], movable: kind !== "free" && kind !== "lost", why: null });
const cand = (index: number, label: string, associative = true): DimCandidate => ({ index, associative, kind: "face", label, element: associative ? "w" : null, point: [0, 0], movable: true, why: null });
const info = (kind: DimInfo["kind"]): DimInfo => ({ id: "d", kind, mode: "editable", locked: false, locked_value: null, anchor: null, value: 100, refs: [ref("face"), ref("face")], chain: null, index: null,
  role: null, eq: null, eq_show: false, orientation: "aligned" });

describe("typing a value over a dimension", () => {
  it("reads plain numbers, a decimal comma, grouped digits and the project's own unit", () => {
    assert.equal(parseValue("4000", "mm"), 4000);
    assert.equal(parseValue(" 4 000 mm ", "mm"), 4000);
    assert.equal(parseValue("3,5", "m"), 3.5);
    assert.equal(parseValue("-2", "mm"), -2);
  });
  it("refuses everything else (a formula, a different unit, an empty field)", () => {
    for (const bad of ["", "abc", "4 m", "1e3", "=3*2", "4..5", "--4"]) assert.equal(parseValue(bad, "mm"), null, bad);
  });
  it("says what would move, or why not, and never claims a change that is not asked for", () => {
    assert.equal(planSentence(null, null, 100), "Type a number.");
    assert.match(planSentence(null, 0, 100), /greater than zero/);
    assert.equal(planSentence(null, 100, 100), "No change.");
    assert.equal(planSentence(null, 120, 100), "Checking…");
    assert.equal(planSentence({ ok: true, reason: null, summary: "Basic Wall face stays; Basic Wall moves", current: 100, target: 120, stationary: 0, movable: 1 }, 120, 100), "Basic Wall face stays; Basic Wall moves");
    assert.equal(planSentence({ ok: false, reason: "Locked", current: 100, target: 120, stationary: null, movable: null }, 120, 100), "Locked");
  });
});

describe("what a dimension point attaches to", () => {
  it("steps through the candidates and comes back round", () => {
    assert.equal(cycle(0, 3), 1);
    assert.equal(cycle(2, 3), 0);
    assert.equal(cycle(0, 1), 0);
    assert.equal(cycle(0, 0), 0);
  });
  it("names the candidate, says whether it follows the model and how to see the others", () => {
    const list = [cand(0, "Basic Wall face"), cand(1, "Basic Wall centre line"), cand(-1, "Independent point", false)];
    assert.equal(candidateHint(list, 0), "Basic Wall face: follows the model · Tab: next (1/3)");
    assert.equal(candidateHint(list, 2), "Independent point: stays where it is · Tab: next (3/3)");
    assert.equal(candidateHint([cand(-1, "Independent point", false)], 0), "Independent point: stays where it is");
    assert.equal(candidateHint([], 0), "");
  });
  it("draws each reference as what it is", () => {
    assert.equal(markerKind(ref("face")), "associative");
    assert.equal(markerKind(ref("corner")), "associative");
    assert.equal(markerKind(ref("free")), "independent");
    assert.equal(markerKind(ref("lost")), "lost");
  });
  it("describes every state in words", () => {
    for (const kind of ["editable", "driving", "reference", "independent", "invalid"] as const) assert.ok(stateTitle(info(kind)).length > 10, kind);
  });
});

describe("where a dimension's figure sits and how it is drawn", () => {
  it("puts an aligned dimension's figure at the middle of its line, on the side it was placed", () => {
    const m = textAnchor({ dim_type: "aligned", p1: [0, 0], p2: [100, 0], dimline_point: [10, 30] });
    assert.deepEqual(m?.at.map((n) => Math.round(n)), [50, 30]);
    assert.equal(m?.angle, 0);
  });
  it("puts a horizontal or vertical dimension's figure midway between its points along its own direction", () => {
    const h = textAnchor({ dim_type: "linear", p1: [0, 0], p2: [100, 40], dimline_point: [10, 70], angle: 0 });
    assert.deepEqual(h?.at.map((n) => Math.round(n)), [50, 70]);
    const v = textAnchor({ dim_type: "linear", p1: [0, 0], p2: [40, 100], dimline_point: [90, 10], angle: Math.PI / 2 });
    assert.deepEqual(v?.at.map((n) => Math.round(n)), [90, 50]);
  });
  it("has nothing to say about geometry that is not a dimension", () => {
    assert.equal(textAnchor({ dim_type: "aligned" }), null);
  });
  it("previews the dimension as it will be placed in each direction", () => {
    const h = guideSegments([0, 0], [100, 40], [10, 70], "horizontal");
    assert.deepEqual(h[2], [[0, 70], [100, 70]]);
    const v = guideSegments([0, 0], [40, 100], [90, 10], "vertical");
    assert.deepEqual(v[2], [[90, 0], [90, 100]]);
    const a = guideSegments([0, 0], [100, 0], [10, 30], "aligned");
    assert.deepEqual(a[2], [[0, 30], [100, 30]]);
    assert.deepEqual(guideSegments([5, 5], [5, 5], [0, 0], "aligned"), []);
  });
});

describe("the grips of a dimension", () => {
  const dim = (extra: Record<string, unknown>): Entity => ({ id: "d", kind: "dimension", layer: "0", geometry: { p1: [0, 0], p2: [100, 0], dimline_point: [0, 30], ...extra } });
  it("has one on each reference and one on the line, for aligned and linear dimensions", () => {
    for (const dim_type of ["aligned", "linear"]) {
      const list = grips(dim({ dim_type, angle: 0 }));
      assert.equal(list.length, 3);
      assert.deepEqual(list[0]?.geometry([5, 5]), { p1: [5, 5], p2: [100, 0], dimline_point: [0, 30] });
      assert.deepEqual(list[1]?.geometry([95, 5]), { p1: [0, 0], p2: [95, 5], dimline_point: [0, 30] });
      // the line handle keeps to the perpendicular of the dimension (here the vertical): the 50 along the line is dropped, only the 40 across it counts
      assert.deepEqual(list[2]?.geometry([50, 40]), { p1: [0, 0], p2: [100, 0], dimline_point: [0, 40] });
    }
  });
  it("has none for kinds that have no references", () => {
    assert.equal(grips(dim({ dim_type: "radial" })).length, 0);
  });
});

describe("snapping a dimension point onto a line", () => {
  const face: Array<[[number, number], [number, number]]> = [[[0, 125], [6000, 125]]];
  it("catches anywhere along a wall face, keeping the free coordinate on the grid", () => {
    assert.deepEqual(edgeSnap([1480, 150], face, [], 60, 200), { point: [1400, 125], kind: "edge" });
    assert.deepEqual(edgeSnap([1480, 150], face, [], 60, null), { point: [1480, 125], kind: "edge" });
  });
  it("never leaves the line's own ends, and offers nothing beyond the tolerance", () => {
    assert.deepEqual(edgeSnap([5990, 130], face, [], 60, 700)?.point, [6000, 125]);       // the nearest grid value, 6300, is past the end
    assert.deepEqual(edgeSnap([5590, 130], face, [], 60, 700)?.point, [5600, 125]);
    assert.equal(edgeSnap([100, 300], face, [], 60, null), null);
    assert.equal(edgeSnap([6200, 125], face, [], 60, null), null);
    assert.equal(edgeSnap([0, 0], [[[0, 0], [0, 0]]], [], 60, null), null);
  });
  it("projects squarely onto an inclined face without rounding it off the face", () => {
    const got = edgeSnap([510, 490], [[[0, 0], [1000, 1000]]], [], 60, 200);
    assert.deepEqual(got, { point: [500, 500], kind: "edge" });
  });
  it("prefers a column's centre when the pointer is on it", () => {
    assert.deepEqual(edgeSnap([1005, 130], face, [[1000, 140]], 60, 200), { point: [1000, 140], kind: "center" });
  });
  it("marks only the witness grips as references", () => {
    const e = { id: "d", kind: "dimension", geometry: { dim_type: "aligned", p1: [0, 0], p2: [1000, 0], dimline_point: [0, 500] } } as unknown as Entity;
    assert.deepEqual(grips(e).map((g) => g.reference === true), [true, true, false]);
  });
});
