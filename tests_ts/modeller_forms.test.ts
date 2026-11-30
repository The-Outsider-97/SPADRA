import assert from "node:assert/strict";
import { test } from "node:test";
import type { MdArgSpec } from "../src/client/modeller_api.js";
import { bodiesOf, facesOf, fieldsFor, isPlainNumber, parseArg, readArgs, showArg } from "../src/client/modeller_forms.js";

const specs: MdArgSpec[] = [{ name: "width", type: "length", default: 1000 }, { name: "angle", type: "angle", default: 90 }, { name: "axis", type: "choice:x|y|z", default: "z" },
  { name: "cap", type: "boolean", default: true }, { name: "axis_dir", type: "vec3n", default: [0, 0, 1] }, { name: "faces", type: "faces", default: null }];

test("a plain number stays a number and anything else is sent as a formula", () => {
  assert.equal(parseArg("length", "1500"), 1500); assert.equal(parseArg("length", " 2.5 "), 2.5);
  assert.equal(parseArg("length", "Width / 2"), "Width / 2"); assert.equal(parseArg("angle", "Twist * 2"), "Twist * 2");
  assert.equal(isPlainNumber("1e3"), true); assert.equal(isPlainNumber("12 mm"), false); assert.equal(isPlainNumber(""), false);
  assert.throws(() => parseArg("length", ""), /value is needed/);
});

test("vectors need exactly three values, each a number or a formula", () => {
  assert.deepEqual(parseArg("vec3l", "1, 2, 3"), [1, 2, 3]); assert.deepEqual(parseArg("vec3n", "0; 0; H"), [0, 0, "H"]);
  assert.throws(() => parseArg("vec3l", "1, 2"), /three values/); assert.throws(() => parseArg("vec3l", "1, , 3"), /three values/);
});

test("stored values are shown the way a person typed them, formulas as formulas", () => {
  assert.equal(showArg("length", { expr: "Width / 2" }), "Width / 2"); assert.equal(showArg("length", 12), "12"); assert.equal(showArg("vec3n", [0, 0, 1]), "0, 0, 1");
  assert.equal(showArg("boolean", true), "true"); assert.equal(showArg("length", null), "");
});

test("a form is made from the specs, leaving out what is chosen on the model", () => {
  const f = fieldsFor(specs);
  assert.deepEqual(f.map((x) => x.key), ["width", "angle", "axis", "cap", "axis_dir"]);
  assert.equal(f.find((x) => x.key === "axis")!.kind, "select"); assert.deepEqual(f.find((x) => x.key === "axis")!.options, [["x", "x"], ["y", "y"], ["z", "z"]]);
  assert.equal(f.find((x) => x.key === "cap")!.kind, "check"); assert.match(f.find((x) => x.key === "angle")!.label, /degrees/);
  assert.equal(fieldsFor(specs, { width: { expr: "W" } }).find((x) => x.key === "width")!.value, "W");
});

test("reading a form back gives the arguments to send, and names the argument that cannot be read", () => {
  const out = readArgs(specs, { width: "Width / 2", angle: "45", axis: "y", cap: false, axis_dir: "0, 1, 0", faces: "ignored" });
  assert.deepEqual(out, { width: "Width / 2", angle: 45, axis: "y", cap: false, axis_dir: [0, 1, 0] });
  assert.throws(() => readArgs(specs, { width: "" }), /width: a value is needed/);
  assert.throws(() => readArgs(specs, { axis_dir: "1,2" }), /axis dir: write three values/);
});

test("the faces of one body are picked out of the viewport's selection keys", () => {
  const sel = new Set(["b1|f:0:0", "b1|f:0:1", "b2|top"]);
  assert.deepEqual(facesOf("b1", sel), ["f:0:0", "f:0:1"]); assert.deepEqual(facesOf("b3", sel), []);
  assert.deepEqual(bodiesOf(sel), ["b1", "b2"]);
});

