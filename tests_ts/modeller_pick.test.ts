import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { cameraMatrices, HOME_VIEW, transform, type Camera, type Pt3 } from "../src/client/math3d.js";
import type { MdScene } from "../src/client/modeller_api.js";
import {
  buildTopology, centreOfObjects, centreOfSelection, convertSelection, edgeKey, moveObjectsOp, moveOp, pickAt, pickRegion, Selection, shiftedBody, shiftedVertices, verticesOf, worldDeltaToLocal, type Picked,
} from "../src/client/modeller_pick.js";
import { placeBodies, type PlacedBody } from "../src/client/modeller_scene.js";

const W = 400, H = 300, EXTENT = 8;
const top: Camera = { yaw: 0, pitch: Math.PI / 2, distance: 10, target: [0, 0, 0], ortho: true };
const UNIT = (10 * Math.tan(Math.PI / 8)) / (H / 2);

/** A box of quads, triangulated the way the server does it: eight vertices, six polygons of two triangles each, twelve polygon edges (no diagonals). */
function cube(id: string, lo: Pt3, hi: Pt3, matrix: number[] = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0]): PlacedBody {
  const corners: Pt3[] = [];
  for (const z of [lo[2], hi[2]]) for (const [x, y] of [[lo[0], lo[1]], [hi[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]]] as const) corners.push([x, y, z]);
  const quads = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]];
  const indices: number[] = [], triFaces: number[] = [];
  quads.forEach((q, f) => { indices.push(q[0]!, q[1]!, q[2]!, q[0]!, q[2]!, q[3]!); triFaces.push(f, f); });
  const edges = [0, 1, 1, 2, 2, 3, 3, 0, 4, 5, 5, 6, 6, 7, 7, 4, 0, 4, 1, 5, 2, 6, 3, 7];
  const world = Float64Array.from(corners.flat());
  return { id, object: `o_${id}`, name: id, visible: true, objectVisible: true, world, indices: Uint32Array.from(indices), triFaces: Uint32Array.from(triFaces),
    faceIds: ["bottom", "top", "front", "right", "back", "left"].map((n) => `${id}:${n}`), vertexIds: corners.map((_, i) => `${id}:v${i}`), matrix, edges: Uint32Array.from(edges), bounds: [lo, hi] };
}
const px = (wx: number, wy: number): [number, number] => [W / 2 + wx / UNIT, H / 2 - wy / UNIT];
const project = (cam: Camera, p: Pt3): [number, number] => { const [x, y, , w] = transform(cameraMatrices(cam, W, H, EXTENT).viewProjection, p); return [(x / w * 0.5 + 0.5) * W, (1 - (y / w * 0.5 + 0.5)) * H]; };

test("a face is the polygon, not a triangle: both halves of the top face give the same face", () => {
  const a = cube("a", [-1, -1, 0], [1, 1, 2]);
  const p1 = pickAt([a], top, W, H, EXTENT, ...px(0.6, 0.2), "face")!, p2 = pickAt([a], top, W, H, EXTENT, ...px(-0.6, -0.2), "face")!;
  assert.equal(p1.id, "a:top"); assert.equal(p2.id, "a:top");
  assert.equal(pickAt([a], top, W, H, EXTENT, 5, 5, "face"), null);
});

test("an edge is a polygon edge: the triangulation's diagonal cannot be picked, the outline can", () => {
  const a = cube("a", [-1, -1, 0], [1, 1, 2]);
  assert.equal(pickAt([a], top, W, H, EXTENT, ...px(0, 0), "edge"), null);                          // the diagonal of the top face runs through the centre
  const e = pickAt([a], top, W, H, EXTENT, ...px(0.2, 1.0), "edge")!;
  assert.equal(e.id, edgeKey("a:v6", "a:v7")); assert.equal(e.kind, "edge");
  assert.equal(pickAt([a], top, W, H, EXTENT, ...px(0.2, 0.5), "edge"), null);
});

