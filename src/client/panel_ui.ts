/** The "Panel geometry" row of a window or door, and the rectangle row of a custom panel's glazing.
 *  Choosing a file never changes the project: the file is checked by the server first, shown (size, material groups, warnings, a front preview) and only
 *  "Use this panel" sends the command. Cancel, a refused file or a failed command leaves the previous panel exactly as it was. Everything else (undo, autosave,
 *  schedules) is the ordinary command path. */
import { h } from "../../../tools/web/src/dom.js";
import { confirmDialog, openDialog, toast } from "../../../tools/web/src/ui.js";
import { pickFile } from "./interchange.js";
import type { Store } from "./store.js";
import type { PanelInspect, Properties, PropRow } from "./types.js";

type Scope = "instance" | "type";

const STATE_TEXT: Record<string, string> = {
  generated: "Default (generated) panel",
  missing: "The panel is missing from this project. The generated panel is shown. Choose the file again or remove it.",
  damaged: "The panel in this project is damaged. The generated panel is shown. Choose the file again or remove it.",
};

/** The elements a panel change applies to: everything selected in the model (the server refuses anything that is not a window or a door), else the one shown. */
function targets(store: Store, p: Properties): string[] {
  const sel = store.selection;
  const ids = sel && sel.kind === "model" ? sel.ids : [];
  return ids.length ? [...ids] : [p.ref["model"] as string];
}

/** The panel seen from the front (x across, z up), lit from the viewer so the shape reads. Drawn once, on a small canvas. */
export function drawPreview(canvas: HTMLCanvasElement, mesh: { vertices: number[][]; faces: number[][] }): void {
  const g = canvas.getContext("2d");
  if (!g || !mesh.vertices.length) return;
  let x0 = Infinity, x1 = -Infinity, z0 = Infinity, z1 = -Infinity;
  for (const v of mesh.vertices) { x0 = Math.min(x0, v[0] ?? 0); x1 = Math.max(x1, v[0] ?? 0); z0 = Math.min(z0, v[2] ?? 0); z1 = Math.max(z1, v[2] ?? 0); }
  const pad = 12, w = canvas.width - 2 * pad, hgt = canvas.height - 2 * pad;
  const k = Math.min(w / Math.max(x1 - x0, 1e-9), hgt / Math.max(z1 - z0, 1e-9));
  const ox = pad + (w - (x1 - x0) * k) / 2, oz = pad + (hgt - (z1 - z0) * k) / 2;
  const px = (v: number[]): [number, number] => [ox + ((v[0] ?? 0) - x0) * k, canvas.height - oz - ((v[2] ?? 0) - z0) * k];
  g.clearRect(0, 0, canvas.width, canvas.height);
  const faces = mesh.faces.map((f) => ({ f, y: f.reduce((s, i) => s + (mesh.vertices[i]?.[1] ?? 0), 0) / f.length })).sort((a, b) => b.y - a.y);   // far faces first, near faces over them
  for (const { f } of faces) {
    const a = mesh.vertices[f[0] ?? 0], b = mesh.vertices[f[1] ?? 0], c = mesh.vertices[f[2] ?? 0];
    if (!a || !b || !c) continue;
    const nx = (b[1]! - a[1]!) * (c[2]! - a[2]!) - (b[2]! - a[2]!) * (c[1]! - a[1]!), ny = (b[2]! - a[2]!) * (c[0]! - a[0]!) - (b[0]! - a[0]!) * (c[2]! - a[2]!), nz = (b[0]! - a[0]!) * (c[1]! - a[1]!) - (b[1]! - a[1]!) * (c[0]! - a[0]!);
    const len = Math.hypot(nx, ny, nz) || 1, lit = Math.abs(ny) / len;                 // faces turned toward the viewer are lighter
    const tone = Math.round(150 + 90 * lit);
    g.fillStyle = `rgb(${tone - 30},${tone - 10},${tone})`;
    g.strokeStyle = g.fillStyle;
    g.beginPath();
    f.forEach((i, n) => { const [X, Y] = px(mesh.vertices[i] ?? a); if (n === 0) g.moveTo(X, Y); else g.lineTo(X, Y); });
    g.closePath(); g.fill(); g.stroke();
  }
  g.strokeStyle = "rgba(120,120,130,.8)";
  g.setLineDash([3, 3]);
  g.strokeRect(ox, canvas.height - oz - (z1 - z0) * k, (x1 - x0) * k, (z1 - z0) * k);        // the panel's own bounding rectangle
}

interface PreviewReply extends PanelInspect { preview?: { vertices: number[][]; faces: number[][] } }