// ----- constraints and dimensions (the kinds table is the one the server sends: see tests/test_modeller_constraints.py, which sends what readConstraint produces)
import { constraintFields, describeConstraint, kindsFor, readConstraint } from "../src/client/modeller_forms.js";
import type { MdConstraintKind } from "../src/client/modeller_api.js";
const KINDS: Record<string, MdConstraintKind> = {
  coincident: { label: "Coincident points", anchors: ["a", "b"], axes: [], value: null, equations: 3 },
  distance: { label: "Distance between points", anchors: ["a", "b"], axes: [], value: "length", equations: 1, dimension: true },
  axis_distance: { label: "Distance along an axis", anchors: ["a", "b"], axes: [], value: "length", equations: 1, dimension: true, needs_axis: true },
  align: { label: "Align along an axis", anchors: ["a", "b"], axes: [], value: "length", equations: 1, needs_axis: true, optional_value: true },
  on_plane: { label: "Point on a plane", anchors: ["a"], axes: ["u"], value: "length", equations: 1, optional_value: true },
  parallel: { label: "Parallel axes", anchors: [], axes: ["u", "v"], value: null, equations: 3 },
  angle: { label: "Angle between axes", anchors: [], axes: ["u", "v"], value: "angle", equations: 1, dimension: true },
  size: { label: "Size of an object along an axis", anchors: [], axes: [], value: "length", equations: 0, dimension: true, measure_only: true, needs_axis: true },
};
const OBJS = [{ id: "o1", name: "Slab" }, { id: "o2", name: "Column" }];

test("constraints list every kind that is not only a measurement; dimensions list the kinds the server marks as dimensions", () => {
  assert.deepEqual(kindsFor("constraints", KINDS).map(([k]) => k), ["coincident", "distance", "axis_distance", "align", "on_plane", "parallel", "angle"]);
  assert.deepEqual(kindsFor("dimensions", KINDS).map(([k]) => k), ["distance", "axis_distance", "angle", "size"]);
});

test("the form shows only the parts the chosen kind needs", () => {
  const f = constraintFields("dimensions", KINDS, OBJS, "mm", { first: "o2" });
  const shown = (kind: string): string[] => { const v = { kind, driving: true }; return f.filter((x) => !x.show || x.show(v)).map((x) => x.key); };
  assert.deepEqual(shown("distance"), ["kind", "a_object", "a_point", "b_object", "b_point", "value", "move", "driving", "name"]);
  assert.deepEqual(shown("angle"), ["kind", "u_object", "u_axis", "v_object", "v_axis", "axis", "value", "move", "driving", "name"]);
  assert.deepEqual(shown("size"), ["kind", "object", "axis", "expect", "name"]);
  assert.equal(f.find((x) => x.key === "a_object")!.value, "o2"); assert.equal(f.find((x) => x.key === "b_object")!.value, "o1");
});

test("what is typed becomes the arguments the server's operations take", () => {
  const v = { kind: "distance", a_object: "o1", a_point: "max", b_object: "o2", b_point: "origin", value: "Gap * 2", move: "", driving: true, expect: "", name: "" };
  assert.deepEqual(readConstraint("dimensions", KINDS, v), { kind: "distance", a: { object: "o1", point: "max" }, b: { object: "o2", point: "origin" }, value: "Gap * 2", driving: true });
  assert.deepEqual(readConstraint("constraints", KINDS, { kind: "parallel", u_object: "o1", u_axis: "z", v_object: "o2", v_axis: "z", move: "o2" }),
    { kind: "parallel", u: { object: "o1", axis: "z" }, v: { object: "o2", axis: "z" }, move: "o2" });
  assert.deepEqual(readConstraint("dimensions", KINDS, { kind: "size", object: "o1", axis: "x", expect: "3000" }), { kind: "size", object: "o1", axis: "x", expect: 3000 });
  assert.deepEqual(readConstraint("constraints", KINDS, { kind: "on_plane", a_object: "o1", a_point: "origin", u_object: "o2", u_axis: "z", value: "" }), { kind: "on_plane", a: { object: "o1", point: "origin" }, u: { object: "o2", axis: "z" } });
});

test("a missing number is named before anything is sent, and a reference dimension needs none", () => {
  assert.throws(() => readConstraint("dimensions", KINDS, { kind: "distance", a_object: "o1", b_object: "o2", driving: true, value: "" }), /needs a value/);
  assert.doesNotThrow(() => readConstraint("dimensions", KINDS, { kind: "distance", a_object: "o1", b_object: "o2", driving: false, value: "" }));
  assert.throws(() => readConstraint("dimensions", KINDS, { kind: "" }), /choose/);
  assert.throws(() => readConstraint("constraints", KINDS, { kind: "coincident", a_object: "o1", b_object: "" }), /second point is needed/);
});

test("a row says what it holds and how it stands", () => {
  const k = KINDS["distance"];
  assert.equal(describeConstraint({ value: 500, measured: 500, status: "ok" }, k, "mm"), "500 mm");
  assert.equal(describeConstraint({ value: 500, expression: "Gap * 2", measured: 480, status: "ok" }, k, "mm"), "Gap * 2 = 500 mm · measures 480 mm");
  assert.equal(describeConstraint({ value: null, measured: 12.5, status: "violated", problem: "measures 12.5, expected 10" }, KINDS["angle"], "mm"), "measures 12.5° · measures 12.5, expected 10");
});