test("a vertex is picked within its radius and not beyond it", () => {
  const a = cube("a", [-1, -1, 0], [1, 1, 2]);
  const [cx, cy] = px(1, 1);
  assert.equal(pickAt([a], top, W, H, EXTENT, cx - 4, cy + 4, "vertex")!.id, "a:v6");
  assert.equal(pickAt([a], top, W, H, EXTENT, cx - 30, cy + 30, "vertex"), null);
});

test("a vertex or an edge behind a nearer surface cannot be picked; with X-ray it can", () => {
  const big = cube("big", [-1, -1, 0], [1, 1, 2]), small = cube("small", [-0.5, -0.5, -3], [0.5, 0.5, -2]);
  const [x, y] = px(0.5, 0.5);
  const v = pickAt([big, small], top, W, H, EXTENT, x, y, "vertex");
  assert.equal(v, null, "the small box's corner is under the big one");
  assert.equal(pickAt([big, small], top, W, H, EXTENT, x, y, "vertex", { xray: true })!.body, "small");
  assert.equal(pickAt([big, small], top, W, H, EXTENT, ...px(0, 0.5), "edge"), null);
  assert.equal(pickAt([big, small], top, W, H, EXTENT, ...px(0, 0.5), "edge", { xray: true })!.body, "small");
});

test("in an isometric view the corner farthest from the eye is hidden and the nearest is not", () => {
  const a = cube("a", [-1, -1, 0], [1, 1, 2]);
  const cam: Camera = { yaw: HOME_VIEW.yaw, pitch: HOME_VIEW.pitch, distance: 12, target: [0, 0, 1], ortho: false };
  const eye: Pt3 = [cam.target[0] + cam.distance * Math.cos(cam.pitch) * Math.sin(cam.yaw), cam.target[1] - cam.distance * Math.cos(cam.pitch) * Math.cos(cam.yaw), cam.target[2] + cam.distance * Math.sin(cam.pitch)];
  const d = (i: number): number => Math.hypot(a.world[i * 3]! - eye[0], a.world[i * 3 + 1]! - eye[1], a.world[i * 3 + 2]! - eye[2]);
  const order = [...Array(8).keys()].sort((p, q) => d(p) - d(q)), nearest = order[0]!, farthest = order[7]!;
  const at = (i: number): [number, number] => project(cam, [a.world[i * 3]!, a.world[i * 3 + 1]!, a.world[i * 3 + 2]!]);
  assert.equal(pickAt([a], cam, W, H, EXTENT, ...at(nearest), "vertex")!.id, `a:v${nearest}`);
  const hidden = pickAt([a], cam, W, H, EXTENT, ...at(farthest), "vertex");
  assert.ok(hidden === null || hidden.id !== `a:v${farthest}`, "the far corner must not be picked");
});

test("a rectangle picks what lies wholly inside it and is seen", () => {
  const a = cube("a", [-1, -1, 0], [1, 1, 2]);
  const rect = { x0: px(-1.5, 1.5)[0], y0: px(-1.5, 1.5)[1], x1: px(1.5, -1.5)[0], y1: px(1.5, -1.5)[1] };
  const verts = pickRegion([a], top, W, H, EXTENT, rect, "vertex").get("a")!;
  assert.deepEqual([...verts].sort(), ["a:v4", "a:v5", "a:v6", "a:v7"]);                 // the four top corners; the bottom four are underneath
  const x = pickRegion([a], top, W, H, EXTENT, rect, "vertex", { xray: true }).get("a")!;
  assert.equal(x.size, 8);
  const faces = pickRegion([a], top, W, H, EXTENT, rect, "face").get("a")!;
  assert.ok(faces.has("a:top")); assert.ok(!faces.has("a:bottom"));
  const edges = pickRegion([a], top, W, H, EXTENT, rect, "edge").get("a")!;
  assert.ok(edges.has(edgeKey("a:v4", "a:v5"))); assert.ok(!edges.has(edgeKey("a:v0", "a:v1")));
  const half = { ...rect, x1: px(0, 0)[0] };
  assert.deepEqual([...pickRegion([a], top, W, H, EXTENT, half, "vertex").get("a")!].sort(), ["a:v4", "a:v7"]);   // the two seen corners at x = -1
});

