import { test } from "node:test";
import assert from "node:assert/strict";
import { holeText, metricLines, parseObj, parsePoints, stateStyle } from "../src/client/recon_features_ui.js";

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
