import assert from "node:assert/strict";
import { test } from "node:test";
import type { Camera, Pt3 } from "../src/client/math3d.js";
import { Interaction, type Effects, type Env, type Tool } from "../src/client/modeller_interaction.js";
import type { CreateOp } from "../src/client/modeller_create.js";
import type { EditOp } from "../src/client/modeller_pick.js";
import { unitsPerPixel } from "../src/client/modeller_plane.js";
import type { PlacedBody } from "../src/client/modeller_scene.js";
import { standardViews } from "../src/client/view_presets.js";

const W = 800, H = 600;
const near = (a: number, b: number, tol = 1e-6): void => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
const top = (): Camera => { const v = standardViews().find((x) => x.id === "top")!; return { yaw: v.yaw, pitch: v.pitch, distance: 4000, target: [0, 0, 0], ortho: true }; };

/** A box of quads, as the server triangulates one (see modeller_pick.test.ts). */
function cube(id: string, lo: Pt3, hi: Pt3): PlacedBody {
  const corners: Pt3[] = [];
  for (const z of [lo[2], hi[2]]) for (const [x, y] of [[lo[0], lo[1]], [hi[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]]] as const) corners.push([x, y, z]);
  const quads = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]];
  const indices: number[] = [], triFaces: number[] = [];
  quads.forEach((q, f) => { indices.push(q[0]!, q[1]!, q[2]!, q[0]!, q[2]!, q[3]!); triFaces.push(f, f); });
  const edges = [0, 1, 1, 2, 2, 3, 3, 0, 4, 5, 5, 6, 6, 7, 7, 4, 0, 4, 1, 5, 2, 6, 3, 7];
  return { id, object: `o_${id}`, name: id, visible: true, objectVisible: true, world: Float64Array.from(corners.flat()), indices: Uint32Array.from(indices),
    triFaces: Uint32Array.from(triFaces), faceIds: ["bottom", "top", "front", "right", "back", "left"].map((n) => `${id}:${n}`), vertexIds: corners.map((_, i) => `${id}:v${i}`),
    matrix: [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0], edges: Uint32Array.from(edges), bounds: [lo, hi] };
}

interface Log { creates: { op: CreateOp; name: string; shape: string }[]; moves: EditOp[][]; tools: Tool[]; status: string[]; repaints: number; selections: number }
function rig(bodies: PlacedBody[] = [], camera: Camera = top(), over: Partial<{ snap: boolean; step: number }> = {}) {
  const log: Log = { creates: [], moves: [], tools: [], status: [], repaints: 0, selections: 0 };
  const env: Env = { bodies: () => bodies, camera, size: () => ({ w: W, h: H }), unit: () => "mm", snapOn: () => over.snap ?? true, gridStep: () => over.step ?? 100, workplane: () => null };
  const fx: Effects = {
    repaint: () => { log.repaints++; }, status: (t) => log.status.push(t), selection: () => { log.selections++; },
    create: (op, name, shape) => log.creates.push({ op, name, shape }), move: (ops) => log.moves.push(ops), tool: (t) => log.tools.push(t),
  };
  const it = new Interaction(env, fx);
  const left = (x: number, y: number, m: Partial<{ shift: boolean; ctrl: boolean; alt: boolean }> = {}) => ({ x, y, button: 0 as const, shift: false, ctrl: false, alt: false, ...m });
  return { it, log, env, left, camera };
}
const UPP = unitsPerPixel(top(), H);
const px = (mm: number): number => mm / UPP;
const C = { x: W / 2, y: H / 2 };
/** The pixel of a world point on the ground when looking straight down at the origin. */
const at = (wx: number, wy: number): [number, number] => [C.x + px(wx), C.y - px(wy)];

test("a box is drawn by the pointer alone: press and drag the base, move and click the height; one create, then the tool returns to select", () => {
  const r = rig();
  r.it.setTool({ kind: "create", shape: "box" });
  assert.ok(r.it.creating()); assert.ok(r.it.hud());
  const [x0, y0] = at(0, 0), [x1, y1] = at(500, 200);
  r.it.down(r.left(x0, y0)); r.it.move({ x: x0 + 20, y: y0 - 10 }); r.it.move({ x: x1, y: y1 }); r.it.up(r.left(x1, y1));
  assert.equal(r.log.creates.length, 0, "the base alone does not create");
  const [hx, hy] = at(500, 200 + 300);
  r.it.move({ x: hx, y: hy }); r.it.down(r.left(hx, hy)); r.it.up(r.left(hx, hy));
  assert.equal(r.log.creates.length, 1);
  const c = r.log.creates[0]!, a = c.op.args as Record<string, any>;
  assert.equal(c.op.op, "create_primitive"); assert.equal(a.kind, "box");
  near(a.args.width, 500); near(a.args.depth, 200); near(a.args.height, 300);
  assert.equal(r.it.tool.kind, "select"); assert.equal(r.it.creating(), false);
});

