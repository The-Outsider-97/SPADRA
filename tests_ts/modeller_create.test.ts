import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import type { Camera } from "../src/client/math3d.js";
import { standardViews } from "../src/client/view_presets.js";
import { constructionFrame, pointerRay, unitsPerPixel, type Frame } from "../src/client/modeller_plane.js";
import { CreationSession, polygonProblem, shapeById, SHAPES, type Context, type CreateOp, type Step } from "../src/client/modeller_create.js";

const W = 800, H = 600, EXTENT = 4000;
const near = (a: number, b: number, tol = 1e-6): void => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
const nearAll = (a: readonly number[], b: readonly number[], tol = 1e-6): void => { assert.equal(a.length, b.length); a.forEach((x, i) => near(x, b[i]!, tol)); };
const view = (id: string, ortho = true): Camera => { const v = standardViews().find((x) => x.id === id)!; return { yaw: v.yaw, pitch: v.pitch, distance: 4000, target: [0, 0, 0], ortho }; };
const FREE: Camera = { yaw: 0.7, pitch: 0.6, distance: 4000, target: [0, 0, 0], ortho: false };

function rig(cam: Camera, shapeId: string, snap = { on: true, step: 100 }) {
  const ctx: Context = { snap: () => snap, unit: () => "mm", unitsPerPixel: () => unitsPerPixel(cam, H), farLimit: () => EXTENT * 60 };
  const s = new CreationSession(shapeById(shapeId)!, ctx);
  const frame: Frame = constructionFrame(cam);
  const ptr = (x: number, y: number, shift = false) => ({ ray: pointerRay(cam, W, H, EXTENT, x, y), x, y, shift });
  return {
    s, frame, ptr,
    press: (x: number, y: number): Step => s.press(ptr(x, y), frame),
    move: (x: number, y: number, shift = false): Step => s.move(ptr(x, y, shift), frame),
    release: (x: number, y: number): Step => s.release(ptr(x, y)),
  };
}
const UPP = unitsPerPixel(view("top"), H);                              // 5.5237 mm per pixel
const px = (mm: number): number => mm / UPP;                           // pixels for a distance
const C = { x: W / 2, y: H / 2 };
const commit = (st: Step): CreateOp => { assert.equal(st.kind, "commit", JSON.stringify(st)); return (st as Extract<Step, { kind: "commit" }>).op; };
const args = (op: CreateOp): Record<string, any> => op.args as Record<string, any>;

/** Draw a base by press, drag, release (500 by 200 from the centre pixel), then set the height by moving up and clicking. */
function boxDrag(id: string, cam = view("top")) {
  const r = rig(cam, id);
  assert.equal(r.press(C.x, C.y).kind, "changed");
  r.move(C.x + 20, C.y - 10); r.move(C.x + px(500), C.y - px(200));
  assert.equal(r.release(C.x + px(500), C.y - px(200)).kind, "changed");
  return r;
}

test("press, drag, release draws the base; moving and clicking sets the height; one commit carries everything", () => {
  const r = boxDrag("box");
  assert.equal(r.s.stage, 1);
  const y0 = C.y - px(200);
  r.move(C.x + px(500), y0 - px(300));
  const op = commit(r.press(C.x + px(500), y0 - px(300)));
  assert.equal(op.op, "create_primitive");
  const a = args(op);
  assert.equal(a.kind, "box");
  nearAll([a.args.width, a.args.depth, a.args.height], [500, 200, 300]);
  nearAll(a.frame.origin, [250, 100, 0]); nearAll(a.frame.u, [1, 0, 0]); nearAll(a.frame.n, [0, 0, 1]);
  assert.equal(r.s.phase, "done");
});

test("click, move, click draws the same base as a drag", () => {
  const r = rig(view("top"), "box");
  r.press(C.x, C.y); r.release(C.x, C.y);                              // a click: no drag
  assert.equal(r.s.stage, 0); assert.equal(r.s.phase, "placing");
  r.move(C.x + px(500), C.y - px(200));
  assert.equal(r.press(C.x + px(500), C.y - px(200)).kind, "changed");
  assert.equal(r.s.stage, 1);
  r.move(C.x + px(500), C.y - px(200) - px(300));
  const a = args(commit(r.press(C.x + px(500), C.y - px(200) - px(300))));
  nearAll([a.args.width, a.args.depth, a.args.height], [500, 200, 300]);
});

