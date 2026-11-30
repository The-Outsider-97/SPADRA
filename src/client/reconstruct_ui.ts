/** 2D-to-BIM reconstruction: import a dimensioned plan (raster, PDF) or take a drawing of this project, detect, check the result over the source, correct, preview, then generate.
 *  Everything shown comes from ``/api/reconstruct/run`` (read-only); nothing enters the project until the person presses Generate, which runs the ordinary commands
 *  ``reconstruct.build`` / ``reconstruct.draw`` (one undo step each). Corrections are re-sent to the server, which re-runs the whole pipeline deterministically: this file never
 *  edits geometry itself. */
import { h, labelled, s } from "../../../tools/web/src/dom.js";
import { openDialog, toast } from "../../../tools/web/src/ui.js";
import { openable, type Store } from "./store.js";

interface Diag { code: string; severity: "error" | "warning" | "info"; message: string; hint?: string; dimension?: string }
interface Dim { id: string; text: string; value_mm: number; status: string; confidence: number; axis: string; p: number[]; q: number[]; unit_read?: string; dropped_reason?: string | null; source: string }
interface Opening { id: string; kind: "door" | "window"; offset_mm: number; width_mm: number; confidence: number; evidence: Record<string, unknown> }
interface WallTopology { state?: string; changes?: Array<Record<string, unknown>>; merged_from?: string[]; moved_max_mm?: number; kind?: string; why?: string }
interface Wall { id: string; start: number[]; end: number[]; thickness_mm: number; confidence: number; openings: Opening[]; evidence?: { topology?: WallTopology } }
interface Space { id: string; polygon: number[][]; area_m2: number; confidence: number; outline: string }
interface Model {
  version: string; ok: boolean; diagnostics: Diag[]; dimensions: Dim[]; walls: Wall[]; spaces: Space[]; frame: { scale: number; ox: number; oy: number } | null;
  scale: { mm_per_unit: number | null; method: string; n_inliers: number; relative_spread: number | null };
  source: { kind: string; width: number | null; height: number | null; unit: string };
  summary: Record<string, number>; constraints: { axes?: Record<string, { status: string; dof: number | null }>; dropped?: Array<{ dimension: string; text: string; residual_mm: number }> };
  overlay: { segments: Array<{ id: string; a: number[]; b: number[]; role: string }>; texts: Array<{ id: string; text: string; bbox: number[]; confidence: number }> };
  capabilities: { sources: Record<string, { available: boolean; reason?: string }>; limits: string[] };
}
interface Closure { id: string; kind: string; length_mm: number; from: string[]; to: string | null; start: number[]; end: number[]; accepted: boolean; proposed: boolean; confidence: number }
interface TopoRoom { id: string; polygon: number[][]; area_m2: number; state: string; needs: string[] }
interface Topology {
  model: Model; diagnostics: Diag[]; ok: boolean;
  topology: { junctions: Array<{ kind: string; at: number[]; walls: string[]; moved_mm: number }>; free_ends: Array<{ wall: string; end: string; at: number[] }>; rooms: TopoRoom[]; closures: Closure[];
    proposal: { chosen: string[]; method: string; optimal: boolean }; nothing_invented: boolean };
}
type Corrections = { scale_mm_per_px?: number; dimensions: Record<string, { ignore?: boolean; value_mm?: number }>; remove: string[]; openings: Record<string, { kind: "door" | "window" }>; walls: Record<string, { thickness_mm: number }> };

/** One recorded change of a wall, in words (what the server did to bring the walls together; every one is bounded and listed). */
export function changeText(c: Record<string, unknown>): string {
  const n = (v: unknown): string => (typeof v === "number" ? String(Math.round(v * 100) / 100) : String(v ?? ""));
  switch (c["change"]) {
    case "axis_aligned": return `straightened onto the ${n(c["axis"])} axis (turned ${n(c["rotated_deg"])}°)`;
    case "shared_line": return `moved ${n(c["shifted_mm"])} mm onto the line of a parallel wall`;
    case "merged": return `merged with ${n(c["with_wall"])} (same line, overlapping)`;
    case "joined": return `${c["end"] === "a" ? "start" : "end"} joined to ${n(c["to"])} (moved ${n(c["moved_mm"])} mm, ${n(c["junction"])} junction)`;
    default: return Object.entries(c).map(([k, v]) => `${k} ${n(v)}`).join(", ");
  }
}
/** How a wall of the given state is drawn. Colour is never the only cue: observed is a solid centre line, reconstructed dashed, inferred dotted. */
export function wallStateStyle(state: string | undefined): { colour: string; dash: string; label: string } {
  switch (state) {
    case "inferred": return { colour: "#7b3fb0", dash: "dotted", label: "inferred (not in the drawing)" };
    case "reconstructed": return { colour: "#c2610f", dash: "dashed", label: "adjusted" };
    case "unresolved_end": return { colour: "#c2610f", dash: "solid", label: "an end meets nothing" };
    default: return { colour: "#c2610f", dash: "solid", label: "as drawn" };
  }
}

