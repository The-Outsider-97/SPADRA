/** Construction-feature recovery: read a mesh (OBJ) or a point list (XYZ) and see what extruded, drilled part it could have been made from. Everything shown comes from
 *  ``/api/reconstruct/features/analyze`` (read-only). A *candidate* is only a hypothesis: it becomes *validated* on the server after being rebuilt and compared with the input,
 *  and only *accepted* when the person presses Accept, which adds it to a Modeller model as one undoable step. This file measures and edits nothing itself. */
import { h, labelled, s } from "../../../tools/web/src/dom.js";
import { openDialog, toast } from "../../../tools/web/src/ui.js";
import type { Store } from "./store.js";

export interface FHole { id: string; kind: "through" | "blind"; from: "top" | "bottom"; center: number[]; radius: number; depth: number; evidence?: { polarity_basis?: string | null; floor_observed?: { points: number } | null } }
export interface FCandidate {
  state: "candidate" | "validated" | "accepted"; unit: string; kind: string; frame: { origin: number[]; u: number[]; v: number[]; n: number[] };
  base: { outline: number[][]; height: number }; holes: FHole[];
}
export interface FValidation { state: string; built: boolean; passed: boolean; gates: Record<string, string>; checks?: Record<string, boolean | null>; metrics?: Record<string, number | string | null>; reason?: string }
export interface FReport {
  tolerance: number; tolerance_source: string; unit: string; state: string; scope: string; seed: number;
  input: { points: number; normals: string; normals_oriented: boolean; closed_mesh: boolean };
  planes: Array<{ id: string; support: number; rms: number; regions: Array<{ points: number }> }>;
  cylinders: Array<{ id: string; radius: number; polarity: string; support: number; rms: number; angular_coverage: number }>;
  associations: Array<{ kind: string; of: string; basis: string; alternatives: string[]; decision: string }>;
  not_merged: Array<{ of: string; reason: string; alternatives: string[] }>;
  unsupported: Array<{ what: string; reason: string }>; unexplained_fraction: number;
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

export async function recoverFeaturesDialog(store: Store): Promise<void> {
  let source: Record<string, unknown> | null = null, report: FReport | null = null, busy = false;
  const file = h("input", { type: "file", attrs: { accept: ".obj,.xyz,.txt,.csv", "aria-label": "Mesh (OBJ) or points (XYZ)" } }) as HTMLInputElement;
  const unit = h("select", { attrs: { "aria-label": "Unit of the file" } }, ...["mm", "cm", "m", "in", "ft"].map((u) => h("option", { value: u, text: u }))) as HTMLSelectElement;
  const tol = h("input", { type: "number", attrs: { min: "0", step: "any", placeholder: "0.2 % of the size", "aria-label": "Measurement tolerance (file units)" } }) as HTMLInputElement;
  const oriented = h("input", { type: "checkbox", attrs: { "aria-label": "Normals point out of the material" } }) as HTMLInputElement;
  const session = h("select", { attrs: { "aria-label": "Modeller model to add the part to" } }) as HTMLSelectElement;
  const status = h("p", { class: "muted", attrs: { role: "status" }, text: "Choose a mesh or a point list, then press Analyse. Nothing is added to any model until you press Accept." });
  const view = h("div", {}), stage = s("svg", { attrs: { viewBox: "0 0 400 300", role: "img", "aria-label": "Plan view of the recovered part" }, css: { width: "100%", maxHeight: "320px", border: "1px solid var(--hairline)" } });

  file.addEventListener("change", async () => {
    const f = file.files?.[0];
    if (!f) return;
    try {
      const text = await f.text();
      source = /\.obj$/i.test(f.name) ? { kind: "mesh", ...parseObj(text) } : { kind: "points", ...parsePoints(text) };
      status.textContent = `${f.name}: ${source["kind"] === "mesh" ? `${(source["faces"] as unknown[]).length} faces` : `${(source["points"] as unknown[]).length} points`} read.`;
    } catch (error) { source = null; status.textContent = `Could not read ${f.name}: ${error instanceof Error ? error.message : String(error)}`; }
  });

  const draw = (): void => {
    const c = report?.candidate;
    if (!c) { stage.replaceChildren(); return; }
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
    stage.replaceChildren(...nodes);
  };

  const show = (): void => {
    const r = report;
    if (!r) { view.replaceChildren(); return; }
    const c = r.candidate, st = stateStyle(c?.state ?? "observed");
    const list = (items: string[]): HTMLElement => h("ul", {}, items.map((t) => h("li", { text: t })));
    view.replaceChildren(
      h("p", { text: `State: ${st.label}. Tolerance ${r.tolerance.toPrecision(3)} ${r.unit} (${r.tolerance_source}); seed ${r.seed}.` }),
      h("p", { class: "muted", text: `Input: ${r.input.points} points, normals ${r.input.normals}${r.input.normals_oriented ? ", oriented" : ", direction unknown"}; ${(r.unexplained_fraction * 100).toFixed(2)} % of points belong to no plane or cylinder.` }),
      h("h3", { text: "Observed" }),
      list([...r.planes.map((p) => `${p.id}: plane, ${p.support} points in ${p.regions.length} region${p.regions.length === 1 ? "" : "s"}, RMS ${p.rms.toPrecision(2)}`),
        ...r.cylinders.map((q) => `${q.id}: cylinder Ø ${(q.radius * 2).toFixed(3)} ${r.unit}, ${q.polarity}, ${q.support} points, ${(q.angular_coverage * 100).toFixed(0)} % of the circumference, RMS ${q.rms.toPrecision(2)}`)]),
      ...(r.associations.length || r.not_merged.length ? [h("h3", { text: "What was joined, and what was kept apart" }),
        list([...r.associations.map((a) => `${a.of}: ${a.basis}. Other reading: ${a.alternatives.join("; ")}.`), ...r.not_merged.map((a) => `${a.of}: kept apart. ${a.reason} Other reading: ${a.alternatives.join("; ")}.`)])] : []),
      h("h3", { text: "Candidate" }),
      c ? list([`Footprint of ${c.base.outline.length} corners extruded ${c.base.height.toFixed(3)} ${c.unit}`, ...c.holes.map((k) => `${holeText(k, c.unit)}${k.evidence?.polarity_basis ? ` — ${k.evidence.polarity_basis}` : ""}`)]) : h("p", { text: "No editable candidate: the observed regions do not fit the supported part type." }),
      ...(r.unsupported.length ? [h("h3", { text: "Not modelled (and why)" }), list(r.unsupported.map((u) => `${u.what}: ${u.reason}`))] : []),
      h("h3", { text: "Rebuilt and compared" }), list(metricLines(r.validation)),
      h("details", {}, h("summary", { text: "Scope" }), h("p", { text: r.scope })));
    draw();
  };

  const analyse = async (): Promise<void> => {
    if (busy) return;
    if (!source) { toast("Choose a file first.", { kind: "info" }); return; }
    busy = true; status.textContent = "Analysing (read-only)…";
    try {
      const body: Record<string, unknown> = { source: { ...source, ...(source["kind"] === "points" && source["normals"] ? { normals_oriented: oriented.checked } : {}) }, unit: unit.value, validate: true };
      if (tol.value) body["tolerance"] = Number(tol.value);
      report = await store.api.post<FReport>("/reconstruct/features/analyze", body);
      status.textContent = report.candidate ? `Candidate ${report.candidate.state}.` : "No candidate.";
      show();
    } catch (error) { status.textContent = `Analysis failed: ${error instanceof Error ? error.message : String(error)}`; }
    finally { busy = false; }
  };

  try {
    const info = await store.api.get<{ open: Array<{ id: string; name: string; revision: number; unit: string }> }>("/modeller");
    session.replaceChildren(...info.open.map((o) => h("option", { value: `${o.id}:${o.revision}`, text: `${o.name} (${o.unit}, revision ${o.revision})` })));
  } catch { /* no Modeller models listed: Accept explains */ }

  const accept = async (): Promise<boolean | undefined> => {
    const c = report?.candidate;
    if (!report || !c || !source) { toast("There is no candidate to accept.", { kind: "info" }); return undefined; }
    const [sid, rev] = (session.value || ":").split(":");
    if (!sid) { toast("Open or create a Modeller model first; the part is added there.", { kind: "info" }); return undefined; }
    try {
      await store.api.post("/reconstruct/features/accept", { session: sid, expected_revision: Number(rev), candidate: c, source, unit: unit.value, ...(tol.value ? { tolerance: Number(tol.value) } : {}) });
      toast("Recovered part added to the Modeller model (one undo step there).", { kind: "ok" });
      return true;
    } catch (error) { toast(`Not accepted: ${error instanceof Error ? error.message : String(error)}`, { kind: "error" }); return undefined; }
  };

  const body = h("div", { css: { display: "grid", gap: ".7rem" } },
    h("p", { class: "muted", text: "Finds planes and cylinders, joins separate pieces only on geometric evidence, and proposes an editable extrusion with holes. A part of the same shape is not proof of how it was originally made." }),
    h("div", { css: { display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(13rem,1fr))", gap: ".6rem" } },
      labelled("Mesh (OBJ) or points (XYZ)", file), labelled("Unit of the file", unit), labelled("Tolerance (optional)", tol), labelled("Add to Modeller model", session)),
    h("label", { class: "muted" }, oriented, " The normals in a point list point out of the material"),
    h("div", { css: { display: "flex", gap: ".5rem" } }, h("button", { class: "btn primary", type: "button", text: "Analyse", on: { click: () => { void analyse(); } } })),
    status, stage, view);
  const handle = openDialog({ title: "Recover construction features", size: "wide", body, actions: [{ label: "Accept", kind: "primary", run: accept }] });
  await handle.result;
}