/** Show what the file is; resolves to the scope the person chose, or null when they cancel. Nothing has been changed at that point. */
function confirmPanel(info: PreviewReply, file: string, mode: "browse" | "replace", typeName: string | null): Promise<Scope | null> {
  const canvas = h("canvas", { attrs: { width: 240, height: 240, role: "img", "aria-label": `Front view of ${file}` }, css: { border: "1px solid var(--border, #ccd)", borderRadius: "6px", background: "var(--surface, #fff)" } }) as HTMLCanvasElement;
  if (info.preview) drawPreview(canvas, info.preview);
  const size = (info.size_mm ?? []).map((c) => Math.round(c)).join(" × ");
  const lines: string[] = [
    `File: ${file}`,
    `Size: ${size} mm (width × thickness × height)`,
    `${(info.triangles ?? 0).toLocaleString()} triangles, ${info.materials ?? 0} material group${(info.materials ?? 0) === 1 ? "" : "s"}${(info.materials ?? 0) > 1 ? ". SGEO holds one material per object, so it is built in the element's material" : ""}`,
    info.glazing_region ? "Has a glazing region: a glazing grid fits inside it." : "No glazing region: a glazing grid needs a rectangle you confirm.",
  ];
  const select = h("select", { attrs: { "aria-label": "Apply the panel to" } },
    h("option", { value: "instance", text: "This element only" }),
    h("option", { value: "type", text: typeName ? `Every element of the type "${typeName}" that has the same panel` : "Every element of the same type that has the same panel" }));
  const handle = openDialog<Scope>({
    title: mode === "replace" ? "Replace the panel geometry" : "Use this panel geometry",
    size: "normal",
    body: h("div", { css: { display: "grid", gap: ".7rem" } },
      canvas,
      h("ul", { class: "issue-list" }, lines.map((l) => h("li", { text: l }))),
      ...(info.warnings?.length ? [h("div", {}, h("strong", { text: "Check" }), h("ul", { class: "issue-list" }, info.warnings.map((w) => h("li", { text: w }))))] : []),
      ...(mode === "browse" ? [h("label", {}, h("span", { text: "Apply to " }), select)] : [h("p", { class: "muted", text: "Everywhere the panel is used it is replaced. It keeps its identity and gets a new revision, and undo restores the old one." })])),
    actions: [{ label: mode === "replace" ? "Replace panel" : "Use this panel", kind: "primary", run: () => (select.value === "type" ? "type" : "instance") as Scope }],
  });
  return handle.result;
}

/** A curtain wall's field has its panel under the key ``panel:col:row:panel_asset``; the same two numbers go with the command, so only that field changes. */
function fieldOf(row: PropRow): { col?: number; row?: number } {
  const m = /^panel:(\d+):(\d+):/.exec(String(row.key ?? ""));
  return m ? { col: Number(m[1]), row: Number(m[2]) } : {};
}

/** Browse for a .sgeo file, check it, show it, and only then change the project. */
async function choose(store: Store, p: Properties, row: PropRow, mode: "browse" | "replace"): Promise<void> {
  pickFile(".sgeo", async (file) => {
    const data = await store.readFile(file);
    if (!data) return;
    let info: PreviewReply;
    try { info = await store.api.post<PreviewReply>("/panel/inspect", { data, name: file.name }); }
    catch (e) { toast(`${file.name} could not be checked: ${e instanceof Error ? e.message : String(e)}`, { kind: "error" }); return; }
    if (!info.valid) { toast(`${file.name} cannot be used as a panel. ${info.error ?? ""}${info.hint ? ` ${info.hint}` : ""}`.trim(), { kind: "error" }); return; }
    const typeName = String(p.title ?? "") || null;
    const scope = await confirmPanel(info, file.name, mode, typeName);
    if (!scope) return;                                                              // cancelled: nothing was sent
    const asset = row.panel?.id;
    const done = mode === "replace" && asset
      ? await store.run("model.replace_panel_asset", { asset, data, name: file.name })
      : await store.run("model.set_panel_asset", { ids: targets(store, p), data, name: file.name, scope, ...fieldOf(row) });
    if (done) {
      const r = done.result as { skipped?: string[] } | undefined;
      if (r?.skipped?.length) toast(`${r.skipped.length} element${r.skipped.length === 1 ? " of the same type has" : "s of the same type have"} a panel of their own and ${r.skipped.length === 1 ? "was" : "were"} left as they were.`, { kind: "info" });
    }
  });
}

/** Replace, remove and browse buttons, with what the panel is. */
export function panelRow(store: Store, p: Properties, row: PropRow, label: HTMLElement): HTMLElement {
  const state = row.panel?.state ?? "generated";
  const asset = row.panel?.asset;
  const text = state === "asset" && asset ? `${asset.name} · revision ${asset.revision} · ${asset.size_mm.map((c) => Math.round(c)).join(" × ")} mm` : STATE_TEXT[state] ?? "";
  const button = (name: string, tip: string, run: () => void, kind = ""): HTMLElement =>
    h("button", { type: "button", class: `tool-inline${kind ? ` ${kind}` : ""}`, text: name, attrs: { title: tip, "aria-label": `${name}: ${tip}` }, on: { click: run } });
  const buttons = [
    button(state === "generated" ? "Browse…" : "Choose another…", "Pick a .sgeo file for the panel of this leaf", () => { void choose(store, p, row, "browse"); }),
    ...(state !== "generated" && row.panel?.id ? [button("Replace everywhere…", "Replace the content of this panel wherever it is used, keeping its identity", () => { void choose(store, p, row, "replace"); })] : []),
    ...(state !== "generated" ? [button("Remove", "Go back to the generated panel", () => {
      void (async () => {
        if (await confirmDialog({ title: "Remove the panel geometry", message: "The leaf goes back to the generated panel. You can undo this.", confirmLabel: "Remove" }))
          await store.run("model.set_panel_asset", { ids: targets(store, p), asset: null, ...fieldOf(row) });
      })();
    }, "remove")] : []),
  ];
  return h("div", { class: "prop-row panel-row" }, label,
    h("div", { class: "panel-field" }, h("div", { class: "value", text, attrs: { "aria-live": "polite" } }), h("div", { class: "with-unit" }, ...buttons), asset?.warnings?.length ? h("div", { class: "note", text: asset.warnings.join(" ") }) : null));
}