const pct = (v: number): string => `${Math.round(v * 100)} %`;
const toBase64 = (buffer: ArrayBuffer): string => { let bin = ""; const bytes = new Uint8Array(buffer); for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000)); return btoa(bin); };

export async function reconstructDialog(store: Store): Promise<void> {
  if (!store.project) { toast("Open a project first.", { kind: "info" }); return; }
  const caps = await store.api.get<{ sources: Record<string, { available: boolean; reason?: string }>; limits: string[] }>("/reconstruct/capabilities");
  const drawings = openable(store.tree).filter((n) => n.open?.kind === "drawing");
  let data = "", kind: "raster" | "pdf" | "sdrw" = "raster", imageUrl = "", model: Model | null = null, busy = false;
  const corrections: Corrections = { dimensions: {}, remove: [], openings: {}, walls: {} };
  let topo: Topology | null = null, topoSeq = 0;
  const accepted = new Set<string>();
  const useTopo = h("input", { type: "checkbox", attrs: { "aria-label": "Join wall ends and check rooms" } }) as HTMLInputElement;
  useTopo.checked = true;
  const topoBox = h("div", {});

  const file = h("input", { type: "file", attrs: { accept: ".png,.jpg,.jpeg,.tif,.tiff,.pdf,image/png,image/jpeg,image/tiff,application/pdf", "aria-label": "Plan image or PDF" } }) as HTMLInputElement;
  const drawing = h("select", { attrs: { "aria-label": "Drawing of this project" } }, h("option", { value: "", text: "—" }), ...drawings.map((n) => h("option", { value: n.open?.id ?? "", text: n.label }))) as HTMLSelectElement;
  const unit = h("select", { attrs: { "aria-label": "Unit of the printed dimensions" } }, ...([["auto", "Detect"], ["mm", "Millimetres"], ["cm", "Centimetres"], ["m", "Metres"]] as const).map(([v, t]) => h("option", { value: v, text: t }))) as HTMLSelectElement;
  const minConf = h("input", { type: "number", value: "0", attrs: { min: "0", max: "1", step: "0.05", "aria-label": "Minimum confidence" } }) as HTMLInputElement;
  const height = h("input", { type: "number", value: "3", attrs: { min: "0.1", step: "0.1", "aria-label": "Wall height (m)" } }) as HTMLInputElement;
  const target = h("select", { attrs: { "aria-label": "Generate" } },
    h("option", { value: "bim", text: "BIM walls, doors, windows and rooms" }), h("option", { value: "drawing", text: "Drawing geometry (SDRW layers)" }), h("option", { value: "both", text: "Both" })) as HTMLSelectElement;
  const scaleBox = h("input", { type: "number", attrs: { min: "0", step: "any", placeholder: "from dimensions", "aria-label": "Scale override (mm per pixel)" } }) as HTMLInputElement;
  const status = h("p", { class: "muted", attrs: { role: "status" }, text: caps.sources["raster"]?.available === false ? `Raster plans cannot be read here: ${caps.sources["raster"].reason ?? ""}` : "Choose a plan, then press Detect." });
  const stage = s("svg", { attrs: { viewBox: "0 0 400 300", role: "img", "aria-label": "Detected geometry over the source plan" }, css: { width: "100%", maxHeight: "420px", border: "1px solid var(--hairline)", background: "var(--surface)", borderRadius: "10px" } });
  const layers = { source: true, lines: true, dimensions: true, walls: true, openings: true, rooms: true };
  const toggles = h("div", { css: { display: "flex", gap: ".8rem", flexWrap: "wrap" } },
    ...(Object.keys(layers) as Array<keyof typeof layers>).map((k) => {
      const box = h("input", { type: "checkbox", attrs: { "aria-label": `Show ${k}` } }) as HTMLInputElement;
      box.checked = layers[k];
      box.addEventListener("change", () => { layers[k] = box.checked; draw(); });
      return h("label", { class: "muted" }, box, ` ${k}`);
    }));
  const diagnostics = h("div", {}), dimTable = h("div", {}), wallTable = h("div", {}), summary = h("div", {});

  const run = async (): Promise<void> => {
    if (busy) return;
    if (!data && !drawing.value) { toast("Choose a file or a drawing first.", { kind: "info" }); return; }
    busy = true; status.textContent = "Reading the plan (read-only)…";
    try {
      const body: Record<string, unknown> = { kind, options: { unit: unit.value }, corrections: { ...corrections, ...(scaleBox.value ? { scale_mm_per_px: Number(scaleBox.value) } : {}) } };
      if (kind === "sdrw") body["drawing"] = drawing.value; else body["data"] = data;
      model = await store.api.post<Model>("/reconstruct/run", body);
      show();
      await refreshTopology(true);
    } catch (error) {
      status.textContent = `Detection failed: ${error instanceof Error ? error.message : String(error)}`;
    } finally { busy = false; }
  };

  const px = (m: Model, p: number[]): [number, number] => m.frame ? [((p[0] ?? 0) + m.frame.ox) / m.frame.scale, (m.frame.oy - (p[1] ?? 0)) / m.frame.scale] : [0, 0];
  const draw = (): void => {
    const m = model;
    if (!m) { stage.replaceChildren(); return; }
    // A picture has a known size and starts at 0. A drawing of this project has none: its plan sits wherever the drawing put it (the y axis is flipped into picture space, so it is usually
    // negative), and the view must be fitted to everything drawn or most of the plan lies outside it.
    const pts = [...m.overlay.segments.flatMap((q) => [q.a, q.b]), ...m.dimensions.flatMap((d) => [d.p, d.q]), ...m.walls.flatMap((w) => [px(m, w.start), px(m, w.end)])];
    const xs = pts.map((p) => p[0] ?? 0), ys = pts.map((p) => p[1] ?? 0);
    const x0 = m.source.width === null ? Math.min(...xs, 0) - 25 : 0, y0 = m.source.height === null ? Math.min(...ys, 0) - 25 : 0;
    const W = m.source.width ?? (Math.max(...xs, 1) + 25 - x0), H = m.source.height ?? (Math.max(...ys, 1) + 25 - y0);
    stage.setAttribute("viewBox", `${x0} ${y0} ${W} ${H}`);
    const stroke = Math.max(W, H) / 500;
    const nodes: Element[] = [];
    if (layers.source && imageUrl) nodes.push(s("image", { attrs: { href: imageUrl, x: 0, y: 0, width: W, height: H, opacity: 0.55 } }));
    if (layers.lines) for (const q of m.overlay.segments) if (q.role === "line") nodes.push(s("line", { attrs: { x1: q.a[0], y1: q.a[1], x2: q.b[0], y2: q.b[1], stroke: "#8796a5", "stroke-width": stroke * 0.6, "stroke-opacity": 0.5 } }));
    if (layers.rooms) for (const r of m.spaces) nodes.push(s("polygon", { attrs: { points: r.polygon.map((p) => px(m, p).join(",")).join(" "), fill: "#2677c9", "fill-opacity": 0.14, stroke: "#2677c9", "stroke-width": stroke * 0.8 } }));
    const walls: Wall[] = topo ? topo.model.walls : m.walls;
    if (layers.walls) for (const w of walls) {
      const a = px(m, w.start), b = px(m, w.end), st = wallStateStyle(w.evidence?.topology?.state);
      const dash = st.dash === "dashed" ? `${stroke * 5},${stroke * 3}` : st.dash === "dotted" ? `${stroke * 1.2},${stroke * 2.4}` : "";
      nodes.push(s("line", { attrs: { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: corrections.remove.includes(w.id) ? "#b0b0b0" : st.colour, "stroke-width": Math.max(stroke, w.thickness_mm / (m.frame?.scale ?? 1)), "stroke-opacity": 0.45, "stroke-linecap": "butt" } }));
      nodes.push(s("line", { attrs: { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: st.colour, "stroke-width": stroke * 1.1, "stroke-dasharray": dash } }));
      nodes.push(s("text", { attrs: { x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2, "font-size": stroke * 9, fill: "#7a3a05" }, text: w.id }));
    }
    if (topo && layers.rooms) for (const r of topo.topology.rooms) nodes.push(s("polygon", { attrs: { points: r.polygon.map((p) => px(m, p).join(",")).join(" "), fill: "none", stroke: r.state === "inferred" ? "#7b3fb0" : "#1e8f4e", "stroke-width": stroke * 1.4, "stroke-dasharray": r.state === "inferred" ? `${stroke * 1.2},${stroke * 2.4}` : "" } }));
    if (topo && layers.walls) {
      for (const c of topo.topology.closures) if (!c.accepted) { const a = px(m, c.start), b = px(m, c.end); nodes.push(s("line", { attrs: { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: "#7b3fb0", "stroke-width": stroke * 1.4, "stroke-opacity": 0.6, "stroke-dasharray": `${stroke * 1.2},${stroke * 2.4}` } })); }
      for (const e of topo.topology.free_ends) { const c = px(m, e.at); nodes.push(s("circle", { attrs: { cx: c[0], cy: c[1], r: stroke * 5, fill: "none", stroke: "#c0392b", "stroke-width": stroke * 1.6 } })); }
    }
    if (layers.openings) for (const w of walls) {
      const a = px(m, w.start), b = px(m, w.end), L = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1, ux = (b[0] - a[0]) / L, uy = (b[1] - a[1]) / L;
      for (const o of w.openings) {
        const c = o.offset_mm / (m.frame?.scale ?? 1), half = o.width_mm / (m.frame?.scale ?? 1) / 2;
        nodes.push(s("line", { attrs: { x1: a[0] + ux * (c - half), y1: a[1] + uy * (c - half), x2: a[0] + ux * (c + half), y2: a[1] + uy * (c + half), stroke: o.kind === "door" ? "#1e8f4e" : "#14a3b8", "stroke-width": stroke * 4 } }));
      }
    }
    if (layers.dimensions) for (const d of m.dimensions) {
      const used = d.status === "used" || d.status === "thickness";
      nodes.push(s("line", { attrs: { x1: d.p[0], y1: d.p[1], x2: d.q[0], y2: d.q[1], stroke: used ? "#2677c9" : "#c0392b", "stroke-width": stroke * 1.4, "stroke-dasharray": used ? "" : `${stroke * 4},${stroke * 3}` } }));
      nodes.push(s("text", { attrs: { x: ((d.p[0] ?? 0) + (d.q[0] ?? 0)) / 2, y: ((d.p[1] ?? 0) + (d.q[1] ?? 0)) / 2 - stroke * 3, "font-size": stroke * 10, fill: used ? "#1c5a99" : "#962d22", "text-anchor": "middle" }, text: `${d.id} ${d.text}` }));
    }
    stage.replaceChildren(...nodes);
  };

  /** The detected model without what the person marked for removal: the one input of the topology check and of Generate. */
  const kept = (): Model | null => {
    const m = model;
    if (!m) return null;
    return { ...m, walls: m.walls.filter((w) => !corrections.remove.includes(w.id)).map((w) => ({ ...w, openings: w.openings.filter((o) => !corrections.remove.includes(o.id)) })) };
  };
  const refreshTopology = async (reset: boolean): Promise<void> => {
    if (reset) accepted.clear();
    const seq = ++topoSeq, base = kept();
    if (!base || !useTopo.checked || !base.walls.length) { topo = null; renderTopo(); draw(); return; }
    try {
      const out = await store.api.post<Topology>("/reconstruct/topology", { model: base, accept: [...accepted] });
      if (seq !== topoSeq) return;
      topo = out;
    } catch (error) {
      if (seq !== topoSeq) return;
      topo = null;
      status.textContent = `Wall connections could not be checked: ${error instanceof Error ? error.message : String(error)}`;
    }
    renderTopo(); draw();
  };
  const renderTopo = (): void => {
    const t = topo;
    if (!t) { topoBox.replaceChildren(h("p", { class: "muted", text: useTopo.checked ? "The connections are checked after Detect." : "Walls will be generated exactly as detected: ends are not joined and rooms are not checked." })); return; }
    const tp = t.topology, adjusted = t.model.walls.filter((w) => w.evidence?.topology?.state === "reconstructed");
    const closeCell = (c: Closure): string => `${c.from.join(", ") || "—"}${c.to ? ` → ${c.to}` : ""}`;
    topoBox.replaceChildren(
      h("p", { text: `${tp.junctions.length} junctions · ${tp.rooms.length} rooms closed by the walls · ${tp.free_ends.length} wall ends meet nothing · ${adjusted.length} walls adjusted` }),
      h("p", { class: "muted", text: "Solid line: as drawn. Dashed: adjusted by a bounded, listed change. Dotted purple: a closing wall that is not in the drawing. Red ring: an end that meets nothing. Nothing is added unless you tick it." }),
      ...(t.diagnostics.filter((d) => d.severity === "error").map((d) => h("p", {}, h("span", { class: "badge risk", text: d.severity }), h("span", { text: ` ${d.message}` })))),
      ...(tp.closures.length ? [h("table", { class: "schedule", attrs: { "aria-label": "Proposed closing walls" } },
        h("thead", {}, h("tr", {}, ["Add", "Id", "Kind", "Length (mm)", "Closes", "Suggested"].map((x) => h("th", { text: x })))),
        h("tbody", {}, tp.closures.map((c) => {
          const box = h("input", { type: "checkbox", attrs: { "aria-label": `Add closing wall ${c.id}` } }) as HTMLInputElement;
          box.checked = c.accepted;
          box.addEventListener("change", () => { if (box.checked) accepted.add(c.id); else accepted.delete(c.id); void refreshTopology(false); });
          return h("tr", {}, h("td", {}, box), h("td", { text: c.id }), h("td", { text: c.kind }), h("td", { class: "num", text: String(Math.round(c.length_mm)) }), h("td", { text: closeCell(c) }), h("td", { text: c.proposed ? "yes" : "" }));
        }))),
        h("div", { css: { display: "flex", gap: ".5rem", alignItems: "center" } },
          h("button", { class: "btn", type: "button", text: "Add the suggested closing walls", on: { click: () => { accepted.clear(); for (const id of tp.proposal.chosen) accepted.add(id); void refreshTopology(false); } } }),
          h("span", { class: "muted", text: tp.proposal.optimal ? "The suggestion is exact (every combination was tried)." : "The suggestion is a rule of thumb, not guaranteed best." })),
      ] : []),
      ...(adjusted.length ? [h("details", {}, h("summary", { text: `Adjusted walls (${adjusted.length})` }), h("ul", {}, adjusted.map((w) => h("li", { text: `${w.id}: ${(w.evidence?.topology?.changes ?? []).map(changeText).join("; ")}` }))))] : []),
      ...(tp.free_ends.length ? [h("details", {}, h("summary", { text: `Ends that meet nothing (${tp.free_ends.length})` }), h("ul", {}, tp.free_ends.map((e) => h("li", { text: `${e.wall} ${e.end} at ${e.at.map((v) => Math.round(v)).join(", ")} mm` }))))] : []));
  };
  useTopo.addEventListener("change", () => { void refreshTopology(true); });
  renderTopo();

  const show = (): void => {
    const m = model;
    if (!m) return;
    draw();
    const sm = m.summary;
    summary.replaceChildren(h("p", { text: `${sm["walls"]} walls · ${sm["openings"]} openings · ${sm["spaces"]} rooms · ${sm["dimensions_used"]}/${sm["dimensions_found"]} dimensions used · scale ${m.scale.mm_per_unit ? `${m.scale.mm_per_unit.toFixed(4)} mm/unit (${m.scale.method})` : "unknown"}` }),
      h("p", { class: "muted", text: `Alignment: ${Object.entries(m.constraints.axes ?? {}).map(([a, i]) => `${a} ${i.status}`).join(", ") || "no dimensions were attached to walls"}. Confidence is an evidence score, not a probability.` }));
    diagnostics.replaceChildren(...(m.diagnostics.length ? [h("ul", { attrs: { "aria-label": "Diagnostics" } }, m.diagnostics.map((d) => h("li", {}, h("span", { class: d.severity === "error" ? "badge risk" : "badge", text: d.severity }), h("span", { text: ` ${d.message}${d.hint ? ` ${d.hint}` : ""}` }))))] : []));
    dimTable.replaceChildren(h("table", { class: "schedule", attrs: { "aria-label": "Dimensions" } },
      h("thead", {}, h("tr", {}, ["Id", "Printed", "Value (mm)", "Status", "Conf.", "Ignore"].map((t) => h("th", { text: t })))),
      h("tbody", {}, m.dimensions.map((d) => {
        const value = h("input", { type: "number", value: String(d.value_mm), attrs: { step: "any", "aria-label": `Value of ${d.id} in mm` }, css: { width: "6.5rem" } }) as HTMLInputElement;
        value.addEventListener("change", () => { corrections.dimensions[d.id] = { ...corrections.dimensions[d.id], value_mm: Number(value.value) }; status.textContent = "Dimension changed: press Re-run to apply."; });
        const ignore = h("input", { type: "checkbox", attrs: { "aria-label": `Ignore ${d.id}` } }) as HTMLInputElement;
        ignore.checked = d.status === "ignored";
        ignore.addEventListener("change", () => { corrections.dimensions[d.id] = { ...corrections.dimensions[d.id], ignore: ignore.checked }; status.textContent = "Dimension changed: press Re-run to apply."; });
        return h("tr", {}, h("td", { text: d.id }), h("td", { class: "num", text: d.text }), h("td", {}, value), h("td", { text: d.dropped_reason ? `${d.status} — ${d.dropped_reason}` : d.status }), h("td", { class: "num", text: pct(d.confidence) }), h("td", {}, ignore));
      }))));
    wallTable.replaceChildren(h("table", { class: "schedule", attrs: { "aria-label": "Walls and openings" } },
      h("thead", {}, h("tr", {}, ["Element", "Size (mm)", "Conf.", "Evidence", "Remove / kind"].map((t) => h("th", { text: t })))),
      h("tbody", {}, m.walls.flatMap((w) => {
        const rm = (id: string): HTMLElement => {
          const box = h("input", { type: "checkbox", attrs: { "aria-label": `Remove ${id}` } }) as HTMLInputElement;
          box.checked = corrections.remove.includes(id);
          box.addEventListener("change", () => { corrections.remove = box.checked ? [...corrections.remove, id] : corrections.remove.filter((x) => x !== id); status.textContent = "Removal marked: press Re-run to apply."; draw(); void refreshTopology(true); });
          return box;
        };
        const rows = [h("tr", {}, h("th", { attrs: { scope: "row" }, text: `${w.id} wall` }), h("td", { class: "num", text: `${Math.round(Math.hypot(w.end[0]! - w.start[0]!, w.end[1]! - w.start[1]!))} × ${w.thickness_mm}` }), h("td", { class: "num", text: pct(w.confidence) }), h("td", { text: "two parallel faces" }), h("td", {}, rm(w.id)))];
        for (const o of w.openings) {
          const sel = h("select", { attrs: { "aria-label": `Kind of ${o.id}` } }, h("option", { value: "door", text: "door" }), h("option", { value: "window", text: "window" })) as HTMLSelectElement;
          sel.value = o.kind;
          sel.addEventListener("change", () => { corrections.openings[o.id] = { kind: sel.value as "door" | "window" }; status.textContent = "Opening changed: press Re-run to apply."; });
          rows.push(h("tr", {}, h("th", { attrs: { scope: "row" }, text: `${o.id} ${o.kind}` }), h("td", { class: "num", text: `${Math.round(o.width_mm)} wide at ${Math.round(o.offset_mm)}` }), h("td", { class: "num", text: pct(o.confidence) }),
            h("td", { text: Object.keys(o.evidence).filter((k) => k !== "jambs").join(", ") }), h("td", {}, sel, rm(o.id))));
        }
        return rows;
      }))));
    status.textContent = m.ok ? "Detected. Check the overlay, correct what is wrong and Re-run, then Generate." : "Detected with errors: read the diagnostics. Generate is available only for what was found.";
  };

  file.addEventListener("change", async () => {
    const f = file.files?.[0];
    if (!f) return;
    kind = /\.pdf$/i.test(f.name) || f.type === "application/pdf" ? "pdf" : "raster";
    const buffer = await f.arrayBuffer();
    data = toBase64(buffer);
    imageUrl = kind === "raster" ? URL.createObjectURL(new Blob([buffer], { type: f.type || "image/png" })) : "";
    drawing.value = "";
    model = null; corrections.dimensions = {}; corrections.remove = []; corrections.openings = {}; corrections.walls = {};
    status.textContent = `${f.name} loaded (${Math.round(f.size / 1024)} KB). Press Detect.`;
  });
  drawing.addEventListener("change", () => { if (drawing.value) { kind = "sdrw"; data = ""; imageUrl = ""; file.value = ""; model = null; status.textContent = "A drawing of this project will be read. Press Detect."; } });

  const generate = async (): Promise<boolean | undefined> => {
    const m = model;
    if (!m || !m.walls.length) { toast("Nothing was detected to generate.", { kind: "info" }); return undefined; }
    let base: Model = kept() ?? m;
    if (useTopo.checked) {
      await refreshTopology(false);
      if (!topo) { toast("The wall connections could not be checked. Untick “Join wall ends and check rooms” to generate the walls exactly as detected.", { kind: "error" }); return undefined; }
      base = topo.model;
    }
    const minimum = Number(minConf.value) || 0;
    if (target.value !== "drawing") {
      const out = await store.run("reconstruct.build", { model: base, height: Number(height.value) || 3, min_confidence: minimum });
      if (!out) return undefined;
      const r = out.result as { walls: Record<string, string>; openings: Record<string, string>; spaces: Record<string, string>; skipped: Array<{ id: string; reason: string }> };
      toast(`Built ${Object.keys(r.walls).length} walls, ${Object.keys(r.openings).length} openings, ${Object.keys(r.spaces).length} rooms${r.skipped.length ? `; ${r.skipped.length} skipped for low confidence` : ""}.`,
        { kind: "ok", action: { label: "Undo", run: () => { void store.undo(); } } });
    }
    if (target.value !== "bim") {
      const view = drawing.value || drawings[0]?.open?.id;
      if (!view) { toast("There is no drawing to write into.", { kind: "error" }); return undefined; }
      const out = await store.run("reconstruct.draw", { drawing: view, model: base, origin_mm: [0, 0] });
      if (!out) return undefined;
      toast("The plan was written to the drawing on layers A-WALL, A-OPEN and A-ROOM.", { kind: "ok", action: { label: "Undo", run: () => { void store.undo(); } } });
    }
    return true;
  };

  const body = h("div", { css: { display: "grid", gap: ".7rem" } },
    h("p", { class: "muted", text: "Dimensions printed on the plan set the scale and are imposed on the walls through the constraint solver. Nothing is created until you press Generate." }),
    h("div", { css: { display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(14rem,1fr))", gap: ".6rem" } },
      labelled("Plan image or PDF", file), labelled("…or a drawing of this project", drawing), labelled("Unit of printed dimensions", unit), labelled("Scale override (mm per pixel)", scaleBox)),
    h("div", { css: { display: "flex", gap: ".5rem" } },
      h("button", { class: "btn primary", type: "button", text: "Detect", on: { click: () => { void run(); } } }),
      h("button", { class: "btn", type: "button", text: "Re-run with corrections", on: { click: () => { void run(); } } })),
    status, toggles, stage, summary, diagnostics,
    h("h3", { text: "Wall connections" }), h("label", { class: "muted" }, useTopo, " Join wall ends and check rooms"), topoBox,
    h("h3", { text: "Dimensions" }), dimTable, h("h3", { text: "Walls and openings" }), wallTable,
    h("details", {}, h("summary", { text: "What this does not read" }), h("ul", {}, caps.limits.map((l) => h("li", { text: l })))),
    h("div", { css: { display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(14rem,1fr))", gap: ".6rem" } },
      labelled("Generate", target), labelled("Wall height (m)", height), labelled("Minimum confidence (0–1)", minConf)));
  const handle = openDialog({ title: "Reconstruct from a 2D plan", size: "wide", body, actions: [{ label: "Generate", kind: "primary", run: generate }] });
  await handle.result;
  if (imageUrl) URL.revokeObjectURL(imageUrl);
}
