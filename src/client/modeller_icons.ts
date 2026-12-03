/** Modeller's icons, with one canonical mapping from what a thing is to what it looks like.
 *
 *  Every modifier the server offers has its own glyph (``md-mod-<kind>``); Boolean also has one per operation (union, subtract, intersect), and each shape that can be
 *  drawn has one (``md-shape-<id>``), as has each selection level. Ribbon menus, the modifier stack, the Create buttons, the status bar and the tooltips all ask this
 *  module, so a kind cannot be drawn one way in one place and another way elsewhere. ``auditIcons`` is the check the tests run: no kind without a glyph, no two kinds
 *  sharing one, and none falling back to the shared "info" glyph that the icon kit shows for a name it does not know.
 *
 *  All glyphs are 24x24 outlines in the kit's stroke style. */
import { hasGlyph, registerGlyph } from "../../../tools/web/src/icons.js";

const CUBE = ["M12 3l8 4.5v9L12 21l-8-4.5v-9z", "M12 12l8-4.5", "M12 12L4 7.5", "M12 12v9"];
const circle = (cx: number, cy: number, r: number): string => `M${cx - r} ${cy}a${r} ${r} 0 1 0 ${2 * r} 0 ${r} ${r} 0 1 0 ${-2 * r} 0z`;

/** The 33 modifiers of the server's registry, each with a glyph that says what it does. */
export const MODIFIER_GLYPHS: Readonly<Record<string, string[]>> = {
  extrude: ["M4 10h10v10H4z", "M4 10l4-4h10l-4 4", "M14 10l4-4v10l-4 4"],
  revolve: ["M12 3v18", "M12 6c4 0 7 2.7 7 6", "M12 6c-4 0-7 2.7-7 6", "M16.5 3.5L12 6l4.5 2.5"],
  subdivision: ["M4 4h16v16H4z", "M12 4v16", "M4 12h16"],
  smooth: ["M3 15c3-7 6-7 9 0s6 7 9 0"],
  inset: ["M4 4h16v16H4z", "M8.5 8.5h7v7h-7z"],
  offset: ["M4 15c3-6 7-8 16-8", "M4 20c4-7 8-9 16-9"],
  bend: ["M4 15h6c4 0 5-2 5-6", "M12.5 7L15 3.5 17.5 7"],
  twist: ["M7 4c10 3 0 6 10 8", "M7 12c10 3 0 6 10 8", "M5 4h4", "M15 20h4"],
  taper: ["M3 20h18l-5-15H8z", "M12 8v8"],
  stretch: ["M7 8h10v8H7z", "M2 12h3", "M19 12h3", "M4 10l-2 2 2 2", "M20 10l2 2-2 2"],
  skew: ["M8 5h13l-5 14H3z"],
  lattice: ["M4 4h16v16H4z", "M9.3 4v16", "M14.7 4v16", "M4 9.3h16", "M4 14.7h16", "M9.3 9.3h.01", "M14.7 14.7h.01"],
  solidify: ["M3 12l9-5 9 5-9 5z", "M3 12v3l9 5 9-5v-3"],
  shell: ["M4 7l8-4 8 4v10l-8 4-8-4z", "M8 9.5l4-2 4 2v5l-4 2-4-2z"],
  boolean: [circle(9, 12, 6), circle(15, 12, 6)],
  array_linear: ["M2 9h5v6H2z", "M9.5 9h5v6h-5z", "M17 9h5v6h-5z"],
  array_grid: ["M4 4h6v6H4z", "M14 4h6v6h-6z", "M4 14h6v6H4z", "M14 14h6v6h-6z"],
  array_radial: ["M10.5 2.5h3v3h-3z", "M18.5 10.5h3v3h-3z", "M10.5 18.5h3v3h-3z", "M2.5 10.5h3v3h-3z", "M6.2 6.2h.01", "M17.8 17.8h.01"],
  array_path: ["M3 19c6 0 6-14 18-14", "M4 16.5h3v3H4z", "M10.5 10h3v3h-3z", "M17 3.5h3v3h-3z"],
  array_surface: ["M3 17l5-9h13l-5 9z", "M9 13h2v2H9z", "M14 13h2v2h-2z", "M11.5 9.5h2v2h-2z", "M16.5 9.5h2v2h-2z"],
  mirror: ["M12 3v18", "M9 7L4 17h5z", "M15 7l5 10h-5z"],
  symmetry: ["M12 3v18", "M12 6c-5-3-9 0-8 5s6 6 8 7", "M12 6c5-3 9 0 8 5s-6 6-8 7"],
  reflection: ["M3 20L21 4", "M5 6h5v5H5z", "M14 13h5v5h-5z"],
  weld: ["M4 12h5", "M15 12h5", "M9 9l3 3-3 3", "M15 9l-3 3 3 3"],
  triangulate: ["M12 3l8.5 6.2-3.2 10H6.7l-3.2-10z", "M12 3L6.7 19.2", "M12 3l5.3 16.2"],
  dissolve: ["M4 6h16v12H4z", "M12 6v3", "M12 11v2", "M12 15v3"],
  bridge: ["M3 8c0-3 4-3 4 0v8c0 3-4 3-4 0z", "M17 8c0-3 4-3 4 0v8c0 3-4 3-4 0z", "M7 8h10", "M7 16h10"],
  chamfer: ["M4 4h11l5 5v11H4z"],
  bevel: ["M4 4h9l4 1.5 2.5 2.5L21 12v8H4z"],
  fillet: ["M4 4h8a8 8 0 0 1 8 8v8H4z"],
  displacement: ["M3 17c3-5 5-5 9 0s6 5 9 0", "M12 4v8", "M9 7l3-3 3 3"],
  morph: ["M3 4h8v8H3z", "M13 12a4.5 4.5 0 1 0 9 0 4.5 4.5 0 0 0-9 0z", "M7 15v3a2 2 0 0 0 2 2h4", "M12 18l2 2-2 2"],
  curve_deform: ["M3 19C9 19 9 5 21 5", "M6 14.5h4", "M13 11h4"],
};

