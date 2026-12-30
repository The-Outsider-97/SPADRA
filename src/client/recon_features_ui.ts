/** Construction-feature recovery: read a mesh (OBJ), a point list (XYZ) or a body of an open Modeller model and see what extruded, turned, joined and cut features it could have been
 *  made from. Everything shown comes from ``/api/reconstruct/features`` (read-only). A *candidate* is only a hypothesis: it becomes *validated* on the server after being rebuilt and compared with the input,
 *  and only *accepted* when the person presses Accept, which adds it to a Modeller model as one undoable step. This file measures and edits nothing itself. */
import { h, labelled, s } from "../../../tools/web/src/dom.js";
import { openDialog, saveBlob, toast } from "../../../tools/web/src/ui.js";
import { confirmDialog } from "../../../tools/web/src/ui.js";
import { FeatureView, type FeatureMesh, type Role } from "./feature_view.js";
import type { Store } from "./store.js";

export interface FSize { parameter: string; value: number; type: string }
export interface FFeature { feature: string; role: Role; op: string; body: string; modifier: string | null; sizes: Record<string, FSize> }
/** A model evaluates a bounded number of sizes and formulas. The features beyond it are built with plain numbers, and the person has to know which, because those do not follow the part when it is resized. */
export function fixedNote(fixed: readonly string[] | undefined): string {
  if (!fixed?.length) return "";
  const named = fixed.slice(0, 5).join(", ") + (fixed.length > 5 ? ` and ${fixed.length - 5} more` : "");
  return ` This part has more sizes than one model can link: ${named} ${fixed.length === 1 ? "keeps its" : "keep their"} own fixed size and will not follow when you resize the part.`;
}

export interface PreviewMesh extends FeatureMesh { features: FFeature[]; fixed: string[]; volume: number | null; validation?: FValidation }
export interface FChoice { index: number; text: string; equal: boolean }
export interface FNode { id: string; path: string; role: Role; op: string; dims: Record<string, number>; sketch: { shape: string }; evidence: { why?: string; round_note?: string | null };
  source_faces?: Record<string, string[]>; options: FChoice[]; alternatives: FChoice[]; chosen: number; children: FNode[] }
export interface FEdit { enabled?: boolean; sizes?: Record<string, number> }

export interface FHole { id: string; from_cylinder?: string; kind: "through" | "blind"; from: "top" | "bottom"; center: number[]; radius: number; depth: number; evidence?: { polarity_basis?: string | null; floor_observed?: { points: number } | null } }
export interface FBoss { id: string; from_cylinder?: string; kind: "boss"; from: "top" | "bottom"; center: number[]; radius: number; height: number; evidence?: { end_plane?: string; end_plane_points?: number; support?: number; rms?: number; coverage?: number } }
export interface FCandidate {
  state: "candidate" | "validated" | "accepted"; unit: string; kind: string; frame: { origin: number[]; u: number[]; v: number[]; n: number[] };
  base: { outline: number[][]; height: number; outline_method?: string; side_planes?: string[]; cap_planes?: string[] }; holes: FHole[]; bosses?: FBoss[];
  root?: FNode; ambiguous?: Array<{ id: string; path: string; alternatives: FChoice[]; chosen: number }>; edits?: Record<string, FEdit>;
}
export interface FValidation { state: string; built: boolean; passed: boolean; gates: Record<string, string>; checks?: Record<string, boolean | null>; metrics?: Record<string, number | string | null>; reason?: string }
export interface FReport {
  tolerance: number; tolerance_source: string; unit: string; state: string; scope: string; seed: number;
  input: { points: number; normals: string; normals_oriented: boolean; closed_mesh: boolean };
  planes: Array<{ id: string; support: number; rms: number; regions: Array<{ points: number }> }>;
  cylinders: Array<{ id: string; radius: number; polarity: string; support: number; rms: number; angular_coverage: number }>;
  associations: Array<{ kind: string; of: string; basis: string; alternatives: string[]; decision: string }>;
  not_merged: Array<{ of: string; reason: string; alternatives: string[] }>;
  unsupported: Array<{ what: string; reason: string; share?: number }>; unexplained_fraction: number; reader?: "plate" | "tree"; limits_hit?: string[]; surfaces?: string;
  trace?: { available: boolean; reason?: string; unexplained_faces?: string[] };
  candidate: FCandidate | null; validation?: FValidation; diagnostics: Array<{ code: string; message: string; severity: string }>;
}

/** A state is told by its words and its outline pattern, not by colour alone. */
export function stateStyle(state: string): { label: string; dash: string; colour: string } {
  switch (state) {
    case "validated": return { label: "validated (rebuilt and compared)", dash: "solid", colour: "#1e8f4e" };
    case "accepted": return { label: "accepted (added to a model)", dash: "solid", colour: "#2677c9" };
    case "candidate": return { label: "candidate (a hypothesis, not yet checked)", dash: "dashed", colour: "#b8860b" };
    default: return { label: "observed (measured on the input)", dash: "dotted", colour: "#6b7785" };
  }
}

