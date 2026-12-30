// Modeller, what it shows: the grid, the world, the standard views, colours, icons and the scene.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { hasGlyph } from "../../tools/web/src/icons.js";
import { cameraMatrices, cameraUp, transform, type Camera, type Pt3 } from "../src/client/math3d.js";
import type { MdBody, MdScene } from "../src/client/modeller_api.js";
import { SHAPES } from "../src/client/modeller_create.js";
import { MAX_LINES, SELECT_TITLE, displaySpacing, formatGridSize, gridLines, gridReadout, gridSpacing, snapIncrement, unitsPerPixelAtTarget } from "../src/client/modeller_grid.js";
import { BOOLEAN_GLYPHS, MODIFIER_GLYPHS, SELECTION_GLYPHS, SHAPE_IDS, auditIcons, glyphName, modifierIcon, modifierLabel, modifierTooltip, registerModellerIcons, shapeGlyph } from "../src/client/modeller_icons.js";
import { constructionFrame } from "../src/client/modeller_plane.js";
import { renderFrame } from "../src/client/modeller_raster.js";
import { applyRowMajor, bodySummary, extentOf, formatLength, frameCamera, parseHexColour, pickFace, placeBodies, projectBody, sceneBounds, shade } from "../src/client/modeller_scene.js";
import { DEFAULT_WORLD, WORLDS, WORLD_IDS, WORLD_KEY, hexOf, loadWorld, otherWorld, saveWorld } from "../src/client/modeller_world.js";
import { HOME, standardViews, viewLabel, viewOf } from "../src/client/view_presets.js";
import { MODES, defaultVisual, updatedVisual } from "../src/client/visual_shading.js";

// ----------------------------------------------------------------------------------------------------
{ // modeller grid
const near = (a: number, b: number, tol = 1e-9): void => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
const top: Camera = { yaw: 0, pitch: Math.PI / 2, distance: 1000, target: [0, 0, 0], ortho: true };

test("the spacing is the fixed one in the model's unit, or the 3D ground's 100 mm when automatic", () => {
  const auto = gridSpacing({ fixedMm: null }, "mm"); assert.equal(auto.step, 100); assert.equal(auto.auto, true);
  assert.equal(gridSpacing({ fixedMm: null }, "m").step, 0.1);
  const fixed = gridSpacing({ fixedMm: 250 }, "cm"); assert.equal(fixed.step, 25); assert.equal(fixed.auto, false);
  assert.equal(gridSpacing({ fixedMm: 50 }, "furlong").step, 50);                      // an unknown unit is read as millimetres, never as NaN
});

test("the readout is SPADRA's own text", () => {
  assert.equal(formatGridSize(100, "mm"), "100.0 mm");
  assert.equal(formatGridSize(0.1, "m"), "0.1 m");
  assert.equal(`Grid = ${formatGridSize(12.5, "cm")}`, "Grid = 12.5 cm");
});

test("lines that can be told apart are drawn at the step itself", () => {
  assert.deepEqual(displaySpacing(100, 5), { display: 100, collapsed: false });         // 20 px apart
  assert.deepEqual(displaySpacing(100, 12.5), { display: 100, collapsed: false });      // exactly 8 px apart
});

test("lines that would crowd are drawn at the step times 1, 2, 5, 10 ... and always a whole multiple of it", () => {
  assert.deepEqual(displaySpacing(100, 50), { display: 500, collapsed: true });         // 2 px apart: x5 gives 10 px
  assert.deepEqual(displaySpacing(100, 20), { display: 200, collapsed: true });         // 5 px apart: x2 gives 10 px
  for (const upp of [3, 7, 13, 31, 77, 130, 999, 12345]) {
    const d = displaySpacing(30, upp);
    near(d.display / 30, Math.round(d.display / 30), 1e-9);
    assert.ok(d.display / upp >= 8 - 1e-9, `${d.display} at ${upp}`);
  }
});

test("bad numbers never produce NaN or a zero spacing", () => {
  for (const [s, u] of [[0, 1], [-5, 1], [NaN, 1], [100, 0], [100, NaN], [Infinity, 1]] as const) {
    const d = displaySpacing(s, u); assert.ok(Number.isFinite(d.display) && d.display > 0, `${s},${u}`);
  }
});

test("the pointer snaps to what is drawn", () => {
  assert.equal(snapIncrement(100, 5), 100);
  assert.equal(snapIncrement(100, 50), 500);
});

test("one pixel spans the same distance in the two projections at the target", () => {
  near(unitsPerPixelAtTarget({ distance: 1000 }, 600), (2 * 1000 * Math.tan(Math.PI / 8)) / 600);
});

test("the lines lie on the construction plane, count from the world origin, and mark every tenth", () => {
  const f = constructionFrame(top), lines = gridLines(f, top, 800, 600, 100);
  assert.ok(lines.length > 0 && lines.length <= 2 * (MAX_LINES + 2));
  for (const l of lines) { near(l.a[2], 0); near(l.b[2], 0); }
  const v = lines.filter((l) => l.along === "v");
  for (const l of v) near(l.a[0] / 100, Math.round(l.a[0] / 100));                    // every vertical line is at a multiple of 100 in x
  const zero = v.find((l) => Math.abs(l.a[0]) < 1e-9)!; assert.equal(zero.major, true);
  assert.equal(v.find((l) => Math.abs(l.a[0] - 100) < 1e-9)!.major, false);
});

test("a raised work plane carries the grid with it, and an axis view's plane is the one looked at", () => {
  const f = constructionFrame(top, { origin: [0, 0, 250], normal: [0, 0, 1] });
  for (const l of gridLines(f, top, 800, 600, 100)) near(l.a[2], 250);
  const front: Camera = { yaw: 0, pitch: 0, distance: 1000, target: [0, 0, 0], ortho: true };
  for (const l of gridLines(constructionFrame(front), front, 800, 600, 100)) { near(l.a[1], 0); near(l.b[1], 0); }
});

test("a far zoom-out keeps the line count bounded", () => {
  const far: Camera = { ...top, distance: 1e7 };
  assert.ok(gridLines(constructionFrame(far), far, 800, 600, 100).length <= 2 * (MAX_LINES + 2));
  assert.deepEqual(gridLines(constructionFrame(top), top, 800, 600, 0), []);
});
}