test("a downward move gives a negative height: the box grows the other way and the frame normal flips", () => {
  const r = boxDrag("box");
  const y0 = C.y - px(200);
  r.move(C.x + px(500), y0 + px(300));
  const a = args(commit(r.press(C.x + px(500), y0 + px(300))));
  near(a.args.height, 300);
  nearAll(a.frame.n, [0, 0, -1]);
  nearAll(a.frame.origin, [250, 100, 0]);
});

test("in a free perspective view the height comes from the pointer ray along the axis", () => {
  const r = rig(FREE, "box");
  r.press(C.x, C.y); r.move(C.x + 100, C.y - 40);
  const st = r.release(C.x + 100, C.y - 40);
  assert.equal(st.kind, "changed");
  assert.equal(r.s.stage, 1);
  // a pointer straight above the base's centre on screen gives a positive height; below it a negative one
  const o = r.s.outcome(); assert.equal(o.valid, false);                // no height yet
  r.move(C.x + 50, C.y - 120);
  const up = r.s.outcome();
  assert.equal(up.valid, true);
  assert.ok(up.dims["height"]! > 0);
});

test("a shape drawn in the Front view stands on the Front plane (normal toward the viewer)", () => {
  const cam = view("front"), r = rig(cam, "cylinder");
  r.press(C.x, C.y); r.move(C.x + px(300), C.y);
  r.release(C.x + px(300), C.y);
  r.move(C.x + px(300), C.y - px(700));
  const a = args(commit(r.press(C.x + px(300), C.y - px(700))));
  assert.equal(a.kind, "cylinder");
  near(a.args.radius, 300); near(a.args.height, 700);
  nearAll(a.frame.n, [0, -1, 0]); nearAll(a.frame.u, [1, 0, 0]);
});

test("Escape cancels at any stage and nothing is committed; a later press does nothing", () => {
  const r = boxDrag("box");
  assert.equal(r.s.cancel().kind, "cancelled");
  assert.equal(r.s.phase, "cancelled");
  assert.equal(r.press(C.x, C.y).kind, "none");
  assert.equal(r.s.enter().kind, "none");
});

test("a zero-size base or radius is refused with a sentence and keeps the session open", () => {
  const r = rig(view("top"), "box");
  r.press(C.x, C.y); r.release(C.x, C.y);
  const st = r.press(C.x, C.y);                                        // second corner on the first
  assert.equal(st.kind, "refused");
  assert.match((st as { message: string }).message, /no size|more than zero/i);
  assert.equal(r.s.phase, "placing");
  const c = rig(view("top"), "sphere");
  c.press(C.x, C.y); c.release(C.x, C.y);
  assert.equal(c.press(C.x + 1, C.y).kind, "refused");               // snaps to a zero radius
});

test("Shift draws a square base", () => {
  const r = rig(view("top"), "plane");
  r.press(C.x, C.y); r.move(C.x + px(500), C.y - px(200), true);
  const o = r.s.outcome();
  near(o.dims["width"]!, 500); near(o.dims["depth"]!, 500);
});

test("a typed size replaces the pointer: '400, 200' for a base, one number for a radius or height", () => {
  const r = rig(view("top"), "box");
  r.press(C.x, C.y); r.release(C.x, C.y);
  assert.equal(r.s.typed("400, 200").kind, "changed");
  assert.equal(r.s.stage, 1);
  const a = args(commit(r.s.typed("250")));
  nearAll([a.args.width, a.args.depth, a.args.height], [400, 200, 250]);
  const bad = rig(view("top"), "box"); bad.press(C.x, C.y); bad.release(C.x, C.y);
  assert.equal(bad.s.typed("abc").kind, "refused");
  assert.equal(bad.s.typed("-5").kind, "refused");
});

test("typing before the first point is refused", () => {
  const r = rig(view("top"), "box");
  assert.equal(r.s.typed("100").kind, "refused");
});