test("Escape and a right click that does not move both cancel a drawing and create nothing", () => {
  const r = rig();
  r.it.setTool({ kind: "create", shape: "box" });
  const [x0, y0] = at(0, 0);
  r.it.down(r.left(x0, y0)); r.it.up(r.left(x0, y0));
  assert.ok(r.it.creating());
  assert.equal(r.it.key("Escape"), true);
  assert.equal(r.it.creating(), false); assert.equal(r.log.creates.length, 0); assert.equal(r.it.tool.kind, "select");

  r.it.setTool({ kind: "create", shape: "cylinder" });
  r.it.down({ x: 300, y: 300, button: 2, shift: false, ctrl: false, alt: false }); r.it.up({ x: 300, y: 300, button: 2, shift: false, ctrl: false, alt: false });
  assert.equal(r.it.creating(), false); assert.equal(r.log.creates.length, 0);
});

test("a right drag pans and does not cancel; a middle drag orbits; the wheel zooms", () => {
  const r = rig();
  r.it.setTool({ kind: "create", shape: "box" });
  const t0 = [...r.camera.target];
  r.it.down({ x: 300, y: 300, button: 2, shift: false, ctrl: false, alt: false });
  r.it.move({ x: 380, y: 300 });
  r.it.up({ x: 380, y: 300, button: 2, shift: false, ctrl: false, alt: false });
  assert.ok(r.it.creating(), "still armed after a pan");
  assert.ok(Math.abs(r.camera.target[0] - t0[0]!) > 1, "the view moved");
  const yaw0 = r.camera.yaw;
  r.it.down({ x: 300, y: 300, button: 1, shift: false, ctrl: false, alt: false });
  r.it.move({ x: 340, y: 300 });
  r.it.up({ x: 340, y: 300, button: 1, shift: false, ctrl: false, alt: false });
  assert.notEqual(r.camera.yaw, yaw0);
  const d0 = r.camera.distance; r.it.wheel(-100, C.x, C.y); assert.ok(r.camera.distance < d0);
});

test("with snapping on the base snaps to the grid; with it off it does not", () => {
  for (const snap of [true, false]) {
    const r = rig([], top(), { snap, step: 100 });
    r.it.setTool({ kind: "create", shape: "box" });
    const [x0, y0] = at(0, 0), [x1, y1] = at(487, 213);
    r.it.down(r.left(x0, y0)); r.it.move({ x: x1, y: y1 }); r.it.up(r.left(x1, y1));
    const [hx, hy] = at(487, 213 + 120);
    r.it.move({ x: hx, y: hy }); r.it.down(r.left(hx, hy));
    const a = (r.log.creates[0]!.op.args as any).args;
    if (snap) { near(a.width, 500); near(a.depth, 200); } else { assert.ok(Math.abs(a.width - 487) < UPP * 1.5); assert.ok(Math.abs(a.depth - 213) < UPP * 1.5); }
  }
});

test("a click picks at the current level: object, then vertex with Alt+1, edge with Alt+2, face with Alt+3", () => {
  const b = cube("a", [-100, -100, 0], [100, 100, 200]);
  const r = rig([b]);
  const click = (x: number, y: number) => { r.it.down(r.left(x, y)); r.it.up(r.left(x, y)); };
  click(...at(0, 0));
  assert.equal(r.it.selection.count(), 1); assert.equal(r.it.selection.mode, "object");
  click(5, 5); assert.equal(r.it.selection.count(), 0, "a click on nothing clears");
  assert.equal(r.it.key("1", { alt: true }), true); assert.equal(r.it.selection.mode, "vertex");
  click(...at(100, 100)); assert.ok(r.it.selection.has("a", "a:v6"));
  r.it.key("2", { alt: true }); assert.equal(r.it.selection.mode, "edge");
  click(at(0, 100)[0], at(0, 100)[1]); assert.equal(r.it.selection.count(), 1);
  r.it.key("3", { alt: true }); click(...at(30, 40));
  assert.ok(r.it.selection.has("a", "a:top"), "the top face from above");
  assert.ok(r.log.selections >= 4);
});

