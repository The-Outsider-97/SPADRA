/** Associative dimensions on a floor plan: what the server says about each dimension (what it is tied to, whether it drives the model, which reference stays
 *  still), the picking of what a new point attaches to (Tab cycles the candidates), the inline editor that types a new value over a dimension, and the small
 *  pure helpers the plan drawing uses (where a dimension's figure sits, what each marker means). Everything that changes the project is a command. */
import { h } from "../../../tools/web/src/dom.js";
import { toast } from "../../../tools/web/src/ui.js";
import type { Store } from "./store.js";
import type { Pt } from "./types.js";

export type DimKind = "editable" | "driving" | "reference" | "independent" | "invalid" | "unsupported";
export type DimOrientation = "aligned" | "horizontal" | "vertical";

/** One end of a dimension: what it is tied to and whether the dimension may move it. */
export interface DimRef {
  kind: "face" | "axis" | "corner" | "centre" | "free" | "lost" | "hidden";
  label: string; element: string | null; point: Pt; movable: boolean; why: string | null;
}

/** The server's description of one dimension (``dim`` on a drawing entity). */
export interface DimInfo {
  id: string; kind: DimKind; mode: "editable" | "reference"; locked: boolean; locked_value: number | null; anchor: 0 | 1 | null; value: number; refs: [DimRef, DimRef];
  chain: string | null; index: number | null; role: "segment" | "overall" | null; eq: string | null; eq_show: boolean; orientation: DimOrientation | "angled";
  stationary?: 0 | 1 | null; movable?: 0 | 1 | null; blocked?: string | null; message?: string;
}

/** Something a dimension point can be tied to at one place; the last candidate is always the independent point (index -1). */
export interface DimCandidate { index: number; associative: boolean; kind: string; label: string; element: string | null; point: Pt; movable: boolean; why: string | null }

/** What editing a dimension's value would do (read-only preview), or why it cannot. */
export interface DimPlan { ok: boolean; reason: string | null; summary?: string; current: number; target: number; moves?: string[]; stationary: 0 | 1 | null; movable: 0 | 1 | null }

/** The options of the Dimension tool: its direction, a continuous chain, and the overall dimension of a chain. */
export interface DimensionOptions { orientation: DimOrientation; chain: boolean; overall: boolean }

export function defaultDimensionOptions(): DimensionOptions { return { orientation: "aligned", chain: false, overall: true }; }

export { textAnchor, guideSegments } from "./geom2d.js";

/** How a reference is drawn: followed (filled), independent (hollow) or lost (crossed). */
export function markerKind(ref: DimRef): "associative" | "independent" | "lost" {
  return ref.kind === "lost" ? "lost" : ref.kind === "free" ? "independent" : "associative";
}

/** One short line saying what a dimension is, for its tooltip and the status hint. */
export function stateTitle(info: DimInfo): string {
  switch (info.kind) {
    case "editable": return "Follows the model. Double-click the figure to change it: the model moves to match.";
    case "driving": return "Locked: holds this distance. Unlock it in Properties to change it.";
    case "reference": return "Follows the model and only reports the distance (a reference dimension).";
    case "independent": return "Not tied to the model: a plain measurement that stays where it was drawn.";
    case "invalid": return "A reference was lost because its element was deleted. Pick a new reference in Properties.";
    default: return info.message ?? "";
  }
}

/** The line shown beside the pointer while a point is placed: what it would attach to, and that Tab shows the others. */
export function candidateHint(list: readonly DimCandidate[], at: number): string {
  const c = list[at];
  if (!c) return "";
  const head = c.associative ? `${c.label}: follows the model` : "Independent point: stays where it is";
  return list.length > 1 ? `${head} · Tab: next (${at + 1}/${list.length})` : head;
}

/** Tab moves to the next candidate and comes back round; ``count`` of zero stays at zero. */
export function cycle(index: number, count: number): number { return count > 0 ? (index + 1) % count : 0; }

/** What a typed value means: a plain number (a comma may be the decimal mark; spaces group digits; a trailing unit the project already uses is ignored). Null when
 *  it is not a number. */