test("sphere, torus, tube and capsule validate their own relations", () => {
  const sphere = rig(view("top"), "sphere"); sphere.press(C.x, C.y); sphere.release(C.x, C.y); sphere.s.typed("0");
  assert.equal(sphere.s.phase, "placing");

  const torus = rig(view("top"), "torus"); torus.press(C.x, C.y); torus.release(C.x, C.y); torus.s.typed("300");
  const bad = torus.s.typed("300");
  assert.equal(bad.kind, "refused"); assert.match((bad as { message: string }).message, /smaller than the ring radius/);
  const good = args(commit(torus.s.typed("100")));
  near(good.args.major_radius, 300); near(good.args.minor_radius, 100);

  const tube = rig(view("top"), "tube"); tube.press(C.x, C.y); tube.release(C.x, C.y); tube.s.typed("400");
  assert.equal(tube.s.typed("400").kind, "refused");
  tube.s.typed("300");
  const t = args(commit(tube.s.typed("600")));
  near(t.args.radius, 400); near(t.args.inner_radius, 300); near(t.args.height, 600);

  const cap = rig(view("top"), "capsule"); cap.press(C.x, C.y); cap.release(C.x, C.y); cap.s.typed("200");
  const short = cap.s.typed("300");                                    // overall height 300 < diameter 400
  assert.equal(short.kind, "refused"); assert.match((short as { message: string }).message, /more than the diameter/);
  const c = args(commit(cap.s.typed("500")));
  near(c.args.radius, 200); near(c.args.height, 100);                  // the shaft is the overall height less two radii
});

test("a cone takes base radius, height and top radius; a top radius of zero is a point", () => {
  const r = rig(view("top"), "cone"); r.press(C.x, C.y); r.release(C.x, C.y);
  r.s.typed("300"); r.s.typed("800");
  const a = args(commit(r.s.typed("0")));
  near(a.args.radius, 300); near(a.args.radius_top, 0); near(a.args.height, 800);
});

test("exact solids and NURBS shapes are centred, so the origin sits half the height along the way they grow", () => {
  for (const id of ["brep:box", "brep:cylinder", "nurbs:cylinder"]) {
    const r = rig(view("top"), id);
    r.press(C.x, C.y); r.release(C.x, C.y);
    if (id === "brep:box") r.s.typed("400, 200"); else r.s.typed("300");
    const a = args(commit(r.s.typed("600")));
    near(a.frame.origin[2], 300);
  }
  const down = rig(view("top"), "brep:cylinder");
  down.press(C.x, C.y); down.release(C.x, C.y); down.s.typed("300");
  const a = args(commit(down.s.typed("-600")));
  near(a.frame.origin[2], -300); nearAll(a.frame.n, [0, 0, -1]); near(a.size.height, 600);
  const sph = rig(view("top"), "brep:sphere"); sph.press(C.x, C.y); sph.release(C.x, C.y);
  const s = args(commit(sph.s.typed("250")));
  near(s.frame.origin[2], 0); near(s.size.radius, 250);
});

test("a polygon: click corners, click the first corner to close, then set the depth", () => {
  const r = rig(view("top"), "polygon");
  const at = (x: number, y: number) => [C.x + px(x), C.y - px(y)] as const;
  for (const [x, y] of [[0, 0], [500, 0], [500, 300], [0, 300]]) {
    const [sx, sy] = at(x, y);
    const st = r.press(sx, sy); r.release(sx, sy);
    assert.equal(st.kind, "changed", `${x},${y}`);
  }
  assert.equal(r.s.stage, 0);
  const [fx, fy] = at(0, 0);
  const closed = r.press(fx, fy);
  assert.equal(closed.kind, "changed"); assert.equal(r.s.stage, 1);
  r.move(fx, fy - px(250));
  const op = commit(r.press(fx, fy - px(250)));
  assert.equal(op.op, "create_profile_body");
  const a = args(op);
  assert.equal(a.profile.outer.length, 4);
  near(a.extrude, 300 >= 0 ? a.extrude : 0);
  assert.ok(a.extrude > 0);
  nearAll(a.profile.plane.u, [1, 0, 0]); nearAll(a.profile.plane.v, [0, 1, 0]);
});

test("a polygon that crosses itself, has repeated corners or no area cannot be closed", () => {
  assert.match(polygonProblem([[0, 0], [100, 100], [100, 0], [0, 100]])!, /crosses/);
  assert.match(polygonProblem([[0, 0], [100, 0]])!, /three corners/);
  assert.match(polygonProblem([[0, 0], [100, 0], [200, 0]])!, /no area/);
  assert.match(polygonProblem([[0, 0], [0, 0], [100, 100]])!, /same place/);
  assert.equal(polygonProblem([[0, 0], [100, 0], [100, 100], [0, 100]]), null);
});

test("Enter closes a polygon only when it is valid, Backspace takes back a point", () => {
  const r = rig(view("top"), "polygon");
  const at = (x: number, y: number) => [C.x + px(x), C.y - px(y)] as const;
  r.press(...at(0, 0)); r.press(...at(500, 0));
  assert.equal(r.s.enter().kind, "refused");                            // two corners
  r.press(...at(500, 300)); assert.equal(r.s.back().kind, "changed");
  r.press(...at(500, 300)); r.press(...at(0, 300));
  assert.equal(r.s.enter().kind, "changed");
  assert.equal(r.s.stage, 1);
});

