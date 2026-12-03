import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { dimensionFrame, grips, shiftedDimension, closedPolylinePoints, closedLoop, alongFrom, angleBetween, polygonsBounds, rotateAbout, roundAngle, wallBand, wallCentreShift, distToSegment, entityBounds, formatDimension, pointInPolygon, polygonDistance, entityDistance, fitBox, insideBox, niceStep, normaliseRect, orthoConstrain, segmentIntersection, snapPoint } from "../src/client/geom2d.js";
import type { Entity } from "../src/client/types.js";

const line = (id: string, a: [number, number], b: [number, number]): Entity => ({ id, kind: "line", layer: "0", geometry: { start: a, end: b } });
const circle = (id: string, c: [number, number], r: number): Entity => ({ id, kind: "circle", layer: "0", geometry: { center: c, radius: r } });

describe("hit testing", () => {
  it("measures distance to a segment, including past its ends", () => {
    assert.equal(distToSegment([5, 3], [0, 0], [10, 0]), 3);
    assert.equal(distToSegment([-3, 4], [0, 0], [10, 0]), 5);
    assert.equal(distToSegment([1, 1], [2, 2], [2, 2]), Math.SQRT2);
  });
  it("measures circles by their rim and text by its box", () => {
    assert.equal(entityDistance(circle("c", [0, 0], 10), [13, 0]), 3);
    assert.equal(entityDistance(circle("c", [0, 0], 10), [4, 0]), 6);
    const text: Entity = { id: "t", kind: "text", layer: "0", geometry: { position: [0, 0], text: "AB", height: 10 } };
    assert.equal(entityDistance(text, [5, 5]), 0);
    assert.equal(entityDistance(text, [30, 0]), 30 - 12);
  });
  it("closes polylines only when they are closed", () => {
    const pts = [[0, 0], [10, 0], [10, 10]];
    const open: Entity = { id: "p", kind: "polyline", layer: "0", geometry: { points: pts, closed: false } };
    const closed: Entity = { id: "p", kind: "polyline", layer: "0", geometry: { points: pts, closed: true } };
    assert.ok(entityDistance(open, [5, 5]) > 4);
    assert.ok(entityDistance(closed, [5, 5]) < 1e-9);
  });
  it("selects by window only what is fully inside", () => {
    assert.ok(insideBox(line("a", [1, 1], [4, 4]), [0, 0], [5, 5]));
    assert.ok(!insideBox(line("a", [1, 1], [6, 4]), [0, 0], [5, 5]));
    assert.deepEqual(entityBounds(circle("c", [2, 2], 1)), [[1, 1], [3, 3]]);
  });
});

describe("snapping", () => {
  const scene = [line("a", [0, 0], [100, 0]), line("b", [50, -50], [50, 50])];
  it("prefers an endpoint over the grid", () => {
    assert.deepEqual(snapPoint([2, 1], scene, 5, 10), { point: [0, 0], kind: "end" });
  });
  it("finds midpoints, intersections and circle centres", () => {
    assert.equal(snapPoint([49, 2], scene, 5, null).kind, "intersection");
    assert.deepEqual(snapPoint([49, 2], scene, 5, null).point, [50, 0]);
    assert.equal(snapPoint([49, 30], scene, 5, null).kind, "none");
    assert.deepEqual(snapPoint([1, 1], [circle("c", [0, 0], 30)], 5, null), { point: [0, 0], kind: "center" });
    assert.deepEqual(snapPoint([49, 48], [line("m", [0, 0], [100, 100])], 5, null), { point: [50, 50], kind: "mid" });
  });
  it("falls back to the grid, then to the raw point", () => {
    assert.deepEqual(snapPoint([103, 197], [], 5, 50), { point: [100, 200], kind: "grid" });
    assert.deepEqual(snapPoint([103, 197], [], 5, null), { point: [103, 197], kind: "none" });
  });
  it("does not snap beyond the tolerance", () => {
    assert.equal(snapPoint([20, 20], scene, 5, null).kind, "none");
  });
});