test("a rectangle selects the faces it wholly contains and sees; Shift adds, Ctrl toggles", () => {
  const b = cube("a", [-100, -100, 0], [100, 100, 200]);
  const r = rig([b]);
  r.it.key("3", { alt: true });
  const [x0, y0] = at(-300, 300), [x1, y1] = at(300, -300);
  r.it.down(r.left(x0, y0)); r.it.move({ x: x1, y: y1 }); assert.ok(r.it.marquee); r.it.up(r.left(x1, y1));
  assert.equal(r.it.marquee, null);
  assert.ok(r.it.selection.has("a", "a:top"));
  assert.ok(!r.it.selection.has("a", "a:bottom"), "the bottom face is hidden from above");
  const n = r.it.selection.count();
  r.it.down(r.left(...at(0, 0), { ctrl: true })); r.it.up(r.left(...at(0, 0), { ctrl: true }));
  assert.equal(r.it.selection.count(), n - 1, "Ctrl-click toggled the top face off");
});

test("the Move tool carries a selected vertex by a snapped drag as one move_vertices operation", () => {
  const b = cube("a", [-100, -100, 0], [100, 100, 200]);
  const r = rig([b]);
  r.it.key("1", { alt: true });
  r.it.down(r.left(...at(100, 100))); r.it.up(r.left(...at(100, 100)));
  assert.ok(r.it.selection.has("a", "a:v6"));
  r.it.setTool({ kind: "move" });
  const [x0, y0] = at(100, 100), [x1, y1] = at(300, 100);
  r.it.down(r.left(x0, y0)); r.it.move({ x: x1, y: y1 });
  assert.ok(r.it.movingBy(), "a ghost to paint while dragging");
  r.it.up(r.left(x1, y1));
  assert.equal(r.log.moves.length, 1); assert.equal(r.log.moves[0]!.length, 1);
  const op = r.log.moves[0]![0]!;
  assert.equal(op.op, "move_vertices");
  const args = op.args as { body: string; vertices: string[]; delta: number[] };
  assert.equal(args.body, "a"); assert.deepEqual(args.vertices, ["a:v6"]);
  near(args.delta[0]!, 200); near(args.delta[1]!, 0); near(args.delta[2]!, 0);
});

test("the Move tool picks what is pressed and sends nothing for a click; a click on empty space with nothing selected just stays empty", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  r.it.setTool({ kind: "move" });
  r.it.down(r.left(...at(0, 0))); r.it.up(r.left(...at(0, 0)));
  assert.equal(r.log.moves.length, 0, "no drag, no operation");
  assert.equal(r.it.selection.count(), 1, "the press picked the object");
  r.it.key("Escape"); r.it.selection.clear();
  r.it.setTool({ kind: "move" });
  r.it.down(r.left(5, 5)); r.it.move({ x: 90, y: 90 }); r.it.up(r.left(90, 90));
  assert.equal(r.log.moves.length, 0); assert.equal(r.it.selection.count(), 0);
});

const dragOf = (r: ReturnType<typeof rig>, from: [number, number], to: [number, number], mods: Partial<{ shift: boolean; ctrl: boolean }> = {}) => {
  r.it.down(r.left(from[0], from[1], mods)); r.it.move({ x: (from[0] + to[0]) / 2, y: (from[1] + to[1]) / 2 }); r.it.move({ x: to[0], y: to[1] }); r.it.up(r.left(to[0], to[1], mods));
};
const selectObject = (r: ReturnType<typeof rig>, p: [number, number]) => { r.it.down(r.left(p[0], p[1])); r.it.up(r.left(p[0], p[1])); };

test("dragging a selected object moves it, with no tool chosen: one move_objects, by whole grid steps", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  selectObject(r, at(0, 0));
  assert.equal(r.it.selection.mode, "object"); assert.equal(r.it.selection.count(), 1);
  assert.equal(r.it.tool.kind, "select");
  dragOf(r, at(0, 0), at(330, 120));
  assert.equal(r.log.moves.length, 1); assert.equal(r.log.moves[0]!.length, 1);
  const op = r.log.moves[0]![0]!; assert.equal(op.op, "move_objects");
  const a = op.args as { objects: string[]; delta: number[] };
  assert.deepEqual(a.objects, ["o_a"]);
  near(a.delta[0]!, 300); near(a.delta[1]!, 100); near(a.delta[2]!, 0);
  assert.equal(r.it.movingBy(), null, "the ghost is gone once the move is sent");
});

