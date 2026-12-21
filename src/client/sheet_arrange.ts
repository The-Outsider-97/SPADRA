/** Smart Arrange on the sheet: a panel that asks the server for a plan (nothing is changed), shows where each viewport would go on the sheet itself, says what cannot be
 *  placed and why, offers the changes that would make it fit, and only on Apply moves the viewports. Undo and Redo are the project's own. */
import { h, replace } from "../../../tools/web/src/dom.js";
import { toast } from "../../../tools/web/src/ui.js";
import type { Store } from "./store.js";
import type { Rect4, SheetData } from "./types.js";

export interface Placement { id: string; name: string; kind: string; from: [number, number]; to: [number, number]; rect: Rect4; width: number; height: number; moved: boolean; locked: boolean }
export interface Conflict { viewport: string; name: string; kind: string; width_mm: number; height_mm: number; reason: string; blocked_by: string[]; competing: string[] }
export type Resolution =
  | { kind: "larger_paper"; paper: string; message: string }
  | { kind: "smaller_scale"; viewport: string; name: string; scale: string; message: string }
  | { kind: "unlock"; viewports: string[]; message: string }
  | { kind: "other_sheet"; viewports: string[]; message: string };
export interface ProblemFound { kind: string; viewport: string; name: string; message: string }
export interface ArrangePlan {
  sheet: string; strategy: string; used: string; ok: boolean; message: string; digest: string; paper: string; notes: string[]; undrawn: string[];
  placements: Placement[]; moved: string[]; kept: string[]; conflicts: Conflict[]; resolutions: Resolution[]; problems: ProblemFound[]; remaining?: ProblemFound[];
  reserved: Array<{ name: string; rect: Rect4 }>; area: Rect4; spacing: { horizontal: number; vertical: number }; total_movement_mm?: number;
}

export const STRATEGIES: Array<{ id: string; label: string; note: string }> = [
  { id: "automatic", label: "Automatic", note: "Moves only what is in conflict, keeping the rest where you put it; falls back to a tidier layout when that is not enough." },
  { id: "grid", label: "Grid", note: "Lines the viewports up in rows and columns." },
  { id: "compact", label: "Compact", note: "Packs them as closely as the spacing allows." },
  { id: "hierarchy", label: "By view type", note: "Plans by level, then elevations, sections, other views, 3D, pictures, schedules and reports." },
  { id: "selection", label: "Selected viewports only", note: "Arranges only the viewports you selected; every other one stays where it is." },
];

/** What the panel needs from the sheet view. */
export interface ArrangeHost {
  readonly ui: HTMLElement;
  /** The viewports selected on the sheet (not the sheet-name element). */
  selectedViewports(): string[];
  select(ids: string[]): void;
  /** Show the planned positions on the sheet; null clears them. */
  setPlan(plan: ArrangePlan | null): void;
  sheet(): SheetData | null;
}

const SPACING_KEY = "spadra.arrangeSpacing";
function savedSpacing(): [number, number] {
  try {
    const raw = JSON.parse(window.localStorage.getItem(SPACING_KEY) ?? "null") as unknown;
    if (Array.isArray(raw) && raw.length === 2 && raw.every((n) => typeof n === "number" && n >= 0 && n <= 100)) return [raw[0] as number, raw[1] as number];
  } catch { /* storage unavailable: the default applies */ }
  return [8, 8];
}

export class ArrangePanel {
  private readonly el: HTMLElement;
  private readonly strategy: HTMLSelectElement;
  private readonly hgap: HTMLInputElement;
  private readonly vgap: HTMLInputElement;
  private readonly note: HTMLElement;
  private readonly status: HTMLElement;
  private readonly details: HTMLElement;
  private readonly apply: HTMLButtonElement;
  private plan: ArrangePlan | null = null;
  private serial = 0;
  private closed = false;

  constructor(private readonly host: ArrangeHost, private readonly store: Store, private readonly sheetId: string, first?: string) {
    const [hg, vg] = savedSpacing();
    const chosen = host.selectedViewports();
    this.strategy = h("select", { attrs: { "aria-label": "Arrangement" } }, STRATEGIES.map((st) => h("option", { value: st.id, text: st.label, disabled: st.id === "selection" && !chosen.length }))) as HTMLSelectElement;
    this.strategy.value = first && (first !== "selection" || chosen.length) ? first : chosen.length > 0 && chosen.length < (host.sheet()?.viewports.length ?? 0) ? "selection" : "automatic";
    const number = (value: number, label: string): HTMLInputElement => h("input", { type: "number", value: String(value), attrs: { min: "0", max: "100", step: "1", "aria-label": label }, css: { width: "4.5rem" } }) as HTMLInputElement;
    this.hgap = number(hg, "Horizontal spacing in millimetres");
    this.vgap = number(vg, "Vertical spacing in millimetres");
    this.note = h("p", { class: "muted small" });
    this.status = h("p", { attrs: { role: "status" } });
    this.details = h("div", {});
    this.apply = h("button", { class: "btn primary", type: "button", text: "Apply", disabled: true, on: { click: () => { void this.commit(); } } }) as HTMLButtonElement;
    for (const control of [this.strategy, this.hgap, this.vgap]) control.addEventListener("change", () => { this.remember(); void this.preview(); });
    this.el = h("section", { class: "sheet-panel", attrs: { role: "dialog", "aria-label": "Arrange the sheet" } },
      h("header", {}, h("strong", { text: "Arrange sheet" }), h("button", { class: "iconbtn tiny", type: "button", attrs: { "aria-label": "Cancel arrange" }, text: "×", on: { click: () => this.close() } })),
      h("label", {}, h("span", { text: "Arrangement" }), this.strategy), this.note,
      h("div", { class: "row" }, h("label", {}, h("span", { text: "Space between, horizontal (mm)" }), this.hgap), h("label", {}, h("span", { text: "vertical (mm)" }), this.vgap)),
      h("p", { class: "muted small", text: "Scales, rotations and contents never change, locked viewports stay where they are, and nothing moves to another sheet. This is a preview: nothing moves until you press Apply." }),
      this.status, this.details,
      h("footer", {}, this.apply, h("button", { class: "btn", type: "button", text: "Cancel", on: { click: () => this.close() } })));
    host.ui.appendChild(this.el);
    void this.preview();
  }

