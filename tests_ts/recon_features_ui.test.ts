import { test } from "node:test";
import assert from "node:assert/strict";
import { bossText, holeText, lineage, metricLines, parseObj, parsePoints, shadeFaces, stateStyle, type FReport } from "../src/client/recon_features_ui.js";

test("each provenance state differs by words and outline pattern, not only by colour", () => {
  const states = ["observed", "candidate", "validated", "accepted"].map(stateStyle);
  assert.deepEqual(states.slice(0, 3).map((x) => x.dash), ["dotted", "dashed", "solid"]);
  assert.equal(new Set(states.map((x) => x.label)).size, 4);
  assert.match(stateStyle("candidate").label, /hypothesis/);
});

test("a hole reads with its diameter, depth and side", () => {
  assert.equal(holeText({ id: "hole1", kind: "through", from: "top", center: [0, 0], radius: 6, depth: 20 }, "mm"), "hole1: Ø 12.000 mm, through");
  assert.equal(holeText({ id: "hole2", kind: "blind", from: "bottom", center: [0, 0], radius: 2.5, depth: 8 }, "mm"), "hole2: Ø 5.000 mm, blind 8.00 mm deep from the bottom");
});

test("metrics are listed separately and an unavailable IoU says why", () => {
  const lines = metricLines({ state: "candidate", built: true, passed: false, gates: { explained: "nothing observed is left out" },
    metrics: { chamfer: 0.1, chamfer_p95: 0.2, hausdorff: 8, iou: null, iou_note: "unavailable: the input is not a closed mesh", input_unexplained: 0.016, rebuilt_unsupported: 0 }, checks: { explained: false, iou: null } });
  assert.match(lines[0] ?? "", /Chamfer 0\.100/);
  assert.match(lines[1] ?? "", /n\/a \(unavailable: the input is not a closed mesh\)/);
  assert.ok(lines.some((l) => l.startsWith("✗ explained")));
  assert.ok(lines.some((l) => l.startsWith("— iou")));
  assert.deepEqual(metricLines(undefined), ["Not compared with the input yet."]);
  assert.match(metricLines({ state: "candidate", built: false, passed: false, gates: {}, reason: "bad frame" })[0] ?? "", /could not be built: bad frame/);
});

test("an OBJ is read with polygons, v/vt/vn and negative indices, and a broken one names its line", () => {
  const obj = parseObj("v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\nf 1/1/1 2/2/2 3/3/3 4/4/4\nf -4 -3 -2\n");
  assert.equal(obj.vertices.length, 4);
  assert.deepEqual(obj.faces, [[0, 1, 2, 3], [0, 1, 2]]);
  assert.throws(() => parseObj("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 9\n"), /line 4/);
  assert.throws(() => parseObj("v 0 0 nan\nf 1 1 1"), /line 1/);
  assert.throws(() => parseObj("# nothing"), /no vertices/);
});

test("a point list takes normals only when every row has them", () => {
  const rows = Array.from({ length: 12 }, (_, i) => `${i} ${i * 2} 0 0 0 1`).join("\n");
  assert.equal(parsePoints(`# header\n${rows}`).normals?.length, 12);
  assert.equal(parsePoints(`${rows}\n1,2,3`).normals, undefined);
  assert.throws(() => parsePoints("1 2 x"), /line 1/);
  assert.throws(() => parsePoints("1 2 3\n4 5 6"), /at least 10/);
});

const report = (): FReport => ({
  tolerance: 0.2, tolerance_source: "0.2 % of the diagonal", unit: "mm", state: "validated", scope: "prismatic parts", seed: 0,
  input: { points: 1200, normals: "given", normals_oriented: true, closed_mesh: true },
  planes: [{ id: "p1", support: 400, rms: 0.01, regions: [{ points: 400 }] }, { id: "p2", support: 380, rms: 0.012, regions: [{ points: 380 }] }, { id: "p3", support: 900, rms: 0.01, regions: [{ points: 900 }] }],
  cylinders: [{ id: "c1", radius: 6, polarity: "hole", support: 150, rms: 0.02, angular_coverage: 1 }],
  associations: [{ kind: "cylinder_arcs", of: "c1", basis: "one fitted surface", alternatives: ["two holes"], decision: "treated as one hole" }],
  not_merged: [{ of: "c1 in two axial ranges", reason: "the ranges do not overlap", alternatives: ["one through hole"] }],
  unsupported: [], unexplained_fraction: 0,
  candidate: { state: "validated", unit: "mm", kind: "prism_with_holes", frame: { origin: [0, 0, 0], u: [1, 0, 0], v: [0, 1, 0], n: [0, 0, 1] },
    base: { outline: [[0, 0], [1, 0], [1, 1], [0, 1]], height: 20, side_planes: ["p1", "p2"], cap_planes: ["p3"] },
    holes: [{ id: "hole1", from_cylinder: "c1", kind: "through", from: "top", center: [0.5, 0.5], radius: 6, depth: 20 }] },
  validation: { state: "validated", built: true, passed: true, gates: {} }, diagnostics: [],
});

