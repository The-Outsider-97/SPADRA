/** Application state and every call to the server. Views render from this and never talk to the network themselves. */
import { createClient, ApiError } from "../../../tools/web/src/api.js";
import { openDialog, openMenu, promptDialog, toast } from "../../../tools/web/src/ui.js";
import { h } from "../../../tools/web/src/dom.js";
import { Emitter } from "../../../tools/web/src/util.js";
import { normaliseVisual, updatedVisual } from "./visual_shading.js";
import { fixesOf, oneLine, present, presentUnexpected } from "./errors.js";
import { closedPolylinePoints, UNIT_MM } from "./geom2d.js";
import { regulationAlerts } from "./regulation_alerts.js";
import { importDialog } from "./interchange.js";
import { COMPONENT_KINDS, downpipeComponentsDialog, drainDialog } from "./gutters.js";
import { cornerDialog } from "./curtainwall.js";
import { relationshipEntries } from "./relationships_ui.js";
import { mirrorElements, pasteElements, pasteProperties } from "./transfer_ui.js";
const formatOf = (ref) => (ref.kind === "3d" ? "SGEO" : ref.kind === "schedule" ? "Schedule" : "SDRW");
/** A true/false setting kept in this browser only (a convenience for this person; the project does not depend on it). */
function readFlag(key, fallback) {
    try {
        const v = window.localStorage.getItem(key);
        return v === null ? fallback : v === "1";
    }
    catch {
        return fallback;
    }
}
function writeFlag(key, value) {
    try {
        window.localStorage.setItem(key, value ? "1" : "0");
    }
    catch { /* storage unavailable (private window): the setting lasts for this page only */ }
}
/** A number setting kept in this browser only; null when it was never set or storage is unavailable. */
function readNumber(key) {
    try {
        const v = window.localStorage.getItem(key);
        const n = v === null ? NaN : Number(v);
        return Number.isFinite(n) && n > 0 ? n : null;
    }
    catch {
        return null;
    }
}
function writeNumber(key, value) {
    try {
        if (value === null)
            window.localStorage.removeItem(key);
        else
            window.localStorage.setItem(key, String(value));
    }
    catch { /* storage unavailable: the setting lasts for this page only */ }
}
const AUTOSAVE_MINUTES = [0, 5, 10, 15, 30, 60];
/** The damaged-project details of a refused open, or null for any other error. */
export function damagedProject(error) {
    const d = error instanceof ApiError ? error.details : null;
    return d && typeof d.path === "string" && typeof d.damaged === "string" && Array.isArray(d.backups) && d.backups.length ? d : null;
}
function readAutosaveMinutes() {
    try {
        const setting = Number(window.localStorage.getItem("spadra.autosaveMinutes") ?? "0");
        return AUTOSAVE_MINUTES.some((minutes) => minutes === setting) ? setting : 0;
    }
    catch {
        return 0;
    }
}
export class Store {
    api = createClient({ slug: "spadra" });
    changed = new Emitter();
    /** A 3D view's visualization settings changed (or are being previewed): only the picture and the panel need to follow; nothing is reloaded. */
    visualChanged = new Emitter();
    /** The picture alone changed (the playhead moved); nothing in the project did. */
    frame = new Emitter();
    /** The playhead moved (the picture for it may still be on its way). */
    time = new Emitter();
    boot = null;
    project = null;
    tree = [];
    levels = [];
    tabs = [];
    active = -1;
    tool = "select";
    /** Whether the pointer snaps to the grid in the 2D and 3D views. Snapping to geometry (ends, midpoints, intersections) is separate and always on. */
    snapGrid = readFlag("spadra.snapGrid", true);
    showGrid = readFlag("spadra.showGrid", true);
    /** A fixed grid spacing in millimetres (the same for every 2D and 3D view and every drawing unit), or null for automatic: the 2D grid then follows the zoom. */
    gridSpacingMm = readNumber("spadra.gridSpacingMm");
    /** Whether the 3D view orbits about the selected element (otherwise about the point it looks at). */
    orbitSelection = readFlag("spadra.orbitSelection", true);
    /** Session preference, never stored in the project itself. Zero disables automatic saving. */
    autosaveMinutes = readAutosaveMinutes();
    recoveryFailed = false;
    /** Set by the shell: shows the backups of a damaged project and opens the chosen one; null when the person chooses none. */
    offerBackups = null;
    autosaveTimer = null;
    recoveryTimer = null;
    savePending = null;
    /** What the next wall will be: height in metres, thickness in millimetres, and which line the drawn path is: the wall's near face (the right-hand one looking along
     *  the path), its centre, or its far face, plus an offset in millimetres toward the far side. Shared by the 2D and 3D wall tools. */
    wallOptions = { height: 3.2, thickness: 250, reference: "centre", offset: 0 };
    /** What the next dimension will be: its direction, whether it is a continuous chain, and whether a chain gets an overall dimension. */
    dimensionOptions = { orientation: "aligned", chain: false, overall: true };
    /** One roof creation specification shared by plan and 3D modeling tools. */
    roofOptions = { kind: "flat", pitch: 30, thickness: 200 };
    /** What the Extrude, Void and Sweep tools make: depth and base in metres above the level, the sweep's profile in millimetres. */
    formOptions = { depth: 1, base: 0, voidDepth: 4, voidBase: -0.5, sweepWidth: 200, sweepHeight: 200, sweepShape: "rectangle", sweepBase: 0, sweepVoid: false,
        sweepPolygon: null, sweepPivot: "center", sweepAngle: 0, sweepOffset: [0, 0, 0], sweepMirror: false, sweepRadius: 0 };
    selection = null;
    properties = null;
    drawing = null;
    scene = null;
    schedule = null;
    /** The animation of the model, and the second being shown. Time 0 is the model as built. */
    animation = null;
    animTime = 0;
    /** The selected element's pose at ``animTime`` (null when nothing animatable is selected or no animation exists). */
    pose = null;
    /** While true, dragging the selected element in the 3D view makes a key instead of orbiting. Set by the timeline. */
    dragToKey = false;
    /** Playback is running: poses are not read for every frame. */
    playing = false;
    /** Which file conversions this installation can do (asked once per project load). */
    interop = null;
    check = null;
    regulationReport = null;
    regulationProject = null;
    regulationGeneration = 0;
    regulationMap = new Map();
    emptyRegulationMap = new Map();
    get regulationHighlights() {
        return this.project && this.regulationProject === this.project.id && this.regulationReport?.revision === this.project.revision ? this.regulationMap : this.emptyRegulationMap;
    }
    /** How the sheets and tags stand against the model; read after every change. */
    sync = null;
    assistantDismissedFor = -1;
    status = "Ready";
    busy = 0;
    /** Background operations (imports, exports, reports, checks, simulations) this session has started, newest first. */
    jobs = [];
    /** The picture of the jobs changed; nothing in the project did. */
    jobsChanged = new Emitter();
    /** The family the Family tool places. */
    family = null;
    /** Opens a dialog the server names (a Project Browser row or a link in Properties). Set by the shell, which owns the dialogs. */
    openDialog = null;
    /** Opens the SLAI Assistant panel (where proposals are reviewed). Set by the shell, which owns the panel. */
    openAssistant = null;
    /** A sketch started from a door/window context menu. The closed SDRW contour remains editable in its drawing and
     *  is associated with the opening after the user's next closed polyline command succeeds. */
    pendingOpeningSketch = null;
    /** Attribute clipboard is scoped to the currently open project; it stores IDs, never copied ownership. */
    attributeSource = null;
    /** Elements copied with Copy Element, for Paste Element (scoped to the open project like the attribute clipboard). */
    elementClip = null;
    /** What the selection is related to, for the 3D view to tint: role by element id, and the parent → child pairs. Null when nothing is related. */
    relationRoles = null;
    relationEdges = [];
    /** Model-element commands are shared by the 2D and 3D viewports and Project Browser. The menu belongs to the clicked
     *  element, not whichever model item happened to be previously selected. The server owns every geometry operation. */
    openModelContextMenu(id, category, anchor, at = {}) {
        if (category === "structural" || category === "flashing") {
            void this.accessoryContextMenu(id, category, anchor);
            return;
        }
        const entries = [{ label: "Select element", icon: "select", run: () => { void this.select({ kind: "model", ids: [id] }); } }];
        if (this.scene?.objects.find((o) => o.id === id)?.group)
            entries.push({ label: "Select only this element (not its group)", icon: "select", run: () => { void this.select({ kind: "model", ids: [id], member: true }); } });
        const picked = this.selection?.kind === "model" && this.selection.ids.includes(id) ? this.selection.ids : [id];
        const clip = this.attributeSource?.project === this.project?.id ? this.attributeSource : null;
        entries.push("separator", { label: picked.length > 1 ? `Copy Element (${picked.length})` : "Copy Element", icon: "copy", run: () => {
                if (!this.project)
                    return;
                this.elementClip = { ids: picked, project: this.project.id };
                toast(`Copied ${picked.length === 1 ? "the element" : `${picked.length} elements`}. Choose Paste Element to make a copy.`, { kind: "info", timeoutMs: 2500 });
            } });
        if (this.elementClip?.project === this.project?.id) {
            const clipboard = this.elementClip;
            entries.push({ label: "Paste Element…", icon: "paste", run: () => { void pasteElements(this, clipboard); } });
        }
        entries.push({ label: picked.length > 1 ? `Mirror Element (${picked.length})…` : "Mirror Element…", icon: "mirror", run: () => { void mirrorElements(this, picked); } });
        entries.push("separator", { label: "Copy Properties", icon: "copy", run: () => {
                if (!this.project)
                    return;
                this.attributeSource = { id, category, project: this.project.id, name: this.scene?.objects.find((o) => o.id === id)?.name ?? category };
                toast(`Copied the properties of this ${category}. Select the destination elements, then choose Paste Properties or Mirror Properties.`, { kind: "info" });
            } });
        if (clip && clip.category === category && !picked.every((p) => p === clip.id)) {
            entries.push({ label: "Paste Properties…", icon: "paste", run: () => { void pasteProperties(this, clip, picked, "copy"); } }, { label: "Mirror Properties…", icon: "mirror", run: () => { void pasteProperties(this, clip, picked, "mirror"); } });
        }
        entries.push(...relationshipEntries(this, id));
        const edgePrompt = async (title) => {
            const value = await promptDialog({ title, label: "Boundary edge number (1, 2, …) or all", value: "all", confirmLabel: title,
                validate: (s) => /^(all|[1-9]\d*)$/i.test(s.trim()) ? null : "Enter an edge number or all." });
            return value === null ? null : value.trim().toLowerCase();
        };
        if (category === "roof") {
            entries.push("separator", { label: "Add Ridge Beam", icon: "beam", run: () => { void this.run("model.add_roof_accessory", { roof: id, kind: "ridge_beam" }); } }, { label: "Add Ridge Strap", icon: "beam", run: () => { void this.run("model.add_roof_accessory", { roof: id, kind: "ridge_strap" }); } }, { label: "Add Roof Edge", icon: "line", run: () => {
                    void (async () => {
                        const value = await promptDialog({ title: "Add roof edge", label: "Boundary edge number (1, 2, …) or all", value: "all", confirmLabel: "Add roof edge",
                            validate: (s) => /^(all|[1-9]\d*)$/i.test(s.trim()) ? null : "Enter an edge number or all." });
                        if (value !== null)
                            await this.run("model.add_roof_accessory", { roof: id, kind: "roof_edge", edge: value.trim().toLowerCase() });
                    })();
                } }, { label: "Add Drip Edge", icon: "line", run: () => {
                    void (async () => {
                        const edge = await edgePrompt("Add drip edge");
                        if (edge !== null)
                            await this.run("model.add_roof_accessory", { roof: id, kind: "drip_edge", edge });
                    })();
                } });
        }
        if (category === "downpipe") {
            const add = (kind) => { void this.run("model.edit_downpipe", { id, action: "add", kind }); };
            entries.push("separator", { label: "Edit Components…", icon: "downpipe", run: () => { void downpipeComponentsDialog(this, id); } }, ...COMPONENT_KINDS.map(([kind, label]) => ({ label: `Add ${label}`, icon: kind === "pipe" ? "downpipe" : "polyline", run: () => add(kind) })), "separator", { label: "Add Ground Inlet Below", icon: "report", run: () => { void drainDialog(this, { downpipe: id, kind: "inlet" }); } });
        }
        if (category === "floor") {
            entries.push("separator", { label: "Add Point Drain Here…", icon: "report", run: () => { void drainDialog(this, { ...at, kind: "gully" }); } }, { label: "Add Channel Drain Here…", icon: "report", run: () => { void drainDialog(this, { ...at, kind: "channel" }); } });
        }
        if (category === "curtainwall") {
            entries.push("separator", { label: "Corner at Start…", icon: "curtainwall", run: () => { void cornerDialog(this, id, "start"); } }, { label: "Corner at End…", icon: "curtainwall", run: () => { void cornerDialog(this, id, "end"); } });
        }
        if (category === "wall" || category === "curtainwall") {
            const selected = this.selection?.kind === "model" && this.selection.ids.includes(id) ? this.selection.ids : [id];
            const candidates = new Map((this.scene?.objects ?? []).map((obj) => [obj.id, obj.category]));
            const wallIds = selected.filter((target) => target === id || ["wall", "curtainwall"].includes(candidates.get(target) ?? ""));
            entries.push("separator", { label: "Stand on the Floor Below", icon: "floor", run: () => { void this.run("model.attach_wall", { ids: wallIds, to: "floor" }); } }, { label: "Free the Base from the Floor", icon: "close", run: () => { void this.run("model.detach_wall", { ids: wallIds, from: "floor" }); } }, { label: "Attach Top to Roof…", icon: "roof", run: () => { void this.attachTopToRoof(wallIds); } }, { label: "Free the Top", icon: "close", run: () => { void this.run("model.detach_wall", { ids: wallIds, from: "roof" }); } });
        }
        if (category === "door" || category === "window") {
            entries.push("separator", { label: "Add Opening Profile", icon: "rectangle", run: () => { void this.standardOpeningProfile(id, category); } }, { label: "Use Existing SDRW Profile…", icon: "polyline", run: () => { void this.chooseOpeningDrawingProfile(id); } }, { label: "Sketch New SDRW Profile…", icon: "polyline", run: () => { void this.startOpeningProfileSketch(id); } }, { label: "Import SDRW Profile into Drawing…", icon: "folder", run: () => { void this.importOpeningDrawingProfile(); } }, "separator", { label: "Replace Opening Profile…", icon: "rectangle", run: () => { void this.standardOpeningProfile(id, category, true); } }, { label: "Replace Opening Profile from SDRW…", icon: "polyline", run: () => { void this.chooseOpeningDrawingProfile(id, true); } }, { label: "Sketch Replacement Profile…", icon: "polyline", run: () => { void this.startOpeningProfileSketch(id, true); } }, { label: "Remove Opening Profile", icon: "close", run: () => { void this.run("model.remove_opening_profile", { opening: id }); } });
        }
        openMenu(anchor, entries, { label: `${category} actions` });
    }
    /** A roof edge member or drip edge: what it is decides the menu, so it is read first (one small request). */
    async accessoryContextMenu(id, category, anchor) {
        let accessory;
        try {
            accessory = (await this.api.post("/properties", { model: id })).accessory;
        }
        catch {
            accessory = undefined;
        }
        const entries = [{ label: "Select element", icon: "select", run: () => { void this.select({ kind: "model", ids: [id] }); } }];
        if (accessory === "roof_edge")
            entries.push("separator", { label: "Add Drip Edge on This Edge", icon: "line", run: () => { void this.run("model.add_roof_accessory", { member: id, kind: "drip_edge" }); } });
        if (accessory === "drip_edge")
            entries.push("separator", { label: "Add Roof Edge Member on This Edge", icon: "line", run: () => { void this.run("model.add_roof_accessory", { member: id, kind: "roof_edge" }); } });
        if (anchor.isConnected)
            openMenu(anchor, entries, { label: `${category} actions` });
    }
    /** Attach the top of a wall or curtain wall to a roof: the one roof in the model, or the one the person picks. */
    async attachTopToRoof(ids) {
        const roofs = (this.scene?.objects ?? []).filter((o) => o.category === "roof");
        let roof = roofs.length === 1 ? roofs[0]?.id : undefined;
        if (!roof) {
            if (!roofs.length) {
                toast("Attach to a roof from the 3D view, or select the wall and the roof together and use Attach to roof.", { kind: "info" });
                return;
            }
            const select = h("select", { attrs: { "aria-label": "Roof" } }, ...roofs.map((r) => h("option", { value: r.id, text: r.name })));
            const choice = await openDialog({ title: "Attach top to roof", size: "narrow", body: h("div", {}, h("label", { text: "Roof" }), select),
                actions: [{ label: "Attach", kind: "primary", run: () => select.value }] }).result;
            if (!choice)
                return;
            roof = choice;
        }
        await this.run("model.attach_wall", { ids, to: "roof", roof });
    }
    async standardOpeningProfile(opening, category, replace = false) {
        const width = await promptDialog({ title: `${replace ? "Replace" : "Add"} ${category} opening profile`, label: "Profile face width (mm)", value: "50",
            confirmLabel: replace ? "Replace profile" : "Add profile",
            validate: (s) => Number.isFinite(Number(s)) && Number(s) >= 5 && Number(s) <= 250 ? null : "Enter 5–250 mm." });
        if (width !== null)
            await this.run("model.add_opening_profile", { opening, width: Number(width), replace });
    }
    async importOpeningDrawingProfile() {
        const drawing = flatten(this.tree).find((n) => n.open?.id === this.tab?.ref.id && n.open?.kind === "drawing")
            ?? flatten(this.tree).find((n) => n.open?.kind === "drawing");
        if (!drawing?.open) {
            toast("Create an SDRW drawing before importing a profile.", { kind: "info" });
            return;
        }
        await this.openTab(drawing.open, drawing.label);
        toast("Import the SDRW file into this drawing, then right-click the opening and choose Use Existing SDRW Profile.", { kind: "info", timeoutMs: 9000 });
        await importDialog(this, "drawing");
    }
    /** Enumerate actual closed SDRW polygons, not arbitrary drawing objects: the model command validates the source again. */
    async openingProfileSources() {
        const sources = [];
        for (const node of flatten(this.tree)) {
            if (node.open?.kind !== "drawing")
                continue;
            // A referenced drawing may be temporarily unavailable. Keep usable views visible rather than rejecting the entire chooser.
            let data = null;
            try {
                data = this.drawing?.view.id === node.open.id ? this.drawing : await this.api.get(`/drawing/${node.open.id}`);
            }
            catch {
                continue;
            }
            if (!data)
                continue;
            for (const entity of data.entities) {
                // Closed by its flag or drawn back to its first point; a drawing that is listed twice in the tree is offered once.
                if (!closedPolylinePoints(entity) || sources.some((s) => s.drawing === node.open?.id && s.entity === entity.id))
                    continue;
                sources.push({ drawing: node.open.id, entity: entity.id, label: `${node.label} · ${entity.layer} · ${entity.id.slice(0, 8)}` });
            }
        }
        return sources;
    }
    async chooseOpeningDrawingProfile(opening, replace = false) {
        const sources = await this.openingProfileSources();
        if (!sources.length) {
            toast("No closed SDRW polyline is available. Draw a closed profile first, or use Sketch New SDRW Profile.", { kind: "info" });
            return;
        }
        const options = sources.map((source, index) => h("option", { value: String(index), text: source.label }));
        const select = h("select", { attrs: { "aria-label": "Closed SDRW profile" } }, ...options);
        const body = h("div", {}, h("label", { text: "Use a closed profile from a drawing" }), select, h("p", { class: "muted", text: "The model stores the drawing and entity reference; edit the source contour to retain a reusable, editable profile." }));
        const choice = await openDialog({ title: replace ? "Replace opening profile" : "Use SDRW opening profile", size: "normal", body,
            actions: [{ label: replace ? "Replace profile" : "Add profile", kind: "primary", run: () => Number(select.value) }] }).result;
        if (choice === null)
            return;
        const source = sources[choice];
        if (source)
            await this.run("model.add_opening_profile", { opening, profile_drawing: source.drawing, profile_entity: source.entity, replace });
    }
    async startOpeningProfileSketch(opening, replace = false) {
        const drawings = flatten(this.tree).filter((n) => n.open?.kind === "drawing");
        if (!drawings.length) {
            toast("Create an SDRW drawing before sketching an opening profile.", { kind: "info" });
            return;
        }
        const selected = drawings.find((n) => n.open?.id === this.tab?.ref.id) ?? drawings[0];
        if (!selected?.open)
            return;
        this.pendingOpeningSketch = { opening, drawing: selected.open.id, replace };
        await this.openTab(selected.open, selected.label);
        this.setTool("polyline");
        toast("Sketch the profile cross-section in SDRW, then press C to close it. Escape cancels the association.", { kind: "info", timeoutMs: 9000 });
    }
    /** Called once at start-up: ask the server what exists. */
    async init() {
        this.boot = await this.api.get("/bootstrap");
        this.project = this.boot.project;
        if (this.project)
            await this.loadProject(true);
        await this.loadJobs(true); // the server keeps operations across a reload of the page
        this.changed.emit();
    }
    get tab() { return this.tabs[this.active] ?? null; }
    get unit() { return this.project?.unit ?? "mm"; }
    get saved() { return !!this.project && !this.project.dirty; }
    setStatus(text) { this.status = text; this.changed.emit(); }
    /** Run a server call; any failure becomes a readable toast (what kind of problem, what happened, what to do) and a null result. */
    async guard(work, what, original) {
        this.busy += 1;
        try {
            return await work();
        }
        catch (error) {
            if (error instanceof ApiError && fixesOf(error).length) {
                void this.offerFixes(error, original); // the server located the problem and has exact corrections: offer them
            }
            else if (error instanceof ApiError) {
                toast(oneLine(present(error, this.boot?.errors)), { kind: "error" });
                if (error.status === 409 && this.project)
                    await this.refresh();
            }
            else {
                toast(oneLine(presentUnexpected(error, what ?? "That")), { kind: "error" });
            }
            return null;
        }
        finally {
            this.busy -= 1;
        }
    }
    /** A change the model cannot build, with the place it fails and corrections the server checked: say where, and let the person pick one. A correction
     *  that changes the very value that was asked for replaces the change; any other is applied first and the original change is then made again. */
    async offerFixes(error, original) {
        const d = error.details;
        const fixes = fixesOf(error);
        const p = present(error, this.boot?.errors);
        const instead = (f) => !!original && original.op === "model.set_property"
            && f.steps.some((st) => st.op === "model.set_property" && st.params["id"] === original.params["id"] && st.params["key"] === original.params["key"]);
        const show = async () => {
            if (!d.element)
                return;
            await this.select(d.part ? { kind: "model", ids: [d.element], part: d.part } : { kind: "model", ids: [d.element] });
            if (!this.properties)
                await this.select({ kind: "model", ids: [d.element] }); // that part only exists in the change that was refused
        };
        const apply = async (f) => {
            for (const st of f.steps)
                if (!(await this.run(st.op, st.params)))
                    return false;
            if (original && !instead(f))
                return !!(await this.run(original.op, original.params));
            return true;
        };
        const list = h("div", { css: { display: "grid", gap: "0.4rem" } }, ...fixes.map((f) => h("button", { class: "btn", type: "button",
            text: instead(f) ? `Instead: ${f.label}` : `${f.label}, then make the change`,
            on: { click: () => { handle.close(true); void apply(f).then((ok) => { if (ok)
                    toast(`Done: ${f.label}. Undo takes it back step by step.`, { kind: "ok" }); }); } } })));
        const handle = openDialog({
            title: "This change cannot be built as it is", size: "normal", cancelLabel: "Leave it",
            body: h("div", { css: { display: "grid", gap: "0.75rem" } }, h("p", { text: /[.!?]$/.test(p.message) ? p.message : `${p.message}.` }), d.positions_mm ? h("p", { class: "muted", text: `Between ${d.positions_mm.map((v) => `${v.toLocaleString(undefined, { maximumFractionDigits: 0 })} mm`).join(" and ")}: ${Math.max(0, d.gap_mm ?? 0).toFixed(0)} mm free, ${d.needed_mm ?? 0} mm needed. Nothing was changed.` }) : null, h("p", { text: "Corrections that make it buildable:" }), list, p.recovery ? h("p", { class: "muted", text: p.recovery }) : null, d.element ? h("button", { class: "tool-inline", type: "button", text: "Show the element", on: { click: () => { void show(); } } }) : null),
        });
        await handle.result;
    }
    // ------------------------------------------------------------------------------------------------------- project lifecycle
    async newProject(name, unit, discard = false, directory) {
        const summary = await this.guard(() => this.api.post("/project/new", { name, unit, discard, directory, persist: true }), "Creating the project");
        if (!summary)
            return false;
        this.clearRegulation();
        this.project = summary;
        this.tabs = [];
        this.active = -1;
        this.selection = null;
        this.properties = null;
        this.drawing = null;
        this.scene = null;
        await this.loadProject(true);
        this.changed.emit();
        return true;
    }
    async openProject(path, discard = false) {
        const summary = await this.guard(() => this.api.post("/project/open", { path, discard }).catch(async (error) => {
            const damage = damagedProject(error); // the folder is damaged but holds earlier versions: offer those before giving up
            const recovered = damage && this.offerBackups ? await this.offerBackups(damage, error.message, discard) : null;
            if (recovered)
                return recovered;
            throw error;
        }), "Opening the project");
        if (!summary)
            return false;
        this.clearRegulation();
        this.project = summary;
        this.tabs = [];
        this.active = -1;
        this.selection = null;
        this.properties = null;
        this.drawing = null;
        this.scene = null;
        await this.loadProject(true);
        for (const w of summary.warnings)
            toast(w, { kind: "info" });
        this.changed.emit();
        return true;
    }
    async save() {
        if (!this.project)
            return false;
        if (this.savePending)
            return this.savePending;
        const source = this.project;
        const save = async () => {
            const result = await this.guard(() => this.api.post("/project/save", { ...(source.path ? {} : { name: source.name }), expected_revision: source.revision }), "Saving");
            if (!result)
                return false;
            // A later command may have completed while the save response was in flight.
            // Never clear a newer unsaved revision with an older save response.
            if (this.project?.id === source.id && this.project.revision === source.revision)
                this.project = result.project;
            else if (this.project?.id === source.id && !this.project.path)
                this.project = { ...this.project, path: result.path };
            this.boot = this.boot ? { ...this.boot, recent: (await this.guard(() => this.api.get("/bootstrap")))?.recent ?? this.boot.recent } : this.boot;
            this.setStatus(`Saved to ${result.path}`);
            return true;
        };
        this.savePending = save();
        try {
            return await this.savePending;
        }
        finally {
            this.savePending = null;
        }
    }
    /** The shell starts this once; changing the interval replaces the existing timer. */
    startAutosave() { this.scheduleAutosave(); this.startRecoveryCopies(); }
    /** Independent of the "save automatically" setting: while a project has unsaved changes, a recovery copy is written every minute (``recovery_copy_seconds`` in spadra_config.yaml),
     *  so a crash loses at most that minute. It never saves the project itself and never changes what is on screen. When it fails (a full disk) the status bar says so once, and each next turn
     *  tries again: the last complete copy is still there. */
    startRecoveryCopies(intervalMs = (this.boot?.recovery_copy_seconds ?? 60) * 1000) {
        if (this.recoveryTimer !== null)
            window.clearInterval(this.recoveryTimer);
        this.recoveryTimer = null;
        if (intervalMs <= 0)
            return;
        this.recoveryTimer = window.setInterval(() => { void this.writeRecoveryCopy(); }, intervalMs);
    }
    async writeRecoveryCopy() {
        if (!this.project?.dirty)
            return false;
        try {
            const r = await this.api.post("/project/autosave", {});
            this.recoveryFailed = false;
            return r.autosaved !== null;
        }
        catch (error) {
            if (!this.recoveryFailed)
                this.setStatus(`Unsaved work could not be copied aside for recovery${error instanceof ApiError ? ` (${error.message})` : ""}: save the project`);
            this.recoveryFailed = true;
            return false;
        }
    }
    /** Recovery copies left by an earlier session (or by this one) on this computer, newest first. */
    async listRecoveryCopies() {
        try {
            return (await this.api.get("/project/autosaves")).autosaves;
        }
        catch {
            return [];
        }
    }
    /** Open a recovery copy as a new, unsaved project. The copy it came from stays until the new project is saved. */
    async recoverAutosave(a, discard = false) {
        const summary = await this.guard(() => this.api.post("/project/autosave/recover", { project: a.project, id: a.id, discard }), "Recovering the unsaved work");
        if (!summary)
            return false;
        this.clearRegulation();
        this.project = summary;
        this.tabs = [];
        this.active = -1;
        this.selection = null;
        this.properties = null;
        this.drawing = null;
        this.scene = null;
        await this.loadProject(true);
        for (const w of summary.warnings)
            toast(w, { kind: "info" });
        this.changed.emit();
        return true;
    }
    async discardRecoveryCopies(project) {
        try {
            await this.api.post("/project/autosave/discard", { project });
            return true;
        }
        catch {
            return false;
        }
    }
    setAutosaveMinutes(minutes) {
        if (!AUTOSAVE_MINUTES.some((n) => n === minutes))
            throw new RangeError("Unsupported autosave interval");
        this.autosaveMinutes = minutes;
        try {
            window.localStorage.setItem("spadra.autosaveMinutes", String(minutes));
        }
        catch { /* session-only */ }
        this.scheduleAutosave();
        this.changed.emit();
    }
    scheduleAutosave() {
        if (this.autosaveTimer !== null)
            window.clearInterval(this.autosaveTimer);
        this.autosaveTimer = this.autosaveMinutes > 0 ? window.setInterval(() => {
            if (this.project?.dirty && !this.savePending)
                void this.save();
        }, this.autosaveMinutes * 60_000) : null;
    }
    /** Save a copy under a new name and carry on with the copy. The server never overwrites another project. */
    async saveAs(name) {
        if (!this.project)
            return false;
        if (this.savePending)
            await this.savePending;
        const source = this.project;
        if (!source)
            return false;
        const task = async () => {
            const result = await this.guard(() => this.api.post("/project/save", { name, save_as: true, expected_revision: source.revision }), "Saving a copy");
            if (!result)
                return false;
            if (this.project?.id === source.id && this.project.revision === source.revision)
                this.project = result.project;
            this.boot = this.boot ? { ...this.boot, recent: (await this.guard(() => this.api.get("/bootstrap")))?.recent ?? this.boot.recent } : this.boot;
            this.setStatus(`Saved a copy to ${result.path}`);
            return true;
        };
        this.savePending = task();
        try {
            return await this.savePending;
        }
        finally {
            this.savePending = null;
        }
    }
    /** Open one of this project's backups as a new, unsaved copy. The project it came from is not touched. */
    async recover(backup, discard = false) {
        const summary = await this.guard(() => this.api.post("/project/recover", { backup, discard }), "Recovering the backup");
        if (!summary)
            return false;
        this.clearRegulation();
        this.project = summary;
        this.tabs = [];
        this.active = -1;
        this.selection = null;
        this.properties = null;
        this.drawing = null;
        this.scene = null;
        await this.loadProject(true);
        for (const w of summary.warnings)
            toast(w, { kind: "info" });
        this.changed.emit();
        return true;
    }
    async close(discard) {
        const done = await this.guard(() => this.api.post("/project/close", { discard }), "Closing");
        if (!done)
            return false;
        this.clearRegulation();
        this.project = null;
        this.tree = [];
        this.levels = [];
        this.tabs = [];
        this.active = -1;
        this.selection = null;
        this.properties = null;
        this.drawing = null;
        this.scene = null;
        this.check = null;
        this.sync = null;
        this.boot = (await this.guard(() => this.api.get("/bootstrap"))) ?? this.boot;
        this.changed.emit();
        return true;
    }
    async loadProject(openFirst) {
        const data = await this.guard(() => this.api.get("/project/tree"), "Reading the project");
        if (!data)
            return;
        this.project = data.project;
        this.tree = data.tree.sections;
        this.levels = data.levels;
        this.interop = await this.loadInterop();
        if (openFirst && this.tabs.length === 0) {
            // The tabs a project opens with: its 3D model and its first plan, as the screenshots show.
            const views = flatten(this.tree).filter((n) => n.open && n.open.kind !== "sheet");
            const model = views.find((n) => n.open?.kind === "3d");
            const plan = views.find((n) => n.open?.kind === "drawing");
            for (const n of [model, plan])
                if (n?.open)
                    this.tabs.push({ ref: n.open, title: n.label, format: formatOf(n.open) });
            this.active = this.tabs.length > 1 ? 1 : this.tabs.length - 1;
            await this.loadActive();
        }
        await this.loadCheck();
    }
    // ------------------------------------------------------------------------------------------------------------------ data
    /** Re-read everything that can have changed after an edit, undo, redo or another tab becoming active. */
    /** Read the project again. When a newer refresh starts meanwhile, the older one stops, so an answer that is already out of date never replaces a newer one, and waits for the newer. */
    async refresh() {
        const mine = ++this.refreshes;
        this.refreshing = this.read(() => mine === this.refreshes);
        for (let seen = 0; seen !== this.refreshes;) {
            seen = this.refreshes;
            await this.refreshing;
        }
    }
    refreshes = 0;
    refreshing = Promise.resolve();
    async read(newest) {
        if (!this.project)
            return;
        const data = await this.guard(() => this.api.get("/project/tree"));
        if (!newest())
            return;
        if (data) {
            this.project = data.project;
            this.tree = data.tree.sections;
            this.levels = data.levels;
        }
        // A tab whose view or sheet no longer exists is closed rather than left showing nothing.
        const nodes = flatten(this.tree);
        const ids = new Set(nodes.map((n) => n.open?.id).filter(Boolean));
        this.tabs = this.tabs.filter((t) => ids.has(t.ref.id));
        for (const t of this.tabs)
            t.title = nodes.find((n) => n.open?.id === t.ref.id)?.label ?? t.title; // a renamed view keeps its tab in step
        this.active = Math.min(this.active, this.tabs.length - 1);
        await this.loadActive();
        if (!newest())
            return;
        this.dropVanishedSelection();
        await this.loadProperties();
        await this.loadRelations();
        await this.loadCheck();
        if (newest())
            this.changed.emit();
    }
    /** After an edit, undo or delete, forget selected things that no longer exist instead of asking the server about them. */
    dropVanishedSelection() {
        const sel = this.selection;
        if (!sel || sel.kind === "sheet" || sel.kind === "level")
            return;
        if (sel.kind === "model" && this.animation?.animation)
            return; // an element the animation hides is not in the picture but is still there; loadProperties drops a really deleted one
        const listed = () => flatten(this.tree).map((n) => n.select?.model).filter((id) => !!id); // elements with no solid (grids, arrays) are not in the 3D scene, but the browser lists them
        const live = sel.kind === "drawing" ? this.drawing?.entities.map((e) => e.id) : this.scene ? [...this.scene.objects.map((o) => o.id), ...listed()] : undefined;
        if (!live)
            return; // that view is not the one on screen, so there is nothing to compare with
        const ids = sel.ids.filter((id) => live.includes(id));
        this.selection = ids.length ? { ...sel, ids } : null;
    }
    async loadActive() {
        const tab = this.tab, mine = ++this.loads;
        this.drawing = null;
        this.scene = null;
        this.schedule = null;
        if (!tab)
            return;
        if (tab.ref.kind === "3d")
            await this.loadAnimation();
        if (tab.ref.kind === "schedule") {
            const got = await this.guard(() => this.api.get(`/schedule/${tab.ref.id}`), "Reading the schedule");
            if (mine === this.loads)
                this.schedule = got;
        }
        else if (tab.ref.kind === "3d") {
            const got = await this.guard(() => this.api.get("/scene", this.sceneQuery()), "Reading the model");
            if (mine === this.loads) {
                this.scene = got;
                await this.loadPose();
            }
        }
        else if (tab.ref.kind === "drawing") {
            const got = await this.guard(() => this.api.get(`/drawing/${tab.ref.id}`), "Reading the drawing");
            if (mine === this.loads)
                this.drawing = got;
        }
    }
    loads = 0; // an answer for a view that was asked for again meanwhile is dropped
    /** ``time`` is asked for whenever an animation exists, including at 0: a key at the start may already differ from the model as built. */
    sceneQuery(time = this.animTime) {
        const view = this.tab?.ref.kind === "3d" ? { view: this.tab.ref.id } : {};
        return { ...view, ...(this.animation?.animation ? { time: String(time) } : {}) };
    }
    async loadAnimation() {
        if (!this.project || !this.boot?.capabilities.animation) {
            this.animation = null;
            this.animTime = 0;
            return;
        }
        this.animation = await this.guard(() => this.api.get("/animation"), "Reading the animation");
        const duration = this.animation?.animation?.duration ?? 0;
        if (!this.animation?.animation)
            this.animTime = 0;
        else if (this.animTime > duration)
            this.animTime = duration;
    }
    /** The frame length in seconds, from the project's frame rate. */
    get frameLength() { return 1 / (this.animation?.settings.fps || 24); }
    /** Show the model as the animation has it at ``seconds`` (snapped to a whole frame). Only the picture changes; nothing is edited. */
    async seek(seconds) {
        const duration = this.animation?.animation?.duration ?? this.animation?.settings.duration ?? 0;
        const fps = this.animation?.settings.fps || 24;
        this.animTime = Math.max(0, Math.min(duration, Math.round(Math.round(seconds * fps) / fps * 1e6) / 1e6));
        this.time.emit();
        if (this.tab?.ref.kind !== "3d")
            return;
        const scene = await this.guard(() => this.api.get("/scene", this.sceneQuery()), "Reading the model");
        if (scene) {
            this.scene = scene;
            this.frame.emit();
        }
        if (!this.playing) {
            await this.loadPose();
            this.time.emit();
        }
    }
    /** Read the selected element's pose at the playhead from the Animation Agent's evaluation. */
    async loadPose() {
        const sel = this.selection?.kind === "model" && this.selection.ids.length === 1 ? this.selection.ids[0] : undefined;
        if (!sel || !this.animation?.agent.available || this.tab?.ref.kind !== "3d") {
            this.pose = null;
            return;
        }
        try {
            this.pose = await this.api.get("/animation/pose", { id: sel, time: String(this.animTime) });
        }
        catch {
            this.pose = null;
        } // a vanished element has no pose
    }
    /** One animation command (``anim.<name>``), carried out through the SLAI Animation Agent. One revision, one undo step. */
    async animate(name, params) {
        return this.run(`anim.${name}`, params);
    }
    /** One raw edit of the animation, carried out by the SLAI Animation Agent. */
    async editAnimation(operation, payload) {
        return !!(await this.run("anim.edit", { operation, payload }));
    }
    async loadProperties() {
        const sel = this.selection;
        this.properties = null;
        let ref = null;
        if (!sel) { // nothing selected: a plan, section, elevation or schedule describes itself
            const tab = this.tab;
            const own = tab?.ref.kind === "schedule" || (tab?.ref.kind === "drawing" && ["plan", "section", "elevation"].includes(this.drawing?.view.kind ?? ""));
            if (!tab || !own)
                return;
            ref = { view: tab.ref.id };
        }
        else if (sel.kind === "model" && sel.ids[0])
            ref = sel.part ? { model: sel.ids[0], part: sel.part } : { model: sel.ids[0] };
        else if (sel.kind === "drawing" && sel.ids[0])
            ref = { drawing: sel.view, entity: sel.ids[0] };
        else if (sel.kind === "sheet")
            ref = { sheet: sel.id };
        else if (sel.kind === "level")
            ref = { level: sel.id };
        if (!ref)
            return;
        // The selected thing may be gone (deleted, or undone away). That is not an error to show: there is just nothing selected now.
        try {
            this.properties = await this.api.post("/properties", ref);
        }
        catch (error) {
            if (error instanceof ApiError && error.status === 404) {
                this.selection = null;
                this.properties = null;
                return;
            }
            this.selection = null;
            toast(error instanceof ApiError ? error.friendly : "Could not read the properties.", { kind: "error" });
        }
    }
    clearRegulation() {
        this.regulationGeneration++;
        this.regulationProject = null;
        this.regulationReport = null;
        this.regulationMap = new Map();
    }
    async refreshRegulations() {
        await this.loadRegulation();
        this.changed.emit();
    }
    async loadRegulation() {
        const project = this.project;
        if (!project) {
            this.clearRegulation();
            return;
        }
        const generation = ++this.regulationGeneration;
        try {
            const bundle = await this.api.get("/regulation");
            if (generation !== this.regulationGeneration || this.project?.id !== project.id || this.project.revision !== project.revision)
                return;
            this.regulationProject = project.id;
            this.regulationReport = bundle.report;
            this.regulationMap = regulationAlerts(bundle.report, project.revision);
        }
        catch {
            if (generation === this.regulationGeneration)
                this.clearRegulation();
        }
    }
    async loadCheck() {
        await this.loadRegulation();
        this.check = await this.guard(() => this.api.get("/check"));
        this.sync = await this.guard(() => this.api.get("/sync"));
    }
    // ----------------------------------------------------------------------------------------------------------- navigation
    async openTab(ref, title) {
        let index = this.tabs.findIndex((t) => t.ref.id === ref.id);
        if (index < 0) {
            this.tabs.push({ ref, title, format: formatOf(ref) });
            index = this.tabs.length - 1;
        }
        await this.activate(index);
    }
    async activate(index) {
        this.active = index;
        // Selected elements belong to the model, not to one view of it: they stay selected in the next view. A sheet, a schedule or a drafting view has its own properties to show, so there they
        // wait until a view of the model is open again.
        if (!this.opening) { // while another view is still opening (a double click opens one twice) the selection is not back yet
            if (this.selection?.kind === "model")
                this.carried = this.selection;
            else if (this.showsModel)
                this.carried = null;
        }
        this.selection = null;
        this.properties = null;
        this.opening++;
        try {
            await this.loadActive();
        }
        finally {
            this.opening--;
        }
        this.showsModel = this.tab?.ref.kind === "3d" || ["plan", "section", "elevation"].includes(this.drawing?.view.kind ?? "");
        if (this.tab?.ref.kind === "sheet")
            this.selection = { kind: "sheet", id: this.tab.ref.id };
        else if (this.showsModel && this.carried) {
            this.selection = this.carried;
            this.dropVanishedSelection();
        }
        await this.loadProperties();
        await this.loadPose();
        await this.loadRelations();
        if (this.tab?.ref.kind === "3d" && !this.selection)
            this.status = "Drag to select with a box. To turn the model: middle button, Alt+drag, or drag the view cube.";
        if (this.selection?.kind === "model" && this.drawing) {
            const here = new Set([...(this.drawing.model ?? []), ...(this.drawing.projection?.items ?? []), ...(this.drawing.projection?.reference_datums ?? [])].map((o) => o.id));
            const away = this.selection.ids.filter((id) => !here.has(id)).length;
            if (away)
                this.status = away === this.selection.ids.length ? "What you selected is not shown in this view. Esc clears the selection." : `${away} of the ${this.selection.ids.length} selected elements are not shown in this view.`;
        }
        this.tool = "select";
        this.changed.emit();
    }
    /** The model elements last selected in a view of the model, and whether the open tab is such a view. */
    carried = null;
    showsModel = false;
    opening = 0;
    async closeTab(index) {
        this.tabs.splice(index, 1);
        const next = Math.min(this.active >= index ? this.active - (this.active === index ? 0 : 1) : this.active, this.tabs.length - 1);
        await this.activate(next);
    }
    setTool(tool) {
        if (this.pendingOpeningSketch && this.tool === "polyline" && tool !== "polyline")
            this.pendingOpeningSketch = null;
        this.tool = tool;
        this.changed.emit();
    }
    cancelPendingOpeningSketch() { this.pendingOpeningSketch = null; }
    setOrbitSelection(on) { this.orbitSelection = on; writeFlag("spadra.orbitSelection", on); this.changed.emit(); }
    setShowGrid(on) { this.showGrid = on; writeFlag("spadra.showGrid", on); this.changed.emit(); }
    setSnapGrid(on) { this.snapGrid = on; writeFlag("spadra.snapGrid", on); this.changed.emit(); }
    /** Fix the grid spacing (millimetres, 0.001 to 1,000,000) or give null to let it follow the zoom. */
    setGridSpacingMm(mm) {
        this.gridSpacingMm = mm !== null && Number.isFinite(mm) && mm >= 0.001 && mm <= 1e6 ? mm : null;
        writeNumber("spadra.gridSpacingMm", this.gridSpacingMm);
        this.changed.emit();
    }
    /** The fixed grid spacing in the open project's drawing unit, or null when automatic. */
    gridSpacing() { return this.gridSpacingMm === null ? null : this.gridSpacingMm / (UNIT_MM[this.unit] ?? 1); }
    async select(selection) {
        this.selection = selection?.kind === "model" && !selection.member ? { ...selection, ids: this.expandGroups(selection.ids) } : selection; // a group is selected as one
        await this.loadProperties();
        await this.loadPose();
        await this.loadRelations();
        this.changed.emit();
    }
    /** Delete elements in one undoable step: all of them or, when one is refused, none. */
    async deleteElements(ids) {
        if (ids.length === 1)
            await this.run("model.delete", { id: ids[0] });
        else if (ids.length)
            await this.run("model.delete_many", { ids });
    }
    /** Each element together with the others in its outermost group (a group is selected, moved, turned and copied as one). Elements in no group are as given. */
    expandGroups(ids) {
        const objects = this.scene?.objects;
        if (!objects || !objects.some((o) => o.group))
            return ids;
        const group = new Map(objects.map((o) => [o.id, o.group]));
        const wanted = new Set(ids.map((i) => group.get(i)).filter((g) => !!g));
        if (!wanted.size)
            return ids;
        const out = [...ids];
        for (const o of objects)
            if (o.group && wanted.has(o.group) && !out.includes(o.id))
                out.push(o.id);
        return out;
    }
    /** The relationships of the selection (what it follows, what follows it, its group), for tinting. Skipped when no element in the model is related to another. */
    async loadRelations() {
        const sel = this.selection;
        const related = this.scene ? this.scene.objects.some((o) => o.parent || o.group) : true; // no scene loaded yet (a plan opened first): ask the server
        if (!related || sel?.kind !== "model" || !sel.ids.length) {
            this.relationRoles = null;
            this.relationEdges = [];
            return;
        }
        try {
            const out = await this.api.post("/relationships", { ids: sel.ids });
            const roles = Object.fromEntries(Object.entries(out.roles).filter(([, role]) => role !== "selected"));
            this.relationRoles = Object.keys(roles).length ? roles : null;
            this.relationEdges = out.edges;
        }
        catch {
            this.relationRoles = null;
            this.relationEdges = [];
        }
    }
    // --------------------------------------------------------------------------------------------------------------- edits
    /** Changes are sent one at a time, in the order the person made them, each with the revision the one before it left. Two quick clicks would otherwise carry the same revision and the second be
     *  refused as out of date; a change made elsewhere still is. */
    inTurn(send) {
        const project = this.project?.id;
        const turn = this.sending.then(async () => {
            if (this.project?.id !== project)
                return null; // another project was opened while this waited: it was not meant for that one
            const out = await send();
            if (out?.project && this.project?.id === project)
                this.project = out.project;
            return out;
        });
        this.sending = turn.catch(() => undefined);
        return turn;
    }
    sending = Promise.resolve();
    /** A geometry command through the supervised pipeline (``/exec/run``) with a repair that an earlier dry run proposed and a person agreed to. It is one undo step, and
     *  nothing changes unless the repaired command passes every stage again. */
    async runConfirmed(command, params, repair) {
        if (!this.project)
            return null;
        const out = await this.inTurn(() => this.guard(() => this.api.post("/exec/run", { command, params, expected_revision: this.project?.revision, confirm_repair: repair }), "That change", { op: command, params }));
        if (!out)
            return null;
        if (out.committed)
            await this.refresh();
        return out;
    }
    /** Apply one command. The revision the user was looking at is sent so a stale view is refused rather than silently overwritten. */
    async run(op, params) {
        if (!this.project)
            return null;
        const out = await this.inTurn(() => this.guard(() => this.api.post("/command", { op, params, expected_revision: this.project?.revision }), "That change", { op, params }));
        if (!out)
            return null;
        if ((op === "model.delete" || op === "model.delete_many") && this.selection?.kind === "model") { // a deleted element is no longer there to describe
            const gone = new Set(op === "model.delete" ? [params["id"]] : params["ids"]);
            const left = this.selection.ids.filter((i) => !gone.has(i));
            this.selection = left.length ? { ...this.selection, ids: left } : null;
        }
        await this.refresh();
        if (op === "draw.polyline" && params["closed"] === true && this.pendingOpeningSketch?.drawing === params["drawing"] && typeof out.result["id"] === "string") {
            const pending = this.pendingOpeningSketch;
            this.pendingOpeningSketch = null;
            if (!pending)
                return out;
            const linked = await this.run("model.add_opening_profile", {
                opening: pending.opening, profile_drawing: pending.drawing, profile_entity: out.result["id"], replace: pending.replace,
            });
            if (linked)
                toast("Opening profile attached to the selected door or window.", { kind: "ok" });
        }
        return out;
    }
    // ------------------------------------------------------------------------------------------------------ 3D visualization
    /** The 3D view whose settings apply now: the open 3D tab, otherwise the project's first 3D view. */
    activeVisualId() {
        const tab = this.tab;
        if (tab?.ref.kind === "3d")
            return tab.ref.id;
        return flatten(this.tree).find((n) => n.view_kind === "3d")?.id ?? null;
    }
    visualPreview = null;
    /** How the active 3D view is drawn: its stored settings (the defaults for a project that stores none), or the preview of a slider being dragged. */
    activeVisual() {
        const id = this.activeVisualId();
        if (id && this.visualPreview?.id === id)
            return this.visualPreview.visual;
        const node = id ? flatten(this.tree).find((n) => n.id === id && n.view_kind === "3d") : undefined;
        return normaliseVisual(node?.visual);
    }
    /** Show ``patch`` without saving it (a slider is being dragged). ``setVisual`` or ``endVisualPreview`` finishes it. */
    previewVisual(patch) {
        const id = this.activeVisualId();
        if (!id)
            return;
        try {
            this.visualPreview = { id, visual: updatedVisual(this.activeVisual(), patch) };
        }
        catch {
            return;
        }
        this.visualChanged.emit();
    }
    endVisualPreview() { if (this.visualPreview) {
        this.visualPreview = null;
        this.visualChanged.emit();
    } }
    /** Save a change to the active 3D view's visualization. One undoable step; the camera, the selection and the model are not touched and the scene is not
     *  read again: only the project tree (which carries the settings) is refreshed. Resolves to whether the server accepted it. */
    async setVisual(patch) {
        const id = this.activeVisualId();
        if (!this.project || !id)
            return false;
        const out = await this.inTurn(() => this.guard(() => this.api.post("/command", { op: "view.set_visual", params: { id, patch }, expected_revision: this.project?.revision }), "That change", { op: "view.set_visual", params: { id, patch } }));
        this.visualPreview = null;
        if (!out) {
            this.visualChanged.emit();
            return false;
        }
        const data = await this.guard(() => this.api.get("/project/tree"));
        if (data) {
            this.project = data.project;
            this.tree = data.tree.sections;
            this.levels = data.levels;
        }
        await this.loadRegulation();
        this.visualChanged.emit();
        return true;
    }
    async undo() { await this.step("/undo"); }
    async redo() { await this.step("/redo"); }
    async step(path) {
        const out = await this.inTurn(() => this.guard(() => this.api.post(path)));
        if (!out)
            return;
        this.status = `${path === "/undo" ? "Undid" : "Redid"}: ${out.label}`;
        await this.refresh();
    }
    /** What conversions this installation can do. Asked when a menu needs it; a failure just means "unknown", and the menu then says so. */
    async loadInterop() {
        try {
            return await this.api.get("/interop");
        }
        catch {
            return null;
        }
    }
    /** The file as base64 for the server, whose adapter does the parsing. Null (and a message) when the browser cannot read it. */
    async readFile(file) {
        const data = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result).split(",", 2)[1] ?? "");
            reader.onerror = () => reject(reader.error ?? new Error("The file could not be read"));
            reader.readAsDataURL(file);
        }).catch(() => null);
        if (!data)
            toast("That file could not be read. Check that it still exists and can be opened, then choose it again.", { kind: "error" });
        return data;
    }
    /** Look into a file without importing it: its real type, whether it parses, its unit and contents, and anything suspicious. Changes nothing. */
    async inspect(target, format, data, name, unit) {
        return this.guard(() => this.api.post("/import/inspect", { target, format, data, name, ...(unit ? { unit } : {}) }), "Checking the file");
    }
    // ---------------------------------------------------------------------------------------------------------- background jobs
    /** Read the operations the server holds (so a reloaded page still shows them). With ``follow``, those still running are followed to their end. */
    async loadJobs(follow = false) {
        let out;
        try {
            out = await this.api.get("/jobs");
        }
        catch {
            return;
        } // a quiet refresh: a failure here is not the person's problem
        this.jobs = out.jobs;
        this.jobsChanged.emit();
        if (follow)
            for (const job of out.jobs)
                if (job.status === "queued" || job.status === "running")
                    void this.waitFor(job, { refresh: true });
    }
    /** Start a background operation. The answer is immediate; ``waitFor`` follows it to the end. */
    async startJob(kind, params) {
        const job = await this.guard(() => this.api.post("/jobs", { kind, params }), "Starting that");
        if (job) {
            this.jobs = [job, ...this.jobs.filter((j) => j.id !== job.id)];
            this.jobsChanged.emit();
        }
        return job;
    }
    /** Follow a job until it ends. A failure is shown once, as a toast with its category and what to do; the project is re-read when the job may have changed it. */
    async waitFor(job, options = {}) {
        let now = job;
        while (now.status === "queued" || now.status === "running") {
            await new Promise((resolve) => setTimeout(resolve, 250));
            try {
                now = await this.api.get(`/jobs/${job.id}`);
            }
            catch (error) {
                if (error instanceof ApiError && error.status === 404)
                    return { ...now, status: "cancelled", message: "It was dismissed" };
                toast(oneLine(error instanceof ApiError ? present(error, this.boot?.errors) : presentUnexpected(error, "Following that")), { kind: "error" });
                return now;
            }
            this.jobs = this.jobs.map((j) => (j.id === now.id ? now : j));
            this.jobsChanged.emit();
        }
        if (now.status === "failed" && now.error)
            toast(oneLine(now.error), { kind: "error", action: { label: "Details", run: () => this.openDialog?.("jobs") } });
        if (now.status === "cancelled")
            this.setStatus(`${now.label}: cancelled; nothing was changed`);
        if (options.refresh && now.status === "done")
            await this.refresh();
        return now;
    }
    /** Start a job and wait for it. */
    async runJob(kind, params, options = {}) {
        const job = await this.startJob(kind, params);
        return job ? this.waitFor(job, options) : null;
    }
    async cancelJob(id) {
        const job = await this.guard(() => this.api.post(`/jobs/${id}/cancel`), "Cancelling");
        if (job) {
            this.jobs = this.jobs.map((j) => (j.id === id ? job : j));
            this.jobsChanged.emit();
        }
    }
    async dismissJob(id) {
        if (await this.guard(() => this.api.post(`/jobs/${id}/dismiss`), "Dismissing")) {
            this.jobs = this.jobs.filter((j) => j.id !== id);
            this.jobsChanged.emit();
        }
    }
    get activeJobs() { return this.jobs.filter((j) => j.status === "queued" || j.status === "running"); }
    /** Import a file (already inspected) as a background operation. Returns the finished job; its result holds the count and the conversion report. */
    async importFile(kind, params) {
        let extra = {};
        if (kind === "drawing") {
            const tab = this.tab;
            if (!tab || tab.ref.kind !== "drawing") {
                toast("Open a drawing to import into.", { kind: "info" });
                return null;
            }
            extra = { drawing: tab.ref.id };
        }
        return this.runJob(kind === "model" ? "import.model" : "import.drawing", { ...params, ...extra }, { refresh: true });
    }
    /** Export as a background operation, then hand the file over. The report says what the format could not carry. */
    async exportAs(kind, format, options = {}) {
        const params = { format, ...(options.ids?.length ? { ids: options.ids } : {}), ...(kind === "drawing" ? { view: options.view } : {}) };
        const job = await this.runJob(kind === "model" ? "export.model" : "export.drawing", params);
        if (!job || job.status !== "done")
            return null;
        const file = await this.guard(() => this.api.download(`/jobs/${job.id}/file`), "Collecting the exported file");
        void this.dismissJob(job.id);
        return file ? { ...file, job } : null;
    }
    /** The schedule as CSV (small and immediate, so not a background job). */
    async exportCsv() {
        const tab = this.tab;
        if (!tab || tab.ref.kind !== "schedule") {
            toast("Open a schedule to export it as CSV.", { kind: "info" });
            return null;
        }
        return this.guard(() => this.api.download(`/export/schedule/${tab.ref.id}`), "Exporting");
    }
    /** The open sheet as a .sldc file (the sheet as read, plus everything it draws, so that opening the file gives the sheet back). */
    async exportSheet(previewPng, previewSvg) {
        const tab = this.tab;
        if (!tab || tab.ref.kind !== "sheet") {
            toast("Open a sheet to export it as .sldc.", { kind: "info" });
            return null;
        }
        if (!previewPng || !previewSvg) {
            toast("The printable vector sheet and its image preview are required for SLDC export.", { kind: "error" });
            return null;
        }
        return this.guard(async () => {
            const result = await this.api.post(`/export/sheet/${tab.ref.id}`, { preview_png: previewPng, preview_svg: previewSvg, revision: this.project?.revision });
            const bytes = Uint8Array.from(atob(result.data), (ch) => ch.charCodeAt(0));
            return { blob: new Blob([bytes], { type: "application/x-slai-sldc+zip" }), filename: result.filename };
        }, "Exporting the sheet");
    }
    /** Lay out the sheet's viewports so that none overlaps another or the title block; what is locked or placed by hand stays where it is unless ``all``. */
    async arrangeSheet(id, all = false, rescale = false) {
        const done = await this.run("sheet.arrange", { id, mode: all ? "all" : "auto", rescale });
        if (done)
            toast("The viewports are arranged. Undo puts them back.", { kind: "ok" });
        return !!done;
    }
    // ------------------------------------------------------------------------------------------------------------------- links
    /** Follow a link from Properties or the Project Browser: open a view or sheet, select an element or a drawing entity, or open a dialog. */
    async follow(target) {
        if (target.dialog) {
            this.openDialog?.(target.dialog);
            return;
        }
        if (target.open) {
            const node = flatten(this.tree).find((n) => n.open?.id === target.open?.id);
            await this.openTab(target.open, node?.label ?? "View");
        }
        const pick = target.select;
        if (pick?.model) {
            if (this.tab?.ref.kind !== "3d" && !target.open) {
                const model = flatten(this.tree).find((n) => n.open?.kind === "3d");
                if (model?.open)
                    await this.openTab(model.open, model.label);
            }
            await this.select(pick.part ? { kind: "model", ids: [pick.model], part: pick.part } : { kind: "model", ids: [pick.model] });
        }
        else if (pick?.drawing && pick.entity)
            await this.select({ kind: "drawing", view: pick.drawing, ids: [pick.entity] });
    }
    /** The Project Browser row that stands for the current selection, so the browser can reveal it. */
    selectedNodeId() {
        const sel = this.selection;
        if (sel?.kind === "level")
            return sel.id;
        if (sel?.kind !== "model" || !sel.ids[0])
            return null;
        return flatten(this.tree).find((n) => n.select?.model === sel.ids[0])?.id ?? null;
    }
}
export function flatten(nodes) {
    const out = [];
    for (const n of nodes) {
        out.push(n);
        if (n.children)
            out.push(...flatten(n.children));
    }
    return out;
}
/** The views, schedules, sheets and the 3D model that can be opened, each once. The Project Browser lists a view under Views, Levels and Drawings; a menu offers it once (first listing wins). */
export function openable(tree) {
    const seen = new Set();
    return flatten(tree).filter((n) => {
        const ref = n.open;
        if (!ref || ref.timeline || n.id.startsWith("model-") || n.id.startsWith("drawing-") || seen.has(ref.id))
            return false;
        seen.add(ref.id);
        return true;
    });
}
export const store = new Store();