  private remember(): void {
    try { window.localStorage.setItem(SPACING_KEY, JSON.stringify(this.spacing())); } catch { /* not kept; the next panel starts from the default */ }
  }

  private spacing(): [number, number] {
    const clamp = (v: string): number => { const n = Number(v); return Number.isFinite(n) ? Math.min(100, Math.max(0, n)) : 8; };
    return [clamp(this.hgap.value), clamp(this.vgap.value)];
  }

  private request(): Record<string, unknown> {
    const strategy = this.strategy.value;
    return { strategy, spacing: this.spacing(), ...(strategy === "selection" ? { selection: this.host.selectedViewports() } : {}) };
  }

  /** The sheet changed (or the person changed a control): plan again. */
  refresh(): void { if (!this.closed) void this.preview(); }

  private async preview(): Promise<void> {
    const mine = ++this.serial;
    this.note.textContent = STRATEGIES.find((st) => st.id === this.strategy.value)?.note ?? "";
    this.apply.disabled = true;
    const plan = await this.store.guard(() => this.store.api.post<ArrangePlan>(`/sheet/${this.sheetId}/arrange/preview`, this.request()), "Planning the layout");
    if (this.closed || mine !== this.serial) return;
    this.plan = plan;
    this.host.setPlan(plan);
    if (!plan) { this.status.textContent = "The layout could not be planned."; replace(this.details); return; }
    this.status.textContent = plan.ok ? plan.message + (plan.total_movement_mm ? `, ${plan.total_movement_mm} mm in all.` : ".") : plan.message;
    this.status.className = plan.ok ? "" : "warn";
    this.apply.disabled = !plan.ok || plan.moved.length === 0;
    replace(this.details, ...this.explain(plan));
  }

  private explain(plan: ArrangePlan): HTMLElement[] {
    const out: HTMLElement[] = [];
    if (plan.notes.length) out.push(h("ul", { class: "small muted" }, plan.notes.map((n) => h("li", { text: n }))));
    if (plan.undrawn.length) out.push(h("p", { class: "small muted", text: `Not placed on the sheet, so not arranged: ${plan.undrawn.join(", ")}.` }));
    if (plan.remaining?.length) out.push(h("div", {}, h("p", { class: "small", text: "Still to look at after this (locked or untouched viewports):" }), h("ul", { class: "small" }, plan.remaining.slice(0, 8).map((m) => h("li", { text: m.message })))));
    if (plan.conflicts.length) {
      out.push(h("div", {}, h("p", { class: "small", text: "These cannot be placed:" }), h("ul", { class: "small" }, plan.conflicts.map((c) =>
        h("li", {}, h("strong", { text: c.name }), ` (${c.width_mm} × ${c.height_mm} mm): ${c.reason}.${c.blocked_by.length ? ` In the way: ${c.blocked_by.join(", ")}.` : ""}`,
          " ", h("button", { class: "textbtn", type: "button", text: "Show", on: { click: () => this.host.select([c.viewport]) } }))))));
    }
    if (plan.resolutions.length) {
      out.push(h("div", {}, h("p", { class: "small", text: "Ways to make it fit (each is your decision, nothing is changed until you choose):" }), h("ul", { class: "small" }, plan.resolutions.map((r) =>
        h("li", {}, r.message, " ", this.resolution(r))))));
    }
    return out;
  }

  private resolution(r: Resolution): HTMLElement | null {
    const run = (label: string, work: () => Promise<boolean>): HTMLElement => h("button", { class: "textbtn", type: "button", text: label, on: { click: () => { void work().then((ok) => { if (ok) this.refresh(); }); } } });
    switch (r.kind) {
      case "larger_paper": return run(`Use ${r.paper}`, async () => !!(await this.store.run("sheet.set", { id: this.sheetId, key: "paper", value: r.paper })));
      case "smaller_scale": return run(`Set ${r.name} to ${r.scale}`, async () => !!(await this.store.run("sheet.set_viewport", { id: this.sheetId, viewport: r.viewport, key: "scale", value: r.scale })));
      case "unlock": return run("Unlock them", async () => {
        for (const id of r.viewports) if (!(await this.store.run("sheet.set_viewport", { id: this.sheetId, viewport: id, key: "locked", value: false }))) return false;
        return true;
      });
      case "other_sheet": return run("Select them", async () => { this.host.select(r.viewports); return false; });
    }
  }

  private async commit(): Promise<void> {
    const plan = this.plan;
    if (!plan || !plan.ok) return;
    this.apply.disabled = true;
    const done = await this.store.run("sheet.arrange", { id: this.sheetId, ...this.request(), plan_digest: plan.digest });
    if (!done) { this.refresh(); return; }
    this.close();
    toast(`${plan.moved.length} viewport(s) arranged. Nothing else changed.`, { kind: "ok", action: { label: "Undo", run: () => { void this.store.undo(); } } });
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.host.setPlan(null);
    this.el.remove();
  }
}