export function parseValue(raw: string, unit: string): number | null {
  let s = raw.trim();
  if (unit && s.toLowerCase().endsWith(unit.toLowerCase())) s = s.slice(0, s.length - unit.length).trim();
  s = s.replace(/\s+/g, "").replace(",", ".");
  if (!/^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(s)) return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

/** The sentence under the value field: what would move, or why nothing can. */
export function planSentence(plan: DimPlan | null, parsed: number | null, current: number): string {
  if (parsed === null) return "Type a number.";
  if (parsed <= 0) return "A dimension measures a distance greater than zero.";
  if (Math.abs(parsed - current) < 1e-9) return "No change.";
  if (!plan) return "Checking…";
  return plan.ok ? plan.summary ?? "The model will change to match." : plan.reason ?? "This cannot be changed here.";
}

/** The inline editor that types a new value over a dimension: Enter changes the model, Esc leaves it, and while typing it says what would move and what stays. */
export class DimensionEditor {
  private readonly box: HTMLElement;
  private readonly input: HTMLInputElement;
  private readonly note: HTMLElement;
  private open: { view: string; id: string; unit: string; current: number } | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private seq = 0;
  private plan: DimPlan | null = null;

  constructor(private readonly store: Store, host: HTMLElement) {
    this.input = h("input", { type: "text", class: "dim-edit-input", attrs: { "aria-label": "Dimension value", inputmode: "decimal" } });
    this.note = h("div", { class: "dim-edit-note", attrs: { "aria-live": "polite" } });
    this.box = h("div", { class: "dim-edit", hidden: true }, this.input, this.note);
    host.appendChild(this.box);
    this.input.addEventListener("input", () => this.changed());
    this.input.addEventListener("keydown", (e) => {
      e.stopPropagation();                                               // the canvas shortcuts (Delete, Backspace, letters) must not see what is typed here
      if (e.key === "Escape") { e.preventDefault(); this.close(); }
      else if (e.key === "Enter") { e.preventDefault(); void this.commit(); }
    });
    this.input.addEventListener("blur", () => { setTimeout(() => { if (this.open && document.activeElement !== this.input) this.close(); }, 120); });
  }

  isOpen(): boolean { return this.open !== null; }

  /** Open the editor at a screen position (relative to the host) for one dimension. */
  show(view: string, id: string, unit: string, current: number, screen: Pt, info: DimInfo | undefined): void {
    if (info && (info.kind === "independent" || info.kind === "invalid" || info.kind === "reference" || info.kind === "unsupported")) {
      toast(stateTitle(info), { kind: "info" });                         // say why, rather than open a field that cannot do anything
      return;
    }
    this.open = { view, id, unit, current };
    this.plan = null;
    this.input.value = String(Math.round(current * 1e6) / 1e6);
    this.note.textContent = info?.locked ? "Locked: unlock it in Properties to change it." : info?.blocked ?? "Type the distance you want, then Enter.";
    this.note.classList.toggle("bad", Boolean(info?.locked || info?.blocked));
    this.box.style.left = `${Math.max(4, screen[0] - 60)}px`;
    this.box.style.top = `${Math.max(4, screen[1] - 18)}px`;
    this.box.hidden = false;
    this.input.focus();
    this.input.select();
  }

  close(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.open = null;
    this.box.hidden = true;
  }

  private changed(): void {
    const o = this.open;
    if (!o) return;
    const parsed = parseValue(this.input.value, o.unit);
    this.plan = null;
    this.paint(parsed);
    if (this.timer) clearTimeout(this.timer);
    if (parsed === null || parsed <= 0 || Math.abs(parsed - o.current) < 1e-9) return;
    const token = ++this.seq;
    this.timer = setTimeout(() => {
      void this.store.api.post<DimPlan>("/dimension/plan", { view: o.view, id: o.id, value: parsed }).then((plan) => {
        if (token !== this.seq || !this.open) return;                   // a newer keystroke has superseded this answer
        this.plan = plan;
        this.paint(parsed);
      }).catch(() => { /* the server's own error toast has already told the person */ });
    }, 140);
  }

  private paint(parsed: number | null): void {
    const o = this.open;
    if (!o) return;
    this.note.textContent = planSentence(this.plan, parsed, o.current);
    this.note.classList.toggle("bad", parsed === null || parsed <= 0 || Boolean(this.plan && !this.plan.ok));
  }

  private async commit(): Promise<void> {
    const o = this.open;
    if (!o) return;
    const parsed = parseValue(this.input.value, o.unit);
    if (parsed === null || parsed <= 0) { this.paint(parsed); return; }
    if (Math.abs(parsed - o.current) < 1e-9) { this.close(); return; }
    const done = await this.store.run("dimension.set_value", { drawing: o.view, id: o.id, value: parsed });
    if (done) this.close();                                              // a refused change leaves the field open with the server's reason shown
  }
}
