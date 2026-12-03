/** Associative dimensions on a floor plan: what the server says about each dimension (what it is tied to, whether it drives the model, which reference stays
 *  still), the picking of what a new point attaches to (Tab cycles the candidates), the inline editor that types a new value over a dimension, and the small
 *  pure helpers the plan drawing uses (where a dimension's figure sits, what each marker means). Everything that changes the project is a command. */
import { h } from "../../../tools/web/src/dom.js";
import { toast } from "../../../tools/web/src/ui.js";
export function defaultDimensionOptions() { return { orientation: "aligned", chain: false, overall: true }; }
export { textAnchor, guideSegments } from "./geom2d.js";
/** How a reference is drawn: followed (filled), independent (hollow) or lost (crossed). */
export function markerKind(ref) {
    return ref.kind === "lost" ? "lost" : ref.kind === "free" ? "independent" : "associative";
}
/** One short line saying what a dimension is, for its tooltip and the status hint. */
export function stateTitle(info) {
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
export function candidateHint(list, at) {
    const c = list[at];
    if (!c)
        return "";
    const head = c.associative ? `${c.label}: follows the model` : "Independent point: stays where it is";
    return list.length > 1 ? `${head} · Tab: next (${at + 1}/${list.length})` : head;
}
/** Tab moves to the next candidate and comes back round; ``count`` of zero stays at zero. */
export function cycle(index, count) { return count > 0 ? (index + 1) % count : 0; }
/** What a typed value means: a plain number (a comma may be the decimal mark; spaces group digits; a trailing unit the project already uses is ignored). Null when
 *  it is not a number. */
export function parseValue(raw, unit) {
    let s = raw.trim();
    if (unit && s.toLowerCase().endsWith(unit.toLowerCase()))
        s = s.slice(0, s.length - unit.length).trim();
    s = s.replace(/\s+/g, "").replace(",", ".");
    if (!/^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(s))
        return null;
    const n = Number(s);
    return Number.isFinite(n) ? n : null;
}
/** The sentence under the value field: what would move, or why nothing can. */
export function planSentence(plan, parsed, current) {
    if (parsed === null)
        return "Type a number.";
    if (parsed <= 0)
        return "A dimension measures a distance greater than zero.";
    if (Math.abs(parsed - current) < 1e-9)
        return "No change.";
    if (!plan)
        return "Checking…";
    return plan.ok ? plan.summary ?? "The model will change to match." : plan.reason ?? "This cannot be changed here.";
}
/** The inline editor that types a new value over a dimension: Enter changes the model, Esc leaves it, and while typing it says what would move and what stays. */
export class DimensionEditor {
    store;
    box;
    input;
    note;
    open = null;
    timer = null;
    seq = 0;
    plan = null;
    constructor(store, host) {
        this.store = store;
        this.input = h("input", { type: "text", class: "dim-edit-input", attrs: { "aria-label": "Dimension value", inputmode: "decimal" } });
        this.note = h("div", { class: "dim-edit-note", attrs: { "aria-live": "polite" } });
        this.box = h("div", { class: "dim-edit", hidden: true }, this.input, this.note);
        host.appendChild(this.box);
        this.input.addEventListener("input", () => this.changed());
        this.input.addEventListener("keydown", (e) => {
            e.stopPropagation(); // the canvas shortcuts (Delete, Backspace, letters) must not see what is typed here
            if (e.key === "Escape") {
                e.preventDefault();
                this.close();
            }
            else if (e.key === "Enter") {
                e.preventDefault();
                void this.commit();
            }
        });
        this.input.addEventListener("blur", () => { setTimeout(() => { if (this.open && document.activeElement !== this.input)
            this.close(); }, 120); });
    }
    isOpen() { return this.open !== null; }
    /** Open the editor at a screen position (relative to the host) for one dimension. */
    show(view, id, unit, current, screen, info) {
        if (info && (info.kind === "independent" || info.kind === "invalid" || info.kind === "reference" || info.kind === "unsupported")) {
            toast(stateTitle(info), { kind: "info" }); // say why, rather than open a field that cannot do anything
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
    close() {
        if (this.timer)
            clearTimeout(this.timer);
        this.timer = null;
        this.open = null;
        this.box.hidden = true;
    }
    changed() {
        const o = this.open;
        if (!o)
            return;
        const parsed = parseValue(this.input.value, o.unit);
        this.plan = null;
        this.paint(parsed);
        if (this.timer)
            clearTimeout(this.timer);
        if (parsed === null || parsed <= 0 || Math.abs(parsed - o.current) < 1e-9)
            return;
        const token = ++this.seq;
        this.timer = setTimeout(() => {
            void this.store.api.post("/dimension/plan", { view: o.view, id: o.id, value: parsed }).then((plan) => {
                if (token !== this.seq || !this.open)
                    return; // a newer keystroke has superseded this answer
                this.plan = plan;
                this.paint(parsed);
            }).catch(() => { });
        }, 140);
    }
    paint(parsed) {
        const o = this.open;
        if (!o)
            return;
        this.note.textContent = planSentence(this.plan, parsed, o.current);
        this.note.classList.toggle("bad", parsed === null || parsed <= 0 || Boolean(this.plan && !this.plan.ok));
    }
    async commit() {
        const o = this.open;
        if (!o)
            return;
        const parsed = parseValue(this.input.value, o.unit);
        if (parsed === null || parsed <= 0) {
            this.paint(parsed);
            return;
        }
        if (Math.abs(parsed - o.current) < 1e-9) {
            this.close();
            return;
        }
        const done = await this.store.run("dimension.set_value", { drawing: o.view, id: o.id, value: parsed });
        if (done)
            this.close(); // a refused change leaves the field open with the server's reason shown
    }
}
