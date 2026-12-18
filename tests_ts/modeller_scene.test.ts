import assert from "node:assert/strict";
import { test } from "node:test";
import { cameraMatrices } from "../src/client/math3d.js";
import type { MdBody, MdScene } from "../src/client/modeller_api.js";
import { applyRowMajor, bodySummary, extentOf, formatLength, frameCamera, pickFace, placeBodies, projectBody, sceneBounds, shade } from "../src/client/modeller_scene.js";

/** A unit cube, 2 triangles per face, as the server sends a body: positions, triangle indices, the face each triangle belongs to. */
function cube(id = "b1", object = "o1"): MdBody {
  const p = [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]];
  const quads: Array<[number, number, number, number]> = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]];
  const indices: number[] = [], tri_faces: number[] = [];
  quads.forEach((q, f) => { indices.push(q[0], q[1], q[2], q[0], q[2], q[3]); tri_faces.push(f, f); });
  return { id, object, name: "Cube", visible: true, steps: [], exact: true, class: "closed_solid", representation: "exact", positions: p.flat(), indices, tri_faces, face_ids: ["bottom", "top", "front", "right", "back", "left"], vertex_ids: p.map((_, i) => `v${i}`), edges: [0, 1, 1, 2], bounds: [[0, 0, 0], [1, 1, 1]] };
}
const identity = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
const sceneOf = (bodies: MdBody[], matrix = identity): MdScene => ({ revision: 0, name: "t", unit: "mm", bodies, view: { grid: 100, snap: true, layout: "single" },
  objects: [{ id: "o1", name: "O", parent: null, visible: true, locked: false, category: "generic", material: null, bodies: bodies.map((b) => b.id), matrix, transform: { pos: [0, 0, 0], rot: [0, 0, 0], scale: [1, 1, 1] }, group: null }] });

test("a row-major matrix moves a point the way the server's matrices do (translation in the last column)", () => {
  assert.deepEqual(applyRowMajor([1, 0, 0, 5, 0, 1, 0, -2, 0, 0, 1, 7, 0, 0, 0, 1], [1, 1, 1]), [6, -1, 8]);
  assert.deepEqual(applyRowMajor([0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1], [1, 0, 0]), [0, 1, 0]);    // 90 degrees about z
});

test("bodies are placed in the world with bounds worked out from the placed vertices", () => {
  const t = [1, 0, 0, 10, 0, 1, 0, 20, 0, 0, 1, 30, 0, 0, 0, 1];
  const [b] = placeBodies(sceneOf([cube()], t));
  assert.deepEqual(b!.bounds, [[10, 20, 30], [11, 21, 31]]);
  assert.deepEqual(sceneBounds([b!]), [[10, 20, 30], [11, 21, 31]]);
  assert.equal(b!.indices.length, 36);
});

test("hidden bodies and bodies of hidden objects do not count toward the bounds", () => {
  const s = sceneOf([cube("b1"), cube("b2")]); s.bodies[1]!.visible = false;
  assert.deepEqual(sceneBounds(placeBodies(s)), [[0, 0, 0], [1, 1, 1]]);
  s.objects[0]!.visible = false;
  assert.equal(sceneBounds(placeBodies(s)), null);
});

test("the framing camera sees the whole box, and an empty scene still gets a usable camera", () => {
  const cam = frameCamera([[0, 0, 0], [100, 100, 100]]);
  assert.deepEqual(cam.target, [50, 50, 50]);
  const [b] = placeBodies(sceneOf([{ ...cube(), positions: cube().positions!.map((v) => v * 100) }]));
  const { viewProjection } = cameraMatrices(cam, 800, 600, extentOf(sceneBounds([b!])));
  for (const p of projectBody(b!, viewProjection, 800, 600)) { assert.ok(p.ok); assert.ok(p.x > 0 && p.x < 800 && p.y > 0 && p.y < 600, `inside the view: ${p.x}, ${p.y}`); }
  assert.ok(Number.isFinite(frameCamera(null).distance) && frameCamera(null).distance > 0);
});

test("clicking the middle of the view picks the nearest face and reports its id", () => {
  const bodies = placeBodies(sceneOf([cube()]));
  const cam = frameCamera(sceneBounds(bodies)); cam.yaw = 0; cam.pitch = 0;           // looking along +y from -y: the front face (y = 0) is nearest
  const hit = pickFace(bodies, cam, 800, 600, 400, 300, extentOf(sceneBounds(bodies)));
  assert.ok(hit); assert.equal(hit!.body, "b1"); assert.equal(hit!.face, "front");
  assert.ok(Math.abs(hit!.point[1]) < 1e-6, "the hit is on the y = 0 plane");
  assert.equal(pickFace(bodies, cam, 800, 600, 5, 5, 2), null, "a corner of the screen is empty");
});

test("hidden bodies cannot be picked", () => {
  const s = sceneOf([cube()]); s.bodies[0]!.visible = false;
  const bodies = placeBodies(s); const cam = frameCamera([[0, 0, 0], [1, 1, 1]]); cam.yaw = 0; cam.pitch = 0;
  assert.equal(pickFace(bodies, cam, 800, 600, 400, 300, 2), null);
});

test("shading is brighter facing the light, never black, and the same from both sides", () => {
  const lit = shade([0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]), edgeOn = shade([0, 0, 0], [1, 0, 0], [0, 0, 1], [0, 0, 1]);
  assert.ok(Math.abs(lit - 1) < 1e-9); assert.ok(Math.abs(edgeOn - 0.25) < 1e-9);
  assert.equal(shade([0, 0, 0], [0, 1, 0], [1, 0, 0]), shade([0, 0, 0], [1, 0, 0], [0, 1, 0]));
  assert.equal(shade([0, 0, 0], [1, 1, 1], [2, 2, 2]), 0.25, "a degenerate triangle is not NaN");
});

test("lengths are written in the unit of the model, metres for large millimetre values", () => {
  assert.equal(formatLength(-4.43217e-15, "mm"), "0 mm"); assert.equal(formatLength(0.001, "mm"), "0.001 mm");
  assert.equal(formatLength(1500, "mm"), "1500 mm"); assert.equal(formatLength(12500, "mm"), "12.5 m"); assert.equal(formatLength(3, "m"), "3 m"); assert.equal(formatLength(NaN, "mm"), "—");
});

test("the body summary says what the checks found, including that a shape is approximated", () => {
  const b = { ...cube(), exact: false, report: { class: "closed_solid", ok: true, volume: 1, area: 6, open_edges: 0, non_manifold_edges: 0, components: 1, self_intersections: 0, volume_deviation: null, area_deviation: null, representation: "x", tolerance: 1e-6 } };
  assert.match(bodySummary(b), /closed solid, volume 1, approximated/);
  assert.match(bodySummary({ ...b, report: { ...b.report, class: "open_surface" } }), /open surface/);
  assert.equal(bodySummary(cube()), "Cube");
});
