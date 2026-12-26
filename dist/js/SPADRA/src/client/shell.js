/** The application shell: title bar, menu tabs, ribbon, document tabs, panels, status bar and the model-check toast. */
import { h, replace } from "../../../tools/web/src/dom.js";
import { glyph } from "../../../tools/web/src/icons.js";
import { openDialog, promptDialog, saveBlob, toast } from "../../../tools/web/src/ui.js";
import { openMenu } from "./menus.js";
import { Browser, iconFor } from "./browser.js";
import { beamAnalysisDialog } from "./engineering.js";
import { AssistantPanel } from "./assistant.js";
import { connectionsDialog } from "./connections.js";
import { agentsDialog, calculatorDialog, optimizationDialog, simulationDialog } from "./agents_ui.js";
import { quantitiesDialog } from "./quantities.js";
import { actionById, ChordReader, keymap, recordingKey, shortcutsDialog, tokenOf } from "./shortcuts.js";
import { diagnosticsDialog, jobChip, jobsDialog } from "./jobs_ui.js";
import { exportDialog, importDialog } from "./interchange.js";
import { familiesDialog, issueDialog, levelsDialog, newReportDialog, reportDialog } from "./project_ui.js";
import { optimizeDialog, scriptsDialog, stairDesignDialog } from "./parametric_ui.js";
import { reconstructDialog } from "./reconstruct_ui.js";
import { recoverFeaturesDialog } from "./recon_features_ui.js";
import { damagedProjectDialog, propertiesDialog, recoverDialog, recoverUnsavedDialog } from "./project_dialogs.js";
import { appearanceDialog, arrayDialog, releaseArray, modifierDialog, ensureClean, newProjectDialog, numberPrompt, openProjectDialog, reviewDialog } from "./dialogs.js";
import { moveReferenceDialog, deleteReferenceTree, referencePlaneDialog } from "./reference_ui.js";
import { mirrorElements } from "./transfer_ui.js";
import { downpipeDialog, drainageDialog, drainDialog, gutterDialog, roofEndDialog } from "./gutters.js";
import { curtainWallDialog } from "./curtainwall.js";
import { foundationDialog, foundationReportDialog, reinforceDialog } from "./foundations.js";
import { renderProperties } from "./properties.js";
import { ViewRangeFields } from "./view_range_ui.js";
import { ScheduleView } from "./schedule.js";
import { SheetView } from "./sheet.js";
import { printSheetsDialog } from "./print_ui.js";
import { flatten, openable, store } from "./store.js";
import { formatGridSize, UNIT_MM } from "./geom2d.js";
import { DrawingView } from "./view2d.js";
import { ModelView } from "./view3d.js";
import { snapshotDialog } from "./snapshot_ui.js";
import { historyDialog, regulationDialog } from "./regulation_ui.js";
import { attachDialog, chainDialog, detachDialog, groupDialog, linkDialog, relationshipsPanel, ungroup, unlinkDialog } from "./relationships_ui.js";
import { defaultSettings, renderSnapshot, sizeFor, SnapshotUnavailable } from "./snapshot_render.js";
import { Timeline } from "./timeline.js";
import { openProfiler } from "./profiler_ui.js";
import { ModellerWorkspace, openModeller } from "./modeller_ui.js";
const MENUS = ["File", "Edit", "View", "Insert", "Model", "Modifier", "Annotate", "Analyze", "Plug-ins", "Editor", "Collaborate"];
/** The Modifier ribbon's sections, in the order of the groups tools("Modifier") returns: title and icon. */
const MODIFIER_SECTIONS = [["Boolean & Cutting", "boolean"], ["Edge & Topology", "chamfer"], ["Deformation", "subdivision"],
    ["Transform & Pattern", "bend"], ["Form & Volume", "extrude"], ["Links", "link-chain"], ["Groups", "group"], ["Hosts", "attach"]];