test("an object that is not on the grid keeps its offset: it moves by whole steps, it is not pulled onto the grid", () => {
  const r = rig([cube("a", [-67, -100, 0], [133, 100, 200])]);
  selectObject(r, at(0, 0));
  dragOf(r, at(0, 0), at(130, 0));
  const a = r.log.moves[0]![0]!.args as { delta: number[] };
  near(a.delta[0]!, 100); near(a.delta[1]!, 0);
});

test("pressing off the selection and dragging draws a rectangle: nothing is moved", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  selectObject(r, at(0, 0));
  r.it.down(r.left(...at(-300, 300))); r.it.move({ x: at(300, -300)[0], y: at(300, -300)[1] });
  assert.ok(r.it.marquee, "a rectangle"); assert.equal(r.it.movingBy(), null);
  r.it.up(r.left(...at(300, -300)));
  assert.equal(r.log.moves.length, 0);
});

test("a click on the selection still selects (Ctrl toggles it off); only a drag carries it", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  selectObject(r, at(0, 0));
  r.it.down(r.left(...at(0, 0), { ctrl: true })); r.it.up(r.left(...at(0, 0), { ctrl: true }));
  assert.equal(r.it.selection.count(), 0); assert.equal(r.log.moves.length, 0);
});

test("with the Move tool, pressing on an object that is not selected picks it and carries it in one drag", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  r.it.setTool({ kind: "move" });
  dragOf(r, at(0, 0), at(200, 0));
  assert.equal(r.it.selection.count(), 1);
  assert.equal(r.log.moves.length, 1);
  const a = r.log.moves[0]![0]!.args as { objects: string[]; delta: number[] }; near(a.delta[0]!, 200);
  assert.equal(r.it.tool.kind, "move", "the tool stays on for the next object");
});

test("with the Move tool on, a drag from empty space carries what is already selected", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  selectObject(r, at(0, 0)); r.it.setTool({ kind: "move" });
  dragOf(r, [60, 60], [60 + px(300), 60]);
  assert.equal(r.log.moves.length, 1); near((r.log.moves[0]![0]!.args as { delta: number[] }).delta[0]!, 300);
});

test("dragging a selected vertex needs no tool either: one move_vertices, and objects and vertices are told apart by the level", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  r.it.key("1", { alt: true });
  selectObject(r, at(100, 100));
  assert.ok(r.it.selection.has("a", "a:v6"));
  dragOf(r, at(100, 100), at(300, 100));
  assert.equal(r.log.moves[0]![0]!.op, "move_vertices");
  near((r.log.moves[0]![0]!.args as { delta: number[] }).delta[0]!, 200);
});

test("X, Y and Z lock a drag to one world axis; the same key lets go; Z is refused when looking straight down", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  selectObject(r, at(0, 0));
  const [x0, y0] = at(0, 0), [x1, y1] = at(300, 200);
  r.it.down(r.left(x0, y0)); r.it.move({ x: x0 + 30, y: y0 - 10 }); r.it.move({ x: x1, y: y1 });
  near(r.it.movingBy()![0]!, 300); near(r.it.movingBy()![1]!, 200);
  assert.equal(r.it.key("x"), true); assert.equal(r.it.moveAxis(), "X");
  near(r.it.movingBy()![0]!, 300); near(r.it.movingBy()![1]!, 0);
  r.it.move({ x: at(500, 400)[0], y: at(500, 400)[1] }); near(r.it.movingBy()![0]!, 500); near(r.it.movingBy()![1]!, 0);
  r.it.key("y"); assert.equal(r.it.moveAxis(), "Y"); near(r.it.movingBy()![0]!, 0); near(r.it.movingBy()![1]!, 400);
  r.it.key("y"); assert.equal(r.it.moveAxis(), null, "the same key again moves freely");
  r.it.key("z"); assert.equal(r.it.moveAxis(), null, "up and down cannot be told apart from above");
  assert.ok(r.log.status.some((s) => /Looking along the Z axis/.test(s)));
  r.it.key("x"); r.it.up(r.left(x1, y1));
  assert.equal(r.log.moves.length, 1);
  const a = r.log.moves[0]![0]!.args as { delta: number[] }; near(a.delta[1]!, 0);
});

