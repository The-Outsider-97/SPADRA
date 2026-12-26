/** Printing and exporting several sheets: choose them (checkboxes, a saved set, the active sheet, all), put them in order (drag a row, or the arrow buttons), see each
 *  one as it will be drawn and the page it gets, and print them through the browser or export them as one PDF or one PDF each.
 *
 *  The drawing of every sheet is made here by the same painter as the sheet on screen (``sheetSvgText``), uploaded to the server and turned into PDF there, as vectors, from
 *  that very drawing; what the server adds is the page (size and orientation of each sheet's own paper, or one chosen paper), the file names, the colour mode and the report
 *  of what was and was not written. */
import { h, replace } from "../../../tools/web/src/dom.js";
import { openDialog, promptDialog, saveBlob, toast, confirmDialog } from "../../../tools/web/src/ui.js";
import { flatten, type Store } from "./store.js";
import { SheetPainter, sheetSvgText } from "./sheet_paint.js";
import type { Job, SheetData, SheetSet } from "./types.js";
import type { SheetView } from "./sheet.js";

interface PlanSheet { id: string; number: string; name: string; revision: string; paper: string; orientation: string; width_mm: number; height_mm: number; page_width_mm: number; page_height_mm: number;
  scale_factor: number; offset_mm: [number, number]; problems: string[]; ok: boolean }
interface Plan { revision: number; options: Record<string, unknown>; sheets: PlanSheet[]; ok: boolean; notes: string[] }
interface Row extends PlanSheet { checked: boolean }
interface Outcome { id: string; number: string; name: string; status: "exported" | "failed"; warnings: string[]; error?: string }
interface ExportResult { sheets: Outcome[]; exported: number; failed: number; files: Array<{ name: string; bytes: number; sheets: string[] }>; stopped: boolean; written?: string[] | Record<string, unknown> }

interface Options { layout: "combined" | "individual"; colour_mode: "colour" | "greyscale" | "monochrome"; quality: "draft" | "standard" | "high" | "full"; fit_to: string; template: string;
  destination: "download" | "folder"; folder: string; overwrite: "rename" | "refuse" | "replace"; on_error: "continue" | "stop" }
const DEFAULTS: Options = { layout: "combined", colour_mode: "colour", quality: "standard", fit_to: "", template: "", destination: "download", folder: "", overwrite: "rename", on_error: "continue" };
const OPTIONS_KEY = "spadra.printOptions";
function loadOptions(): Options {
  try {
    const raw = JSON.parse(window.localStorage.getItem(OPTIONS_KEY) ?? "null") as Partial<Options> | null;
    if (raw && typeof raw === "object") return { ...DEFAULTS, ...raw, overwrite: raw.overwrite === "replace" ? "rename" : raw.overwrite ?? "rename" };          // replacing files is asked for each time
  } catch { /* storage unavailable: the defaults apply */ }
  return { ...DEFAULTS };
}

const select = <T extends string>(value: T, choices: Array<[T, string]>, label: string, on: (v: T) => void): HTMLSelectElement => {
  const el = h("select", { attrs: { "aria-label": label } }, choices.map(([v, text]) => h("option", { value: v, text, selected: v === value }))) as HTMLSelectElement;
  el.addEventListener("change", () => on(el.value as T));
  return el;
};
/** "A1 Landscape", once: a paper name usually says which way round it is; a custom size does not. */
const paperName = (r: Pick<PlanSheet, "paper" | "orientation">): string => (r.paper.toLowerCase().includes(r.orientation.toLowerCase()) ? r.paper : `${r.paper} ${r.orientation}`);
const field = (label: string, control: HTMLElement, hint?: string): HTMLElement => h("label", { class: "field" }, h("span", { text: label }), control, hint ? h("small", { class: "muted", text: hint }) : null);

