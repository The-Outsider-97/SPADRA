// Modeller, forms, the work plane and its API.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import type { Camera, Pt3 } from "../src/client/math3d.js";
import { ModellerApi, type MdArgSpec, type MdConstraintKind } from "../src/client/modeller_api.js";
import { bodiesOf, constraintFields, describeConstraint, facesOf, fieldsFor, isPlainNumber, kindsFor, parseArg, readArgs, readConstraint, showArg } from "../src/client/modeller_forms.js";
import { clean, constructionFrame, frameFromNormal, fromPlane, heightOnAxis, hitPlane, pointerOnPlane, pointerRay, snapOnPlane, snapValue, squareToAxes, toPlane } from "../src/client/modeller_plane.js";
import { standardViews } from "../src/client/view_presets.js";

// ----------------------------------------------------------------------------------------------------
{ // modeller forms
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
}

// ----------------------------------------------------------------------------------------------------
{ // modeller plane
const W = 800, H = 600, EXTENT = 10;
const near = (a: number, b: number, tol = 1e-6): void => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
const nearPt = (a: readonly number[], b: readonly number[], tol = 1e-6): void => a.forEach((x, i) => near(x, b[i]!, tol));
const cam = (view: "top" | "front" | "right" | "left" | "back" | "bottom", ortho = true): Camera => {
  const v = standardViews().find((x) => x.id === view)!;
  return { yaw: v.yaw, pitch: v.pitch, distance: 10, target: [0, 0, 0], ortho };
};
const halfH = (c: Camera): number => c.distance * Math.tan(Math.PI / 8);

test("a pointer in the Top view lands where the pixel is, on the ground", () => {
  const c = cam("top"), f = constructionFrame(c);
  assert.equal(f.name, "Top plane");
  const ray = pointerRay(c, W, H, EXTENT, W / 2 + 100, H / 2 - 60)!;
  const hit = hitPlane(ray, f)!;
  const unit = halfH(c) / (H / 2);
  near(hit.point[0], 100 * unit, 1e-6); near(hit.point[1], 60 * unit, 1e-6); near(hit.point[2], 0, 1e-9);
});

test("a pointer in the Front view lands on the plane y = 0 with screen up as +z", () => {
  const c = cam("front"), f = constructionFrame(c);
  assert.equal(f.name, "Front plane");
  const ray = pointerRay(c, W, H, EXTENT, W / 2 - 50, H / 2 - 80)!;
  const hit = hitPlane(ray, f)!, unit = halfH(c) / (H / 2);
  near(hit.point[0], -50 * unit); near(hit.point[1], 0, 1e-9); near(hit.point[2], 80 * unit);
});

test("every axis view builds an orthonormal right-handed frame", () => {
  for (const v of ["top", "bottom", "front", "back", "left", "right"] as const) {
    const f = constructionFrame(cam(v));
    near(f.u[0] * f.v[0] + f.u[1] * f.v[1] + f.u[2] * f.v[2], 0);
    const c: Pt3 = [f.u[1] * f.v[2] - f.u[2] * f.v[1], f.u[2] * f.v[0] - f.u[0] * f.v[2], f.u[0] * f.v[1] - f.u[1] * f.v[0]];
    nearPt(c, f.n);
  }
});

test("a free view draws on the ground plane; a raised work plane moves it", () => {
  const free: Camera = { yaw: 0.6, pitch: 0.5, distance: 10, target: [0, 0, 0], ortho: false };
  const f = constructionFrame(free);
  assert.equal(f.name, "Ground plane"); nearPt(f.n, [0, 0, 1]);
  const raised = constructionFrame(free, { origin: [0, 0, 250], normal: [0, 0, 1] });
  near(raised.origin[2], 250);
  const top = constructionFrame(cam("top"), { origin: [0, 0, 250], normal: [0, 0, 1] });
  near(top.origin[2], 250);
});

test("a ray running along the plane, or hitting behind the eye, or far away is refused", () => {
  const f = frameFromNormal([0, 0, 0], [0, 0, 1]);
  assert.equal(hitPlane({ origin: [0, 0, 5], dir: [1, 0, 0] }, f), null);
  assert.equal(hitPlane({ origin: [0, 0, 5], dir: [0, 0, 1] }, f), null);
  assert.equal(hitPlane({ origin: [0, 0, 5], dir: [0, 0, -1] }, f, 1), null);
  assert.ok(hitPlane({ origin: [0, 0, 5], dir: [0, 0, -1] }, f, 10));
});

test("snapping is absolute on a plane square to the axes, including negative coordinates", () => {
  const f = frameFromNormal([0, 0, 0], [0, 0, 1]);
  assert.ok(squareToAxes(f));
  const p = snapOnPlane(f, -149, 251, { on: true, step: 100 });
  nearPt(p.point, [-100, 300, 0]);
  const half = snapOnPlane(f, -150, 150, { on: true, step: 100 });
  nearPt(half.point, [-200, 200, 0]);                       // halves round away from zero, symmetrically
  const off = snapOnPlane(f, -149.123, 251.5, { on: false, step: 100 });
  nearPt(off.point, [-149.123, 251.5, 0]);
});

test("a raised plane snaps in x and y, and its height is kept", () => {
  const f = frameFromNormal([0, 0, 300], [0, 0, 1]);
  const p = snapOnPlane(f, 130, -40, { on: true, step: 100 });
  nearPt(p.point, [100, 0, 300]);
});

test("a plane that is not square to the axes snaps from its own origin", () => {
  const s = Math.SQRT1_2;
  const f = frameFromNormal([50, 0, 0], [s, 0, s]);
  assert.ok(!squareToAxes(f));
  const p = snapOnPlane(f, 130, 70, { on: true, step: 100 });
  near(p.s, 100); near(p.t, 100);
});

test("scalar values snap symmetrically and never give negative zero", () => {
  assert.equal(snapValue(149, { on: true, step: 100 }), 100);
  assert.equal(snapValue(-151, { on: true, step: 100 }), -200);
  assert.ok(Object.is(snapValue(-10, { on: true, step: 100 }), 0));
  assert.equal(snapValue(12.3456789012, { on: false, step: 100 }), 12.345678901);
  assert.equal(snapValue(77, { on: true, step: 0 }), 77);           // an invalid step is ignored, not divided by
  assert.equal(snapValue(77, { on: true, step: NaN }), 77);
  assert.equal(clean(-0), 0);
});

test("to and from plane coordinates agree", () => {
  const f = frameFromNormal([10, 20, 30], [1, 1, 1]);
  const p = fromPlane(f, 3, -4, 5), c = toPlane(f, p);
  near(c.s, 3); near(c.t, -4); near(c.h, 5);
});

test("height from a ray: a worked example, and the along-the-axis case", () => {
  // eye at (10, 0, 0) looking along -x at the line x=0,y=0 (base at the origin, axis +z): the ray through height 7 returns 7
  near(heightOnAxis({ origin: [10, 0, 0], dir: [-1, 0, 0] }, [0, 0, 0], [0, 0, 1])!, 0);
  const d: Pt3 = [-10, 0, 7]; const len = Math.hypot(...d);
  near(heightOnAxis({ origin: [10, 0, 0], dir: [d[0] / len, 0, d[2] / len] }, [0, 0, 0], [0, 0, 1])!, 7);
  const d2: Pt3 = [-10, 0, -4]; const l2 = Math.hypot(...d2);
  near(heightOnAxis({ origin: [10, 0, 0], dir: [d2[0] / l2, 0, d2[2] / l2] }, [0, 0, 0], [0, 0, 1])!, -4);
  assert.equal(heightOnAxis({ origin: [0, 0, 10], dir: [0, 0, -1] }, [0, 0, 0], [0, 0, 1]), null);
});

test("pointerOnPlane returns the snapped hit or null", () => {
  const c = cam("top"), f = constructionFrame(c);
  const ray = pointerRay(c, W, H, EXTENT, W / 2, H / 2)!;
  const hit = pointerOnPlane(ray, f, { on: true, step: 100 })!;
  nearPt(hit.point, [0, 0, 0]);
  assert.equal(pointerOnPlane({ origin: [0, 0, 1], dir: [1, 0, 0] }, f, { on: true, step: 100 }), null);
});
}