/** Four numbers: left, bottom, right, top of the glazing of a custom panel, in mm from the leaf centre. Empty means "not confirmed". */
export function rectRow(store: Store, p: Properties, row: PropRow, label: HTMLElement, commit: (key: string, value: unknown) => Promise<void>): HTMLElement {
  const key = row.key as string;
  const cur = Array.isArray(row.value) ? (row.value as number[]) : null;
  const names = ["left", "bottom", "right", "top"];
  const inputs = names.map((n, i) => h("input", { type: "text", value: cur ? String(cur[i] ?? "") : "", placeholder: n, attrs: { inputmode: "decimal", "aria-label": `Glazing ${n} (mm)`, size: 6 } }) as HTMLInputElement);
  const apply = (): void => {
    const raw = inputs.map((i) => i.value.trim());
    if (raw.every((v) => v === "")) { void commit(key, null); return; }
    const nums = raw.map((v) => Number(v.replace(",", ".")));
    if (nums.some((v) => v === undefined || !Number.isFinite(v)) || raw.some((v) => v === "")) { toast("Enter all four numbers (left, bottom, right, top) in mm, or clear all four.", { kind: "error" }); void store.refresh(); return; }
    if ((nums[0] ?? 0) >= (nums[2] ?? 0) || (nums[1] ?? 0) >= (nums[3] ?? 0)) { toast("Left must be less than right, and bottom less than top.", { kind: "error" }); void store.refresh(); return; }
    void commit(key, nums);
  };
  for (const i of inputs) i.addEventListener("change", apply);
  return h("div", { class: "prop-row" }, label, h("div", { class: "rect-field" }, h("div", { class: "with-unit" }, ...inputs, h("span", { class: "unit", text: "mm" })), row.note ? h("div", { class: "note", text: row.note }) : null));
}


/** The "Handle file" row: browse for a .sgeo handle (checked by the server first, then fitted), or take the handle off. A curtain wall's field has its key as
 *  ``panel:col:row:handle_asset``; the same two numbers go with the command so the handle is fitted to that field. */
export function handleRow(store: Store, p: Properties, row: PropRow, label: HTMLElement): HTMLElement {
  const asset = row.panel?.asset;
  const text = String(row.text ?? "") || (asset ? `${asset.name} · ${asset.size_mm.map((c) => Math.round(c)).join(" × ")} mm` : "No file chosen");
  const cell = /^panel:(\d+):(\d+):/.exec(String(row.key ?? ""));
  const where = cell ? { col: Number(cell[1]), row: Number(cell[2]) } : {};
  const button = (name: string, tip: string, run: () => void, kind = ""): HTMLElement =>
    h("button", { type: "button", class: `tool-inline${kind ? ` ${kind}` : ""}`, text: name, attrs: { title: tip, "aria-label": `${name}: ${tip}` }, on: { click: run } });
  const browse = (): void => {
    pickFile(".sgeo", async (file) => {
      const data = await store.readFile(file);
      if (!data) return;
      let info: PreviewReply;
      try { info = await store.api.post<PreviewReply>("/handle/inspect", { data, name: file.name }); }
      catch (e) { toast(`${file.name} could not be checked: ${e instanceof Error ? e.message : String(e)}`, { kind: "error" }); return; }
      if (!info.valid) { toast(`${file.name} cannot be used as a handle. ${info.error ?? ""}${info.hint ? ` ${info.hint}` : ""}`.trim(), { kind: "error" }); return; }
      if (info.warnings?.length) toast(info.warnings.join(" "), { kind: "info" });
      await store.run("model.add_handle", { ids: targets(store, p), data, name: file.name, ...where });
    });
  };
  const buttons = [
    button(asset ? "Choose another…" : "Browse…", "Pick a .sgeo file for the handle: its origin is where it is fitted, +z points out of the leaf, +x is the way a lever points", browse),
    ...(asset ? [button("Remove", "Take the handle off", () => { void store.run("model.remove_handle", { ids: targets(store, p), ...where }); }, "remove")] : []),
  ];
  return h("div", { class: "prop-row panel-row" }, label,
    h("div", { class: "panel-field" }, h("div", { class: "value", text, attrs: { "aria-live": "polite" } }), h("div", { class: "with-unit" }, ...buttons), asset?.warnings?.length ? h("div", { class: "note", text: asset.warnings.join(" ") }) : null));
}