test("a rectangle round an object picks the object only when all of it is inside", () => {
  const a = cube("a", [-1, -1, 0], [1, 1, 2]);
  const big = { x0: 0, y0: 0, x1: W, y1: H }, small = { x0: px(-0.5, 0.5)[0], y0: px(-0.5, 0.5)[1], x1: px(0.5, -0.5)[0], y1: px(0.5, -0.5)[1] };
  assert.deepEqual([...pickRegion([a], top, W, H, EXTENT, big, "object").get("a")!], ["o_a"]);
  assert.equal(pickRegion([a], top, W, H, EXTENT, small, "object").size, 0);
});

test("topology: a face's outline has its four edges, and an edge is shared by two faces", () => {
  const a = cube("a", [-1, -1, 0], [1, 1, 2]), t = buildTopology(a);
  assert.equal(t.faceEdges.get("a:top")!.length, 4);
  assert.equal(t.edgeFaces.get(edgeKey("a:v4", "a:v5"))!.length, 2);
  assert.equal(t.vertexFaces.get("a:v6")!.length, 3);
  assert.equal(t.vertexEdges.get("a:v6")!.length, 3);
});

test("changing the level carries the selection: faces to vertices to edges to faces", () => {
  const a = cube("a", [-1, -1, 0], [1, 1, 2]);
  const faces: Picked = new Map([["a", new Set(["a:top"])]]);
  const verts = convertSelection(faces, "face", "vertex", [a]).get("a")!;
  assert.deepEqual([...verts].sort(), ["a:v4", "a:v5", "a:v6", "a:v7"]);
  assert.equal(convertSelection(faces, "face", "edge", [a]).get("a")!.size, 4);
  assert.deepEqual([...convertSelection(new Map([["a", verts]]), "vertex", "face", [a]).get("a")!], ["a:top"]);
  assert.equal(convertSelection(new Map([["a", verts]]), "vertex", "edge", [a]).get("a")!.size, 4);
  const three = new Map([["a", new Set(["a:v4", "a:v5", "a:v6"])]]);
  assert.equal(convertSelection(three, "vertex", "face", [a]).size, 0);                    // a face needs all its corners
  const edges = convertSelection(faces, "face", "edge", [a]);
  assert.deepEqual([...convertSelection(edges, "edge", "face", [a]).get("a")!], ["a:top"]);
  assert.deepEqual([...convertSelection(faces, "face", "object", [a]).get("a")!], ["o_a"]);
  assert.equal(convertSelection(new Map([["a", new Set(["o_a"])]]), "object", "face", [a]).size, 0);
});

test("the selection: replace, add, toggle, level change, prune, and a sentence for the status bar", () => {
  const a = cube("a", [-1, -1, 0], [1, 1, 2]), s = new Selection();
  assert.equal(s.describe(), "Nothing selected (Object level)");
  s.apply({ body: "a", id: "o_a" }, "replace"); assert.equal(s.describe(), "1 object selected");
  s.setMode("face", [a]); assert.equal(s.count(), 0);
  s.apply({ body: "a", id: "a:top" }, "replace"); s.apply({ body: "a", id: "a:front" }, "add");
  assert.equal(s.describe(), "2 faces selected");
  s.apply({ body: "a", id: "a:front" }, "toggle"); assert.equal(s.describe(), "1 face selected");
  s.setMode("vertex", [a]); assert.equal(s.count(), 4); assert.equal(s.mode, "vertex");
  s.apply({ body: "a", id: "a:v4" }, "remove"); assert.equal(s.count(), 3);
  s.prune([]); assert.equal(s.count(), 0);
  s.apply(null, "replace"); assert.equal(s.count(), 0);
});