export function bossText(boss: FBoss, unit: string): string {
  return `${boss.id}: Ø ${(boss.radius * 2).toFixed(3)} ${unit}, stands ${boss.height.toFixed(3)} ${unit} above the ${boss.from} face`;
}

export function holeText(hole: FHole, unit: string): string {
  const depth = hole.kind === "through" ? "through" : `blind ${hole.depth.toFixed(2)} ${unit} deep from the ${hole.from}`;
  return `${hole.id}: Ø ${(hole.radius * 2).toFixed(3)} ${unit}, ${depth}`;
}

export function metricLines(v: FValidation | undefined): string[] {
  if (!v) return ["Not compared with the input yet."];
  if (!v.built) return [`The candidate could not be built: ${v.reason ?? "unknown reason"}`];
  const m = v.metrics ?? {}, f = (k: string, d = 3): string => typeof m[k] === "number" ? (m[k] as number).toFixed(d) : "n/a";
  const iou = typeof m["iou"] === "number" ? (m["iou"] as number).toFixed(5) : `n/a (${String(m["iou_note"] ?? "not measured")})`;
  const lines = [`Chamfer ${f("chamfer")} · 95th percentile ${f("chamfer_p95")} · Hausdorff ${f("hausdorff")}`, `Volume IoU ${iou}`,
    `Input left unexplained ${(Number(m["input_unexplained"] ?? 0) * 100).toFixed(2)} % · rebuilt surface not seen in the input ${(Number(m["rebuilt_unsupported"] ?? 0) * 100).toFixed(2)} %`];
  for (const [k, ok] of Object.entries(v.checks ?? {})) lines.push(`${ok === null ? "—" : ok ? "✓" : "✗"} ${k}: ${v.gates[k] ?? ""}`);
  return lines;
}

/** Vertices and faces of an ASCII OBJ (faces may be polygons; ``v/vt/vn`` indices are read; negative indices count from the end). Anything else is refused with the line. */
export function parseObj(text: string): { vertices: number[][]; faces: number[][] } {
  const vertices: number[][] = [], faces: number[][] = [];
  text.split(/\r?\n/).forEach((raw, i) => {
    const line = raw.trim();
    if (line.startsWith("v ")) {
      const p = line.split(/\s+/).slice(1, 4).map(Number);
      if (p.length < 3 || p.some((x) => !Number.isFinite(x))) throw new Error(`line ${i + 1}: a vertex needs three finite numbers`);
      vertices.push(p);
    } else if (line.startsWith("f ")) {
      const f = line.split(/\s+/).slice(1).map((t) => { const k = Number((t.split("/")[0] ?? "")); return k < 0 ? vertices.length + k : k - 1; });
      if (f.length < 3 || f.some((k) => !Number.isInteger(k) || k < 0 || k >= vertices.length)) throw new Error(`line ${i + 1}: a face refers to a vertex that does not exist`);
      faces.push(f);
    }
  });
  if (!vertices.length || !faces.length) throw new Error("the OBJ holds no vertices or no faces");
  return { vertices, faces };
}

