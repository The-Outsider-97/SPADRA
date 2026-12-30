// What the reconstruction and feature recovery dialogs say and send.
import assert from "node:assert/strict";
import { test } from "node:test";
import { bossText, fixedNote, holeText, lineage, metricLines, parseObj, parsePoints, featureTitle, nodesOf, sizeWord, stateStyle, withEdit, type FNode, type FReport } from "../src/client/recon_features_ui.js";
import { featureAt, featureBodies, ROLE_COLOUR } from "../src/client/feature_view.js";
import { featureParams, interferenceSummary, pairLine, readinessSummary, stageLine } from "../src/client/modeller_checks.js";
import { frameCamera } from "../src/client/modeller_scene.js";
import { changeText, wallStateStyle } from "../src/client/reconstruct_ui.js";

// ----------------------------------------------------------------------------------------------------
{ // recon features ui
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

const owners = cube.triangles.map((_, i) => (i < 2 ? "cut1" : "base"));                 // the bottom belongs to another feature
const role = (f: string): "base" | "cut" => (f === "cut1" ? "cut" : "base");

test("a recovered part is drawn feature by feature, with an edge wherever it turns or two features meet", () => {
  const bodies = featureBodies({ ...cube, triangle_features: owners }, role);
  assert.deepEqual(bodies.map((b) => [b.feature, b.raster.indices.length / 3]), [["cut1", 2], ["base", 10]]);
  assert.deepEqual(bodies.map((b) => b.raster.colour), [ROLE_COLOUR.cut, ROLE_COLOUR.base]);
  assert.equal(bodies.reduce((n, b) => n + b.raster.edges.length / 2, 0), 12, "a cube has twelve edges; the diagonals of its sides are none");
  const size = (k: number): number => { const w = featureBodies({ vertices: cube.vertices.map((v) => v.map((c) => c * k)), triangles: cube.triangles, triangle_features: owners }, role)[0]!.raster.world; return Math.hypot(w[18]! - w[0]!, w[19]! - w[1]!, w[20]! - w[2]!); };
  assert.ok(Math.abs(size(0.001) - 100) < 1e-6 && Math.abs(size(5000) - 100) < 1e-6, "any size of part fills the view");
  assert.deepEqual(featureBodies({ vertices: [], triangles: [], triangle_features: [] }, role), []);
  assert.equal(featureBodies({ vertices: cube.vertices, triangles: [[0, 1, 99]], triangle_features: ["base"] }, role).length, 0, "a dangling triangle is skipped, not drawn");
});

test("the pointer picks the feature that is in front, and nothing beside the part", () => {
  const bodies = featureBodies({ ...cube, triangle_features: owners }, role), camera = frameCamera([[-29, -29, -29], [29, 29, 29]], true);
  assert.equal(featureAt(bodies, camera, 400, 300, 212, 141), "base");
  camera.pitch = -1.2;                                                                 // from below
  assert.equal(featureAt(bodies, camera, 400, 300, 212, 141), "cut1");
  assert.equal(featureAt(bodies, camera, 400, 300, 2, 2), null);
});

test("features and their sizes read as words", () => {
  assert.equal(featureTitle({ feature: "cut1", role: "cut", op: "extrude" }), "cut1: cut away, extruded");
  assert.equal(featureTitle({ feature: "base", role: "base", op: "revolve" }), "base: turned");
  assert.deepEqual([sizeWord("cut", "height"), sizeWord("add", "height"), sizeWord("cut", "radius"), sizeWord("base", "depth")], ["Depth", "Height", "Radius", "Length"]);
});

test("an edit is kept only while it differs from what was read", () => {
  let e = withEdit({}, "cut1", { size: { key: "radius", value: 7, read: 6 } });
  assert.deepEqual(e, { cut1: { sizes: { radius: 7 } } });
  e = withEdit(e, "cut1", { enabled: false });
  assert.deepEqual(e, { cut1: { enabled: false, sizes: { radius: 7 } } });
  e = withEdit(e, "cut1", { size: { key: "radius", value: 6, read: 6 } });
  assert.deepEqual(e, { cut1: { enabled: false } });
  assert.deepEqual(withEdit(e, "cut1", { enabled: true }), {});
  assert.deepEqual(e, { cut1: { enabled: false } }, "the edits given are not changed in place");
});

test("the lineage of a feature tree names the evidence and the source faces of every feature", () => {
  const node = (id: string, role: "base" | "cut", children: FNode[] = [], faces: Record<string, string[]> = {}): FNode => ({ id, path: id, role, op: "extrude", dims: {}, sketch: { shape: "circle" }, evidence: { why: "flat faces at both ends", round_note: null }, source_faces: faces, options: [], alternatives: [], chosen: 0, children });
  const r = report(); r.candidate!.root = node("base", "base", [node("cut1", "cut", [node("cut2", "cut")], { side: ["F3", "F4"] })]); r.trace = { available: true, unexplained_faces: ["F9"] };
  assert.deepEqual(nodesOf(r.candidate!.root).map((n) => n.id), ["base", "cut1", "cut2"]);
  const lines = lineage(r);
  assert.ok(lines.includes("cut1 ← flat faces at both ends; source faces F3, F4"), lines.join("\n"));
  assert.ok(lines.includes("source faces no feature explains: F9"));
});

test("a readiness answer never reads as a statement about strength", () => {
  const stage = (stage_: string, state: "passed" | "failed" | "not_assessed"): { stage: string; title: string; state: typeof state; message: string } => ({ stage: stage_, title: stage_ === "simulation" ? "Simulation" : "Valid solid", state, message: "m" });
  const base = { body: "b1", name: "Plate", unit: "mm", analysis_defined: false, structural_verdict: null, scope: "" };
  assert.equal(readinessSummary({ ...base, mesh_ready: true, stages: [stage("solid", "passed"), stage("simulation", "not_assessed")] }), "Ready for a mesher. Nothing was simulated.");
  assert.equal(readinessSummary({ ...base, mesh_ready: false, stages: [stage("solid", "failed")] }), "Not ready: valid solid failed.");
  assert.equal(stageLine(stage("simulation", "not_assessed")), "○ Simulation: not assessed. m");
});

test("clashes say what was measured, and an unmeasured pair is never called clear", () => {
  const pair = { a: "b1", b: "b2", names: ["A", "B"] as [string, string] };
  assert.equal(pairLine({ ...pair, state: "overlap", shared_volume: 1530.7337, distance: 0 }, "mm"), "✗ A and B overlap: they share 1530.7 mm³.");
  assert.equal(pairLine({ ...pair, state: "too_close", shared_volume: 0, distance: 0.25 }, "mm"), "! A and B are 0.25 mm apart, less than the clearance.");
  const r = { unit: "mm", compared: 2, ruled_out: 0, clear: false, pairs: [], not_assessed: [{ ...pair, reason: "x" }] };
  assert.match(interferenceSummary(r), /not every pair could be measured/);
  assert.match(interferenceSummary({ ...r, clear: true, not_assessed: [] }), /^No clashes/);
  assert.match(interferenceSummary({ ...r, pairs: [{ ...pair, state: "touching", shared_volume: 0, distance: 0 }], not_assessed: [] }), /^No clashes/);
});

test("the sizes of a feature are the parameters that still exist", () => {
  const p = (name: string): never => ({ key: name, name } as never);
  const f = { feature: "cut1", role: "cut" as const, op: "extrude", body: "b", modifier: "m", enabled: true, params: ["Cut1Radius", "Cut1Depth"], sketch: true, from: null };
  assert.deepEqual(featureParams(f, [p("Cut1Depth"), p("Other")]).map((x) => x.name), ["Cut1Depth"]);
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
}

// ----------------------------------------------------------------------------------------------------
{ // reconstruct topology ui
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
}

test("features that cannot follow the part are named, and nothing is said when all of them do", () => {
  assert.equal(fixedNote([]), "");
  assert.equal(fixedNote(undefined), "");
  assert.match(fixedNote(["hole9"]), /: hole9 keeps its own fixed size and will not follow/);
  assert.match(fixedNote(["a", "b", "c", "d", "e", "f", "g"]), /: a, b, c, d, e and 2 more keep their own fixed size/);
});