/** Open the print and export dialog. ``active`` is the sheet on screen (it starts ticked). */
export async function printSheetsDialog(store: Store, view: SheetView, active?: string, initial?: string[]): Promise<void> {
  const nodes = flatten(store.tree).filter((n) => n.open?.kind === "sheet" && n.open.id);
  const ids = nodes.map((n) => n.open?.id ?? "");
  if (!ids.length) { toast("The project has no sheets to print.", { kind: "info" }); return; }
  const plan = await store.guard(() => store.api.post<Plan>("/print/plan", { sheets: ids, options: {} }), "Reading the sheets");
  if (!plan) return;
  const options = loadOptions();
  const start = new Set(initial?.length ? initial : active ? [active] : []);
  let rows: Row[] = plan.sheets.map((s) => ({ ...s, checked: start.has(s.id) }));
  let sets: SheetSet[] = (await store.guard(() => store.api.get<SheetData>(`/sheet/${active ?? ids[0]}`)))?.sets ?? [];
  let focus = (active && rows.find((r) => r.id === active)?.id) ?? rows[0]?.id ?? "";
  let working = false, aborted = false, job: Job | null = null;
  const painter = new SheetPainter();

  const list = h("ol", { class: "print-list", attrs: { "aria-label": "Sheets, in the order they are printed" } });
  const summary = h("p", { attrs: { role: "status" } });
  const preview = h("div", { class: "print-preview", attrs: { "aria-label": "Preview of the sheet as it is drawn" } });
  const pageInfo = h("p", { class: "muted small" });
  const notes = h("div", {});
  const progress = h("div", { class: "print-progress", hidden: true }, h("progress", { attrs: { max: "1", value: "0" } }), h("span", { class: "msg" }));
  const report = h("div", { class: "print-report", attrs: { role: "status" } });
  const setBox = h("select", { attrs: { "aria-label": "Saved set of sheets" } }) as HTMLSelectElement;

  const chosen = (): Row[] => rows.filter((r) => r.checked);
  const remember = (): void => { try { window.localStorage.setItem(OPTIONS_KEY, JSON.stringify({ ...options, overwrite: options.overwrite === "replace" ? "rename" : options.overwrite })); } catch { /* not kept */ } };
  const requestOptions = (): Record<string, unknown> => ({ layout: options.layout, colour_mode: options.colour_mode, quality: options.quality, destination: options.destination, overwrite: options.overwrite, on_error: options.on_error,
    ...(options.fit_to ? { fit_to: options.fit_to } : {}), ...(options.template.trim() ? { template: options.template.trim() } : {}), ...(options.destination === "folder" && options.folder.trim() ? { folder: options.folder.trim() } : {}),
    ...(options.overwrite === "replace" ? { confirm_replace: true } : {}) });

  // ------------------------------------------------------------------------------------------------------------------------------ the list
  const move = (id: string, to: number): void => {
    const from = rows.findIndex((r) => r.id === id);
    if (from < 0 || to < 0 || to >= rows.length || from === to) return;
    const [row] = rows.splice(from, 1);
    if (row) rows.splice(to, 0, row);
    drawList();
  };
  let dragging: string | null = null;
  const drawList = (): void => {
    list.replaceChildren(...rows.map((r, i) => {
      const box = h("input", { type: "checkbox", checked: r.checked, attrs: { "aria-label": `Include sheet ${r.number} ${r.name}` }, on: { change: (e: Event) => { r.checked = (e.target as HTMLInputElement).checked; drawSummary(); } } });
      const li = h("li", { class: r.id === focus ? "focus" : "", attrs: { draggable: "true", "data-sheet": r.id } },
        box,
        h("button", { class: "textbtn name", type: "button", attrs: { title: "Show this sheet in the preview" }, on: { click: () => { focus = r.id; drawList(); void drawPreview(); } } },
          h("strong", { text: r.number || "–" }), " ", h("span", { text: r.name || "Untitled" })),
        h("span", { class: "muted small", text: paperName(r) }),
        r.ok ? h("span", { class: "muted small", data: { status: r.id }, text: r.checked ? `#${rows.filter((x) => x.checked).indexOf(r) + 1}` : "not selected" }) : h("span", { class: "warn small", text: r.problems[0] ?? "Cannot be exported", attrs: { title: r.problems.join("\n") } }),
        h("button", { class: "iconbtn tiny", type: "button", text: "↑", disabled: i === 0, attrs: { "aria-label": `Move sheet ${r.number} up` }, on: { click: () => move(r.id, i - 1) } }),
        h("button", { class: "iconbtn tiny", type: "button", text: "↓", disabled: i === rows.length - 1, attrs: { "aria-label": `Move sheet ${r.number} down` }, on: { click: () => move(r.id, i + 1) } }));
      li.addEventListener("dragstart", (e) => { dragging = r.id; e.dataTransfer?.setData("text/plain", r.id); if (e.dataTransfer) e.dataTransfer.effectAllowed = "move"; });
      li.addEventListener("dragover", (e) => { if (dragging) { e.preventDefault(); li.classList.add("over"); } });
      li.addEventListener("dragleave", () => li.classList.remove("over"));
      li.addEventListener("drop", (e) => { e.preventDefault(); if (dragging) move(dragging, i); dragging = null; });
      li.addEventListener("dragend", () => { dragging = null; });
      return li;
    }));
    drawSummary();
  };

  const drawSummary = (): void => {
    const picked = chosen();
    summary.textContent = picked.length ? `${picked.length} of ${rows.length} sheets selected, in the order shown.` : "Tick the sheets to print or export.";
    const bad = picked.filter((r) => !r.ok);
    replace(notes, bad.length ? h("p", { class: "warn small", text: `${bad.length} selected sheet(s) cannot be exported: ${bad.map((r) => `${r.number} (${r.problems[0] ?? "see the list"})`).join("; ")}. ${options.on_error === "stop" ? "The export stops at the first one." : "The others are still written, and the report names these."}` }) : null);
    list.querySelectorAll<HTMLElement>("[data-status]").forEach((tag) => { const r = rows.find((x) => x.id === tag.dataset["status"]); if (r) tag.textContent = r.checked ? `#${picked.indexOf(r) + 1}` : "not selected"; });
  };

  const drawPreview = async (): Promise<void> => {
    const row = rows.find((r) => r.id === focus);
    if (!row) { replace(preview); return; }
    const data = await store.guard(() => store.api.get<SheetData>(`/sheet/${row.id}`), "Reading the sheet");
    if (!data || focus !== row.id) return;
    const svg = painter.paint(data, { print: true });
    for (const [k, v] of Object.entries({ width: "100%", height: "auto", display: "block", "max-height": "18rem" })) svg.style.setProperty(k, v);
    replace(preview, svg);
    const fit = row.scale_factor !== 1 ? `, placed at ${(row.scale_factor * 100).toFixed(1)} % on ${row.page_width_mm.toFixed(0)} × ${row.page_height_mm.toFixed(0)} mm` : "";
    pageInfo.textContent = `Sheet ${row.number}: ${paperName(row)} (${row.width_mm.toFixed(0)} × ${row.height_mm.toFixed(0)} mm)${fit}.`;
  };

  /** The page of each sheet depends on the paper chosen (``fit_to``), so the plan is read again when it changes. */
  const replan = async (): Promise<void> => {
    const next = await store.guard(() => store.api.post<Plan>("/print/plan", { sheets: rows.map((r) => r.id), options: { fit_to: options.fit_to || undefined } }), "Planning the pages");
    if (!next) return;
    rows = rows.map((r) => ({ ...(next.sheets.find((s) => s.id === r.id) ?? r), checked: r.checked }));
    replace(notes);
    drawList();
    void drawPreview();
    if (next.notes.length) toast(next.notes.join(" "), { kind: "info" });
  };

  // ------------------------------------------------------------------------------------------------------------------------- saved sets
  const drawSets = (): void => {
    setBox.replaceChildren(h("option", { value: "", text: sets.length ? "Saved sets…" : "No saved sets" }), ...sets.map((g) => h("option", { value: g.id, text: `${g.name} (${g.sheets.length})` })));
  };
  const refreshSets = async (): Promise<void> => { sets = (await store.guard(() => store.api.get<SheetData>(`/sheet/${rows[0]?.id ?? ids[0]}`)))?.sets ?? sets; drawSets(); };
  setBox.addEventListener("change", () => {
    const g = sets.find((x) => x.id === setBox.value);
    if (!g) return;
    const inSet = g.sheets.map((id) => rows.find((r) => r.id === id)).filter((r): r is Row => !!r);
    const rest = rows.filter((r) => !g.sheets.includes(r.id));
    for (const r of rows) r.checked = g.sheets.includes(r.id);
    rows = [...inSet, ...rest];
    drawList();
  });
  const saveSet = async (replaceCurrent: boolean): Promise<void> => {
    const picked = chosen();
    if (!picked.length) { toast("Tick the sheets that belong in the set first.", { kind: "info" }); return; }
    const current = sets.find((g) => g.id === setBox.value);
    const name = replaceCurrent && current ? current.name : await promptDialog({ title: "Save set of sheets", label: "Name of the set", value: "", confirmLabel: "Save", maxLength: 80 });
    if (!name) return;
    const done = await store.run("sheet.save_set", { name, sheets: picked.map((r) => r.id), ...(replaceCurrent && current ? { id: current.id } : {}) });
    if (done) { await refreshSets(); toast(`The set “${name}” is saved with the project.`, { kind: "ok" }); }
  };
  const deleteSet = async (): Promise<void> => {
    const current = sets.find((g) => g.id === setBox.value);
    if (!current) { toast("Choose a saved set to delete.", { kind: "info" }); return; }
    if (!(await confirmDialog({ title: "Delete set", message: `Delete the set “${current.name}”? The sheets in it are not deleted.`, confirmLabel: "Delete", danger: true }))) return;
    if (await store.run("sheet.delete_set", { set: current.id })) await refreshSets();
  };

  // --------------------------------------------------------------------------------------------------------------------------- options
  const folderField = field("Folder name", h("input", { type: "text", value: options.folder, placeholder: "e.g. Issue 01", attrs: { maxlength: "80", "aria-label": "Folder name" }, on: { input: (e: Event) => { options.folder = (e.target as HTMLInputElement).value; remember(); } } }),
    "Created inside SPADRA's exports folder");
  const overwriteField = field("If a file already exists", select(options.overwrite, [["rename", "Keep both (use a free name)"], ["refuse", "Do not write it (report it)"], ["replace", "Replace it"]], "If a file already exists", (v) => { options.overwrite = v; remember(); }));
  const syncDestination = (): void => { folderField.hidden = options.destination !== "folder"; overwriteField.hidden = options.destination !== "folder"; };
  const optionsBox = h("div", { class: "print-options" },
    field("Output", select(options.layout, [["combined", "One PDF with every sheet"], ["individual", "One PDF per sheet"]], "Output", (v) => { options.layout = v; remember(); })),
    field("Colour", select(options.colour_mode, [["colour", "Colour"], ["greyscale", "Greyscale"], ["monochrome", "Black and white"]], "Colour", (v) => { options.colour_mode = v; remember(); }), "Colour mode applies to the PDF export"),
    field("Quality of pictures", select(options.quality, [["draft", "Draft (100 dpi)"], ["standard", "Standard (200 dpi)"], ["high", "High (300 dpi)"], ["full", "Full (as stored)"]], "Quality", (v) => { options.quality = v; remember(); }), "Drawings stay vectors; only pictures are reduced"),
    field("Paper", select(options.fit_to, [["", "Each sheet's own paper (full size)"], ["A4", "Place on A4"], ["A3", "Place on A3"], ["A2", "Place on A2"], ["A1", "Place on A1"], ["A0", "Place on A0"]], "Paper", (v) => { options.fit_to = v; remember(); void replan(); }),
      "Placing on another paper scales the sheet; the printed drawing scales then no longer hold"),
    field("File names", h("input", { type: "text", value: options.template, placeholder: "{number} {name}", attrs: { maxlength: "120", "aria-label": "File name pattern" }, on: { input: (e: Event) => { options.template = (e.target as HTMLInputElement).value; remember(); } } }),
      "May use {number} {name} {revision} {project} {project_number} {paper} {index} {date}"),
    field("Save to", select(options.destination, [["download", "Download from the browser"], ["folder", "A folder in SPADRA's exports folder"]], "Save to", (v) => { options.destination = v; remember(); syncDestination(); })),
    folderField, overwriteField,
    field("If a sheet fails", select(options.on_error, [["continue", "Write the others and report it"], ["stop", "Stop at the first failure"]], "If a sheet fails", (v) => { options.on_error = v; remember(); drawSummary(); })));
  syncDestination();

  const quick = h("div", { class: "row" },
    h("button", { class: "textbtn", type: "button", text: "This sheet", on: { click: () => { for (const r of rows) r.checked = r.id === active; drawList(); } } }),
    h("button", { class: "textbtn", type: "button", text: "All sheets", on: { click: () => { for (const r of rows) r.checked = true; drawList(); } } }),
    h("button", { class: "textbtn", type: "button", text: "None", on: { click: () => { for (const r of rows) r.checked = false; drawList(); } } }),
    setBox,
    h("button", { class: "textbtn", type: "button", text: "Save as set…", on: { click: () => { void saveSet(false); } } }),
    h("button", { class: "textbtn", type: "button", text: "Update set", on: { click: () => { void saveSet(true); } } }),
    h("button", { class: "textbtn", type: "button", text: "Delete set", on: { click: () => { void deleteSet(); } } }));

  const body = h("div", { class: "print-dialog" }, quick, summary, list, notes,
    h("div", { class: "print-side" }, preview, pageInfo), optionsBox, progress, report);
  drawSets(); drawList(); void drawPreview();

  // ------------------------------------------------------------------------------------------------------------------------------ printing
  /** Print through the browser: every selected sheet on a page of its own paper's size, in the order chosen. (Colour, the file and the printer are the print dialog's.) */
  const printBrowser = async (): Promise<void> => {
    const picked = chosen();
    if (!picked.length) { toast("Tick at least one sheet.", { kind: "info" }); return; }
    working = true;
    const host = h("div", { class: "print-batch", attrs: { "aria-hidden": "true" } });
    const sheetCss = new CSSStyleSheet();
    const rules: string[] = [];
    try {
      for (const [i, r] of picked.entries()) {
        if (!r.ok) throw new Error(`Sheet ${r.number} cannot be printed: ${r.problems[0] ?? "see the list"}`);
        const data = await store.api.get<SheetData>(`/sheet/${r.id}`);
        const doc = new DOMParser().parseFromString(sheetSvgText(data, painter), "image/svg+xml");
        const svg = document.importNode(doc.documentElement, true);
        const page = h("div", { class: `print-page pb-${i}` }, svg);
        host.appendChild(page);
        rules.push(`@page pg${i} { size: ${data.width}mm ${data.height}mm; margin: 0; } .print-batch .pb-${i} { page: pg${i}; width: ${data.width}mm; height: ${data.height}mm; ${i < picked.length - 1 ? "break-after: page;" : ""} }`);
      }
    } catch (error) {
      working = false;
      toast(error instanceof Error ? error.message : "The sheets could not be prepared for printing.", { kind: "error" });
      return;
    }
    sheetCss.replaceSync(rules.join("\n"));
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheetCss];
    document.body.appendChild(host);
    const done = (): void => { host.remove(); document.adoptedStyleSheets = document.adoptedStyleSheets.filter((x) => x !== sheetCss); window.removeEventListener("afterprint", done); working = false; };
    window.addEventListener("afterprint", done);
    window.print();
  };

  // ------------------------------------------------------------------------------------------------------------------------------ exporting
  const busy = (on: boolean): void => {
    working = on;
    for (const el of body.querySelectorAll<HTMLInputElement | HTMLSelectElement | HTMLButtonElement>("input, select, button")) el.disabled = on && !el.classList.contains("keep");
    progress.hidden = !on;
  };
  const say = (text: string, value?: number): void => {
    const bar = progress.querySelector("progress");
    if (bar && value !== undefined) bar.value = value;
    const msg = progress.querySelector(".msg");
    if (msg) msg.textContent = text;
  };
  const cancel = h("button", { class: "btn keep", type: "button", text: "Cancel the export", on: { click: () => { aborted = true; if (job) void store.cancelJob(job.id); say("Cancelling…"); } } });
  progress.appendChild(cancel);

  const showReport = (result: ExportResult, written: string[] | null): void => {
    const failed = result.sheets.filter((s) => s.status === "failed");
    replace(report,
      h("p", { class: failed.length ? "warn" : "", text: `${result.exported} of ${result.sheets.length} sheet(s) exported${failed.length ? `, ${failed.length} failed` : ""}${result.stopped ? "; the export stopped at the first failure" : ""}.` }),
      result.files.length ? h("ul", { class: "small" }, result.files.map((f) => h("li", { text: `${f.name} (${(f.bytes / 1024).toFixed(0)} KB, ${f.sheets.length} sheet${f.sheets.length === 1 ? "" : "s"})` }))) : null,
      written?.length ? h("p", { class: "small", text: `Written to the exports folder: ${written.join(", ")}` }) : null,
      h("ul", { class: "small" }, result.sheets.map((s) => h("li", { class: s.status === "failed" ? "warn" : "" }, h("strong", { text: `${s.number} ${s.name}` }), s.status === "failed" ? ` — not written: ${s.error ?? "unknown reason"}` : " — written", ...s.warnings.map((w) => h("div", { class: "muted", text: `Note: ${w}` }))))));
  };

  const exportPdf = async (): Promise<void> => {
    const picked = chosen();
    if (working) return;
    if (!picked.length) { toast("Tick at least one sheet.", { kind: "info" }); return; }
    if (options.destination === "folder" && !options.folder.trim()) { toast("Name the folder the files go in.", { kind: "info" }); return; }
    if (options.overwrite === "replace" && options.destination === "folder"
      && !(await confirmDialog({ title: "Replace files", message: "Files with the same names in that folder will be replaced.", detail: "They cannot be brought back from here.", confirmLabel: "Replace", danger: true }))) return;
    aborted = false; job = null; replace(report);
    busy(true);
    let session = "";
    try {
      say("Checking the sheets", 0.02);
      const opened = await store.guard(() => store.api.post<{ session: string; revision: number; plan: Plan }>("/print/session", { sheets: picked.map((r) => r.id), options: requestOptions() }), "Preparing the export");
      if (!opened) return;
      session = opened.session;
      for (const [i, r] of picked.entries()) {                                   // a sheet that cannot be exported is reported by the server; its drawing is not needed
        if (aborted) return;
        if (!r.ok) continue;
        say(`Drawing sheet ${r.number} (${i + 1} of ${picked.length})`, 0.05 + 0.4 * (i / picked.length));
        const data = await store.api.get<SheetData>(`/sheet/${r.id}`);
        if (data.revision_number !== opened.revision) { toast("The project changed while the sheets were being prepared. Start the export again.", { kind: "error" }); return; }
        await store.api.post(`/print/session/${session}/sheet/${r.id}`, { svg: sheetSvgText(data, painter) });
      }
      if (aborted) return;
      say("Writing the PDF", 0.5);
      job = await store.startJob("export.sheets", { session });
      session = "";                                                              // the job owns it now
      if (!job) return;
      const timer = window.setInterval(() => { const j = store.jobs.find((x) => x.id === job?.id); if (j) say(j.message, 0.5 + 0.5 * j.progress); }, 200);
      const end = await store.waitFor(job).finally(() => window.clearInterval(timer));
      if (end.status === "cancelled") { toast("The export was cancelled. Nothing was written.", { kind: "info" }); return; }
      if (end.status !== "done") return;                                          // waitFor already said why
      const result = end.result as unknown as ExportResult;
      const written = Array.isArray(result.written) ? (result.written as unknown as string[]) : null;
      if (options.destination === "download" && end.hasFile) {
        const file = await store.api.download(`/jobs/${end.id}/file`);
        saveBlob(file.blob, file.filename);
      }
      showReport(result, written);
      toast(result.failed ? `${result.exported} sheet(s) exported, ${result.failed} failed. See the report.` : `${result.exported} sheet(s) exported.`, { kind: result.failed ? "error" : "ok" });
    } catch (error) {
      toast(error instanceof Error ? error.message : "The export failed.", { kind: "error" });
    } finally {
      if (session) void store.api.post(`/print/session/${session}/discard`, {}).catch(() => undefined);
      busy(false);
      job = null;
    }
  };

  const handle = openDialog({
    title: "Print or export sheets", eyebrow: "Sheets", size: "wide", body, cancelLabel: "Close",
    actions: [
      { label: "Print…", kind: "plain", run: () => { void printBrowser(); return undefined; } },
      { label: "Export PDF", kind: "primary", run: () => { void exportPdf(); return undefined; } },
    ],
  });
  void handle.result.then(() => { aborted = true; if (job) void store.cancelJob(job.id); });
}