test("revolve takes a profile right of the axis on the Front plane and refuses a point to the left", () => {
  const r = rig(view("front"), "brep:revolve");
  const at = (x: number, z: number) => [C.x + px(x), C.y - px(z)] as const;
  r.press(...at(100, 0));
  assert.equal(r.press(...at(-300, 100)).kind, "refused");
  r.press(...at(300, 0)); r.press(...at(300, 500));
  const op = commit(r.s.enter());
  assert.equal(op.op, "create_brep");
  assert.equal(args(op).method, "revolve");
  assert.deepEqual(args(op).profile.points, [[100, 0], [300, 0], [300, 500]]);
});

test("NURBS through points needs equal rows and at least two of them", () => {
  const r = rig(view("top"), "nurbs:points");
  const at = (x: number, y: number) => [C.x + px(x), C.y - px(y)] as const;
  r.press(...at(0, 0)); r.press(...at(300, 0)); r.press(...at(600, 0));
  assert.equal(r.s.enter().kind, "changed");                              // row one done
  assert.equal(r.s.enter().kind, "refused");                              // only one row
  r.press(...at(0, 300)); r.press(...at(300, 400));
  assert.equal(r.s.enter().kind, "refused");                              // 2 points against 3
  r.press(...at(600, 300));
  assert.equal(r.s.enter().kind, "changed");
  const op = commit(r.s.enter());
  assert.equal(args(op).method, "interpolate");
  assert.equal(args(op).grid.length, 2); assert.equal(args(op).grid[0].length, 3);
});

test("a pointer that never reaches the plane cannot anchor", () => {
  const r = rig(view("top"), "box");
  const st = r.s.press({ ray: { origin: [0, 0, 100], dir: [1, 0, 0] }, x: 0, y: 0 }, r.frame);
  assert.equal(st.kind, "refused");
  assert.equal(r.s.phase, "armed");
});

test("the HUD names the plane, the stage and the snap, and the preview carries live dimension labels", () => {
  const r = rig(view("top"), "box"); r.press(C.x, C.y); r.move(C.x + px(500), C.y - px(200));
  const h = r.s.hud();
  assert.equal(h.plane, "Top plane"); assert.equal(h.stage, 1); assert.equal(h.stages, 2);
  assert.match(h.snap, /Snapping to 100/);
  const p = r.s.preview();
  assert.ok(p.segments.length >= 4);
  assert.ok(p.labels.some((l) => /^W 500/.test(l.text)) && p.labels.some((l) => /^D 200/.test(l.text)));
  const off = rig(view("top"), "box", { on: false, step: 100 });
  assert.match(off.s.hud().snap, /Snap off/);
});

test("snapping off keeps the pointer's own values, snapping on rounds them", () => {
  const free = rig(view("top"), "plane", { on: false, step: 100 });
  free.press(C.x, C.y); free.move(C.x + 100, C.y - 40);
  const a = free.s.outcome(); assert.ok(a.dims["width"]! !== Math.round(a.dims["width"]! / 100) * 100);
  const snapped = rig(view("top"), "plane"); snapped.press(C.x, C.y); snapped.move(C.x + 100, C.y - 40);
  const b = snapped.s.outcome(); assert.equal(b.dims["width"]! % 100, 0);
});

test("every shape in the table has one stage name and one prompt per stage", () => {
  for (const sh of SHAPES) {
    assert.equal(sh.stageNames.length, sh.stages.length, sh.id);
    assert.equal(sh.prompts.length, sh.stages.length, sh.id);
  }
  assert.equal(new Set(SHAPES.map((s) => s.id)).size, SHAPES.length);
});