describe("helpers", () => {
  it("picks 1-2-5 grid steps", () => {
    assert.equal(niceStep(0.7), 1);
    assert.equal(niceStep(1.1), 2);
    assert.equal(niceStep(3), 5);
    assert.equal(niceStep(5.1), 10);
    assert.equal(niceStep(130), 200);
    assert.equal(niceStep(0.03), 0.05);
    assert.equal(niceStep(-1), 1);
  });
  it("constrains to the dominant axis", () => {
    assert.deepEqual(orthoConstrain([0, 0], [10, 3]), [10, 0]);
    assert.deepEqual(orthoConstrain([0, 0], [2, -9]), [0, -9]);
  });
  it("normalises rectangles from any two corners", () => {
    assert.deepEqual(normaliseRect([10, 10], [4, 20]), { corner: [4, 10], width: 6, height: 10 });
  });
  it("intersects segments only where they cross", () => {
    assert.deepEqual(segmentIntersection([[0, 0], [10, 10]], [[0, 10], [10, 0]]), [5, 5]);
    assert.equal(segmentIntersection([[0, 0], [1, 1]], [[5, 0], [5, 10]]), null);
    assert.equal(segmentIntersection([[0, 0], [1, 0]], [[0, 1], [1, 1]]), null);
  });
  it("fits a box into a viewport", () => {
    const fit = fitBox([0, 0], [1000, 500], 548, 348, 24);
    assert.equal(fit.scale, 0.5);
    assert.deepEqual(fit.centre, [500, 250]);
  });
});

describe("dimension text", () => {
  it("groups thousands and drops meaningless zeros", () => {
    assert.equal(formatDimension("12000.00"), "12,000");
    assert.equal(formatDimension("1234.50"), "1,234.5");
    assert.equal(formatDimension("-4800"), "-4,800");
    assert.equal(formatDimension("R 250"), "R 250");
    assert.equal(formatDimension("4800 mm"), "4800 mm");
  });
});

describe("model walls in plan", () => {
  const wall: Array<[number, number]> = [[0, -125], [4000, -125], [4000, 125], [0, 125]];
  it("hits inside a footprint and measures to its edge outside", () => {
    assert.ok(pointInPolygon([2000, 0], wall));
    assert.ok(!pointInPolygon([2000, 200], wall));
    assert.equal(polygonDistance([2000, 0], wall), 0);
    assert.equal(polygonDistance([2000, 225], wall), 100);
    assert.equal(polygonDistance([4100, 0], wall), 100);
  });
  it("offers wall corners and edge middles as snap points", () => {
    assert.deepEqual(snapPoint([3, -120], [], 20, null, [wall]), { point: [0, -125], kind: "end" });
    assert.equal(snapPoint([4003, 130], [], 20, null, [wall]).kind, "end");
    assert.deepEqual(snapPoint([2003, 127], [], 20, null, [wall]), { point: [2000, 125], kind: "mid" });
    assert.equal(snapPoint([2003, 127], [], 20, null, []).kind, "none");
  });
});

describe("turning and stretching", () => {
  const close = (a: readonly number[], b: readonly number[]): void => a.forEach((v, i) => assert.ok(Math.abs(v - (b[i] ?? NaN)) < 1e-9, `${a} vs ${b}`));
  it("turns a point about a centre, counter-clockwise", () => {
    close(rotateAbout([2, 0], [1, 0], Math.PI / 2), [1, 1]);
    close(rotateAbout([3, 4], [3, 4], 1.234), [3, 4]);
  });
  it("measures the signed angle between two directions from a centre, the short way round", () => {
    assert.ok(Math.abs(angleBetween([0, 0], [1, 0], [0, 1]) - Math.PI / 2) < 1e-12);
    assert.ok(Math.abs(angleBetween([0, 0], [1, 0], [0, -1]) + Math.PI / 2) < 1e-12);
    assert.ok(Math.abs(angleBetween([5, 5], [6, 5], [6, 5])) < 1e-12);
    assert.ok(Math.abs(angleBetween([0, 0], [1, 0.01], [1, -0.01])) < 0.03);      // across the ±π seam it stays small
  });
  it("rounds an angle to whole degrees or to steps", () => {
    assert.ok(Math.abs(roundAngle(0.3, 1) - (17 * Math.PI) / 180) < 1e-12);
    assert.ok(Math.abs(roundAngle((40 * Math.PI) / 180, 15) - (45 * Math.PI) / 180) < 1e-12);
  });
  it("bounds several polygons, and none", () => {
    assert.deepEqual(polygonsBounds([[[0, 0], [2, 1]], [[-1, 3], [1, 1]]]), [[-1, 0], [2, 3]]);
    assert.equal(polygonsBounds([]), null);
  });
  it("draws a wall band of the given thickness about its centre line", () => {
    assert.deepEqual(wallBand([0, 0], [10, 0], 2), [[0, 1], [10, 1], [10, -1], [0, -1]]);
  });
  it("places a wall band beside the drawn line by its reference: near face (right of the path) puts the band on the left, far face on the right", () => {
    assert.deepEqual(wallBand([0, 0], [10, 0], 2, wallCentreShift("near", 0, 2)), [[0, 2], [10, 2], [10, 0], [0, 0]]);
    assert.deepEqual(wallBand([0, 0], [10, 0], 2, wallCentreShift("far", 0, 2)), [[0, 0], [10, 0], [10, -2], [0, -2]]);
    assert.deepEqual(wallBand([0, 0], [10, 0], 2, wallCentreShift("centre", 0.5, 2)), [[0, 1.5], [10, 1.5], [10, -0.5], [0, -0.5]]);
    assert.equal(wallCentreShift("near", -1, 4), 1);
  });
  it("finds the point at a given length along a wall from its first end", () => {
    close(alongFrom([0, 0], [3, 4], 10), [6, 8]);
    close(alongFrom([1, 1], [1, 5], 2), [1, 3]);
  });
});

