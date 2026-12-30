/** The Modeller workspace: a 3D modelling editor in a pop-up window (the same window chrome as Profiler) opened from Plug-ins → Modeller. It authors native 3D
 *  objects and parametric families as SGEO files, and only changes the SPADRA project when the person sends a model to it. Every change is a server operation
 *  that is validated and can be undone; this file draws what the server returns and asks for the arguments of the operation the person chose. */
import { h, replace } from "../../../tools/web/src/dom.js";
import { glyph } from "../../../tools/web/src/icons.js";
import { ApiError } from "../../../tools/web/src/api.js";
import { confirmDialog, promptDialog, saveBlob, toast } from "../../../tools/web/src/ui.js";
import { openMenu } from "./menus.js";
import { oneLine, present, presentUnexpected } from "./errors.js";
import { ModellerApi } from "./modeller_api.js";
import { bodiesOf, constraintFields, describeConstraint, facesOf, fieldsFor, parseArg, readArgs, readConstraint, showArg } from "./modeller_forms.js";
import { bodySummary, formatLength } from "./modeller_scene.js";
import { featureParams, interferenceSummary, pairLine, readinessSummary, stageLine } from "./modeller_checks.js";
import { featureTitle, recoverFeaturesDialog } from "./recon_features_ui.js";
import { ModellerBar } from "./modeller_bar.js";
import { SHAPES } from "./modeller_create.js";
import { gridSpacing } from "./modeller_grid.js";
import { glyphName, modifierIcon, modifierLabel, modifierTooltip, registerModellerIcons } from "./modeller_icons.js";
import { MODE_LABEL, buildTopology, edgeKey, moveOp, verticesOf, SUB_OPS } from "./modeller_pick.js";
import { ModellerViewport } from "./modeller_viewport.js";
import { formDialog } from "./profiler_tools.js";
import { ProfilerApi } from "./profiler_api.js";
import { openProfiler } from "./profiler_ui.js";
import { clampGeometry as clampTo, defaultGeometry as defaultTo, toggledState } from "./profiler_window.js";
import { store } from "./store.js";
const RIBBONS = ["File", "Create", "Edit", "Modify", "Mesh", "Connect", "Analyze"];
const SUB_ICON = { merge_vertices: "check", extrude_edges: "extrude", bevel_edges: "fillet", extrude_faces: "extrude", inset_faces: "offset", subdivide_faces: "subdivision", flip_faces: "mirror", detach_faces: "copy", delete_faces: "trash" };
const viewport = () => ({ w: window.innerWidth, h: window.innerHeight });
const errorOf = (e) => e instanceof ApiError ? oneLine(present(e, store.boot?.errors)) : oneLine(presentUnexpected(e, "Modeller"));
const pickFile = (accept) => new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = accept;
    input.style.display = "none";
    input.addEventListener("change", () => { resolve(input.files?.[0] ?? null); input.remove(); });
    input.addEventListener("cancel", () => { resolve(null); input.remove(); });
    document.body.append(input);
    input.click();
});
export class ModellerWorkspace {
    static current = null;
    static starting = false;
    state = "normal";
    geom = null;
    api = new ModellerApi(store.api);
    vp = new ModellerViewport();
    bar = new ModellerBar({ unit: () => this.view?.scene.unit ?? "mm", mode: () => this.vp.interaction.selection.mode, setMode: (m) => this.vp.setMode(m), snapStep: () => this.vp.interaction.snapStep(), changed: () => { this.vp.schedule(); } });
    tool = { kind: "select" };
    offStore = null;
    root = h("div", { class: "pf-root md-root", attrs: { role: "dialog", "aria-modal": "false", "aria-label": "Modeller", "data-state": "normal" } });
    tabsEl = h("div", { class: "pf-tabs", attrs: { role: "tablist", "aria-label": "Modeller ribbons" } });
    ribbonEl = h("div", { class: "pf-ribbon" });
    leftEl = h("div", { class: "pf-side left" });
    rightEl = h("div", { class: "pf-side right" });
    titleEl = h("div", { class: "pf-title" });
    msgEl = h("div", { class: "pf-msg", attrs: { role: "status", "aria-live": "polite" } });
    statusEl = h("div", { class: "pf-status-bar" });
    minBtn = h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": "Minimize Modeller", title: "Minimize: keep Modeller open as a small bar" }, on: { click: () => this.setState("min") } }, glyph("pf-minimize"));
    restoreBtn = h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": "Restore Modeller", title: "Restore the window to its pop-up size" }, on: { click: () => this.setState("normal") } }, glyph("pf-restore"));
    maxBtn = h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": "Maximize Modeller", title: "Maximize: fill the whole screen" }, on: { click: () => this.setState("max") } }, glyph("pf-maximize"));
    view;
    sid = "";
    ribbon = "Create";
    info;
    catalog = null;
    leftTab = "objects";
    rightTab = "props";
    cons = null;
    stack = null;
    assist = null;
    activeBody = null;
    hover = "";
    closed = false;
    timer = 0;
    drag = null;
    keyHandler = (e) => this.keydown(e);
    unloadHandler = (e) => { if (this.view?.status.dirty)
        e.preventDefault(); };
    /** Supports and loads marked on faces for the readiness check, the last answers, and the Profiler drawing each feature's sketch was opened as. */
    marks = new Map();
    ready = null;
    clash = null;
    drawings = new Map();
    elementSize = "";
    clearance = "";
    headerEl = null;
    sizeWatch = null;
    // ----------------------------------------------------------------------------------------------------------- start
    static async launch() {
        const open = ModellerWorkspace.current;
        if (open) {
            open.bringBack();
            return;
        }
        if (ModellerWorkspace.starting)
            return;
        ModellerWorkspace.starting = true;
        try {
            const ws = new ModellerWorkspace();
            if (await ws.start()) {
                ModellerWorkspace.current = ws;
                ws.mount();
            }
        }
        finally {
            ModellerWorkspace.starting = false;
        }
    }
    async call(work, quiet = false) {
        try {
            return await work();
        }
        catch (error) {
            const m = errorOf(error);
            if (!quiet) {
                toast(m, { kind: "error" });
                this.say(m);
            }
            return null;
        }
    }
    async start() {
        const info = await this.call(() => this.api.info());
        if (!info)
            return false;
        this.info = info;
        const choices = [["new", "A new model"], ...info.models.map((f) => [`file:${f.path}`, `Open “${f.name}”`]), ["browse", "Open a file from your computer…"],
            ...info.open.map((s) => [`session:${s.id}`, `Continue “${s.name}”${s.dirty ? " (unsaved changes)" : ""}`]),
            ...info.recoverable.filter((r) => !r.damaged).map((r) => [`recover:${r.path}`, `Recover “${r.name ?? "model"}” (autosaved${r.saved_at ? " " + r.saved_at : ""})`]),
            ...info.library.map((l) => [`library:${l.id}`, `Library: ${l.name} (${l.category})`])];
        const f = await formDialog("Modeller", [
            { key: "what", label: "Start with", kind: "select", value: "new", options: choices },
            { key: "template", label: "Starting point", kind: "select", value: "blank", options: info.templates.map((t) => [t.id, `${t.label} — ${t.detail}`]), show: (v) => v["what"] === "new" },
            { key: "name", label: "Name", kind: "text", value: "Model", show: (v) => v["what"] === "new" },
            { key: "unit", label: "Unit", kind: "select", value: info.project.unit ?? "mm", options: info.units.map((u) => [u, u]), show: (v) => v["what"] === "new" },
        ], "Start", info.project.open ? undefined : "No project is open. You can model and save now; sending a model to SPADRA needs an open project.");
        if (!f)
            return false;
        const what = String(f["what"]);
        let view = null;
        const opened = (o) => { if (o) {
            view = o;
            for (const m of o.report.warnings)
                toast(m, { kind: "info", timeoutMs: 9000 });
        } };
        if (what === "new")
            view = await this.call(() => this.api.create({ template: String(f["template"]), name: String(f["name"] || "Model"), unit: String(f["unit"]) }));
        else if (what.startsWith("file:"))
            opened(await this.call(() => this.api.open({ path: what.slice(5) })));
        else if (what === "browse") {
            const file = await pickFile(".sgeo");
            if (!file)
                return false;
            opened(await this.call(() => this.api.openUpload(file)));
        }
        else if (what.startsWith("session:"))
            view = await this.call(() => this.api.state(what.slice(8)));
        else if (what.startsWith("recover:")) {
            opened(await this.call(() => this.api.open({ recover: what.slice(8) })));
            if (view)
                toast("Recovered the autosaved copy. Save it to keep it.", { kind: "info" });
        }
        else if (what.startsWith("library:"))
            opened(await this.call(() => this.api.open({ library: what.slice(8) })));
        if (!view)
            return false;
        this.view = view;
        this.sid = view.status.id;
        return true;
    }
    /** Open Modeller on the model a project object was made from ("Edit in Modeller"). */
    static async editObject(objectId) {
        if (ModellerWorkspace.current) {
            ModellerWorkspace.current.bringBack();
            toast("Modeller is already open: close or save that model first.", { kind: "info" });
            return;
        }
        const ws = new ModellerWorkspace();
        try {
            const v = await ws.api.open({ project_object: objectId });
            ws.view = v;
            ws.sid = v.status.id;
            ws.info = await ws.api.info();
        }
        catch (error) {
            toast(errorOf(error), { kind: "error" });
            return;
        }
        ModellerWorkspace.current = ws;
        ws.mount();
    }
    mount() {
        registerModellerIcons();
        const header = h("header", { class: "pf-header" }, h("span", { class: "pf-icon", attrs: { "aria-hidden": "true" } }, glyph("cube")), this.titleEl, h("div", { class: "grow" }), h("button", { class: "btn", type: "button", attrs: { title: "Send the model to the open project and keep Modeller open" }, on: { click: () => { void this.send(false); } } }, glyph("upload"), "Send to SPADRA"), h("button", { class: "btn primary pf-full", type: "button", attrs: { title: "Send the model to the project, then close Modeller" }, on: { click: () => { void this.send(true); } } }, glyph("upload"), "Send and close"), h("div", { class: "pf-winctl", attrs: { role: "group", "aria-label": "Window" } }, this.minBtn, this.restoreBtn, this.maxBtn, h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": "Close Modeller", title: "Close Modeller" }, on: { click: () => { void this.closeWorkspace(); } } }, glyph("close"))));
        this.headerEl = header;
        header.addEventListener("pointerdown", (e) => this.dragStart(e));
        header.addEventListener("dblclick", (e) => { if (!e.target.closest("button"))
            this.setState(toggledState(this.state)); });
        this.root.append(header, this.tabsEl, this.ribbonEl, h("div", { class: "pf-main" }, this.leftEl, h("div", { class: "pf-stage" }, this.vp.el, this.msgEl), this.rightEl), this.statusEl);
        document.body.append(this.root);
        this.geom = defaultTo(viewport());
        this.applyState();
        this.sizeWatch = new ResizeObserver(() => { if (this.state === "normal" && !this.closed) {
            const r = this.root.getBoundingClientRect();
            if (r.width > 0)
                this.geom = { x: r.left, y: r.top, w: r.width, h: r.height };
        } });
        this.sizeWatch.observe(this.root);
        window.addEventListener("resize", this.fitToScreen);
        window.addEventListener("keydown", this.keyHandler);
        window.addEventListener("beforeunload", this.unloadHandler);
        this.vp.settings = { unit: () => this.unit(), snapOn: () => store.snapGrid, gridStep: () => gridSpacing({ fixedMm: store.gridSpacingMm }, this.unit()).step, showGrid: () => store.showGrid };
        this.vp.hooks = {
            context: (anchor, x, y) => this.contextMenu(anchor, x, y),
            selection: () => this.onSelection(), tool: (t) => { this.tool = t; this.renderRibbon(); }, status: (t) => this.say(t),
            create: (op, name, shape) => { void this.onCreate(op, name, shape); }, move: (ops) => { void this.onMove(ops); },
            hover: (hit) => { const t = hit ? `${this.bodyName(hit.body)} · ${MODE_LABEL[hit.kind].toLowerCase()} ${hit.id}` : ""; if (t !== this.hover) {
                this.hover = t;
                this.renderStatus();
            } },
        };
        this.offStore = store.changed.on(() => this.vp.schedule());
        this.apply(this.view, true);
        this.timer = window.setInterval(() => { if (!this.closed && this.view.status.dirty)
            void this.api.autosave(this.sid).catch(() => undefined); }, 60_000);
        void this.call(() => this.api.catalog(), true).then((c) => { if (c) {
            this.catalog = c;
            this.renderRibbon();
        } });
        this.say("Ready. Choose a shape under Create, then draw it in the view: press and drag the base, move and click the height. Middle-drag orbits, right-drag pans, scroll zooms, a click selects at the level chosen at the bottom, and dragging what is selected moves it.");
    }
    // ----------------------------------------------------------------------------------------------------------- window
    bringBack() { if (this.state === "min")
        this.setState("normal"); }
    setState(next) {
        if (next === this.state || this.closed)
            return;
        if (this.state === "normal") {
            const r = this.root.getBoundingClientRect();
            if (r.width > 0)
                this.geom = { x: r.left, y: r.top, w: r.width, h: r.height };
        }
        this.state = next;
        this.applyState();
        this.vp.schedule();
    }
    applyState() {
        const st = this.root.style;
        this.root.dataset["state"] = this.state;
        if (this.state === "normal" && this.geom) {
            const g = clampTo(this.geom, viewport());
            this.geom = g;
            st.left = `${g.x}px`;
            st.top = `${g.y}px`;
            st.width = `${g.w}px`;
            st.height = `${g.h}px`;
        }
        else {
            st.removeProperty("left");
            st.removeProperty("top");
            st.removeProperty("width");
            st.removeProperty("height");
        }
        this.minBtn.hidden = this.state === "min";
        this.restoreBtn.hidden = this.state === "normal";
        this.maxBtn.hidden = this.state === "max";
        this.root.setAttribute("aria-label", this.state === "min" ? "Modeller (minimized)" : "Modeller");
    }
    fitToScreen = () => { if (this.state === "normal" && this.geom)
        this.applyState(); };
    dragStart(e) {
        if (this.state !== "normal" || e.button !== 0 || e.target.closest("button, input, select") || !this.headerEl)
            return;
        const r = this.root.getBoundingClientRect();
        const header = this.headerEl;
        this.drag = { id: e.pointerId, dx: e.clientX - r.left, dy: e.clientY - r.top };
        header.setPointerCapture(e.pointerId);
        const move = (m) => { if (!this.drag || m.pointerId !== this.drag.id || !this.geom)
            return; this.geom = clampTo({ ...this.geom, x: m.clientX - this.drag.dx, y: m.clientY - this.drag.dy }, viewport()); this.root.style.left = `${this.geom.x}px`; this.root.style.top = `${this.geom.y}px`; };
        const end = (m) => { if (this.drag && m.pointerId === this.drag.id) {
            this.drag = null;
            header.removeEventListener("pointermove", move);
            header.removeEventListener("pointerup", end);
            header.removeEventListener("pointercancel", end);
        } };
        header.addEventListener("pointermove", move);
        header.addEventListener("pointerup", end);
        header.addEventListener("pointercancel", end);
    }
    keydown(e) {
        if (this.closed || this.state === "min" || document.querySelector("dialog[open]") || !(e.target instanceof Node) || !this.root.contains(e.target))
            return;
        if (this.draft && e.key === "Escape") {
            e.preventDefault();
            this.cancelDraft();
            return;
        }
        const t = e.target;
        if (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA")
            return;
        const mod = e.ctrlKey || e.metaKey, k = e.key.toLowerCase();
        const key = e.altKey && !mod && e.code.startsWith("Digit") ? e.code.slice(5) : e.key;
        if ((t.tagName !== "BUTTON" || e.key === "Escape" || e.altKey) && this.vp.key(key, { shift: e.shiftKey, ctrl: mod, alt: e.altKey })) {
            e.preventDefault();
            return;
        }
        if (mod && k === "z") {
            e.preventDefault();
            void (e.shiftKey ? this.redo() : this.undo());
        }
        else if (mod && k === "y") {
            e.preventDefault();
            void this.redo();
        }
        else if (mod && k === "s") {
            e.preventDefault();
            void this.save(false);
        }
        else if (e.key === "Delete") {
            e.preventDefault();
            void this.deleteSelected();
        }
        else if (k === "f" && !mod)
            this.vp.fit();
    }
    // ------------------------------------------------------------------------------------------------------------ state
    apply(v, fit = false) {
        if (v.scene)
            this.draft = null;
        this.view = { ...this.view, ...v };
        if (v.scene) {
            this.vp.setScene(v.scene, fit);
            if (this.rightTab === "constraints")
                void this.loadConstraints();
        }
        const ids = new Set(this.view.scene.bodies.map((b) => b.id));
        if (this.activeBody && !ids.has(this.activeBody))
            this.activeBody = null;
        this.activeBody ??= this.view.scene.bodies[0]?.id ?? null;
        this.renderTitle();
        this.renderTabs();
        this.renderRibbon();
        this.renderStatus();
        void this.loadStack().then(() => this.renderPanels());
    }
    applyOp(out) {
        if (out.status)
            this.apply({ status: out.status, ...(out.scene ? { scene: out.scene } : {}), ...(out.params ? { params: out.params } : {}), ...(out.diagnostics ? { diagnostics: out.diagnostics } : {}) });
    }
    async loadStack() {
        this.stack = null;
        const body = this.activeBody, scene = this.view.scene;
        if (!body)
            return;
        const r = await this.call(() => this.api.op(this.sid, "stack", { body }), true);
        if (r && body === this.activeBody && scene === this.view.scene)
            this.stack = r.result;
    }
    say(m) { this.msgEl.textContent = m; }
    unit() { return this.view.scene.unit; }
    bodyName(id) { return this.view.scene.bodies.find((b) => b.id === id)?.name ?? id; }
    /** Run one operation. The server validates it; a refusal comes back as a sentence and the model is exactly as it was. */
    async op(name, args, label) {
        const out = await this.call(() => this.api.op(this.sid, name, args, { view: true }));
        if (!out)
            return null;
        this.applyOp(out);
        this.say(out.changed ? `${label}: done.` : `${label}: nothing changed.`);
        return out;
    }
    /** The selection changed (a click, a rectangle, a new level): the body edits apply to follows it, and what depends on the selection is redrawn. */
    onSelection() {
        this.cancelDraft();
        const sel = this.vp.interaction.selection;
        if (sel.active && this.activeBody !== sel.active && this.view.scene.bodies.some((b) => b.id === sel.active)) {
            this.activeBody = sel.active;
            void this.loadStack().then(() => this.renderPanels());
        }
        this.renderRibbon();
        this.renderPanels();
        this.renderStatus();
    }
    pickObject(body, object) {
        const sel = this.vp.interaction.selection;
        sel.setMode("object", this.vp.bodies);
        sel.apply({ body, id: object }, "replace");
        this.vp.schedule();
    }
    /** A shape drawn with the pointer: one operation, then the new body is selected and its sizes are in Properties. */
    async onCreate(op, name, shape) {
        const before = new Set(this.view.scene.bodies.map((b) => b.id)), first = before.size === 0;
        const label = SHAPES.find((x) => x.id === shape)?.label ?? name;
        const out = await this.op(op.op, op.args, `Create ${label}`);
        if (!out)
            return;
        if (first)
            this.vp.fit();
        const made = this.view.scene.bodies.find((b) => !before.has(b.id));
        if (!made)
            return;
        this.pickObject(made.id, made.object);
        this.activeBody = made.id;
        this.rightTab = "props";
        await this.loadStack();
        this.renderPanels();
        this.renderRibbon();
        this.renderStatus();
        this.say(`${label} created and selected. Change its size in Properties; Ctrl+Z undoes it.`);
    }
    /** A drag carried the selection. Whole objects are one ``move_objects``. Vertices, edges or faces are one move per body: a body that is still parametric is made editable
     *  first (after asking), which renumbers its vertices, so the move is not repeated on them. */
    async onMove(ops) {
        const sub = ops.filter((o) => o.op === "move_vertices");
        if (sub.length && !(await this.ensureEditable(sub.map((o) => String(o.args["body"])))))
            return;
        await this.op("edit_selection", { items: ops }, "Move");
        this.vp.schedule();
    }
    /** True when every body is an editable mesh. Otherwise ask to convert; after converting the selection is cleared (the vertices may be numbered differently) and false is returned. */
    async ensureEditable(bodies) {
        const need = [];
        for (const b of new Set(bodies)) {
            const r = await this.call(() => this.api.op(this.sid, "stack", { body: b }), true);
            if (!r)
                return false;
            if (r.result.base.kind !== "mesh" || r.result.modifiers.length)
                need.push(b);
        }
        if (!need.length)
            return true;
        const names = need.map((b) => `“${this.bodyName(b)}”`).join(", ");
        const ok = await confirmDialog({ title: "Make editable", message: `${names} ${need.length === 1 ? "is" : "are"} built from parameters or modifiers. To edit vertices, edges or faces it must become an editable mesh: the shape stays the same, but its parameters and modifiers are applied and can no longer be changed (Undo brings them back). Make it editable now?`, confirmLabel: "Make editable" });
        if (!ok) {
            this.say("Nothing changed. The shape stays parametric.");
            return false;
        }
        if (!(await this.op("edit_selection", { items: need.map(body => ({ op: "convert_to_mesh", args: { body } })) }, "Make editable")))
            return false;
        this.vp.interaction.selection.clear();
        this.vp.schedule();
        this.renderPanels();
        this.renderRibbon();
        this.renderStatus();
        this.say("Made editable. Its vertices may be numbered differently now: select what you want to change again.");
        return false;
    }
    /** An operation on the selected vertices, edges or faces of the active body, with the sizes it needs asked for. */
    async subOp(op) {
        if (["merge_vertices", "connect_vertices", "split_edge", "subdivide_faces", "delete_faces"].includes(op.op)) {
            this.editSelection(op.op, op.label);
            return;
        }
        const body = this.activeBody, sel = this.vp.interaction.selection;
        if (!body)
            return;
        const ids = [...sel.ids(body)];
        if (sel.mode === "object" || !ids.length) {
            this.say(`Select ${sel.mode === "object" ? "vertices, edges or faces" : `${sel.mode}s`} first (the level buttons are at the bottom of the window).`);
            return;
        }
        const args = { body, [op.key]: ids };
        if (op.needs?.length) {
            const f = await formDialog(op.label, op.needs.map((n) => ({ key: n.key, label: `${n.label} (${this.unit()})`, kind: "text", value: n.value })), "Apply");
            if (!f)
                return;
            try {
                for (const n of op.needs)
                    args[n.key] = parseArg("length", String(f[n.key]));
            }
            catch (e) {
                this.say(e.message);
                return;
            }
        }
        if (!(await this.ensureEditable([...sel.picked.keys()])))
            return;
        const items = [...sel.picked].map(([body, set]) => ({ op: op.op, args: { ...args, body, [op.key]: [...set] } }));
        await this.op("edit_selection", { items }, op.label);
    }
    // ---------------------------------------------------------------------------------------------------------- ribbons
    renderTitle() { const s = this.view.status; replace(this.titleEl, h("strong", { text: s.name }), h("span", { class: `chip${s.dirty ? " warn" : ""}`, text: s.dirty ? "Unsaved" : s.path ? "Saved" : "New" }), h("small", { class: "muted", text: s.path ?? "not saved yet" })); }
    renderTabs() { replace(this.tabsEl, RIBBONS.map((r) => h("button", { class: "pf-tab", type: "button", attrs: { role: "tab", "aria-selected": String(r === this.ribbon) }, text: r, on: { click: () => { this.ribbon = r; this.renderTabs(); this.renderRibbon(); } } }))); }
    renderRibbon() {
        replace(this.ribbonEl, this.groups(this.ribbon).map((g) => h("div", { class: "pf-group" }, ...g.map((b) => {
            const el = h("button", { class: `pf-tool${b.active ? " on" : ""}`, type: "button", disabled: b.enabled === false, attrs: { title: b.note ?? b.label, ...(b.active !== undefined ? { "aria-pressed": String(b.active) } : {}) }, on: { click: () => { void b.run(el); } } }, glyph(b.icon), h("span", { text: b.label }));
            return el;
        }))));
    }
    renderStatus() {
        const s = this.view.status, b = this.view.scene.bodies.find((x) => x.id === this.activeBody);
        this.bar.update();
        replace(this.statusEl, h("span", { text: this.hover || this.vp.interaction.selection.describe() }), h("span", { class: "grow" }), b ? h("span", { text: bodySummary(b) }) : null, h("span", { text: `${s.entities.objects} objects · ${s.entities.bodies} bodies · ${s.entities.parameters} parameters · ${s.unit}` }), h("span", { text: this.hover ? this.vp.interaction.selection.describe() : "" }), this.bar.el);
    }
    groups(r) {
        const s = this.view.status, body = this.activeBody, faces = body ? facesOf(body, this.vp.selectedFaceKeys()) : [];
        const noBody = !body, needFaces = faces.length === 0;
        const baseKind = this.view.scene.bodies.find((x) => x.id === body)?.steps[0]?.kind, isNurbs = baseKind === "nurbs";
        switch (r) {
            case "File": return [[
                    { label: "New", icon: "plus", run: () => this.newModel() }, { label: "Open", icon: "folder", run: () => this.openOther() }, { label: "Save", icon: "save", run: () => this.save(false) },
                    { label: "Save as", icon: "download", run: () => this.save(true) },
                    { label: "Export for games", icon: "download", enabled: s.entities.bodies > 0, note: s.entities.bodies > 0 ? "Download the model as a .glb for Blender, Unity, Unreal or Godot. Every object stays a separate part that turns about its own origin, ready for rigging" : "Create something first", run: () => this.exportGame() },
                    { label: "Fit", icon: "fit", run: () => this.vp.fit() }, { label: "Close", icon: "close", run: () => this.closeWorkspace() }
                ]];
            case "Create": {
                const shape = (x) => ({ label: x.label, icon: glyphName.shape(x.id), note: `${x.prompts[0] ?? x.label} Esc or a right click cancels.`, active: this.tool.kind === "create" && this.tool.shape === x.id, run: () => this.vp.setTool(this.tool.kind === "create" && this.tool.shape === x.id ? { kind: "select" } : { kind: "create", shape: x.id }) });
                const of = (g) => SHAPES.filter((x) => x.group === g).map(shape);
                return [of("mesh"), of("brep"), of("nurbs"), [...of("polygon"),
                        { label: "By numbers", icon: "edit", note: "Make a shape by typing its sizes instead of drawing it", run: (anchor) => this.numbersMenu(anchor) },
                        { label: "Parameter", icon: "pf-param", note: "Define a named value, or a formula over others, that any dimension can use", run: () => this.defineParam() },
                        { label: "Starting point", icon: "layers", note: "Add the parts of a starting point (tower, façade, shell, space frame) to this model by starting a new model from it", run: () => this.newModel() }]];
            }
            case "Edit": return [[
                    { label: "Undo", icon: "undo", enabled: s.can_undo, note: s.undo_label ? `Undo ${s.undo_label}` : "Nothing to undo", run: () => this.undo() },
                    { label: "Redo", icon: "redo", enabled: s.can_redo, note: s.redo_label ? `Redo ${s.redo_label}` : "Nothing to redo", run: () => this.redo() },
                    { label: "Move", icon: "pf-move", enabled: !noBody, active: this.tool.kind === "move", note: "Drag to move what is selected: whole objects, or vertices, edges or faces (choose the level at the bottom). With Move on, pressing on something picks it and carries it; without it, dragging something already selected does the same. Ctrl or X, Y, Z lock an axis, Esc cancels. Key: W", run: () => this.vp.setTool(this.tool.kind === "move" ? { kind: "select" } : { kind: "move" }) },
                    { label: "Position", icon: "pf-move", enabled: !noBody, note: "Type the position, rotation and scale of the whole object", run: () => this.transformDialog() },
                    { label: "Duplicate", icon: "copy", enabled: !noBody, run: () => this.duplicate() },
                    { label: "Delete", icon: "trash", enabled: !noBody, note: "Preview removal at the current selection level", run: () => this.deleteSelected() }
                ]];
            case "Modify": return this.modifierGroups(noBody);
            case "Mesh": {
                const sel = this.vp.interaction.selection, level = sel.mode, have = !!body && level !== "object" && sel.ids(body).size > 0;
                const subs = level === "object" ? [] : SUB_OPS[level];
                return [[
                        { label: "Make editable", icon: "edit", enabled: !noBody, note: "Turn the body into an editable mesh (its modifiers are applied and cleared)", run: () => this.editSelection("convert_to_mesh", "Make editable") },
                        ...subs.map((o) => ({ label: o.label, icon: SUB_ICON[o.op] ?? "edit", enabled: have, note: have ? `${o.note ?? o.label}. Works on the selected ${level}s.` : `Select ${level}s first (level buttons are at the bottom)`, run: () => this.subOp(o) })),
                        ...(level === "object" ? [{ label: "Choose a level", icon: glyphName.selection("face"), enabled: false, note: "Choose Vertex, Edge or Face at the bottom of the window to edit parts of a mesh", run: () => undefined }] : []),
                        { label: "Bevel edges", icon: "fillet", note: "Chamfer, bevel or round the sharp edges (of the selected faces, or all of them). Works on an editable mesh; on a body with modifiers use Modify → Edges", enabled: !noBody, run: () => this.bevelEdges(faces, baseKind === "brep") },
                        { label: "Move NURBS point", icon: "pf-move", note: isNurbs ? "Move a control point or change its weight" : "Select a NURBS surface first", enabled: isNurbs, run: () => this.nurbsMovePoint() },
                        { label: "Refine NURBS", icon: "subdivision", note: isNurbs ? "Add control points without changing the shape" : "Select a NURBS surface first", enabled: isNurbs, run: () => this.nurbsRefine() }
                    ]];
            }
            case "Connect": return [[
                    { label: "Send to SPADRA", icon: "upload", enabled: this.info.project.open, note: this.info.project.open ? "Create or update an object in the open project" : "Open a project first", run: () => this.send(false) },
                    { label: "Check upload", icon: "check", enabled: this.info.project.open, note: "What sending would do, without doing it", run: () => this.checkUpload() },
                    { label: "From Profiler", icon: "pf-profiler", note: "Extrude, revolve or sweep a region of a Profiler drawing", run: () => this.fromProfiler() },
                    { label: "Refresh profile", icon: "refresh", enabled: this.profileSource() !== null, note: this.profileSource() ? `Bring this body up to date with “${this.profileSource().sketch_name}” in Profiler` : "Select a body that was made from a Profiler drawing", run: () => this.refreshProfile() },
                    { label: "Section to Profiler", icon: "section", enabled: !noBody, note: "Cut the selected body with a plane and open the outline in Profiler", run: () => this.sectionToProfiler() },
                    { label: "Save to library", icon: "database", note: "Keep this model as a reusable library item", run: () => this.saveToLibrary() }
                ]];
            case "Analyze": return [[
                    { label: "Check", icon: "check-circle", run: () => { this.rightTab = "check"; this.renderPanels(); } },
                    { label: "Recover features", icon: "layers", enabled: !noBody, note: "Read the selected body into extruded and turned features you can edit, compare them with it, then put them in its place", run: () => this.recoverFeatures() },
                    { label: "Simulation check", icon: "check", enabled: !noBody, note: "Whether the selected body can be handed to a mesher: units, steps, solid, surface, supports and loads. Nothing is simulated", run: () => this.checkReadiness() },
                    { label: "Clashes", icon: "section", enabled: this.view.scene.bodies.length > 1, note: "Which visible bodies overlap, touch or come too close, measured on the solids", run: () => this.checkClashes() },
                    { label: "Labelled mesh", icon: "download", enabled: !noBody, note: "Download the selected body as triangles that say which face and feature they belong to (.json), for a mesher or another program", run: () => this.labelledMesh() },
                    { label: "Assistant", icon: "sparkle", note: "Ask for a change in words; it becomes a proposal you approve", run: () => { this.rightTab = "assist"; this.renderPanels(); void this.loadAssistant(); } },
                    { label: "Stack", icon: "layers", enabled: !noBody, run: () => { this.rightTab = "stack"; this.renderPanels(); } }
                ]];
        }
    }
    modifierGroups(noBody) {
        const cats = new Map();
        for (const m of this.catalog?.modifiers ?? []) {
            if (!cats.has(m.category))
                cats.set(m.category, []);
            cats.get(m.category).push({ kind: m.kind, label: m.label, args: m.args, doc: m.doc });
        }
        if (!cats.size)
            return [[{ label: "Loading…", icon: "refresh", enabled: false, run: () => undefined }]];
        return [[...cats.entries()].map(([cat, list]) => ({ label: cat, icon: "layers", enabled: !noBody, note: `${list.length} modifiers`,
                run: (anchor) => openMenu(anchor, list.map((m) => { const ic = modifierIcon(m.kind); return { label: m.label, title: modifierTooltip(m.label, m.doc), ...(ic ? { icon: ic } : {}), run: () => { void this.addModifier(m.kind, m.label, m.args); } }; }), { label: cat }) }))];
    }
    // ---------------------------------------------------------------------------------------------------------- actions
    async simple(op, args, label) { await this.op(op, args, label); }
    static num = (v, what) => { const n = Number(String(v).trim()); if (String(v).trim() === "" || !Number.isFinite(n))
        throw new Error(`${what}: write a number`); return n; };
    static pairs = (text, what) => String(text).split(";").map((p) => { const c = p.split(",").map((x) => Number(x.trim())); if (c.length !== 2 || c.some((x) => !Number.isFinite(x)) || !p.trim())
        throw new Error(`${what}: “${p.trim()}” is not two numbers`); return c; });
    async brepShape() {
        const u = this.unit();
        const f = await formDialog("B-rep shape", [
            { key: "shape", label: "Shape", kind: "select", value: "box", options: [["box", "Box"], ["cylinder", "Cylinder"], ["cone", "Cone"], ["sphere", "Sphere"], ["torus", "Torus"]] },
            { key: "a", label: `Width, or radius, or ring radius for a torus (${u})`, kind: "text", value: "1000" },
            { key: "b", label: `Depth for a box, height for a cylinder or cone, tube radius for a torus (${u})`, kind: "text", value: "600" },
            { key: "c", label: `Height of a box, or top radius of a cone (${u})`, kind: "text", value: "400" }
        ], "Create");
        if (!f)
            return;
        const n = ModellerWorkspace.num;
        let size;
        try {
            const a = n(f.a, "First size");
            size = f.shape === "sphere" ? { radius: a } : f.shape === "box" ? { width: a, depth: n(f.b, "Second size"), height: n(f.c, "Third size") } : f.shape === "torus" ? { major: a, minor: n(f.b, "Second size") }
                : f.shape === "cone" ? { radius: a, height: n(f.b, "Second size"), radius_top: n(f.c, "Top radius") } : { radius: a, height: n(f.b, "Second size") };
        }
        catch (e) {
            this.say(e.message);
            return;
        }
        await this.op("create_brep", { method: "primitive", shape: f.shape, size, name: `B-rep ${f.shape}` }, "B-rep shape");
    }
    async brepExtrude() {
        const f = await formDialog("B-rep extrude", [
            { key: "pts", label: `Outline corners (x,y ${this.unit()})`, kind: "text", value: "0,0; 1000,0; 1000,600; 0,600", note: "Separate corners with ;" },
            { key: "hole", label: "Round hole: x,y,radius (blank for none)", kind: "text", value: "" },
            { key: "h", label: `Height (${this.unit()})`, kind: "text", value: "300" }
        ], "Create");
        if (!f)
            return;
        try {
            const points = ModellerWorkspace.pairs(f.pts, "Outline");
            const args = { method: "extrude", outline: { points }, height: ModellerWorkspace.num(f.h, "Height"), name: "B-rep extrusion" };
            if (String(f.hole).trim()) {
                const c = String(f.hole).split(",").map((x) => Number(x.trim()));
                if (c.length !== 3 || c.some((x) => !Number.isFinite(x)))
                    throw new Error("Hole: write x, y, radius");
                args.holes = [{ circle: { center: [c[0], c[1]], radius: c[2] } }];
            }
            await this.op("create_brep", args, "B-rep extrude");
        }
        catch (e) {
            this.say(e.message);
        }
    }
    async brepRevolve() {
        const f = await formDialog("B-rep revolve", [
            { key: "pts", label: `Profile corners (distance from axis, height ${this.unit()})`, kind: "text", value: "0,0; 500,0; 500,200; 200,200; 200,600; 0,600", note: "Separate corners with ;. Distances are never negative; an edge may lie on the axis" },
            { key: "ang", label: "Angle (degrees, up to 360)", kind: "text", value: "360" }
        ], "Create");
        if (!f)
            return;
        try {
            await this.op("create_brep", { method: "revolve", profile: { points: ModellerWorkspace.pairs(f.pts, "Profile") }, angle: ModellerWorkspace.num(f.ang, "Angle"), name: "B-rep revolution" }, "B-rep revolve");
        }
        catch (e) {
            this.say(e.message);
        }
    }
    async nurbsShape() {
        const u = this.unit();
        const f = await formDialog("NURBS shape", [
            { key: "shape", label: "Shape", kind: "select", value: "sphere", options: [["sphere", "Sphere"], ["cylinder", "Cylinder (side)"], ["cone", "Cone (side)"], ["torus", "Torus"]] },
            { key: "a", label: `Radius, or ring radius for a torus (${u})`, kind: "text", value: "500" },
            { key: "b", label: `Height, or tube radius for a torus (${u}; not used by a sphere)`, kind: "text", value: "200" },
            { key: "c", label: `Top radius of a cone (${u})`, kind: "text", value: "0" }
        ], "Create");
        if (!f)
            return;
        const num = (v, what) => { const n = Number(String(v).trim()); if (String(v).trim() === "" || !Number.isFinite(n))
            throw new Error(`${what}: write a number`); return n; };
        let size;
        try {
            const a = num(f.a, "Radius"), b = f.shape === "sphere" ? 0 : num(f.b, "Second size");
            size = f.shape === "sphere" ? { radius: a } : f.shape === "torus" ? { major: a, minor: b } : f.shape === "cone" ? { radius: a, height: b, radius_top: num(f.c, "Top radius") } : { radius: a, height: b };
        }
        catch (e) {
            this.say(e.message);
            return;
        }
        await this.op("create_nurbs", { method: "primitive", shape: f.shape, size, name: `NURBS ${f.shape}` }, "NURBS shape");
    }
    async nurbsThroughPoints() {
        const f = await formDialog("NURBS through points", [{ key: "grid", label: "Points", kind: "text", value: "0,0,0; 500,0,100; 1000,0,0 | 0,500,100; 500,500,300; 1000,500,100 | 0,1000,0; 500,1000,100; 1000,1000,0",
                note: "Write x,y,z points separated by ; and rows separated by |. Every row needs the same number of points" }], "Create");
        if (!f)
            return;
        let grid;
        try {
            grid = String(f.grid).split("|").map((row) => row.split(";").map((p) => { const c = p.split(",").map((x) => Number(x.trim())); if (c.length !== 3 || c.some((x) => !Number.isFinite(x)))
                throw new Error(`“${p.trim()}” is not x,y,z`); return c; }));
        }
        catch (e) {
            this.say(e.message);
            return;
        }
        await this.op("create_nurbs", { method: "interpolate", grid, name: "NURBS surface" }, "NURBS through points");
    }
    async nurbsMovePoint() {
        if (!this.activeBody)
            return;
        const f = await formDialog("Move NURBS point", [
            { key: "ij", label: "Control point (row, column)", kind: "text", value: "1, 1", note: "Counting from 0" },
            { key: "pt", label: `New position (${this.unit()}), blank to keep`, kind: "text", value: "" },
            { key: "w", label: "Weight (above 0), blank to keep", kind: "text", value: "" }
        ], "Apply");
        if (!f)
            return;
        try {
            const ij = String(f.ij).split(",").map((x) => Number(x.trim()));
            if (ij.length !== 2 || ij.some((x) => !Number.isInteger(x)))
                throw new Error("Control point: write two whole numbers, such as 1, 1");
            const change = { i: ij[0], j: ij[1] };
            if (String(f.pt).trim()) {
                const c = String(f.pt).split(",").map((x) => Number(x.trim()));
                if (c.length !== 3 || c.some((x) => !Number.isFinite(x)))
                    throw new Error("New position: write x, y, z");
                change.point = c;
            }
            if (String(f.w).trim()) {
                const w = Number(String(f.w).trim());
                if (!Number.isFinite(w))
                    throw new Error("Weight: write a number");
                change.weight = w;
            }
            await this.op("nurbs_edit", { body: this.activeBody, points: [change] }, "Move NURBS point");
        }
        catch (e) {
            this.say(e.message);
        }
    }
    async nurbsRefine() {
        if (!this.activeBody)
            return;
        const f = await formDialog("Refine NURBS", [
            { key: "dir", label: "Direction", kind: "select", value: "u", options: [["u", "Around / along u"], ["v", "Along v"]] },
            { key: "k", label: "Insert at (between 0 and 1)", kind: "text", value: "0.5", note: "Several values may be separated by commas" }
        ], "Apply");
        if (!f)
            return;
        const knots = String(f.k).split(",").map((x) => Number(x.trim()));
        if (knots.some((x) => !Number.isFinite(x))) {
            this.say("Insert at: write numbers");
            return;
        }
        await this.op("nurbs_refine", { body: this.activeBody, direction: f.dir, knots }, "Refine NURBS");
    }
    async bevelEdges(faces, brep = false) {
        if (!this.activeBody)
            return;
        if (brep) {
            if (faces.length < 2) {
                this.say("Select the two faces that meet at the edge first (shift-click for the second).");
                return;
            }
            const g = await formDialog("Round B-rep edge", [
                { key: "mode", label: "Kind", kind: "select", value: "fillet", options: [["chamfer", "Chamfer (flat cut)"], ["fillet", "Fillet (round)"]] },
                { key: "size", label: `Size (${this.unit()})`, kind: "text", value: "50", note: "Chamfer: distance along each face. Fillet: radius. Exact; straight edges between flat faces only" }
            ], "Apply");
            if (!g)
                return;
            const size = Number(String(g.size).trim());
            if (!Number.isFinite(size) || String(g.size).trim() === "") {
                this.say("Size: write a number");
                return;
            }
            await this.op(g.mode === "chamfer" ? "brep_chamfer" : "brep_fillet", { body: this.activeBody, faces, size }, g.mode === "chamfer" ? "Chamfer" : "Fillet");
            return;
        }
        const f = await formDialog("Bevel edges", [
            { key: "mode", label: "Kind", kind: "select", value: "fillet", options: [["chamfer", "Chamfer (flat cut)"], ["bevel", "Bevel (several steps)"], ["fillet", "Fillet (round)"]] },
            { key: "size", label: `Size (${this.unit()})`, kind: "text", value: "50", note: "Chamfer and bevel: distance along each face. Fillet: radius" },
            { key: "segments", label: "Steps (blank = default)", kind: "text", value: "", note: "Chamfer 1, bevel 4, fillet 6" },
            { key: "angle", label: "Sharper than (degrees)", kind: "text", value: "30", note: faces.length ? "Only the edges of the selected faces are used" : "Every edge sharper than this is used" }
        ], "Apply");
        if (!f)
            return;
        const args = { body: this.activeBody, mode: f.mode };
        try {
            const num = (v, what) => { const n = Number(String(v).trim()); if (String(v).trim() === "" || !Number.isFinite(n))
                throw new Error(`${what}: write a number`); return n; };
            args.size = num(f.size, "Size");
            args.angle = num(f.angle, "Angle");
            if (String(f.segments).trim())
                args.segments = num(f.segments, "Steps");
        }
        catch (e) {
            this.say(e.message);
            return;
        }
        if (faces.length)
            args.faces = faces;
        const out = await this.op("bevel_edges", args, "Bevel edges");
        const r = out?.result;
        if (r?.note)
            this.say(`Bevel edges: ${r.beveled ?? 0} edges done. ${r.note}`);
    }
    async meshOp(op, label, fields, faces) {
        const f = await formDialog(label, fields, "Apply");
        if (!f || !this.activeBody)
            return;
        const args = { body: this.activeBody, faces };
        try {
            for (const fld of fields)
                args[fld.key] = parseArg("length", String(f[fld.key]));
        }
        catch (e) {
            this.say(e.message);
            return;
        }
        await this.op(op, args, label);
    }
    /** The typed-numbers way to make a shape: kept for exact sizes and for people who cannot use a pointer. */
    numbersMenu(anchor) {
        const prim = Object.entries(this.catalog?.primitives ?? {}).map(([kind, p]) => ({ label: p.label, icon: glyphName.shape(kind), run: () => { void this.createPrimitive(kind); } }));
        openMenu(anchor, [...prim, "separator",
            { label: "B-rep shape…", icon: glyphName.shape("brep:box"), run: () => { void this.brepShape(); } }, { label: "B-rep extrude…", icon: glyphName.shape("brep:extrude"), run: () => { void this.brepExtrude(); } },
            { label: "B-rep revolve…", icon: glyphName.shape("brep:revolve"), run: () => { void this.brepRevolve(); } }, { label: "NURBS shape…", icon: glyphName.shape("nurbs:sphere"), run: () => { void this.nurbsShape(); } },
            { label: "NURBS through points…", icon: glyphName.shape("nurbs:points"), run: () => { void this.nurbsThroughPoints(); } }], { label: "Create by numbers" });
    }
    async createPrimitive(kind) {
        const spec = this.catalog?.primitives[kind];
        if (!spec)
            return;
        const f = await formDialog(`Create ${spec.label}`, [{ key: "__name", label: "Name", kind: "text", value: spec.label }, ...fieldsFor(spec.args)], "Create");
        if (!f)
            return;
        try {
            const out = await this.op("create_primitive", { kind, name: String(f["__name"] || spec.label), args: readArgs(spec.args, f) }, `Create ${spec.label}`);
            if (out)
                this.vp.fit();
        }
        catch (e) {
            this.say(e.message);
        }
    }
    async addModifier(kind, label, specs) {
        const body = this.activeBody;
        if (!body)
            return;
        const fields = fieldsFor(specs);
        let args = {};
        if (fields.length) {
            const f = await formDialog(label, fields, "Add");
            if (!f)
                return;
            try {
                args = readArgs(specs, f);
            }
            catch (e) {
                this.say(e.message);
                return;
            }
        }
        const faces = facesOf(body, this.vp.selectedFaceKeys());
        if (specs.some((s) => s.type === "faces") && faces.length)
            args["faces"] = faces;
        await this.op("add_modifier", { body, kind, args }, label);
        this.rightTab = "stack";
        this.renderPanels();
    }
    async defineParam() {
        const types = (this.view.params.types ?? ["length", "angle", "number", "integer"]).filter((t) => ["length", "angle", "number", "integer", "boolean"].includes(t));
        const f = await formDialog("New parameter", [{ key: "name", label: "Name", kind: "text", value: "" }, { key: "type", label: "Kind", kind: "select", value: "length", options: types.map((t) => [t, t]) },
            { key: "value", label: "Value or formula", kind: "text", value: "1000", note: `Lengths are in ${this.unit()} unless you write a unit, for example 2 m. A formula may use other parameters.` }], "Define");
        if (!f)
            return;
        const text = String(f["value"]).trim();
        const plain = text !== "" && Number.isFinite(Number(text));
        await this.op("define_param", { name: String(f["name"]).trim(), type: String(f["type"]), ...(plain ? { value: Number(text) } : { expression: text }) }, "Define parameter");
    }
    async setParam(key) {
        const p = this.view.params.parameters.find((x) => x.key === key);
        if (!p)
            return;
        const f = await formDialog(`Parameter ${p.name}`, [{ key: "v", label: p.expression ? "Formula" : "Value", kind: "text", value: p.expression ?? String(p.value), note: p.error ?? `${p.type}${p.min != null ? `, at least ${p.min}` : ""}${p.max != null ? `, at most ${p.max}` : ""}` }], "Apply");
        if (!f)
            return;
        const text = String(f["v"]).trim();
        const plain = text !== "" && Number.isFinite(Number(text));
        await this.op("set_param", plain ? { key, value: Number(text) } : { key, expression: text }, `Set ${p.name}`);
    }
    async transformDialog() {
        const b = this.view.scene.bodies.find((x) => x.id === this.activeBody);
        const o = this.view.scene.objects.find((x) => x.id === b?.object);
        if (!o)
            return;
        const v3 = (a) => a.map((n) => +n.toPrecision(8)).join(", ");
        const f = await formDialog(`Position ${o.name}`, [{ key: "pos", label: `Position (${this.unit()})`, kind: "text", value: v3(o.transform.pos) }, { key: "rot", label: "Rotation (degrees about x, y, z)", kind: "text", value: v3(o.transform.rot) },
            { key: "scale", label: "Scale", kind: "text", value: v3(o.transform.scale) }], "Apply");
        if (!f)
            return;
        try {
            await this.op("set_transform", { object: o.id, position: parseArg("vec3l", String(f["pos"])), rotation: parseArg("vec3l", String(f["rot"])), scale: parseArg("vec3l", String(f["scale"])) }, "Position");
        }
        catch (e) {
            this.say(e.message);
        }
    }
    async duplicate() { const o = this.view.scene.bodies.find((x) => x.id === this.activeBody)?.object; if (o)
        await this.op("duplicate_object", { object: o }, "Duplicate"); }
    async deleteSelected() {
        this.editSelection("delete", "Delete");
    }
    async undo() { const r = await this.call(() => this.api.undo(this.sid)); if (r) {
        this.apply(r);
        this.say(`Undid: ${r.undone}`);
    } }
    async redo() { const r = await this.call(() => this.api.redo(this.sid)); if (r) {
        this.apply(r);
        this.say(`Redid: ${r.redone}`);
    } }
    async save(asNew) {
        const s = this.view.status;
        let path;
        if (asNew || !s.path) {
            const name = await promptDialog({ title: "Save model", label: "File name", value: `${s.name}.sgeo`, confirmLabel: "Save", validate: (v) => (v.trim() ? null : "Write a file name") });
            if (!name)
                return false;
            path = name.trim().endsWith(".sgeo") ? name.trim() : `${name.trim()}.sgeo`;
        }
        const r = await this.call(() => this.api.save(this.sid, path ? { path } : {}));
        if (!r)
            return false;
        const v = await this.call(() => this.api.state(this.sid));
        if (v)
            this.apply(v);
        toast(`Saved ${r.path}`, { kind: "info" });
        return true;
    }
    async exportGame() {
        const file = await this.call(() => store.api.download(`/modeller/${this.sid}/export_game`));
        if (!file)
            return;
        saveBlob(file.blob, file.filename);
        toast(`Exported ${file.filename}`, { kind: "info" });
    }
    async newModel() {
        if (this.view.status.dirty && !(await confirmDialog({ title: "Start another model", message: "The model has unsaved changes. Close it without saving and start another?", confirmLabel: "Close without saving", danger: true })))
            return;
        await this.closeWorkspace(true);
        ModellerWorkspace.launch().catch(() => undefined);
    }
    async openOther() { await this.newModel(); }
    async closeWorkspace(discard = false) {
        if (this.closed)
            return;
        if (!discard && this.view.status.dirty) {
            const save = await confirmDialog({ title: "Close Modeller", message: "The model has unsaved changes. Save it before closing?", confirmLabel: "Save and close" });
            if (save) {
                if (!(await this.save(false)))
                    return;
            }
            else if (!(await confirmDialog({ title: "Close without saving", message: "Close Modeller and lose the unsaved changes?", confirmLabel: "Close without saving", danger: true })))
                return;
        }
        await this.call(() => this.api.close(this.sid, true), true);
        this.closed = true;
        window.clearInterval(this.timer);
        this.sizeWatch?.disconnect();
        this.bar.dispose();
        this.offStore?.();
        window.removeEventListener("keydown", this.keyHandler);
        window.removeEventListener("beforeunload", this.unloadHandler);
        window.removeEventListener("resize", this.fitToScreen);
        this.root.remove();
        if (ModellerWorkspace.current === this)
            ModellerWorkspace.current = null;
    }
    // ------------------------------------------------------------------------------------------------------- connections
    async checkUpload() {
        const r = await this.call(() => this.api.check(this.sid));
        if (!r)
            return;
        if (!r.ok) {
            toast(r.reason ?? "The model cannot be sent.", { kind: "error", timeoutMs: 12000 });
            this.say(`${r.reason ?? "The model cannot be sent."}${r.problems?.length ? " " + r.problems.join(" ") : ""}`);
            return;
        }
        this.say(`Ready to send: ${r.pieces?.length ?? 0} piece${r.pieces?.length === 1 ? "" : "s"}.${r.warnings?.length ? " " + r.warnings.join(" ") : ""}`);
    }
    sending = false;
    async send(close) {
        if (!this.info.project.open) {
            toast("Open a project in SPADRA first; sending needs one.", { kind: "info" });
            return;
        }
        const f = await formDialog("Send to SPADRA", [
            { key: "mode", label: "Link", kind: "select", value: "embedded", options: [["static", "Static: a plain copy"], ["embedded", "Embedded: keeps the model inside the project so it can be edited and updated"], ["linked", "Linked: follows the saved file"]] },
            { key: "name", label: "Object name", kind: "text", value: this.view.status.name },
            { key: "at", label: `Where (x, y, z in the project's unit)`, kind: "text", value: "0, 0, 0" }
        ], "Send");
        if (!f)
            return;
        let at;
        try {
            at = parseArg("vec3l", String(f["at"]));
        }
        catch (e) {
            this.say(e.message);
            return;
        }
        if (this.sending) {
            toast("Still sending the model. Wait for it to finish.", { kind: "info" });
            return;
        }
        this.sending = true;
        toast("Sending the model to SPADRA…", { kind: "info", timeoutMs: 4000 });
        this.say("Sending to SPADRA…");
        let r;
        try {
            r = await this.call(() => this.api.send(this.sid, { mode: String(f["mode"]), name: String(f["name"]), at: at, close, expected_revision: undefined }));
        }
        finally {
            this.sending = false;
        }
        if (!r)
            return;
        await store.refresh(); // the project view shows the new objects now, as it does after a Profiler upload
        for (const w of r.warnings)
            toast(w, { kind: "info", timeoutMs: 9000 });
        const n = r.result.ids?.length ?? 1, where = String(f["at"]).trim();
        const done = `Sent to SPADRA: ${n} object${n === 1 ? "" : "s"} placed at ${where} (the project's unit). They are in the project tree.`;
        toast(r.closed ? `${done} Modeller closed.` : done, { kind: "ok", timeoutMs: 7000 });
        this.say(done);
        if (r.closed) {
            this.closed = true;
            window.clearInterval(this.timer);
            this.bar.dispose();
            this.offStore?.();
            window.removeEventListener("keydown", this.keyHandler);
            window.removeEventListener("beforeunload", this.unloadHandler);
            window.removeEventListener("resize", this.fitToScreen);
            this.root.remove();
            if (ModellerWorkspace.current === this)
                ModellerWorkspace.current = null;
        }
        else if (r.close_blocked)
            toast(`Modeller stays open: ${r.close_blocked}.`, { kind: "info" });
    }
    async fromProfiler() {
        const pinfo = await this.call(() => new ProfilerApi(store.api).info());
        if (!pinfo)
            return;
        const options = [...pinfo.open.map((s) => [`sid:${s.id}`, `Open: ${s.name}`]), ...pinfo.profiles.map((p) => [`path:${p.path}`, `File: ${p.name}`])];
        if (!options.length) {
            toast("There is no Profiler drawing yet. Draw one in Profiler (Plug-ins → Profiler) first.", { kind: "info" });
            return;
        }
        const f = await formDialog("Make a body from a Profiler drawing", [
            { key: "from", label: "Drawing", kind: "select", value: options[0][0], options },
            { key: "kind", label: "Make it by", kind: "select", value: "extrude", options: [["extrude", "Extruding it"], ["revolve", "Revolving it"]] },
            { key: "depth", label: `Depth (${this.unit()})`, kind: "text", value: "1000", show: (v) => v["kind"] === "extrude" },
            { key: "angle", label: "Angle (degrees)", kind: "text", value: "360", show: (v) => v["kind"] === "revolve" },
            { key: "plane", label: "Draw it on", kind: "select", value: "xy", options: [["xy", "Plan (xy)"], ["xz", "Front (xz)"], ["yz", "Side (yz)"]] }
        ], "Make");
        if (!f)
            return;
        const [kind, ref] = String(f["from"]).split(/:(.*)/s);
        try {
            const r = await this.call(() => this.api.importProfile(this.sid, { from: kind === "sid" ? { sid: ref } : { path: ref }, kind: String(f["kind"]), plane: String(f["plane"]),
                ...(f["kind"] === "extrude" ? { depth: parseArg("length", String(f["depth"])) } : { angle: parseArg("angle", String(f["angle"])), axis_point: [0, 0, 0], axis_dir: [0, 0, 1] }) }));
            if (r) {
                const v = await this.call(() => this.api.state(this.sid));
                if (v)
                    this.apply(v, true);
                this.say("Made from the Profiler drawing. If the drawing changes, use Connect → Refresh profile.");
            }
        }
        catch (e) {
            this.say(e.message);
        }
    }
    profileSource() {
        const o = this.view.scene.objects.find((x) => x.id === this.view.scene.bodies.find((b) => b.id === this.activeBody)?.object);
        return o?.profile_source ?? null;
    }
    async refreshProfile() {
        const src = this.profileSource();
        const body = this.activeBody;
        if (!src || !body)
            return;
        const pinfo = await this.call(() => new ProfilerApi(store.api).info());
        if (!pinfo)
            return;
        const options = [...pinfo.open.map((s) => [`sid:${s.id}`, `Open: ${s.name}`]), ...pinfo.profiles.map((p) => [`path:${p.path}`, `File: ${p.name}`])];
        if (!options.length) {
            toast("The drawing this body came from is not open and no Profiler file was found.", { kind: "info" });
            return;
        }
        const f = await formDialog("Refresh from Profiler", [{ key: "from", label: "Drawing", kind: "select", value: (options.find(([v]) => v.startsWith("sid:") && pinfo.open.some((s) => `sid:${s.id}` === v && s.name === src.sketch_name)) ?? options[0])[0], options }], "Refresh");
        if (!f)
            return;
        const [kind, ref] = String(f["from"]).split(/:(.*)/s);
        const r = await this.call(() => this.api.refreshProfile(this.sid, { body, from: kind === "sid" ? { sid: ref } : { path: ref } }));
        if (!r)
            return;
        const v = await this.call(() => this.api.state(this.sid));
        if (v)
            this.apply(v);
        this.say("Refreshed from the drawing. The modifiers are unchanged.");
    }
    // ------------------------------------------------------------------------------------------------ recovered features
    async reload() { const v = await this.call(() => this.api.state(this.sid)); if (v)
        this.apply(v); }
    async recoverFeatures() {
        const body = this.activeBody;
        if (!body)
            return;
        const b = this.view.scene.bodies.find((x) => x.id === body), name = this.view.scene.objects.find((o) => o.id === b?.object)?.name ?? this.bodyName(body);
        await recoverFeaturesDialog(store, { session: this.sid, body, name, changed: () => { void this.reload(); } });
    }
    async editSketch(body) {
        const r = await this.call(() => this.api.sketchToProfiler(this.sid, { body }));
        if (!r)
            return;
        this.drawings.set(body, r.profiler.status.id);
        this.renderPanels();
        this.say("Change the sketch in Profiler, then press Update from sketch here.");
        await openProfiler(r.profiler.status.id);
    }
    async updateFromSketch(body, sid) {
        const r = await this.call(() => this.api.refreshProfile(this.sid, { body, from: { sid } }));
        if (!r)
            return;
        this.applyOp(r);
        await this.reload();
        this.say(r.changed ? "The part follows the changed sketch. Ctrl+Z takes it back." : "The sketch is the same as before; nothing changed.");
    }
    featureList(object) {
        const rec = this.view.scene.objects.find((o) => o.id === object)?.recovered;
        if (!rec)
            return null;
        return h("div", {}, h("strong", { text: "Recovered features" }), h("p", { class: "note", text: rec.validated ? "Validated against the input when it was added." : "Not validated: added by your choice." }), ...rec.features.map((f) => {
            const drawn = this.drawings.get(f.body);
            return h("div", { class: "pf-check", attrs: { role: "group", "aria-label": f.feature } }, h("div", { class: "pf-row" }, f.modifier ? h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": `${f.enabled ? "Turn off" : "Turn on"} ${f.feature}`, title: f.enabled ? "Turn off" : "Turn on", "aria-pressed": String(f.enabled) },
                on: { click: () => { void this.op("edit_modifier", { modifier: f.modifier, enabled: !f.enabled }, f.feature); } } }, glyph(f.enabled ? "pf-eye" : "pf-eye-off")) : null, h("span", { text: featureTitle(f) })), ...featureParams(f, this.view.params.parameters).map((p) => h("div", { class: "pf-kv" }, h("span", { class: "muted", text: p.name }), h("button", { class: "pf-value", type: "button", text: String(+Number(p.value).toPrecision(8)), attrs: { "aria-label": `Change ${p.name}` }, on: { click: () => { void this.setParam(p.key); } } }))), f.sketch ? h("div", { class: "pf-row" }, h("button", { class: "btn", type: "button", text: "Edit sketch", attrs: { "aria-label": `Edit the sketch of ${f.feature}`, title: "Open the sketch in Profiler as lines, arcs and circles" }, on: { click: () => { void this.editSketch(f.body); } } }), drawn ? h("button", { class: "btn primary", type: "button", text: "Update from sketch", attrs: { "aria-label": `Update ${f.feature} from its sketch` }, on: { click: () => { void this.updateFromSketch(f.body, drawn); } } }) : null) : null);
        }));
    }
    // ------------------------------------------------------------------------------------------------ checks before a simulation
    async checkReadiness() {
        const body = this.activeBody;
        if (!body)
            return;
        this.rightTab = "check";
        const size = Number(this.elementSize), marks = this.marks.get(body);
        const r = await this.call(() => this.api.op(this.sid, "readiness", { body, spec: { unit: this.unit(), ...(this.elementSize.trim() ? { element_size: Number.isFinite(size) ? size : this.elementSize } : {}), ...(marks?.length ? { boundaries: marks } : {}) } }));
        if (r) {
            this.ready = { ...r.result, revision: r.revision };
            this.say(`${r.result.name}: ${readinessSummary(r.result)}`);
        }
        this.renderPanels();
    }
    async checkClashes() {
        this.rightTab = "check";
        const gap = Number(this.clearance.trim() || "0");
        if (!(gap >= 0)) {
            this.say("Write the clearance as a number of zero or more.");
            this.renderPanels();
            return;
        }
        const r = await this.call(() => this.api.op(this.sid, "interference", { clearance: gap }));
        if (r) {
            this.clash = { ...r.result, revision: r.revision };
            this.say(interferenceSummary(r.result));
        }
        this.renderPanels();
    }
    mark(kind) {
        const body = this.activeBody;
        if (!body)
            return;
        const faces = facesOf(body, this.vp.selectedFaceKeys());
        if (!faces.length) {
            this.say("Select one or more faces first (choose Face at the bottom of the window).");
            return;
        }
        const list = this.marks.get(body) ?? [];
        list.push({ name: `${kind === "support" ? "Support" : "Load"} ${list.filter((m) => m.kind === kind).length + 1}`, kind, faces });
        this.marks.set(body, list);
        void this.checkReadiness();
    }
    async labelledMesh() {
        const body = this.activeBody;
        if (!body)
            return;
        const r = await this.call(() => this.api.op(this.sid, "labelled_mesh", { body }));
        if (!r)
            return;
        const name = `${this.bodyName(body).replace(/[^\p{L}\p{N}._-]+/gu, "_") || "body"}_labelled_mesh.json`;
        saveBlob(new Blob([JSON.stringify(r.result)], { type: "application/json" }), name);
        toast(`Saved ${name}`, { kind: "info" });
    }
    readinessPanel() {
        const body = this.activeBody, r = this.ready?.body === body ? this.ready : null, marks = (body && this.marks.get(body)) || [], c = this.clash, now = this.view.status.revision;
        const size = h("input", { type: "text", value: this.elementSize, attrs: { "aria-label": `Element size (${this.unit()})`, placeholder: "optional", inputmode: "decimal" }, css: { width: "6rem" } });
        size.addEventListener("change", () => { this.elementSize = size.value; });
        const gap = h("input", { type: "text", value: this.clearance, attrs: { "aria-label": `Clearance (${this.unit()})`, placeholder: "0", inputmode: "decimal" }, css: { width: "6rem" } });
        gap.addEventListener("change", () => { this.clearance = gap.value; });
        const old = (rev) => rev === now ? null : h("p", { class: "note", text: "The model has changed since; check again." });
        const btn = (label, run, off = false) => h("button", { class: "btn", type: "button", text: label, disabled: off, on: { click: run } });
        return h("div", {}, h("div", { class: "pf-check", attrs: { role: "group", "aria-label": "Simulation check" } }, h("strong", { text: "Simulation check" }), h("div", { class: "pf-kv" }, h("span", { class: "muted", text: `Element size (${this.unit()})` }), size), h("div", { class: "pf-row" }, btn("Check body", () => { void this.checkReadiness(); }, !body), btn("Faces are a support", () => { this.mark("support"); }, !body), btn("Faces carry a load", () => { this.mark("load"); }, !body)), ...marks.map((m, i) => h("div", { class: "pf-row" }, h("span", { text: `${m.name}: ${m.faces.length} face${m.faces.length === 1 ? "" : "s"}` }), h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": `Remove ${m.name}`, title: "Remove" }, on: { click: () => { marks.splice(i, 1); this.renderPanels(); } } }, glyph("trash")))), ...(r ? [h("p", { attrs: { role: "status" }, text: readinessSummary(r) }), ...r.stages.map((x) => h("div", { class: `pf-issue ${x.state === "failed" ? "error" : x.state === "warning" ? "warning" : "info"}`, text: stageLine(x) })), h("p", { class: "note", text: r.scope }), old(r.revision)] : [])), h("div", { class: "pf-check", attrs: { role: "group", "aria-label": "Clashes" } }, h("strong", { text: "Clashes" }), h("div", { class: "pf-kv" }, h("span", { class: "muted", text: `Clearance (${this.unit()})` }), gap), h("div", { class: "pf-row" }, btn("Compare visible bodies", () => { void this.checkClashes(); }, this.view.scene.bodies.length < 2)), ...(c ? [h("p", { attrs: { role: "status" }, text: interferenceSummary(c) }), ...c.pairs.map((p) => h("div", { class: `pf-issue ${p.state === "overlap" || p.state === "crossing" ? "error" : p.state === "too_close" ? "warning" : "info"}`, text: pairLine(p, c.unit) })),
            ...c.not_assessed.map((p) => h("div", { class: "pf-issue warning", text: `○ ${p.names[0]} and ${p.names[1]} could not be measured: ${p.reason}` })), old(c.revision)] : [])));
    }
    async sectionToProfiler() {
        const body = this.activeBody;
        if (!body)
            return;
        const f = await formDialog("Section to Profiler", [{ key: "axis", label: "Cut across", kind: "select", value: "z", options: [["z", "Height (z)"], ["x", "Length (x)"], ["y", "Width (y)"]] }, { key: "offset", label: `At (${this.unit()})`, kind: "text", value: "0" }], "Cut");
        if (!f)
            return;
        let offset;
        try {
            offset = parseArg("length", String(f["offset"]));
        }
        catch (e) {
            this.say(e.message);
            return;
        }
        if (typeof offset !== "number") {
            this.say("Write the position of the cut as a number.");
            return;
        }
        const r = await this.call(() => this.api.sectionToProfiler(this.sid, { body, axis: String(f["axis"]), offset }));
        if (!r)
            return;
        toast(`The outline (${r.loops} loop${r.loops === 1 ? "" : "s"}${r.open_surface ? ", from an open surface" : ""}) is open in Profiler as “${r.profiler.status.name}”. Choose it under “Continue”.`, { kind: "info", timeoutMs: 10000 });
        void openProfiler();
    }
    async saveToLibrary() {
        const f = await formDialog("Save to library", [{ key: "name", label: "Name", kind: "text", value: this.view.status.name }, { key: "category", label: "Category", kind: "select", value: this.info.categories[0] ?? "generic", options: this.info.categories.map((c) => [c, c]) }], "Save");
        if (!f)
            return;
        const r = await this.call(() => store.api.post("/modeller/library/add", { sid: this.sid, name: String(f["name"]), category: String(f["category"]) }));
        if (r)
            toast("Saved to the library.", { kind: "info" });
    }
    // ------------------------------------------------------------------------------------------------------------ panels
    renderPanels() {
        if (this.draft)
            return;
        const tab = (cur, id, label, set) => h("button", { class: "pf-ptab", type: "button", attrs: { role: "tab", "aria-selected": String(cur === id) }, text: label, on: { click: set } });
        replace(this.leftEl, h("div", { class: "pf-ptabs", attrs: { role: "tablist" } }, tab(this.leftTab, "objects", "Objects", () => { this.leftTab = "objects"; this.renderPanels(); }), tab(this.leftTab, "params", "Parameters", () => { this.leftTab = "params"; this.renderPanels(); })), this.leftTab === "objects" ? this.objectsPanel() : this.paramsPanel());
        replace(this.rightEl, h("div", { class: "pf-ptabs", attrs: { role: "tablist" } }, tab(this.rightTab, "props", "Properties", () => { this.rightTab = "props"; this.renderPanels(); }), tab(this.rightTab, "stack", "Stack", () => { this.rightTab = "stack"; this.renderPanels(); }), tab(this.rightTab, "check", "Check", () => { this.rightTab = "check"; this.renderPanels(); }), tab(this.rightTab, "constraints", "Constraints", () => { this.rightTab = "constraints"; this.renderPanels(); void this.loadConstraints(); }), tab(this.rightTab, "assist", "Assistant", () => { this.rightTab = "assist"; this.renderPanels(); void this.loadAssistant(); })), this.rightTab === "props" ? this.propsPanel() : this.rightTab === "stack" ? this.stackPanel() : this.rightTab === "check" ? this.checkPanel() : this.rightTab === "constraints" ? this.constraintsPanel() : this.assistPanel());
    }
    objectsPanel() {
        const sc = this.view.scene;
        if (!sc.objects.length)
            return h("div", { class: "pf-panel-body" }, h("p", { class: "note", text: "No objects yet. Use Create in the ribbon." }));
        return h("div", { class: "pf-panel-body" }, ...sc.objects.map((o) => {
            const b = o.bodies[0];
            const bad = (this.view.diagnostics.bodies[b ?? ""]?.issues ?? []).some((i) => i.severity === "error");
            return h("div", { class: `pf-row${b && b === this.activeBody ? " on" : ""}` }, h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": `${o.visible ? "Hide" : "Show"} ${o.name}`, title: o.visible ? "Hide" : "Show" }, on: { click: () => { void this.op("set_object", { object: o.id, visible: !o.visible }, o.visible ? "Hide" : "Show"); } } }, glyph(o.visible ? "pf-eye" : "pf-eye-off")), h("button", { class: "pf-name", type: "button", text: (o.locked ? "[Locked] " : o.pinned ? "[Pinned] " : "") + o.name,
                attrs: { title: o.parent ? "Child of " + sc.objects.find(p => p.id === o.parent)?.name : o.name },
                on: { click: e => {
                        if (!b)
                            return;
                        this.cancelDraft();
                        const sel = this.vp.interaction.selection;
                        sel.setMode("object", this.vp.bodies);
                        const mouse = e;
                        sel.apply({ body: b, id: o.id }, mouse.ctrlKey && mouse.shiftKey ? "remove" : mouse.shiftKey ? "add" : mouse.ctrlKey ? "toggle" : "replace");
                        this.onSelection();
                        this.vp.schedule();
                    } } }), bad ? h("span", { class: "chip warn", text: "invalid" }) : null, h("small", { class: "muted", text: o.parent ? "Child of " + sc.objects.find(p => p.id === o.parent)?.name : o.category }));
        }));
    }
    paramsPanel() {
        const ps = this.view.params.parameters;
        return h("div", { class: "pf-panel-body" }, h("button", { class: "btn", type: "button", on: { click: () => { void this.defineParam(); } } }, glyph("plus"), "New parameter"), ps.length ? null : h("p", { class: "note", text: "No parameters yet. A parameter is a named value or formula that any dimension can use; change it and the model follows." }), ...ps.map((p) => h("div", { class: "pf-row" }, h("div", {}, h("strong", { text: p.name }), h("small", { class: "muted", text: ` ${p.type}${p.scope !== "document" ? ` · ${p.scope}` : ""}` })), h("button", { class: "pf-value", type: "button", text: p.valid ? (p.expression ? `${p.expression} = ${+Number(p.value).toPrecision(8)}` : String(+Number(p.value).toPrecision(8))) : `⚠ ${p.error ?? "invalid"}`, attrs: { title: p.used_by.length ? `Used by ${p.used_by.join(", ")}` : "Not used yet" }, disabled: p.read_only, on: { click: () => { void this.setParam(p.key); } } }), p.used_by.length === 0 && !p.read_only ? h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": `Delete ${p.name}`, title: "Delete this parameter" }, on: { click: () => { void this.op("delete_param", { key: p.key }, "Delete parameter"); } } }, glyph("trash")) : null)));
    }
    draft = null;
    cancelDraft() {
        if (!this.draft)
            return;
        this.draft = null;
        this.vp.setScene(this.view.scene, false);
        this.renderPanels();
        this.say("Preview cancelled.");
    }
    targets() {
        const sel = this.vp.interaction.selection, mode = sel.mode, sc = this.view.scene;
        const objects = sel.objects(), whole = mode === "object";
        const bodies = sc.bodies.filter(b => whole ? objects.has(b.object) : sel.ids(b.id).size);
        return { sel, mode, sc, objects, whole, bodies };
    }
    contextMenu(anchor, x, y) {
        this.cancelDraft();
        const { sel, mode, sc, objects, whole, bodies } = this.targets();
        const locked = new Set(sc.objects.filter(o => o.locked).map(o => o.id));
        const pinned = new Set(sc.objects.filter(o => o.pinned).map(o => o.id));
        const any = bodies.length > 0;
        const allPinned = any && bodies.every(b => whole ? pinned.has(b.object) : [...sel.ids(b.id)].every(id => b.pins?.[mode]?.includes(id)));
        const editable = any && bodies.every(b => b.editable);
        const blocked = bodies.some(b => {
            if (locked.has(b.object) || pinned.has(b.object))
                return true;
            const placed = this.vp.bodies.find(p => p.id === b.id);
            if (!placed || !b.pins)
                return false;
            const moving = new Set(verticesOf(placed, mode, sel.ids(b.id)));
            return ["vertex", "edge", "face"].some(m => (b.pins?.[m]?.length ?? 0) > 0 &&
                (whole || verticesOf(placed, m, new Set(b.pins?.[m])).some(v => moving.has(v))));
        });
        const can = any && !blocked, mesh = can && editable;
        const pair = mode === "vertex" && mesh && bodies.every(b => sel.ids(b.id).size >= 2);
        const connect = pair && bodies.every(b => {
            const placed = this.vp.bodies.find(p => p.id === b.id);
            if (!placed)
                return false;
            const t = buildTopology(placed), ids = [...sel.ids(b.id)];
            return ids.slice(1).every((v, i) => {
                const u = ids[i];
                return !t.edgeVertices.has(edgeKey(u, v)) &&
                    t.vertexFaces.get(u)?.filter(f => t.vertexFaces.get(v)?.includes(f)).length === 1;
            });
        });
        const item = (label, enabled, op) => ({ label, disabled: !enabled, run: () => this.editSelection(op, label) });
        const state = (label, enabled, action) => ({
            label, disabled: !enabled, run: () => {
                const groups = Object.fromEntries(bodies.map(b => [b.id, whole ? [b.object] : [...sel.ids(b.id)]]));
                void this.op("selection_state", { action, mode, groups }, label);
            }
        });
        openMenu(anchor, [
            item("Make editable", can && !editable, "convert_to_mesh"),
            ...(mode === "vertex" ? [item("Merge vertices", pair, "merge_vertices"), item("Connect vertices", connect, "connect_vertices")] : []),
            ...(mode === "edge" ? [item("Split edge", mesh, "split_edge")] : []),
            ...(mode === "face" ? [item("Split face", mesh, "subdivide_faces")] : []),
            item("Subdivide", mesh && mode !== "vertex", mode === "edge" ? "split_edge" : "subdivide_faces"),
            "separator",
            { label: "Move / Displace", disabled: !can || (!whole && !editable), run: () => this.vp.setTool({ kind: "move" }) },
            item("Move by coordinates", can && (whole || editable), "move"),
            item("Delete", can && (whole || editable), "delete"),
            item("Clone", whole && any, "clone"),
            state(allPinned ? "Unpin" : "Pin", any && bodies.every(b => !locked.has(b.object)), allPinned ? "unpin" : "pin"),
            item("Make child", whole && objects.size >= 2 && can, "reparent_object"),
            "separator", state("Hide", any, "hide"), state("Unhide all", !!sc.view.hidden, "unhide"),
            sc.view.isolation ? state("Exit isolation", true, "exit") : state("Isolate", any, "isolate"),
        ], { label: "Modeller selection", at: { x, y } });
    }
    editSelection(op, label) {
        this.cancelDraft();
        const { sel, mode, sc, objects, whole, bodies } = this.targets(), rev = sc.revision;
        if (!bodies.length) {
            this.say("Select geometry first.");
            return;
        }
        const roots = [...objects].filter(id => {
            let parent = sc.objects.find(o => o.id === id)?.parent;
            while (parent) {
                if (objects.has(parent))
                    return false;
                parent = sc.objects.find(o => o.id === parent)?.parent;
            }
            return true;
        });
        if (op === "delete")
            op = whole ? "delete_object" : mode === "face" ? "delete_faces" : "delete_components";
        if (op !== "convert_to_mesh" && (!whole || op === "subdivide_faces") && bodies.some(b => !b.editable)) {
            this.say("Make the selection editable first.");
            return;
        }
        const panel = h("div", { class: "pf-panel-body" }, h("strong", { text: "Properties · " + label }));
        const note = (text) => panel.append(h("p", { class: "note", text }));
        if (op === "convert_to_mesh")
            note("Bakes the current shape. Live parameters, linked geometry and modifiers stop driving it. An archive is retained. Undo restores the original.");
        if (op === "delete_components")
            note("Also removes incident faces. This can leave open boundaries.");
        if (op === "delete_object")
            note("Also deletes child objects.");
        if (op === "connect_vertices")
            note("Connect corners in selection order across their shared faces.");
        const field = (name, control) => panel.append(h("label", { class: "pf-kv" }, h("span", { text: name }), control));
        const choice = (name, options) => {
            const c = h("select", { attrs: { "aria-label": name } });
            for (const value of options)
                c.add(new Option(sc.objects.find(o => o.id === value)?.name ?? value, value));
            field(name, c);
            return c;
        };
        const number = (name, value) => {
            const c = h("input", { type: "number", value: String(value), attrs: { step: "any", "aria-label": name } });
            c.style.width = "95px";
            field(name, c);
            return c;
        };
        const method = op === "merge_vertices" ? choice("Merge at", ["center", "first", "last", "position"]) :
            op === "subdivide_faces" ? choice("Pattern", ["quad", "fan", "triangles"]) :
                op === "clone" ? choice("Clone type", ["Independent", "Instance"]) :
                    op === "reparent_object" ? choice("Parent", [...objects].reverse()) : null;
        const count = op === "split_edge" ? number("Segments", 2) : null;
        if (count) {
            count.min = "2";
            count.max = "65";
            count.step = "1";
            const slider = h("input", { type: "range", attrs: { min: "2", max: "65", "aria-label": "Segment slider" } });
            slider.value = "2";
            slider.oninput = () => { count.value = slider.value; };
            count.oninput = () => { slider.value = count.value; };
            panel.append(slider);
        }
        const xyz = [];
        if (["move", "merge_vertices", "clone"].includes(op)) {
            note((op === "merge_vertices" ? "Position in local" : op === "clone" ? "Offset in parent" : "Displacement in world") + " coordinates (" + this.unit() + ")");
            for (const axis of ["X", "Y", "Z"])
                xyz.push(number(axis, op === "clone" && axis === "X" ? this.vp.interaction.snapStep() || 100 : 0));
        }
        const build = () => {
            const delta = xyz.map(c => c.valueAsNumber);
            if (delta.some(v => !Number.isFinite(v)))
                throw new Error("Enter finite coordinates.");
            if (op === "move" && whole)
                return [{ op: "move_objects", args: { objects: [...objects], delta } }];
            if (op === "clone" || op === "delete_object")
                return roots.map(object => ({
                    op: op === "clone" ? method?.value === "Instance" ? "link_object" : "duplicate_object" : op, args: { object, offset: delta }
                }));
            if (op === "reparent_object")
                return [...objects].filter(id => id !== method?.value).map(object => ({ op, args: { object, parent: method?.value } }));
            return bodies.filter(b => op !== "convert_to_mesh" || !b.editable).map(b => {
                if (op === "move") {
                    const result = moveOp(this.vp.bodies.find(p => p.id === b.id), mode, sel.ids(b.id), delta);
                    if ("problem" in result)
                        throw new Error(result.problem);
                    return result;
                }
                const args = { body: b.id };
                if (whole)
                    args.whole = true;
                else
                    args[mode === "vertex" ? "vertices" : mode + "s"] = [...sel.ids(b.id)];
                if (count)
                    args.segments = count.valueAsNumber;
                if (op === "merge_vertices")
                    args.at = method?.value === "position" ? delta : method?.value;
                if (op === "subdivide_faces")
                    args.mode = method?.value;
                return { op, args };
            });
        };
        const message = h("p", { class: "note" }), apply = h("button", { type: "button", text: "Apply", disabled: true });
        const cancel = h("button", { type: "button", text: "Cancel" });
        panel.append(message, apply, cancel);
        this.draft = panel;
        this.rightTab = "props";
        replace(this.rightEl, panel);
        let version = 0, timer = 0, args;
        const update = () => {
            const ticket = ++version;
            const live = () => this.draft === panel && ticket === version;
            apply.disabled = true;
            message.textContent = "Previewing…";
            if (op === "merge_vertices")
                for (const c of xyz)
                    c.disabled = method?.value !== "position";
            window.clearTimeout(timer);
            timer = window.setTimeout(async () => {
                if (!live())
                    return;
                try {
                    const next = { items: build() };
                    const result = await this.api.preview(this.sid, "edit_selection", next);
                    if (!live())
                        return;
                    if (result.scene.revision !== rev)
                        throw new Error("Model changed. Select again.");
                    this.vp.setScene(result.scene, false, true);
                    args = next;
                    const lost = result.scene.lost_refs?.filter(id => !sc.lost_refs?.includes(id)) ?? [];
                    apply.disabled = false;
                    message.textContent = lost.length ? "References will need rebinding: " + lost.join(", ") : "Preview · Apply or Esc to cancel";
                }
                catch (e) {
                    if (live()) {
                        this.vp.setScene(sc, false, true);
                        message.textContent = errorOf(e);
                    }
                }
            }, 80);
        };
        panel.oninput = update;
        cancel.onclick = () => this.cancelDraft();
        apply.onclick = async () => {
            apply.disabled = true;
            cancel.disabled = true;
            for (const c of panel.querySelectorAll("input,select"))
                c.disabled = true;
            const out = await this.call(() => this.api.op(this.sid, "edit_selection", args, { view: true, expected_revision: rev }));
            if (!out) {
                this.cancelDraft();
                return;
            }
            this.applyOp(out);
            this.say(label + " applied.");
        };
        update();
        cancel.focus();
    }
    propsPanel() {
        const b = this.view.scene.bodies.find((x) => x.id === this.activeBody);
        if (!b)
            return h("div", { class: "pf-panel-body" }, h("p", { class: "note", text: "Select an object to see its properties." }));
        const o = this.view.scene.objects.find((x) => x.id === b.object);
        const r = b.report;
        const faces = facesOf(b.id, this.vp.selectedFaceKeys());
        const row = (k, v) => h("div", { class: "pf-kv" }, h("span", { class: "muted", text: k }), h("span", { text: v }));
        const dims = this.stack?.base.args ?? {};
        const spec = this.catalog?.primitives[this.stack?.base.kind ?? ""]?.args ?? [];
        return h("div", { class: "pf-panel-body" }, h("strong", { text: b.name }), row("Kind", this.stack?.base.kind ?? "—"), row("Result", bodySummary(b)), r?.volume != null && r.class === "closed_solid" ? row("Volume", `${+r.volume.toPrecision(6)} ${this.unit()}³`) : null, r?.area != null ? row("Surface area", `${+r.area.toPrecision(6)} ${this.unit()}²`) : null, o ? row("Position", o.transform.pos.map((n) => formatLength(n, this.unit())).join(", ")) : null, this.measured(b.id), row("Selected faces", faces.length ? faces.slice(0, 6).join(", ") + (faces.length > 6 ? ` … (${faces.length})` : "") : "none"), spec.length ? h("div", {}, h("strong", { text: "Dimensions" }), ...spec.map((s) => h("div", { class: "pf-kv" }, h("span", { class: "muted", text: s.name.replace(/_/g, " ") }), h("button", { class: "pf-value", type: "button", text: showArg(s.type, dims[s.name] ?? s.default), on: { click: () => { void this.editDimension(b.id, s.name, s.type, dims[s.name] ?? s.default); } } })))) : null, this.featureList(b.object));
    }
    /** The size the body measures now (its bounding box), for shapes whose sizes are not parameters (B-rep, NURBS, edited meshes). */
    measured(body) {
        const bb = this.vp.bodies.find((x) => x.id === body)?.bounds;
        if (!bb)
            return null;
        const u = this.unit(), f = (i) => formatLength(bb[1][i] - bb[0][i], u);
        return h("div", { class: "pf-kv", attrs: { title: "Measured from the shape: width along x, depth along y, height along z" } }, h("span", { class: "muted", text: "Size (x × y × z)" }), h("span", { text: `${f(0)} × ${f(1)} × ${f(2)}` }));
    }
    async editDimension(body, name, type, current) {
        const f = await formDialog(`Change ${name.replace(/_/g, " ")}`, [{ key: "v", label: "Value or formula", kind: "text", value: showArg(type, current), note: "A number, or a formula that uses parameters, such as Width / 2" }], "Apply");
        if (!f)
            return;
        try {
            await this.op("set_dimension", { body, name, value: parseArg(type, String(f["v"])) }, `Change ${name}`);
        }
        catch (e) {
            this.say(e.message);
        }
    }
    stackPanel() {
        const st = this.stack;
        if (!st)
            return h("div", { class: "pf-panel-body" }, h("p", { class: "note", text: "Select an object to see the steps that make its shape." }));
        const step = (id) => st.steps.find((x) => x.id === id);
        return h("div", { class: "pf-panel-body" }, h("div", { class: "pf-row" }, h("strong", { text: `Base: ${st.base.kind}` })), ...(st.modifiers.length ? [] : [h("p", { class: "note", text: "No modifiers. Use Modify in the ribbon to twist, taper, array, mirror, panelize and more." })]), ...st.modifiers.map((m, i) => this.modifierRow(m, i, st.modifiers.length, step(m.id))), this.view.scene.objects.find((o) => o.id === this.view.scene.bodies.find((b) => b.id === this.activeBody)?.object)?.group ? null : null);
    }
    modifierRow(m, i, n, state) {
        const spec = this.catalog?.modifiers.find((x) => x.kind === m.kind);
        const btn = (label, icon, run, disabled = false) => h("button", { class: "iconbtn", type: "button", disabled, attrs: { "aria-label": `${label} ${m.name}`, title: label }, on: { click: run } }, glyph(icon));
        return h("div", { class: `pf-row${state?.status === "error" ? " bad" : ""}` }, btn(m.enabled ? "Turn off" : "Turn on", m.enabled ? "pf-eye" : "pf-eye-off", () => { void this.op("edit_modifier", { modifier: m.id, enabled: !m.enabled }, "Toggle modifier"); }), this.modifierBadge(m, spec), h("button", { class: "pf-name", type: "button", text: m.name, attrs: { title: modifierTooltip(spec?.label ?? m.name, spec?.doc) }, disabled: !spec?.args.length, on: { click: () => { void this.editModifier(m, spec?.args ?? []); } } }), state?.status === "error" ? h("span", { class: "chip warn", text: "error" }) : h("small", { class: "muted", text: state ? `${state.faces} faces` : "" }), btn("Move up", "chevron-up", () => { void this.op("move_modifier", { modifier: m.id, index: i - 1 }, "Move modifier"); }, i === 0), btn("Move down", "chevron-down", () => { void this.op("move_modifier", { modifier: m.id, index: i + 1 }, "Move modifier"); }, i === n - 1), btn("Remove", "trash", () => { void this.op("remove_modifier", { modifier: m.id }, "Remove modifier"); }));
    }
    /** The modifier's own icon (the one the Modify menu shows), with its name for a screen reader; nothing when the server has a modifier this build has no icon for. */
    modifierBadge(m, spec) {
        const ic = modifierIcon(m.kind, m.args);
        if (!ic)
            return null;
        return h("span", { class: "md-modicon", attrs: { role: "img", "aria-label": modifierLabel(m.kind, spec?.label ?? m.name, m.args), title: modifierTooltip(spec?.label ?? m.name, spec?.doc) } }, glyph(ic));
    }
    async editModifier(m, specs) {
        const f = await formDialog(`Edit ${m.name}`, fieldsFor(specs, m.args), "Apply");
        if (!f)
            return;
        try {
            await this.op("edit_modifier", { modifier: m.id, args: readArgs(specs, f) }, `Edit ${m.name}`);
        }
        catch (e) {
            this.say(e.message);
        }
    }
    checkPanel() {
        const rows = Object.entries(this.view.diagnostics.bodies);
        if (!rows.length)
            return h("div", { class: "pf-panel-body" }, h("p", { class: "note", text: "Nothing to check yet." }));
        return h("div", { class: "pf-panel-body" }, this.readinessPanel(), ...rows.map(([id, d]) => h("div", { class: "pf-check" }, h("strong", { text: this.bodyName(id) }), h("span", { class: `chip${d.ok ? "" : " warn"}`, text: d.ok ? "valid" : "problems" }), h("small", { class: "muted", text: `${d.class ?? "unchecked"} · ${d.faces} faces · ${d.components} piece${d.components === 1 ? "" : "s"}` }), ...(d.issues.length ? d.issues.map((i) => h("div", { class: `pf-issue ${i.severity}`, text: `${i.severity === "error" ? "Error" : i.severity === "warning" ? "Warning" : "Note"}: ${i.message}` })) : [h("p", { class: "note", text: "No problems found." })]))));
    }
    // ------------------------------------------------------------------------------------------------ constraints and dimensions
    async loadConstraints() {
        const r = await this.call(() => this.api.op(this.sid, "constraints", {}, { view: false }), true);
        if (r) {
            this.cons = r.result;
            if (this.rightTab === "constraints")
                this.renderPanels();
        }
    }
    async addConstraint(table) {
        const kinds = this.cons?.kinds;
        if (!kinds) {
            await this.loadConstraints();
            return;
        }
        const objects = this.view.scene.objects;
        if (!objects.length) {
            this.say("There are no objects to constrain yet.");
            return;
        }
        const active = this.view.scene.bodies.find((x) => x.id === this.activeBody)?.object;
        const f = await formDialog(table === "dimensions" ? "New dimension" : "New constraint", constraintFields(table, kinds, objects, this.unit(), active ? { first: active } : {}), "Add", table === "dimensions" ? "A dimension holds a distance or angle at a value you give (it moves the second object), or only reports it." : "A constraint keeps objects in a relationship; the second object moves to meet it.");
        if (!f)
            return;
        let args;
        try {
            args = readConstraint(table, kinds, f);
        }
        catch (e) {
            this.say(e.message);
            return;
        }
        this.rightTab = "constraints";
        await this.op(table === "dimensions" ? "add_dimension" : "add_constraint", args, table === "dimensions" ? "Add dimension" : "Add constraint");
        await this.loadConstraints();
    }
    async editConstraintValue(row) {
        const kind = this.cons?.kinds[row.kind];
        if (!kind?.value)
            return;
        const f = await formDialog(`Change ${row.name ?? row.label}`, [{ key: "v", label: kind.value === "angle" ? "Angle (degrees)" : `Value (${this.unit()})`, kind: "text", value: row.expression ?? (row.value === null ? "" : String(+row.value.toPrecision(10))),
                note: "A number, or a formula that uses parameters, such as Width / 2" }], "Apply");
        if (!f)
            return;
        try {
            await this.op("edit_constraint", { id: row.id, value: parseArg(kind.value, String(f["v"])) }, "Change value");
        }
        catch (e) {
            this.say(e.message);
        }
        await this.loadConstraints();
    }
    async constraintOp(op, args, label) { await this.op(op, args, label); await this.loadConstraints(); }
    constraintsPanel() {
        const c = this.cons;
        const names = (id) => this.view.scene.objects.find((o) => o.id === id)?.name ?? id;
        if (!c)
            return h("div", { class: "pf-panel-body" }, h("p", { class: "note", text: "Loading constraints…" }));
        const activeObj = this.view.scene.bodies.find((x) => x.id === this.activeBody)?.object ?? null;
        const pinned = activeObj !== null && c.pinned.includes(activeObj);
        const free = c.freedom.free;
        const per = Object.entries(c.freedom.objects);
        return h("div", { class: "pf-panel-body" }, h("div", { class: "pf-actions" }, h("button", { class: "btn", type: "button", on: { click: () => { void this.addConstraint("constraints"); } } }, glyph("plus"), "Constraint"), h("button", { class: "btn", type: "button", on: { click: () => { void this.addConstraint("dimensions"); } } }, glyph("plus"), "Dimension"), h("button", { class: "btn", type: "button", disabled: activeObj === null, attrs: { title: pinned ? "Let the solver move this object again" : "Keep this object where it is; the solver moves the others around it" },
            on: { click: () => { if (activeObj)
                    void this.constraintOp("pin_object", { object: activeObj, pinned: !pinned }, pinned ? "Unpin" : "Pin"); } } }, pinned ? "Unpin object" : "Pin object")), h("p", { class: "note", text: c.items.length ? (per.length ? `Free motions left: ${free}. ${per.map(([o, n]) => `${names(o)}: ${n}`).join(" · ")}` : "No object is free to move.") : "No constraints yet. A constraint keeps two objects in a relationship; a dimension holds a distance or angle." }), c.pinned.length ? h("p", { class: "note", text: `Pinned: ${c.pinned.map(names).join(", ")}` }) : null, ...c.items.map((r) => {
            const kind = c.kinds[r.kind];
            const state = r.status === "ok" ? "" : r.status === "violated" ? "violated" : "broken";
            return h("div", { class: `pf-row md-con${state ? " bad" : ""}${r.enabled ? "" : " off"}` }, h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": `${r.enabled ? "Turn off" : "Turn on"} ${r.name ?? r.label}`, title: r.enabled ? "Turn off" : "Turn on" }, on: { click: () => { void this.constraintOp("edit_constraint", { id: r.id, enabled: !r.enabled }, "Toggle"); } } }, glyph(r.enabled ? "pf-eye" : "pf-eye-off")), h("div", { class: "grow" }, h("strong", { text: r.name ?? r.label }), h("small", { class: "muted", text: ` ${r.table === "dimensions" ? (r.driving ? "dimension" : "reference") : "constraint"}${r.move ? ` · moves ${names(r.move)}` : ""}` }), h("div", { class: "note", text: describeConstraint(r, kind, this.unit()) || (r.status === "ok" ? "holds" : "") })), state ? h("span", { class: "chip warn", text: state }) : null, kind?.value && r.value !== null && r.table === "constraints" || (kind?.value && r.driving) ? h("button", { class: "pf-value", type: "button", text: "Value…", attrs: { title: "Change the number or formula" }, on: { click: () => { void this.editConstraintValue(r); } } }) : null, r.table === "dimensions" && kind?.measure_only !== true ? h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": `${r.driving ? "Make a reference" : "Make driving"}: ${r.name ?? r.label}`, title: r.driving ? "Stop driving: only report the value" : "Drive the model to the value" },
                on: { click: () => { void this.constraintOp("edit_constraint", { id: r.id, driving: !r.driving }, "Change dimension"); } } }, glyph(r.driving ? "lock" : "pf-unlock")) : null, h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": `Remove ${r.name ?? r.label}`, title: "Remove" }, on: { click: () => { void this.constraintOp("remove_constraint", { id: r.id }, "Remove"); } } }, glyph("trash")));
        }));
    }
    async loadAssistant() { const a = await this.call(() => this.api.assistant(this.sid), true); if (a) {
        this.assist = a;
        this.renderPanels();
    } }
    assistPanel() {
        const a = this.assist;
        const input = h("input", { class: "pf-cmd", type: "text", placeholder: "Describe a change, e.g. Set Twist to 120 degrees", attrs: { "aria-label": "Ask the assistant", autocomplete: "off" } });
        const ask = async () => { const t = input.value.trim(); if (!t)
            return; input.value = ""; const r = await this.call(() => this.api.ask(this.sid, t)); if (r) {
            this.assist = r;
            this.renderPanels();
        } };
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") {
            e.preventDefault();
            void ask();
        } e.stopPropagation(); });
        const pending = new Map((a?.proposals ?? []).map((p) => [p.id, p]));
        return h("div", { class: "pf-panel-body" }, h("p", { class: "note", text: "The assistant matches your words to a fixed set of requests (it is not a language model). Anything it proposes is checked on a copy first and changes nothing until you approve it." }), input, ...(a?.messages ?? []).slice(-8).reverse().map((m) => {
            const p = m.proposal ? pending.get(m.proposal) : undefined;
            return h("div", { class: "pf-check" }, h("small", { class: "muted", text: m.request }), h("div", { text: m.body }), ...(p?.explanation ?? []).map((t) => h("small", { class: "note", text: t })), ...(p?.notes ?? []).map((t) => h("small", { class: "note", text: t })), p && p.state === "pending" ? h("div", { class: "pf-actions" }, h("button", { class: "btn primary", type: "button", on: { click: () => { void this.approve(p.id); } } }, "Approve"), h("button", { class: "btn", type: "button", on: { click: () => { void this.reject(p.id); } } }, "Reject")) : p ? h("span", { class: "chip", text: p.state }) : null);
        }));
    }
    async approve(pid) {
        const r = await this.call(() => this.api.approve(this.sid, pid));
        if (!r) {
            await this.loadAssistant();
            return;
        }
        this.assist = { proposals: r.proposals, messages: r.messages, language_model: r.language_model, capabilities: r.capabilities };
        this.apply(r, true);
        this.say("Applied. Undo reverts the whole proposal in one step.");
    }
    async reject(pid) { const r = await this.call(() => this.api.reject(this.sid, pid)); if (r) {
        this.assist = r;
        this.renderPanels();
    } }
}
export function openModeller() { return ModellerWorkspace.launch(); }
export { bodiesOf };