test("what an edit moves, and where it starts from", () => {
  const a = cube("a", [-1, -1, 0], [1, 1, 2]);
  assert.deepEqual(verticesOf(a, "face", new Set(["a:top"])).sort(), ["a:v4", "a:v5", "a:v6", "a:v7"]);
  assert.deepEqual(verticesOf(a, "edge", new Set([edgeKey("a:v4", "a:v5")])).sort(), ["a:v4", "a:v5"]);
  const c = centreOfSelection(a, "face", new Set(["a:top"]))!;
  assert.deepEqual(c.map((x) => +x.toFixed(9)), [0, 0, 2]);
});

test("a world displacement becomes the body's own, through the object's turn", () => {
  const rz90 = [0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0];
  assert.deepEqual(worldDeltaToLocal(rz90, [100, 0, 0]), [0, -100, 0]);
  const scaled = [2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 2, 0];
  assert.deepEqual(worldDeltaToLocal(scaled, [100, 0, 0]), [50, 0, 0]);
  assert.equal(worldDeltaToLocal([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0], [1, 1, 1]), null);
  const a = cube("a", [-1, -1, 0], [1, 1, 2], rz90);
  const op = moveOp(a, "face", new Set(["a:top"]), [0, 0, 5]) as { op: string; args: Record<string, unknown> };
  assert.equal(op.op, "move_vertices"); assert.deepEqual(op.args["delta"], [0, 0, 5]); assert.equal((op.args["vertices"] as string[]).length, 4);
  assert.ok("problem" in moveOp(a, "face", new Set(), [1, 0, 0])); assert.ok("problem" in moveOp(a, "face", new Set(["a:top"]), [0, 0, 0]));
});

