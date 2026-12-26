/** The sheet view: a paper-sized SVG with a title block and the drawings placed on it at their scales. Everything is read from the project.
 *
 *  Drawing is SheetPainter's (the same code draws the screen, the print and every page of a PDF export). What this class adds is editing the *sheet*: selecting,
 *  moving, turning and aligning viewports and the sheet-name element with the pointer and the keyboard. Those edits change where things are on the paper and nothing
 *  else; a view's content, its camera, its scale and the model are edited in the view itself, which the context menu opens. */
import { h, replace, s } from "../../../tools/web/src/dom.js";
import { promptDialog, toast } from "../../../tools/web/src/ui.js";
import { openMenu } from "./menus.js";
import { iconFor } from "./browser.js";
import { flatten, openable } from "./store.js";
import { SheetPainter, sheetSvgText } from "./sheet_paint.js";
import * as E from "./sheet_edit.js";
import { ArrangePanel } from "./sheet_arrange.js";
const SNAP_KEY = "spadra.sheetSnap";
function loadSnap() {
    try {
        const raw = JSON.parse(window.localStorage.getItem(SNAP_KEY) ?? "null");
        if (raw && typeof raw === "object") {
            const grid = typeof raw.grid === "number" && raw.grid >= 0 && raw.grid <= 100 ? raw.grid : E.DEFAULT_SNAP.grid;
            return { enabled: raw.enabled !== false, edges: raw.edges !== false, centres: raw.centres !== false, guides: raw.guides !== false, grid, tolerance: E.DEFAULT_SNAP.tolerance };
        }
    }
    catch { /* storage unavailable: the defaults apply */ }
    return { ...E.DEFAULT_SNAP };
}
const GRIDS = [0, 1, 5, 10, 25];
const ROTATION_STEP = 15;
const HANDLE_PX = 22; // how far the turning handle stands off the viewport, in screen pixels
export class SheetView {
    store;
    el;
    /** Where the arrange panel and the editing-mode note live; outside the sheet itself, so they are never printed. */
    ui;
    host;
    painter = new SheetPainter();
    shown = "";
    data = null;
    box = { x: 0, y: 0, w: 841, h: 594 };
    svg = null;
    overlay = null;
    selected = [];
    gesture = null;
    snap = loadSnap();
    plan = null;
    panel = null;
    spaceDown = false;
    hover = null;
    nudgeSum = [0, 0];
    nudging = false;
    kept = null; // the person's zoom and pan, while the whole sheet is set up for printing
    pageRule = new CSSStyleSheet();
    caption = h("div", { class: "sheet-mode", attrs: { role: "note" }, text: "Sheet editing: moving or turning a viewport changes only where it sits on the paper." });
    source = null; // set by the shell, which owns the 3D view
    constructor(store) {
        this.store = store;
        this.host = h("div", { class: "sheet-wrap", attrs: { tabindex: "0", "aria-label": "Sheet. Click to select, drag to move, drag on empty paper to select several, right-click for more. Arrow keys nudge the selection (or pan when nothing is selected), plus and minus zoom, 0 shows the whole sheet." } });
        this.ui = h("div", { class: "sheet-ui" }, this.caption);
        this.el = h("div", { class: "canvas-wrap", hidden: true }, this.host, this.ui);
        this.host.addEventListener("wheel", (e) => { e.preventDefault(); this.zoom(e); }, { passive: false });
        this.host.addEventListener("pointerdown", (e) => this.pointerDown(e));
        this.host.addEventListener("pointermove", (e) => this.pointerMove(e));
        this.host.addEventListener("pointerup", (e) => { void this.pointerUp(e); });
        this.host.addEventListener("pointercancel", () => this.cancelGesture());
        this.host.addEventListener("dblclick", (e) => this.doubleClick(e));
        this.host.addEventListener("contextmenu", (e) => this.contextMenu(e));
        this.host.addEventListener("keydown", (e) => this.key(e));
        this.host.addEventListener("keyup", (e) => { if (e.key === " ") {
            this.spaceDown = false;
            this.cursor();
        } });
        window.addEventListener("beforeprint", () => this.prepareToPrint()); // also for Ctrl+P and the browser's own menu
        window.addEventListener("afterprint", () => this.restoreAfterPrint());
    }
    // ----------------------------------------------------------------------------------------------------------------------------- printing
    /** The sheet is printed whole and at the size of its paper, whatever the zoom on screen: the view box is the paper and the page is the paper's size. */
    prepareToPrint() {
        const d = this.data;
        if (!d || !this.svg || this.el.hidden || this.kept)
            return;
        this.kept = { ...this.box };
        this.svg.setAttribute("viewBox", `0 0 ${d.width} ${d.height}`);
        this.pageRule.replaceSync(`@page { size: ${d.width}mm ${d.height}mm; margin: 0; }`);
        document.adoptedStyleSheets = [...document.adoptedStyleSheets, this.pageRule];
    }
    restoreAfterPrint() {
        if (!this.kept)
            return;
        this.box = this.kept;
        this.kept = null;
        this.applyBox();
        document.adoptedStyleSheets = document.adoptedStyleSheets.filter((x) => x !== this.pageRule);
    }
    /** Print the sheet (or save it as PDF from the browser's print dialog). */
    print() { this.prepareToPrint(); window.print(); }
    /** The actual print scene: the sheet drawn by the painter for print (no editing aids and nothing that is only for the screen), physical page dimensions retained.
     *  Kept as native vector XML in SLDC alongside its portable PNG reader fallback. */
    printableSvg() {
        const d = this.data;
        if (!d)
            throw new Error("Open the sheet before exporting it.");
        return sheetSvgText(d, this.painter);
    }
    /** Raster reader fallback generated from the exact same vector source. */
    async printablePng(xml = this.printableSvg()) {
        const d = this.data;
        if (!d)
            throw new Error("Open the sheet before exporting it.");
        const url = URL.createObjectURL(new Blob([xml], { type: "image/svg+xml;charset=utf-8" }));
        try {
            const picture = new Image();
            picture.src = url;
            await picture.decode();
            const canvas = document.createElement("canvas");
            canvas.width = Math.round(d.width * 96 / 25.4);
            canvas.height = Math.round(d.height * 96 / 25.4);
            const context = canvas.getContext("2d");
            if (!context)
                throw new Error("The browser does not support sheet image export.");
            context.fillStyle = "#fff";
            context.fillRect(0, 0, canvas.width, canvas.height);
            context.drawImage(picture, 0, 0, canvas.width, canvas.height);
            return canvas.toDataURL("image/png").split(",")[1] ?? "";
        }
        finally {
            URL.revokeObjectURL(url);
        }
    }
    // ------------------------------------------------------------------------------------------------------------------------------ loading
    /** Load and draw a sheet, unless what is on screen is already this sheet at this revision. */
    async show(id) {
        const key = `${id}@${this.store.project?.revision ?? 0}`;
        if (key === this.shown)
            return;
        this.shown = key;
        const data = await this.store.guard(() => this.store.api.get(`/sheet/${id}`), "Reading the sheet");
        if (!data || this.shown !== key)
            return;
        const fresh = this.data?.id !== data.id;
        this.data = data;
        if (fresh) {
            this.box = { x: -20, y: -20, w: data.width + 40, h: data.height + 40 };
            this.selected = [];
            this.closeArrange();
        }
        const live = new Set([...data.viewports.map((v) => v.id), E.NAME_ID]);
        this.selected = this.selected.filter((i) => live.has(i) && (i !== E.NAME_ID || !!data.name_element?.rect_mm));
        this.draw(data);
        this.panel?.refresh();
    }
    /** The sheet being edited, for the ribbon and the menus. */
    sheet() { return this.data; }
    selectedViewports() { return this.selected.filter((i) => i !== E.NAME_ID); }
    select(ids) { this.selected = [...ids]; this.redrawOverlay(); this.host.focus(); }
    // ---------------------------------------------------------------------------------------------------------------------------- arrange
    openArrange(strategy) {
        const d = this.data;
        if (!d)
            return;
        this.closeArrange();
        this.panel = new ArrangePanel(this, this.store, d.id, strategy);
    }
    closeArrange() { this.panel?.close(); this.panel = null; this.setPlan(null); }
    /** Show what an arrangement would do, on the sheet itself: each viewport that would move is drawn where it would go, with its present place outlined. */
    setPlan(plan) {
        this.plan = plan;
        if (this.data)
            this.draw(this.data);
    }
    // ---------------------------------------------------------------------------------------------------------------------------- placing
    placeViewMenu(anchor) {
        const sheet = this.data;
        if (!sheet)
            return;
        const nodes = flatten(this.store.tree);
        const views = openable(this.store.tree).filter((n) => n.open?.kind === "drawing" || n.open?.kind === "schedule");
        const model = openable(this.store.tree).find((n) => n.open?.kind === "3d");
        const reports = nodes.filter((n) => n.report);
        const entries = views.map((n) => ({ label: n.label, icon: iconFor(n), run: () => { void this.store.run("sheet.place_view", { id: sheet.id, view_id: n.open?.id }); } }));
        if (model) {
            entries.push("separator", { label: `${model.label}, as vector shapes (follows the model)`, icon: "cube", run: () => { void this.store.run("sheet.place_view", { id: sheet.id, view_id: model.open?.id, ...(this.source?.camera() ?? {}) }); } }, { label: "3D snapshot: use Snapshot in the 3D view's ribbon", icon: "cube", disabled: true, run: () => undefined });
        }
        if (reports.length)
            entries.push("separator", ...reports.map((n) => ({ label: `Report: ${n.label}`, icon: "report", run: () => { void this.store.run("sheet.place_report", { id: sheet.id, report: n.report }); } })));
        openMenu(anchor, entries.length ? entries : [{ label: "There is nothing to place", disabled: true, run: () => undefined }], { label: "Place view" });
    }
    // ----------------------------------------------------------------------------------------------------------------------------- drawing
    applyBox() { this.svg?.setAttribute("viewBox", `${this.box.x} ${this.box.y} ${this.box.w} ${this.box.h}`); this.redrawOverlay(); }
    /** Screen pixels per millimetre of paper at the present zoom (the sheet is letterboxed, so the smaller of the two). */
    pxPerMm() {
        const r = this.svg?.getBoundingClientRect();
        return r && r.width > 0 && r.height > 0 ? Math.min(r.width / this.box.w, r.height / this.box.h) : 3;
    }
    draw(d) {
        const svg = this.painter.paint(d);
        svg.setAttribute("viewBox", `${this.box.x} ${this.box.y} ${this.box.w} ${this.box.h}`);
        for (const [k, v] of Object.entries({ width: "100%", height: "100%", display: "block", "touch-action": "none" }))
            svg.style.setProperty(k, v);
        this.svg = svg;
        this.overlay = null;
        if (this.plan?.ok)
            for (const p of this.plan.placements)
                if (p.moved)
                    this.shiftNode(this.viewportNode(p.id), p.to[0] - p.from[0], p.to[1] - p.from[1]);
        replace(this.host, svg);
        this.redrawOverlay();
        this.cursor();
    }
    viewportNode(id) {
        for (const node of this.svg?.querySelectorAll(":scope > g[data-viewport]") ?? [])
            if (node.dataset["viewport"] === id)
                return node;
        return null;
    }
    nameNode() { return this.svg?.querySelector(':scope > text[data-part="sheet-name"]') ?? null; }
    /** Move a drawn node by paper millimetres (y up) without touching the data: the node's own transform (a viewport's turn) is kept and applied first. */
    shiftNode(node, dx, dy) {
        if (!node)
            return;
        if (node.dataset["base"] === undefined)
            node.dataset["base"] = node.getAttribute("transform") ?? "";
        const base = node.dataset["base"] ?? "";
        node.setAttribute("transform", `translate(${dx} ${-dy}) ${base}`.trim());
    }
    restoreNode(node) {
        if (!node || node.dataset["base"] === undefined)
            return;
        const base = node.dataset["base"];
        if (base)
            node.setAttribute("transform", base);
        else
            node.removeAttribute("transform");
        delete node.dataset["base"];
    }
    redrawOverlay() {
        const d = this.data, svg = this.svg;
        if (!d || !svg)
            return;
        this.overlay?.remove();
        const k = 1 / this.pxPerMm(); // one screen pixel in paper millimetres
        const g = s("g", { attrs: { "pointer-events": "none" }, data: { sheetSelection: "true" } });
        const Y = (y) => d.height - y;
        const line = (x1, y1, x2, y2, colour, px = 1, dash) => s("line", { attrs: { x1, y1: Y(y1), x2, y2: Y(y2), stroke: colour, "stroke-width": px * k, "stroke-dasharray": dash ?? null, "stroke-linecap": "round" } });
        const box = (r, colour, px = 1, dash, fill = "none") => s("rect", { attrs: { x: r[0], y: Y(r[3]), width: E.width(r), height: E.height(r), fill, stroke: colour, "stroke-width": px * k, "stroke-dasharray": dash ?? null } });
        const label = (x, y, text, colour) => s("text", { attrs: { x, y: Y(y), "font-size": 11 * k, fill: colour, "text-anchor": "middle", stroke: "var(--paper)", "stroke-width": 3 * k, "paint-order": "stroke" }, text });
        const SELECT = "var(--select)", WARN = "#c4261d", GUIDE = "#0b8f8f", GHOST = "#8a949e";
        const dash = `${4 * k} ${3 * k}`;
        for (const guide of d.guides ?? []) { // the sheet's own snap lines
            if (guide.axis === "x")
                g.append(line(guide.at, 0, guide.at, d.height, GUIDE, 1, dash));
            else
                g.append(line(0, guide.at, d.width, guide.at, GUIDE, 1, dash));
        }
        const gesture = this.gesture;
        const moving = gesture?.kind === "move" && gesture.started ? gesture : null;
        // Problems the sheet has now (overlaps, a viewport over the title block or outside the frame): marked, never hidden.
        const bad = new Set();
        if (!this.plan?.ok && !moving)
            for (const problem of d.problems ?? [])
                if (["overlap", "reserved", "outside"].includes(problem.kind))
                    bad.add(problem.viewport);
        for (const id of bad) {
            const vp = d.viewports.find((v) => v.id === id);
            const r = vp && E.boundsOf(vp);
            if (r)
                g.append(box(r, WARN, 1.5, dash));
        }
        // The plan: where each viewport that would move now stands (it is drawn there) and where it is now.
        if (this.plan?.ok) {
            for (const p of this.plan.placements) {
                if (!p.moved)
                    continue;
                g.append(box([p.from[0], p.from[1], p.from[0] + p.width, p.from[1] + p.height], GHOST, 1, dash), box(p.rect, SELECT, 1.5, undefined, "rgba(23,102,189,0.08)"), label((p.rect[0] + p.rect[2]) / 2, (p.rect[1] + p.rect[3]) / 2, p.name, SELECT));
            }
        }
        // Selection: an outline that follows a turned viewport, and for several, the box around them all.
        const drawn = [];
        for (const id of this.selected) {
            if (id === E.NAME_ID) {
                const r = d.name_element?.rect_mm;
                if (r) {
                    const rr = this.moved(r, moving);
                    drawn.push(rr);
                    g.append(box(rr, SELECT, 1.5, dash));
                }
                continue;
            }
            const vp = d.viewports.find((v) => v.id === id);
            if (!vp)
                continue;
            const shift = moving && moving.ids.includes(id) ? [moving.dx, moving.dy] : [0, 0];
            const turning = gesture?.kind === "rotate" && gesture.id === id ? gesture.rot : null;
            const turned = turning === null ? vp : { ...vp, rot: turning };
            const recentre = turning === null ? [0, 0] : this.turnShift(vp, turning); // the server keeps the middle of what the viewport occupies where it was
            const corners = E.corners(turned).map(([x, y]) => [x + (shift[0] ?? 0) + (recentre[0] ?? 0), y + (shift[1] ?? 0) + (recentre[1] ?? 0)]);
            if (corners.length)
                g.append(s("polygon", { attrs: { points: corners.map(([x, y]) => `${x},${Y(y)}`).join(" "), fill: vp.locked ? "rgba(120,120,120,0.10)" : "none", stroke: vp.locked ? "#7a828a" : SELECT, "stroke-width": 1.5 * k, "stroke-dasharray": dash } }));
            const r = E.boundsOf(vp);
            if (r)
                drawn.push(this.moved(r, moving && moving.ids.includes(id) ? moving : null));
        }
        if (this.selected.length > 1) {
            const all = E.union(drawn);
            if (all)
                g.append(box(all, SELECT, 1, `${2 * k} ${2 * k}`));
        }
        // The turning handle of a single selected viewport that can be turned.
        const single = this.selected.length === 1 ? d.viewports.find((v) => v.id === this.selected[0]) : undefined;
        if (single && !single.locked && !moving && gesture?.kind !== "rotate") {
            const [hx, hy] = this.handleAt(single, k);
            const e = single.local_extent_mm ?? single.bounds_mm;
            if (e) {
                const top = E.toPaper(single, (e[0] + e[2]) / 2, e[3]);
                g.append(line(top[0], top[1], hx, hy, SELECT, 1), s("circle", { attrs: { cx: hx, cy: Y(hy), r: 5 * k, fill: "var(--paper)", stroke: SELECT, "stroke-width": 1.5 * k } }));
            }
        }
        if (gesture?.kind === "rotate")
            g.append(label(gesture.centre[0], gesture.centre[1], `${Math.round(gesture.rot * 10) / 10}°`, SELECT));
        // While dragging: the lines it snapped to, the clear distances to its neighbours and a warning where it would overlap.
        if (moving) {
            const rect = this.moved(moving.rect, moving);
            for (const guide of moving.guides) {
                if (guide.axis === "x")
                    g.append(line(guide.at, 0, guide.at, d.height, GUIDE, 1));
                else
                    g.append(line(0, guide.at, d.width, guide.at, GUIDE, 1));
            }
            for (const gap of E.gaps(rect, moving.others)) {
                const mid = (gap.from + gap.to) / 2;
                if (gap.axis === "x")
                    g.append(line(gap.from, gap.across, gap.to, gap.across, GUIDE, 1), label(mid, gap.across + 4 * k, `${gap.size.toFixed(1)}`, GUIDE));
                else
                    g.append(line(gap.across, gap.from, gap.across, gap.to, GUIDE, 1), label(gap.across + 12 * k, mid, `${gap.size.toFixed(1)}`, GUIDE));
            }
            const hits = E.overlapping([{ id: "moving", rect }, ...moving.others]);
            if (hits.has("moving")) {
                g.append(box(rect, WARN, 2), label((rect[0] + rect[2]) / 2, rect[3] + 8 * k, "overlaps another viewport", WARN));
            }
            else {
                const outside = d.frame_mm && !E.contains(d.frame_mm, rect);
                const reserved = (d.reserved_mm ?? []).find((part) => !(part.name === "sheet name" && moving.ids.includes(E.NAME_ID)) && E.overlaps(part.rect, rect));
                if (outside)
                    g.append(box(rect, WARN, 2), label((rect[0] + rect[2]) / 2, rect[3] + 8 * k, "beyond the frame", WARN));
                else if (reserved)
                    g.append(box(rect, WARN, 2), label((rect[0] + rect[2]) / 2, rect[3] + 8 * k, `over the ${reserved.name}`, WARN));
            }
        }
        if (gesture?.kind === "marquee") {
            const m = E.normalised(gesture.from, gesture.to);
            const crossing = gesture.to[0] < gesture.from[0];
            g.append(box(m, SELECT, 1, crossing ? dash : undefined, "rgba(23,102,189,0.08)"));
        }
        if (gesture?.kind === "guide") {
            if (gesture.axis === "x")
                g.append(line(gesture.at, 0, gesture.at, d.height, GUIDE, 1.5));
            else
                g.append(line(0, gesture.at, d.width, gesture.at, GUIDE, 1.5));
        }
        svg.appendChild(g);
        this.overlay = g;
    }
    moved(r, m) { return m ? E.shift(r, m.dx, m.dy) : r; }
    /** Where the turning handle of a viewport is: straight out from the middle of its top edge, in the direction the viewport's own "up" now points. */
    handleAt(vp, k) {
        const e = vp.local_extent_mm ?? vp.bounds_mm ?? [0, 0, 0, 0];
        const p = E.toPaper(vp, (e[0] + e[2]) / 2, e[3] + HANDLE_PX * k);
        return vp.local_extent_mm ? p : [(e[0] + e[2]) / 2, e[3] + HANDLE_PX * k];
    }
    // ---------------------------------------------------------------------------------------------------------------------------- pointing
    /** Where a pointer event is on the paper: millimetres, y up from the lower left corner. */
    paper(e) {
        const m = this.svg?.getScreenCTM();
        const d = this.data;
        if (!m || !d)
            return null;
        const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(m.inverse());
        return [p.x, d.height - p.y];
    }
    itemAt(p) {
        const d = this.data;
        if (!d)
            return null;
        const k = 1 / this.pxPerMm();
        if (E.hitName(d, p[0], p[1], 2 * k))
            return E.NAME_ID;
        return E.hitViewport(d, p[0], p[1])?.id ?? null;
    }
    onHandle(p) {
        const d = this.data;
        if (!d || this.selected.length !== 1)
            return null;
        const vp = d.viewports.find((v) => v.id === this.selected[0]);
        if (!vp || vp.locked)
            return null;
        const k = 1 / this.pxPerMm();
        const [hx, hy] = this.handleAt(vp, k);
        return Math.hypot(p[0] - hx, p[1] - hy) <= 8 * k ? vp : null;
    }
    guideAt(p) {
        const k = 3 / this.pxPerMm();
        for (const g of this.data?.guides ?? [])
            if (Math.abs((g.axis === "x" ? p[0] : p[1]) - g.at) <= k)
                return g;
        return null;
    }
    isLocked(id) {
        const d = this.data;
        if (!d)
            return false;
        return id === E.NAME_ID ? !!d.name_element?.locked : !!d.viewports.find((v) => v.id === id)?.locked;
    }
    pointerDown(e) {
        const d = this.data;
        if (!d || (e.button !== 0 && e.button !== 1))
            return;
        this.host.focus();
        this.host.setPointerCapture(e.pointerId);
        const p = this.paper(e);
        if (e.button === 1 || this.spaceDown || !p) {
            this.gesture = { kind: "pan", x: e.clientX, y: e.clientY };
            return;
        }
        const additive = e.shiftKey || e.ctrlKey || e.metaKey;
        const handle = this.onHandle(p);
        if (handle) {
            const ext = handle.local_extent_mm ?? handle.bounds_mm ?? [0, 0, 0, 0];
            const centre = handle.local_extent_mm ? E.toPaper(handle, (ext[0] + ext[2]) / 2, (ext[1] + ext[3]) / 2) : [(ext[0] + ext[2]) / 2, (ext[1] + ext[3]) / 2];
            this.gesture = { kind: "rotate", id: handle.id, centre, grabbed: p, start: handle.rot ?? 0, rot: handle.rot ?? 0 };
            return;
        }
        const guide = this.guideAt(p);
        const id = guide ? null : this.itemAt(p);
        if (guide && !additive) {
            this.gesture = { kind: "guide", id: guide.id, axis: guide.axis, at: guide.at };
            return;
        }
        if (id === null) {
            this.gesture = { kind: "marquee", from: p, to: p, additive, base: additive ? [...this.selected] : [] };
            if (!additive && this.selected.length) {
                this.selected = [];
            }
            this.redrawOverlay();
            return;
        }
        if (additive) { // Ctrl or Shift toggles; a toggle is never the start of a drag
            this.selected = E.clicked(this.selected, id, true);
            this.redrawOverlay();
            this.gesture = null;
            return;
        }
        const inGroup = this.selected.includes(id) && this.selected.length > 1;
        if (!inGroup)
            this.selected = [id];
        const ids = this.selected.filter((i) => !this.isLocked(i));
        if (!ids.length) {
            this.gesture = null;
            this.redrawOverlay();
            toast("That is locked. Unlock it from the right-click menu to move it.", { kind: "info" });
            return;
        }
        const rect = E.selectionRect(d, ids) ?? [0, 0, 0, 0];
        const exclude = new Set(ids);
        const others = d.viewports.filter((v) => !exclude.has(v.id)).map((v) => ({ id: v.id, rect: E.boundsOf(v) })).filter((o) => !!o.rect);
        this.gesture = { kind: "move", from: p, ids, rect, lines: E.snapLines(d, exclude, this.snap), others, dx: 0, dy: 0, started: false, pending: inGroup ? id : null, guides: [] };
        this.redrawOverlay();
    }
    pointerMove(e) {
        const d = this.data;
        const gesture = this.gesture;
        if (!d)
            return;
        if (!gesture) {
            this.hoverAt(e);
            return;
        }
        if (gesture.kind === "pan") {
            if (!this.svg)
                return;
            const r = this.svg.getBoundingClientRect();
            const scale = Math.max(this.box.w / r.width, this.box.h / r.height);
            this.box = { ...this.box, x: this.box.x - (e.clientX - gesture.x) * scale, y: this.box.y - (e.clientY - gesture.y) * scale };
            gesture.x = e.clientX;
            gesture.y = e.clientY;
            this.applyBox();
            return;
        }
        const p = this.paper(e);
        if (!p)
            return;
        if (gesture.kind === "move") {
            let dx = p[0] - gesture.from[0], dy = p[1] - gesture.from[1];
            if (!gesture.started && Math.hypot(dx, dy) * this.pxPerMm() < 3)
                return; // a click that wobbles is still a click
            gesture.started = true;
            const target = E.shift(gesture.rect, dx, dy);
            const pull = E.snapMove(target, gesture.lines, this.snap, e.altKey);
            dx += pull.dx;
            dy += pull.dy;
            gesture.dx = dx;
            gesture.dy = dy;
            gesture.guides = pull.guides;
            for (const id of gesture.ids)
                this.shiftNode(id === E.NAME_ID ? this.nameNode() : this.viewportNode(id), dx, dy);
            this.redrawOverlay();
        }
        else if (gesture.kind === "marquee") {
            gesture.to = p;
            this.redrawOverlay();
        }
        else if (gesture.kind === "rotate") {
            gesture.rot = E.rotationFromPointer(gesture.centre, p, gesture.grabbed, gesture.start, e.altKey ? 0 : ROTATION_STEP);
            const vp = d.viewports.find((v) => v.id === gesture.id);
            if (vp)
                this.previewTurn(vp, gesture.rot);
            this.redrawOverlay();
        }
        else if (gesture.kind === "guide") {
            gesture.at = Math.round((gesture.axis === "x" ? p[0] : p[1]) * 10) / 10;
            this.redrawOverlay();
        }
    }
    /** How far the origin of a viewport turned to ``rot`` moves so that the middle of what it occupies stays where it was (which is what the server does). */
    turnShift(vp, rot) {
        const e = vp.local_extent_mm;
        if (!e)
            return [0, 0];
        const lc = [(e[0] + e[2]) / 2, (e[1] + e[3]) / 2];
        const before = E.toPaper(vp, lc[0], lc[1]);
        const after = E.toPaper({ x: vp.x, y: vp.y, rot }, lc[0], lc[1]);
        return [before[0] - after[0], before[1] - after[1]];
    }
    /** Show a viewport turned to ``rot`` about the middle of what it occupies, which is where the server keeps it. */
    previewTurn(vp, rot) {
        const d = this.data, node = this.viewportNode(vp.id);
        if (!d || !node)
            return;
        const [sx, sy] = this.turnShift(vp, rot);
        node.setAttribute("transform", `translate(${sx} ${-sy}) rotate(${-rot} ${vp.x} ${d.height - vp.y})`);
    }
    async pointerUp(e) {
        const gesture = this.gesture;
        this.gesture = null;
        const d = this.data;
        if (!gesture || !d)
            return;
        if (gesture.kind === "pan")
            return;
        if (gesture.kind === "marquee") {
            const hit = E.marquee(d, gesture.from, gesture.to);
            const moved = Math.hypot(gesture.to[0] - gesture.from[0], gesture.to[1] - gesture.from[1]) * this.pxPerMm() >= 3;
            this.selected = moved ? [...new Set([...gesture.base, ...hit])] : gesture.base;
            this.redrawOverlay();
            return;
        }
        if (gesture.kind === "move") {
            if (!gesture.started) {
                if (gesture.pending)
                    this.selected = [gesture.pending]; // a plain click on one of several selected narrows the selection to it
                this.redrawOverlay();
                return;
            }
            await this.commitMove(gesture.ids, gesture.dx, gesture.dy);
            return;
        }
        if (gesture.kind === "rotate") {
            if (gesture.rot === gesture.start) {
                this.draw(d);
                return;
            }
            const done = await this.store.run("sheet.set_viewport", { id: d.id, viewport: gesture.id, key: "rot", value: gesture.rot });
            if (!done)
                this.draw(d);
            return;
        }
        if (gesture.kind === "guide") {
            const at = this.pointInside(e, gesture) ? gesture.at : null; // dropped outside the paper: the guide is removed
            const guides = (d.guides ?? []).flatMap((g) => g.id !== gesture.id ? [g] : at === null ? [] : [{ ...g, at }]);
            const done = await this.store.run("sheet.set_guides", { id: d.id, guides });
            if (!done)
                this.draw(d);
        }
    }
    pointInside(e, g) {
        const d = this.data, p = this.paper(e);
        if (!d || !p)
            return false;
        return g.at >= 0 && g.at <= (g.axis === "x" ? d.width : d.height) && p[0] >= -50 && p[0] <= d.width + 50 && p[1] >= -50 && p[1] <= d.height + 50;
    }
    cancelGesture() {
        this.gesture = null;
        if (this.data)
            this.draw(this.data);
    }
    /** Put what was moved into the project: the viewports and, if it was part of the move, the sheet-name element, as one change and one Undo. */
    async commitMove(ids, dx, dy) {
        const d = this.data;
        if (!d)
            return false;
        dx = Math.round(dx * 1000) / 1000;
        dy = Math.round(dy * 1000) / 1000;
        if (dx === 0 && dy === 0) {
            this.draw(d);
            return true;
        }
        const viewports = ids.filter((i) => i !== E.NAME_ID), withName = ids.includes(E.NAME_ID) && !!d.name_element;
        const ok = !!(await this.store.run("sheet.move_viewports", { id: d.id, viewports, ...(withName ? { name_element: true } : {}), delta: [dx, dy] }));
        if (!ok && this.data)
            this.draw(this.data);
        return ok;
    }
    // ----------------------------------------------------------------------------------------------------------------------------- cursor
    hoverAt(e) {
        const p = this.paper(e);
        let what = null;
        if (p) {
            if (this.onHandle(p))
                what = "handle";
            else if (this.guideAt(p))
                what = "guide";
            else {
                const id = this.itemAt(p);
                what = id === null ? null : this.isLocked(id) ? "locked" : "item";
            }
        }
        if (what !== this.hover) {
            this.hover = what;
            this.cursor();
        }
    }
    cursor() {
        const g = this.gesture;
        const css = g?.kind === "pan" || this.spaceDown ? "grabbing" : g?.kind === "move" && g.started ? "move" : g?.kind === "rotate" ? "grabbing" : g?.kind === "marquee" ? "crosshair"
            : g?.kind === "guide" ? "col-resize" : this.hover === "handle" ? "alias" : this.hover === "guide" ? "col-resize" : this.hover === "item" ? "move" : this.hover === "locked" ? "not-allowed" : "default";
        this.svg?.style.setProperty("cursor", css);
    }
    // -------------------------------------------------------------------------------------------------------------------------- double click
    doubleClick(e) {
        const d = this.data, p = this.paper(e);
        if (!d || !p)
            return;
        const id = this.itemAt(p);
        if (id === E.NAME_ID) {
            void this.editName();
            return;
        }
        const vp = id ? d.viewports.find((v) => v.id === id) : undefined;
        if (vp)
            void this.editTitle(vp);
    }
    async editName() {
        const d = this.data;
        if (!d)
            return;
        const value = await promptDialog({ title: "Sheet name", label: "Name (also shown in the Project Browser and the title block)", value: d.name, confirmLabel: "Rename", maxLength: 80 });
        if (value === null || value === d.name)
            return;
        await this.store.run("sheet.set", { id: d.id, key: "name", value });
    }
    async editTitle(vp) {
        const d = this.data;
        if (!d)
            return;
        const value = await promptDialog({ title: "Viewport title", label: "Printed with the view on the sheet (empty uses the view's name)", value: vp.title ?? "", confirmLabel: "Set title", maxLength: 80, });
        if (value === null)
            return;
        await this.store.run("sheet.set_viewport", { id: d.id, viewport: vp.id, key: "title", value });
    }
    // --------------------------------------------------------------------------------------------------------------------------- keyboard
    key(e) {
        const d = this.data;
        if (!d)
            return;
        if (e.key === " " && !e.repeat) {
            this.spaceDown = true;
            this.cursor();
            e.preventDefault();
            return;
        }
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") {
            e.preventDefault();
            this.selected = [...d.viewports.map((v) => v.id), ...(d.name_element?.rect_mm ? [E.NAME_ID] : [])];
            this.redrawOverlay();
            return;
        }
        if (e.key === "Escape") {
            e.preventDefault();
            if (this.gesture)
                this.cancelGesture();
            else if (this.panel)
                this.closeArrange();
            else if (this.selected.length) {
                this.selected = [];
                this.redrawOverlay();
            }
            return;
        }
        const arrow = E.nudgeDelta(e.key, E.nudgeStep(e));
        if (arrow && (this.selected.length || e.altKey)) { // with something selected an arrow key nudges it; Alt+arrow always did
            e.preventDefault();
            if (this.selected.length)
                this.nudge(arrow);
            return;
        }
        if (e.ctrlKey || e.metaKey || e.altKey)
            return;
        const step = e.shiftKey ? 0.25 : 0.06;
        const move = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
        const m = move[e.key];
        if (m) {
            e.preventDefault();
            this.box = { ...this.box, x: this.box.x + m[0] * step * this.box.w, y: this.box.y + m[1] * step * this.box.h };
            this.applyBox();
            return;
        }
        const factor = e.key === "+" || e.key === "=" ? 1 / 1.25 : e.key === "-" ? 1.25 : 0;
        if (factor) {
            e.preventDefault();
            const cx = this.box.x + this.box.w / 2, cy = this.box.y + this.box.h / 2, w = this.box.w * factor, hh = this.box.h * factor;
            this.box = { x: cx - w / 2, y: cy - hh / 2, w, h: hh };
            this.applyBox();
        }
        else if (e.key === "0") {
            e.preventDefault();
            this.box = { x: -20, y: -20, w: d.width + 40, h: d.height + 40 };
            this.applyBox();
        }
    }
    /** Nudge the selection. Key repeats arriving while a change is being made are added together and made as the next change, so holding a key never races the project. */
    nudge(delta) {
        this.nudgeSum = [this.nudgeSum[0] + delta[0], this.nudgeSum[1] + delta[1]];
        if (this.nudging)
            return;
        this.nudging = true;
        void (async () => {
            try {
                while (this.nudgeSum[0] !== 0 || this.nudgeSum[1] !== 0) {
                    const [dx, dy] = this.nudgeSum;
                    this.nudgeSum = [0, 0];
                    const ids = this.selected.filter((i) => !this.isLocked(i));
                    if (!ids.length) {
                        toast("That is locked. Unlock it from the right-click menu to move it.", { kind: "info" });
                        break;
                    }
                    this.shown = ""; // the data is about to change; show() must read it again
                    if (!(await this.commitMove(ids, dx, dy)))
                        break;
                }
            }
            finally {
                this.nudging = false;
                this.nudgeSum = [0, 0];
            }
        })();
    }
    zoom(e) {
        const svg = this.svg;
        if (!svg)
            return;
        const r = svg.getBoundingClientRect();
        const k = Math.exp(e.deltaY * 0.0015);
        const fx = (e.clientX - r.left) / r.width, fy = (e.clientY - r.top) / r.height;
        const w = this.box.w * k, hh = this.box.h * k;
        this.box = { x: this.box.x + (this.box.w - w) * fx, y: this.box.y + (this.box.h - hh) * fy, w, h: hh };
        this.applyBox();
    }
    // ------------------------------------------------------------------------------------------------------------------------ context menus
    contextMenu(e) {
        const d = this.data, p = this.paper(e);
        if (!d || !p)
            return;
        e.preventDefault();
        const guide = this.guideAt(p);
        const id = guide ? null : this.itemAt(p);
        if (id !== null && !this.selected.includes(id)) {
            this.selected = [id];
            this.redrawOverlay();
        }
        const entries = guide ? this.guideEntries(guide) : id === null ? this.paperEntries(p) : id === E.NAME_ID && this.selected.length === 1 ? this.nameEntries() : this.viewportEntries();
        openMenu(this.host, entries, { label: "Sheet", at: { x: e.clientX, y: e.clientY } });
    }
    cmd(op, params) { const d = this.data; if (d)
        void this.store.run(op, { id: d.id, ...params }); }
    /** One gesture on several viewports is one change and one Undo: all of them, or none if one is refused. A single one stays the plain edit it always was. */
    async editViewports(changes) {
        const d = this.data, first = changes[0];
        if (!d || !first)
            return;
        if (changes.length > 1)
            await this.store.run("sheet.edit_viewports", { id: d.id, changes });
        else if (first.remove)
            await this.store.run("sheet.remove_viewport", { id: d.id, viewport: first.viewport });
        else
            await this.store.run("sheet.set_viewport", { id: d.id, ...first });
    }
    viewportEntries() {
        const d = this.data;
        if (!d)
            return [];
        const ids = this.selectedViewports();
        const vps = ids.map((i) => d.viewports.find((v) => v.id === i)).filter((v) => !!v);
        const one = vps.length === 1 ? vps[0] : null;
        const lockedAll = vps.length > 0 && vps.every((v) => v.locked);
        const free = vps.filter((v) => !v.locked);
        const turn = (by) => { void this.editViewports(free.map((v) => ({ viewport: v.id, key: "rot", value: (v.rot ?? 0) + by }))); };
        const entries = [];
        if (one) {
            const node = flatten(this.store.tree).find((n) => n.open?.id === one.view_id);
            if (node?.open)
                entries.push({ label: "Open the view (edit the view itself)", icon: iconFor(node), title: "Editing the view changes its content on every sheet that shows it", run: () => { if (node.open)
                        void this.store.openTab(node.open, node.label); } });
            entries.push({ label: "Title…", run: () => { void this.editTitle(one); } });
        }
        entries.push({ label: lockedAll ? "Unlock position" : "Lock position", run: () => { void this.editViewports(vps.filter((v) => !!v.locked === lockedAll).map((v) => ({ viewport: v.id, key: "locked", value: !lockedAll }))); } });
        entries.push("separator", { label: "Rotate 90° counter-clockwise", disabled: !free.length, run: () => turn(90) }, { label: "Rotate 90° clockwise", disabled: !free.length, run: () => turn(-90) }, { label: "Rotate by an angle…", disabled: !free.length, run: () => { void this.askRotation(free); } }, { label: "Reset rotation", disabled: !free.some((v) => v.rot), run: () => { void this.editViewports(free.filter((v) => v.rot).map((v) => ({ viewport: v.id, key: "rot", value: 0 }))); } });
        if (one)
            entries.push("separator", { label: "Bring to front", run: () => this.cmd("sheet.order_viewport", { viewport: one.id, to: "front" }) }, { label: "Send to back", run: () => this.cmd("sheet.order_viewport", { viewport: one.id, to: "back" }) });
        entries.push("separator", ...this.alignEntries(ids));
        entries.push("separator", { label: ids.length > 1 ? "Arrange these viewports…" : "Arrange only this viewport…", run: () => this.openArrange("selection") }, { label: "Arrange the whole sheet…", run: () => { this.selected = []; this.redrawOverlay(); this.openArrange("automatic"); } }, "separator", { label: ids.length > 1 ? `Remove ${ids.length} viewports from the sheet` : "Remove from the sheet", danger: true, title: "The view itself is not deleted", run: () => { void this.editViewports(ids.map((i) => ({ viewport: i, remove: true }))); } });
        return entries;
    }
    alignEntries(ids) {
        const how = (label, what, need) => ({ label, disabled: ids.length < need, title: need === 2 ? "Lines up with the first one you selected" : "Spaces them evenly between the outermost two", run: () => this.cmd("sheet.align", { viewports: ids, how: what }) });
        return [how("Align left", "left", 2), how("Align right", "right", 2), how("Align top", "top", 2), how("Align bottom", "bottom", 2), how("Centre horizontally", "centre-horizontal", 2),
            how("Centre vertically", "centre-vertical", 2), how("Distribute horizontally", "distribute-horizontal", 3), how("Distribute vertically", "distribute-vertical", 3)];
    }
    async askRotation(free) {
        const d = this.data;
        if (!d || !free.length)
            return;
        const value = await promptDialog({ title: "Rotate viewport", label: "Angle in degrees, counter-clockwise from upright", value: String(free[0]?.rot ?? 0), confirmLabel: "Rotate",
            validate: (v) => (Number.isFinite(Number(v)) ? null : "Enter a number, such as 45.") });
        if (value === null)
            return;
        await this.editViewports(free.map((v) => ({ viewport: v.id, key: "rot", value: Number(value) })));
    }
    nameEntries() {
        const d = this.data, el = d?.name_element;
        if (!d || !el)
            return [];
        return [
            { label: "Edit the sheet name…", run: () => { void this.editName(); } },
            { label: el.locked ? "Unlock position" : "Lock position", run: () => this.cmd("sheet.set_name_element", { locked: !el.locked }) },
            { label: "Hide the name on the sheet", title: "The sheet keeps its name; only the printed name element is hidden", run: () => this.cmd("sheet.set_name_element", { visible: false }) },
            { label: "Reset position and look", disabled: el.locked, run: () => this.cmd("sheet.set_name_element", { reset: true }) },
        ];
    }
    guideEntries(guide) {
        const d = this.data;
        if (!d)
            return [];
        const others = (d.guides ?? []).filter((g) => g.id !== guide.id);
        return [
            { label: `Move this guide… (${guide.axis === "x" ? "x" : "y"} = ${guide.at} mm)`, run: () => { void this.askGuide(guide, others); } },
            { label: "Remove this guide", run: () => this.cmd("sheet.set_guides", { guides: others }) },
        ];
    }
    async askGuide(guide, others) {
        const value = await promptDialog({ title: "Guide position", label: `${guide.axis === "x" ? "Distance from the left edge" : "Distance from the bottom edge"} in millimetres`, value: String(guide.at),
            validate: (v) => (Number.isFinite(Number(v)) ? null : "Enter a number.") });
        if (value === null)
            return;
        this.cmd("sheet.set_guides", { guides: [...others, { ...guide, at: Number(value) }] });
    }
    paperEntries(p) {
        const d = this.data;
        if (!d)
            return [];
        const at = (n) => Math.round(n * 10) / 10;
        const el = d.name_element;
        const set = (changes) => { this.snap = { ...this.snap, ...changes }; try {
            window.localStorage.setItem(SNAP_KEY, JSON.stringify(this.snap));
        }
        catch { /* not kept */ } };
        const tick = (on, label) => `${on ? "✓ " : ""}${label}`;
        return [
            { label: "Arrange the sheet…", icon: "place-view", run: () => this.openArrange("automatic") },
            { label: "Select all", run: () => { this.selected = [...d.viewports.map((v) => v.id), ...(el?.rect_mm ? [E.NAME_ID] : [])]; this.redrawOverlay(); } },
            "separator",
            { label: `Add a vertical guide here (x = ${at(p[0])} mm)`, run: () => this.cmd("sheet.set_guides", { guides: [...(d.guides ?? []), { axis: "x", at: at(p[0]) }] }) },
            { label: `Add a horizontal guide here (y = ${at(p[1])} mm)`, run: () => this.cmd("sheet.set_guides", { guides: [...(d.guides ?? []), { axis: "y", at: at(p[1]) }] }) },
            { label: "Remove all guides", disabled: !(d.guides ?? []).length, run: () => this.cmd("sheet.set_guides", { guides: [] }) },
            "separator",
            { label: el?.visible ? "Hide the sheet name" : "Show the sheet name", run: () => this.cmd("sheet.set_name_element", { visible: !el?.visible }) },
            "separator",
            { label: tick(this.snap.enabled, "Snapping"), title: "Hold Alt while dragging to switch it off for that drag", run: () => set({ enabled: !this.snap.enabled }) },
            { label: tick(this.snap.edges, "Snap to edges and the margin"), run: () => set({ edges: !this.snap.edges }) },
            { label: tick(this.snap.centres, "Snap to centres"), run: () => set({ centres: !this.snap.centres }) },
            { label: tick(this.snap.guides, "Snap to guides"), run: () => set({ guides: !this.snap.guides }) },
            ...GRIDS.map((g) => ({ label: tick(this.snap.grid === g, g === 0 ? "No snap grid" : `Snap grid ${g} mm`), run: () => set({ grid: g }) })),
        ];
    }
    // ---------------------------------------------------------------------------------------------------------------------------- ribbon
    /** The selection as the ribbon's align and distribute buttons need it. */
    align(how) {
        const ids = this.selectedViewports();
        const need = how.startsWith("distribute") ? 3 : 2;
        if (ids.length < need) {
            toast(need === 3 ? "Select three or more viewports to distribute them." : "Select two or more viewports to align them. They line up with the first one you selected.", { kind: "info" });
            return;
        }
        this.cmd("sheet.align", { viewports: ids, how });
    }
    /** Turn the selected viewports by ``degrees`` (counter-clockwise); the ones that are locked stay. */
    rotateSelection(degrees) {
        const d = this.data;
        const free = this.selectedViewports().map((i) => d?.viewports.find((v) => v.id === i)).filter((v) => !!v && !v.locked);
        if (!free.length) {
            toast("Select an unlocked viewport to turn it.", { kind: "info" });
            return;
        }
        void this.editViewports(free.map((v) => ({ viewport: v.id, key: "rot", value: (v.rot ?? 0) + degrees })));
    }
    toggleLock() {
        const d = this.data;
        const vps = this.selectedViewports().map((i) => d?.viewports.find((v) => v.id === i)).filter((v) => !!v);
        if (!vps.length) {
            toast("Select a viewport to lock or unlock it.", { kind: "info" });
            return;
        }
        const lock = !vps.every((v) => v.locked);
        void this.editViewports(vps.filter((v) => !!v.locked !== lock).map((v) => ({ viewport: v.id, key: "locked", value: lock })));
    }
    snapMenu(anchor) {
        const p = [0, 0];
        const entries = this.paperEntries(p).slice(-(4 + GRIDS.length));
        openMenu(anchor, entries, { label: "Snapping" });
    }
}