describe("closed polylines", () => {
  const poly = (id: string, points: Array<[number, number]>, closed: boolean): Entity => ({ id, kind: "polyline", layer: "0", geometry: { points, closed } });
  it("treats a flagged polyline and one drawn back to its first point alike, without the repeated corner", () => {
    const flagged = poly("a", [[0, 0], [10, 0], [10, 10]], true);
    const looped = poly("b", [[0, 0], [10, 0], [10, 10], [0, 0]], false);
    assert.deepEqual(closedPolylinePoints(flagged), [[0, 0], [10, 0], [10, 10]]);
    assert.deepEqual(closedPolylinePoints(looped), [[0, 0], [10, 0], [10, 10]]);
    assert.deepEqual(closedLoop(looped), [[0, 0], [10, 0], [10, 10]]);
  });
  it("leaves an open polyline, a line and too few points open", () => {
    assert.equal(closedPolylinePoints(poly("c", [[0, 0], [10, 0], [10, 10]], false)), null);
    assert.equal(closedPolylinePoints(poly("d", [[0, 0], [10, 0], [0, 0]], false)), null);      // a line out and back is not a shape
    assert.equal(closedPolylinePoints(line("e", [0, 0], [1, 1])), null);
  });
});

describe("dimension line grips", () => {
  const dim = (p1: [number, number], p2: [number, number], dimline_point: [number, number]): Entity =>
    ({ id: "dim", kind: "dimension", layer: "0", geometry: { dim_type: "aligned", p1, p2, dimline_point }, text: "unchanged" });
  const lineGrip = (e: Entity) => grips(e).find((g) => g.constrain)!;
  const near = (actual: unknown, expected: number[]): void => {
    assert.ok(Array.isArray(actual));
    assert.equal(actual.length, expected.length);
    actual.forEach((v, i) => assert.ok(Math.abs(v - expected[i]!) < 1e-9));
  };
  it("moves a horizontal dimension across its references without moving its anchors", () => {
    const g = lineGrip(dim([0, 0], [10, 0], [3, 4]));
    assert.deepEqual(g.at, [5, 4]);
    near(g.constrain!([100, -2]), [5, -2]);
    assert.deepEqual(g.geometry([100, -2]), { p1: [0, 0], p2: [10, 0], dimline_point: [3, -2] });
    const preview = g.preview!([100, -2]);
    assert.equal(preview.text, "unchanged");
    assert.deepEqual(preview.primitives?.map(p => [p.start, p.end]), [[[0, 0], [0, -2]], [[0, -2], [10, -2]], [[10, 0], [10, -2]]]);
  });
  it("constrains a vertical dimension horizontally", () => {
    const g = lineGrip(dim([0, 0], [0, 10], [3, 8]));
    near(g.at, [3, 5]);
    near(g.constrain!([-2, 500]), [-2, 5]);
    near(g.geometry([-2, 500]).dimline_point, [-2, 8]);
  });
  it("projects an inclined dimension drag onto its local perpendicular", () => {
    const g = lineGrip(dim([0, 0], [4, 3], [2, 1.5]));
    const p: [number, number] = [g.at[0] + 4 - 6, g.at[1] + 3 + 8];
    near(g.constrain!(p), [g.at[0] - 6, g.at[1] + 8]);
    near(g.geometry(p).dimline_point, [-4, 9.5]);
  });
  it("does not move the dimension for tangential or nonfinite input", () => {
    const g = lineGrip(dim([0, 0], [10, 0], [3, 4]));
    near(g.geometry([100, 4]).dimline_point, [3, 4]);
    near(g.geometry([Infinity, 0]).dimline_point, [3, 4]);
  });
  it("does not expose a line grip for degenerate, nonfinite or nonaligned dimensions", () => {
    assert.equal(grips(dim([0, 0], [0, 0], [1, 1])).find((g) => g.constrain), undefined);
    assert.equal(grips(dim([0, 0], [Infinity, 0], [1, 1])).find((g) => g.constrain), undefined);
    const e = dim([0, 0], [5, 0], [2, 3]);
    e.geometry.dim_type = "angular";
    assert.equal(grips(e).length, 0);
  });
});

