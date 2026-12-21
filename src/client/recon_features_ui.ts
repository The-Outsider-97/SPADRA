/** Construction-feature recovery: read a mesh (OBJ) or a point list (XYZ) and see what extruded, drilled part it could have been made from. Everything shown comes from
 *  ``/api/reconstruct/features/analyze`` (read-only). A *candidate* is only a hypothesis: it becomes *validated* on the server after being rebuilt and compared with the input,
 *  and only *accepted* when the person presses Accept, which adds it to a Modeller model as one undoable step. This file measures and edits nothing itself. */
import { h, labelled, s } from "../../../tools/web/src/dom.js";
import { openDialog, saveBlob, toast } from "../../../tools/web/src/ui.js";
import type { Store } from "./store.js";

export interface PreviewMesh { vertices: number[][]; triangles: number[][] }
export interface Face { points: string; fill: string; depth: number }

export interface FHole { id: string; from_cylinder?: string; kind: "through" | "blind"; from: "top" | "bottom"; center: number[]; radius: number; depth: number; evidence?: { polarity_basis?: string | null; floor_observed?: { points: number } | null } }
export interface FBoss { id: string; from_cylinder?: string; kind: "boss"; from: "top" | "bottom"; center: number[]; radius: number; height: number; evidence?: { end_plane?: string; end_plane_points?: number; support?: number; rms?: number; coverage?: number } }
export interface FCandidate {
  state: "candidate" | "validated" | "accepted"; unit: string; kind: string; frame: { origin: number[]; u: number[]; v: number[]; n: number[] };
  base: { outline: number[][]; height: number; outline_method?: string; side_planes?: string[]; cap_planes?: string[] }; holes: FHole[]; bosses?: FBoss[];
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

/** An oblique view of a triangle mesh as flat-shaded polygons, far to near (painter's algorithm), back faces dropped. ``azimuth`` turns the part about its vertical axis and ``elevation``
 *  tilts it towards the viewer, both in degrees. Pure: the same mesh and angles give the same polygons. */
export function shadeFaces(mesh: PreviewMesh, azimuth = -35, elevation = 30, width = 400, height = 300): Face[] {
  if (!mesh.vertices.length) return [];
  const az = (azimuth * Math.PI) / 180, el = (elevation * Math.PI) / 180, ca = Math.cos(az), sa = Math.sin(az), ce = Math.cos(el), se = Math.sin(el);
  const rot = (v: number[]): [number, number, number] => {
    const x = (v[0] ?? 0) * ca - (v[1] ?? 0) * sa, y = (v[0] ?? 0) * sa + (v[1] ?? 0) * ca, z = v[2] ?? 0;
    return [x, y * se + z * ce, -y * ce + z * se];                      // screen x, screen up, depth towards the viewer (a proper rotation: determinant 1)
  };
  const p = mesh.vertices.map(rot);
  const xs = p.map((q) => q[0]), ys = p.map((q) => q[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys), span = Math.max(x1 - x0, y1 - y0) || 1, k = Math.min(width, height) * 0.86 / span;
  const sx = (q: number[]): number => width / 2 + ((q[0] ?? 0) - (x0 + x1) / 2) * k, sy = (q: number[]): number => height / 2 - ((q[1] ?? 0) - (y0 + y1) / 2) * k;
  const light = [-0.4, 0.5, 0.75], ln = Math.hypot(light[0] ?? 0, light[1] ?? 0, light[2] ?? 0);
  const faces: Face[] = [];
  for (const t of mesh.triangles) {
    const a = p[t[0] ?? 0], b = p[t[1] ?? 0], c = p[t[2] ?? 0];
    if (!a || !b || !c) continue;
    const ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2], vx = c[0] - a[0], vy = c[1] - a[1], vz = c[2] - a[2];
    const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx, nl = Math.hypot(nx, ny, nz);
    if (nl === 0 || nz <= nl * 1e-9) continue;                                // degenerate, or facing away from the viewer
    const shade = Math.max(0, (nx * (light[0] ?? 0) + ny * (light[1] ?? 0) + nz * (light[2] ?? 0)) / (nl * ln));
    const g = Math.round(95 + 135 * shade);
    faces.push({ points: [a, b, c].map((q) => `${sx(q).toFixed(2)},${sy(q).toFixed(2)}`).join(" "), fill: `rgb(${g},${Math.round(g * 0.97)},${Math.min(255, Math.round(g * 0.9 + 22))})`, depth: (a[2] + b[2] + c[2]) / 3 });
  }
  return faces.sort((u, w) => u.depth - w.depth);
}

interface Session { id: string; name: string; revision: number; unit: string }

export async function recoverFeaturesDialog(store: Store): Promise<void> {
  let source: Record<string, unknown> | null = null, report: FReport | null = null, busy = false, mesh: PreviewMesh | null = null, sessions: Session[] = [], lastAccepted: string | null = null;
  const file = h("input", { type: "file", attrs: { accept: ".obj,.xyz,.txt,.csv", "aria-label": "Mesh (OBJ) or points (XYZ)" } }) as HTMLInputElement;
  const unit = h("select", { attrs: { "aria-label": "Unit of the file" } }, ...["mm", "cm", "m", "in", "ft"].map((u) => h("option", { value: u, text: u }))) as HTMLSelectElement;
  const tol = h("input", { type: "number", attrs: { min: "0", step: "any", placeholder: "0.2 % of the size", "aria-label": "Measurement tolerance (file units)" } }) as HTMLInputElement;
  const oriented = h("input", { type: "checkbox", attrs: { "aria-label": "Normals point out of the material" } }) as HTMLInputElement;
  const session = h("select", { attrs: { "aria-label": "Modeller model to add the part to" } }) as HTMLSelectElement;
  const viewMode = h("select", { attrs: { "aria-label": "View of the recovered part" } }, h("option", { value: "plan", text: "Plan" }), h("option", { value: "3d", text: "3D (rebuilt part)" })) as HTMLSelectElement;
  const turn = h("input", { type: "range", value: "-35", attrs: { min: "-180", max: "180", step: "5", "aria-label": "Turn the 3D view" } }) as HTMLInputElement;
  const status = h("p", { class: "muted", attrs: { role: "status" }, text: "Choose a mesh or a point list, then press Analyse. Nothing is added to any model until you press Accept." });
  const view = h("div", {}), actions = h("div", { css: { display: "flex", gap: ".5rem", flexWrap: "wrap" } });
  const stage = s("svg", { attrs: { viewBox: "0 0 400 300", role: "img", "aria-label": "Recovered part" }, css: { width: "100%", maxHeight: "320px", border: "1px solid var(--hairline)" } });
  const say = (error: unknown, fallback: string): string => (error instanceof Error && error.message ? error.message : fallback);
  const chosen = (): Session | undefined => sessions.find((x) => x.id === session.value);

  const loadSessions = async (): Promise<void> => {
    try {
      const info = await store.api.get<{ open: Session[] }>("/modeller");
      sessions = info.open.map((o) => ({ id: o.id, name: o.name, revision: o.revision, unit: o.unit }));
      const keep = session.value;
      session.replaceChildren(...sessions.map((o) => h("option", { value: o.id, text: `${o.name} (${o.unit}, revision ${o.revision})` })));
      if (keep && sessions.some((o) => o.id === keep)) session.value = keep;
    } catch { sessions = []; }
  };

  file.addEventListener("change", async () => {
    const f = file.files?.[0];
    if (!f) return;
    try {
      const text = await f.text();
      source = /\.obj$/i.test(f.name) ? { kind: "mesh", ...parseObj(text) } : { kind: "points", ...parsePoints(text) };
      report = null; mesh = null; show();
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
    const c = report?.candidate;
    if (!c) { stage.replaceChildren(); return; }
    if (viewMode.value === "3d" && mesh) {
      stage.setAttribute("viewBox", "0 0 400 300");
      stage.replaceChildren(...shadeFaces(mesh, Number(turn.value) || 0).map((f) => s("polygon", { attrs: { points: f.points, fill: f.fill, stroke: f.fill, "stroke-width": 0.4, "stroke-linejoin": "round" } })));
    } else stage.replaceChildren(...drawPlan(c));
  };

  const show = (): void => {
    const r = report;
    if (!r) { view.replaceChildren(); actions.replaceChildren(); draw(); return; }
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
      c ? list([`Footprint of ${c.base.outline.length} corners extruded ${c.base.height.toFixed(3)} ${c.unit}`, ...(c.bosses ?? []).map((b) => bossText(b, c.unit)), ...c.holes.map((k) => `${holeText(k, c.unit)}${k.evidence?.polarity_basis ? ` — ${k.evidence.polarity_basis}` : ""}`)]) : h("p", { text: "No editable candidate: the observed regions do not fit the supported part type." }),
      ...(r.unsupported.length ? [h("h3", { text: "Not modelled (and why)" }), list(r.unsupported.map((u) => `${u.what}: ${u.reason}`))] : []),
      h("h3", { text: "Rebuilt and compared" }), list(metricLines(r.validation)),
      h("h3", { text: "Where each part came from" }), list(lineage(r)),
      h("details", {}, h("summary", { text: "Scope" }), h("p", { text: r.scope })));
    const accepted = c?.state === "accepted";
    const btn = (label: string, run: () => void, extra: { primary?: boolean; disabled?: boolean } = {}): HTMLButtonElement =>
      h("button", { class: `btn${extra.primary ? " primary" : ""}`, type: "button", text: label, ...(extra.disabled ? { attrs: { disabled: "" } } : {}), on: { click: run } }) as HTMLButtonElement;
    actions.replaceChildren(
      btn("Accept into model", () => { void accept(); }, { primary: true, disabled: !c || accepted }),
      btn("Reject", reject, { disabled: !c }),
      btn("Download .sgeo", () => { void download("sgeo"); }, { disabled: !c }),
      btn("Download .sdrw", () => { void download("sdrw"); }, { disabled: !c }),
      ...(lastAccepted ? [btn("Undo accept", () => { void undo(); })] : []));
    draw();
  };

  const body_ = (): Record<string, unknown> => {
    const m = chosen();
    const body: Record<string, unknown> = { source: { ...(source ?? {}), ...(source?.["kind"] === "points" && source["normals"] ? { normals_oriented: oriented.checked } : {}) }, unit: unit.value };
    if (m) body["model_unit"] = m.unit;
    if (tol.value) body["tolerance"] = Number(tol.value);
    return body;
  };

  const analyse = async (): Promise<void> => {
    if (busy) return;
    if (!source) { toast("Choose a file first.", { kind: "info" }); return; }
    busy = true; status.textContent = "Analysing (read-only)…"; mesh = null; lastAccepted = null;
    try {
      report = await store.api.post<FReport>("/reconstruct/features/analyze", { ...body_(), validate: true });
      status.textContent = report.candidate ? `Candidate ${report.candidate.state}.` : "No candidate.";
      if (report.candidate) {
        try { mesh = await store.api.post<PreviewMesh>("/reconstruct/features/preview", { candidate: report.candidate, model_unit: report.candidate.unit }); } catch { mesh = null; }
        viewMode.value = mesh ? "3d" : "plan";
      }
      show();
    } catch (error) { status.textContent = `Analysis failed: ${say(error, "unknown error")}`; }
    finally { busy = false; }
  };

  const accept = async (): Promise<void> => {
    const c = report?.candidate, m = chosen();
    if (!report || !c || !source) { toast("There is no candidate to accept.", { kind: "info" }); return; }
    if (!m) { toast("Open or create a Modeller model first; the part is added there.", { kind: "info" }); return; }
    if (m.unit !== c.unit) { toast(`This candidate is in ${c.unit} but the model is in ${m.unit}. Analyse again with this model selected.`, { kind: "error" }); return; }
    try {
      await store.api.post("/reconstruct/features/accept", { ...body_(), session: m.id, expected_revision: m.revision, candidate: c });
      lastAccepted = m.id;
      c.state = "accepted"; report.state = "accepted";
      await loadSessions();
      status.textContent = `Added to ${m.name} as one undoable step.`;
      show();
      toast("Recovered part added to the Modeller model.", { kind: "ok", action: { label: "Undo", run: () => { void undo(); } } });
    } catch (error) { toast(`Not accepted: ${say(error, "refused")}`, { kind: "error" }); await loadSessions(); }
  };

  const undo = async (): Promise<void> => {
    if (!lastAccepted) return;
    try {
      await store.api.post(`/modeller/${lastAccepted}/undo`, {});
      lastAccepted = null;
      if (report?.candidate) { report.candidate.state = report.validation?.state === "validated" ? "validated" : "candidate"; report.state = report.candidate.state; }
      await loadSessions();
      status.textContent = "The part was removed from the model again.";
      show();
    } catch (error) { toast(`Could not undo: ${say(error, "refused")}`, { kind: "error" }); }
  };

  const reject = (): void => {
    report = null; mesh = null;
    status.textContent = "Rejected. Nothing was added to any model; analyse again to start over.";
    show();
  };

  const download = async (format: "sgeo" | "sdrw"): Promise<void> => {
    const c = report?.candidate;
    if (!c || !source) return;
    try {
      const file = await store.api.download("/reconstruct/features/export", {}, { ...body_(), candidate: c, format });
      saveBlob(file.blob, file.filename);
    } catch (error) { toast(`Could not export: ${say(error, "refused")}`, { kind: "error" }); }
  };

  viewMode.addEventListener("change", draw);
  turn.addEventListener("input", draw);
  await loadSessions();

  const body = h("div", { css: { display: "grid", gap: ".7rem" } },
    h("p", { class: "muted", text: "Finds planes and cylinders, joins separate pieces only on geometric evidence, and proposes an editable extrusion with holes. A part of the same shape is not proof of how it was originally made." }),
    h("div", { css: { display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(13rem,1fr))", gap: ".6rem" } },
      labelled("Mesh (OBJ) or points (XYZ)", file), labelled("Unit of the file", unit), labelled("Tolerance (optional)", tol), labelled("Add to Modeller model", session)),
    h("label", { class: "muted" }, oriented, " The normals in a point list point out of the material"),
    h("div", { css: { display: "flex", gap: ".5rem" } }, h("button", { class: "btn primary", type: "button", text: "Analyse", on: { click: () => { void analyse(); } } })),
    status,
    h("div", { css: { display: "flex", gap: ".8rem", alignItems: "center", flexWrap: "wrap" } }, labelled("View", viewMode), labelled("Turn", turn)),
    stage, actions, view);
  const handle = openDialog({ title: "Recover construction features", size: "wide", body, cancelLabel: "Close" });
  await handle.result;
}
