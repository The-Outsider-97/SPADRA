import { test } from "node:test";
import assert from "node:assert/strict";
import { parseHexColour, placeBodies } from "../src/client/modeller_scene.js";
import type { MdScene } from "../src/client/modeller_api.js";

test("a material colour #rrggbb becomes 0..1 red, green and blue", () => {
  assert.deepEqual(parseHexColour("#FF0000"), [1, 0, 0]);
  const c = parseHexColour("#F4B400")!;
  assert.ok(Math.abs(c[0] - 244 / 255) < 1e-12 && Math.abs(c[1] - 180 / 255) < 1e-12 && c[2] === 0);
});

test("anything that is not #rrggbb is no colour, so the viewer keeps its own palette", () => {
  for (const bad of [null, undefined, "", "red", "#fff", "#12345", "#12345g", "FF0000", "#FF00001"]) assert.equal(parseHexColour(bad as string | null | undefined), null, String(bad));
});

test("a placed body carries its object's material colour", () => {
  const ident = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0];
  const mk = (id: string, colour: string | null) => ({ id, name: id, parent: null, visible: true, locked: false, category: "plant", material: colour ? "m" : null, colour, bodies: ["b" + id], matrix: ident,
    transform: { pos: [0, 0, 0], rot: [0, 0, 0], scale: [1, 1, 1] }, group: null });
  const body = (id: string) => ({ id: "b" + id, object: id, name: id, visible: true, steps: [], exact: false, class: null, representation: null, positions: [0, 0, 0, 1, 0, 0, 0, 1, 0], indices: [0, 1, 2] });
  const scene = { revision: 1, name: "t", unit: "mm", objects: [mk("o1", "#4C7A2E"), mk("o2", null)], bodies: [body("o1"), body("o2")], view: {} } as unknown as MdScene;
  const [a, b] = placeBodies(scene);
  assert.deepEqual(a!.colour, parseHexColour("#4C7A2E"));
  assert.equal(b!.colour, null);
});

test("a body's own material colour wins over its object's, and without one the object's is used", () => {
  const ident = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0];
  const object = { id: "o1", name: "eye", parent: null, visible: true, locked: false, category: "generic", material: "white", colour: "#FFFFFF", bodies: ["b1", "b2"], matrix: ident,
    transform: { pos: [0, 0, 0], rot: [0, 0, 0], scale: [1, 1, 1] }, group: null };
  const body = (id: string, colour: string | null) => ({ id, object: "o1", name: id, visible: true, colour, steps: [], exact: false, class: null, representation: null, positions: [0, 0, 0, 1, 0, 0, 0, 1, 0], indices: [0, 1, 2] });
  const scene = { revision: 1, name: "t", unit: "mm", objects: [object], bodies: [body("b1", "#7A4DB0"), body("b2", null)], view: {} } as unknown as MdScene;
  const [iris, white] = placeBodies(scene);
  assert.deepEqual(iris!.colour, parseHexColour("#7A4DB0"));
  assert.deepEqual(white!.colour, parseHexColour("#FFFFFF"));
});