/** Boolean has three operations; each is drawn as the region it leaves. */
export const BOOLEAN_GLYPHS: Readonly<Record<"union" | "subtract" | "intersect", string[]>> = {
  union: ["M12 6.8A6 6 0 1 0 12 17.2A6 6 0 1 0 12 6.8z"],
  subtract: ["M12 6.8A6 6 0 1 0 12 17.2A6 6 0 0 1 12 6.8z", "M12 6.8A6 6 0 0 1 12 17.2"],
  intersect: ["M12 6.8A6 6 0 0 1 12 17.2A6 6 0 0 1 12 6.8z", circle(9, 12, 6), circle(15, 12, 6)],
};

const BASE_SHAPES: Readonly<Record<string, string[]>> = {
  box: CUBE,
  plane: ["M3 15l5-9h13l-5 9z"],
  sphere: [circle(12, 12, 9), "M3 12h18", "M12 3c-4 3-4 15 0 18", "M12 3c4 3 4 15 0 18"],
  cylinder: ["M5 6c0-1.7 3-3 7-3s7 1.3 7 3-3 3-7 3-7-1.3-7-3z", "M5 6v12c0 1.7 3 3 7 3s7-1.3 7-3V6"],
  cone: ["M12 3L4.5 17", "M12 3l7.5 14", "M4.5 17c0-1.4 3.4-2.6 7.5-2.6s7.5 1.2 7.5 2.6-3.4 2.6-7.5 2.6-7.5-1.2-7.5-2.6z"],
  torus: ["M12 5c5 0 9 3 9 7s-4 7-9 7-9-3-9-7 4-7 9-7z", "M12 9.5c2.5 0 4 1 4 2.5s-1.5 2.5-4 2.5-4-1-4-2.5 1.5-2.5 4-2.5z"],
  tube: ["M5 6c0-1.7 3-3 7-3s7 1.3 7 3-3 3-7 3-7-1.3-7-3z", "M5 6v12c0 1.7 3 3 7 3s7-1.3 7-3V6", "M9 6c0-.7 1.3-1.2 3-1.2s3 .5 3 1.2-1.3 1.2-3 1.2-3-.5-3-1.2z"],
  capsule: ["M8 8a4 4 0 0 1 8 0v8a4 4 0 0 1-8 0z"],
  polyhedron: ["M12 3l8 6-3 11H7L4 9z", "M12 3L7 20", "M12 3l5 17", "M4 9h16"],
  polygon: ["M5 18l2-11 8-3 5 8-4 8z"],
};
/** The glyph of every shape the cursor can draw: ``box``, ``brep:box``, ``nurbs:sphere`` ... Exact solids carry a square mark, NURBS a dot. */
export function shapeGlyph(id: string): string[] {
  const [group, bare] = id.includes(":") ? (id.split(":") as [string, string]) : ["mesh", id];
  if (id === "brep:extrude") return [...MODIFIER_GLYPHS["extrude"]!, "M19 2.5h2.5V5H19z"];
  if (id === "brep:revolve") return [...MODIFIER_GLYPHS["revolve"]!, "M19 2.5h2.5V5H19z"];
  if (id === "nurbs:points") return ["M3 17c4-9 14-9 18 0", "M3 17h.01", "M12 9.5h.01", "M21 17h.01", "M19 2.5h.01"];
  const base = BASE_SHAPES[bare] ?? BASE_SHAPES["box"]!;
  return group === "brep" ? [...base, "M19 2.5h2.5V5H19z"] : group === "nurbs" ? [...base, "M20.2 3.2h.01", "M18 3.2h.01"] : base;
}
export const SHAPE_IDS: readonly string[] = [
  "box", "plane", "sphere", "cylinder", "cone", "torus", "tube", "capsule", "polyhedron", "polygon",
  "brep:box", "brep:cylinder", "brep:cone", "brep:sphere", "brep:torus", "brep:extrude", "brep:revolve",
  "nurbs:sphere", "nurbs:cylinder", "nurbs:cone", "nurbs:torus", "nurbs:points",
];

