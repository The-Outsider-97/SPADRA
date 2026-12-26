/** The 2D drawing editor: a canvas that shows an SDRW document and turns pointer input into commands.
 *  The canvas draws what the server returned; every change is a command the server validates and records for undo. */
import { h } from "../../../tools/web/src/dom.js";
import { promptDialog, toast } from "../../../tools/web/src/ui.js";
import { addLayerDialog, hatchDialog, mirrorKeepDialog, numberPrompt } from "./dialogs.js";
import { clamp } from "../../../tools/web/src/util.js";
import { edgeSnap, alongFrom, angleBetween, closedLoop, distToSegment, dist, entityDistance, entityBounds, fitBox, formatDimension, gripAt, grips, gridLines, gridSpec, hatchLoops, entityOutline, mid, normaliseRect, orthoConstrain, pointInPolygon, polygonDistance, polygonsBounds, rotateAbout, roundAngle, segments, snapPoint, UNIT_MM, textBox, wallBand, wallCentreShift, } from "./geom2d.js";
import { cssColor, withAlpha } from "./palette.js";
import { DimensionEditor, candidateHint, cycle, markerKind } from "./dimension_ui.js";
import { boxSelect, boxStatus, combine, isCrossing, ringSegments } from "./box_select.js";
import { guideSegments, shiftedDimension, textAnchor } from "./geom2d.js";
import { dimensionedReference } from "./reference_ui.js";
import { mirrorElements } from "./transfer_ui.js";
import { MeasureTool } from "./measure_ui.js";
import { regulationDialog } from "./regulation_ui.js";
import { ALERT_STYLE, alertColor, alertFillAlpha } from "./regulation_alerts.js";
import { cornerDialog, curtainWallDialog } from "./curtainwall.js";
import { downpipeComponentsDialog } from "./gutters.js";
import { cutStyle, cutWeight, hatchFill, patternPath, levelLabel, markArrows, markLabel, itemContains, projectionAt, snapPolygons, visibleLevels } from "./projection.js";
const MM_PER = { mm: 1, cm: 10, m: 1000 };
const SNAP_PX = 10;
const PICK_PX = 6;
/** Elements whose face fills a part of the plan: dragging from the middle of one draws a selection box unless it is selected. */
const SURFACES = new Set(["floor", "roof", "room", "foundation"]);
const DRAG_PX = 4;
/** Tools that act on whatever curve is clicked, and the kinds each one accepts. */
const TOOL_KINDS = {
    offset: ["line", "polyline", "circle"], trim: ["line", "polyline"], extend: ["line", "polyline"], fillet: ["line"],
};
/** How strongly another level's geometry is tinted and outlined in a plan (opacity of the muted colour). */
const HALFTONE_FILL = 0.2, HALFTONE_LINE = 0.55;
const PAINT_ORDER = ["foundation", "floor", "roof", "room", "extrusion", "sweep", "generic", "stair", "wall", "curtainwall", "structural", "window", "door", "opening_profile", "column", "gutter", "downpipe", "drain", "flashing", "void", "grid", "reference_line", "reference_arc", "reference_polyline"];
const CURVE_TOOLS = new Set(["offset", "trim", "extend", "fillet", "hatch"]);
const TURN_OFFSET_PX = 30;
const PIVOTS = ["top-left", "top", "top-right", "left", "center", "right", "bottom-left", "bottom", "bottom-right"];
const PIVOT_NAMES = { "top-left": "Top left", top: "Top", "top-right": "Top right", left: "Left", center: "Centre", right: "Right", "bottom-left": "Bottom left", bottom: "Bottom", "bottom-right": "Bottom right" };
/** What a related element is tinted in the plan when something it is linked to or grouped with is selected (the same colours as the 3D view). */
const ROLE_RGB = {
    parent: [224, 140, 12, 0.34], ancestor: [224, 140, 12, 0.18], child: [31, 158, 140, 0.34], descendant: [31, 158, 140, 0.18], group: [148, 94, 209, 0.22],
};
export class DrawingView {
    store;
    el;
    measureTool;
    canvas;
    ctx;
    hint;
    data = null;
    viewId = "";
    scale = 0.05; // pixels per drawing unit
    centre = [0, 0];
    cursor = null; // world position of the pointer, after snapping
    snap = null;
    pts = []; // points placed so far by the active tool
    hover = null;
    boxCancelled = false;
    pickCycle = null;
    box = null;
    drag = null;
    pan = null;
    spaceDown = false;
    frame = 0;
    width = 1;
    height = 1;
    colors = null;
    pendingFit = false;
    target = null; // the first thing picked by offset or fillet
    grip = null;
    lastOffset = null;
    lastRadius = 0;
    lastHatch = null;
    hoverMark = null;
    tagOf = null; // the element the Tag tool has picked; the next click says where its tag goes
    projectionSnap = { of: null, polygons: [] };
    edit = null;
    anchor = null; // while an end is dragged: the end that stays, so Shift can keep the wall straight from it
    markSel = null; // the section whose cut line is selected on this plan
    lengthBox = null; // the length of the selected wall, where it can be clicked and typed over
    wallHud;
    dimHud;
    dimEditor;
    dimProbe = null; // what a dimension point under the pointer could be tied to; Tab steps through it
    dimPlacing = false; // a dimension is being placed
    dimProbeSeq = 0;
    dimProbeTimer = null;
    dimPicks = []; // for each point placed: the candidate chosen (null = the nearest, -1 = independent)
    chainPlacing = false; // a chain's references are picked: the next click places its line
    layerControls = h("div", { class: "layer-controls", attrs: { "aria-label": "Add a layer to the selected element" } });
    junctionControls = h("div", { class: "junction-controls", attrs: { "aria-label": "Wall corner connection controls" } });
    openedJoin = null;
    contextAnchor = h("span", { class: "model-context-anchor", attrs: { "aria-hidden": "true" } });
    wallFields;
    formHuds = new Map(); // the option strips of the Extrude, Void and Sweep tools
    constructor(store) {
        this.store = store;
        this.canvas = h("canvas", { class: "view-canvas", attrs: { tabindex: "0", "aria-label": "Drawing canvas" } });
        const ctx = this.canvas.getContext("2d");
        if (!ctx)
            throw new Error("This browser cannot draw on a canvas.");
        this.ctx = ctx;
        this.canvas.spadraView = this; // read by the browser tests (see screenOf)
        this.hint = h("div", { class: "canvas-hint", attrs: { "aria-live": "polite" } });
        const option = (label, value, min, step, set) => {
            const input = h("input", { type: "number", value: String(value), min, step, attrs: { "aria-label": label } });
            input.addEventListener("input", () => { const n = Number(input.value); if (n > 0)
                set(n); });
            return [h("label", {}, label, input), input];
        };
        const [heightLabel, height] = option("Height (m)", this.store.wallOptions.height, "0.1", "0.1", (n) => { this.store.wallOptions.height = n; });
        const [thicknessLabel, thickness] = option("Thickness (mm)", this.store.wallOptions.thickness, "10", "10", (n) => { this.store.wallOptions.thickness = n; });
        const reference = h("select", { attrs: { "aria-label": "Wall reference line" } }, h("option", { value: "near", text: "Near face" }), h("option", { value: "centre", text: "Centre" }), h("option", { value: "far", text: "Far face" }));
        reference.value = this.store.wallOptions.reference;
        reference.addEventListener("change", () => { this.store.wallOptions.reference = reference.value; this.draw(); });
        const offset = h("input", { type: "number", value: String(this.store.wallOptions.offset), step: "10", attrs: { "aria-label": "Wall offset from the reference line (mm)" } });
        offset.addEventListener("input", () => { const n = Number(offset.value); if (offset.value !== "" && Number.isFinite(n)) {
            this.store.wallOptions.offset = n;
            this.draw();
        } });
        this.wallFields = { height, thickness, reference, offset };
        this.wallHud = h("div", { class: "wall-hud", hidden: true }, heightLabel, thicknessLabel, h("label", {}, "Reference line", reference), h("label", {}, "Offset (mm)", offset), h("span", { class: "muted", text: "Click each corner · Shift keeps it straight · Esc ends", attrs: { title: "The path you draw is the reference line (near face = right of the path). Shift keeps it straight. Double-click or Esc ends." } }));
        const dimOpts = this.store.dimensionOptions;
        const dimDirection = h("select", { attrs: { "aria-label": "Dimension direction" } }, h("option", { value: "aligned", text: "Aligned" }), h("option", { value: "horizontal", text: "Horizontal" }), h("option", { value: "vertical", text: "Vertical" }));
        dimDirection.value = dimOpts.orientation;
        dimDirection.addEventListener("change", () => { dimOpts.orientation = dimDirection.value; this.draw(); });
        const dimChain = h("input", { type: "checkbox", attrs: { "aria-label": "Chain of dimensions" } });
        dimChain.checked = dimOpts.chain;
        dimChain.addEventListener("change", () => { dimOpts.chain = dimChain.checked; this.pts = []; this.dimPicks = []; this.chainPlacing = false; this.updateHint(); this.draw(); });
        const dimOverall = h("input", { type: "checkbox", attrs: { "aria-label": "Overall dimension of a chain" } });
        dimOverall.checked = dimOpts.overall;
        dimOverall.addEventListener("change", () => { dimOpts.overall = dimOverall.checked; });
        this.dimHud = h("div", { class: "wall-hud", hidden: true }, h("label", {}, "Direction", dimDirection), h("label", {}, "Chain", dimChain), h("label", {}, "Overall", dimOverall), h("span", { class: "muted", text: "Click two points, then where the line goes · Tab changes what a point attaches to · Double-click a figure to change it", attrs: { title: "A point on a wall face, corner, centre line, column or grid follows it. Tab chooses between the things under the pointer, or an independent point. Chain: click each point, double-click or Enter, then click for the line." } }));
        this.buildFormHuds();
        this.el = h("div", { class: "canvas-wrap" }, this.canvas, this.layerControls, this.junctionControls, this.contextAnchor, this.wallHud, this.dimHud, ...[...this.formHuds.values()].map((x) => x.el), this.hint);
        this.dimEditor = new DimensionEditor(this.store, this.el);
        this.measureTool = new MeasureTool({ store: this.store, el: this.el, flat: true, redraw: () => this.draw(), hit: () => null,
            project: (p) => { const f = 1000 / (UNIT_MM[this.store.unit] ?? 1); return this.toScreen([p[0] * f, p[1] * f]); } });
        new ResizeObserver(() => this.resize()).observe(this.el);
        this.bind();
    }
    /** Reusable tool-option strips kept in the store and shared by 2D and 3D roof drawing. */
    buildFormHuds() {
        const o = this.store.formOptions;
        const num = (label, get, set, step, positive) => {
            const input = h("input", { type: "number", value: String(get()), step, attrs: { "aria-label": label } });
            input.addEventListener("input", () => { const n = Number(input.value); if (input.value !== "" && Number.isFinite(n) && (!positive || n > 0))
                set(n); });
            return [h("label", {}, label, input), () => { input.value = String(get()); }];
        };
        const hud = (tool, note, fields, extra = []) => {
            this.formHuds.set(tool, { el: h("div", { class: "wall-hud", hidden: true }, ...fields.map((f) => f[0]), ...extra, h("span", { class: "muted", text: note })), sync: () => fields.forEach((f) => f[1]()) });
        };
        const roof = this.store.roofOptions;
        const roofType = h("select", { attrs: { "aria-label": "Roof type" } }, ...["flat", "shed", "gable", "hip"].map((value) => h("option", { value, text: value.charAt(0).toUpperCase() + value.slice(1) })));
        roofType.addEventListener("change", () => { roof.kind = roofType.value; });
        hud("roof", "Draw the roof outline on this plan. Enter or double-click finishes; Esc cancels. Pitched roofs require four perpendicular corners.", [[h("label", {}, "Roof", roofType), () => { roofType.value = roof.kind; }],
            num("Roof pitch (°)", () => roof.pitch, (n) => { roof.pitch = n; }, "1", true),
            num("Roof thickness (mm)", () => roof.thickness, (n) => { roof.thickness = n; }, "10", true)]);
        const polygon = this.pickedPolygon.bind(this);
        const extrudeBtn = h("button", { type: "button", class: "tool-inline", text: "Use selected polygon", attrs: { title: "Stand the closed polygon selected in this drawing up to the depth" }, on: { click: () => { void this.extrudeSelected(); } } });
        hud("extrude", "Click each corner of the outline, or select a closed polygon and use it. Enter or double-click finishes, Esc cancels.", [num("Depth (m)", () => o.depth, (n) => { o.depth = n; }, "0.1", true), num("Base (m)", () => o.base, (n) => { o.base = n; }, "0.1", false)], [extrudeBtn]);
        hud("void", "Draw the cutting outline. All intersected eligible solids are cut unless excluded in Properties.", [num("Depth (m)", () => o.voidDepth, (n) => { o.voidDepth = n; }, "0.1", true), num("Base (m)", () => o.voidBase, (n) => { o.voidBase = n; }, "0.1", false)]);
        const shape = h("select", { attrs: { "aria-label": "Profile" } }, h("option", { value: "rectangle", text: "Rectangle" }), h("option", { value: "round", text: "Round" }), h("option", { value: "user", text: "User defined" }));
        const shapeLabel = h("label", {}, "Profile", shape);
        const sweepMode = h("select", { attrs: { "aria-label": "Sweep mode" } }, h("option", { value: "solid", text: "Solid" }), h("option", { value: "void", text: "Void (cut intersecting solids)" }));
        sweepMode.addEventListener("change", () => { o.sweepVoid = sweepMode.value === "void"; });
        const [widthLabel, syncWidth] = num("Width (mm)", () => o.sweepWidth, (n) => { o.sweepWidth = n; }, "10", true);
        const [heightLabel, syncHeight] = num("Height (mm)", () => o.sweepHeight, (n) => { o.sweepHeight = n; }, "10", true);
        // User defined: the polygon picked in the drawing replaces width and height with where it sits on the path.
        const pick = h("button", { type: "button", class: "tool-inline", text: "Use selected polygon", attrs: { title: "Take the closed polygon selected in this drawing as the profile" }, on: { click: () => { const p = polygon(); if (p) {
                    o.sweepPolygon = p;
                    refresh();
                }
                else
                    toast("Select a closed polygon in this drawing first (a closed polyline, a circle or a hatch).", { kind: "info" }); } } });
        const picked = h("span", { class: "muted" });
        const grid = h("div", { class: "pivot-grid", attrs: { role: "radiogroup", "aria-label": "Pivot alignment" } });
        const cells = PIVOTS.map((k) => { const b = h("button", { type: "button", attrs: { role: "radio", title: PIVOT_NAMES[k], "aria-label": PIVOT_NAMES[k] }, on: { click: () => { o.sweepPivot = k; refresh(); } } }); grid.append(b); return [k, b]; });
        const pivotLabel = h("label", {}, "Pivot alignment", grid);
        const [angleLabel, syncAngle] = num("Angle (°)", () => o.sweepAngle, (n) => { o.sweepAngle = n; }, "1", false);
        const offs = ["X", "Y", "Z"].map((a, i) => num(`Offset ${a} (mm)`, () => o.sweepOffset[i], (n) => { o.sweepOffset[i] = n; }, "10", false));
        const mirror = h("input", { type: "checkbox", attrs: { "aria-label": "Mirror" } });
        mirror.addEventListener("change", () => { o.sweepMirror = mirror.checked; });
        const mirrorLabel = h("label", {}, "Mirror", mirror);
        const [radiusLabel, syncRadius] = num("Corner radius (mm)", () => o.sweepRadius, (n) => { o.sweepRadius = Math.max(0, n); }, "1", false);
        const userOnly = [pick, picked, pivotLabel, angleLabel, ...offs.map((x) => x[0]), mirrorLabel, radiusLabel];
        const refresh = () => {
            const user = o.sweepShape === "user";
            shape.value = o.sweepShape;
            sweepMode.value = o.sweepVoid ? "void" : "solid";
            widthLabel.hidden = heightLabel.hidden = user;
            for (const el of userOnly)
                el.hidden = !user;
            picked.textContent = o.sweepPolygon ? `${o.sweepPolygon.length} points` : "no polygon yet";
            for (const [k, b] of cells)
                b.setAttribute("aria-checked", String(o.sweepPivot === k));
            mirror.checked = o.sweepMirror;
            syncWidth();
            syncHeight();
            syncAngle();
            syncRadius();
            offs.forEach((x) => x[1]());
        };
        shape.addEventListener("change", () => { o.sweepShape = shape.value === "round" ? "round" : shape.value === "user" ? "user" : "rectangle"; refresh(); });
        hud("sweep", "Click along the path. Enter or double-click finishes, C closes it, Esc cancels. The path stays at one height.", [[h("label", {}, "Mode", sweepMode), () => { sweepMode.value = o.sweepVoid ? "void" : "solid"; }], [shapeLabel, () => refresh()], [widthLabel, () => { }], [heightLabel, () => { }], [pivotLabel, () => { }], [angleLabel, () => { }], ...offs.map((x) => [x[0], () => { }]),
            [mirrorLabel, () => { }], [radiusLabel, () => { }], num("Base (m)", () => o.sweepBase, (n) => { o.sweepBase = n; }, "0.1", false)], [pick, picked]);
        refresh();
    }
    /** The closed polygon of the one drawing entity selected on this plan, in the drawing's unit, or null. */
    pickedPolygon() {
        const ids = this.selectedIds();
        const e = ids.length === 1 ? this.entities().find((en) => en.id === ids[0]) : undefined;
        const loop = e ? closedLoop(e) : null;
        return loop ? loop.map((q) => [q[0], q[1]]) : null;
    }
    /** Extrude: stand the selected closed polygon up to the depth. */
    async extrudeSelected() {
        const loop = this.pickedPolygon(), level = this.data?.view.level_id, o = this.store.formOptions;
        if (!loop) {
            toast("Select a closed polygon in this drawing first (a closed polyline, a circle or a hatch).", { kind: "info" });
            return;
        }
        if (!level) {
            toast("Extrusions are made on a floor plan.", { kind: "info" });
            return;
        }
        const out = await this.store.run("model.add_extrusion", { points: loop, level, void: false, depth: o.depth, base: o.base });
        const id = out?.result?.id;
        if (id)
            await this.store.select({ kind: "model", ids: [id] });
    }
    // ------------------------------------------------------------------------------------------------------------- public
    setData(data) {
        const first = !!data && data.view.id !== this.viewId;
        this.data = data;
        if (data && first) {
            this.viewId = data.view.id;
            this.pts = [];
            this.fit();
        }
        else if (data && !this.inView(data.bounds))
            this.fit(); // the content (say, walls just placed in 3D) is off screen: bring it back
        this.updateHint();
        this.draw();
    }
    /** Reset the pending tool state (the tool changed or the tab did). */
    reset() { this.pts = []; this.box = null; this.drag = null; this.grip = null; this.edit = null; this.anchor = null; this.target = null; this.tagOf = null; this.updateHint(); this.draw(); }
    fit() {
        if (!this.measure()) {
            this.pendingFit = true;
            return;
        } // hidden right now: fit as soon as it has a size
        const b = this.data?.bounds;
        if (b) {
            const f = fitBox(b[0], b[1], this.width, this.height, 64);
            this.scale = clamp(f.scale, 1e-6, 1e6);
            this.centre = f.centre;
        }
        else {
            const unit = MM_PER[this.store.unit];
            this.scale = Math.max(1e-9, (Math.min(this.width, this.height) - 96) / (20_000 / unit)); // a 20 m square, in the project's unit
            this.centre = [10_000 / unit, 7_500 / unit];
        }
        this.draw();
    }
    /** True when nothing is known to be drawn, or at least part of it is inside the viewport. */
    inView(bounds) {
        if (!bounds || !this.measure())
            return true;
        const lo = this.toWorld(0, this.height), hi = this.toWorld(this.width, 0);
        return bounds[1][0] >= lo[0] && bounds[0][0] <= hi[0] && bounds[1][1] >= lo[1] && bounds[0][1] <= hi[1];
    }
    zoom(factor) { this.scale = clamp(this.scale * factor, 1e-6, 1e6); this.draw(); }
    /** Move the view by a number of screen pixels (right and down are positive), as the arrow keys do. */
    panBy(dx, dy) { this.centre = [this.centre[0] + dx / this.scale, this.centre[1] - dy / this.scale]; this.draw(); }
    // -------------------------------------------------------------------------------------------------------------- space
    toWorld(px, py) {
        return [this.centre[0] + (px - this.width / 2) / this.scale, this.centre[1] - (py - this.height / 2) / this.scale];
    }
    toScreen(p) { return [this.width / 2 + (p[0] - this.centre[0]) * this.scale, this.height / 2 - (p[1] - this.centre[1]) * this.scale]; }
    local(e) {
        const r = this.canvas.getBoundingClientRect();
        return [e.clientX - r.left, e.clientY - r.top];
    }
    /** What the grid shows and snaps to at this zoom (see ``gridSpec``): the fixed spacing from the status bar, or automatic. */
    grid() { return gridSpec(this.scale, this.store.gridSpacing()); }
    /** Called when what the grid shows or snaps to changes (a zoom, a new spacing), so the status bar can say so. */
    onGrid = null;
    gridKey = "";
    entities() { return this.data?.entities ?? []; }
    /** What can be snapped to in a section or elevation: the corners of the cut and the ends of every drawn line. */
    projectionPolygons() {
        const pr = this.data?.projection ?? null;
        if (this.projectionSnap.of !== pr)
            this.projectionSnap = { of: pr, polygons: pr ? snapPolygons(pr) : [] };
        return this.projectionSnap.polygons;
    }
    /** The centre line of every wall as a two-point "polygon": snapping then finds the true ends and middles of walls, not just their outline corners. */
    axisPolygons() {
        const seen = new Set(), out = [];
        const own = this.edit?.kind === "end" ? this.edit.id : null;
        for (const w of this.data?.model ?? [])
            if (w.axis && !seen.has(w.id) && w.id !== own) {
                seen.add(w.id);
                out.push([w.axis.a, w.axis.b]);
                if (w.reference && (w.reference.kind !== "centre" || w.reference.offset))
                    out.push([w.reference.a, w.reference.b]);
            }
        return out;
    }
    /** Lower levels' outlines as snap references, only when the plan's "Lower levels" option is on (off by default). They are read-only: a snap to them
     *  places a point, it never selects or moves them. */
    contextPolygons() {
        if (!this.data?.view_range?.snap_context)
            return [];
        return (this.data.context ?? []).flatMap((c) => c.rings);
    }
    visible(e) { return this.data?.layers.find((l) => l.name === e.layer)?.visible !== false; }
    pointFor(e) {
        const [x, y] = this.local(e);
        const raw = this.toWorld(x, y);
        const snap = snapPoint(raw, this.entities().filter((en) => this.visible(en)), SNAP_PX / this.scale, this.store.snapGrid ? this.grid().snap : null, [...(this.data?.model ?? []).flatMap(w => w.category === "reference_polyline" || w.category === "reference_arc"
                ? w.polygon.slice(1).map((q, i) => [w.polygon[i], q]) : [w.polygon]), ...this.axisPolygons(), ...this.projectionPolygons(), ...this.contextPolygons()]);
        if ((snap.kind === "grid" || snap.kind === "none") && this.pickingDimensionReference()) {
            const on = edgeSnap(raw, ...this.dimensionReferences(), SNAP_PX / this.scale, this.store.snapGrid ? this.grid().snap : null);
            if (on)
                return { world: on.point, snap: on };
        }
        let point = snap.point;
        const last = this.pts[this.pts.length - 1] ?? this.anchor;
        if (e.shiftKey && last && (this.store.tool !== "select" || this.anchor) && this.store.tool !== "circle") {
            point = orthoConstrain(last, raw);
            return { world: point, snap: { point, kind: "none" } };
        }
        return { world: point, snap };
    }
    /** True while the pointer is choosing what a dimension measures from: a point of a new one, or a witness grip being dragged (not where the line goes). */
    pickingDimensionReference() {
        if (this.data?.view.kind !== "plan")
            return false;
        if (this.grip)
            return this.grip.list[this.grip.index]?.reference === true;
        return this.store.tool === "dimension" && !this.chainPlacing && this.pts.length < (this.store.dimensionOptions.chain ? 64 : 2);
    }
    /** What a dimension can follow in this plan: the lines of walls (faces and centre line), grids and reference lines, and the centres of columns. */
    dimensionReferences() {
        const lines = [], centres = [];
        for (const w of this.data?.model ?? []) {
            if (w.category === "wall")
                w.polygon.forEach((p, i) => { const q = w.polygon[(i + 1) % w.polygon.length]; if (q)
                    lines.push([p, q]); });
            if (w.axis && (w.category === "wall" || w.category === "grid" || w.category === "reference_line"))
                lines.push([w.axis.a, w.axis.b]);
            if (w.category === "column" && w.polygon.length)
                centres.push([w.polygon.reduce((n, p) => n + p[0], 0) / w.polygon.length, w.polygon.reduce((n, p) => n + p[1], 0) / w.polygon.length]);
        }
        return [lines, centres];
    }
    // ---------------------------------------------------------------------------------------------------------- interaction
    bind() {
        const c = this.canvas;
        c.addEventListener("contextmenu", (e) => {
            e.preventDefault();
            if (this.pts.length) {
                void this.finish(this.store.tool === "curtainwallrun" && this.pts.length >= 2);
                return;
            }
            if (this.store.tool === "select")
                this.openModelContextMenu(e);
        });
        c.addEventListener("wheel", (e) => {
            e.preventDefault();
            const [x, y] = this.local(e);
            const before = this.toWorld(x, y);
            this.scale = clamp(this.scale * Math.exp(-e.deltaY * 0.0015), 1e-6, 1e6);
            const after = this.toWorld(x, y);
            this.centre = [this.centre[0] + before[0] - after[0], this.centre[1] + before[1] - after[1]];
            this.draw();
        }, { passive: false });
        c.addEventListener("pointerdown", (e) => this.down(e));
        c.addEventListener("pointermove", (e) => this.move(e));
        c.addEventListener("pointerup", (e) => { void this.up(e); });
        c.addEventListener("pointerleave", (e) => {
            // The corner button is a sibling overlay. Preserve the hover join
            // while the pointer crosses from the canvas onto its actionable icon.
            if (e.relatedTarget instanceof Node && this.junctionControls.contains(e.relatedTarget))
                return;
            this.cursor = null;
            this.snap = null;
            this.hover = null;
            this.draw();
        });
        this.el.addEventListener("pointerleave", () => { this.cursor = null; this.snap = null; this.hover = null; this.draw(); });
        c.addEventListener("dblclick", (e) => {
            if (this.store.tool === "dimension" && this.store.dimensionOptions.chain && this.pts.length >= 2 && !this.chainPlacing) {
                this.chainPlacing = true;
                this.updateHint();
                this.draw();
                return;
            }
            if (this.store.tool === "select" && this.openDimensionEditor(this.toWorld(...this.local(e)))) {
                e.preventDefault();
                return;
            }
            if (this.store.tool === "polyline" || this.store.tool === "reference_polyline" || this.store.tool === "floor" || this.store.tool === "roof" || this.store.tool === "room" || this.store.tool === "extrude" || this.store.tool === "void" || this.store.tool === "sweep") {
                void this.finish(true);
                return;
            }
            if (this.store.tool === "wall") {
                void this.finish(false);
                return;
            }
            if (this.store.tool === "curtainwallrun") {
                void this.finish(this.pts.length >= 2);
                return;
            }
            if (this.store.tool === "select" && !e.shiftKey && !this.data?.projection && this.data?.view.level_id) { // double-click an assembly to edit one of its parts
                const world = this.toWorld(...this.local(e));
                const hit = this.modelCandidates(world).find((c) => c.category === "curtainwall" || c.category === "downpipe");
                if (hit) {
                    e.preventDefault();
                    void this.editPart(hit, world);
                    return;
                }
            }
            if (this.store.tool === "select" && e.shiftKey && !this.data?.projection) {
                const wall = this.wallAt(this.toWorld(...this.local(e)));
                if (wall) {
                    e.preventDefault();
                    void this.store.select({ kind: "model", ids: this.connectedWalls(wall) });
                    return;
                }
            }
            const mark = this.store.tool === "select" ? this.markAt(this.toWorld(...this.local(e))) : null; // double-click a section line to open that section
            if (mark)
                void this.store.openTab({ kind: "drawing", id: mark.id }, mark.name);
        });
        c.addEventListener("keydown", (e) => { void this.key(e); });
        c.addEventListener("keyup", (e) => { if (e.key === " ")
            this.spaceDown = false; });
    }
    down(e) {
        this.canvas.focus();
        this.canvas.setPointerCapture(e.pointerId);
        const [x, y] = this.local(e);
        if (e.button === 1 || e.button === 2 || (e.button === 0 && this.spaceDown)) {
            this.pan = { x, y, centre: [...this.centre] };
            return;
        }
        if (e.button !== 0 || !this.data)
            return;
        const { world } = this.pointFor(e);
        if (this.store.tool !== "select")
            return; // drawing tools act on pointer-up, so a drag never leaves a stray point
        const raw = this.toWorld(x, y);
        const handle = this.handleAt(raw);
        if (handle) {
            this.edit = handle.edit();
            this.anchor = this.edit.kind === "end" ? (this.edit.end === "a" ? this.edit.axis.b : this.edit.axis.a) : null;
            return;
        }
        if (this.lengthBox && x >= this.lengthBox.x && x <= this.lengthBox.x + this.lengthBox.w && y >= this.lengthBox.y && y <= this.lengthBox.y + this.lengthBox.h) {
            void this.typeLength();
            return;
        }
        const handles = this.currentGrips();
        if (handles) {
            const index = gripAt(handles.list, raw, (PICK_PX + 3) / this.scale);
            if (index >= 0) {
                this.grip = { id: handles.id, list: handles.list, index, now: handles.list[index].at, moved: false };
                return;
            }
        }
        const mark = this.data.projection ? null : this.markAt(raw); // a section's cut line is picked before what lies under it
        if (mark && !e.shiftKey) {
            this.markSel = mark.id;
            if (this.store.selection)
                void this.store.select(null);
            this.edit = { kind: "mark", id: mark.id, part: "body", from: world, now: world, moved: false };
            this.draw();
            return;
        }
        const selected = this.allSelectedIds();
        // Once an obscured wall/foundation has been selected through cycling,
        // dragging that same shared footprint must move the selected element,
        // not revert to whichever surface is first in the hit stack.
        const picked = this.pick(raw);
        const mine = this.store.selection?.kind === "model" ? this.modelCandidates(raw).find((candidate) => selected.includes(candidate.id))?.id : undefined;
        const hit = mine ?? picked;
        // Dragging a selected element moves the whole selection; dragging one that is not selected moves just that one, as in Revit. Everywhere else a drag draws a selection box: on empty paper,
        // with Shift, in a section or elevation (a picture of the model, not a place to move it) and from inside a floor, roof, foundation or room that is not selected (they fill the plan).
        const surface = !mine && picked !== null && !selected.includes(picked) && this.insideSurface(picked, raw);
        if (hit && !surface && !e.shiftKey && !this.data.projection) {
            this.drag = { start: world, now: world, moved: false, ids: selected.includes(hit) ? selected : [hit] };
            return;
        }
        this.drag = null;
        this.boxCancelled = false;
        this.box = { from: raw, to: raw };
    }
    move(e) {
        const [x, y] = this.local(e);
        if (this.pan) {
            this.centre = [this.pan.centre[0] - (x - this.pan.x) / this.scale, this.pan.centre[1] + (y - this.pan.y) / this.scale];
            this.draw();
            return;
        }
        const { world, snap } = this.pointFor(e);
        this.cursor = world;
        this.snap = snap;
        if (this.store.tool === "dimension" && !this.chainPlacing && this.pts.length < (this.store.dimensionOptions.chain ? 64 : 2))
            this.probeDimension(world);
        if (this.store.tool === "measure")
            this.measureTool.flatHover(this.metres(world));
        if (this.store.tool !== "select")
            this.canvas.style.setProperty("cursor", "crosshair"); // a drawing tool shows where it will act
        if (this.edit) {
            const ed = this.edit;
            const raw = this.toWorld(x, y);
            const now = ed.kind === "turn" ? raw : world;
            this.edit = { ...ed, now, ...(ed.kind === "turn" ? { raw, fine: !e.shiftKey } : {}), moved: ed.moved || dist(this.toScreen(ed.from), this.toScreen(now)) > DRAG_PX };
        }
        else if (this.grip) {
            const grip = this.grip.list[this.grip.index];
            const from = grip.at, now = grip.constrain?.(world) ?? world;
            this.grip = { ...this.grip, now, moved: this.grip.moved || dist(this.toScreen(from), this.toScreen(now)) > DRAG_PX };
            const reference = this.draggedReference();
            if (reference)
                this.probeDimension(reference);
        }
        else if (this.drag) {
            const moved = dist(this.toScreen(this.drag.start), this.toScreen(world)) > DRAG_PX;
            this.drag = { ...this.drag, now: world, moved: this.drag.moved || moved };
        }
        else if (this.box) {
            this.box = { from: this.box.from, to: this.toWorld(x, y) };
        }
        else if (this.store.tool === "select") {
            const raw = this.toWorld(x, y);
            const mark = this.data?.projection ? null : this.markAt(raw);
            this.hoverMark = mark?.id ?? null;
            this.hover = mark ? null : this.pick(raw);
            const onHandle = this.handleAt(raw);
            this.canvas.style.setProperty("cursor", onHandle ? (onHandle.shape === "turn" ? "alias" : "move") : mark ? "pointer" : "");
        }
        else if (this.store.tool === "tag" && !this.tagOf) {
            const hit = this.pick(this.toWorld(x, y));
            this.hover = hit && this.isModel(hit) ? hit : null;
        }
        else if (CURVE_TOOLS.has(this.store.tool)) {
            const raw = this.toWorld(x, y);
            this.hover = this.store.tool === "hatch" ? this.shapeAt(raw) : this.pickEntity(raw, TOOL_KINDS[this.store.tool]);
        }
        this.draw();
    }
    async up(e) {
        const [x, y] = this.local(e);
        if (this.pan) {
            this.pan = null;
            return;
        }
        if (e.button !== 0 || !this.data)
            return;
        const view = this.data.view.id;
        const { world } = this.pointFor(e);
        const tool = this.store.tool;
        if (this.edit) {
            const ed = this.edit;
            this.edit = null;
            this.anchor = null;
            if (ed.moved)
                await this.commitEdit(ed);
            this.draw();
            return;
        }
        if (this.grip) {
            const { id, list, index, now, moved } = this.grip;
            this.grip = null;
            this.dimProbe = null;
            const grip = list[index];
            if (moved && (!grip.constrain || dist(now, grip.at) > 1e-9))
                await this.store.run("draw.set_geometry", { drawing: view, id, geometry: grip.geometry(now) });
            else
                this.draw();
            return;
        }
        if (tool === "select") {
            if (this.drag?.moved) {
                const { start, now, ids } = this.drag;
                this.drag = null;
                const dx = now[0] - start[0], dy = now[1] - start[1];
                const before = this.allSelectedIds();
                if (this.isModel(ids[0])) { // a wall moves in the model, in metres; the plan follows
                    const f = MM_PER[this.store.unit] / 1000;
                    const hangs = (id) => this.data?.model.find((w) => w.id === id)?.category === "gutter"; // a gutter hangs on its roof: it moves with the roof
                    const moving = ids.filter((id) => !hangs(id));
                    if (moving.length)
                        await this.store.run("model.move", { ids: moving, dx: dx * f, dy: dy * f }); // one command: an element that follows another, or shares its group, moves once and the drag is one undo step
                }
                else
                    await this.store.run("draw.move", { drawing: view, ids, dx, dy });
                if (ids.length !== before.length || ids.some((i) => !before.includes(i)))
                    await this.store.select(this.isModel(ids[0]) ? { kind: "model", ids } : { kind: "drawing", view, ids }); // what was dragged is what is selected
                return;
            }
            this.drag = null;
            if (this.box && dist(this.toScreen(this.box.from), [x, y]) > DRAG_PX) {
                const { from, to } = this.box;
                this.box = null;
                this.markSel = null;
                await this.selectBox(from, to, e.shiftKey, view);
                return;
            }
            if (this.boxCancelled) {
                this.boxCancelled = false;
                return;
            } // Esc while the button was down: letting go is not a click
            this.box = null;
            this.markSel = null;
            const hit = e.shiftKey ? this.pick(this.toWorld(x, y)) : this.pickForSelection(this.toWorld(x, y));
            if (hit && !e.shiftKey && !e.ctrlKey && !e.altKey && this.store.regulationHighlights.has(hit)) {
                await regulationDialog(this.store, hit);
                return;
            }
            const current = this.allSelectedIds();
            let ids = hit ? [hit] : [];
            // Shift adds to the selection, but only things of the same kind: drawing entities and model walls are edited by different commands.
            if (hit && e.shiftKey && current.length && this.isModel(current[0]) === this.isModel(hit))
                ids = current.includes(hit) ? current.filter((i) => i !== hit) : [...current, hit];
            await this.store.select(!ids.length ? null : this.isModel(ids[0]) ? { kind: "model", ids } : { kind: "drawing", view, ids });
            return;
        }
        await this.place(tool, world, view, this.toWorld(x, y));
    }
    /** Send a piece drawn from the points clicked so far, and go on from ``next`` at once: the person's following click may come before the server answers and belongs to what they see, not to
     *  the points already used. A refused piece gives its points back, unless something was clicked or cancelled meanwhile. */
    async drawPiece(op, params, next) {
        const used = this.pts;
        this.pts = next;
        this.updateHint();
        this.draw();
        const out = await this.store.run(op, params);
        if (!out && this.pts === next)
            this.pts = used;
        return out;
    }
    async place(tool, p, view, raw) {
        const last = this.pts[this.pts.length - 1];
        if (last && dist(last, p) < 1e-9 && tool !== "text")
            return; // a double click never adds a zero-length piece
        switch (tool) {
            case "line":
                if (!last) {
                    this.pts = [p];
                    break;
                }
                await this.drawPiece("draw.line", { drawing: view, start: last, end: p }, [p]);
                break;
            case "reference_polyline":
                this.pts.push(p);
                break;
            case "polyline":
                // Coming back to the first point closes the shape, as in other CAD tools.
                if (this.pts.length >= 3 && this.pts[0] && dist(this.toScreen(p), this.toScreen(this.pts[0])) <= PICK_PX + 2) {
                    await this.finish(true, true);
                    break;
                }
                this.pts = [...this.pts, p];
                break;
            case "rectangle": {
                if (!last) {
                    this.pts = [p];
                    break;
                }
                const r = normaliseRect(last, p);
                if (r.width === 0 || r.height === 0) {
                    toast("A rectangle needs two corners that differ in both directions.", { kind: "info" });
                    return;
                }
                await this.drawPiece("draw.rectangle", { drawing: view, corner: r.corner, width: r.width, height: r.height }, []);
                break;
            }
            case "circle":
                if (!last) {
                    this.pts = [p];
                    break;
                }
                await this.drawPiece("draw.circle", { drawing: view, center: last, radius: dist(last, p) }, []);
                break;
            case "dimension": {
                const chain = this.store.dimensionOptions.chain;
                if (this.chainPlacing || (!chain && this.pts.length >= 2)) {
                    await this.placeDimension(view, p);
                    break;
                } // the third click (or the one after a chain's last point) places the line
                const here = this.dimProbe && dist(this.dimProbe.at, p) < 1e-6 ? this.dimProbe : null;
                const chosen = here ? here.list[here.index] : undefined;
                this.pts = [...this.pts, p];
                this.dimPicks = [...this.dimPicks, chosen && (chosen.index === -1 || (here && here.index > 0)) ? chosen.index : null]; // only what the person chose is sent; the rest is the server's nearest
                this.dimProbe = null;
                this.updateHint();
                break;
            }
            case "text": {
                const value = await promptDialog({ title: "Add text", label: "Text", confirmLabel: "Place", maxLength: 500 });
                if (value)
                    await this.store.run("draw.text", { drawing: view, position: p, text: value, height: 250 / MM_PER[this.store.unit] });
                break;
            }
            case "offset":
                await this.offsetClick(view, raw);
                break;
            case "trim":
            case "extend": {
                const id = this.pickEntity(raw, TOOL_KINDS[tool]);
                if (!id) {
                    toast(tool === "trim" ? "Click the part of a line or polyline to remove." : "Click near the end of a line or open polyline to extend.", { kind: "info" });
                    break;
                }
                await this.store.run(tool === "trim" ? "draw.trim" : "draw.extend", { drawing: view, id, pick: raw });
                break;
            }
            case "fillet":
                await this.filletClick(view, raw);
                break;
            case "mirror":
                await this.mirrorClick(view, p);
                break;
            case "measure":
                await this.measureTool.flatPoint(this.metres(p));
                break;
            case "door":
            case "window": {
                const wall = this.wallAt(raw);
                if (!wall) {
                    toast(`Click on a wall to place the ${tool}.`, { kind: "info" });
                    break;
                }
                const out = await this.store.run(`model.add_${tool}`, { wall, point: raw });
                const id = out?.result?.id;
                if (id)
                    await this.store.select({ kind: "model", ids: [id] });
                break;
            }
            case "floor":
            case "roof":
            case "room":
                this.pts = [...this.pts, p];
                break;
            case "extrude":
            case "void":
            case "sweep":
                if (!this.data?.view.level_id) {
                    toast("Extrusions, voids and sweeps are drawn on a floor plan.", { kind: "info" });
                    break;
                }
                this.pts = [...this.pts, p];
                break;
            case "wall": {
                const level = this.data?.view.level_id;
                if (!level) {
                    toast("Walls are drawn on a floor plan. Open a plan, or draw them in the 3D view.", { kind: "info" });
                    break;
                }
                if (!last) {
                    this.pts = [p];
                    break;
                }
                const { height, thickness, reference, offset } = this.store.wallOptions;
                if (!(height > 0) || !(thickness > 0)) {
                    toast("Enter a positive wall height and thickness.", { kind: "error" });
                    break;
                }
                await this.drawPiece("model.add_wall", { start: last, end: p, level, height, thickness, reference, reference_offset: offset }, [p]); // the chain goes on from the new end
                break;
            }
            case "rotate": {
                const ids = this.turnable();
                if (!ids.length) {
                    toast("Select what to rotate first (walls, columns, floors, rooms, stairs …), then choose Rotate. Doors and windows turn with their wall.", { kind: "info" });
                    break;
                }
                if (this.pts.length < 2) {
                    this.pts = [...this.pts, p];
                    break;
                }
                const [centre, reference] = this.pts;
                this.pts = [];
                const degrees = (angleBetween(centre, reference, p) * 180) / Math.PI;
                if (Math.abs(degrees) > 1e-9)
                    await this.store.run("model.rotate", { ids, centre, angle: degrees });
                break;
            }
            case "column": {
                const level = this.data?.view.level_id;
                if (!level) {
                    toast("Columns are placed on a floor plan.", { kind: "info" });
                    break;
                }
                const out = await this.store.run("model.add_column", { point: p, level });
                const id = out?.result?.id;
                if (id)
                    await this.store.select({ kind: "model", ids: [id] });
                break;
            }
            case "section": {
                if (!last) {
                    this.pts = [p];
                    break;
                }
                const out = await this.drawPiece("view.add_section", { a: last, b: p }, []);
                const made = out?.result;
                if (made?.id)
                    await this.store.openTab({ kind: "drawing", id: made.id }, made.name ?? "Section");
                break;
            }
            case "hatch":
                await this.hatchClick(view, raw);
                break;
            case "reference_arc": {
                if (this.pts.length < 2) {
                    this.pts.push(p);
                    break;
                }
                const centre = this.pts[0], start = this.pts[1];
                const angle = (q) => Math.atan2(q[1] - centre[1], q[0] - centre[0]) * 180 / Math.PI;
                const result = await this.drawPiece("model.add_reference_arc", { centre, radius: dist(centre, start),
                    bearing: angle(start), sweep: (angle(p) - angle(start) + 360) % 360, level: this.data?.view.level_id }, []);
                if (result) {
                    await this.store.select({ kind: "model", ids: [result.result.id] });
                }
                break;
            }
            case "reference_line":
            case "grid": {
                if (!last) {
                    this.pts = [p];
                    break;
                }
                const out = await this.drawPiece(tool === "grid" ? "model.add_grid" : "model.add_reference_line", { start: last, end: p, level: this.data?.view.level_id, ...(this.data?.projection ? { view } : {}) }, []);
                const id = out?.result?.id;
                if (id)
                    await this.store.select({ kind: "model", ids: [id] });
                break;
            }
            case "curtainwall": {
                const level = this.data?.view.level_id;
                if (!level) {
                    toast("Curtain walls are drawn on a floor plan. Open a plan, or choose Curtain wall in the 3D view to type the line.", { kind: "info" });
                    break;
                }
                if (!last) {
                    this.pts = [p];
                    break;
                }
                if (dist(last, p) < 1e-9)
                    break;
                this.pts = [];
                this.draw();
                await curtainWallDialog(this.store, { start: last, end: p, level });
                break;
            }
            case "curtainwallrun": {
                const level = this.data?.view.level_id;
                if (!level) {
                    toast("Connected curtain walls are drawn on a floor plan.", { kind: "info" });
                    break;
                }
                if (last && dist(last, p) < 1e-9)
                    break;
                const first = this.pts[0];
                if (first && this.pts.length >= 3 && dist(first, p) < PICK_PX / this.scale) {
                    await this.finish(true, true);
                    break;
                } // back on the first point: a closed run
                this.pts = [...this.pts, p]; // a run of connected curtain walls: Enter finishes it
                break;
            }
            case "stair": {
                const level = this.data?.view.level_id;
                if (!level) {
                    toast("Stairs are placed on a floor plan.", { kind: "info" });
                    break;
                }
                if (!last) {
                    this.pts = [p];
                    break;
                }
                const out = await this.drawPiece("model.add_stair", { start: last, end: p, level }, []);
                const id = out?.result?.id;
                if (id)
                    await this.store.select({ kind: "model", ids: [id] });
                break;
            }
            case "family": {
                const level = this.data?.view.level_id, family = this.store.family;
                if (!level) {
                    toast("Family elements are placed on a floor plan.", { kind: "info" });
                    break;
                }
                if (!family) {
                    toast("Choose a family first (Insert, then Family).", { kind: "info" });
                    break;
                }
                const out = await this.store.run("family.place", { family: family.id, level, point: p });
                const id = out?.result?.id;
                if (id)
                    await this.store.select({ kind: "model", ids: [id] });
                break;
            }
            case "tag": {
                if (!this.tagOf) {
                    const hit = this.pick(raw);
                    if (!hit || !this.isModel(hit)) {
                        toast("Click the element to tag.", { kind: "info" });
                        break;
                    }
                    this.tagOf = hit;
                    this.hover = hit;
                    break;
                }
                const out = await this.store.run("draw.tag", { drawing: view, element: this.tagOf, point: p });
                const id = out?.result?.id;
                this.tagOf = null;
                this.hover = null;
                if (id)
                    await this.store.select({ kind: "drawing", view, ids: [id] });
                break;
            }
            default: break;
        }
        this.updateHint();
        this.draw();
    }
    /** Offset: pick the shape, say how far, then click the side to copy it to. */
    async offsetClick(view, raw) {
        if (!this.target) {
            const id = this.pickEntity(raw, TOOL_KINDS["offset"]);
            if (!id) {
                toast("Click a line, polyline, rectangle or circle to offset.", { kind: "info" });
                return;
            }
            this.target = { id, pick: raw };
            this.draw();
            const unit = this.store.unit;
            const distance = await numberPrompt({ title: "Offset", label: "Distance", unit, value: this.lastOffset ?? 200 / MM_PER[unit], confirmLabel: "Set distance" });
            if (distance === null) {
                this.target = null;
                return;
            }
            this.lastOffset = distance;
            this.target = { id, pick: raw, distance };
            return;
        }
        const distance = this.target.distance;
        if (distance === undefined)
            return; // the distance dialog is still open
        const id = this.target.id;
        this.target = null;
        await this.store.run("draw.offset", { drawing: view, id, distance, side: raw });
    }
    /** Fillet: click one line near the end to keep, then the other; the radius is asked for once both are known. */
    async filletClick(view, raw) {
        const id = this.pickEntity(raw, TOOL_KINDS["fillet"]);
        if (!id) {
            toast("Click a line to fillet.", { kind: "info" });
            return;
        }
        if (!this.target) {
            this.target = { id, pick: raw };
            return;
        }
        if (this.target.id === id) {
            toast("Click a second, different line.", { kind: "info" });
            return;
        }
        const first = this.target;
        const unit = this.store.unit;
        const radius = await numberPrompt({ title: "Fillet", label: "Radius", unit, value: this.lastRadius, allowZero: true, confirmLabel: "Fillet" });
        this.target = null;
        if (radius === null)
            return;
        this.lastRadius = radius;
        await this.store.run("draw.fillet", { drawing: view, ids: [first.id, id], picks: [first.pick, raw], radius });
    }
    /** Mirror the selected entities across a line given by two points. */
    async mirrorClick(view, p) {
        const sel = this.store.selection;
        const modelIds = sel?.kind === "model" ? sel.ids : [];
        const ids = this.selectedIds();
        if (!ids.length && !modelIds.length) {
            toast("Select what to mirror first, then choose Mirror.", { kind: "info" });
            return;
        }
        if (this.pts.length === 0) {
            this.pts = [p];
            return;
        }
        const a = this.pts[0];
        this.pts = [];
        if (Math.hypot(p[0] - a[0], p[1] - a[1]) < 1e-9) {
            toast("Pick a second point away from the first.", { kind: "info" });
            return;
        }
        const keep = await mirrorKeepDialog();
        if (keep === null)
            return;
        if (!ids.length) {
            await mirrorElements(this.store, modelIds, { p1: a, p2: p, copy: keep });
            return;
        }
        await this.store.run("draw.mirror", { drawing: view, ids, p1: a, p2: p, copy: keep });
    }
    /** Hatch the closed shape under the click. */
    async hatchClick(view, raw) {
        const id = this.shapeAt(raw);
        if (!id) {
            toast("Click inside a closed shape (a rectangle, closed polyline or circle) to hatch it.", { kind: "info" });
            return;
        }
        const choice = await hatchDialog(this.store.unit, this.lastHatch);
        if (!choice)
            return;
        this.lastHatch = choice;
        await this.store.run("draw.hatch", { drawing: view, ids: [id], pattern: choice.pattern, angle: choice.angle, ...(choice.spacing !== null ? { spacing: choice.spacing } : {}) });
    }
    /** The selected model elements that can be turned: everything but doors and windows, which turn with their wall. */
    turnable() {
        const sel = this.store.selection;
        if (sel?.kind !== "model")
            return [];
        const cats = new Map((this.data?.model ?? []).map((w) => [w.id, w.category]));
        return sel.ids.filter((id) => cats.has(id) && cats.get(id) !== "door" && cats.get(id) !== "window");
    }
    /** The handles of the selection: the ends of a selected wall, a turn handle above anything that can be turned, or the ends of a selected section line. */
    handles() {
        const data = this.data;
        if (!data || this.store.tool !== "select")
            return [];
        if (data.projection) {
            const selected = this.store.selection;
            if (selected?.kind !== "model" || selected.ids.length !== 1)
                return [];
            const ridge = data.projection.items.find((item) => item.id === selected.ids[0] && item.category === "roof")?.ridge_handle;
            if (!ridge || Math.abs(ridge.transverse_dot) < 0.2)
                return [];
            return [{ at: ridge.point, shape: "square", edit: () => ({ kind: "ridge_projection", id: selected.ids[0],
                        transverseDot: ridge.transverse_dot, offsetMm: ridge.offset_mm, from: ridge.point, now: ridge.point, moved: false }) }];
        }
        if (this.markSel) {
            const m = data.section_marks.find((x) => x.id === this.markSel);
            return m ? ["a", "b"].map((part) => ({ at: m[part], shape: "square", edit: () => ({ kind: "mark", id: m.id, part, from: m[part], now: m[part], moved: false }) })) : [];
        }
        const ids = this.turnable();
        if (!ids.length)
            return [];
        const out = [];
        const wall = ids.length === 1 ? data.model.find((w) => w.id === ids[0] && w.axis && (w.category === "wall" || w.category === "grid" || w.category === "reference_line")) : undefined; // a strip foundation has an axis to snap to, but no ends to stretch
        if (wall?.axis) {
            const axis = wall.axis;
            for (const end of ["a", "b"])
                out.push({ at: axis[end], shape: "square", edit: () => ({ kind: "end", id: wall.id, end, axis, from: axis[end], now: axis[end], moved: false }) });
        }
        const floor = ids.length === 1 ? data.model.find((w) => w.id === ids[0] && (w.category === "floor" || w.category === "roof") && w.outline && w.outline.length >= 3) : undefined;
        if (floor?.outline) {
            const pts = floor.outline;
            pts.forEach((at, i) => out.push({ at, shape: "square", edit: () => ({ kind: "outline", id: floor.id, points: pts, corner: i, edge: -1, from: at, now: at, moved: false }) })); // a corner moves freely
            pts.forEach((a, i) => { const at = mid(a, pts[(i + 1) % pts.length]); out.push({ at, shape: "square", edit: () => ({ kind: "outline", id: floor.id, points: pts, corner: -1, edge: i, from: at, now: at, moved: false }) }); }); // an edge moves across itself
            if (floor.ridge && floor.ridge_across) {
                const at = mid(floor.ridge[0], floor.ridge[1]);
                out.push({ at, shape: "square", edit: () => ({ kind: "ridge", id: floor.id, segment: floor.ridge, across: floor.ridge_across,
                        offset: floor.ridge_offset ?? 0, from: at, now: at, moved: false }) });
            }
        }
        const box = polygonsBounds(data.model.filter((w) => ids.includes(w.id)).map((w) => w.polygon));
        if (box) {
            const centre = [(box[0][0] + box[1][0]) / 2, (box[0][1] + box[1][1]) / 2];
            const at = [centre[0], box[1][1] + TURN_OFFSET_PX / this.scale];
            out.push({ at, shape: "turn", edit: () => ({ kind: "turn", ids, centre, from: at, now: at, raw: at, fine: true, moved: false }) });
        }
        return out;
    }
    handleAt(p) {
        let best = null, bestD = (PICK_PX + 4) / this.scale;
        for (const hd of this.handles()) {
            const d = dist(hd.at, p);
            if (d <= bestD) {
                best = hd;
                bestD = d;
            }
        }
        return best;
    }
    /** The angle (radians) a turn edit currently stands for: whole degrees, or 15° steps while Shift is held. */
    turnAngle(ed) {
        return roundAngle(angleBetween(ed.centre, ed.from, ed.raw), ed.fine ? 1 : 15);
    }
    /** Send a finished handle drag to the server. */
    async commitEdit(ed) {
        if (ed.kind === "end") {
            const category = this.data?.model.find((w) => w.id === ed.id)?.category;
            await this.store.run(category === "reference_line" ? "model.set_reference_line" : category === "grid" ? "model.set_grid" : "model.set_wall_ends", { id: ed.id, [ed.end === "a" ? "start" : "end"]: ed.now });
        }
        else if (ed.kind === "outline") {
            const next = this.outlineAfter(ed);
            if (next)
                await this.store.run("model.set_boundary", { id: ed.id, points: next });
        }
        else if (ed.kind === "ridge") {
            const delta = (ed.now[0] - ed.from[0]) * ed.across[0] + (ed.now[1] - ed.from[1]) * ed.across[1];
            const mmPerUnit = this.store.unit === "m" ? 1000 : this.store.unit === "cm" ? 10 : 1;
            await this.store.run("model.set_property", { id: ed.id, key: "ridge_offset", value: (ed.offset + delta) * mmPerUnit });
        }
        else if (ed.kind === "ridge_projection") {
            // Screen-world X is along the section/elevation's horizontal axis.
            // Divide by the roof-transverse projection so the value is the same
            // actual horizontal ridge offset in any oblique valid view.
            const mmPerUnit = MM_PER[this.store.unit];
            const deltaMm = (ed.now[0] - ed.from[0]) * mmPerUnit / ed.transverseDot;
            if (Number.isFinite(deltaMm) && Math.abs(deltaMm) > 1e-7)
                await this.store.run("model.set_property", { id: ed.id, key: "ridge_offset", value: ed.offsetMm + deltaMm });
        }
        else if (ed.kind === "turn") {
            const degrees = (this.turnAngle(ed) * 180) / Math.PI;
            if (Math.abs(degrees) > 1e-9)
                await this.store.run("model.rotate", { ids: ed.ids, centre: ed.centre, angle: degrees });
        }
        else {
            const ends = this.markEnds(ed);
            if (ends)
                await this.store.run("view.set_section", { id: ed.id, a: ends[0], b: ends[1] });
        }
    }
    /** Where a section's cut line runs while (or after) it is dragged. */
    markEnds(ed) {
        const m = this.data?.section_marks.find((x) => x.id === ed.id);
        if (!m)
            return null;
        if (ed.part === "a")
            return [ed.now, m.b];
        if (ed.part === "b")
            return [m.a, ed.now];
        const dx = ed.now[0] - ed.from[0], dy = ed.now[1] - ed.from[1];
        return [[m.a[0] + dx, m.a[1] + dy], [m.b[0] + dx, m.b[1] + dy]];
    }
    /** Click the length shown beside a selected wall and type the one it should have; the far end stays put. */
    async typeLength() {
        const box = this.lengthBox;
        if (!box)
            return;
        const unit = this.store.unit;
        const current = Math.round(dist(box.a, box.b) * 1000) / 1000;
        const category = this.data?.model.find((w) => w.id === box.id)?.category;
        if (category === "grid" || category === "reference_line") {
            const length = await numberPrompt({ title: category === "grid" ? "Grid length" : "Reference line length", label: "Length", unit, value: current, confirmLabel: "Set length" });
            if (length !== null && Math.abs(length - current) >= 1e-9)
                await this.store.run(category === "grid" ? "model.set_grid" : "model.set_reference_line", { id: box.id, length });
            return;
        }
        const raw = await promptDialog({ title: "Wall length", label: `Length (${unit}) or formula (=expression)`,
            value: String(current), confirmLabel: "Set length" });
        if (raw === null || !raw.trim())
            return;
        const length = Number(raw.trim().replace(",", "."));
        if (Number.isFinite(length)) {
            if (Math.abs(length - current) >= 1e-9)
                await this.store.run("model.set_wall_ends", { id: box.id, end: alongFrom(box.a, box.b, length) });
        }
        else {
            // The server's SGEO expression evaluator owns the formula and dimension checks.
            await this.store.run("model.set_property", { id: box.id, key: "length", value: raw.trim() });
        }
    }
    /** The wall under a plan point, ignoring doors, windows, floors and beams. */
    wallAt(p) {
        let best = null, bestD = PICK_PX / this.scale;
        for (const w of this.data?.model ?? []) {
            if (w.category !== "wall")
                continue;
            const d = polygonDistance(p, w.polygon);
            if (d <= bestD) {
                best = w.id;
                bestD = d;
            }
        }
        return best;
    }
    /** Walk the server's real wall-join graph, not coincident screen pixels.
     *  The plan overlay contains only walls relevant to this view, so unrelated
     *  levels and hidden geometry never enter the resulting selection. */
    connectedWalls(seed) {
        const graph = new Map();
        for (const wall of this.data?.model ?? [])
            if (wall.category === "wall") {
                if (!graph.has(wall.id))
                    graph.set(wall.id, new Set());
                for (const other of wall.joins ?? [])
                    graph.get(wall.id)?.add(other);
            }
        for (const [id, neighbours] of graph)
            for (const other of neighbours) {
                if (graph.has(other))
                    graph.get(other)?.add(id);
            }
        const seen = new Set(), pending = [seed];
        while (pending.length) {
            const id = pending.pop();
            if (seen.has(id) || !graph.has(id))
                continue;
            seen.add(id);
            for (const other of graph.get(id) ?? [])
                if (!seen.has(other))
                    pending.push(other);
        }
        return [...seen];
    }
    /** The smallest closed shape (closed polyline or circle) that the point is on or inside. */
    shapeAt(p) {
        let best = null, bestArea = Infinity;
        for (const e of this.entities()) {
            if (!this.visible(e))
                continue;
            const g = e.geometry;
            let inside = false;
            if (e.kind === "polyline" && g["closed"] === true && Array.isArray(g["points"]))
                inside = pointInPolygon(p, g["points"]);
            else if (e.kind === "circle" && Array.isArray(g["center"]) && typeof g["radius"] === "number")
                inside = dist(p, g["center"]) <= g["radius"];
            if (!inside)
                continue;
            const b = entityBounds(e);
            const area = b ? (b[1][0] - b[0][0]) * (b[1][1] - b[0][1]) : Infinity;
            if (area < bestArea) {
                best = e.id;
                bestArea = area;
            }
        }
        return best;
    }
    /** The handles of the one selected drawing entity, when there is exactly one. */
    currentGrips() {
        const ids = this.selectedIds();
        const e = ids.length === 1 ? this.entities().find((en) => en.id === ids[0]) : undefined;
        if (!e)
            return null;
        const list = grips(e);
        return list.length ? { id: e.id, list } : null;
    }
    /** Finish the active tool: a polyline is committed here (Enter, double click, or C to close it); other tools just stop. */
    async finish(commit, closed = false) {
        const tool = this.store.tool, drawn = this.pts;
        // An in-place SDRW opening-profile sketch is explicitly cancelled when
        // Escape or right-click abandons its polyline. The shared Store owns the
        // pending target; never allow a later unrelated polyline to attach there.
        if (!commit && tool === "polyline")
            this.store.cancelPendingOpeningSketch();
        const view = this.data?.view.id;
        this.dimPicks = [];
        this.chainPlacing = false;
        this.dimProbe = null;
        this.target = null;
        this.tagOf = null;
        this.pts = []; // from here on a click starts something new, also while the server is still answering
        if (commit && tool === "reference_polyline") {
            if (drawn.length < 2) {
                this.pts = drawn;
                toast("Pick at least two reference vertices.", { kind: "info" });
                return;
            }
            if (!await this.store.run("model.add_reference_polyline", { points: drawn, level: this.data?.view.level_id })) {
                if (!this.pts.length)
                    this.pts = drawn;
                this.draw();
                return;
            }
        }
        if (commit && tool === "polyline" && view) {
            const pts = drawn.filter((p, i) => i === 0 || dist(p, drawn[i - 1] ?? p) > 1e-9);
            if (pts.length >= 2)
                await this.store.run("draw.polyline", { drawing: view, points: pts, closed });
            else
                toast("A polyline needs at least two points.", { kind: "info" });
        }
        if (commit && tool === "curtainwallrun" && view) {
            const level = this.data?.view.level_id;
            const pts = drawn.filter((p, i) => i === 0 || dist(p, drawn[i - 1] ?? p) > 1e-9);
            this.draw();
            if (pts.length >= 2 && level) {
                if (pts.length === 2 && !closed)
                    await curtainWallDialog(this.store, { start: pts[0], end: pts[1], level }); // one segment: as before
                else
                    await curtainWallDialog(this.store, { points: pts, closed: closed && pts.length >= 3, level });
            }
            else
                toast("A curtain wall needs two points on a floor plan.", { kind: "info" });
            this.updateHint();
            return;
        }
        if (commit && (tool === "floor" || tool === "roof") && view) {
            const level = this.data?.view.level_id;
            const pts = drawn.filter((p, i) => i === 0 || dist(p, drawn[i - 1] ?? p) > 1e-9);
            if (pts.length >= 3 && level) {
                const roof = tool === "roof";
                const out = roof
                    ? await this.store.run("model.add_roof", { points: pts, level, roof: this.store.roofOptions.kind, pitch: this.store.roofOptions.pitch, thickness: this.store.roofOptions.thickness })
                    : await this.store.run("model.add_floor", { points: pts, level });
                const id = out?.result?.id;
                if (id)
                    await this.store.select({ kind: "model", ids: [id] });
            }
            else
                toast(`${tool === "roof" ? "A roof" : "A floor"} needs at least three corners on a floor plan.`, { kind: "info" });
        }
        if (commit && (tool === "extrude" || tool === "void") && view) {
            const level = this.data?.view.level_id;
            const isVoid = tool === "void";
            const o = this.store.formOptions;
            const pts = drawn.filter((p, i) => i === 0 || dist(p, drawn[i - 1] ?? p) > 1e-9);
            if (pts.length >= 3 && level) {
                const out = await this.store.run("model.add_extrusion", { points: pts, level, void: isVoid, depth: isVoid ? o.voidDepth : o.depth, base: isVoid ? o.voidBase : o.base });
                const id = out?.result?.id;
                if (id)
                    await this.store.select({ kind: "model", ids: [id] });
            }
            else
                toast(`${isVoid ? "A void" : "An extrusion"} needs an outline of at least three corners on a floor plan.`, { kind: "info" });
        }
        if (commit && tool === "sweep" && view) {
            const level = this.data?.view.level_id;
            const o = this.store.formOptions;
            const pts = drawn.filter((p, i) => i === 0 || dist(p, drawn[i - 1] ?? p) > 1e-9);
            if (pts.length >= (closed ? 3 : 2) && level) {
                if (o.sweepShape === "user" && !o.sweepPolygon) {
                    toast("Pick the closed polygon the sweep uses as its profile first: select it, then choose Use selected polygon.", { kind: "info" });
                    this.draw();
                    return;
                }
                const params = o.sweepShape === "user"
                    ? { points: pts, closed, level, base: o.sweepBase, profile: "user", polygon: o.sweepPolygon, pivot: o.sweepPivot, angle: o.sweepAngle, offset_x: o.sweepOffset[0], offset_y: o.sweepOffset[1], offset_z: o.sweepOffset[2], mirror: o.sweepMirror, radius: o.sweepRadius }
                    : { points: pts, closed, level, shape: o.sweepShape, width: o.sweepWidth, height: o.sweepHeight, base: o.sweepBase };
                const out = await this.store.run("model.add_sweep", { ...params, void: o.sweepVoid });
                const id = out?.result?.id;
                if (id)
                    await this.store.select({ kind: "model", ids: [id] });
            }
            else
                toast("A sweep needs a path of at least two points on a floor plan.", { kind: "info" });
        }
        if (commit && tool === "room" && view) {
            const level = this.data?.view.level_id;
            const pts = drawn.filter((p, i) => i === 0 || dist(p, drawn[i - 1] ?? p) > 1e-9);
            if (pts.length >= 3 && level)
                await this.store.run("model.add_room", { points: pts, level });
            else
                toast("A room needs at least three corners on a floor plan.", { kind: "info" });
        }
        this.updateHint();
        this.draw();
    }
    /** Tint what the selection is linked to or grouped with, and draw an arrow from each parent to its child (those on this plan). */
    paintRelations() {
        const roles = this.store.relationRoles;
        if (!roles || !this.data)
            return;
        const ctx = this.ctx, centres = new Map();
        ctx.save();
        for (const w of this.data.model) {
            const rgb = ROLE_RGB[roles[w.id] ?? ""];
            if (!rgb || !w.polygon.length)
                continue;
            ctx.beginPath();
            w.polygon.forEach((q, i) => { const [x, y] = this.toScreen(q); if (i)
                ctx.lineTo(x, y);
            else
                ctx.moveTo(x, y); });
            ctx.closePath();
            ctx.fillStyle = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${rgb[3]})`;
            ctx.fill();
            ctx.strokeStyle = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, 0.95)`;
            ctx.lineWidth = 2;
            ctx.stroke();
        }
        for (const w of this.data.model)
            if (w.polygon.length) {
                const b = polygonsBounds([w.polygon]);
                if (b)
                    centres.set(w.id, this.toScreen([(b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2]));
            }
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = "rgba(224, 140, 12, 0.95)";
        ctx.fillStyle = "rgba(224, 140, 12, 0.95)";
        ctx.setLineDash([6, 4]);
        for (const [parent, child] of this.store.relationEdges) {
            const a = centres.get(parent ?? ""), b = centres.get(child ?? "");
            if (!a || !b)
                continue;
            ctx.beginPath();
            ctx.moveTo(a[0], a[1]);
            ctx.lineTo(b[0], b[1]);
            ctx.stroke();
            const ang = Math.atan2(b[1] - a[1], b[0] - a[0]);
            ctx.setLineDash([]);
            ctx.beginPath();
            ctx.moveTo(b[0], b[1]);
            ctx.lineTo(b[0] - 10 * Math.cos(ang - 0.4), b[1] - 10 * Math.sin(ang - 0.4));
            ctx.lineTo(b[0] - 10 * Math.cos(ang + 0.4), b[1] - 10 * Math.sin(ang + 0.4));
            ctx.closePath();
            ctx.fill();
            ctx.setLineDash([6, 4]);
        }
        ctx.restore();
    }
    /** A point of the drawing (its unit) as metres in the model, at the height of the plan's level, for the Measure tool. */
    metres(p) {
        const f = (UNIT_MM[this.store.unit] ?? 1) / 1000;
        const level = this.store.levels.find((l) => l.id === this.data?.view.level_id);
        return [p[0] * f, p[1] * f, level?.elevation ?? 0];
    }
    async key(e) {
        if (e.key === " ") {
            this.spaceDown = true;
            e.preventDefault();
            return;
        }
        if (this.measureTool.key(e)) {
            e.preventDefault();
            return;
        }
        const arrow = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
        const step = arrow[e.key];
        if (step && !e.ctrlKey && !e.metaKey && !e.altKey) {
            e.preventDefault();
            const px = e.shiftKey ? 240 : 60;
            this.panBy(step[0] * px, step[1] * px);
            return;
        }
        if ((e.key === "+" || e.key === "=") && !e.ctrlKey && !e.metaKey) {
            e.preventDefault();
            this.zoom(1.25);
            return;
        }
        if (e.key === "-" && !e.ctrlKey && !e.metaKey) {
            e.preventDefault();
            this.zoom(1 / 1.25);
            return;
        }
        if (e.key === "0" && !e.ctrlKey && !e.metaKey) {
            e.preventDefault();
            this.fit();
            return;
        }
        if (e.shiftKey && (e.key === "F" || e.key === "f") && this.markSel && this.store.tool === "select") {
            e.preventDefault();
            e.stopPropagation();
            await this.store.run("view.flip_section", { id: this.markSel });
            this.draw();
            return;
        }
        if (e.key === "Tab" && this.store.tool === "dimension" && this.dimProbe && this.dimProbe.list.length > 1) { // step through what this point could be tied to
            e.preventDefault();
            this.dimProbe = { ...this.dimProbe, index: cycle(this.dimProbe.index, this.dimProbe.list.length) };
            this.draw();
            return;
        }
        if (e.key === "Escape" && this.box) {
            this.box = null;
            this.boxCancelled = true;
            this.draw();
            return;
        }
        if (e.key === "Escape" && this.store.tool === "select" && !this.edit && !this.grip && !this.drag && !this.pts.length && !this.target && !this.tagOf && this.store.selection) {
            this.markSel = null;
            await this.store.select(null);
            return;
        }
        if (e.key === "Escape") {
            if (this.edit) {
                this.edit = null;
                this.anchor = null;
                this.draw();
            }
            else if (this.grip) {
                this.grip = null;
                this.draw();
            }
            else if (this.pts.length || this.target || this.tagOf)
                await this.finish(false);
            else
                this.store.setTool("select");
            return;
        }
        if (e.key === "Enter" && this.pts.length === 1 && this.data?.view.kind === "plan" &&
            (this.store.tool === "reference_line" || this.store.tool === "reference_arc")) {
            e.preventDefault();
            const anchor = this.pts[0], level = this.data.view.level_id;
            const created = this.store.tool === "reference_line" ? await dimensionedReference(this.store, anchor, level)
                : await this.store.run("model.add_reference_arc", { centre: anchor, level });
            if (created)
                this.pts = [];
            this.updateHint();
            this.draw();
            return;
        }
        if (e.key === "Enter" && this.store.tool === "dimension") {
            e.preventDefault();
            const chain = this.store.dimensionOptions.chain;
            if (chain && this.pts.length >= 2 && !this.chainPlacing) {
                this.chainPlacing = true;
                this.updateHint();
                this.draw();
                return;
            } // the references are picked: now where the line goes
            if (this.pts.length >= 2 && this.cursor && this.data)
                await this.placeDimension(this.data.view.id, this.cursor);
            return;
        }
        if (e.key === "Backspace" && this.store.tool === "dimension" && this.pts.length) {
            e.preventDefault();
            this.pts.pop();
            this.dimPicks.pop();
            this.chainPlacing = false;
            this.updateHint();
            this.draw();
            return;
        }
        if (e.key === "Enter" && this.store.tool === "curtainwallrun") {
            e.preventDefault();
            await this.finish(this.pts.length >= 2);
            return;
        }
        if (e.key === "Enter" && (this.store.tool === "polyline" || this.store.tool === "reference_polyline" || this.store.tool === "floor" || this.store.tool === "roof" || this.store.tool === "room" || this.store.tool === "extrude" || this.store.tool === "void" || this.store.tool === "sweep")) {
            await this.finish(true);
            return;
        }
        if ((e.key === "c" || e.key === "C") && (this.store.tool === "polyline" || this.store.tool === "sweep") && this.pts.length > 2) {
            await this.finish(true, true);
            return;
        }
        const sel = this.store.selection;
        if ((e.key === "Delete" || e.key === "Backspace") && sel?.kind === "drawing" && this.data) {
            e.preventDefault();
            await this.store.run("draw.delete", { drawing: this.data.view.id, ids: sel.ids });
        }
        else if ((e.key === "Delete" || e.key === "Backspace") && sel?.kind === "model") {
            e.preventDefault();
            const here = sel.ids.filter((id) => this.isModel(id)); // the selection can come from another view: only what this view shows is deleted from it
            if (here.length < sel.ids.length)
                toast(here.length ? `${sel.ids.length - here.length} of the ${sel.ids.length} selected elements are not in this view and were not deleted.`
                    : "The selected element is not in this view, so nothing was deleted. Open a view that shows it.", { kind: "info" });
            await this.store.deleteElements(here);
        }
    }
    isModel(id) {
        return !!id && ((this.data?.model ?? []).some((w) => w.id === id) || !!this.data?.projection?.items.some((i) => i.id === id) || !!this.data?.projection?.reference_datums?.some(d => d.id === id));
    }
    /** The section whose cut line is under a plan point, if any. */
    markAt(p) {
        let best = null, bestD = PICK_PX / this.scale;
        for (const m of this.data?.section_marks ?? []) {
            const d = distToSegment(p, m.a, m.b);
            if (d <= bestD) {
                best = m;
                bestD = d;
            }
        }
        return best;
    }
    /** Selected drawing entities, or selected model walls when the selection is a wall. */
    allSelectedIds() {
        const sel = this.store.selection;
        if (sel?.kind === "model")
            return sel.ids.filter((id) => this.isModel(id));
        return this.selectedIds();
    }
    selectedIds() {
        const sel = this.store.selection;
        return sel?.kind === "drawing" && sel.view === this.data?.view.id ? sel.ids : [];
    }
    /** Whether a point is on the face of a large flat element, away from its edges: a drag from there boxes what stands on it; its edge still moves it. */
    insideSurface(id, p) {
        const item = this.data?.model.find((w) => w.id === id && SURFACES.has(w.category) && polygonDistance(p, w.polygon) === 0);
        return !!item && item.polygon.every((a, i) => distToSegment(p, a, item.polygon[(i + 1) % item.polygon.length]) > PICK_PX / this.scale);
    }
    /** The outlines of every model element in this view, for the selection box. */
    *boxShapes(crossing) {
        const pr = this.data?.projection;
        if (pr) {
            const line = (e) => [[e[0] ?? 0, e[1] ?? 0], [e[2] ?? 0, e[3] ?? 0]];
            for (const item of pr.items)
                yield { id: item.id, segments: [...item.edges.map(line), ...item.cut.flatMap((loop) => ringSegments(loop))] };
            for (const d of pr.reference_datums ?? [])
                yield { id: d.id, segments: d.segments };
            return;
        }
        for (const w of this.data?.model ?? [])
            if (!(crossing && w.category === "room")) // a room ends where its walls begin, so touching a wall would always take the room as well
                yield { id: w.id, segments: ringSegments(w.polygon, w.category === "reference_arc" || w.category === "reference_polyline") };
    }
    /** Select what the box holds. Model elements come first; lines, text and dimensions of the drawing are taken when the box holds no element, or when they are what Shift adds to: the two are
     *  edited by different commands, so they are never selected together. */
    async selectBox(from, to, add, view) {
        const crossing = isCrossing(from, to), current = add ? this.store.selection : null;
        const model = current?.kind === "drawing" ? [] : boxSelect(this.boxShapes(crossing), from, to);
        const drawn = model.length || current?.kind === "model" ? [] : boxSelect(this.entities().filter((en) => this.visible(en)).map((en) => ({ id: en.id, segments: entityOutline(en) })), from, to);
        const old = current?.kind === "model" || (current?.kind === "drawing" && current.view === view) ? current.ids : [];
        const ids = combine(old, model.length ? model : drawn, add);
        await this.store.select(!ids.length ? null : model.length || current?.kind === "model" ? { kind: "model", ids } : { kind: "drawing", view, ids });
        this.store.setStatus(boxStatus(this.allSelectedIds().length, crossing));
    }
    /** Every model object genuinely under the pointer, including those hidden by another cut.
     *  A wall should be selectable even when a foundation's cut fills the same area.
     *  The original projection depth order is otherwise preserved. */
    modelCandidates(world) {
        const tolerance = PICK_PX / this.scale;
        const projection = this.data?.projection;
        if (projection) {
            const preferred = projectionAt(projection, world, tolerance);
            const hits = projection.items.filter((item) => itemContains(item, world, tolerance)).reverse();
            const ordered = [...(preferred ? hits.filter((item) => item.id === preferred) : []), ...hits.filter((item) => item.id !== preferred)];
            const candidates = ordered.filter((item, index) => ordered.findIndex((a) => a.id === item.id) === index)
                .map((item) => ({ id: item.id, category: item.category }));
            // At coincident wall/foundation cuts a foundation must not always mask
            // the wall. Repeated clicks still expose the foundation for editing.
            const foundation = candidates.findIndex((item) => item.category === "foundation");
            const wall = candidates.findIndex((item) => item.category === "wall");
            if (wall >= 0 && foundation >= 0 && foundation < wall) {
                const [w] = candidates.splice(wall, 1);
                if (w)
                    candidates.splice(foundation, 0, w);
            }
            const datums = projection.reference_datums?.filter(d => d.segments.some(([a, b]) => distToSegment(world, a, b) <= tolerance)) ?? [];
            return [...datums.map(d => ({ id: d.id, category: d.category })), ...candidates];
        }
        const priority = (category) => ({ reference_line: -1, reference_polyline: -1, reference_arc: -1, door: 0, window: 0, wall: 1, structural: 2, column: 2, foundation: 3,
            gutter: 4, downpipe: 4, floor: 5, roof: 5, room: 6 }[category] ?? 4);
        const seen = new Set();
        return (this.data?.model ?? []).map((item, index) => ({ item, index, distance: this.modelDistance(item, world) }))
            .filter((hit) => hit.distance <= tolerance)
            .sort((a, b) => priority(a.item.category) - priority(b.item.category) || a.distance - b.distance || b.index - a.index)
            .filter(({ item }) => { if (seen.has(item.id))
            return false; seen.add(item.id); return true; })
            .map((hit) => ({ id: hit.item.id, category: hit.item.category }));
    }
    /** Repeated clicks at one place cycle through coincident model elements.
     *  A small pointer displacement or a different overlap stack starts anew. */
    pickForSelection(world) {
        const candidates = this.modelCandidates(world);
        const ids = candidates.map((item) => item.id);
        if (!ids.length) {
            this.pickCycle = null;
            return this.pick(world);
        }
        // Drawing annotations retain precedence over model geometry.
        const drawing = this.pickEntity(world);
        if (drawing) {
            this.pickCycle = null;
            return drawing;
        }
        const old = this.pickCycle;
        const same = old && dist(this.toScreen(old.at), this.toScreen(world)) < PICK_PX * 1.5 &&
            old.ids.length === ids.length && old.ids.every((id, index) => id === ids[index]);
        const index = same ? ((old.index + 1) % ids.length) : 0;
        this.pickCycle = { at: world, ids, index };
        this.canvas.title = ids.length > 1 ? `${ids.length} overlapping elements. Click again to select the next one.` : "";
        return ids[index] ?? null;
    }
    /** Double-click on a curtain wall selects the panel or member under the pointer (the server finds it at the plan's cut height); on a downpipe it opens
     *  the component editor. The part is then edited in Properties like any element. */
    async editPart(hit, world) {
        if (hit.category === "downpipe") {
            await downpipeComponentsDialog(this.store, hit.id);
            return;
        }
        try {
            const part = await this.store.api.post("/curtainwall/pick", { id: hit.id, point: world });
            await this.store.select({ kind: "model", ids: [hit.id], part: part.part });
            this.store.setStatus(`${part.label}: edit it in Properties. Double-click another part, or click elsewhere to select whole elements again.`);
        }
        catch {
            await this.store.select({ kind: "model", ids: [hit.id] });
        }
    }
    /** Right-click actions are owned by the shared model menu, in both 2D and 3D. */
    openModelContextMenu(event) {
        const [x, y] = this.local(event);
        const candidates = this.modelCandidates(this.toWorld(x, y));
        const chosen = this.store.selection?.kind === "model" ? candidates.find((item) => this.store.selection?.kind === "model" && this.store.selection.ids.includes(item.id)) : undefined;
        const MENU = ["door", "window", "downpipe", "drain", "curtainwall", "wall", "flashing", "structural", "roof", "floor"];
        const target = [chosen, ...candidates].filter((item) => !!item && MENU.includes(item.category))
            .sort((a, b) => (a === chosen ? -1 : b === chosen ? 1 : MENU.indexOf(a.category) - MENU.indexOf(b.category)))[0];
        if (!target)
            return;
        this.contextAnchor.style.left = `${x}px`;
        this.contextAnchor.style.top = `${y}px`;
        const level = this.data?.view.level_id;
        this.store.openModelContextMenu(target.id, target.category, this.contextAnchor, { point: this.toWorld(x, y), ...(level ? { level } : {}) });
    }
    pick(world) {
        let best = null;
        let bestD = PICK_PX / this.scale;
        for (const e of this.entities()) {
            if (!this.visible(e) || e.kind === "hatch")
                continue;
            const d = entityDistance(e, world);
            if (d <= bestD) {
                best = e.id;
                bestD = d;
            }
        }
        if (best)
            return best; // drawn entities win over the wall they sit on
        const model = this.modelCandidates(world);
        if (model.length)
            return model[0]?.id ?? null;
        for (const e of this.entities())
            if (this.visible(e) && e.kind === "hatch" && entityDistance(e, world) === 0)
                best = e.id; // a hatch is picked by its fill, last
        return best;
    }
    /** How far a point is from a model element on the plan; a door is also hit on its open leaf. */
    modelDistance(w, p) {
        const s = w.symbol;
        if (w.category === "reference_arc" || w.category === "reference_polyline") {
            return w.polygon.slice(1).reduce((distance, q, i) => Math.min(distance, distToSegment(p, w.polygon[i], q)), Infinity);
        }
        const base = polygonDistance(p, w.polygon);
        return (w.category === "door" || w.category === "window") && s?.hinge && s.leaf_end ? Math.min(base, distToSegment(p, s.hinge, s.leaf_end)) : base;
    }
    /** The nearest drawn entity of the given kinds (never a wall or a hatch). */
    pickEntity(world, kinds) {
        let best = null;
        let bestD = PICK_PX / this.scale;
        for (const e of this.entities()) {
            if (!this.visible(e) || e.kind === "hatch" || (kinds && !kinds.includes(e.kind)))
                continue;
            const d = entityDistance(e, world);
            if (d <= bestD) {
                best = e.id;
                bestD = d;
            }
        }
        return best;
    }
    // ------------------------------------------------------------------------------------------------------------- render
    /** Read the element's real size and size the canvas to it. False while the view is hidden (zero size): nothing can be fitted yet. */
    measure() {
        const r = this.el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2)
            return false;
        const dpr = window.devicePixelRatio || 1;
        this.width = Math.round(r.width);
        this.height = Math.round(r.height);
        this.canvas.width = Math.round(this.width * dpr);
        this.canvas.height = Math.round(this.height * dpr);
        this.canvas.style.setProperty("width", `${this.width}px`);
        this.canvas.style.setProperty("height", `${this.height}px`);
        this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        return true;
    }
    resize() {
        if (!this.measure())
            return;
        if (this.pendingFit) {
            this.pendingFit = false;
            this.fit();
        }
        else
            this.draw();
    }
    readColors() {
        return { paper: cssColor("--paper", "#ffffff"), grid: cssColor("--grid", "#e4e7ec"), gridMajor: cssColor("--grid-major", "#cfd4dc"), ink: cssColor("--ink", "#1a1d23"),
            axisX: cssColor("--axis-x", "#d9483b"), axisY: cssColor("--axis-y", "#3aa655"),
            muted: cssColor("--muted", "#566070"), select: cssColor("--select", "#1a5fd1"), accent: cssColor("--accent", "#b89b00"), hover: cssColor("--hover-line", "#5b8def") };
    }
    draw() {
        if (this.frame)
            return;
        this.frame = requestAnimationFrame(() => { this.frame = 0; this.paint(); });
    }
    paint() {
        const ctx = this.ctx;
        const k = (this.colors = this.readColors());
        ctx.save();
        ctx.fillStyle = k.paper;
        ctx.fillRect(0, 0, this.width, this.height);
        this.paintGrid(k);
        const sel = new Set(this.allSelectedIds());
        if (this.data?.projection)
            this.paintProjection(this.data.projection, sel, k);
        this.paintContext(k);
        for (const cat of PAINT_ORDER) {
            for (const w of this.data?.model ?? [])
                if (w.category === cat)
                    this.paintItem(w, sel.has(w.id) ? k.select : w.id === this.hover ? k.hover : k.ink, sel.has(w.id), k);
        }
        this.paintPlanRegulations();
        const ordered = [...this.entities().filter((e) => e.kind === "hatch"), ...this.entities().filter((e) => e.kind !== "hatch")]; // fills go under the lines
        for (const e of ordered) {
            if (!this.visible(e))
                continue;
            const picked = sel.has(e.id) || this.target?.id === e.id;
            const state = picked ? "selected" : e.id === this.hover ? "hover" : "normal";
            this.paintEntity(e, state === "selected" ? k.select : state === "hover" ? k.hover : k.ink, state === "selected" ? 2.5 : 1.5);
        }
        this.paintDimensionMarks(k, sel);
        this.paintRegulationLegend(k);
        this.paintSectionMarks(k);
        this.paintGrips(k);
        this.paintHandles(k);
        this.syncLayerControls();
        this.syncJunctionControls();
        this.paintPreview(k);
        this.paintDimensionProbe(k);
        this.paintRelations();
        this.measureTool.setActive(this.store.tool === "measure");
        this.measureTool.paint(ctx, getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif", k.select, k.paper, k.ink);
        if (this.drag?.moved)
            this.paintMoveGhost(k);
        if (this.edit?.moved)
            this.paintEditGhost(this.edit, k);
        this.syncWallHud();
        if (this.box) {
            const a = this.toScreen(this.box.from), b = this.toScreen(this.box.to);
            ctx.fillStyle = withAlpha(k.select, 0.13);
            ctx.strokeStyle = k.select;
            ctx.lineWidth = 1;
            ctx.setLineDash(isCrossing(this.box.from, this.box.to) ? [5, 4] : []); // dashed: takes what it touches
            ctx.fillRect(a[0], a[1], b[0] - a[0], b[1] - a[1]);
            ctx.strokeRect(a[0], a[1], b[0] - a[0], b[1] - a[1]);
        }
        if (this.snap && this.snap.kind !== "none" && this.cursor)
            this.paintSnap(this.snap, k);
        ctx.restore();
    }
    /** Yellow translucent regions on the plan for elements with a non-compliant finding. A display overlay only: it is not a model object, it follows the element's
     *  own outline and is drawn under the drawing entities so it never covers a dimension, a text or a door symbol. */
    paintPlanRegulations() {
        if (this.data?.projection)
            return;
        const alerts = this.store.regulationHighlights, ctx = this.ctx, seen = new Set();
        for (const w of this.data?.model ?? []) {
            const kind = alerts.get(w.id);
            if (!kind || seen.has(w.id) || w.polygon.length < 3)
                continue;
            seen.add(w.id);
            ctx.save();
            ctx.beginPath();
            this.tracePolygon(w.polygon);
            for (const hole of w.holes ?? [])
                this.tracePolygon(hole);
            ctx.fillStyle = withAlpha(alertColor(kind), alertFillAlpha());
            ctx.fill("evenodd");
            ctx.strokeStyle = alertColor(kind);
            ctx.lineWidth = 2;
            ctx.setLineDash(kind === "screening" ? [5, 3] : []);
            ctx.stroke();
            ctx.restore();
        }
    }
    paintRegulationLegend(k) {
        const visible = this.data?.projection?.items ?? this.data?.model ?? [];
        const alerts = this.store.regulationHighlights;
        const kinds = new Set(visible.map(w => alerts.get(w.id)));
        const ctx = this.ctx;
        const labels = [["verified_rule", ALERT_STYLE.labels.verified_rule], ["screening", ALERT_STYLE.labels.screening]];
        ctx.save();
        ctx.font = "12px sans-serif";
        ctx.textBaseline = "top";
        ctx.textAlign = "left";
        let y = 12;
        for (const [kind, label] of labels)
            if (kinds.has(kind)) {
                const line = `${label} · ${ALERT_STYLE.hint}`;
                ctx.fillStyle = k.paper;
                ctx.fillRect(10, y, ctx.measureText(line).width + 18, 18);
                ctx.fillStyle = alertColor(kind);
                ctx.fillRect(13, y + 4, 8, 8);
                ctx.fillStyle = k.ink;
                ctx.fillText(line, 25, y + 2);
                y += 20;
            }
        ctx.restore();
    }
    /** Other levels' geometry inside the view depth, in halftone: a light tint and thin lines under everything the plan owns. It is drawn from
     *  ``data.context``, a list that no hit test, selection, grip or edit ever reads, so it cannot be picked or changed from here. */
    paintContext(k) {
        const items = this.data?.context;
        if (!items?.length)
            return;
        const ctx = this.ctx;
        ctx.save();
        ctx.setLineDash([]);
        ctx.lineJoin = "round";
        ctx.lineCap = "round";
        ctx.fillStyle = withAlpha(k.muted, HALFTONE_FILL);
        for (const c of items) {
            if (c.tris.length) {
                ctx.beginPath();
                for (const t of c.tris) {
                    const a = this.toScreen([t[0] ?? 0, t[1] ?? 0]), b = this.toScreen([t[2] ?? 0, t[3] ?? 0]), d = this.toScreen([t[4] ?? 0, t[5] ?? 0]);
                    ctx.moveTo(a[0], a[1]);
                    ctx.lineTo(b[0], b[1]);
                    ctx.lineTo(d[0], d[1]);
                    ctx.closePath();
                }
                ctx.fill("nonzero");
            }
            else if (c.rings.length) {
                ctx.beginPath();
                for (const ring of c.rings) {
                    ring.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                        ctx.lineTo(x, y);
                    else
                        ctx.moveTo(x, y); });
                    ctx.closePath();
                }
                ctx.fill("evenodd");
            }
        }
        ctx.strokeStyle = withAlpha(k.muted, HALFTONE_LINE);
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (const c of items) {
            for (const ring of c.rings) {
                ring.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                    ctx.lineTo(x, y);
                else
                    ctx.moveTo(x, y); });
                ctx.closePath();
            }
            for (const l of c.lines) {
                const a = this.toScreen([l[0] ?? 0, l[1] ?? 0]), b = this.toScreen([l[2] ?? 0, l[3] ?? 0]);
                ctx.moveTo(a[0], a[1]);
                ctx.lineTo(b[0], b[1]);
            }
        }
        ctx.stroke();
        ctx.restore();
    }
    /** The '+' is anchored to the selected host in plans, sections and elevations.
     *  The projected roof/floor buttons are derived from real cut/surface geometry,
     *  not from a 2D plan polygon that projections do not have. */
    syncLayerControls() {
        this.layerControls.replaceChildren();
        if (this.store.tool !== "select" || this.store.selection?.kind !== "model" || this.store.selection.ids.length !== 1)
            return;
        const id = this.store.selection.ids[0];
        const projection = this.data?.projection;
        const projected = projection?.items.find((item) => item.id === id && (item.category === "floor" || item.category === "roof"));
        const element = projection ? null : this.data?.model.find((item) => item.id === id && (item.category === "wall" || item.category === "floor" || item.category === "roof"));
        if (!projected && !element)
            return;
        let points = [];
        if (projected) {
            const vertices = [...projected.cut.flat(), ...projected.tris.flatMap((tri) => [[tri[0] ?? 0, tri[1] ?? 0], [tri[2] ?? 0, tri[3] ?? 0], [tri[4] ?? 0, tri[5] ?? 0]]),
                ...projected.edges.flatMap((edge) => [[edge[0] ?? 0, edge[1] ?? 0], [edge[2] ?? 0, edge[3] ?? 0]])];
            const bounds = vertices.length ? polygonsBounds([vertices]) : null;
            if (!bounds)
                return;
            const center = (bounds[0][0] + bounds[1][0]) / 2, pad = 24 / this.scale;
            const labels = projected.category === "roof" ? ["outside", "inside"] : ["top", "bottom"];
            points = [{ side: labels[0], at: [center, bounds[1][1] + pad] }, { side: labels[1], at: [center, bounds[0][1] - pad] }];
        }
        else if (element?.category === "wall" && element.axis) {
            const { a, b, thickness } = element.axis;
            const length = Math.max(dist(a, b), 1e-9), nx = -(b[1] - a[1]) / length, ny = (b[0] - a[0]) / length;
            // The round turn handle stands above the middle of the selection, so the "+" buttons are moved along the wall, clear of it
            // (a quarter of the length, but never closer than 24 screen pixels, nor further than 60), left side towards the start, right towards the end.
            const centre = mid(a, b), offset = thickness / 2 + 20 / this.scale;
            const along = Math.min(Math.max(length / 4, 24 / this.scale), 60 / this.scale), ux = (b[0] - a[0]) / length, uy = (b[1] - a[1]) / length;
            const spot = (side, shift) => [centre[0] + side * nx * offset + shift * ux * along, centre[1] + side * ny * offset + shift * uy * along];
            points = [{ side: "left", at: spot(1, -1) }, { side: "right", at: spot(-1, 1) }];
        }
        else if (element) {
            const bounds = polygonsBounds([element.polygon]);
            if (!bounds)
                return;
            const center = [(bounds[0][0] + bounds[1][0]) / 2, (bounds[0][1] + bounds[1][1]) / 2];
            const labels = element.category === "roof" ? ["outside", "inside"] : ["top", "bottom"];
            points = [{ side: labels[0], at: [center[0], center[1] + 25 / this.scale] }, { side: labels[1], at: [center[0], center[1] - 25 / this.scale] }];
        }
        for (const { at, side } of points) {
            const [x, y] = this.toScreen(at);
            const kind = (projected?.category ?? element?.category);
            const button = h("button", { class: "layer-plus", type: "button", text: "+", attrs: { title: `Add layer on ${side} side`, "aria-label": `Add ${side} ${kind} layer` },
                on: { click: (event) => { event.stopPropagation(); void addLayerDialog(this.store, id, kind, side); } } });
            button.style.left = `${x}px`;
            button.style.top = `${y}px`;
            this.layerControls.appendChild(button);
        }
    }
    /** Four real wall-corner join policies, offered at the corner itself on hover or selection. */
    syncJunctionControls() {
        // Canvas redraws must not discard keyboard focus from a corner control.
        const focused = this.junctionControls.contains(document.activeElement) ? document.activeElement?.getAttribute("data-focus-key") : null;
        this.junctionControls.replaceChildren();
        if (this.store.tool !== "select" || this.data?.projection)
            return;
        const chosen = this.store.selection?.kind === "model" ? this.store.selection.ids : [];
        const seen = new Set();
        const choices = [
            { mode: "through_selected", label: "1 · Selected wall passes through", description: "The selected wall continues; the other terminates." },
            { mode: "through_other", label: "2 · Other wall passes through", description: "The connecting wall continues; the selected one terminates." },
            { mode: "stepped_open", label: "3 · Stepped / point-contact (open corner)", description: "An intentionally open, point-contact corner; this is not watertight." },
            { mode: "miter", label: "4 · Mitered corner", description: "Both walls terminate along a diagonal cut." },
        ];
        for (const wall of this.data?.model ?? []) {
            if (wall.category !== "wall" || (wall.id !== this.hover && !chosen.includes(wall.id)))
                continue;
            for (const join of wall.corner_joins ?? []) {
                const key = `${wall.id}:${join.endpoint}:${join.other}`;
                if (seen.has(key))
                    continue;
                seen.add(key);
                const [x, y] = this.toScreen(join.point);
                const active = this.openedJoin?.wall === wall.id && this.openedJoin.other === join.other && this.openedJoin.endpoint === join.endpoint;
                const icon = h("button", { type: "button", class: "junction-button", text: "⋈", attrs: {
                        title: `Wall corner join (${join.mode.replaceAll("_", " ")}). Select one of four connection types.`,
                        "aria-label": `Edit wall corner connection at ${join.endpoint}`,
                        "aria-expanded": active ? "true" : "false", "data-focus-key": `join:${key}`
                    },
                    on: { click: (e) => { e.stopPropagation(); this.openedJoin = active ? null : { wall: wall.id, other: join.other, endpoint: join.endpoint }; this.draw(); } } });
                // Keep the actual corner free for its square endpoint grip and
                // overlapping-element selection. The connection button is a nearby
                // contextual affordance, not a pointer blocker on top of geometry.
                icon.style.left = `${Math.max(16, Math.min(this.width - 16, x + 21))}px`;
                icon.style.top = `${Math.max(16, Math.min(this.height - 16, y - 21))}px`;
                this.junctionControls.appendChild(icon);
                if (!active)
                    continue;
                const menu = h("div", { class: "junction-menu", attrs: { role: "group", "aria-label": "Wall corner connection type" } });
                for (const option of choices) {
                    const selected = join.mode === option.mode;
                    const button = h("button", { type: "button", class: `junction-option${selected ? " active" : ""}`,
                        text: option.label, attrs: { title: option.description, "aria-pressed": selected ? "true" : "false", "data-focus-key": `join:${key}:${option.mode}` },
                        on: { click: (e) => {
                                e.stopPropagation();
                                void (async () => {
                                    const changed = await this.store.run("model.set_property", { id: wall.id, key: `corner_join:${join.other}:${join.endpoint}`, value: option.mode });
                                    if (changed) {
                                        this.openedJoin = null;
                                        this.draw();
                                    }
                                })();
                            }, keydown: (e) => {
                                if (e.key === "Escape") {
                                    e.preventDefault();
                                    e.stopPropagation();
                                    this.openedJoin = null;
                                    this.draw();
                                }
                            } } });
                    menu.appendChild(button);
                }
                menu.style.left = `${Math.max(6, Math.min(this.width - 238, x + 18))}px`;
                menu.style.top = `${Math.max(6, Math.min(this.height - 152, y - 14))}px`;
                this.junctionControls.appendChild(menu);
            }
        }
        // Curtain walls: the same on-canvas affordance at a joined end offers the four corner types (L, Quad, Trapezoid, V) or automatic.
        const CORNERS = [["L", "L-Corner"], ["quad", "Quad Corner"], ["trapezoid", "Trapezoid Corner"], ["V", "V-Corner"], ["auto", "Automatic"]];
        for (const cw of this.data?.model ?? []) {
            if (cw.category !== "curtainwall" || (cw.id !== this.hover && !chosen.includes(cw.id)))
                continue;
            for (const c of cw.cw_corners ?? []) {
                const key = `cw:${[cw.id, c.other].sort().join(":")}:${c.point.map((v) => v.toFixed(3)).join(",")}`;
                if (seen.has(key))
                    continue;
                seen.add(key);
                const [x, y] = this.toScreen(c.point);
                const active = this.openedJoin?.wall === cw.id && this.openedJoin.other === c.other && this.openedJoin.endpoint === c.endpoint;
                const icon = h("button", { type: "button", class: "junction-button", text: "⌐", attrs: {
                        title: `Curtain-wall corner: ${c.type} at ${c.angle.toFixed(0)}°. Choose L, Quad, Trapezoid or V.`,
                        "aria-label": `Edit curtain wall corner at ${c.endpoint}`, "aria-expanded": active ? "true" : "false", "data-focus-key": key
                    },
                    on: { click: (e) => { e.stopPropagation(); this.openedJoin = active ? null : { wall: cw.id, other: c.other, endpoint: c.endpoint }; this.draw(); } } });
                icon.style.left = `${Math.max(16, Math.min(this.width - 16, x + 21))}px`;
                icon.style.top = `${Math.max(16, Math.min(this.height - 16, y - 21))}px`;
                this.junctionControls.appendChild(icon);
                if (!active)
                    continue;
                const menu = h("div", { class: "junction-menu", attrs: { role: "group", "aria-label": "Curtain wall corner type" } });
                for (const [type, label] of CORNERS) {
                    const selected = c.type === type;
                    menu.appendChild(h("button", { type: "button", class: `junction-option${selected ? " active" : ""}`, text: label,
                        attrs: { "aria-pressed": selected ? "true" : "false", "data-focus-key": `${key}:${type}` },
                        on: { click: (e) => {
                                e.stopPropagation();
                                void (async () => {
                                    const changed = await this.store.run("model.set_curtainwall_corner", { id: cw.id, end: c.endpoint, type });
                                    if (changed) {
                                        this.openedJoin = null;
                                        this.draw();
                                    }
                                })();
                            }, keydown: (e) => { if (e.key === "Escape") {
                                e.preventDefault();
                                e.stopPropagation();
                                this.openedJoin = null;
                                this.draw();
                            } } } }));
                }
                menu.appendChild(h("button", { type: "button", class: "junction-option", text: "Sizes…", on: { click: (e) => { e.stopPropagation(); this.openedJoin = null; void cornerDialog(this.store, cw.id, c.endpoint); } } }));
                menu.style.left = `${Math.max(6, Math.min(this.width - 238, x + 18))}px`;
                menu.style.top = `${Math.max(6, Math.min(this.height - 180, y - 14))}px`;
                this.junctionControls.appendChild(menu);
            }
        }
        if (focused) {
            const next = [...this.junctionControls.querySelectorAll("[data-focus-key]")].find((node) => node.getAttribute("data-focus-key") === focused);
            next?.focus({ preventScroll: true });
        }
    }
    /** The wall options strip shows while the wall tool is active, with the values the 3D view's wall tool uses too. */
    syncWallHud() {
        const dimensioning = this.store.tool === "dimension";
        if (this.dimHud.hidden === dimensioning)
            this.dimHud.hidden = !dimensioning;
        for (const [tool, hud] of this.formHuds) {
            const on = this.store.tool === tool;
            if (hud.el.hidden === on) {
                hud.el.hidden = !on;
                if (on)
                    hud.sync();
            }
        }
        const show = this.store.tool === "wall";
        if (this.wallHud.hidden === !show)
            return;
        this.wallHud.hidden = !show;
        if (show) {
            this.wallFields.height.value = String(this.store.wallOptions.height);
            this.wallFields.thickness.value = String(this.store.wallOptions.thickness);
            this.wallFields.reference.value = this.store.wallOptions.reference;
            this.wallFields.offset.value = String(this.store.wallOptions.offset);
        }
    }
    mmPerUnit() { return MM_PER[this.store.unit]; }
    tracePolygon(poly) {
        poly.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
            this.ctx.lineTo(x, y);
        else
            this.ctx.moveTo(x, y); });
        this.ctx.closePath();
    }
    /** The handles on the selection (square for stretching, round for turning), the length of a selected wall, and the stem of the turn handle. */
    paintHandles(k) {
        this.lengthBox = null;
        const list = this.handles();
        if (!list.length)
            return;
        const ctx = this.ctx;
        ctx.setLineDash([]);
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = k.select;
        ctx.fillStyle = k.paper;
        for (const hd of list) {
            const [x, y] = this.toScreen(hd.at);
            ctx.beginPath();
            if (hd.shape === "square") {
                ctx.rect(x - 5, y - 5, 10, 10);
                ctx.fill();
                ctx.stroke();
                continue;
            }
            ctx.moveTo(x, y + TURN_OFFSET_PX - 8);
            ctx.lineTo(x, y + 8);
            ctx.stroke(); // the stem down to the selection
            ctx.beginPath();
            ctx.arc(x, y, 8, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
            ctx.beginPath();
            ctx.arc(x, y, 3.6, -Math.PI * 0.2, Math.PI * 1.3);
            ctx.stroke(); // a turning arrow
            ctx.beginPath();
            ctx.moveTo(x + 4, y - 5.6);
            ctx.lineTo(x + 4.6, y - 1.2);
            ctx.lineTo(x + 0.6, y - 3.6);
            ctx.stroke();
        }
        const ends = list.filter((x) => x.shape === "square");
        const wall = this.edit?.kind === "end" ? null : ends.length === 2 && !this.markSel ? this.data?.model.find((w) => w.axis && (w.category === "wall" || w.category === "grid" || w.category === "reference_line") && this.allSelectedIds()[0] === w.id) : undefined;
        if (wall?.axis && !this.edit)
            this.paintLength(wall.axis.a, wall.axis.b, wall.axis.thickness, wall.id, k, true);
        const placed = this.data?.model.find((w) => w.category === "wall" && w.reference && this.allSelectedIds().includes(w.id));
        if (placed?.reference && !this.edit)
            this.paintReference(placed.reference, k);
    }
    /** The line a selected wall was placed on, drawn as a dashed accent line with a small tag saying which it is ("near face", "centre", "far face", plus any offset). */
    paintReference(ref, k) {
        const ctx = this.ctx;
        ctx.save();
        ctx.strokeStyle = k.select;
        ctx.fillStyle = k.select;
        ctx.lineWidth = 1.5;
        ctx.setLineDash([2, 3]);
        ctx.beginPath();
        this.line(ref.a, ref.b);
        ctx.stroke();
        ctx.setLineDash([]);
        const [x, y] = this.toScreen([(ref.a[0] + ref.b[0]) / 2, (ref.a[1] + ref.b[1]) / 2]);
        const tag = `${ref.kind === "centre" ? "centre line" : `${ref.kind} face`}${ref.offset ? ` ${ref.offset > 0 ? "+" : ""}${Math.round(ref.offset)} mm` : ""}`;
        ctx.font = "11px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "bottom";
        ctx.fillText(tag, x, y - 4);
        ctx.restore();
    }
    /** The temporary dimension of a wall: its length, drawn beside it. A selected wall's can be clicked to type a new length. */
    paintLength(a, b, thickness, id, k, clickable) {
        const ctx = this.ctx;
        const [ax, ay] = this.toScreen(a), [bx, by] = this.toScreen(b);
        const len = Math.hypot(bx - ax, by - ay) || 1;
        const off = thickness * this.scale / 2 + 18;
        const nx = (-(by - ay) / len) * off, ny = ((bx - ax) / len) * off; // the dimension line runs beside the wall, off its face
        const mx = (ax + bx) / 2 + nx, my = (ay + by) / 2 + ny;
        const text = `${dist(a, b).toLocaleString(undefined, { maximumFractionDigits: 1 })} ${this.store.unit}`;
        ctx.font = `12px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`;
        const w = ctx.measureText(text).width + 12, hgt = 20;
        ctx.setLineDash([]);
        ctx.strokeStyle = k.select;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(ax, ay);
        ctx.lineTo(ax + nx, ay + ny);
        ctx.lineTo(bx + nx, by + ny);
        ctx.lineTo(bx, by);
        ctx.stroke();
        ctx.fillStyle = k.paper;
        ctx.fillRect(mx - w / 2, my - hgt / 2, w, hgt);
        ctx.strokeRect(mx - w / 2 + 0.5, my - hgt / 2 + 0.5, w, hgt);
        ctx.fillStyle = k.select;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(text, mx, my + 0.5);
        ctx.textAlign = "left";
        ctx.textBaseline = "alphabetic";
        if (clickable)
            this.lengthBox = { x: mx - w / 2, y: my - hgt / 2, w, h: hgt, id, a, b };
    }
    /** A floor's outline as a corner or edge drag would leave it: a corner goes where the pointer is; an edge slides along its own normal, so its neighbours keep their directions. */
    outlineAfter(ed) {
        const pts = ed.points, n = pts.length;
        if (ed.corner >= 0)
            return pts.map((q, i) => (i === ed.corner ? ed.now : q));
        const a = pts[ed.edge], b = pts[(ed.edge + 1) % n];
        const len = dist(a, b);
        if (len < 1e-9)
            return null;
        const nx = -(b[1] - a[1]) / len, ny = (b[0] - a[0]) / len;
        const d = (ed.now[0] - ed.from[0]) * nx + (ed.now[1] - ed.from[1]) * ny;
        return pts.map((q, i) => (i === ed.edge || i === (ed.edge + 1) % n ? [q[0] + nx * d, q[1] + ny * d] : q));
    }
    /** What a handle drag would leave behind if it were dropped now. */
    paintEditGhost(ed, k) {
        const ctx = this.ctx;
        ctx.save();
        ctx.setLineDash([6, 4]);
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = k.select;
        ctx.fillStyle = withAlpha(k.select, 0.14);
        if (ed.kind === "end") {
            const a = ed.end === "a" ? ed.now : ed.axis.a, b = ed.end === "b" ? ed.now : ed.axis.b;
            if (dist(a, b) > 1e-9) {
                ctx.beginPath();
                if (ed.axis.thickness > 0) {
                    this.tracePolygon(wallBand(a, b, ed.axis.thickness));
                    ctx.fill();
                }
                else
                    this.line(a, b); // a grid has no thickness: only its line
                ctx.stroke();
                this.paintLength(a, b, ed.axis.thickness, ed.id, k, false);
            }
        }
        else if (ed.kind === "outline") {
            const next = this.outlineAfter(ed);
            if (next) {
                ctx.beginPath();
                this.tracePolygon(next);
                ctx.fill();
                ctx.stroke();
            }
        }
        else if (ed.kind === "ridge") {
            const d = (ed.now[0] - ed.from[0]) * ed.across[0] + (ed.now[1] - ed.from[1]) * ed.across[1];
            const a = [ed.segment[0][0] + ed.across[0] * d, ed.segment[0][1] + ed.across[1] * d];
            const b = [ed.segment[1][0] + ed.across[0] * d, ed.segment[1][1] + ed.across[1] * d];
            ctx.beginPath();
            this.line(a, b);
            ctx.stroke();
            this.paintBadge(`Ridge ${((ed.offset + d) * (this.store.unit === "m" ? 1000 : this.store.unit === "cm" ? 10 : 1)).toFixed(0)} mm`, ed.now, k);
        }
        else if (ed.kind === "ridge_projection") {
            const at = [ed.now[0], ed.from[1]];
            ctx.beginPath();
            this.line(ed.from, at);
            ctx.stroke();
            const targetMm = ed.offsetMm + (ed.now[0] - ed.from[0]) * MM_PER[this.store.unit] / ed.transverseDot;
            this.paintBadge(`Ridge ${targetMm.toFixed(0)} mm (height fixed)`, at, k);
        }
        else if (ed.kind === "turn") {
            const angle = this.turnAngle(ed);
            for (const w of this.data?.model ?? [])
                if (ed.ids.includes(w.id)) {
                    ctx.beginPath();
                    this.tracePolygon(w.polygon.map((p) => rotateAbout(p, ed.centre, angle)));
                    ctx.fill();
                    ctx.stroke();
                }
            this.paintBadge(`${((angle * 180) / Math.PI).toFixed(0)}°`, ed.raw, k);
        }
        else {
            const ends = this.markEnds(ed);
            if (ends) {
                ctx.beginPath();
                this.line(ends[0], ends[1]);
                ctx.stroke();
            }
        }
        ctx.restore();
    }
    /** A small readout beside the pointer. */
    paintBadge(text, at, k) {
        const ctx = this.ctx;
        const [sx, sy] = this.toScreen(at);
        ctx.setLineDash([]);
        ctx.font = `12px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`;
        const w = ctx.measureText(text).width + 10;
        ctx.fillStyle = k.paper;
        ctx.fillRect(sx + 14, sy + 14, w, 20);
        ctx.strokeStyle = k.select;
        ctx.strokeRect(sx + 14.5, sy + 14.5, w, 20);
        ctx.fillStyle = k.ink;
        ctx.textBaseline = "middle";
        ctx.textAlign = "left";
        ctx.fillText(text, sx + 19, sy + 24.5);
        ctx.textBaseline = "alphabetic";
    }
    /** A section or an elevation: the level lines, then each element far to near (its surfaces cover what is behind, then its lines), then every cut on top. */
    paintProjection(pr, sel, k) {
        const ctx = this.ctx;
        const mmPerUnit = MM_PER[this.store.unit];
        ctx.lineJoin = "round";
        ctx.lineCap = "round";
        if (pr.bounds) {
            const pad = Math.max((pr.bounds[1][0] - pr.bounds[0][0]) * 0.05, 40 / this.scale);
            ctx.font = `12px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`;
            ctx.textAlign = "right";
            ctx.textBaseline = "bottom";
            for (const l of visibleLevels(pr, mmPerUnit)) {
                const [x0, y] = this.toScreen([pr.bounds[0][0] - pad, l.z]), [x1] = this.toScreen([pr.bounds[1][0] + pad, l.z]);
                ctx.strokeStyle = k.muted;
                ctx.lineWidth = 1;
                ctx.setLineDash([10, 5]);
                ctx.beginPath();
                ctx.moveTo(x0, y);
                ctx.lineTo(x1, y);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.fillStyle = k.muted;
                ctx.fillText(levelLabel(l.name, l.z, mmPerUnit), x0 - 6, y - 2);
            }
        }
        this.paintGridMarks(pr, k);
        const screen = (t) => { for (let i = 0; i < t.length; i += 2) {
            const [x, y] = this.toScreen([t[i] ?? 0, t[i + 1] ?? 0]);
            if (i === 0)
                ctx.moveTo(x, y);
            else
                ctx.lineTo(x, y);
        } };
        for (const item of pr.items) {
            const picked = sel.has(item.id), hot = item.id === this.hover;
            ctx.beginPath();
            for (const t of item.tris) {
                screen(t);
                ctx.closePath();
            }
            ctx.fillStyle = k.paper;
            ctx.fill("nonzero"); // opaque: this is what hides the elements behind it
            const alert = this.store.regulationHighlights.get(item.id);
            if (alert) {
                ctx.fillStyle = withAlpha(alertColor(alert), alertFillAlpha());
                ctx.fill("nonzero");
            }
            if (picked || hot) {
                ctx.fillStyle = withAlpha(picked ? k.select : k.hover, picked ? 0.22 : 0.12);
                ctx.fill("nonzero");
            }
            ctx.beginPath();
            for (const e of item.edges) {
                const [ax, ay] = this.toScreen([e[0] ?? 0, e[1] ?? 0]), [bx, by] = this.toScreen([e[2] ?? 0, e[3] ?? 0]);
                ctx.moveTo(ax, ay);
                ctx.lineTo(bx, by);
            }
            ctx.setLineDash(alert === "screening" ? [5, 3] : []);
            ctx.lineWidth = alert ? 2 : picked ? 2.2 : 1.1;
            ctx.strokeStyle = picked ? k.select : alert ? alertColor(alert) : k.ink;
            ctx.stroke();
            ctx.setLineDash([]);
            if (item.opening) { // opening direction: solid toward the viewer, dashed away from it, per panel
                for (const part of [item.opening, ...(item.opening.more ?? [])]) {
                    ctx.beginPath();
                    for (const l of part.lines) {
                        const [ax, ay] = this.toScreen([l[0] ?? 0, l[1] ?? 0]), [bx, by] = this.toScreen([l[2] ?? 0, l[3] ?? 0]);
                        ctx.moveTo(ax, ay);
                        ctx.lineTo(bx, by);
                    }
                    ctx.setLineDash(part.toward ? [] : [7, 5]);
                    ctx.lineWidth = 1;
                    ctx.stroke();
                    ctx.setLineDash([]);
                }
            }
        }
        for (const item of pr.items) {
            if (!item.cut.length)
                continue;
            const picked = sel.has(item.id);
            if (item.cut_material) {
                this.paintLayers(item, picked, k);
                continue;
            } // a foundation: each layer in its own material's hatch
            if (item.cut_hatches) { // a layered wall, floor or roof: each loop is a layer with its own hatch
                const ink = picked ? k.select : k.ink;
                item.cut.forEach((loop, n) => {
                    const hatch = item.cut_hatches?.[n] ?? null;
                    ctx.beginPath();
                    loop.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                        ctx.lineTo(x, y);
                    else
                        ctx.moveTo(x, y); });
                    ctx.closePath();
                    ctx.fillStyle = withAlpha(ink, cutWeight(item.category) * hatchFill(hatch));
                    ctx.fill();
                    ctx.lineWidth = picked ? 2.2 : 1.4;
                    ctx.strokeStyle = ink;
                    ctx.stroke();
                    if (hatch)
                        this.paintCutHatch([loop], hatch, ink);
                });
                continue;
            }
            ctx.beginPath();
            for (const loop of item.cut) {
                loop.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                    ctx.lineTo(x, y);
                else
                    ctx.moveTo(x, y); });
                ctx.closePath();
            }
            ctx.fillStyle = withAlpha(picked ? k.select : k.ink, cutWeight(item.category) * hatchFill(item.cut_hatch));
            ctx.fill("evenodd");
            const cutAlert = this.store.regulationHighlights.get(item.id);
            if (cutAlert) {
                ctx.fillStyle = withAlpha(alertColor(cutAlert), alertFillAlpha());
                ctx.fill("evenodd");
            }
            ctx.lineWidth = picked ? 2.5 : 1.8;
            ctx.strokeStyle = picked ? k.select : k.ink;
            ctx.stroke();
            if (item.cut_hatch)
                this.paintCutHatch(item.cut, item.cut_hatch, picked ? k.select : k.ink);
        }
        for (const d of pr.reference_datums ?? []) {
            ctx.strokeStyle = sel.has(d.id) ? k.select : "#148949";
            ctx.setLineDash([]);
            ctx.beginPath();
            for (const [a, b] of d.segments)
                this.line(a, b);
            ctx.stroke();
        }
    }
    /** A cut's hatch, drawn in screen units so its spacing reads the same at any zoom (the pattern's spacing on paper at about 4 px per mm). */
    paintCutHatch(loops, hatch, color) {
        if (hatch.kind === "none" || hatch.kind === "solid")
            return;
        const ctx = this.ctx;
        const screen = loops.map((l) => l.map((p) => this.toScreen(p)));
        const d = patternPath(screen, hatch, Math.max(4, hatch.spacing_mm * 4), true);
        if (!d)
            return;
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = 0.8;
        ctx.setLineDash([]);
        ctx.stroke(new Path2D(d));
        ctx.restore();
    }
    /** The grids a section or elevation meets: a dashed vertical line across the picture with its bubble above. */
    paintGridMarks(pr, k) {
        if (!pr.bounds || !pr.grid_marks?.length)
            return;
        const ctx = this.ctx;
        const pad = Math.max((pr.bounds[1][1] - pr.bounds[0][1]) * 0.08, 30 / this.scale);
        const r = 11;
        ctx.font = `bold 12px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        for (const g of pr.grid_marks) {
            const [x, y0] = this.toScreen([g.x, pr.bounds[0][1] - pad]), [, y1] = this.toScreen([g.x, pr.bounds[1][1] + pad]);
            ctx.strokeStyle = k.muted;
            ctx.lineWidth = 1;
            ctx.setLineDash([16, 4, 2, 4]);
            ctx.beginPath();
            ctx.moveTo(x, y0);
            ctx.lineTo(x, y1 - r * 2);
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.fillStyle = k.paper;
            ctx.beginPath();
            ctx.arc(x, y1 - r, r, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
            ctx.fillStyle = k.ink;
            ctx.fillText(g.name, x, y1 - r + 0.5);
        }
        ctx.textAlign = "left";
        ctx.textBaseline = "alphabetic";
    }
    /** The cut of a build-up (a foundation): every loop is one layer, tinted and hatched by its material, outlined on top. */
    paintLayers(item, picked, k) {
        const ctx = this.ctx;
        const ink = picked ? k.select : k.ink;
        item.cut.forEach((loop, n) => {
            const style = cutStyle(item.cut_material?.[n] ?? "Concrete");
            const path = () => { ctx.beginPath(); loop.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                ctx.lineTo(x, y);
            else
                ctx.moveTo(x, y); }); ctx.closePath(); };
            path();
            ctx.fillStyle = withAlpha(ink, style.alpha);
            ctx.fill();
            const xs = loop.map((p) => this.toScreen(p)[0]), ys = loop.map((p) => this.toScreen(p)[1]);
            const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
            if (style.hatch !== "none" && x1 - x0 > 2 && y1 - y0 > 2) {
                ctx.save();
                path();
                ctx.clip();
                ctx.beginPath();
                ctx.lineWidth = 0.8;
                ctx.strokeStyle = ink;
                ctx.setLineDash([]);
                const step = 8;
                if (style.hatch === "dots") {
                    for (let y = Math.floor(y0 / step) * step; y < y1; y += step)
                        for (let x = Math.floor(x0 / step) * step + ((Math.round(y / step) % 2) * step) / 2; x < x1; x += step) {
                            ctx.moveTo(x + 1, y);
                            ctx.arc(x, y, 1, 0, Math.PI * 2);
                        }
                    ctx.fillStyle = ink;
                    ctx.fill();
                }
                else {
                    for (let t = -(y1 - y0); t < x1 - x0; t += step) {
                        ctx.moveTo(x0 + t, y1);
                        ctx.lineTo(x0 + t + (y1 - y0), y0);
                    }
                    if (style.hatch === "cross")
                        for (let t = 0; t < x1 - x0 + (y1 - y0); t += step) {
                            ctx.moveTo(x0 + t, y1);
                            ctx.lineTo(x0 + t - (y1 - y0), y0);
                        }
                    ctx.stroke();
                }
                ctx.restore();
            }
            path();
            ctx.lineWidth = picked ? 2.5 : 1.6;
            ctx.strokeStyle = ink;
            ctx.stroke();
        });
    }
    /** The cut lines of the sections, on a plan: a dash-dot line, an arrowhead at each end showing which way it looks, and a lettered bubble. */
    paintSectionMarks(k) {
        const marks = (this.data?.section_marks ?? []).map((m) => {
            const ed = this.edit;
            if (ed?.kind !== "mark" || ed.id !== m.id || !ed.moved)
                return m;
            const ends = this.markEnds(ed);
            if (!ends)
                return m;
            const len = dist(ends[0], ends[1]) || 1;
            return { ...m, a: ends[0], b: ends[1], look: [-(ends[1][1] - ends[0][1]) / len, (ends[1][0] - ends[0][0]) / len] }; // it looks to the left of the line
        });
        if (!marks.length)
            return;
        const ctx = this.ctx;
        ctx.font = `bold 12px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        for (const m of marks) {
            const color = m.id === this.hoverMark || m.id === this.markSel ? k.select : k.ink;
            ctx.strokeStyle = color;
            ctx.fillStyle = color;
            ctx.lineWidth = m.id === this.markSel ? 2 : 1.2;
            ctx.setLineDash([14, 4, 2, 4]);
            ctx.beginPath();
            this.line(m.a, m.b);
            ctx.stroke();
            ctx.setLineDash([]);
            for (const a of markArrows(m, 26 / this.scale)) {
                const [fx, fy] = this.toScreen(a.from), [tx, ty] = this.toScreen(a.tip), [lx, ly] = this.toScreen(a.left), [rx, ry] = this.toScreen(a.right);
                ctx.lineWidth = 1.4;
                ctx.beginPath();
                ctx.moveTo(fx, fy);
                ctx.lineTo(tx, ty);
                ctx.moveTo(lx, ly);
                ctx.lineTo(tx, ty);
                ctx.lineTo(rx, ry);
                ctx.stroke();
            }
            const r = 11;
            for (const base of [m.a, m.b]) {
                const [bx, by] = this.toScreen(base);
                const cx = bx - m.look[0] * r * 1.2, cy = by + m.look[1] * r * 1.2; // behind the end, the opposite way to the arrow (screen y points down)
                ctx.fillStyle = k.paper;
                ctx.lineWidth = 1.2;
                ctx.beginPath();
                ctx.arc(cx, cy, r, 0, Math.PI * 2);
                ctx.fill();
                ctx.stroke();
                ctx.fillStyle = color;
                ctx.fillText(markLabel(m.name), cx, cy + 0.5);
            }
        }
    }
    /** The world grid: lines at whole multiples of the spacing from the origin (every fifth major), then the two axes through the origin on top, X (y = 0) in red and Y (x = 0)
     *  in green as in 3ds Max. The lines are indexed, not summed, so panning a long way adds no error, and the axes stay on world zero however the view moves or zooms. */
    paintGrid(k) {
        const ctx = this.ctx;
        const g = this.grid();
        const key = `${g.display}|${g.snap}|${g.auto}|${g.collapsed}`;
        if (key !== this.gridKey) {
            this.gridKey = key;
            this.onGrid?.(g);
        }
        const lo = this.toWorld(0, this.height), hi = this.toWorld(this.width, 0);
        ctx.lineWidth = 1;
        ctx.setLineDash([]);
        for (const [axis, from, to] of [[0, lo[0], hi[0]], [1, lo[1], hi[1]]]) {
            if (!this.store.showGrid)
                break; // a hidden grid keeps its axes: the world zero stays marked
            for (const line of gridLines(from, to, g.display)) {
                if (line.kind === "axis")
                    continue;
                ctx.strokeStyle = line.kind === "major" ? k.gridMajor : k.grid;
                ctx.beginPath();
                if (axis === 0) {
                    const x = Math.round(this.toScreen([line.value, 0])[0]) + 0.5;
                    ctx.moveTo(x, 0);
                    ctx.lineTo(x, this.height);
                }
                else {
                    const y = Math.round(this.toScreen([0, line.value])[1]) + 0.5;
                    ctx.moveTo(0, y);
                    ctx.lineTo(this.width, y);
                }
                ctx.stroke();
            }
        }
        this.paintAxes(k);
    }
    /** The X and Y axes and the origin. An axis that is out of view is hinted at the edge it lies beyond, so the view never loses its bearings. */
    paintAxes(k) {
        const ctx = this.ctx;
        const [ox, oy] = this.toScreen([0, 0]);
        const inX = ox >= 0 && ox <= this.width, inY = oy >= 0 && oy <= this.height;
        ctx.save();
        ctx.lineWidth = 1.5;
        ctx.setLineDash([]);
        ctx.font = "600 11px system-ui, sans-serif";
        ctx.textBaseline = "middle";
        if (inY) {
            const y = Math.round(oy) + 0.5;
            ctx.strokeStyle = k.axisX;
            ctx.beginPath();
            ctx.moveTo(0, y);
            ctx.lineTo(this.width, y);
            ctx.stroke();
            ctx.fillStyle = k.axisX;
            ctx.textAlign = "right";
            ctx.fillText("X", this.width - 8, Math.min(Math.max(y - 9, 10), this.height - 6));
        }
        else {
            ctx.fillStyle = k.axisX;
            ctx.textAlign = "right";
            ctx.fillText(oy < 0 ? "▲ X axis" : "▼ X axis", this.width - 8, oy < 0 ? 10 : this.height - 8);
        }
        if (inX) {
            const x = Math.round(ox) + 0.5;
            ctx.strokeStyle = k.axisY;
            ctx.beginPath();
            ctx.moveTo(x, 0);
            ctx.lineTo(x, this.height);
            ctx.stroke();
            ctx.fillStyle = k.axisY;
            ctx.textAlign = "left";
            ctx.fillText("Y", Math.min(Math.max(x + 7, 4), this.width - 12), 10);
        }
        else {
            ctx.fillStyle = k.axisY;
            ctx.textAlign = ox < 0 ? "left" : "right";
            ctx.fillText(ox < 0 ? "◀ Y axis" : "Y axis ▶", ox < 0 ? 6 : this.width - 6, this.height / 2);
        }
        if (inX && inY) {
            ctx.fillStyle = k.paper;
            ctx.strokeStyle = k.ink;
            ctx.lineWidth = 1.2;
            ctx.beginPath();
            ctx.arc(ox, oy, 3.5, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
        } // the origin
        ctx.restore();
    }
    /** One model element as the plan shows it: walls solid, floors a light tint, beams dashed, doors with their swing, windows with a glazing line. */
    paintItem(w, color, selected, k) {
        const ctx = this.ctx;
        const trace = () => {
            ctx.beginPath();
            for (const ring of [w.polygon, ...(w.holes ?? [])]) {
                ring.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                    ctx.lineTo(x, y);
                else
                    ctx.moveTo(x, y); });
                ctx.closePath();
            }
        };
        ctx.lineJoin = "round";
        ctx.lineCap = "round";
        if (w.category === "wall" && w.cut === false) { // within the view range but not reached by the cut plane: seen below it, outlined and unhatched
            trace();
            ctx.setLineDash([7, 4]);
            ctx.lineWidth = selected ? 2.2 : 1.2;
            ctx.fillStyle = withAlpha(color, selected ? 0.22 : 0.07);
            ctx.fill();
            ctx.strokeStyle = color;
            ctx.stroke();
            ctx.setLineDash([]);
            return;
        }
        if (w.category === "wall") {
            this.paintWall(w.polygon, color, selected);
            if (w.bands?.length) { // a layered wall: every layer's band with its own hatch and edges
                for (const band of w.bands)
                    for (const poly of band.polygons) {
                        ctx.beginPath();
                        poly.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                            ctx.lineTo(x, y);
                        else
                            ctx.moveTo(x, y); });
                        ctx.closePath();
                        ctx.lineWidth = 1;
                        ctx.setLineDash([]);
                        ctx.strokeStyle = color;
                        ctx.stroke();
                        if (band.hatch)
                            this.paintCutHatch([poly], band.hatch, color);
                    }
            }
            else if (w.hatch)
                this.paintCutHatch([w.polygon], w.hatch, color);
            return;
        }
        ctx.lineWidth = selected ? 2.5 : 1.5;
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        if (w.category === "floor" || w.category === "roof") {
            trace();
            ctx.setLineDash([]);
            ctx.lineWidth = selected ? 2 : 1;
            ctx.fillStyle = withAlpha(color, selected ? 0.18 : 0.06);
            ctx.fill("evenodd");
            ctx.strokeStyle = selected ? color : withAlpha(k.muted, 0.9);
            ctx.stroke();
            if (w.ridge) {
                ctx.beginPath();
                this.line(w.ridge[0], w.ridge[1]);
                ctx.setLineDash([5, 3]);
                ctx.strokeStyle = selected ? k.select : color;
                ctx.stroke();
                ctx.setLineDash([]);
            }
            for (const poly of w.cut_polygons ?? []) {
                ctx.beginPath();
                poly.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                    ctx.lineTo(x, y);
                else
                    ctx.moveTo(x, y); });
                ctx.closePath();
                ctx.fillStyle = withAlpha(color, selected ? 0.35 : 0.2);
                ctx.fill();
                ctx.strokeStyle = color;
                ctx.stroke();
                if (w.hatch)
                    this.paintCutHatch([poly], w.hatch, color);
            }
            return;
        }
        if (w.category === "opening_profile") {
            // Each frame ring comes from a real horizontal SGEO intersection.
            for (const ring of w.cut_polygons ?? []) {
                ctx.beginPath();
                ring.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                    ctx.lineTo(x, y);
                else
                    ctx.moveTo(x, y); });
                ctx.closePath();
                ctx.setLineDash([]);
                ctx.fillStyle = withAlpha(color, selected ? 0.5 : 0.3);
                ctx.fill("evenodd");
                ctx.stroke();
            }
            return;
        }
        if (w.category === "foundation") { // below the cut plane, so drawn as hidden outline with a light tint
            trace();
            ctx.setLineDash([9, 4, 2, 4]);
            ctx.lineWidth = selected ? 2.2 : 1.2;
            ctx.fillStyle = withAlpha(color, selected ? 0.22 : 0.07);
            ctx.fill("evenodd");
            ctx.stroke();
            ctx.setLineDash([]);
            return;
        }
        if (w.category === "extrusion" || w.category === "sweep") {
            trace();
            ctx.setLineDash([]);
            ctx.fillStyle = withAlpha(color, selected ? 0.5 : 0.32);
            ctx.fill("evenodd");
            ctx.stroke();
            if (w.path && w.path.length > 1) { // the path a sweep follows
                ctx.beginPath();
                w.path.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                    ctx.lineTo(x, y);
                else
                    ctx.moveTo(x, y); });
                if (w.closed)
                    ctx.closePath();
                ctx.setLineDash([2, 4]);
                ctx.lineWidth = 1;
                ctx.stroke();
                ctx.setLineDash([]);
            }
            return;
        }
        if (w.category === "void") {
            trace();
            ctx.setLineDash(w.off ? [2, 4] : [7, 4]);
            ctx.fillStyle = withAlpha(color, selected ? 0.16 : 0.06);
            ctx.fill("evenodd");
            ctx.stroke();
            ctx.setLineDash([]);
            if (w.off)
                return; // cutting is off: outlined, not hatched
            const xs = w.polygon.map((p) => this.toScreen(p)[0]), ys = w.polygon.map((p) => this.toScreen(p)[1]);
            const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
            ctx.save();
            trace();
            ctx.clip(); // hatched, as a cut-out is drawn
            ctx.beginPath();
            for (let t = -(y1 - y0); t < x1 - x0; t += 9) {
                ctx.moveTo(x0 + t, y1);
                ctx.lineTo(x0 + t + (y1 - y0), y0);
            }
            ctx.lineWidth = 0.8;
            ctx.stroke();
            ctx.restore();
            return;
        }
        if (w.category === "room") {
            this.paintRoom(w, trace, color, selected, k);
            return;
        }
        if (w.category === "stair") {
            this.paintStair(w, trace, color, selected, k);
            return;
        }
        if (w.category === "reference_arc" || w.category === "reference_polyline") {
            ctx.strokeStyle = selected ? color : "#148949";
            ctx.setLineDash([]);
            ctx.beginPath();
            w.polygon.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                ctx.lineTo(x, y);
            else
                ctx.moveTo(x, y); });
            ctx.stroke();
            return;
        }
        if (w.category === "reference_line" && w.axis) {
            ctx.strokeStyle = selected ? color : "#148949";
            ctx.setLineDash([]);
            ctx.beginPath();
            this.line(w.axis.a, w.axis.b);
            ctx.stroke();
            return;
        }
        if (w.category === "grid") {
            this.paintGrid2(w, color, selected, k);
            return;
        }
        if (w.category === "curtainwall") {
            this.paintCurtainWall(w, color, selected, k);
            return;
        }
        if (w.category === "generic" && w.parts?.length) { // a mesh object (from Modeller): each solid piece outlined
            ctx.setLineDash([]);
            ctx.beginPath();
            for (const ring of w.parts) {
                ring.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                    ctx.lineTo(x, y);
                else
                    ctx.moveTo(x, y); });
                ctx.closePath();
            }
            ctx.fillStyle = withAlpha(color, selected ? 0.4 : 0.22);
            ctx.fill();
            ctx.stroke();
            return;
        }
        if (w.category === "generic") {
            trace();
            ctx.setLineDash([]);
            ctx.fillStyle = withAlpha(color, selected ? 0.4 : 0.22);
            ctx.fill();
            ctx.stroke();
            return;
        }
        if (w.category === "gutter") {
            trace();
            ctx.setLineDash([]);
            ctx.fillStyle = withAlpha(color, selected ? 0.45 : 0.25);
            ctx.fill();
            ctx.stroke();
            return;
        }
        if (w.category === "roof_window") { // the opening in the roof, crossed as a window in the roof plane is
            trace();
            ctx.setLineDash([]);
            ctx.fillStyle = withAlpha(color, selected ? 0.35 : 0.14);
            ctx.fill();
            ctx.stroke();
            const c = w.polygon;
            if (c.length === 4) {
                ctx.beginPath();
                this.line(c[0], c[2]);
                this.line(c[1], c[3]);
                ctx.stroke();
            }
            return;
        }
        if (w.category === "downpipe") { // a ring with a dot: a pipe seen end-on, filled where it is cut
            trace();
            ctx.setLineDash(w.cut === false ? (w.overhead ? [6, 3] : [2, 4]) : []);
            ctx.fillStyle = withAlpha(k.paper, 1);
            if (w.cut !== false)
                ctx.fill();
            ctx.stroke();
            ctx.setLineDash([]);
            if (w.cut === false)
                return;
            const xs = w.polygon.map((p) => this.toScreen(p)[0]), ys = w.polygon.map((p) => this.toScreen(p)[1]);
            const cx = (Math.min(...xs) + Math.max(...xs)) / 2, cy = (Math.min(...ys) + Math.max(...ys)) / 2;
            ctx.beginPath();
            ctx.arc(cx, cy, Math.max(1.5, (Math.max(...xs) - Math.min(...xs)) / 6), 0, Math.PI * 2);
            ctx.fillStyle = color;
            ctx.fill();
            return;
        }
        if (w.category === "column") {
            trace();
            ctx.setLineDash([]);
            ctx.fillStyle = withAlpha(color, selected ? 0.55 : 0.4);
            ctx.fill();
            ctx.stroke();
            const a = w.polygon[0], c = w.polygon[2];
            if (a && c) {
                ctx.beginPath();
                this.line(a, c);
                const b = w.polygon[1], d = w.polygon[3];
                if (b && d)
                    this.line(b, d);
                ctx.lineWidth = 1;
                ctx.stroke();
            } // the cross of a column in plan
            return;
        }
        if (w.category === "structural") {
            trace();
            ctx.setLineDash([8, 5]);
            ctx.stroke();
            ctx.setLineDash([]);
            return;
        }
        if (w.category === "drain") { // a grating: the outline with its bars
            trace();
            ctx.setLineDash([]);
            ctx.fillStyle = withAlpha(color, selected ? 0.35 : 0.15);
            ctx.fill();
            ctx.stroke();
            const xs = w.polygon.map((p) => this.toScreen(p)[0]), ys = w.polygon.map((p) => this.toScreen(p)[1]);
            const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
            ctx.save();
            trace();
            ctx.clip();
            ctx.beginPath();
            const across = x1 - x0 >= y1 - y0;
            for (let t = 4; t < (across ? x1 - x0 : y1 - y0); t += 5) {
                if (across) {
                    ctx.moveTo(x0 + t, y0);
                    ctx.lineTo(x0 + t, y1);
                }
                else {
                    ctx.moveTo(x0, y0 + t);
                    ctx.lineTo(x1, y0 + t);
                }
            }
            ctx.lineWidth = 0.6;
            ctx.stroke();
            ctx.restore();
            return;
        }
        if (w.category === "flashing") {
            trace();
            ctx.setLineDash([]);
            ctx.fillStyle = withAlpha(color, selected ? 0.5 : 0.3);
            ctx.fill();
            ctx.stroke();
            return;
        }
        ctx.setLineDash([]);
        const poly = w.polygon;
        const edge = (i, j) => { const a = poly[i], b = poly[j]; if (a && b)
            this.line(a, b); };
        if ((w.category === "window" || w.category === "door") && w.cut === false) {
            // The wall is uncut at this elevation. Show an in-range opening as a
            // projected outline, without erasing the continuous wall behind it.
            trace();
            ctx.setLineDash(w.overhead ? [6, 3] : [2, 4]);
            ctx.lineWidth = 1;
            ctx.stroke();
            ctx.setLineDash([]);
            return;
        }
        if (w.category === "window" && w.symbol?.a && w.symbol.b) {
            trace();
            ctx.fillStyle = withAlpha(k.paper, 1);
            ctx.fill();
            ctx.stroke();
            ctx.beginPath();
            this.line(w.symbol.a, w.symbol.b);
            ctx.stroke();
            this.paintSwing(w.symbol); // a casement shows its sash and swing, a fixed window has none
            this.paintShapes(w.symbol); // a tilt, awning or hopper's open footprint, a sliding sash with its track and arrow
            return;
        }
        if (w.category === "door") {
            ctx.fillStyle = withAlpha(k.paper, 1);
            trace();
            ctx.fill(); // clear the wall behind the opening
            ctx.beginPath();
            edge(3, 0);
            edge(1, 2);
            ctx.stroke(); // the jambs
            this.paintSwing(w.symbol);
            this.paintShapes(w.symbol); // the leaves themselves, a sliding door's track and arrow
        }
    }
    /** A curtain wall in plan: the exact cut of every member, panel and leaf at the cut plane, each hatched as its own material (the project's hatch assignment), and the
     *  swing or sliding notation of each door field. Out of the cut plane only its footprint shows, dashed. */
    paintCurtainWall(w, color, selected, k) {
        const ctx = this.ctx;
        const ink = selected ? k.select : color;
        const ring = (loop) => { ctx.beginPath(); loop.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
            ctx.lineTo(x, y);
        else
            ctx.moveTo(x, y); }); ctx.closePath(); };
        const loops = w.cut_polygons ?? [];
        if (!loops.length) {
            ring(w.polygon);
            ctx.setLineDash([6, 3]);
            ctx.lineWidth = selected ? 2 : 1;
            ctx.strokeStyle = ink;
            ctx.stroke();
            ctx.setLineDash([]);
        }
        loops.forEach((loop, n) => {
            const glass = w.cut_materials?.[n] === "Glass";
            const hatch = w.cut_hatches?.[n] ?? null;
            ring(loop);
            ctx.setLineDash([]);
            ctx.fillStyle = glass ? withAlpha(k.paper, 1) : withAlpha(ink, hatch?.kind === "solid" ? 0.9 : 0.18);
            ctx.fill();
            ctx.lineWidth = glass ? (selected ? 1.6 : 1) : (selected ? 2.2 : 1.4);
            ctx.strokeStyle = ink;
            ctx.stroke();
            if (hatch)
                this.paintCutHatch([loop], hatch, ink);
        });
        for (const sym of w.symbols ?? []) {
            this.ctx.strokeStyle = ink;
            this.ctx.lineWidth = 1;
            this.paintSwing(sym);
            this.paintShapes(sym);
        }
    }
    polyPath(pts, close) {
        const ctx = this.ctx;
        ctx.beginPath();
        pts.forEach((q, i) => { const [x, y] = this.toScreen(q); if (i)
            ctx.lineTo(x, y);
        else
            ctx.moveTo(x, y); });
        if (close)
            ctx.closePath();
    }
    /** A door's leaves in plan: closed-leaf rectangles, an open sliding leaf and its pocket dashed, the track dash-dot, and the arrow of its travel. */
    paintShapes(s) {
        const ctx = this.ctx;
        for (const sh of s?.shapes ?? []) {
            ctx.save();
            ctx.setLineDash(sh.dash ? (sh.role === "track" ? [10, 3, 2, 3] : [5, 4]) : []);
            ctx.lineWidth = 1;
            this.polyPath(sh.p, sh.t === "poly");
            ctx.stroke();
            if (sh.t === "arrow" && sh.p.length === 2) {
                const [a, b] = sh.p;
                const [ax, ay] = this.toScreen(a), [bx, by] = this.toScreen(b);
                const ang = Math.atan2(by - ay, bx - ax), len = Math.max(5, Math.hypot(bx - ax, by - ay) * 0.18);
                ctx.beginPath();
                for (const k of [-0.45, 0.45]) {
                    ctx.moveTo(bx, by);
                    ctx.lineTo(bx - len * Math.cos(ang + k), by - len * Math.sin(ang + k));
                }
                ctx.stroke();
            }
            ctx.restore();
        }
    }
    /** The opening direction of a door or casement on a plan: the open leaf and the arc it sweeps. Absent when the view hides it. */
    paintSwing(s) {
        if (!(s?.hinge && s.leaf_end && s.radius !== undefined && s.start_angle !== undefined && s.end_angle !== undefined))
            return;
        const ctx = this.ctx;
        for (const l of [{ hinge: s.hinge, leaf_end: s.leaf_end, radius: s.radius, start_angle: s.start_angle, end_angle: s.end_angle, poly: s.poly }, ...(s.more ?? [])]) { // one leaf per swinging panel
            if (l.poly && l.poly.length >= 3)
                this.polyPath(l.poly, true);
            else {
                ctx.beginPath();
                this.line(l.hinge, l.leaf_end);
            }
            ctx.stroke(); // the open leaf, as the thin rectangle it is
            const [cx, cy] = this.toScreen(l.hinge);
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.arc(cx, cy, l.radius * this.scale, -l.end_angle, -l.start_angle, false);
            ctx.stroke(); // its swing
        }
    }
    /** A room in plan: a light tint inside its outline and, at its centre, its name, number and the area the outline gives. */
    paintRoom(w, trace, color, selected, k) {
        const ctx = this.ctx;
        trace();
        ctx.setLineDash([2, 4]);
        ctx.lineWidth = selected ? 2 : 1;
        ctx.fillStyle = withAlpha(color, selected ? 0.16 : 0.05);
        ctx.fill();
        ctx.strokeStyle = selected ? color : withAlpha(k.muted, 0.9);
        ctx.stroke();
        ctx.setLineDash([]);
        const label = w.label;
        if (!label || !("number" in label))
            return;
        const [x, y] = this.toScreen(label.at);
        const font = getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif";
        ctx.fillStyle = selected ? color : k.ink;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.font = `bold 13px ${font}`;
        ctx.fillText(label.name, x, y - 9);
        if (label.valid === false || label.area_m2 === null || !Number.isFinite(label.area_m2)) {
            ctx.fillStyle = selected ? color : k.accent;
            ctx.font = `bold 12px ${font}`;
            ctx.fillText(`${label.number} · Check room boundary`, x, y + 8);
        }
        else {
            ctx.font = `12px ${font}`;
            ctx.fillText(`${label.number} · ${label.area_m2.toLocaleString(undefined, { maximumFractionDigits: 2 })} m²`, x, y + 8);
            if (label.volume_m3 !== undefined && label.volume_m3 !== null && Number.isFinite(label.volume_m3))
                ctx.fillText(`${label.volume_m3.toLocaleString(undefined, { maximumFractionDigits: 2 })} m³`, x, y + 22);
        }
        ctx.textAlign = "left";
        ctx.textBaseline = "alphabetic";
    }
    /** A stair in plan: its outline, a line across every tread, and an arrow along its run labelled UP (the direction of climbing). */
    paintStair(w, trace, color, selected, k) {
        const ctx = this.ctx;
        trace();
        ctx.setLineDash([]);
        ctx.lineWidth = selected ? 2.5 : 1.5;
        ctx.fillStyle = withAlpha(color, selected ? 0.16 : 0.05);
        ctx.fill();
        ctx.stroke();
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (const [a, b] of w.lines ?? [])
            this.line(a, b);
        ctx.stroke();
        const arrow = w.arrow;
        if (!arrow)
            return;
        const [fx, fy] = this.toScreen(arrow.from), [tx, ty] = this.toScreen(arrow.to);
        const angle = Math.atan2(ty - fy, tx - fx), head = 9;
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.moveTo(fx, fy);
        ctx.lineTo(tx, ty);
        ctx.moveTo(tx - head * Math.cos(angle - 0.45), ty - head * Math.sin(angle - 0.45));
        ctx.lineTo(tx, ty);
        ctx.lineTo(tx - head * Math.cos(angle + 0.45), ty - head * Math.sin(angle + 0.45));
        ctx.stroke();
        ctx.fillStyle = selected ? color : k.ink;
        ctx.font = `bold 11px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "bottom";
        ctx.fillText(arrow.label, (fx + tx) / 2, (fy + ty) / 2 - 4);
        ctx.textAlign = "left";
        ctx.textBaseline = "alphabetic";
    }
    /** A grid line: a long dash-dot line with a lettered bubble at its start. (Named apart from the background grid.) */
    paintGrid2(w, color, selected, k) {
        const ctx = this.ctx;
        const [a, b] = w.polygon;
        if (!a || !b)
            return;
        ctx.setLineDash([16, 4, 2, 4]);
        ctx.lineWidth = selected ? 2 : 1.2;
        ctx.beginPath();
        this.line(a, b);
        ctx.stroke();
        ctx.setLineDash([]);
        const label = w.label;
        if (!label || !("radius" in label))
            return;
        const r = Math.max(10, label.radius * this.scale);
        for (const end of label.bubbles ?? ["start"]) {
            const [from, to] = end === "start" ? [a, b] : [b, a];
            const dx = from[0] - to[0], dy = from[1] - to[1], len = Math.hypot(dx, dy) || 1;
            const [bx, by] = this.toScreen(from);
            const cx = bx + (dx / len) * r, cy = by - (dy / len) * r; // beyond the end, away from the line (screen y points down)
            ctx.fillStyle = k.paper;
            ctx.lineWidth = selected ? 2 : 1.2;
            ctx.beginPath();
            ctx.arc(cx, cy, r, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
            ctx.fillStyle = selected ? color : k.ink;
            ctx.font = `bold ${Math.round(r * 1.05)}px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText(label.name, cx, cy + 0.5);
            ctx.textAlign = "left";
            ctx.textBaseline = "alphabetic";
        }
    }
    /** A model wall as seen in plan: its footprint, filled lightly so it reads as solid and is clearly the model's, not a drawn line. */
    paintWall(poly, color, selected) {
        const ctx = this.ctx;
        ctx.beginPath();
        poly.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
            ctx.lineTo(x, y);
        else
            ctx.moveTo(x, y); });
        ctx.closePath();
        ctx.setLineDash([]);
        ctx.lineWidth = selected ? 2.5 : 1.5;
        ctx.strokeStyle = color;
        ctx.fillStyle = withAlpha(color, selected ? 0.35 : 0.22);
        ctx.fill();
        ctx.stroke();
    }
    line(a, b) {
        const [x1, y1] = this.toScreen(a), [x2, y2] = this.toScreen(b);
        this.ctx.moveTo(x1, y1);
        this.ctx.lineTo(x2, y2);
    }
    paintEntity(e, color, width) {
        const ctx = this.ctx;
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.lineWidth = width;
        ctx.setLineDash([]);
        ctx.lineJoin = "round";
        ctx.lineCap = "round";
        const g = e.geometry;
        if (e.kind === "circle" && Array.isArray(g["center"]) && typeof g["radius"] === "number") {
            const [cx, cy] = this.toScreen(g["center"]);
            ctx.beginPath();
            ctx.arc(cx, cy, g["radius"] * this.scale, 0, Math.PI * 2);
            ctx.stroke();
            return;
        }
        if (e.kind === "arc" && Array.isArray(g["center"]) && typeof g["radius"] === "number" && typeof g["start_angle"] === "number" && typeof g["end_angle"] === "number") {
            const [cx, cy] = this.toScreen(g["center"]);
            let end = g["end_angle"];
            while (end < g["start_angle"])
                end += Math.PI * 2;
            ctx.beginPath();
            ctx.arc(cx, cy, g["radius"] * this.scale, -end, -g["start_angle"], false);
            ctx.stroke();
            return;
        }
        if (e.kind === "hatch") {
            this.paintHatch(e, color, width);
            return;
        }
        const box = textBox(e);
        if (box) {
            const px = box.height * this.scale;
            if (px < 3)
                return;
            const [x, y] = this.toScreen(box.origin);
            ctx.font = `${px}px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`;
            ctx.textBaseline = "alphabetic";
            ctx.textAlign = "left";
            ctx.fillText(String(g["text"] ?? ""), x, y);
            return;
        }
        ctx.beginPath();
        for (const [a, b] of segments(e))
            this.line(a, b);
        ctx.stroke();
        if (e.kind === "dimension" && e.text)
            this.paintDimensionText(e, color);
    }
    /** A hatch: a light solid fill, or its strokes (computed by the server) in a thin line. */
    paintHatch(e, color, width) {
        const ctx = this.ctx;
        if (e.geometry["pattern"] === "solid") {
            ctx.beginPath();
            for (const loop of hatchLoops(e)) {
                loop.forEach((p, i) => { const [x, y] = this.toScreen(p); if (i)
                    ctx.lineTo(x, y);
                else
                    ctx.moveTo(x, y); });
                ctx.closePath();
            }
            ctx.fillStyle = withAlpha(color, 0.3);
            ctx.fill("evenodd");
            return;
        }
        ctx.lineWidth = Math.min(width, 1);
        ctx.beginPath();
        for (const s of e.strokes ?? []) {
            const [a, b] = s;
            if (a && b)
                this.line(a, b);
        }
        ctx.stroke();
    }
    /** Square handles on the selected entity, and the entity as it would be if the grip being dragged were dropped now. */
    paintGrips(k) {
        const handles = this.currentGrips();
        if (!handles)
            return;
        const ctx = this.ctx;
        if (this.grip?.moved) {
            const e = this.entities().find((en) => en.id === this.grip?.id);
            if (e) {
                const grip = this.grip.list[this.grip.index];
                const preview = grip.preview?.(this.grip.now) ?? { ...e, geometry: { ...e.geometry, ...grip.geometry(this.grip.now) } };
                ctx.save();
                ctx.setLineDash([6, 4]);
                this.paintEntity(preview, k.select, 1.5);
                const chain = e.kind === "dimension" ? e.dim?.chain : null, shift = grip.delta?.(this.grip.now);
                if (chain && shift !== undefined) { // the whole chain's line moves with the one that is dragged
                    for (const other of this.entities())
                        if (other.id !== e.id && other.kind === "dimension" && other.dim?.chain === chain)
                            this.paintEntity(shiftedDimension(other, shift), k.select, 1.5);
                }
                ctx.restore();
            }
        }
        ctx.setLineDash([]);
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = k.select;
        ctx.fillStyle = k.paper;
        handles.list.forEach((gr, i) => {
            const [x, y] = this.toScreen(this.grip && this.grip.index === i && this.grip.moved ? this.grip.now : gr.at);
            ctx.beginPath();
            ctx.rect(x - 4.5, y - 4.5, 9, 9);
            ctx.fill();
            ctx.stroke();
        });
    }
    paintDimensionText(e, color) {
        const mark = textAnchor(e.geometry);
        if (!mark)
            return;
        const [sx, sy] = this.toScreen(mark.at);
        const ctx = this.ctx;
        ctx.save();
        ctx.translate(sx, sy);
        let angle = -mark.angle;
        if (angle > Math.PI / 2 || angle < -Math.PI / 2)
            angle += Math.PI; // keep the figure readable, never upside down
        ctx.rotate(angle);
        ctx.fillStyle = color;
        ctx.font = `12px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "bottom";
        ctx.fillText(formatDimension(e.text ?? ""), 0, -3);
        ctx.restore();
    }
    /** The dimension whose figure is under this plan point (only dimensions the server describes, so a plain drawing dimension is left alone). */
    dimensionTextAt(world) {
        const [px, py] = this.toScreen(world);
        for (const e of this.entities()) {
            if (e.kind !== "dimension" || !e.dim || !this.visible(e))
                continue;
            const mark = textAnchor(e.geometry);
            if (!mark)
                continue;
            const [sx, sy] = this.toScreen(mark.at);
            const cos = Math.cos(mark.angle), sin = Math.sin(mark.angle);
            const dx = px - sx, dy = -(py - sy); // screen y runs down; the figure's own axes run along and across the dimension line
            const along = dx * cos + dy * sin, across = -dx * sin + dy * cos;
            const half = Math.max(24, (e.text ?? "").length * 4) + 6;
            if (Math.abs(along) <= half && Math.abs(across - 8) <= 14)
                return e;
        }
        return null;
    }
    /** Double-click a dimension's figure to type a new value: the model changes to match. True when a dimension was there. */
    openDimensionEditor(world) {
        const hit = this.dimensionTextAt(world);
        const mark = hit ? textAnchor(hit.geometry) : null;
        if (!hit || !hit.dim || !mark || !this.data)
            return false;
        const [sx, sy] = this.toScreen(mark.at);
        this.dimEditor.show(this.data.view.id, hit.id, this.store.unit, hit.dim.value, [sx, sy], hit.dim);
        return true;
    }
    /** Ask the server what a dimension point here could be tied to; the nearest is shown beside the pointer and Tab steps through the rest. */
    probeDimension(at) {
        const view = this.data?.view;
        if (!view || view.kind !== "plan" || !view.level_id) {
            this.dimProbe = null;
            return;
        }
        if (this.dimProbe && dist(this.dimProbe.at, at) < 1e-9)
            return;
        if (this.dimProbeTimer)
            clearTimeout(this.dimProbeTimer);
        const token = ++this.dimProbeSeq;
        this.dimProbeTimer = setTimeout(() => {
            void this.store.api.post("/dimension/probe", { view: view.id, point: at }).then((out) => {
                if (token !== this.dimProbeSeq || (this.store.tool !== "dimension" && !this.draggedReference()))
                    return; // the pointer has moved on
                this.dimProbe = { at, list: out.candidates, index: 0 };
                this.draw();
            }).catch(() => { if (token === this.dimProbeSeq)
                this.dimProbe = null; });
        }, 60);
    }
    /** Place the dimension (or chain) whose points have been picked, with its line through ``line``, and select it so its state shows in Properties. */
    async placeDimension(view, line) {
        const o = this.store.dimensionOptions, pts = this.pts, picks = this.dimPicks;
        if (pts.length < 2 || this.dimPlacing)
            return; // the picks are cleared only once the server answers: a second click or Enter must not place them twice
        this.dimPlacing = true;
        let out;
        try {
            out = o.chain && pts.length >= 3
                ? await this.store.run("dimension.chain", { drawing: view, points: pts, picks, dimline_point: line, orientation: o.orientation, overall: o.overall })
                : await this.store.run("draw.dimension", { drawing: view, p1: pts[0], p2: pts[1], dimline_point: line, orientation: o.orientation, picks: picks.slice(0, 2) });
        }
        finally {
            this.dimPlacing = false;
        }
        if (!out)
            return; // refused: the points stay so the person can adjust and try again
        this.pts = [];
        this.dimPicks = [];
        this.chainPlacing = false;
        this.dimProbe = null;
        const result = out.result;
        const id = result?.id ?? result?.segments?.[0];
        if (id)
            await this.store.select({ kind: "drawing", view, ids: [id] });
        this.updateHint();
        this.draw();
    }
    /** A dot on every reference of a dimension the server describes: filled when it follows the model, hollow when it is an independent point, crossed when its
     *  element is gone; a padlock on a locked dimension; and, on the selected one, a flag on the reference that stays still when it is edited. */
    paintDimensionMarks(k, sel) {
        const ctx = this.ctx;
        for (const e of this.entities()) {
            const info = e.dim;
            if (e.kind !== "dimension" || !info || !this.visible(e))
                continue;
            const points = [e.geometry["p1"], e.geometry["p2"]];
            ctx.save();
            ctx.setLineDash([]);
            ctx.lineWidth = 1.5;
            info.refs.forEach((ref, i) => {
                const q = points[i];
                if (!Array.isArray(q))
                    return;
                const [x, y] = this.toScreen(q);
                const kind = markerKind(ref);
                ctx.beginPath();
                if (kind === "associative") {
                    ctx.fillStyle = k.accent;
                    ctx.strokeStyle = k.paper;
                    ctx.arc(x, y, 3.5, 0, Math.PI * 2);
                    ctx.fill();
                    ctx.stroke();
                }
                else if (kind === "independent") {
                    ctx.fillStyle = k.paper;
                    ctx.strokeStyle = k.muted;
                    ctx.arc(x, y, 3.5, 0, Math.PI * 2);
                    ctx.fill();
                    ctx.stroke();
                }
                else {
                    ctx.strokeStyle = "#c0392b";
                    ctx.lineWidth = 2;
                    ctx.moveTo(x - 4, y - 4);
                    ctx.lineTo(x + 4, y + 4);
                    ctx.moveTo(x + 4, y - 4);
                    ctx.lineTo(x - 4, y + 4);
                    ctx.stroke();
                    ctx.lineWidth = 1.5;
                }
                if (sel.has(e.id) && info.stationary === i && (info.kind === "editable" || info.kind === "driving")) { // the reference that stays still: a small flag above it
                    ctx.beginPath();
                    ctx.fillStyle = k.select;
                    ctx.moveTo(x - 4, y - 12);
                    ctx.lineTo(x + 4, y - 12);
                    ctx.lineTo(x, y - 5);
                    ctx.closePath();
                    ctx.fill();
                }
            });
            const mark = info.locked || info.kind === "driving" ? textAnchor(e.geometry) : null;
            if (mark) {
                const [x, y] = this.toScreen(mark.at);
                ctx.fillStyle = k.ink;
                ctx.strokeStyle = k.ink;
                ctx.lineWidth = 1.4;
                ctx.fillRect(x + 16, y - 9, 8, 6);
                ctx.beginPath();
                ctx.arc(x + 20, y - 9, 3, Math.PI, 0);
                ctx.stroke();
            }
            ctx.restore();
        }
    }
    /** Where a dimension's witness grip is being dragged to, or null when none is. */
    draggedReference() {
        const g = this.grip;
        return g?.moved && g.list[g.index]?.reference ? g.now : null;
    }
    /** While a dimension point is being placed or dragged: what it would be tied to, beside the pointer. */
    paintDimensionProbe(k) {
        const probe = this.dimProbe, dragged = this.draggedReference();
        const at = dragged ?? (this.store.tool === "dimension" && !this.chainPlacing ? this.cursor : null);
        const c = probe && at && dist(probe.at, at) <= 1e-6 ? probe.list[probe.index] : undefined;
        if (!probe || !c) {
            this.canvas.removeAttribute("data-dim-snap");
            return;
        }
        const ctx = this.ctx;
        const [x, y] = this.toScreen(c.point);
        ctx.save();
        ctx.setLineDash([]);
        ctx.lineWidth = 2;
        ctx.strokeStyle = c.associative ? k.accent : k.muted;
        ctx.beginPath();
        ctx.arc(x, y, 7, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
        this.paintBadge(candidateHint(dragged ? [c] : probe.list, dragged ? 0 : probe.index), probe.at, k); // a drop takes the nearest: nothing to Tab through
        this.canvas.setAttribute("data-dim-snap", candidateHint([c], 0));
    }
    /** The rubber band for the active tool: what the next click would create. */
    paintPreview(k) {
        const ctx = this.ctx;
        const tool = this.store.tool;
        const p = this.cursor;
        if (!p || this.pts.length === 0 || tool === "select")
            return;
        ctx.strokeStyle = k.select;
        ctx.fillStyle = k.select;
        ctx.lineWidth = 1.5;
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        const first = this.pts[0];
        if (tool === "line" || tool === "reference_polyline" || tool === "polyline" || tool === "floor" || tool === "roof" || tool === "room" || tool === "section" || tool === "reference_line" || tool === "grid" || tool === "stair" || tool === "wall" || tool === "curtainwall" || tool === "curtainwallrun" || tool === "extrude" || tool === "void" || tool === "sweep") {
            const all = [...this.pts, p, ...((tool === "floor" || tool === "roof" || tool === "room" || tool === "extrude" || tool === "void") && this.pts.length > 1 ? [first] : [])];
            for (let i = 0; i + 1 < all.length; i++)
                this.line(all[i], all[i + 1]);
            const from = this.pts[this.pts.length - 1];
            if (tool === "wall" && dist(from, p) > 1e-9) {
                const wo = this.store.wallOptions, mm = this.mmPerUnit();
                this.tracePolygon(wallBand(from, p, wo.thickness / mm, wallCentreShift(wo.reference, wo.offset, wo.thickness) / mm));
                ctx.fillStyle = withAlpha(k.select, 0.14);
                ctx.fill(); // the wall as it will stand
                ctx.setLineDash([]);
                ctx.lineWidth = 2.5;
                ctx.beginPath();
                this.line(from, p);
                ctx.stroke(); // and the line that is drawn: the reference
            }
        }
        else if (tool === "rotate") {
            this.line(first, this.pts.length > 1 ? this.pts[1] : p);
            if (this.pts.length > 1) {
                this.line(first, p);
                const angle = angleBetween(first, this.pts[1], p);
                ctx.stroke();
                ctx.beginPath();
                ctx.fillStyle = withAlpha(k.select, 0.14);
                for (const w of this.data?.model ?? [])
                    if (this.turnable().includes(w.id))
                        this.tracePolygon(w.polygon.map((q) => rotateAbout(q, first, angle)));
                ctx.fill();
            }
        }
        else if (tool === "rectangle") {
            const r = normaliseRect(first, p);
            const [x, y] = this.toScreen([r.corner[0], r.corner[1] + r.height]);
            ctx.rect(x, y, r.width * this.scale, r.height * this.scale);
        }
        else if (tool === "circle") {
            const [cx, cy] = this.toScreen(first);
            ctx.arc(cx, cy, dist(first, p) * this.scale, 0, Math.PI * 2);
            this.line(first, p);
        }
        else if (tool === "mirror") {
            this.line(first, p);
        }
        else if (tool === "dimension") {
            const picking = !this.chainPlacing && this.pts.length < (this.store.dimensionOptions.chain ? 64 : 2);
            if (picking)
                this.line(this.pts[this.pts.length - 1], p); // the next point is being picked
        }
        ctx.stroke();
        if (tool === "dimension" && this.pts.length >= 2 && (this.chainPlacing || !this.store.dimensionOptions.chain)) {
            // Temporary construction line: yellow is reserved for the active measurement guide; it is not a persistent SDRW entity. It shows the dimension as it
            // will be placed: its direction (aligned, horizontal or vertical), its witness lines and its line through the pointer.
            ctx.save();
            ctx.beginPath();
            ctx.strokeStyle = "#FFD400";
            ctx.lineWidth = 2;
            ctx.setLineDash([8, 4]);
            const o = this.store.dimensionOptions.orientation;
            const ends = this.store.dimensionOptions.chain && this.pts.length >= 3 ? [first, this.pts[this.pts.length - 1]] : [first, this.pts[1]];
            for (const [s, t] of guideSegments(ends[0], ends[1], p, o))
                this.line(s, t);
            ctx.stroke();
            ctx.restore();
        }
        const readout = this.previewReadout(first, p);
        if (readout) {
            const [sx, sy] = this.toScreen(p);
            ctx.setLineDash([]);
            ctx.font = `12px ${getComputedStyle(document.documentElement).getPropertyValue("--font-ui") || "sans-serif"}`;
            const w = ctx.measureText(readout).width + 10;
            ctx.fillStyle = k.paper;
            ctx.fillRect(sx + 14, sy + 14, w, 20);
            ctx.strokeStyle = k.select;
            ctx.strokeRect(sx + 14.5, sy + 14.5, w, 20);
            ctx.fillStyle = k.ink;
            ctx.textBaseline = "middle";
            ctx.textAlign = "left";
            ctx.fillText(readout, sx + 19, sy + 24.5);
        }
    }
    previewReadout(first, p) {
        const u = this.store.unit;
        const f = (n) => `${n.toLocaleString(undefined, { maximumFractionDigits: 1 })} ${u}`;
        switch (this.store.tool) {
            case "rotate": return this.pts.length > 1 ? `${((angleBetween(first, this.pts[1], p) * 180) / Math.PI).toFixed(1)}°` : "";
            case "line":
            case "reference_polyline":
            case "polyline":
            case "floor":
            case "roof":
            case "room":
            case "reference_line":
            case "grid":
            case "stair":
            case "wall":
            case "curtainwall":
            case "curtainwallrun":
            case "extrude":
            case "void":
            case "sweep": {
                const from = this.pts[this.pts.length - 1];
                const deg = (Math.atan2(p[1] - from[1], p[0] - from[0]) * 180) / Math.PI;
                return `${f(dist(from, p))}  ${deg.toFixed(1)}°`;
            }
            case "rectangle": {
                const r = normaliseRect(first, p);
                return `${f(r.width)} × ${f(r.height)}`;
            }
            case "circle": return `R ${f(dist(first, p))}`;
            case "dimension": return this.pts.length === 1 ? f(dist(first, p)) : f(dist(this.pts[0], this.pts[1]));
            default: return "";
        }
    }
    paintMoveGhost(k) {
        if (!this.drag)
            return;
        const dx = this.drag.now[0] - this.drag.start[0], dy = this.drag.now[1] - this.drag.start[1];
        const ctx = this.ctx;
        ctx.save();
        ctx.translate(dx * this.scale, -dy * this.scale);
        ctx.globalAlpha = 0.55;
        for (const e of this.entities())
            if (this.drag.ids.includes(e.id))
                this.paintEntity(e, k.select, 1.5);
        ctx.setLineDash([6, 4]);
        ctx.strokeStyle = k.select;
        ctx.fillStyle = withAlpha(k.select, 0.14);
        ctx.lineWidth = 1.5 / 1;
        for (const w of this.data?.model ?? [])
            if (this.drag.ids.includes(w.id) && w.category !== "grid") {
                if (w.category.startsWith("reference_"))
                    this.paintItem(w, k.select, true, k);
                else {
                    ctx.beginPath();
                    this.tracePolygon(w.polygon);
                    ctx.fill();
                    ctx.stroke();
                }
            }
        ctx.restore();
    }
    paintSnap(snap, k) {
        const [x, y] = this.toScreen(snap.point);
        const ctx = this.ctx;
        ctx.setLineDash([]);
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = snap.kind === "grid" ? k.muted : k.accent;
        ctx.beginPath();
        if (snap.kind === "end")
            ctx.rect(x - 5, y - 5, 10, 10);
        else if (snap.kind === "mid") {
            ctx.moveTo(x, y - 6);
            ctx.lineTo(x + 6, y + 5);
            ctx.lineTo(x - 6, y + 5);
            ctx.closePath();
        }
        else if (snap.kind === "center")
            ctx.arc(x, y, 5, 0, Math.PI * 2);
        else if (snap.kind === "intersection") {
            ctx.moveTo(x - 5, y - 5);
            ctx.lineTo(x + 5, y + 5);
            ctx.moveTo(x + 5, y - 5);
            ctx.lineTo(x - 5, y + 5);
        }
        else if (snap.kind === "edge") {
            ctx.moveTo(x - 5, y - 5);
            ctx.lineTo(x + 5, y - 5);
            ctx.lineTo(x - 5, y + 5);
            ctx.lineTo(x + 5, y + 5);
            ctx.closePath();
        } // on a line
        else {
            ctx.moveTo(x - 4, y);
            ctx.lineTo(x + 4, y);
            ctx.moveTo(x, y - 4);
            ctx.lineTo(x, y + 4);
        }
        ctx.stroke();
    }
    updateHint() {
        const n = this.pts.length;
        const hints = {
            reference_polyline: n ? "Pick the next vertex. Enter or double-click finishes. Esc cancels." : "Pick the first reference vertex.",
            reference_arc: ["Pick the arc centre.", "Pick the start to set the radius, or press Enter for the default arc.", "Pick the ending direction counterclockwise."][n] ?? "",
            reference_line: n ? this.data?.view.kind === "plan" ? "Pick the end or press Enter to enter dimensions." : "Pick the end of the reference line." : "Pick the start of the reference line.",
            measure: "Measure on the plan: pick points (they snap to corners, ends and the grid). Enter finishes a path or closes an outline, Backspace undoes a pick, Esc starts again.",
            select: this.data?.projection ? "Click to select, or drag a box: to the right takes what is inside it, to the left what it touches; Shift adds. Sections and elevations are drawn from the model: change the model to change them." : "Click to select, or drag a box: to the right takes what is inside it, to the left what it touches; Shift adds. Drag an element to move it (a floor, roof or room: select it first, or drag its edge). Drag the square grips to stretch a wall or a section line, the round one to rotate. Click a wall's length to type a new one. Shift+double-click selects connected walls. Double-click a section line to open it; select the line and press Shift+F to reverse the actual cut direction.",
            line: n ? "Pick the next point. Shift keeps it horizontal or vertical. Esc ends the chain." : "Pick the first point of the line.",
            polyline: n ? "Pick the next point. Enter or double-click finishes, C closes it, Esc cancels." : "Pick the first point of the polyline.",
            rectangle: n ? "Pick the opposite corner." : "Pick the first corner.",
            circle: n ? "Pick a point on the circle." : "Pick the centre.",
            dimension: this.store.dimensionOptions.chain
                ? (this.chainPlacing ? "Click where the chain's line goes." : n < 2 ? "Click each point of the chain, in order. A point on a wall, column or grid follows it. Tab switches what it attaches to." : "Click the next point; double-click or press Enter when the chain is complete, then click where its line goes.")
                : n === 0 ? "Click the first point. On a wall face, corner or centre line it follows the wall; Tab switches what it attaches to." : n === 1 ? "Click the second point." : "Click where the dimension line goes (Enter does too). Backspace removes a point; Esc cancels.",
            text: "Click where the text starts.",
            wall: n ? "Pick the next corner of the wall chain. Shift keeps it straight. Double-click, right-click or Esc ends." : "Pick the start of the wall. Walls snap to the ends and middles of other walls.",
            rotate: !this.turnable().length ? "Select what to rotate first, then choose Rotate." : n === 0 ? "Pick the centre of rotation." : n === 1 ? "Pick a point to start the turn from." : "Pick where that direction should end up.",
            offset: this.target ? "Click the side to copy it to." : "Click a line, polyline, rectangle or circle, then enter the distance.",
            trim: "Click the part of a line or polyline to remove. It is cut back to the nearest crossing curves.",
            extend: "Click near the end of a line or open polyline to run it on to the next curve.",
            fillet: this.target ? "Click the second line (on the side to keep)." : "Click the first line near the end to keep. Radius 0 makes a sharp corner.",
            mirror: this.selectedIds().length || this.store.selection?.kind === "model" ? (n ? "Pick the second point of the mirror line." : "Pick the first point of the mirror line.") : "Select what to mirror first, then choose Mirror.",
            hatch: "Click inside a closed shape (rectangle, closed polyline or circle) to hatch it.",
            door: "Click on a wall to place a door. Change its size in Properties.",
            window: "Click on a wall to place a window. Change its size and sill in Properties.",
            grid: n ? "Pick the other end of the grid line." : "Pick the first end of the grid line. Grids show on every floor plan.",
            curtainwall: n ? "Pick the other end of the curtain wall. A dialog then sets its spacing, frame and panels." : "Pick the start of the curtain wall. It snaps to the ends and middles of walls. For several joined walls use Connected curtain walls.",
            curtainwallrun: n ? `Pick the next corner (${n} picked). Enter, double-click or right-click finishes the run; click the first point to close it. A dialog then sets spacing, frame, panels and corners.` : "Pick the start of the run. Keep clicking corners; Enter, double-click or right-click finishes it.",
            stair: n ? "Pick the end of the run. The stair climbs from this level to the next one up." : "Pick where the stair starts. It runs from this level to the next one up.",
            family: this.store.family ? `Click to place “${this.store.family.name}”. Esc stops placing.` : "Choose a family first (Insert, then Family).",
            tag: this.tagOf ? "Click where the tag goes." : "Click the element to tag. The tag shows its data and follows it when the model changes.",
            floor: n ? "Pick the next corner. Enter or double-click finishes, Esc cancels." : "Pick the first corner of the floor.",
            room: n ? "Pick the next corner of the room. Enter or double-click finishes, Esc cancels." : "Pick the first corner of the room, along the walls.",
            column: "Click where the column goes. Change its size and height in Properties.",
            extrude: n ? "Pick the next corner. Enter or double-click finishes, Esc cancels." : "Pick the first corner of the outline to extrude. Set its depth and base above.",
            void: n ? "Pick the next corner of the cut. Enter or double-click finishes, Esc cancels." : "Pick the first corner of the void. It cuts what it passes through (see Properties).",
            sweep: n ? "Pick the next point of the path. Enter or double-click finishes, C closes it, Esc cancels." : "Pick the first point of the path the profile follows.",
            roof: n ? "Pick the next roof corner. Enter or double-click finishes, Esc cancels." : "Pick the first roof corner. Roof type, pitch, and thickness are above the drawing.", beam: "",
            section: n ? "Pick the end of the section line. It looks to the left of the line you draw (flip it in Properties)." : "Pick the start of the section line.",
        };
        this.hint.textContent = hints[this.store.tool];
    }
    /** Public for tests of the view's geometry: where a world point lands on screen. */
    screenOf(p) { return this.toScreen(p); }
    /** Where the handles of the selection are on screen, and the temporary length label (read by the browser tests). */
    handleScreens() { return this.handles().map((hd) => ({ shape: hd.shape, at: this.toScreen(hd.at) })); }
    lengthLabelScreen() { const b = this.lengthBox; return b ? [b.x + b.w / 2, b.y + b.h / 2] : null; }
    /** The bounds of what is drawn, in world units. */
    contentBounds() {
        const all = this.entities().map(entityBounds).filter((b) => !!b);
        if (!all.length)
            return null;
        return [[Math.min(...all.map((b) => b[0][0])), Math.min(...all.map((b) => b[0][1]))], [Math.max(...all.map((b) => b[1][0])), Math.max(...all.map((b) => b[1][1]))]];
    }
}