// ---------------------------------------------------------------------------------------------- the real server's payload
const ROOT = fileURLToPath(new URL("../../../", import.meta.url));
const PY = `
import json, sys
from applications.SPADRA.modeller.session import Session
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller import render
ops = json.load(sys.stdin)
S = Session(Model("T", "mm")); body = None
for o in ops:
    args = json.loads(json.dumps(o["args"]).replace("$body", body or ""))
    r = S.run(o["op"], args)["result"]
    body = body or (r.get("body") if isinstance(r, dict) else None)
print(json.dumps({"scene": render.scene(S.model, S.state), "body": body}))
`;
function serverScene(ops: Array<{ op: string; args: Record<string, unknown> }>): { scene: MdScene; body: string } | null {
  const run = spawnSync(process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3"), ["-c", PY], { cwd: ROOT, input: JSON.stringify(ops), encoding: "utf8", timeout: 60000 });
  if (run.status !== 0) { if (/No module named/.test(run.stderr)) return null; assert.fail(run.stderr); }
  return JSON.parse(run.stdout.trim().split("\n").pop()!);
}

test("with the server's own payload: pick the top face of a box turned onto the Right plane, move it up 100 in the world, and it moves exactly that", (t) => {
  const create = { op: "create_primitive", args: { kind: "box", args: { width: 400, depth: 200, height: 300 }, frame: { origin: [0, 0, 0], u: [0, 1, 0], n: [1, 0, 0] } } };
  const before = serverScene([create]);
  if (!before) { t.skip("python3 or the SLAI package is not reachable from here"); return; }
  const bodies = placeBodies(before.scene), b = bodies[0]!;
  const cam: Camera = { yaw: 0, pitch: Math.PI / 2, distance: 4000, target: [0, 0, 0], ortho: true };
  const ex = 1500, unit = (4000 * Math.tan(Math.PI / 8)) / (H / 2);
  const hit = pickAt(bodies, cam, W, H, ex, W / 2 + 5, H / 2 - 5, "face")!;
  assert.equal(hit.body, b.id);
  const topFace = hit.id;
  // a face is a polygon of the server's mesh, not one of its two triangles
  assert.equal(buildTopology(b).faceEdges.get(topFace)!.length, 4);
  void unit;
  const sel = new Set([topFace]);
  const move = moveOp(b, "face", sel, [0, 0, 100]) as { op: string; args: Record<string, unknown> };
  assert.equal(move.op, "move_vertices");
  const before_hi = b.bounds![1][2];
  const after = serverScene([create, { op: "convert_to_mesh", args: { body: "$body" } }, { op: move.op, args: { ...move.args, body: "$body" } }])!;
  const moved = placeBodies(after.scene)[0]!;
  assert.ok(Math.abs(moved.bounds![1][2] - (before_hi + 100)) < 1e-6, `${moved.bounds![1][2]} vs ${before_hi + 100}`);
  assert.ok(Math.abs(moved.bounds![0][2] - b.bounds![0][2]) < 1e-6);
  for (const k of [0, 1] as const) { assert.ok(Math.abs(moved.bounds![0][k] - b.bounds![0][k]) < 1e-6); assert.ok(Math.abs(moved.bounds![1][k] - b.bounds![1][k]) < 1e-6); }
});
test("moving whole objects is one move_objects operation in world units; nothing or a zero move is refused with a sentence", () => {
  const op = moveObjectsOp(["o_a", "o_b", "o_a"], [100.0000000001, -50, 0]);
  assert.ok(!("problem" in op)); if ("problem" in op) return;
  assert.equal(op.op, "move_objects"); assert.deepEqual(op.args, { objects: ["o_a", "o_b"], delta: [100, -50, 0] });
  assert.match((moveObjectsOp([], [1, 0, 0]) as { problem: string }).problem, /Nothing is selected/);
  assert.match((moveObjectsOp(["o_a"], [0, 0, 0]) as { problem: string }).problem, /zero/);
});

test("the picture of a carried object has every vertex moved and the original is untouched; carried vertices move only the ones the level names", () => {
  const b = cube("a", [0, 0, 0], [10, 10, 10]);
  const all = shiftedBody(b, [5, 0, -1]);
  assert.equal(all.length, b.world.length);
  for (let i = 0; i < all.length; i += 3) { assert.equal(all[i], b.world[i]! + 5); assert.equal(all[i + 1], b.world[i + 1]); assert.equal(all[i + 2], b.world[i + 2]! - 1); }
  assert.equal(b.world[0], 0, "the body itself is not changed");
  const top = shiftedVertices(b, "face", new Set(["a:top"]), [0, 0, 3])!;
  b.vertexIds.forEach((_, i) => assert.equal(top[i * 3 + 2], i >= 4 ? 13 : 0, `vertex ${i}`));
  assert.equal(shiftedVertices(b, "vertex", new Set(), [1, 1, 1]), null, "nothing selected, nothing moves");
});

test("the middle of the picked objects is the middle of the box around their bodies, wherever the other bodies are", () => {
  const a = cube("a", [0, 0, 0], [10, 10, 10]), b = cube("b", [20, 0, 0], [30, 10, 20]), c = cube("c", [500, 500, 500], [600, 600, 600]);
  assert.deepEqual(centreOfObjects([a, b, c], new Set(["o_a", "o_b"])), [15, 5, 10]);
  assert.equal(centreOfObjects([a], new Set(["o_z"])), null);
  const s = new Selection(); s.apply({ body: "a", id: "o_a" }, "replace"); s.apply({ body: "b", id: "o_b" }, "add");
  assert.deepEqual([...s.objects()].sort(), ["o_a", "o_b"]);
  s.setMode("face", [a, b]); assert.equal(s.objects().size, 0, "only the Object level has objects");
});

test("crossing touches outlines, window requires the complete polygon", () => {
  const b = cube("a",[-1,-1,0],[1,1,1]);
  const right = {x0:225,y0:140,x1:245,y1:160};
  const left = {...right,x0:right.x1,x1:right.x0};
  for (const mode of ["edge","face","object"] as const) {
    assert.equal(pickRegion([b],top,W,H,EXTENT,right,mode).size,0);
    assert.ok(pickRegion([b],top,W,H,EXTENT,left,mode).get("a")?.size);
  }
});