// ----------------------------------------------------------------------------------------------------
{ // modeller api
/** The routes the server really registers for Modeller and the plug-in list (read from the Python source, so the client cannot drift from it; run from the SPADRA folder, as npm test does). */
const SERVER = [readFileSync("modeller/api.py", "utf8"), readFileSync("routes.py", "utf8")].join("\n");
const ROUTES = [...SERVER.matchAll(/@router\.route\("(GET|POST)", "([^"]+)"\)/g)].map((m) => ({ method: m[1]!, pattern: new RegExp(`^${m[2]!.replace(/\{[^}]+\}/g, "[^/]+")}$`) }));

interface Call { method: string; path: string; body?: unknown }
function recorder(): { calls: Call[]; client: never } {
  const calls: Call[] = [];
  const answer = (method: string) => async (path: string, body?: unknown) => { calls.push({ method, path: `/api${path.split("?")[0]}`, body }); return {}; };
  return { calls, client: { get: answer("GET"), post: answer("POST"), put: answer("PUT"), delete: answer("DELETE"), upload: async (path: string) => { calls.push({ method: "POST", path: `/api${path.split("?")[0]}` }); return {}; } } as never };
}

test("every Modeller client call goes to a route the server registers, with the method it expects", async () => {
  const { calls, client } = recorder();
  const api = new ModellerApi(client); const sid = "abc123";
  await api.info(); await api.catalog(); await api.create({ template: "blank", name: "M", unit: "mm" }); await api.open({ path: "x.sgeo" }); await api.state(sid);
  await api.op(sid, "create_primitive", {}); await api.preview(sid, "create_primitive"); await api.undo(sid); await api.redo(sid); await api.save(sid, {}); await api.autosave(sid);
  await api.exportFile(sid, { path: "a.sgeo" }); await api.check(sid); await api.send(sid, { mode: "embedded" }); await api.resync({ id: "e1", sid }); await api.importProfile(sid, {});
  await api.refreshProfile(sid, { body: "b1", from: { sid: "p" } }); await api.sectionToProfiler(sid, { body: "b1", axis: "z", offset: 0 }); await api.assistant(sid); await api.ask(sid, "Check the model");
  await api.approve(sid, "p1"); await api.reject(sid, "p1"); await api.library(); await api.close(sid, false); await api.openUpload(new File(["x"], "a.sgeo"));
  assert.ok(calls.length >= 24);
  for (const c of calls) assert.ok(ROUTES.some((r) => r.method === c.method && r.pattern.test(c.path)), `${c.method} ${c.path} is not a server route`);
});

test("an operation carries its name, its arguments and the wish for a fresh view and the revision it was made on", async () => {
  const { calls, client } = recorder();
  await new ModellerApi(client).op("s1", "set_param", { key: "W", value: 5 }, { view: true, expected_revision: 3 });
  assert.deepEqual(calls[0]!.body, { op: "set_param", args: { key: "W", value: 5 }, view: true, expected_revision: 3 });
  await new ModellerApi(client).op("s1", "stack", { body: "b1" });
  assert.deepEqual(calls[1]!.body, { op: "stack", args: { body: "b1" } });
});

test("approving a proposal can name the revision it was made for", async () => {
  const { calls, client } = recorder();
  await new ModellerApi(client).approve("s1", "p1", 4); await new ModellerApi(client).approve("s1", "p2");
  assert.deepEqual(calls[0]!.body, { expected_revision: 4 }); assert.deepEqual(calls[1]!.body, {});
});

test("Modeller is wired into the Plug-ins menu and opens its own window", () => {
  const shell = readFileSync("src/client/shell.ts", "utf8");
  assert.match(shell, /import \{ ModellerWorkspace, openModeller \} from "\.\/modeller_ui\.js"/);
  assert.match(shell, /id === "modeller"\) return T\(id, label, icon, true, \{ run: \(\) => \{ void openModeller\(\); \}/);
  assert.match(shell, /Edit in Modeller/);
});
}