describe("linear dimensions and chains", () => {
  const linear = (p1: [number, number], p2: [number, number], dimline_point: [number, number], angle: number, extra: Partial<Entity> = {}): Entity =>
    ({ id: "d", kind: "dimension", layer: "0", geometry: { dim_type: "linear", p1, p2, dimline_point, angle }, text: "5000", ...extra });
  const lineGrip = (e: Entity) => grips(e).find((g) => g.constrain)!;
  const close = (a: number, b: number): void => assert.ok(Math.abs(a - b) < 1e-9, `${a} vs ${b}`);
  it("keeps a horizontal dimension to the vertical, to either side, and leaves its references alone", () => {
    const g = lineGrip(linear([0, 0], [5000, 0], [100, 800], 0));
    close(g.at[0], 2500); close(g.at[1], 800);
    for (const wanted of [-300, 1500]) {
      const out = g.geometry([9999, wanted]) as { p1: number[]; p2: number[]; dimline_point: number[] };
      assert.deepEqual(out.p1, [0, 0]); assert.deepEqual(out.p2, [5000, 0]);
      close(out.dimline_point[0]!, 100); close(out.dimline_point[1]!, wanted);
      const held = g.constrain!([9999, wanted]); close(held[0], g.at[0]); close(held[1], wanted);
    }
  });
  it("keeps a vertical dimension to the horizontal", () => {
    const g = lineGrip(linear([0, 0], [0, 4000], [700, 50], Math.PI / 2));
    const out = g.geometry([-250, 12345]) as { dimline_point: number[] };
    close(out.dimline_point[0]!, -250); close(out.dimline_point[1]!, 50);
  });
  it("moves an inclined linear dimension along its own perpendicular", () => {
    const th = Math.PI / 6, n: [number, number] = [-Math.sin(th), Math.cos(th)];
    const g = lineGrip(linear([0, 0], [3000 * Math.cos(th), 3000 * Math.sin(th)], [0, 0], th));
    const out = g.geometry([g.at[0] + n[0] * 400 + Math.cos(th) * 777, g.at[1] + n[1] * 400 + Math.sin(th) * 777]) as { dimline_point: number[] };
    close(out.dimline_point[0]!, n[0] * 400); close(out.dimline_point[1]!, n[1] * 400);
  });
  it("does not change the dimension when the pointer is only dragged along the line or is not a number", () => {
    const g = lineGrip(linear([0, 0], [5000, 0], [100, 800], 0));
    assert.deepEqual((g.geometry([4000, 800]) as { dimline_point: number[] }).dimline_point, [100, 800]);
    assert.deepEqual((g.geometry([NaN, NaN]) as { dimline_point: number[] }).dimline_point, [100, 800]);
    assert.equal(g.delta!([4000, 800]), 0);
  });
  it("shifts every dimension of a chain by the same amount, so the segments keep their boundaries", () => {
    const a = linear([0, 0], [2000, 0], [0, 600], 0), b = { ...linear([2000, 0], [5000, 0], [0, 600], 0), id: "e" };
    const g = lineGrip(a), shift = g.delta!([1000, 900]);
    close(shift, 300);
    const [pa, pb] = [shiftedDimension(a, shift), shiftedDimension(b, shift)];
    assert.deepEqual(pa.geometry["p2"], pb.geometry["p1"]);                                  // the shared reference is untouched
    close((pa.geometry["dimline_point"] as number[])[1]!, 900); close((pb.geometry["dimline_point"] as number[])[1]!, 900);
    assert.equal(pa.text, "5000");                                                           // the figure is never recomputed by a move
  });
  it("gives the preview of a move its witness lines and dimension line from the unchanged references", () => {
    const e = linear([0, 0], [5000, 0], [0, 800], 0), p = shiftedDimension(e, -1000);
    const lines = (p.primitives ?? []).map((q) => [q.start, q.end]);
    assert.deepEqual(lines, [[[0, 0], [0, -200]], [[0, -200], [5000, -200]], [[5000, 0], [5000, -200]]]);
  });
  it("knows no direction for a degenerate aligned dimension or a linear one with a bad angle", () => {
    assert.equal(dimensionFrame({ dim_type: "aligned", p1: [1, 1], p2: [1, 1] }), null);
    assert.equal(dimensionFrame({ dim_type: "linear", p1: [0, 0], p2: [1, 0], angle: NaN }), null);
    assert.equal(dimensionFrame({ dim_type: "angular" }), null);
    const e = linear([0, 0], [5, 0], [0, 1], 0);
    assert.equal(shiftedDimension(e, Infinity), e);
  });
});