// ----------------------------------------------------------------------------------------------------
{ // modeller world
const luma = (c: readonly number[]): number => 0.2126 * c[0]! + 0.7152 * c[1]! + 0.0722 * c[2]!;

test("Modeller opens in the dark world, and the switch goes to the other one and back", () => {
  assert.equal(DEFAULT_WORLD, "dark");
  assert.equal(otherWorld("dark"), "light"); assert.equal(otherWorld("light"), "dark");
  assert.deepEqual([...WORLD_IDS].sort(), ["dark", "light"]);
});

test("the dark world is as dark as 3ds Max's (a mid-dark grey) and the light one is light; lines stay readable on each", () => {
  const dark = WORLDS.dark, light = WORLDS.light;
  assert.ok(luma(dark.background) < 0.3 && luma(dark.background) > 0.12, "dark grey, not black");
  assert.ok(luma(light.background) > 0.85);
  for (const w of [dark, light]) {
    assert.ok(Math.abs(luma(w.edge) - luma(w.background)) > 0.45, `${w.id}: edges contrast with the background`);
    assert.ok(Math.abs(luma(w.gridMajor) - luma(w.background)) > 0.08, `${w.id}: major grid lines can be seen`);
    assert.ok(Math.abs(luma(w.gridMajor) - luma(w.background)) >= Math.abs(luma(w.gridMinor) - luma(w.background)), `${w.id}: major lines are the stronger ones`);
    assert.ok(w.gridMajorAlpha >= w.gridMinorAlpha);
  }
});

test("the axes keep their usual colours in both worlds: x reddish, y greenish, z bluish", () => {
  for (const w of Object.values(WORLDS)) {
    assert.ok(w.axisX[0] > w.axisX[1] && w.axisX[0] > w.axisX[2], `${w.id} x`);
    assert.ok(w.axisY[1] > w.axisY[0] && w.axisY[1] > w.axisY[2], `${w.id} y`);
    assert.ok(w.axisZ[2] > w.axisZ[0] && w.axisZ[2] > w.axisZ[1], `${w.id} z`);
  }
});

test("the choice is remembered, and a missing, damaged or unavailable store falls back to dark", () => {
  const mem = new Map<string, string>();
  assert.equal(loadWorld((k) => mem.get(k) ?? null), "dark");
  assert.equal(saveWorld("light", (k, v) => { mem.set(k, v); }), true);
  assert.equal(mem.get(WORLD_KEY), "light");
  assert.equal(loadWorld((k) => mem.get(k) ?? null), "light");
  mem.set(WORLD_KEY, "purple"); assert.equal(loadWorld((k) => mem.get(k) ?? null), "dark");
  assert.equal(loadWorld(() => { throw new Error("no storage"); }), "dark");
  assert.equal(saveWorld("dark", () => { throw new Error("full"); }), false);
});

test("hexOf writes a palette colour for CSS", () => {
  assert.equal(hexOf([1, 0, 0.5]), "#ff0080");
  assert.equal(hexOf(WORLDS.dark.background), "#373737");
});
}