/** Rows of ``x y z`` or ``x y z nx ny nz`` (spaces, commas or tabs; ``#`` comments). Normals are used only if every row has them. */
export function parsePoints(text: string): { points: number[][]; normals?: number[][] } {
  const points: number[][] = [], normals: number[][] = [];
  text.split(/\r?\n/).forEach((raw, i) => {
    const line = raw.replace(/#.*/, "").trim();
    if (!line) return;
    const p = line.split(/[\s,;]+/).map(Number);
    if (p.length < 3 || p.some((x) => !Number.isFinite(x))) throw new Error(`line ${i + 1}: expected x y z with finite numbers`);
    points.push(p.slice(0, 3));
    if (p.length >= 6) normals.push(p.slice(3, 6));
  });
  if (points.length < 10) throw new Error("a point list needs at least 10 points");
  return normals.length === points.length ? { points, normals } : { points };
}


/** What each part of the candidate came from, in order: the input, the measured surfaces, how they were joined or kept apart, and what the rebuilt part was compared with. Every line names
 *  an id that appears in the observed list, so a reader can follow a hole back to the points it was measured on. */
export function lineage(r: FReport): string[] {
  const out: string[] = [`input: ${r.input.points} points${r.input.closed_mesh ? " from a closed mesh" : ""}, unit ${r.unit}, tolerance ${r.tolerance.toPrecision(3)} (${r.tolerance_source})`];
  const c = r.candidate;
  if (!c) return [...out, ...r.unsupported.map((u) => `not modelled: ${u.what} — ${u.reason}`)];
  if (c.root) {
    for (const n of nodesOf(c.root)) {
      const faces = [...new Set(Object.values(n.source_faces ?? {}).flat())];
      out.push(`${n.id} ← ${n.evidence.why ?? "read from the surface"}${n.evidence.round_note ? `; ${n.evidence.round_note}` : ""}${faces.length ? `; source faces ${faces.slice(0, 8).join(", ")}${faces.length > 8 ? ` and ${faces.length - 8} more` : ""}` : ""}`);
    }
    if (r.trace?.available) out.push(r.trace.unexplained_faces?.length ? `source faces no feature explains: ${r.trace.unexplained_faces.join(", ")}` : "every source face belongs to a feature");
    out.push(r.validation ? `compared with the input: ${r.validation.passed ? "passed every gate" : "did not pass every gate"} → ${r.validation.state}` : "not compared with the input yet");
    return out;
  }
  const plane = new Map(r.planes.map((p) => [p.id, p])), cyl = new Map(r.cylinders.map((q) => [q.id, q]));
  const sides = c.base.side_planes ?? [], caps = c.base.cap_planes ?? [];
  const named = (ids: string[]): string => ids.map((id) => { const p = plane.get(id); return p ? `${id} (${p.support} points, RMS ${p.rms.toPrecision(2)})` : id; }).join(", ");
  out.push(`footprint of ${c.base.outline.length} corners ← side planes ${sides.length ? named(sides) : "—"}${c.base.outline_method?.startsWith("walls") ? " (not convex: read wall by wall)" : ""}`);
  out.push(`extrusion of ${c.base.height.toFixed(3)} ${c.unit} ← cap planes ${caps.length ? named(caps) : "—"}`);
  for (const k of c.holes) {
    const q = k.from_cylinder ? cyl.get(k.from_cylinder) : undefined;
    const joined = r.associations.filter((a) => k.from_cylinder && a.of.includes(k.from_cylinder)).map((a) => a.decision);
    out.push(`${k.id} ← cylinder ${k.from_cylinder ?? "?"}${q ? ` (${q.support} points, RMS ${q.rms.toPrecision(2)}, ${(q.angular_coverage * 100).toFixed(0)} % of the circumference)` : ""}${joined.length ? `; ${joined.join("; ")}` : ""}`);
  }
  for (const b of c.bosses ?? []) {
    const q = b.from_cylinder ? cyl.get(b.from_cylinder) : undefined, ev = b.evidence ?? {};
    out.push(`${b.id} ← cylinder ${b.from_cylinder ?? "?"}${q ? ` (${q.support} points, RMS ${q.rms.toPrecision(2)}, ${(q.angular_coverage * 100).toFixed(0)} % of the circumference)` : ""}; flat end ← plane ${ev.end_plane ?? "?"}${ev.end_plane_points ? ` (${ev.end_plane_points} points)` : ""}; stands on the ${b.from} face`);
  }
  for (const m of r.not_merged) out.push(`kept apart: ${m.of} — ${m.reason}`);
  out.push(r.validation ? `compared with the input: ${r.validation.passed ? "passed every gate" : "did not pass every gate"} → ${r.validation.state}` : "not compared with the input yet");
  return out;
}

/** The features of a tree, each before the ones that depend on it. */
export function nodesOf(root: FNode): FNode[] { return [root, ...root.children.flatMap(nodesOf)]; }

const SIZE_WORD: Readonly<Record<string, string>> = { radius: "Radius", width: "Width", depth: "Length", height: "Height", angle: "Angle", offset: "Offset" };
/** What a size of a feature is called: the ``height`` of a cut is how deep it goes. */
export function sizeWord(role: Role, key: string): string { return role === "cut" && key === "height" ? "Depth" : SIZE_WORD[key] ?? key; }
const ROLE_WORD: Readonly<Record<Exclude<Role, "base">, string>> = { add: "added", cut: "cut away" };
export function featureTitle(f: Pick<FFeature, "feature" | "role" | "op">): string { return `${f.feature}: ${f.role === "base" ? "" : `${ROLE_WORD[f.role]}, `}${f.op === "revolve" ? "turned" : "extruded"}`; }

/** The edits after one change; a size typed back to what was read, and a feature switched on again, leave no trace. */
export function withEdit(edits: Record<string, FEdit>, feature: string, change: { enabled?: boolean; size?: { key: string; value: number; read: number } }): Record<string, FEdit> {
  const e: FEdit = { ...(edits[feature] ?? {}), sizes: { ...(edits[feature]?.sizes ?? {}) } };
  if (change.enabled !== undefined) { if (change.enabled) delete e.enabled; else e.enabled = false; }
  if (change.size) { if (Math.abs(change.size.value - change.size.read) <= 1e-9 * Math.abs(change.size.read)) delete e.sizes![change.size.key]; else e.sizes![change.size.key] = change.size.value; }
  if (!Object.keys(e.sizes!).length) delete e.sizes;
  const out = { ...edits }; if (Object.keys(e).length) out[feature] = e; else delete out[feature];
  return out;
}

interface Session { id: string; name: string; revision: number; unit: string }
/** Where the dialog was opened from: a body of an open Modeller model, and what to do when a part was added to or taken out of that model. */
export interface RecoverFrom { session: string; body: string; name: string; changed?: () => void }
const NEW_MODEL = "new";

export async function recoverFeaturesDialog(store: Store, from?: RecoverFrom): Promise<void> {
  let source: Record<string, unknown> | null = from ? { kind: "body", session: from.session, body: from.body } : null, report: FReport | null = null, token: string | null = null;
  let mesh: PreviewMesh | null = null, sessions: Session[] = [], lastAccepted: string | null = null, edits: Record<string, FEdit> = {}, choose: Record<string, number> = {}, picked: string | null = null, asked = 0;
  let analysed: FValidation | undefined;
  let read: Record<string, FFeature> = {};                                 // the features as they were read, before any edit: a switched-off feature stays in the list with its sizes
  const file = h("input", { type: "file", attrs: { accept: ".obj,.xyz,.txt,.csv", "aria-label": "Mesh (OBJ) or points (XYZ)" } }) as HTMLInputElement;
  const unit = h("select", { attrs: { "aria-label": "Unit of the file" } }, ...["mm", "cm", "m", "in", "ft"].map((u) => h("option", { value: u, text: u }))) as HTMLSelectElement;
  const tol = h("input", { type: "number", attrs: { min: "0", step: "any", placeholder: "0.2 % of the size", "aria-label": "Measurement tolerance (file units)" } }) as HTMLInputElement;
  const oriented = h("input", { type: "checkbox", attrs: { "aria-label": "Normals point out of the material" } }) as HTMLInputElement;
  const session = h("select", { attrs: { "aria-label": "Modeller model to add the part to" } }) as HTMLSelectElement;
  const viewMode = h("select", { attrs: { "aria-label": "View of the recovered part" } }, h("option", { value: "3d", text: "3D (rebuilt part)" }), h("option", { value: "plan", text: "Plan" })) as HTMLSelectElement;
  const status = h("p", { class: "muted", attrs: { role: "status" }, text: from ? `Reading “${from.name}”…` : "Choose a mesh or a point list, then press Analyse. Nothing is added to any model until you press Accept." });
  const view = h("div", {}), actions = h("div", { css: { display: "flex", gap: ".5rem", "flex-wrap": "wrap" } }), list = h("div", { attrs: { role: "list", "aria-label": "Features" }, css: { display: "grid", gap: ".35rem", "align-content": "start", "max-height": "24rem", overflow: "auto" } });
  const stage = s("svg", { attrs: { viewBox: "0 0 400 300", role: "img", "aria-label": "Recovered part" }, css: { width: "100%", "max-height": "380px", border: "1px solid var(--hairline)" } });
  const solid = new FeatureView({ pick: (f) => { pick(f); }, hover: (f) => { markRow(f, "hover"); } });
  const analyseBtn = h("button", { class: "btn primary", type: "button", text: "Analyse", on: { click: () => { if (token) void stop(); else void analyse(); } } }) as HTMLButtonElement;
  const say = (error: unknown, fallback: string): string => (error instanceof Error && error.message ? error.message : fallback);
  const chosen = (): Session | undefined => sessions.find((x) => x.id === session.value);
  const candidate = (): FCandidate | null => { const c = report?.candidate; return c ? { ...c, ...(Object.keys(edits).length ? { edits } : {}) } : null; };
  const roleOf = (f: string): Role => read[f]?.role ?? "base";

  const loadSessions = async (): Promise<void> => {
    try {
      const info = await store.api.get<{ open: Session[] }>("/modeller");
      sessions = info.open.map((o) => ({ id: o.id, name: o.name, revision: o.revision, unit: o.unit }));
    } catch { sessions = []; }
    const keep = session.value || from?.session;
    session.replaceChildren(...sessions.map((o) => h("option", { value: o.id, text: `${o.name} (${o.unit}, revision ${o.revision})` })), h("option", { value: NEW_MODEL, text: "A new model" }));
    if (keep && (keep === NEW_MODEL || sessions.some((o) => o.id === keep))) session.value = keep;
  };
  const forget = (): void => { report = null; mesh = null; edits = {}; choose = {}; picked = null; read = {}; analysed = undefined; };

  file.addEventListener("change", async () => {
    const f = file.files?.[0];
    if (!f) return;
    try {
      const text = await f.text();
      source = /\.obj$/i.test(f.name) ? { kind: "mesh", ...parseObj(text) } : { kind: "points", ...parsePoints(text) };
      forget(); show();
      status.textContent = `${f.name}: ${source["kind"] === "mesh" ? `${(source["faces"] as unknown[]).length} faces` : `${(source["points"] as unknown[]).length} points`} read.`;
    } catch (error) { source = null; status.textContent = `Could not read ${f.name}: ${say(error, "unreadable file")}`; }
  });

  const drawPlan = (c: FCandidate): Element[] => {
    const xs = c.base.outline.map((p) => p[0] ?? 0), ys = c.base.outline.map((p) => p[1] ?? 0);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys), pad = Math.max(x1 - x0, y1 - y0) * 0.06;
    stage.setAttribute("viewBox", `${x0 - pad} ${-(y1 + pad)} ${x1 - x0 + 2 * pad} ${y1 - y0 + 2 * pad}`);
    const st = stateStyle(c.state), stroke = Math.max(x1 - x0, y1 - y0) / 300;
    const nodes: Element[] = [s("polygon", { attrs: { points: c.base.outline.map((p) => `${p[0]},${-(p[1] ?? 0)}`).join(" "), fill: "none", stroke: st.colour, "stroke-width": stroke * 1.5, "stroke-dasharray": st.dash === "dashed" ? `${stroke * 5},${stroke * 3}` : "" } })];
    for (const k of c.holes) {
      const through = k.kind === "through", cx = k.center[0] ?? 0, cy = -(k.center[1] ?? 0);
      nodes.push(s("circle", { attrs: { cx, cy, r: k.radius, fill: through ? "none" : st.colour, "fill-opacity": 0.18, stroke: st.colour, "stroke-width": stroke * 1.3, "stroke-dasharray": through ? "" : `${stroke * 4},${stroke * 2.5}` } }));
      nodes.push(s("text", { attrs: { x: cx, y: cy, "font-size": stroke * 9, "text-anchor": "middle", fill: "#333" }, text: k.id }));
    }
    for (const b of c.bosses ?? []) {                                                                    // a boss: a solid ring, so it reads differently from a hole in black and white too
      const cx = b.center[0] ?? 0, cy = -(b.center[1] ?? 0);
      nodes.push(s("circle", { attrs: { cx, cy, r: b.radius, fill: "#2f7d4f", "fill-opacity": 0.25, stroke: "#2f7d4f", "stroke-width": stroke * 2 } }));
      nodes.push(s("text", { attrs: { x: cx, y: cy, "font-size": stroke * 9, "text-anchor": "middle", fill: "#333" }, text: b.id }));
    }
    return nodes;
  };

  const draw = (): void => {
    const c = report?.candidate, flat = !!c && !c.root;
    viewRow.style.display = flat ? "" : "none";                          // only a plate has a plan to look at
    if (!flat) viewMode.value = "3d";
    const plan = flat && viewMode.value === "plan";
    stage.style.display = plan ? "" : "none"; solid.el.style.display = plan ? "none" : "block";
    if (plan) stage.replaceChildren(...drawPlan(c)); else solid.show(mesh, roleOf);
  };

  // ---- the list of features: the same thing as the picture, in words, and where a size is typed
  const markRow = (f: string | null, how: "hover" | "pick"): void => {
    for (const row of list.querySelectorAll<HTMLElement>("[data-feature]")) {
      const on = row.dataset["feature"] === f;
      if (how === "hover") row.style.background = on ? "var(--hover, rgba(240,180,60,.18))" : "";
      else { row.style.outline = on ? "2px solid #e8590c" : ""; row.querySelector("button")?.setAttribute("aria-pressed", String(on)); if (on) row.scrollIntoView({ block: "nearest" }); }
    }
  };
  const pick = (f: string | null): void => { picked = f; solid.select(f); markRow(f, "pick"); };
  const change = (feature: string, what: Parameters<typeof withEdit>[2]): void => { edits = withEdit(edits, feature, what); picked = feature; void refresh(); };
  const nodes = (): Map<string, FNode> => new Map((report?.candidate?.root ? nodesOf(report.candidate.root) : []).map((n) => [n.id, n]));

  const row = (f: FFeature, node: FNode | undefined): HTMLElement => {
    const on = edits[f.feature]?.enabled !== false, u = report?.candidate?.unit ?? "", done = report?.candidate?.state === "accepted";
    const box = h("input", { type: "checkbox", attrs: { "aria-label": `Use ${f.feature}`, ...(f.role === "base" || done ? { disabled: "" } : {}) } }) as HTMLInputElement;
    box.checked = on; box.addEventListener("change", () => { change(f.feature, { enabled: box.checked }); });
    const sizes = Object.entries(f.sizes).map(([key, z]) => {
      const word = sizeWord(f.role, key), input = h("input", { type: "number", value: String(+(edits[f.feature]?.sizes?.[key] ?? z.value).toPrecision(9)), attrs: { step: "any", min: "0", "aria-label": `${word} of ${f.feature}`, ...(on && !done ? {} : { disabled: "" }) }, css: { width: "7rem" } }) as HTMLInputElement;
      input.addEventListener("change", () => {
        const value = Number(input.value);
        if (!(value > 0) || !Number.isFinite(value)) { toast(`${word}: write a number greater than zero.`, { kind: "error" }); input.value = String(+(edits[f.feature]?.sizes?.[key] ?? z.value).toPrecision(9)); return; }
        change(f.feature, { size: { key, value, read: z.value } });
      });
      return h("label", { class: "muted", css: { display: "inline-flex", gap: ".3rem", "align-items": "center" } }, `${word} (${z.type === "angle" ? "°" : u})`, input);
    });
    const others = node && node.options.length > 1 && !done ? h("select", { attrs: { "aria-label": `How to read ${f.feature}` }, css: { "max-width": "100%" } },
      ...node.options.map((o) => h("option", { value: String(o.index), text: `${o.text}${o.equal && node.alternatives.length ? " (fits just as well)" : ""}` }))) as HTMLSelectElement : null;
    if (others && node) { others.value = String(node.chosen); others.addEventListener("change", () => { choose = { ...Object.fromEntries(Object.entries(choose).filter(([p]) => !p.startsWith(`${node.path}.`))), [node.path]: Number(others.value) }; void analyse(true); }); }
    const el = h("div", { attrs: { role: "listitem", "data-feature": f.feature }, css: { display: "grid", gap: ".3rem", padding: ".4rem .5rem", border: "1px solid var(--hairline)", "border-radius": "6px", opacity: on ? "1" : ".6" } },
      h("div", { css: { display: "flex", gap: ".5rem", "align-items": "center" } }, box, h("button", { class: "btn", type: "button", attrs: { "aria-pressed": String(picked === f.feature) }, text: featureTitle(f), on: { click: () => { pick(picked === f.feature ? null : f.feature); } } })),
      sizes.length ? h("div", { css: { display: "flex", gap: ".6rem", "flex-wrap": "wrap" } }, ...sizes) : h("small", { class: "muted", text: "Has no size of its own: it follows the part." }), others);
    el.addEventListener("pointerenter", () => { solid.hover(f.feature); }); el.addEventListener("pointerleave", () => { solid.hover(null); });
    return el;
  };

  const show = (): void => {
    const r = report;
    if (!r) { view.replaceChildren(); actions.replaceChildren(); list.replaceChildren(); draw(); return; }
    const c = r.candidate, st = stateStyle(c?.state ?? "observed"), byId = nodes(), changed = Object.keys(edits).length > 0;
    const ul = (items: string[]): HTMLElement => h("ul", {}, items.map((t) => h("li", { text: t })));
    const observed = [...r.planes.map((p) => `${p.id}: plane, ${p.support} points in ${p.regions.length} region${p.regions.length === 1 ? "" : "s"}, RMS ${p.rms.toPrecision(2)}`),
      ...r.cylinders.map((q) => `${q.id}: cylinder Ø ${(q.radius * 2).toFixed(3)} ${r.unit}, ${q.polarity}, ${q.support} points, ${(q.angular_coverage * 100).toFixed(0)} % of the circumference, RMS ${q.rms.toPrecision(2)}`)];
    const vague = c?.ambiguous ?? [];
    list.replaceChildren(...Object.values(read).map((f) => row(f, byId.get(f.feature))));
    view.replaceChildren(
      h("p", { text: `State: ${st.label}${changed ? ", with your changes" : ""}. Tolerance ${r.tolerance.toPrecision(3)} ${r.unit} (${r.tolerance_source}); seed ${r.seed}.` }),
      ...(vague.length ? [h("div", { attrs: { role: "note" }, css: { "border-left": "4px solid #b8860b", padding: ".2rem .7rem" } }, h("strong", { text: "This shape can be read in more than one way" }),
        ul(vague.map((v) => `${v.id}: ${v.alternatives.map((a) => a.text).join(", or ")}`)), h("p", { class: "muted", text: "Pick another reading in the list of features, or accept the one shown." }))] : []),
      ...(r.unsupported.length ? [h("h3", { text: "Not modelled (and why)" }), ul(r.unsupported.map((u) => `${u.what}${u.share ? ` (${(u.share * 100).toPrecision(2)} % of the volume)` : ""}: ${u.reason}`))] : []),
      h("h3", { text: "Rebuilt and compared" }), ul(metricLines(r.validation)), h("h3", { text: "Where each part came from" }), ul(lineage(r)),
      h("details", {}, h("summary", { text: "Evidence" }),
        h("p", { class: "muted", text: `Input: ${r.input.points} points, normals ${r.input.normals}${r.input.normals_oriented ? ", oriented" : ", direction unknown"}; ${(r.unexplained_fraction * 100).toFixed(2)} % ${r.reader === "tree" ? "of the volume belongs to no feature" : "of points belong to no plane or cylinder"}.${r.surfaces ? ` Surfaces: ${r.surfaces}.` : ""}` }),
        ...(observed.length ? [h("h3", { text: "Observed" }), ul(observed)] : []),
        ...(r.associations.length || r.not_merged.length ? [h("h3", { text: "What was joined, and what was kept apart" }),
          ul([...r.associations.map((a) => `${a.of}: ${a.basis}. Other reading: ${a.alternatives.join("; ")}.`), ...r.not_merged.map((a) => `${a.of}: kept apart. ${a.reason} Other reading: ${a.alternatives.join("; ")}.`)])] : []),
        ...(c && !c.root ? [h("h3", { text: "Candidate" }), ul([`Footprint of ${c.base.outline.length} corners extruded ${c.base.height.toFixed(3)} ${c.unit}`, ...(c.bosses ?? []).map((b) => bossText(b, c.unit)), ...c.holes.map((k) => `${holeText(k, c.unit)}${k.evidence?.polarity_basis ? ` — ${k.evidence.polarity_basis}` : ""}`)])] : []),
        h("p", { class: "muted", text: r.scope })));
    const accepted = c?.state === "accepted";
    const btn = (label: string, run: () => void, extra: { primary?: boolean; disabled?: boolean } = {}): HTMLButtonElement =>
      h("button", { class: `btn${extra.primary ? " primary" : ""}`, type: "button", text: label, ...(extra.disabled ? { attrs: { disabled: "" } } : {}), on: { click: run } }) as HTMLButtonElement;
    actions.replaceChildren(
      btn(vague.length ? "Accept this reading into model" : "Accept into model", () => { void accept(); }, { primary: true, disabled: !c || accepted || !mesh }),
      btn("Reject", reject, { disabled: !c || accepted }),
      ...(changed && !accepted ? [btn("Undo my changes", () => { edits = {}; void refresh(); })] : []),
      btn("Download .sgeo", () => { void download("sgeo"); }, { disabled: !c }),
      btn("Download .sdrw", () => { void download("sdrw"); }, { disabled: !c }),
      ...(lastAccepted ? [btn("Undo accept", () => { void undo(); })] : []));
    draw(); solid.select(picked); markRow(picked, "pick");
  };

  const body_ = (): Record<string, unknown> => {
    const m = chosen();
    const body: Record<string, unknown> = { source: { ...(source ?? {}), ...(source?.["kind"] === "points" && source["normals"] ? { normals_oriented: oriented.checked } : {}) }, unit: unit.value };
    if (m) body["model_unit"] = m.unit; else if (report?.candidate) body["model_unit"] = report.candidate.unit;
    if (tol.value) body["tolerance"] = Number(tol.value);
    return body;
  };

  /** The part as it stands with the person's changes: rebuilt on the server and, unless nothing was changed, compared with the input again. A change the server cannot build is taken back. */
  const refresh = async (): Promise<void> => {
    const c = candidate(); if (!c || !report) return;
    const mine = ++asked, changed = !!c.edits, { source: input, ...rest } = body_(); status.textContent = "Rebuilding (read-only)…";
    try {
      const out = await store.api.post<PreviewMesh>("/reconstruct/features/preview", { ...rest, ...(changed ? { source: input } : {}), candidate: c, model_unit: c.unit });
      if (!changed && analysed) out.validation = analysed;                    // the untouched candidate was compared when it was read
      if (mine !== asked || !report) return;
      mesh = out; if (!Object.keys(read).length) read = Object.fromEntries(out.features.map((f) => [f.feature, f]));
      if (out.validation && report.candidate && report.candidate.state !== "accepted") { report.validation = out.validation; report.candidate.state = out.validation.state === "validated" ? "validated" : "candidate"; }
      status.textContent = `Candidate ${report.candidate?.state}${Object.keys(edits).length ? (out.validation?.passed ? ", with your changes" : ": with your changes it is no longer the same part as the input") : ""}.`;
      show();
    } catch (error) {
      if (mine !== asked) return;
      if (Object.keys(edits).length) { toast(`That change cannot be built: ${say(error, "refused")}`, { kind: "error" }); edits = {}; await refresh(); return; }
      mesh = null; status.textContent = `The candidate cannot be built: ${say(error, "refused")}`; show();
    }
  };

  const stop = async (): Promise<void> => { if (token) { status.textContent = "Stopping…"; try { await store.api.post("/reconstruct/features/cancel", { token }); } catch { /* it had finished */ } } };

  const analyse = async (again = false): Promise<void> => {
    if (token) return;
    if (!source) { toast("Choose a file first.", { kind: "info" }); return; }
    const mine = `recover-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`; token = mine;
    const kept = again ? choose : {}; forget(); choose = kept; lastAccepted = null; show();
    analyseBtn.textContent = "Stop"; status.textContent = "Analysing (read-only)…";
    try {
      const { model_unit, ...rest } = body_();
      report = await store.api.post<FReport>("/reconstruct/features/analyze", { ...rest, ...(model_unit ? { model_unit } : {}), validate: true, token: mine, ...(Object.keys(kept).length ? { choose: kept, method: "tree" } : {}) });
      if (report.candidate) {
        const state = report.candidate.state; analysed = report.validation;
        await refresh();
        if (mesh) status.textContent = `Candidate ${state}.${fixedNote(mesh.fixed)}`;
      } else { status.textContent = `No candidate.${report.unsupported[0] ? ` ${report.unsupported[0].reason}` : ""}`; show(); }
    } catch (error) { status.textContent = `Analysis failed: ${say(error, "unknown error")}`; }
    finally { token = null; analyseBtn.textContent = "Analyse"; }
  };

  const accept = async (): Promise<void> => {
    const c = candidate(); let m = chosen();
    if (!report || !c || !source) { toast("There is no candidate to accept.", { kind: "info" }); return; }
    const fails = report.validation ? !report.validation.passed : true;
    if (fails && !(await confirmDialog({ title: "Accept a part that differs?", message: Object.keys(edits).length ? "With your changes the part is no longer the same as the input. Add it anyway? It is marked as not validated."
      : "The rebuilt part does not match the input within the tolerance. Add it anyway? It is marked as not validated.", confirmLabel: "Add it anyway" }))) return;
    try {
      if (!m) { const made = await store.api.post<{ status: Session }>("/modeller/new", { template: "blank", unit: c.unit, name: "Recovered part" }); await loadSessions(); session.value = made.status.id; m = chosen(); }
      if (!m) throw new Error("the new model could not be opened");
      if (m.unit !== c.unit) { toast(`This candidate is in ${c.unit} but the model is in ${m.unit}. Analyse again with this model selected.`, { kind: "error" }); return; }
      const added = await store.api.post<{ result: { fixed?: string[] } }>("/reconstruct/features/accept", { ...body_(), session: m.id, expected_revision: m.revision, candidate: c, ...(from ? { name: `${from.name} (recovered)`.slice(0, 60) } : {}),
        ...(c.ambiguous?.length ? { acknowledge_ambiguity: true } : {}), ...(fails ? { accept_failed_validation: true } : {}) });
      lastAccepted = m.id;
      if (report.candidate) report.candidate.state = "accepted";
      report.state = "accepted";
      await loadSessions(); if (from?.session === m.id) from.changed?.();
      status.textContent = `Added to ${m.name} as one undoable step.${from?.session === m.id ? " The original is hidden, not deleted." : ""}${fixedNote(added.result.fixed)}`;
      show();
      toast("Recovered part added to the Modeller model.", { kind: "ok", action: { label: "Undo", run: () => { void undo(); } } });
    } catch (error) { toast(`Not accepted: ${say(error, "refused")}`, { kind: "error" }); await loadSessions(); }
  };

  const undo = async (): Promise<void> => {
    if (!lastAccepted) return;
    try {
      await store.api.post(`/modeller/${lastAccepted}/undo`, {});
      if (from?.session === lastAccepted) from.changed?.();
      lastAccepted = null;
      if (report?.candidate) { report.candidate.state = report.validation?.state === "validated" ? "validated" : "candidate"; report.state = report.candidate.state; }
      await loadSessions();
      status.textContent = "The part was removed from the model again.";
      show();
    } catch (error) { toast(`Could not undo: ${say(error, "refused")}`, { kind: "error" }); }
  };

  const reject = (): void => {
    forget();
    status.textContent = "Rejected. Nothing was added to any model; analyse again to start over.";
    show();
  };

  const download = async (format: "sgeo" | "sdrw"): Promise<void> => {
    const c = candidate();
    if (!c || !source) return;
    try {
      const got = await store.api.download("/reconstruct/features/export", {}, { ...body_(), candidate: c, format });
      saveBlob(got.blob, got.filename);
    } catch (error) { toast(`Could not export: ${say(error, "refused")}`, { kind: "error" }); }
  };

  viewMode.addEventListener("change", draw);
  const viewRow = labelled("View", viewMode);
  await loadSessions();

  const body = h("div", { css: { display: "grid", gap: ".7rem" } },
    h("p", { class: "muted", text: "Finds the extruded and turned features that build this shape, added and cut away, and rebuilds them as an editable part. A part of the same shape is not proof of how it was originally made." }),
    h("div", { css: { display: "grid", "grid-template-columns": "repeat(auto-fit,minmax(13rem,1fr))", gap: ".6rem" } },
      ...(from ? [h("p", {}, "Reading ", h("strong", { text: from.name }), " from this model.")] : [labelled("Mesh (OBJ) or points (XYZ)", file), labelled("Unit of the file", unit)]), labelled("Tolerance (optional)", tol), labelled("Add to Modeller model", session)),
    ...(from ? [] : [h("label", { class: "muted" }, oriented, " The normals in a point list point out of the material")]),
    h("div", { css: { display: "flex", gap: ".5rem" } }, analyseBtn),
    status,
    h("div", { css: { display: "grid", "grid-template-columns": "repeat(auto-fit,minmax(min(19rem,100%),1fr))", gap: ".8rem", "align-items": "start" } }, h("div", { css: { display: "grid", gap: ".4rem", "min-width": "0" } }, viewRow, solid.el, stage), list),
    actions, view);
  show();
  const handle = openDialog({ title: "Recover construction features", size: "wide", body, cancelLabel: "Close" });
  if (from) void analyse();
  await handle.result;
  if (token) void stop();
}
