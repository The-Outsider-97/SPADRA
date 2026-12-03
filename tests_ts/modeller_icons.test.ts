import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { hasGlyph } from "../../tools/web/src/icons.js";
import {
  auditIcons, BOOLEAN_GLYPHS, glyphName, MODIFIER_GLYPHS, modifierIcon, modifierLabel, modifierTooltip, registerModellerIcons, SELECTION_GLYPHS, SHAPE_IDS, shapeGlyph,
} from "../src/client/modeller_icons.js";
import { SHAPES } from "../src/client/modeller_create.js";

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
  const run = spawnSync("python3", ["-c", "import json\nfrom applications.SPADRA.modeller import modifiers as M\nprint(json.dumps(sorted(M.MODIFIERS)))"], { cwd: root, encoding: "utf8", timeout: 60000 });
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