test("lineage follows each hole back to the cylinder and each outline to its planes, and says what was kept apart", () => {
  const lines = lineage(report());
  assert.match(lines[0] ?? "", /1200 points from a closed mesh/);
  assert.ok(lines.some((l) => /^footprint of 4 corners ← side planes p1 \(400 points/.test(l) && l.includes("p2 (380 points")));
  assert.ok(lines.some((l) => /^extrusion of 20\.000 mm ← cap planes p3/.test(l)));
  assert.ok(lines.some((l) => /^hole1 ← cylinder c1 \(150 points.*100 % of the circumference\); treated as one hole/.test(l)));
  assert.ok(lines.some((l) => l.startsWith("kept apart: c1 in two axial ranges")));
  assert.match(lines[lines.length - 1] ?? "", /passed every gate → validated/);
  const none = report(); none.candidate = null; none.unsupported = [{ what: "boss", reason: "not a hole" }];
  assert.deepEqual(lineage(none).slice(1), ["not modelled: boss — not a hole"]);
});

// a unit cube, outward-facing counter-clockwise triangles
const cube = { vertices: [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]],
  triangles: [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]] };

test("an oblique view shows only the faces that look at the viewer, far to near, and is repeatable", () => {
  const faces = shadeFaces(cube, -35, 30);
  assert.equal(faces.length, 6);                                      // three visible faces of a cube, two triangles each
  assert.deepEqual(shadeFaces(cube, -35, 30), faces);
  assert.ok(faces.every((f, i) => i === 0 || (faces[i - 1]?.depth ?? 0) <= f.depth));
  const top = shadeFaces(cube, 0, 90);
  assert.equal(top.length, 2);                                        // straight down: only the top
  assert.equal(shadeFaces({ vertices: [], triangles: [] }).length, 0);
  assert.equal(shadeFaces({ vertices: cube.vertices, triangles: [[0, 0, 0], [0, 1, 99]] }).length, 0);   // degenerate and dangling triangles are skipped, not drawn
});

test("a face that points at the light is brighter than one that points away", () => {
  const faces = shadeFaces(cube, -35, 30);
  const level = faces.map((f) => Number(/rgb\((\d+)/.exec(f.fill)?.[1]));
  assert.ok(Math.max(...level) > Math.min(...level));
  assert.ok(faces.every((f) => /^[\d.,\s-]+$/.test(f.points)));
});

test("a boss reads with its diameter, its height and the face it stands on", () => {
  assert.equal(bossText({ id: "boss1", kind: "boss", from: "top", center: [0, 0], radius: 8, height: 11 }, "mm"), "boss1: Ø 16.000 mm, stands 11.000 mm above the top face");
});

test("lineage follows a boss to its wall and its flat end plane, and says when an outline was read wall by wall", () => {
  const r = report();
  r.candidate!.bosses = [{ id: "boss1", from_cylinder: "c1", kind: "boss", from: "top", center: [5, 5], radius: 8, height: 11, evidence: { end_plane: "p9", end_plane_points: 636 } }];
  r.candidate!.base.outline_method = "walls: every wall patch is an edge, joined to its neighbours at corners";
  const lines = lineage(r);
  assert.ok(lines.some((l) => /^boss1 ← cylinder c1 \(150 points.*\); flat end ← plane p9 \(636 points\); stands on the top face$/.test(l)), lines.join("\n"));
  assert.ok(lines.some((l) => /^footprint of 4 corners .*\(not convex: read wall by wall\)$/.test(l)));
  const plain = lineage(report());
  assert.ok(!plain.some((l) => l.startsWith("boss")) && !plain.some((l) => l.includes("read wall by wall")));
});