// ----------------------------------------------------------------------------------------------------
{ // modeller views
const W = 800, H = 600, EXTENT = 4000;
const near = (a: number, b: number, tol = 1e-6): void => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
const screen = (cam: Camera, p: Pt3): [number, number] => { const [x, y, , w] = transform(cameraMatrices(cam, W, H, EXTENT).viewProjection, p); return [(x / w * 0.5 + 0.5) * W, (1 - (y / w * 0.5 + 0.5)) * H]; };
const camOf = (id: string, ortho: boolean): Camera => { const v = standardViews().find((x) => x.id === id)!; return { yaw: v.yaw, pitch: v.pitch, distance: 4000, target: [0, 0, 0], ortho }; };

test("every standard view puts its own right and up axes on the screen's right and up, in orthographic and in perspective", () => {
  assert.deepEqual(standardViews().map((v) => v.id).sort(), ["back", "bottom", "front", "left", "right", "top"]);
  for (const ortho of [true, false]) for (const v of standardViews()) {
    const cam = camOf(v.id, ortho), o = screen(cam, [0, 0, 0]);
    const r = screen(cam, [v.u[0] * 100, v.u[1] * 100, v.u[2] * 100]), u = screen(cam, [v.v[0] * 100, v.v[1] * 100, v.v[2] * 100]);
    assert.ok(r[0] - o[0] > 1 && Math.abs(r[1] - o[1]) < 1e-6, `${v.id} (${ortho ? "ortho" : "persp"}): the right axis runs to the right`);
    assert.ok(o[1] - u[1] > 1 && Math.abs(u[0] - o[0]) < 1e-6, `${v.id} (${ortho ? "ortho" : "persp"}): the up axis runs up`);
    assert.equal(viewOf(cam)?.id, v.id); assert.equal(viewLabel(cam), v.name);
  }
});

test("Top and Front are the views SPADRA's 3D view has: Top shows +X right and +Y up, Front shows +X right and +Z up", () => {
  const top = camOf("top", true), o = screen(top, [0, 0, 0]);
  assert.ok(screen(top, [100, 0, 0])[0] > o[0]); assert.ok(screen(top, [0, 100, 0])[1] < o[1]);
  const front = camOf("front", true), f = screen(front, [0, 0, 0]);
  assert.ok(screen(front, [100, 0, 0])[0] > f[0]); assert.ok(screen(front, [0, 0, 100])[1] < f[1]);
});

test("switching projection at the target keeps the apparent size there", () => {
  const a = camOf("front", true), b = { ...a, ortho: false };
  const wa = screen(a, [500, 0, 0])[0] - screen(a, [0, 0, 0])[0], wb = screen(b, [500, 0, 0])[0] - screen(b, [0, 0, 0])[0];
  near(wa, wb, 1e-6);
});

test("straight over or under the model the up vector is defined (no flip at the pole) and the view is Top or Bottom", () => {
  for (const pitch of [Math.PI / 2, -Math.PI / 2]) for (const yaw of [0, 0.7, 2.1]) {
    const up = cameraUp({ yaw, pitch });
    near(Math.hypot(up[0], up[1], up[2]), 1, 1e-9); assert.ok(up.every(Number.isFinite));
  }
  assert.equal(viewLabel({ yaw: 0.3, pitch: Math.PI / 2 }), "Free", "a yawed top-down view is a free view, not Top");
  assert.equal(viewLabel(HOME), "Home");
});

test("the five display modes are SPADRA's, and each one changes what the rasterizer draws", () => {
  assert.deepEqual([...MODES], ["wireframe", "lined", "realistic", "colored", "gray"]);
  const cube = { id: "a", world: Float64Array.from([-1, -1, 0, 1, -1, 0, 1, 1, 0, -1, 1, 0, -1, -1, 2, 1, -1, 2, 1, 1, 2, -1, 1, 2]),
    indices: Uint32Array.from([0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 1, 2, 6, 1, 6, 5, 2, 3, 7, 2, 7, 6, 3, 0, 4, 3, 4, 7]),
    edges: Uint32Array.from([0, 1, 1, 2, 2, 3, 3, 0, 4, 5, 5, 6, 6, 7, 7, 4, 0, 4, 1, 5, 2, 6, 3, 7]), colour: [0.4, 0.6, 0.8] as [number, number, number] };
  const cam: Camera = { yaw: 0.6, pitch: 0.5, distance: 9, target: [0, 0, 1], ortho: false };
  const frames = new Map(MODES.map((m) => [m, renderFrame({ bodies: [cube], camera: cam, width: 120, height: 90, extent: 4, visual: updatedVisual(defaultVisual(), { mode: m }), background: [1, 1, 1], edgeColour: [0, 0, 0], selectedColour: [1, 0, 0], hoverColour: [0, 0, 1] })] as const));
  const sig = (m: (typeof MODES)[number]): string => { const f = frames.get(m)!; let h = 0; for (let i = 0; i < f.pixels.length; i += 7) h = (h * 31 + f.pixels[i]!) | 0; return String(h); };
  assert.equal(new Set(MODES.map(sig)).size, 5, "no two display modes draw the same picture");
  assert.equal(frames.get("wireframe")!.triangles, 0, "wireframe draws no faces");
  assert.ok(frames.get("wireframe")!.edges > 0); assert.ok(frames.get("lined")!.edges > 0); assert.equal(frames.get("realistic")!.edges, 0);
  assert.equal(frames.get("realistic")!.shadows, true);
});

test("the bottom bar's strings: the selection levels have tooltips and the grid readout reads like SPADRA's", () => {
  assert.deepEqual(Object.keys(SELECT_TITLE), ["object", "vertex", "edge", "face"]);
  assert.equal(gridReadout(100, "mm"), "Grid = 100.0 mm");
});
}