/** What the bottom bar's Object, Vertex, Edge and Face buttons show. */
export const SELECTION_GLYPHS: Readonly<Record<"object" | "vertex" | "edge" | "face", string[]>> = {
  object: ["M4 4h16v16H4z", "M12 4v-1", "M12 20v1", "M4 12H3", "M20 12h1", "M8.5 8.5h7v7h-7z"],
  vertex: ["M5 8h10v11H5z", "M5 8l4-4h10l-4 4", "M15 8l4-4v11l-4 4", circle(15, 8, 2)],
  edge: ["M5 8h10v11H5z", "M5 8l4-4h10l-4 4", "M15 8l4-4v11l-4 4", "M4 19.6h12", "M4 21h12"],
  face: ["M5 8h10v11H5z", "M5 8l4-4h10l-4 4", "M15 8l4-4v11l-4 4", "M7 17l6-6", "M10 17l3-3", "M7 14l3-3"],
};

export const glyphName = {
  modifier: (kind: string): string => `md-mod-${kind}`,
  boolean: (op: string): string => `md-bool-${op}`,
  shape: (id: string): string => `md-shape-${id.replace(":", "-")}`,
  selection: (level: string): string => `md-sel-${level}`,
};

let done = false;
/** Register every glyph with the icon kit (once). */
export function registerModellerIcons(): void {
  if (done) return;
  for (const [kind, paths] of Object.entries(MODIFIER_GLYPHS)) registerGlyph(glyphName.modifier(kind), paths);
  for (const [op, paths] of Object.entries(BOOLEAN_GLYPHS)) registerGlyph(glyphName.boolean(op), paths);
  for (const id of SHAPE_IDS) registerGlyph(glyphName.shape(id), shapeGlyph(id));
  for (const [level, paths] of Object.entries(SELECTION_GLYPHS)) registerGlyph(glyphName.selection(level), paths);
  done = true;
}

/** The icon of a modifier; a Boolean with a known operation gets its operation's. A kind that is not in the table returns null (so a caller shows no icon, never a wrong one). */
export function modifierIcon(kind: string, args?: Record<string, unknown>): string | null {
  if (kind === "boolean") { const op = String(args?.["operation"] ?? ""); if (op in BOOLEAN_GLYPHS) return glyphName.boolean(op); }
  return kind in MODIFIER_GLYPHS ? glyphName.modifier(kind) : null;
}

/** The accessible name of a modifier icon (the icon alone, in a toolbar: "Twist modifier"); Boolean says its operation. */
export function modifierLabel(kind: string, label: string, args?: Record<string, unknown>): string {
  if (kind === "boolean") { const op = String(args?.["operation"] ?? ""); if (op === "union" || op === "subtract" || op === "intersect") return `Boolean ${op}`; }
  return `${label} modifier`;
}
/** The tooltip: the name, then what it does in the server's own words when it gave one. */
export function modifierTooltip(label: string, doc?: string): string { return doc ? `${label}: ${doc}` : label; }

export interface IconProblem { kind: string; problem: string }
/** The audit: for the given modifier kinds, every one has a glyph, none shares paths with another, and every registered name resolves in the icon kit. */
export function auditIcons(kinds: readonly string[]): IconProblem[] {
  const out: IconProblem[] = [], seen = new Map<string, string>();
  registerModellerIcons();
  const check = (key: string, name: string, paths: readonly string[] | undefined): void => {
    if (!paths || !paths.length) { out.push({ kind: key, problem: "has no glyph" }); return; }
    if (!hasGlyph(name)) out.push({ kind: key, problem: `glyph ${name} is not registered` });
    const sig = paths.join("|");
    const other = seen.get(sig);
    if (other) out.push({ kind: key, problem: `draws the same as ${other}` }); else seen.set(sig, key);
  };
  for (const k of kinds) check(k, glyphName.modifier(k), MODIFIER_GLYPHS[k]);
  for (const op of Object.keys(BOOLEAN_GLYPHS)) check(`boolean:${op}`, glyphName.boolean(op), BOOLEAN_GLYPHS[op as keyof typeof BOOLEAN_GLYPHS]);
  for (const id of SHAPE_IDS) check(`shape:${id}`, glyphName.shape(id), shapeGlyph(id));
  for (const level of Object.keys(SELECTION_GLYPHS)) check(`selection:${level}`, glyphName.selection(level), SELECTION_GLYPHS[level as keyof typeof SELECTION_GLYPHS]);
  for (const k of Object.keys(MODIFIER_GLYPHS)) if (!kinds.includes(k)) out.push({ kind: k, problem: "has a glyph but the server has no such modifier" });
  return out;
}