test("in a front view Ctrl carries the object straight up or down", () => {
  const front = standardViews().find((x) => x.id === "front")!;
  const cam: Camera = { yaw: front.yaw, pitch: front.pitch, distance: 4000, target: [0, 0, 100], ortho: true };
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])], cam);
  const upp = unitsPerPixel(cam, H), pxAt = (wx: number, wz: number): [number, number] => [W / 2 + wx / upp, H / 2 - (wz - 100) / upp];
  selectObject(r, pxAt(0, 100));
  dragOf(r, pxAt(0, 100), pxAt(80, 400), { ctrl: true });
  assert.equal(r.log.moves.length, 1);
  const a = r.log.moves[0]![0]!.args as { delta: number[] };
  near(a.delta[0]!, 0); near(a.delta[1]!, 0); near(a.delta[2]!, 300);
});

test("Esc cancels a drag in progress: nothing is sent and the ghost goes", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  selectObject(r, at(0, 0));
  r.it.down(r.left(...at(0, 0))); r.it.move({ x: at(0, 0)[0] + 20, y: at(0, 0)[1] }); r.it.move({ x: at(300, 0)[0], y: at(300, 0)[1] });
  assert.ok(r.it.movingBy()); assert.equal(r.it.carrying(), true);
  assert.equal(r.it.key("Escape"), true);
  assert.equal(r.it.movingBy(), null); assert.equal(r.it.carrying(), false);
  r.it.up(r.left(...at(300, 0)));
  assert.equal(r.log.moves.length, 0);
  assert.ok(r.log.status.some((s) => /cancelled/i.test(s)));
});

test("W switches the Move tool on and off, and the pointer shows a move cursor over what is selected", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  assert.equal(r.it.key("w"), true); assert.equal(r.it.tool.kind, "move");
  assert.equal(r.it.key("w"), true); assert.equal(r.it.tool.kind, "select");
  assert.equal(r.it.key("w", { ctrl: true }), false, "Ctrl+W is not ours");
  r.it.move({ x: at(0, 0)[0], y: at(0, 0)[1] }); r.it.updateHover();
  assert.equal(r.it.canGrab(), false, "nothing selected yet");
  selectObject(r, at(0, 0)); r.it.move({ x: at(0, 0)[0], y: at(0, 0)[1] }); r.it.updateHover();
  assert.equal(r.it.canGrab(), true);
});

test("the Move tool works at the Object level too: it stays on when the level changes", () => {
  const r = rig([cube("a", [-100, -100, 0], [100, 100, 200])]);
  r.it.setTool({ kind: "move" });
  r.it.key("1", { alt: true }); r.it.key("0", { alt: true });
  assert.equal(r.it.tool.kind, "move");
});

test("standard views and the projection switch change the camera the way the view presets say", () => {
  const r = rig([], { yaw: 0.7, pitch: 0.6, distance: 4000, target: [0, 0, 0], ortho: false });
  r.it.viewTo("top");
  const top = standardViews().find((x) => x.id === "top")!;
  near(r.camera.yaw, top.yaw); near(r.camera.pitch, top.pitch);
  r.it.setOrtho(true); assert.equal(r.camera.ortho, true);
  r.it.setOrtho(false); assert.equal(r.camera.ortho, false);
});

test("hover follows the pointer at the current level and clears while drawing", () => {
  const b = cube("a", [-100, -100, 0], [100, 100, 200]);
  const r = rig([b]);
  r.it.move({ x: at(0, 0)[0], y: at(0, 0)[1] });
  assert.equal(r.it.updateHover(), true); assert.equal(r.it.hover!.body, "a");
  assert.equal(r.it.updateHover(), false, "unchanged");
  r.it.move({ x: 5, y: 5 }); assert.equal(r.it.updateHover(), true); assert.equal(r.it.hover, null);
  r.it.setTool({ kind: "create", shape: "box" });
  r.it.move({ x: at(0, 0)[0], y: at(0, 0)[1] }); r.it.updateHover(); assert.equal(r.it.hover, null);
});

test("axis handle projects movement and subtractive picks leave other selections intact", () => {
  const b = cube("a",[-500,-500,0],[500,500,500]);
  const {it,left,log} = rig([b]);
  it.selection.apply({body:b.id,id:b.object},"replace");
  it.setTool({kind:"move"});
  it.beginAxisDrag(462,300,0);
  it.move(left(530,250));
  assert.equal(it.moveAxis(),"X");
  it.up(left(530,250));
  const delta = log.moves[0]![0]!.args["delta"] as number[];
  assert.ok(delta[0]); assert.deepEqual(delta.slice(1),[0,0]);
  it.setTool({kind:"select"});
  it.selection.apply({body:"b",id:"other"},"add");
  const e = left(400,300,{shift:true,ctrl:true});
  it.down(e); it.up(e);
  assert.deepEqual([...it.selection.objects()],["other"]);
});