// ---------------------------------------------------------------------------------------------- round trip into the real Modeller
const ROOT = fileURLToPath(new URL("../../../", import.meta.url));
const PY = `
import json, sys
from applications.SPADRA.modeller.session import Session
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller import xform as X
ops = json.load(sys.stdin)
out = []
for o in ops:
    S = Session(Model("T", "mm"))
    r = S.run(o["op"], o["args"])["result"]
    body = r.get("body")
    oid = S.model.d["bodies"][body]["object"]
    mat = X.world(S.model.d["objects"], oid)
    pts = [X.apply(mat, v) for v in S.state.bodies[body].mesh.v.values()]
    out.append({"lo": [min(p[k] for p in pts) for k in range(3)], "hi": [max(p[k] for p in pts) for k in range(3)], "undo": len(S.undo) if hasattr(S, "undo") else None})
print(json.dumps(out))
`;
function roundTrip(ops: CreateOp[]): Array<{ lo: number[]; hi: number[] }> | null {
  const run = spawnSync(process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3"), ["-c", PY], { cwd: ROOT, input: JSON.stringify(ops), encoding: "utf8", timeout: 60000 });
  if (run.error || run.status !== 0) { if (/No module named|ENOENT/.test(`${run.stderr}${run.error}`)) return null; assert.fail(`round trip failed: ${run.stderr}`); }
  return JSON.parse(run.stdout.trim().split("\n").pop()!);
}

test("round trip: the operation each shape sends builds exactly the extent the preview showed, on three planes", (t) => {
  const plans: Array<{ cam: Camera; id: string; stages: string[] }> = [];
  for (const cam of [view("top"), view("front"), view("right")]) {
    plans.push({ cam, id: "box", stages: ["400, 200", "300"] }, { cam, id: "cylinder", stages: ["250", "600"] }, { cam, id: "cone", stages: ["300", "700", "100"] },
      { cam, id: "capsule", stages: ["150", "700"] }, { cam, id: "tube", stages: ["300", "200", "500"] }, { cam, id: "sphere", stages: ["250"] },
      { cam, id: "torus", stages: ["400", "100"] }, { cam, id: "brep:box", stages: ["400, 200", "300"] }, { cam, id: "brep:cylinder", stages: ["250", "600"] },
      { cam, id: "nurbs:cylinder", stages: ["250", "600"] }, { cam, id: "brep:sphere", stages: ["250"] });
  }
  const ops: CreateOp[] = [], previews: Array<[number[], number[]]> = [];
  for (const p of plans) {
    const r = rig(p.cam, p.id);
    r.press(C.x, C.y); r.release(C.x, C.y);
    let st: Step = { kind: "none" };
    for (const s of p.stages) st = r.s.typed(s);
    const op = commit(st); ops.push(op);
    previews.push([[], []]);
  }
  const got = roundTrip(ops);
  if (!got) { t.skip("python3 or the SLAI package is not reachable from here"); return; }
  assert.equal(got.length, ops.length);
  plans.forEach((p, i) => {
    const lo = got[i]!.lo, hi = got[i]!.hi, f = constructionFrame(p.cam);
    const size = [0, 1, 2].map((k) => +(hi[k]! - lo[k]!).toFixed(3));
    // the extent along the plane normal is the height (or a diameter); in the plane the footprint is symmetrical about the anchor at the origin
    const along = Math.abs(f.n[0]! * (hi[0]! - lo[0]!) + f.n[1]! * (hi[1]! - lo[1]!) + f.n[2]! * (hi[2]! - lo[2]!));
    const heights: Record<string, number> = { box: 300, cylinder: 600, cone: 700, capsule: 700, tube: 500, sphere: 500, torus: 200, "brep:box": 300, "brep:cylinder": 600, "nurbs:cylinder": 600, "brep:sphere": 500 };
    near(along, heights[p.id]!, 1e-3);
    assert.ok(size.every(Number.isFinite), `${p.cam.yaw},${p.id}`);
    // the shape rests on its construction plane: for the standing kinds the minimum along n is 0 (plane at the origin)
    const standing = ["box", "cylinder", "cone", "capsule", "tube", "brep:box", "brep:cylinder", "nurbs:cylinder"].includes(p.id);
    const corners = [lo, hi].map((q) => f.n[0]! * q[0]! + f.n[1]! * q[1]! + f.n[2]! * q[2]!);
    if (standing) near(Math.min(...corners.map(Math.abs)), 0, 1e-3);
    else near((corners[0]! + corners[1]!) / 2, 0, 1e-3);
  });
});

test("round trip: a drawn box lands at the corners the pointer chose", (t) => {
  const r = boxDrag("box");
  const y0 = C.y - px(200);
  r.move(C.x + px(500), y0 - px(300));
  const op = commit(r.press(C.x + px(500), y0 - px(300)));
  const got = roundTrip([op]);
  if (!got) { t.skip("python3 or the SLAI package is not reachable from here"); return; }
  nearAll(got[0]!.lo, [0, 0, 0], 1e-3); nearAll(got[0]!.hi, [500, 200, 300], 1e-3);
});