const T = (id, label, icon, implemented, extra = {}) => ({ id, label, icon, implemented, ...extra });
const NOT_YET = "Not implemented yet.";
/** A control that is shown for the layout but does nothing yet, with the reason (or where the same thing is done today). */
const nope = (id, label, icon, note) => T(id, label, icon, false, note ? { note } : {});
export class Shell {
    menu = "Model";
    plugins = null;
    pluginsFailed = "";
    chords = new ChordReader(keymap);
    chordTimer = 0;
    browser = new Browser(store);
    drawing = new DrawingView(store);
    model = new ModelView(store);
    sheet = new SheetView(store);
    schedule = new ScheduleView(store);
    assistant = new AssistantPanel(store);
    timeline = new Timeline(store, () => (scene) => this.model.capture(scene), () => this.model.hasWebGl);
    title = h("header", { class: "titlebar" });
    menubar = h("nav", { class: "menubar", attrs: { role: "tablist", "aria-label": "Menu" } });
    ribbon = h("div", { class: "ribbon", attrs: { role: "toolbar", "aria-label": "Tools" } });
    tabs = h("div", { class: "doc-tabs", attrs: { role: "tablist", "aria-label": "Open views" } });
    props = h("div", { class: "panel-body" });
    status = h("footer", { class: "statusbar" });
    /** View Height and View Depth beside the grid controls of a floor plan: the plan's own view range, edited in place (see view_range_ui.ts). */
    rangeFields = new ViewRangeFields({
        unit: () => store.unit,
        apply: async (edit) => {
            const id = store.drawing?.view.id;
            return !!id && !!(await store.run("view.set_cut_plane", { id, key: edit.key, value: edit.value }));
        },
        showAll: () => { void store.select(null).then(() => { this.props.scrollTop = 0; this.props.querySelector("input, select, button")?.focus(); }); },
    });
    toastEl = h("aside", { class: "assistant", hidden: true, attrs: { role: "status" } });
    area = h("div", { class: "canvas-area" });
    empty = h("div", { class: "empty-stage", text: "Open a view from the Project Browser." });
    el = h("div", { id: "app" });
    /** Keep panel sizing within the shared workspace, without introducing another layout manager. */
    resizePanel(workspace, panel, side) {
        const key = side === "left" ? "spadra.browserWidth" : "spadra.propertiesWidth";
        const variable = side === "left" ? "--browser-width" : "--properties-width";
        try {
            const previous = Number(localStorage.getItem(key));
            if (previous >= 190 && previous <= 720)
                workspace.style.setProperty(variable, `${previous}px`);
        }
        catch { /* Private browsing: widths remain session-only. */ }
        const handle = h("div", { class: `panel-resizer ${side}`, attrs: { role: "separator", tabindex: "0", "aria-label": `Resize ${side === "left" ? "Project Browser" : "Properties"}`, "aria-orientation": "vertical", title: "Drag to resize; double-click to reset" } });
        const setWidth = (requested) => {
            const max = Math.max(190, Math.min(720, workspace.clientWidth - (side === "left" ? workspace.lastElementChild?.clientWidth ?? 230 : workspace.firstElementChild?.clientWidth ?? 230) - 360));
            const width = Math.round(Math.max(190, Math.min(max, requested)));
            workspace.style.setProperty(variable, `${width}px`);
            handle.setAttribute("aria-valuenow", String(width));
            try {
                localStorage.setItem(key, String(width));
            }
            catch { /* Unavailable. */ }
        };
        handle.addEventListener("pointerdown", (event) => {
            event.preventDefault();
            event.stopPropagation();
            handle.setPointerCapture(event.pointerId);
            const origin = event.clientX, width = panel.getBoundingClientRect().width;
            const move = (e) => setWidth(width + (e.clientX - origin) * (side === "left" ? 1 : -1));
            const stop = () => { handle.removeEventListener("pointermove", move); handle.removeEventListener("pointerup", stop); handle.removeEventListener("pointercancel", stop); };
            handle.addEventListener("pointermove", move);
            handle.addEventListener("pointerup", stop);
            handle.addEventListener("pointercancel", stop);
        });
        handle.addEventListener("dblclick", () => setWidth(280));
        handle.addEventListener("keydown", (e) => { if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
            e.preventDefault();
            setWidth(panel.getBoundingClientRect().width + (e.key === "ArrowRight" ? 16 : -16) * (side === "left" ? 1 : -1));
        }
        else if (e.key === "Home") {
            e.preventDefault();
            setWidth(280);
        } });
        panel.appendChild(handle);
    }
    constructor() {
        this.area.append(this.drawing.el, this.model.el, this.sheet.el, this.schedule.el, this.empty);
        this.sheet.source = { camera: () => this.model.cameraDirection() };
        this.drawing.onGrid = () => this.renderStatus(); // a zoom or a new spacing changes the size the status bar shows
        const stage = h("div", { class: "stage" }, this.tabs, this.area, this.timeline.el);
        const right = h("section", { class: "panel", attrs: { "aria-label": "Properties" } }, h("div", { class: "panel-head" }, h("span", { text: "Properties" })), this.props);
        const workspace = h("main", { class: "workspace" }, this.browser.el, stage, right);
        this.resizePanel(workspace, this.browser.el, "left");
        this.resizePanel(workspace, right, "right");
        this.el.append(this.title, this.menubar, this.ribbon, workspace, this.status, this.toastEl, this.assistant.el);
        store.openDialog = (name, ref) => this.openNamed(name, ref);
        store.offerBackups = (damage, reason, discard) => damagedProjectDialog(store, damage, reason, discard);
        store.openAssistant = () => { if (!this.assistant.isOpen)
            void this.assistant.open();
        else
            void this.assistant.load(); };
        store.changed.on(() => this.render());
        store.jobsChanged.on(() => this.renderStatus());
        store.frame.on(() => this.model.setScene(store.scene)); // the playhead moved: redraw the picture only
        store.time.on(() => this.timeline.syncTime());
        window.addEventListener("keydown", (e) => this.shortcut(e));
        window.addEventListener("beforeunload", (e) => { if (store.project?.dirty) {
            e.preventDefault();
        } });
        store.startAutosave();
        void recoverUnsavedDialog(store, true); // after a crash or a closed window: offer the work that was not saved
        this.render();
        void this.loadPlugins();
    }
    // ---------------------------------------------------------------------------------------------------------- commands
    async save() { if (store.project && (await store.save()))
        toast("Project saved.", { kind: "ok", timeoutMs: 2500 }); }
    autosaveDialog() {
        const intervals = [0, 5, 10, 15, 30, 60];
        const select = h("select", { attrs: { "aria-label": "Autosave interval" } }, ...intervals.map((minutes) => h("option", { value: String(minutes), text: minutes ? `Every ${minutes} minutes` : "Off", selected: minutes === store.autosaveMinutes })));
        openDialog({ title: "Automatic saving", size: "narrow", body: h("div", {}, h("label", { text: "Save changes automatically", attrs: { for: "spadra-autosave-setting" } }), select, h("p", { class: "note", text: "SPADRA only saves when there are changes, using the existing project backups. The setting is remembered on this device." })),
            actions: [{ label: "Apply", kind: "primary", run: () => { store.setAutosaveMinutes(Number(select.value)); return true; } }] });
        select.id = "spadra-autosave-setting";
    }
    async saveAs() {
        if (!store.project)
            return;
        const name = await promptDialog({ title: "Save As", label: "Name of the copy", value: `${store.project.name} copy`, confirmLabel: "Save a copy", maxLength: 80,
            validate: (v) => (v.trim() ? null : "Enter a name.") });
        if (name && (await store.saveAs(name.trim())))
            toast(`Saved as “${store.project.name}”.`, { kind: "ok", timeoutMs: 2500 });
    }
    async newSheet() {
        const name = await promptDialog({ title: "New sheet", label: "Sheet name", placeholder: "Level 01 Plan & Section", confirmLabel: "Create" });
        if (name === null)
            return;
        const out = await store.run("sheet.create", { name });
        const id = out?.result["id"];
        if (typeof id === "string") {
            const node = flatten(store.tree).find((n) => n.open?.id === id);
            if (node?.open)
                await store.openTab(node.open, node.label);
        }
    }
    /** Create a view (an elevation or a schedule) and open it. */
    async addView(op, params, kind) {
        const out = await store.run(op, params);
        const made = out?.result;
        if (made?.id)
            await store.openTab({ kind, id: made.id }, made.name ?? "View");
    }
    /** The picture placed on a sheet, as base64 PNG: drawn offscreen at 1920 px with shadows and occlusion; the view's own picture where that cannot be done. */
    async sheetPicture() {
        const input = this.model.snapshotInput();
        if (input && input.items.length) {
            const { width, height } = sizeFor(1920, this.model.viewAspect());
            try {
                const blob = await renderSnapshot(input, { ...defaultSettings(width, height), overlays: { edges: true, grid: false, axes: false } });
                const url = await new Promise((resolve, reject) => { const r = new FileReader(); r.onload = () => resolve(String(r.result)); r.onerror = () => reject(r.error); r.readAsDataURL(blob); });
                return url;
            }
            catch (error) {
                if (!(error instanceof SnapshotUnavailable))
                    throw error;
            }
        }
        return this.model.snapshot();
    }
    /** Take a picture of the 3D view as it is now and put it on a sheet (an existing one, or a new one). */
    snapshotMenu(anchor) {
        const sheets = (flatten(store.tree).find((n) => n.id === "sheets")?.children ?? []).filter((n) => n.open?.kind === "sheet");
        const place = async (sheet, title) => {
            const picture = await this.sheetPicture();
            if (!picture) {
                toast("The 3D view could not draw a picture. It needs WebGL 2, which this browser does not provide.", { kind: "error" });
                return;
            }
            const out = await store.run("sheet.place_snapshot", { id: sheet, data: picture, camera: this.model.cameraDirection(), title });
            if (!out)
                return;
            const node = flatten(store.tree).find((n) => n.open?.id === sheet);
            if (node?.open)
                await store.openTab(node.open, node.label);
        };
        const entries = [{ label: "Save as a picture…", icon: "cube", run: () => { void snapshotDialog(() => this.model.snapshotInput(), this.model.viewAspect(), store.project?.name ?? "spadra"); } },
            "separator",
            ...sheets.map((n) => ({ label: `On sheet ${n.label}`, icon: "page", run: () => { void place(n.open?.id ?? "", ""); } })),
            { label: "On a new sheet…", icon: "page", run: () => {
                    void (async () => {
                        const name = await promptDialog({ title: "New sheet", label: "Sheet name", placeholder: "3D views", confirmLabel: "Create and place" });
                        if (name === null)
                            return;
                        const made = await store.run("sheet.create", { name });
                        const id = made?.result["id"];
                        if (typeof id === "string")
                            await place(id, "");
                    })();
                } }];
        openMenu(anchor, entries, { label: "Snapshot of the 3D view" });
    }
    elevationMenu(anchor) {
        const have = new Set(flatten(store.tree).filter((n) => n.view_kind === "elevation").map((n) => n.label.toLowerCase()));
        const sides = ["north", "south", "east", "west"].filter((side) => !have.has(side));
        const entries = sides.length
            ? sides.map((side) => ({ label: side[0]?.toUpperCase() + side.slice(1), icon: "elevation", run: () => { void this.addView("view.add_elevation", { side }, "drawing"); } }))
            : [{ label: "All four elevations already exist", disabled: true, run: () => undefined }];
        openMenu(anchor, entries, { label: "New elevation" });
    }
    scheduleMenu(anchor) {
        const have = new Set(flatten(store.tree).filter((n) => n.view_kind === "schedule").map((n) => n.label));
        const kinds = [["door", "Door Schedule"], ["window", "Window Schedule"], ["wall", "Wall Schedule"], ["curtainwall", "Curtain Wall Schedule"], ["floor", "Floor Schedule"], ["roof", "Roof Schedule"], ["gutter", "Gutter Schedule"], ["downpipe", "Downpipe Schedule"], ["foundation", "Foundation Schedule"], ["structural", "Beam & Column Schedule"], ["room", "Room Schedule"]];
        const entries = kinds.filter(([, label]) => !have.has(label)).map(([category, label]) => ({ label, icon: "table", run: () => { void this.addView("view.add_schedule", { category }, "schedule"); } }));
        openMenu(anchor, entries.length ? entries : [{ label: "Every schedule already exists", disabled: true, run: () => undefined }], { label: "New schedule" });
    }
    async deleteView() {
        const tab = store.tab;
        if (!tab || tab.ref.kind === "3d" || tab.ref.kind === "sheet")
            return;
        await store.run("view.delete", { id: tab.ref.id });
    }
    alignMenu(anchor) {
        const how = (label, what) => ({ label, run: () => this.sheet.align(what) });
        openMenu(anchor, [how("Align left", "left"), how("Align right", "right"), how("Align top", "top"), how("Align bottom", "bottom"), how("Centre horizontally", "centre-horizontal"),
            how("Centre vertically", "centre-vertical"), "separator", how("Distribute horizontally", "distribute-horizontal"), how("Distribute vertically", "distribute-vertical")], { label: "Align and distribute" });
    }
    rotateMenu(anchor) {
        const by = (label, degrees) => ({ label, run: () => this.sheet.rotateSelection(degrees) });
        openMenu(anchor, [by("90° counter-clockwise", 90), by("90° clockwise", -90), by("15° counter-clockwise", 15), by("15° clockwise", -15), by("180°", 180)], { label: "Rotate selected viewports" });
    }
    /** The dialogs the server and the other panels ask for by name (a Properties link, a Project Browser row, a failed job's "Details"). */
    openNamed(name, ref) {
        const sheet = ref ?? (store.selection?.kind === "sheet" ? store.selection.id : undefined);
        switch (name) {
            case "families":
                void familiesDialog(store, ref);
                break;
            case "levels":
                levelsDialog(store);
                break;
            case "report":
                if (ref)
                    void reportDialog(store, ref);
                break;
            case "issue":
                if (sheet)
                    issueDialog(store, sheet);
                break;
            case "arrange":
                if (sheet && store.tab?.ref.kind === "sheet" && store.tab.ref.id === sheet)
                    this.sheet.openArrange();
                else
                    toast("Open the sheet to arrange it.", { kind: "info" });
                break;
            case "print":
                void printSheetsDialog(store, this.sheet, store.tab?.ref.kind === "sheet" ? store.tab.ref.id : undefined, ref ? ref.split(",") : undefined);
                break;
            case "reinforce":
                void reinforceDialog(store, ref);
                break;
            case "roof_end":
                void roofEndDialog(store);
                break;
            case "jobs":
                jobsDialog(store);
                break;
            case "diagnostics":
                void diagnosticsDialog(store);
                break;
            default: toast(`There is no “${name}” dialog.`, { kind: "error" });
        }
    }
    async exportSheetFile() {
        let preview, vectors;
        try {
            vectors = this.sheet.printableSvg();
            preview = await this.sheet.printablePng(vectors);
        }
        catch (error) {
            toast(error instanceof Error ? error.message : "The sheet could not be rendered.", { kind: "error" });
            return;
        }
        const file = await store.exportSheet(preview, vectors);
        if (file) {
            saveBlob(file.blob, file.filename);
            store.setStatus(`Exported ${file.filename}`);
        }
    }
    async exportCsv() {
        const file = await store.exportCsv();
        if (file) {
            saveBlob(file.blob, file.filename);
            store.setStatus(`Exported ${file.filename}`);
        }
    }
    async closeProject() { if (await ensureClean(store))
        await store.close(true); }
    /** One key press: the keymap says which action it runs (a chord waits for its next key), and the action runs here. Typing in a field, recording a new
     *  shortcut and keys a view already used (default prevented) are left alone; single keys also wait while a dialog is open or no project is. */
    shortcut(e) {
        const field = (x) => x instanceof HTMLInputElement || x instanceof HTMLSelectElement || x instanceof HTMLTextAreaElement;
        if (field(e.target) || recordingKey || e.defaultPrevented)
            return;
        if (e.target instanceof Element && e.target.closest(".pf-root"))
            return; // keys typed in the Profiler window belong to Profiler, not to the model behind it
        const token = tokenOf(e);
        if (!token)
            return;
        const step = this.chords.feed(token, performance.now());
        window.clearTimeout(this.chordTimer);
        if (step.kind === "none")
            return;
        if (step.kind === "wait") {
            e.preventDefault();
            store.setStatus(`${step.typed.join(" ")} …`);
            this.chordTimer = window.setTimeout(() => { this.chords.reset(); store.setStatus(""); }, 1500);
            return;
        }
        const def = actionById(step.action);
        const dialog = !!document.querySelector("dialog[open]");
        const modified = /(?:^|\s)(?:Ctrl|Alt)\+[^\s]+$/.test(token);
        if (dialog && (!modified || step.action === "ui.shortcuts"))
            return;
        if (!modified && !store.project && !def?.anywhere)
            return;
        e.preventDefault();
        void this.runAction(step.action);
    }
    /** Run one keymap action. An action that does not apply to the current view says so in the status line instead of failing silently. */
    async runAction(id) {
        const kind = store.tab?.ref.kind;
        const view = kind === "3d" ? "3d" : kind === "drawing" ? "2d" : null;
        const need = (ok, what) => { if (!ok)
            store.setStatus(`${what} is not available in this view.`); return ok; };
        if (id.startsWith("tool.")) {
            this.pickTool(id.slice(5));
            return;
        }
        switch (id) {
            case "file.save":
                if (store.project)
                    await this.save();
                break;
            case "file.saveAs":
                if (store.project)
                    await this.saveAs();
                break;
            case "file.open":
                await openProjectDialog(store);
                break;
            case "edit.undo":
                await store.undo();
                break;
            case "edit.redo":
                await store.redo();
                break;
            case "ui.shortcuts":
                shortcutsDialog(keymap, () => this.render());
                break;
            case "ui.search":
                this.browser.focusSearch();
                break;
            case "view.to2d":
                this.goto2D();
                break;
            case "view.to3d":
                this.goto3D();
                break;
            case "view.snap":
                store.setSnapGrid(!store.snapGrid);
                break;
            case "view.grid":
                store.setShowGrid(!store.showGrid);
                this.drawing.draw();
                this.model.draw();
                store.setStatus(`Grid ${store.showGrid ? "shown" : "hidden"}`);
                break;
            case "view.fit":
                if (need(view !== null, "Zoom to fit")) {
                    if (view === "3d")
                        this.model.fit();
                    else
                        this.drawing.fit();
                }
                break;
            case "view.zoomIn":
                if (need(view === "2d", "Zoom in"))
                    this.drawing.zoom(1.5);
                break;
            case "view.zoomOut":
                if (need(view === "2d", "Zoom out"))
                    this.drawing.zoom(1 / 1.5);
                break;
            case "view.home":
                if (need(view === "3d", "Home view"))
                    this.model.home();
                break;
            case "view.projection":
                if (need(view === "3d", "Perspective / orthographic"))
                    this.model.setOrtho(!this.model.cam.ortho);
                break;
            default: break;
        }
    }
    /** " (W)" or " (W, Ctrl+M)": the keys the keymap gives a ribbon button's action, for its tooltip. */
    keyHint(d) {
        const action = d.tool ? `tool.${d.tool}` : { undo: "edit.undo", redo: "edit.redo", fit: "view.fit", zin: "view.zoomIn", zout: "view.zoomOut", snap: "view.snap", showgrid: "view.grid", home: "view.home", proj: "view.projection" }[d.id];
        const keys = action ? keymap.bindings(action) : [];
        return keys.length ? ` (${keys.map((k) => k.split(" ").join(" ")).join(", ")})` : "";
    }
    /** Select a tool by its key. The tool may live on another tab (Grid is under Insert, Tag under Annotate): show that tab so the pressed tool is visible. */
    pickTool(tool) {
        const home = [this.menu, "Model", "Modifier", "Insert", "Annotate", "Analyze"].find((m) => this.tools(m).flat().some((d) => d.tool === tool && d.implemented));
        if (home) {
            this.menu = home;
            store.setTool(tool);
            this.drawing.reset();
            return;
        }
        store.setStatus(`${actionById(`tool.${tool}`)?.label ?? tool} is not available in this view.`);
    }
    goto2D() {
        const index = store.tabs.findIndex((t) => t.ref.kind !== "3d");
        if (index >= 0) {
            void store.activate(index);
            return;
        }
        const plan = flatten(store.tree).find((n) => n.open?.kind === "drawing");
        if (plan?.open)
            void store.openTab(plan.open, plan.label);
    }
    goto3D() {
        const index = store.tabs.findIndex((t) => t.ref.kind === "3d");
        if (index >= 0) {
            void store.activate(index);
            return;
        }
        const m = flatten(store.tree).find((n) => n.open?.kind === "3d");
        if (m?.open)
            void store.openTab(m.open, m.label);
    }
    // -------------------------------------------------------------------------------------------------------------- menus
    fileMenu(anchor) {
        const has = !!store.project;
        const entries = [
            { label: "New project…", icon: "plus", run: () => { void newProjectDialog(store); } },
            { label: "Open project…", icon: "folder", run: () => { void openProjectDialog(store); } },
            { label: "Save", icon: "save", disabled: !has, run: () => { void this.save(); } },
            { label: "Save As…", icon: "save", disabled: !has, run: () => { void this.saveAs(); } },
            { label: `Autosave: ${store.autosaveMinutes ? `${store.autosaveMinutes} min` : "Off"}…`, icon: "clock", run: () => this.autosaveDialog() },
            { label: "Close project", icon: "close", disabled: !has, run: () => { void this.closeProject(); } },
            "separator",
            { label: "Keyboard shortcuts…", icon: "info", run: () => shortcutsDialog(keymap, () => this.render()) },
            { label: "Project properties…", icon: "info", disabled: !has, run: () => { void propertiesDialog(store, () => { void recoverDialog(store); }); } },
            { label: "Recover from a backup…", icon: "folder", disabled: !has, run: () => { void recoverDialog(store); } },
            { label: "Recover unsaved work…", icon: "folder", run: () => { void recoverUnsavedDialog(store); } },
            "separator",
            { label: "Import into the model…", icon: "folder", disabled: !has, run: () => { void importDialog(store, "model"); } },
            { label: "Import into the drawing…", icon: "folder", disabled: store.tab?.ref.kind !== "drawing", run: () => { void importDialog(store, "drawing"); } },
            { label: "Export the model…", icon: "export", disabled: !has, run: () => { void exportDialog(store, "model"); } },
            { label: "Export the drawing…", icon: "export", disabled: store.tab?.ref.kind !== "drawing", run: () => { void exportDialog(store, "drawing"); } },
            { label: "Export the schedule as CSV", icon: "export", disabled: store.tab?.ref.kind !== "schedule", run: () => { void this.exportCsv(); } },
            { label: "Export the sheet as .sldc", icon: "export", disabled: store.tab?.ref.kind !== "sheet", run: () => { void this.exportSheetFile(); } },
            "separator",
            { label: "Operations…", icon: "clock", run: () => jobsDialog(store) },
            { label: "Diagnostics…", icon: "info", run: () => { void diagnosticsDialog(store); } },
        ];
        openMenu(anchor, entries, { label: "File" });
    }
    /** Turn automatic rooms on or off for the project; turning them on makes rooms for the spaces the walls already close. */
    async toggleAutoRooms() {
        const on = !store.project?.auto_rooms;
        const out = await store.run("model.set_auto_rooms", { on });
        const made = out?.result?.rooms;
        store.setStatus(on ? (made && made.added ? `Automatic rooms on: ${made.added} room${made.added === 1 ? "" : "s"} made` : "Automatic rooms on") : "Automatic rooms off: the rooms stay, but no longer follow the walls");
    }
    /** Attach the selected walls to the selected roof, or extend them to the next level up. The server derives their height and says why when it cannot. */
    async attachWalls(to) {
        const sel = store.selection;
        if (sel?.kind !== "model" || !sel.ids.length) {
            toast(to === "roof" ? "Select the walls and a roof first." : "Select the walls first.", { kind: "info" });
            return;
        }
        const out = await store.run("model.attach_wall", { ids: sel.ids, to });
        const walls = out?.result?.walls;
        if (walls)
            store.setStatus(`${walls.length} wall${walls.length === 1 ? "" : "s"} ${to === "roof" ? "attached to the roof" : "extended to the upper level"}. Their height now follows it.`);
    }
    async detachWalls(from) {
        const sel = store.selection;
        if (sel?.kind !== "model" || !sel.ids.length) {
            toast("Select the walls first.", { kind: "info" });
            return;
        }
        const out = await store.run("model.detach_wall", { ids: sel.ids, from });
        const walls = out?.result?.walls;
        if (walls)
            store.setStatus(`${walls.length} wall${walls.length === 1 ? "" : "s"} freed. They keep the height they had.`);
    }
    /** Turn the selected extrusions into voids: they then cut the floors, extrusions and walls they pass through. */
    async makeVoid() {
        const sel = store.selection;
        if (sel?.kind !== "model" || !sel.ids.length) {
            toast("Select an extrusion first, then choose Make void.", { kind: "info" });
            return;
        }
        const out = await store.run("model.make_void", { ids: sel.ids, void: true });
        const done = out?.result?.ids;
        if (done)
            store.setStatus(`${done.length} extrusion${done.length === 1 ? "" : "s"} made into void${done.length === 1 ? "" : "s"}. Properties shows what each one cuts.`);
    }
    /** Ask the server what the Plug-ins and Editor entries really are here. Until it answers (or if it cannot) nothing is offered as usable. */
    async loadPlugins() {
        try {
            this.plugins = (await store.api.get("/plugins")).plugins;
            this.pluginsFailed = "";
        }
        catch (error) {
            this.plugins = [];
            this.pluginsFailed = error instanceof Error ? error.message : "The list of plug-ins could not be read.";
        }
        this.render();
    }
    pluginTools(menu) {
        const ids = menu === "Plug-ins" ? ["profiler", "modeller", "cadcon", "modelpainter"] : ["animation", "presentator"];
        const icons = { profiler: "pf-profiler", modeller: "cube", cadcon: "layout", modelpainter: "settings", animation: "clock", presentator: "page" };
        const sel = store.selection;
        const one = sel?.kind === "model" && sel.ids.length === 1 ? sel.ids[0] : "";
        const editable = menu === "Plug-ins" && this.plugins?.some((p) => p.id === "modeller" && p.state === "ready") === true && !!store.project && one !== "";
        const editInModeller = menu === "Plug-ins" ? [T("modeller-edit", "Edit in Modeller", "edit", editable, { run: () => { void this.editInModeller(one); },
                note: editable ? "Open the Modeller model the selected object was made from" : "Select one object that was sent from Modeller" })] : [];
        return [ids.map((id) => {
                const info = this.plugins?.find((p) => p.id === id);
                const label = info?.label ?? { profiler: "Profiler", modeller: "Modeller", cadcon: "CADCon", modelpainter: "ModelPainter", animation: "Animation", presentator: "Presentator" }[id];
                const icon = icons[id] ?? "settings";
                if (!info)
                    return T(id, label, icon, false, { note: this.pluginsFailed || "Checking what is installed…" });
                if (info.state === "ready") {
                    if (id === "profiler")
                        return T(id, label, icon, true, { run: () => { void openProfiler(); }, note: `${info.detail ?? "2D profile editor"}${info.notes?.length ? " " + info.notes.join(" ") : ""}` });
                    if (id === "modeller")
                        return T(id, label, icon, true, { run: () => { void openModeller(); }, note: `${info.detail ?? "3D object and family editor"}${info.notes?.length ? " " + info.notes.join(" ") : ""}` });
                    if (id === "animation")
                        return T(id, label, icon, !!store.project, { run: () => { this.goto3D(); store.setStatus("The animation timeline is at the bottom of the 3D view."); }, note: store.project ? info.detail ?? "" : "Open a project first." });
                    return T(id, label, icon, false, { note: info.detail ?? "" });
                }
                if (info.state === "separate")
                    return T(id, label, icon, false, { note: `${info.detail ?? ""}${info.run ? ` Start it with: ${info.run}` : ""}` });
                return T(id, label, icon, false, { note: info.reason ?? "Not available in this installation." });
            }), ...(editInModeller.length ? [editInModeller] : [])];
    }
    /** Open the Modeller model a project object was made from, or say why it cannot be. */
    async editInModeller(id) {
        if (!id)
            return;
        try {
            const link = await store.api.get(`/modeller-link?id=${encodeURIComponent(id)}`);
            if (!link.linked) {
                toast("This object was not made in Modeller, so there is no model to open.", { kind: "info" });
                return;
            }
            await ModellerWorkspace.editObject(id);
        }
        catch (error) {
            toast(error instanceof Error ? error.message : "The link to the Modeller model could not be read.", { kind: "error" });
        }
    }
    tools(menu = this.menu) {
        const kind = store.tab?.ref.kind;
        const sel = T("select", "Select", "select", true, { tool: "select" });
        const onPlan = kind === "drawing" && store.drawing?.view.kind === "plan";
        const isDoc = (kind === "drawing" && (store.drawing?.view.kind === "section" || store.drawing?.view.kind === "elevation")) || kind === "schedule"; // a view made from the model
        const on3dOrPlan = kind === "3d" || onPlan;
        switch (menu) {
            case "Edit": return [[
                    T("undo", "Undo", "undo", true, { run: () => store.undo(), note: store.project?.can_undo ? store.project.undo_label ?? "" : "Nothing to undo" }),
                    T("redo", "Redo", "redo", true, { run: () => store.redo() }),
                    T("delview", "Delete view", "close", isDoc, { run: () => this.deleteView(), note: isDoc ? "Delete this section, elevation or schedule" : "Open a section, elevation or schedule to delete it" }),
                ]];
            case "View": {
                const id = store.tab?.ref.id;
                const shown = flatten(store.tree).find(n => n.open?.id === id)?.show_references ?? true;
                return [[
                        T("showreferences", shown ? "Hide references" : "Show references", "line", kind === "drawing" || kind === "3d", { run: () => { void store.run("view.set_option", { id, key: "references", value: !shown }); } }),
                        T("home", "Home view", "home", kind === "3d", { run: () => this.model.home() }),
                        T("fit", "Zoom to fit", "fit", kind === "3d" || kind === "drawing", { run: () => { if (kind === "3d")
                                this.model.fit();
                            else
                                this.drawing.fit(); } }),
                        T("zin", "Zoom in", "zoomin", kind === "drawing", { run: () => this.drawing.zoom(1.5) }),
                        T("zout", "Zoom out", "zoomout", kind === "drawing", { run: () => this.drawing.zoom(1 / 1.5) }),
                        T("proj", this.model.cam.ortho ? "Perspective" : "Orthographic", "cube", kind === "3d", { run: () => this.model.setOrtho(!this.model.cam.ortho) }),
                        T("snap", store.snapGrid ? "Grid snap: on" : "Grid snap: off", "grid", kind === "3d" || kind === "drawing", { run: () => store.setSnapGrid(!store.snapGrid), note: "Snap the pointer to the grid" }),
                        T("showgrid", store.showGrid ? "Grid: shown" : "Grid: hidden", "grid", kind === "3d" || kind === "drawing", { run: () => { store.setShowGrid(!store.showGrid); this.drawing.draw(); this.model.draw(); }, note: "Show or hide the grid lines (the axes stay)" }),
                        T("theme", "Appearance", "palette", true, { run: () => appearanceDialog() }),
                    ]];
            }
            case "Insert": return [[T("wall", "Wall", "wall", on3dOrPlan, { tool: "wall" }), T("sheet", "New sheet", "page", !!store.project, { run: () => this.newSheet() }),
                    T("door", "Door", "door", on3dOrPlan, { tool: "door" }), T("window", "Window", "window", on3dOrPlan, { tool: "window" }),
                    T("curtainwall", "Curtain wall", "curtainwall", on3dOrPlan, onPlan ? { tool: "curtainwall" } : { run: () => void curtainWallDialog(store), note: "Parametric mullion/transom framing with panels and doors" }),
                    T("curtainwallrun", "Connected curtain walls", "curtainwall", onPlan, { tool: "curtainwallrun", note: "Click corner after corner; Enter finishes the run. Each segment is its own curtain wall, joined by an L, Quad, Trapezoid or V corner" }),
                    T("floor", "Floor", "floor", on3dOrPlan, { tool: "floor" }), T("roof", "Roof", "roof", on3dOrPlan, { tool: "roof" }),
                    T("gutter", "Gutter", "gutter", !!store.project, { run: () => gutterDialog(store), note: "Select a roof, then hang gutters (and downpipes) on its eaves" }),
                    T("downpipe", "Downpipe", "downpipe", !!store.project, { run: () => downpipeDialog(store), note: "Select a gutter, then add a downpipe under it" }),
                    T("drainage", "Drainage", "report", !!store.project, { run: () => drainageDialog(store), note: "The rain each roof sends to its gutters and downpipes" }),
                    T("drain", "Ground drain", "report", !!store.project, { run: () => { const level = store.drawing?.view.level_id ?? undefined; void drainDialog(store, level ? { level } : {}); }, note: "A point drain, channel drain or downpipe ground inlet set into the floor, which is cut to take it" }),
                    T("foundation", "Foundation", "foundation", !!store.project, { run: () => { void foundationDialog(store); }, note: "Pads, strips, foundation beams, rafts and ground-bearing slabs; select walls or columns to stand them on" }),
                    T("reinforce", "Reinforce foundation", "foundation", !!store.project, { run: () => { void reinforceDialog(store); }, note: "Declare bars, concrete class and cover on the selected foundation, now or later; its shading follows" }),
                    T("foundationqty", "Foundation quantities", "report", !!store.project, { run: () => { void foundationReportDialog(store); }, note: "Concrete, build-up, thermal resistance and indicative bars of the selected foundation" }),
                    T("beam", "Beam", "beam", kind === "3d", { tool: "beam" }), T("column", "Column", "column", on3dOrPlan, { tool: "column" }),
                    T("room", "Room", "room", onPlan, { tool: "room" }),
                    T("autorooms", store.project?.auto_rooms ? "Auto rooms: on" : "Auto rooms: off", "room", !!store.project, { run: () => this.toggleAutoRooms(), note: "Make a room wherever walls close a space (no roof needed), and keep it in step with the walls" }),
                    T("stair", "Stair", "stair", onPlan, { tool: "stair" }), T("grid", "Grid", "grid", onPlan, { tool: "grid" }),
                    T("family", "Family", "family", onPlan, { tool: "family" })],
                [T("attachroof", "Attach to roof", "attach-roof", !!store.project, { run: () => this.attachWalls("roof"), note: "Select the walls and a roof: the top of each wall follows the underside of the roof" }),
                    T("detachroof", "Detach from roof", "detach-roof", !!store.project, { run: () => this.detachWalls("roof"), note: "Free the selected walls from the roof; they keep the height they had" }),
                    T("extendlevel", "Extend to upper level", "extend-level", !!store.project, { run: () => this.attachWalls("level"), note: "Raise the selected walls to the next level up and keep them there" }),
                    T("disconnectlevel", "Disconnect from level", "disconnect-level", !!store.project, { run: () => this.detachWalls("level"), note: "Free the selected walls from the level; they keep the height they had" }),
                ],
                [T("section", "Section", "section", on3dOrPlan, { tool: "section" }), T("elevation", "Elevation", "elevation", !!store.project, { run: () => this.elevationMenu(this.ribbon) }),
                    T("schedule", "Schedule", "table", !!store.project, { run: () => this.scheduleMenu(this.ribbon) })],
                [T("levels", "Levels", "levels", !!store.project, { run: () => levelsDialog(store), note: "Add, rename or move the building's levels" }),
                    T("families", "Families", "family", !!store.project, { run: () => { void familiesDialog(store); }, note: "Define parametric families, their types, formulas and where they are used" }),
                    T("scripts", "Scripts", "table", !!store.project, { run: () => { void scriptsDialog(store); }, note: "Python computations on a copy of the model: versioned, isolated, applied only through a reviewed proposal" }),
                    T("optimize", "Optimize", "table", !!store.project, { run: () => { void optimizeDialog(store); }, note: "Search a family's parameters against formula objectives and constraints" }),
                    T("stairdesign", "Stair design", "stair", !!store.project, { run: () => stairDesignDialog(store), note: "Preview a stair's risers, treads and flights from the rise and the rules" }),
                    T("reconstruct", "Reconstruct", "plan", !!store.project, { run: () => { void reconstructDialog(store); }, note: "Read a dimensioned plan (image, PDF or drawing) into walls, openings and rooms, check it over the source, then generate" }),
                    T("recoverfeatures", "Recover features", "table", true, { run: () => { void recoverFeaturesDialog(store); }, note: "Read a mesh or point list into an editable extrusion with holes, compare the rebuilt part with the input, then add it to a Modeller model" })]];
            case "Annotate": return [[
                    T("line", "Line", "line", kind === "drawing", { tool: "line" }),
                    T("polyline", "Polyline", "polyline", kind === "drawing", { tool: "polyline" }),
                    T("rectangle", "Rectangle", "rectangle", kind === "drawing", { tool: "rectangle" }),
                    T("circle", "Circle", "circle", kind === "drawing", { tool: "circle" }),
                    T("offset", "Offset", "offset", kind === "drawing", { tool: "offset" }),
                    T("fillet", "Fillet", "fillet", kind === "drawing", { tool: "fillet" })
                ], [T("dim", "Dimension", "dimension", kind === "drawing", { tool: "dimension" }),
                    T("text", "Text", "text", kind === "drawing", { tool: "text" }),
                    T("tag", "Tag", "tag", kind === "drawing", { tool: "tag", note: "Tag an element: its mark, name, type or size follows the model" })]];
            case "Modifier": {
                const models = store.selection?.kind === "model" ? store.selection.ids : [];
                const drawings = store.selection?.kind === "drawing" ? store.selection.ids : [];
                const onDrawing = kind === "drawing" && !store.drawing?.projection;
                const referencePick = models.length === 1 && store.properties?.category.startsWith("reference_") === true;
                const modelPick = kind === "3d" && models.length === 1;
                const twoPicked = kind === "3d" ? models.length >= 2 : onDrawing && drawings.length >= 2;
                const choose = (op) => () => modifierDialog(store, op);
                return [
                    [T("reference_line", "Reference Line", "line", kind === "drawing" || kind === "3d", { tool: "reference_line" }),
                        T("reference_polyline", "Reference Polyline", "polyline", onPlan || kind === "3d", { tool: "reference_polyline" }),
                        T("move_reference", "Move Reference", "move", referencePick, { run: () => { void moveReferenceDialog(store, models[0]); } }),
                        T("delete_reference_tree", "Delete with Dependents", "delete", referencePick, { run: () => { void deleteReferenceTree(store, models[0]); } }),
                        T("reference_plane", "Work Plane", "grid", !!store.project, { run: () => { void referencePlaneDialog(store); } }),
                        T("detach_reference", "Detach from Plane", "link", models.length === 1, { run: () => { void store.run("model.detach_reference", { id: models[0] }); } }),
                        T("reference_arc", "Reference Arc", "circle", onPlan, { tool: "reference_arc" }),
                        T("boolean", "Boolean", "boolean", !!store.project && twoPicked, { run: choose("boolean"),
                            note: "Select source then operand; Union, Subtract or Intersection through the native SGEO/SDRW evaluator" }),
                        T("trim", "Trim", "trim", onDrawing, { tool: "trim", note: "Trim eligible 2D linework against intersecting boundaries" }),
                        T("split", "Split", "split", modelPick, { run: choose("split"),
                            note: "Cut the selected independent 3D solid with a plane; keep the chosen half" })],
                    [T("chamfer", "Chamfer", "chamfer", modelPick || (onDrawing && drawings.length === 1), { run: choose("chamfer"),
                            note: "Bevel an eligible 3D box or 2D polyline using the native geometry engine" }),
                        T("weld", "Weld", "weld", modelPick, { run: choose("weld"),
                            note: "Weld exact or near-coincident vertices of an independent triangle mesh" }),
                        T("subdivision", "Subdivision", "subdivision", modelPick, { run: choose("subdivision"),
                            note: "Conforming adaptive edge splitting on an independent mesh" })],
                    [T("subdivide-face", "Subdivide Face", "subdivision", modelPick, { run: choose("face_subdivide"),
                            note: "Split a selectable planar face into persistent rows × columns for later modifiers" }),
                        T("extrude-face", "Extrude Face", "extrude", modelPick, { run: choose("face_extrude"),
                            note: "Add or recess material from a selected face, constrained by actual host thickness" }),
                        T("bevel-face", "Bevel Face", "chamfer", modelPick, { run: choose("face_bevel"),
                            note: "Inline straight chamfer along one edge of a selected face or subface" })],
                    [T("bend", "Bend", "bend", modelPick || (onDrawing && drawings.length === 1), { run: choose("bend"),
                            note: "Controlled nonlinear deformation around an axis and span" })],
                    [T("mirror", "Mirror", "mirror", onDrawing || (kind === "3d" && models.length > 0), onDrawing ? { tool: "mirror", note: "Pick two points of the mirror line for drawing or model elements" }
                            : { run: () => { void mirrorElements(store, models); }, note: "Mirror the selected model elements across a vertical plane" }),
                        T("array", "Array", "array", !!store.project, { run: () => arrayDialog(store),
                            note: "Repeat the selection along X, Y, Z or around a centre" }),
                        T("releasearray", "Release array", "array", !!store.project, { run: () => releaseArray(store),
                            note: "Detach the selected linked pattern and retain its copies" }),
                        T("extrude", "Extrude", "extrude", onPlan, { tool: "extrude" }),
                        T("void", "Void", "void", onPlan, { tool: "void" }),
                        T("sweep", "Sweep", "sweep", onPlan, { tool: "sweep" }),
                        T("makevoid", "Make void", "void", !!store.project, { run: () => this.makeVoid() })],
                    [T("link", "Link", "link-chain", !!store.project && models.length >= 2, { run: () => { void linkDialog(store, models.slice(0, -1), models[models.length - 1]); },
                            note: "Select the elements to follow, then the parent last: the children then move and rotate with it" }),
                        T("chain", "Chain", "link-chain", !!store.project && models.length >= 2, { run: () => { void chainDialog(store, models); },
                            note: "Link the selection in the order picked: each element follows the one before it" }),
                        T("unlink", "Unlink", "unlink", !!store.project && models.length >= 1, { run: () => { void unlinkDialog(store, models); },
                            note: "Release the selected elements from their parent or children, keeping their place" })],
                    [T("group", "Group", "group", !!store.project && models.length >= 2, { run: () => { void groupDialog(store, models); },
                            note: "Select, move, rotate and copy the selection as one; every member keeps its own identity" }),
                        T("ungroup", "Ungroup", "ungroup", !!store.project && models.length >= 1, { run: () => { void ungroup(store, models); },
                            note: "Dissolve the selected group; the members stay where they are" })],
                    [T("attach", "Attach", "attach", !!store.project && models.length >= 2, { run: () => { void attachDialog(store, models); },
                            note: "Attach the selection to a host element so it follows it" }),
                        T("detach", "Detach", "detach", !!store.project && models.length >= 1, { run: () => { void detachDialog(store, models); },
                            note: "Detach the selection from its host, keeping its place or going back to where it was" })],
                ];
            }
            case "Analyze": {
                const beam = store.selection?.kind === "model" && store.properties?.kind === "model" && store.properties.category === "structural" ? store.selection.ids[0] : undefined;
                const engineering = !!store.boot?.capabilities.engineering;
                const simulation = !!store.boot?.capabilities.simulation, optimization = !!store.boot?.capabilities.optimization, calculator = !!store.boot?.capabilities.calculator;
                const picked = store.selection?.kind === "model" ? store.selection.ids : [];
                return [[T("measure", "Measure", "ruler", kind === "3d" || (kind === "drawing" && !store.drawing?.projection), { tool: "measure", note: kind === "3d" ? "Distance, length, angle, radius, area, perimeter, volume, thickness, clearance, coordinates and slope, with snapping, units and precision" : "Pick points on the plan for a distance, length, angle, area, perimeter, radius or coordinates; Keep stores the figure with the project" }),
                        T("relations", "Relationships", "link-chain", !!store.project, { run: () => { void relationshipsPanel(store, picked[0]); },
                            note: "Every link, group and attachment in the project, with the chain each element belongs to" }),
                        T("regulations", "Regulations", "check-circle", !!store.project, { run: () => { void regulationDialog(store); }, note: "Check the model against the building rules, see where each limit comes from, and preview a correction before applying it" }),
                        T("history", "History", "clock", !!store.project && !!store.boot?.capabilities.history, { run: () => { void historyDialog(store, picked.length === 1 ? picked[0] : undefined); }, note: "What changed, who or what changed it, and whether the record still verifies" }),
                        T("check", "Check model", "check-circle", !!store.project, { run: async () => { await store.loadCheck(); reviewDialog(store); } }),
                        T("connections", "Connections", "check-circle", !!store.project, { run: () => { void connectionsDialog(store); }, note: "Rainwater, roof edges and curtain-wall corners: findings from the model's geometry, corrections proposed for review" }),
                        T("report", "Report", "report", !!store.project, { run: () => newReportDialog(store), note: "A snapshot of the project as an SLDC document" }),
                        T("rebuild", "Rebuild", "refresh", !!store.project, { run: async () => { const job = await store.runJob("rebuild", {}, { refresh: true }); if (job?.status === "done")
                                store.setStatus("Model rebuilt"); }, note: "Regenerate every element from its parameters" }),
                        T("quantities", "Quantities", "table", !!store.project, { run: () => quantitiesDialog(store, picked.length ? picked : null, picked.length ? `${picked.length} selected` : "Whole model"),
                            ...(store.project ? {} : { note: "Open a project first." }) })],
                    [T("beamcalc", "Beam analysis", "beam", engineering && !!beam, { run: () => { if (beam)
                                beamAnalysisDialog(store, beam, store.properties?.title ?? "Beam"); },
                            ...(engineering && beam ? {} : { note: engineering ? "Select a beam first." : "Needs the SLAI STEM Agent in this installation." }) }),
                        T("simulate", "Simulation", "clock", simulation && !!beam, { run: () => { if (beam)
                                simulationDialog(store, beam, store.properties?.title ?? "Beam"); },
                            note: simulation ? (beam ? "Dynamic response of the selected beam" : "Select a beam first.") : "Needs the SLAI Simulation and STEM Agents in this installation." }),
                        T("optimize", "Optimization", "filter", optimization && !!beam, { run: () => { if (beam)
                                optimizationDialog(store, beam, store.properties?.title ?? "Beam"); },
                            note: optimization ? (beam ? "Smallest section that meets the deflection limit" : "Select a beam first.") : "Needs the SLAI Optimization and STEM Agents in this installation." }),
                        T("calculator", "Calculator", "database", calculator && !!store.project, { run: () => calculatorDialog(store), note: calculator ? "Units, formulas, constraints and measurements" : "Needs the SLAI STEM Agent in this installation." })],
                    [T("assistant", "Assistant", "info", !!store.project && !!store.boot?.capabilities.assistant, { run: () => { void this.assistant.toggle(); }, note: "Ask about the model or describe a change" }),
                        T("agents", "Agents", "list", true, { run: () => { void agentsDialog(store); }, note: "Which SLAI agents SPADRA uses, and why the others are not" })]];
            }
            case "Plug-ins":
            case "Editor": return this.pluginTools(menu);
            case "Collaborate": return [[nope("share", "Share", "link"), nope("comment", "Comments", "note")]];
            case "File": return [];
            default: break;
        }
        // Model: the tools of the active view, as in the design.
        if (kind === "3d")
            return [[sel], [T("wall", "Wall", "wall", true, { tool: "wall" }), T("door", "Door", "door", true, { tool: "door" }), T("window", "Window", "window", true, { tool: "window" }),
                    T("curtainwall", "Curtain wall", "curtainwall", true, { run: () => curtainWallDialog(store), note: "Parametric mullion/transom framing with panels and doors" })],
                [T("floor", "Floor", "floor", true, { tool: "floor" }), T("roof", "Roof", "roof", true, { tool: "roof" }),
                    T("gutter", "Gutter", "gutter", true, { run: () => gutterDialog(store), note: "Select a roof, then hang gutters (and downpipes) on its eaves" }),
                    T("downpipe", "Downpipe", "downpipe", true, { run: () => downpipeDialog(store), note: "Select a gutter, then add a downpipe under it" }),
                    T("drainage", "Drainage", "report", true, { run: () => drainageDialog(store), note: "The rain each roof sends to its gutters and downpipes" }),
                    T("drain", "Ground drain", "report", true, { run: () => { void drainDialog(store); }, note: "A point drain, channel drain or downpipe ground inlet set into the floor, which is cut to take it" }),
                    T("foundation", "Foundation", "foundation", true, { run: () => { void foundationDialog(store); }, note: "Pads, strips, foundation beams, rafts and ground-bearing slabs; select walls or columns to stand them on" })], [T("beam", "Beam", "beam", true, { tool: "beam" }), T("column", "Column", "column", true, { tool: "column" })], [nope("dim3", "Dimension", "dimension")],
                [T("snapshot", "Snapshot", "cube", true, { run: () => this.snapshotMenu(this.ribbon), note: "Put a picture of this 3D view on a sheet" })],
                [T("section", "Section", "section", true, { tool: "section" }), T("elevation", "Elevation", "elevation", true, { run: () => this.elevationMenu(this.ribbon) }), T("schedule", "Schedule", "table", true, { run: () => this.scheduleMenu(this.ribbon) })]];
        if (kind === "schedule")
            return [[T("csv", "Export CSV", "export", true, { run: () => this.exportCsv() }), T("delview", "Delete view", "close", true, { run: () => this.deleteView() })],
                [T("newschedule", "Schedule", "table", true, { run: () => this.scheduleMenu(this.ribbon) })]];
        if (kind === "sheet") {
            const sheet = store.tab?.ref.id;
            return [[sel], [T("placeview", "Place View", "place-view", true, { run: () => this.sheet.placeViewMenu(this.ribbon) }),
                    T("arrange", "Arrange", "place-view", !!sheet, { run: () => this.sheet.openArrange(), note: "Plan a layout in which no viewport overlaps another, the title block, the notes or the frame, see it on the sheet, and apply it. Scales and contents never change; locked viewports stay" }),
                    T("exportsheet", "Export .sldc", "export", !!sheet, { run: () => this.exportSheetFile(), note: "Save this sheet as a .sldc file that keeps everything on it" })],
                [T("align", "Align", "pf-align", !!sheet, { run: () => this.alignMenu(this.ribbon), note: "Line up the selected viewports with the first one you selected, or spread three or more evenly. Select several with Ctrl or Shift, or draw a rectangle on empty paper" }),
                    T("rotateview", "Rotate", "rotate", !!sheet, { run: () => this.rotateMenu(this.ribbon), note: "Turn the selected viewports on the sheet. The view, its camera and its scale do not change" }),
                    T("lockview", "Lock", "pf-unlock", !!sheet, { run: () => this.sheet.toggleLock(), note: "Lock or unlock the selected viewports' position" }),
                    T("snapview", "Snap", "select", !!sheet, { run: () => this.sheet.snapMenu(this.ribbon), note: "What dragging snaps to: edges, centres, guides, a grid. Hold Alt while dragging to switch snapping off" })],
                [nope("viewport", "Viewport", "viewport", "Select a viewport on the sheet and edit its scale in Properties")],
                [nope("titleblock", "Title Block", "title-block", "Edit the title block in Properties with the sheet selected")],
                [nope("stext", "Text", "text", "Add notes to the sheet from Properties")],
                [nope("sdim", "Dimension", "dimension"), nope("legend", "Legend", "legend"),
                    T("revision", "Revision", "revision", !!sheet, { run: () => { if (sheet)
                            issueDialog(store, sheet); }, note: "Issue a revision of this sheet" })],
                [T("print", "Print / PDF", "print", true, { run: () => this.sheet.print(), note: "Print this sheet, or choose Save as PDF in the browser's print dialog" }),
                    T("batchprint", "Print sheets", "export", !!sheet, { run: () => { void printSheetsDialog(store, this.sheet, sheet); }, note: "Choose several sheets or a saved set and print them, or export one PDF with every sheet or one PDF per sheet" })]];
        }
        return [[sel],
            [T("hatch", "Hatch", "hatch", kind === "drawing", { tool: "hatch" }),
                T("extend", "Extend", "extend", kind === "drawing", { tool: "extend" }),
                T("rotate", "Rotate", "rotate", onPlan, { tool: "rotate" })],
            [T("wall", "Wall", "wall", onPlan, { tool: "wall" }),
                T("door", "Door", "door", onPlan, { tool: "door" }),
                T("window", "Window", "window", onPlan, { tool: "window" }),
                T("curtainwall", "Curtain wall", "curtainwall", onPlan, { tool: "curtainwall" }),
                T("curtainwallrun", "Connected curtain walls", "curtainwall", onPlan, { tool: "curtainwallrun", note: "Click corner after corner; Enter finishes the run" }),
                T("floor", "Floor", "floor", onPlan, { tool: "floor" }),
                T("roof", "Roof", "roof", onPlan, { tool: "roof" })],
            [T("section", "Section", "section", onPlan, { tool: "section" }),
                T("elevation", "Elevation", "elevation", true, { run: () => this.elevationMenu(this.ribbon) }),
                T("schedule", "Schedule", "table", true, { run: () => this.scheduleMenu(this.ribbon) }),
                ...(isDoc ? [T("delview", "Delete view", "close", true, { run: () => this.deleteView() })] : [])]];
    }
    // ------------------------------------------------------------------------------------------------------------- render
    /** What each field of the Properties panel showed when it was drawn, to tell a field being edited from one only looked at. */
    drawn = new WeakMap();
    drawnFor = "";
    /** Redraw the Properties panel without taking it out of the person's hands: every refresh (a finished job, a message in the status bar, the answer to the previous field) rebuilds the
     *  panel, so the field that has the keyboard keeps it, with what has been typed so far and the caret, as long as the panel still shows the same thing. */
    renderProps() {
        const subject = JSON.stringify(store.properties?.ref ?? null);
        const active = document.activeElement;
        const held = subject === this.drawnFor && active instanceof HTMLElement && active.id && this.props.contains(active) ? active : null;
        const editing = held instanceof HTMLInputElement || held instanceof HTMLTextAreaElement ? held : null;
        const typed = editing && this.drawn.get(editing) !== editing.value ? editing.value : null;
        const caret = editing && editing.type !== "color" ? [editing.selectionStart, editing.selectionEnd] : null;
        replace(this.props, renderProperties(store));
        for (const field of this.props.querySelectorAll("input, textarea"))
            this.drawn.set(field, field.value);
        this.drawnFor = subject;
        if (!held)
            return;
        const next = this.props.querySelector(`#${CSS.escape(held.id)}`);
        if (!next)
            return;
        next.focus({ preventScroll: true });
        if (next instanceof HTMLInputElement || next instanceof HTMLTextAreaElement) {
            if (typed !== null)
                next.value = typed;
            if (caret)
                next.setSelectionRange(caret[0], caret[1]);
        }
    }
    render() {
        this.renderTitle();
        this.renderMenubar();
        this.renderRibbon();
        this.renderTabs();
        this.renderStage();
        this.browser.update();
        this.renderProps();
        this.renderStatus();
        this.renderToast();
    }
    renderTitle() {
        const p = store.project;
        const switcher = h("button", { class: "project-switch", type: "button", attrs: { "aria-label": "Project menu" }, on: { click: () => this.fileMenu(switcher) } }, h("span", { text: p?.name ?? "No project" }), glyph("chevron-down"));
        replace(this.title, h("div", { class: "brand" }, h("img", { attrs: { src: "/assets/img/spadra_main.png", alt: "" } }), h("span", { text: "SPADRA" })), switcher, p ? h("div", { class: "save-state", data: { dirty: String(p.dirty) }, attrs: { title: p.path ? `Saved to ${p.path}${p.last_saved ? ` · Last saved ${new Date(p.last_saved).toLocaleString()}` : ""}` : "Not saved yet" } }, glyph("cloud"), h("span", { text: p.dirty ? "Unsaved changes" : p.path ? "Saved" : "Not saved" })) : null, h("div", { class: "spacer" }));
    }
    renderMenubar() {
        replace(this.menubar, MENUS.map((m) => {
            const b = h("button", { type: "button", attrs: { role: "tab", "aria-selected": String(this.menu === m) }, text: m, on: { click: () => {
                        if (m === "File") {
                            this.fileMenu(b);
                            return;
                        }
                        this.menu = m;
                        this.render();
                    } } });
            return b;
        }));
    }
    renderRibbon() {
        const groups = this.menu === "Modifier" ? this.modifierSections() : this.tools().map((g) => h("div", { class: "group" }, g.map((d) => {
            const pressed = d.tool !== undefined && store.tool === d.tool;
            return h("button", {
                class: "tool", type: "button", disabled: !d.implemented, attrs: { "aria-pressed": d.tool ? String(pressed) : undefined, title: this.toolTitle(d) },
                on: { click: () => this.useTool(d) },
            }, d.image ? h("img", { class: "tool-image", attrs: { src: d.image, alt: "", width: 24, height: 24 } }) : glyph(d.icon), h("span", { text: d.label }));
        })));
        const kind = store.tab?.ref.kind;
        const is3d = kind === "3d";
        const modeSwitch = h("div", { class: "mode-switch", attrs: { role: "group", "aria-label": "View mode" } }, h("button", { type: "button", disabled: !store.project, attrs: { "aria-pressed": String(is3d) }, on: { click: () => this.goto3D() } }, glyph("cube"), "3D"), h("button", { type: "button", disabled: !store.project, attrs: { "aria-pressed": String(!!kind && !is3d) }, on: { click: () => this.goto2D() } }, glyph("page"), "2D"));
        const side = h("div", { class: "side-tools" }, this.sideButton("cube", this.model.cam.ortho ? "Switch to perspective" : "Switch to orthographic", is3d, () => this.model.setOrtho(!this.model.cam.ortho)), this.sideButton("fit", "Zoom to fit", is3d || kind === "drawing", () => { if (is3d)
            this.model.fit();
        else
            this.drawing.fit(); }), this.sideButton("info", "SLAI Assistant", !!store.project && !!store.boot?.capabilities.assistant, () => { void this.assistant.toggle(); }), this.sideButton("check-circle", "Check the model", !!store.project, () => { void store.loadCheck().then(() => reviewDialog(store)); }), this.sideButton("settings", "Appearance", true, () => appearanceDialog()));
        const strip = h("div", { class: this.menu === "Modifier" ? "tool-groups sections" : "tool-groups" }, groups);
        // A ribbon wider than the window scrolls sideways; the wheel does that too, so the buttons past the edge can always be reached.
        strip.addEventListener("wheel", (e) => {
            if (strip.scrollWidth <= strip.clientWidth || Math.abs(e.deltaY) <= Math.abs(e.deltaX))
                return;
            strip.scrollLeft += e.deltaY;
            e.preventDefault();
        }, { passive: false });
        replace(this.ribbon, strip, h("div", { class: "spacer" }), modeSwitch, side);
    }
    toolTitle(d) {
        return d.implemented ? `${d.note || d.label}${this.keyHint(d)}` : `${d.label}: ${d.note ?? NOT_YET}`;
    }
    useTool(d) {
        if (d.tool) {
            store.setTool(d.tool);
            this.drawing.reset();
        }
        else
            void d.run?.();
    }
    /** Modifier has too many tools for one row, so each of its sections is one button that drops its tools down. The section holding the
     *  active tool is highlighted and names it; a tool that cannot be used here stays listed, greyed, with the reason on hover. */
    modifierSections() {
        const tools = this.tools("Modifier");
        return MODIFIER_SECTIONS.map(([title, icon], index) => {
            const section = tools[index] ?? [];
            const active = section.find((d) => d.tool !== undefined && store.tool === d.tool);
            const button = h("button", {
                class: "tool ribbon-section", type: "button",
                attrs: { "aria-haspopup": "menu", "aria-pressed": String(!!active), "aria-label": title, title: active ? `${title}: ${active.label} is active` : title },
                on: { click: () => {
                        // A second press on the same section closes its menu; the shared menu closes on any press outside itself.
                        if (document.querySelector(`.menu[aria-label="${title}"]`)) {
                            document.body.dispatchEvent(new MouseEvent("mousedown"));
                            return;
                        }
                        openMenu(button, section.map((d) => ({ label: d === active ? `${d.label}  ✓` : d.label, icon: d.icon, disabled: !d.implemented,
                            title: this.toolTitle(d), run: () => this.useTool(d) })), { label: title });
                    } },
            }, glyph(active?.icon ?? icon), h("span", { class: "ribbon-section-name" }, h("span", { text: title }), glyph("chevron-down")));
            return button;
        });
    }
    sideButton(icon, label, enabled, run) {
        return h("button", { class: "iconbtn", type: "button", disabled: !enabled, attrs: { "aria-label": label, title: enabled ? label : `${label} (not available here)` }, on: { click: run } }, glyph(icon));
    }
    renderTabs() {
        const items = store.tabs.map((t, i) => {
            const active = i === store.active;
            const icon = t.ref.kind === "3d" ? "cube" : t.ref.kind === "sheet" ? "page" : t.ref.kind === "schedule" ? "table" : this.viewIcon(t.ref.id);
            return h("div", { class: "doc-tab", attrs: { role: "tab", tabindex: "0", "aria-selected": String(active) },
                on: { click: () => { void store.activate(i); }, keydown: (e) => { if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        void store.activate(i);
                    } } } }, glyph(icon), h("span", { text: t.title }), active ? h("span", { class: "chip", text: t.format }) : null, h("button", { class: "close", type: "button", attrs: { "aria-label": `Close ${t.title}` }, on: { click: (e) => { e.stopPropagation(); void store.closeTab(i); } } }, glyph("close")));
        });
        const plus = h("button", { class: "iconbtn", type: "button", disabled: !store.project, attrs: { "aria-label": "Open another view" }, on: { click: () => this.openMenuFor(plus) } }, glyph("plus"));
        replace(this.tabs, items, plus);
    }
    viewIcon(id) {
        const kind = flatten(store.tree).find((n) => n.open?.id === id)?.view_kind;
        return kind === "section" ? "section" : kind === "elevation" ? "elevation" : "plan";
    }
    openMenuFor(anchor) {
        const open = new Set(store.tabs.map((t) => t.ref.id));
        const entries = openable(store.tree).filter((n) => n.open && !open.has(n.open.id)).map((n) => ({ label: n.label, icon: iconFor(n), run: () => { if (n.open)
                void store.openTab(n.open, n.label); } }));
        entries.push("separator", { label: "New sheet…", icon: "plus", run: () => { void this.newSheet(); } });
        openMenu(anchor, entries, { label: "Open view" });
    }
    renderStage() {
        const kind = store.tab?.ref.kind;
        this.drawing.el.hidden = kind !== "drawing";
        this.model.el.hidden = kind !== "3d";
        this.sheet.el.hidden = kind !== "sheet";
        this.schedule.el.hidden = kind !== "schedule";
        this.schedule.setData(kind === "schedule" ? store.schedule : null);
        this.empty.hidden = !!store.tab;
        this.empty.textContent = store.project ? "Open a view from the Project Browser." : "Create or open a project to begin.";
        this.drawing.setData(kind === "drawing" ? store.drawing : null);
        if (kind === "3d")
            this.model.setScene(store.scene);
        this.timeline.render();
        if (kind === "sheet" && store.tab)
            void this.sheet.show(store.tab.ref.id);
        if (kind !== "drawing")
            this.drawing.reset();
    }
    renderStatus() {
        if (this.rangeFields.editing())
            return; // rebuilding the bar would take the keyboard from a field being typed in
        const kind = store.tab?.ref.kind;
        const sel = store.selection;
        const count = sel?.kind === "model" || sel?.kind === "drawing" ? sel.ids.length : 0;
        const selection = sel?.kind === "sheet" ? "1 Sheet Selected" : count ? `${count} ${kind === "3d" ? (count === 1 ? "Object" : "Objects") : count === 1 ? "Element" : "Elements"} Selected` : "Nothing Selected";
        const mode = kind === "3d" ? (this.model.cam.ortho ? "Orthographic" : "Perspective") : kind === "sheet" ? "Sheet / 2D" : kind === "schedule" ? "Schedule" : kind === "drawing" ? `${store.tab?.title ?? ""} / 2D` : "";
        const modeBtn = kind === "3d" ? h("button", { type: "button", on: { click: () => this.model.setOrtho(!this.model.cam.ortho) }, attrs: { title: "Switch projection" } }, mode) : h("span", { text: mode });
        const gl = this.model.stats;
        this.rangeFields.update(kind === "drawing" ? store.drawing?.view_range ?? null : null);
        replace(this.status, h("span", { text: store.status }), h("div", { class: "spacer" }), jobChip(store), this.syncIndicator(), store.project && kind === "drawing" && store.drawing?.view_range ? this.rangeFields.el : null, store.project && (kind === "3d" || kind === "drawing") ? this.gridReadout(kind) : null, store.project && (kind === "3d" || kind === "drawing") ? h("button", { type: "button", class: "snap-toggle", text: "Grid snap", attrs: { "aria-pressed": String(store.snapGrid), title: `Snap the pointer to the grid${keymap.bindings("view.snap")[0] ? ` (${keymap.bindings("view.snap")[0]})` : ""}. Snapping to ends, midpoints and intersections stays on.` },
            on: { click: () => store.setSnapGrid(!store.snapGrid) } }) : null, store.project ? h("span", { attrs: { title: "Drawing unit" } }, store.unit) : null, modeBtn, store.project ? h("span", { text: selection }) : null, kind === "3d" && !gl.webgl ? h("span", { text: "WebGL unavailable" }) : null, h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": "Appearance" }, on: { click: () => appearanceDialog() } }, glyph("settings")));
    }
    /** "Grid = 10.0 mm": the grid's size, beside the snap switch. This is the increment the pointer snaps to (with a fixed spacing, the spacing itself; automatic, the lines
     *  that are drawn). Clicking it sets a fixed spacing or returns to automatic. */
    gridReadout(kind) {
        const unit = store.unit, factor = UNIT_MM[unit] ?? 1;
        let size, title;
        if (kind === "drawing") {
            const g = this.drawing.grid();
            size = g.snap;
            title = g.auto ? "Grid spacing follows the zoom. Click to fix it."
                : g.collapsed ? `Fixed spacing ${formatGridSize((store.gridSpacingMm ?? 0) / factor, unit)} is too fine to aim at this zoom: lines and snapping use ${formatGridSize(g.display, unit)}. Click to change it.`
                    : g.display === g.snap ? "Fixed grid spacing. Click to change it." : `Fixed grid spacing; lines are drawn every ${formatGridSize(g.display, unit)} at this zoom, the pointer snaps to every ${formatGridSize(g.snap, unit)}. Click to change it.`;
        }
        else {
            size = (store.gridSpacingMm ?? 100) / factor;
            title = store.gridSpacingMm === null ? "The 3D ground snaps to 100 mm. Click to fix a spacing for every view." : "Fixed grid spacing. Click to change it.";
        }
        const button = h("button", { type: "button", class: "grid-size", text: `Grid = ${formatGridSize(size, unit)}`, attrs: { title, "aria-label": `Grid size ${formatGridSize(size, unit)}. Change` },
            on: { click: () => this.gridMenu(button) } });
        return button;
    }
    gridMenu(anchor) {
        const unit = store.unit, factor = UNIT_MM[unit] ?? 1;
        const fix = (mm) => ({ label: `${formatGridSize(mm / factor, unit)}${store.gridSpacingMm === mm ? "  ✓" : ""}`, icon: "grid", run: () => store.setGridSpacingMm(mm) });
        openMenu(anchor, [
            { label: `Automatic (follows the zoom)${store.gridSpacingMm === null ? "  ✓" : ""}`, icon: "grid", run: () => store.setGridSpacingMm(null) },
            "separator",
            ...[1, 5, 10, 50, 100, 500, 1000].map(fix),
            "separator",
            { label: "Set spacing…", icon: "edit", run: () => {
                    void numberPrompt({ title: "Grid spacing", label: "Spacing", unit, value: (store.gridSpacingMm ?? 100) / factor, confirmLabel: "Set spacing" })
                        .then((v) => { if (v !== null)
                        store.setGridSpacingMm(v * factor); });
                } },
        ], { label: "Grid spacing" });
    }
    /** How the documentation stands against the model: sheets that differ from their last issue and tags whose element is gone. Silent when all is in step. */
    syncIndicator() {
        const sync = store.sync;
        if (!store.project || !sync)
            return null;
        const stale = sync.sheets.filter((x) => x.state === "changed"), detached = sync.detached_tags;
        if (!stale.length && !detached.length)
            return null;
        const parts = [stale.length ? `${stale.length} ${stale.length === 1 ? "sheet" : "sheets"} changed` : "", detached.length ? `${detached.length} detached ${detached.length === 1 ? "tag" : "tags"}` : ""].filter(Boolean);
        const button = h("button", { type: "button", class: "sync-chip", attrs: { title: "Documentation that no longer matches the model", "aria-label": `Documentation: ${parts.join(", ")}` }, text: parts.join(" · "),
            on: { click: () => this.syncMenu(button) } });
        return button;
    }
    syncMenu(anchor) {
        const sync = store.sync;
        if (!sync)
            return;
        const node = (id) => flatten(store.tree).find((n) => n.open?.id === id);
        const entries = [
            ...sync.sheets.filter((x) => x.state === "changed").map((x) => ({ label: `${x.number} ${x.name}: changed since ${x.revision || "issue"} (${x.changed.join(", ")})`, icon: "page", run: () => { const n = node(x.id); if (n?.open)
                    void store.openTab(n.open, n.label); } })),
            ...sync.detached_tags.map((t) => ({ label: `Tag in ${t.view_name}: its element was deleted`, icon: "tag", run: () => { const n = node(t.view); if (n?.open)
                    void store.openTab(n.open, n.label); } })),
        ];
        openMenu(anchor, entries, { label: "Documentation out of step" });
    }
    renderToast() {
        const c = store.check;
        const issues = c?.issues ?? [];
        const show = !!store.project && !!c && issues.length > 0 && store.assistantDismissedFor !== c.revision;
        this.toastEl.hidden = !show;
        if (!show || !c)
            return;
        replace(this.toastEl, h("div", {}, h("div", { class: "title" }, glyph("check-circle"), "Model check"), h("div", { class: "msg", text: `${issues.length} ${issues.length === 1 ? "issue needs" : "issues need"} attention` })), h("button", { class: "review", type: "button", text: "Review", on: { click: () => reviewDialog(store) } }), h("button", { class: "dismiss", type: "button", attrs: { "aria-label": "Dismiss" }, on: { click: () => { store.assistantDismissedFor = c.revision; this.renderToast(); } } }, glyph("close")));
    }
}