// ----------------------------------------------------------------------------------------------------
{ // modeller colour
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
}

// ----------------------------------------------------------------------------------------------------
{ // modeller icons
const KINDS = ["extrude", "revolve", "subdivision", "smooth", "inset", "offset", "bend", "twist", "taper", "stretch", "skew", "lattice", "solidify", "shell", "boolean",
  "array_linear", "array_grid", "array_radial", "array_path", "array_surface", "mirror", "symmetry", "reflection", "weld", "triangulate", "dissolve", "bridge",
  "chamfer", "bevel", "fillet", "displacement", "morph", "curve_deform"];

test("the audit finds nothing: every modifier has its own glyph, registered with the kit", () => {
  assert.deepEqual(auditIcons(KINDS), []);
  registerModellerIcons();
  for (const k of KINDS) assert.ok(hasGlyph(glyphName.modifier(k)), k);
});

test("the table covers exactly the server's registry (read from Python when it can be reached)", (t) => {
  const root = fileURLToPath(new URL("../../../", import.meta.url));
  const run = spawnSync(process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3"), ["-c", "import json\nfrom applications.SPADRA.modeller import modifiers as M\nprint(json.dumps(sorted(M.MODIFIERS)))"], { cwd: root, encoding: "utf8", timeout: 60000 });
  if (run.status !== 0) { t.skip("python3 or the SLAI package is not reachable from here"); return; }
  const server = JSON.parse(run.stdout.trim().split("\n").pop()!) as string[];
  assert.deepEqual([...server].sort(), [...KINDS].sort());
  assert.deepEqual(Object.keys(MODIFIER_GLYPHS).sort(), server);
});

test("no two modifiers, shapes or selection levels draw the same", () => {
  const all = [...Object.entries(MODIFIER_GLYPHS).map(([k, p]) => [k, p] as const), ...Object.entries(BOOLEAN_GLYPHS).map(([k, p]) => [`b:${k}`, p] as const),
    ...SHAPE_IDS.map((id) => [`s:${id}`, shapeGlyph(id)] as const), ...Object.entries(SELECTION_GLYPHS).map(([k, p]) => [`sel:${k}`, p] as const)];
  assert.equal(new Set(all.map(([, p]) => p.join("|"))).size, all.length);
  for (const [k, p] of all) { assert.ok(p.length > 0, k); assert.ok(p.every((d) => /^M[\d. -]/.test(d)), k); }
});

test("Boolean's icon follows its operation, an unknown kind gets no icon at all", () => {
  assert.equal(modifierIcon("boolean", { operation: "union" }), glyphName.boolean("union"));
  assert.equal(modifierIcon("boolean", { operation: "subtract" }), glyphName.boolean("subtract"));
  assert.equal(modifierIcon("boolean", { operation: "intersect" }), glyphName.boolean("intersect"));
  assert.equal(modifierIcon("boolean"), glyphName.modifier("boolean"));
  assert.equal(modifierIcon("twist"), glyphName.modifier("twist"));
  assert.equal(modifierIcon("nonsense"), null);
});

test("every shape the cursor can draw has an icon, and the icon table lists exactly those shapes", () => {
  assert.deepEqual([...SHAPE_IDS].sort(), SHAPES.map((s) => s.id).sort());
});

test("names and tooltips are readable: a label for assistive technology, the server's own words in the tooltip", () => {
  assert.equal(modifierLabel("twist", "Twist"), "Twist modifier");
  assert.equal(modifierLabel("boolean", "Boolean", { operation: "subtract" }), "Boolean subtract");
  assert.equal(modifierTooltip("Twist", "Rotate the part about an axis."), "Twist: Rotate the part about an axis.");
  assert.equal(modifierTooltip("Twist"), "Twist");
});
}

// ----------------------------------------------------------------------------------------------------
{ // modeller scene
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
}
