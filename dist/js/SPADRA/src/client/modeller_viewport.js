/** The Modeller viewport. It draws with the software rasterizer (modeller_raster.ts, driven by the same ``renderPlan`` as SPADRA's 3D view, so the five display modes
 *  mean the same here), paints the grid, axes, previews and selection as overlay lines and points, draws the view cube the 3D view draws, and hands every pointer and
 *  key event to ``Interaction`` (modeller_interaction.ts), which decides what it means. This file owns the DOM only: the canvas, the view bar, the display panel, the
 *  creation prompt. */
import { h, replace } from "../../../tools/web/src/dom.js";
import { glyph } from "../../../tools/web/src/icons.js";
import { cameraMatrices, transform } from "./math3d.js";
import { Interaction } from "./modeller_interaction.js";
import { buildTopology, MODE_LABEL, shiftedBody, shiftedVertices } from "./modeller_pick.js";
import { hexOf, loadWorld, otherWorld, saveWorld, WORLDS } from "./modeller_world.js";
import { bodyColour, renderFrame } from "./modeller_raster.js";
import { extentOf, frameCamera, placeBodies, sceneBounds } from "./modeller_scene.js";
import { openMenu } from "./menus.js";
import { cubeHit, paintViewCube } from "./view_cube.js";
import { HOME, standardViews, viewLabel } from "./view_presets.js";
import { defaultVisual, MODE_LABEL as DISPLAY_LABEL, normaliseVisual, updatedVisual } from "./visual_shading.js";
import { VisualControls } from "./visual_ui.js";
/** More triangles than this per frame and the view draws every n-th while it is moving, and says so. */
export const MAX_TRIANGLES_LIVE = 60_000;
/** How long after the last movement the picture is redrawn at full size. */
export const SETTLE_MS = 160;
const VISUAL_KEY = "spadra.modeller.visual";
const parseColour = (text, fallback) => {
    const t = text.trim();
    let m = /^#([0-9a-f]{6})$/i.exec(t);
    if (m) {
        const n = parseInt(m[1], 16);
        return [(n >> 16 & 255) / 255, (n >> 8 & 255) / 255, (n & 255) / 255];
    }
    m = /^#([0-9a-f]{3})$/i.exec(t);
    if (m) {
        const n = m[1];
        return [parseInt(n[0] + n[0], 16) / 255, parseInt(n[1] + n[1], 16) / 255, parseInt(n[2] + n[2], 16) / 255];
    }
    const r = /^rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/i.exec(t);
    return r ? [Number(r[1]) / 255, Number(r[2]) / 255, Number(r[3]) / 255] : fallback;
};
const css = (c) => `rgb(${Math.round(c[0] * 255)},${Math.round(c[1] * 255)},${Math.round(c[2] * 255)})`;
export class ModellerViewport {
    el = h("div", { class: "md-viewport" });
    canvas = h("canvas", { class: "md-canvas", tabIndex: 0, attrs: { "aria-label": "3D view of the model. Left button: select, draw while a shape is chosen, or drag what is selected to move it. Middle button or Alt and left: orbit. Right button: pan. Wheel: zoom." } });
    paper = document.createElement("canvas");
    ctx;
    bar = h("div", { class: "md-viewbar", attrs: { role: "toolbar", "aria-label": "View" } });
    prompt = h("div", { class: "md-prompt", hidden: true, attrs: { role: "status", "aria-live": "polite" } });
    pTitle = h("strong");
    pStep = h("span", { class: "md-prompt-step" });
    pText = h("div");
    pHint = h("small", { class: "muted" });
    pProblem = h("div", { class: "md-problem", hidden: true });
    typedBox = h("input", { class: "md-typed", type: "text", attrs: { "aria-label": "Type a size and press Enter", placeholder: "Type a size, then Enter", autocomplete: "off" } });
    controls;
    visualToggle;
    camera = frameCamera(null);
    bodies = [];
    interaction;
    hooks = { hover: () => undefined, selection: () => undefined, status: () => undefined, tool: () => undefined, create: () => undefined, move: () => undefined };
    settings = { unit: () => "mm", snapOn: () => true, gridStep: () => 100, showGrid: () => true };
    visual = defaultVisual();
    /** The colours of the 3D world: dark (like 3ds Max) or light. The choice is remembered. */
    world = WORLDS[loadWorld()];
    /** What the last frame was, for tests and the status line: triangle and edge counts and the display mode it drew. */
    last = { triangles: 0, edges: 0, mode: "", shadows: false, decimated: 1, ms: 0 };
    size = { w: 640, h: 400 };
    dirty = false;
    live = false;
    settle = 0;
    cubeFaces = [];
    pointerDown = false;
    overCube = false;
    constructor() {
        this.ctx = this.canvas.getContext("2d");
        this.visual = this.load();
        this.el.style.background = hexOf(this.world.background);
        const env = {
            bodies: () => this.bodies, camera: this.camera, size: () => this.size, unit: () => this.settings.unit(), snapOn: () => this.settings.snapOn(), gridStep: () => this.settings.gridStep(), workplane: () => null,
        };
        const fx = {
            context: (x, y) => {
                const r = this.canvas.getBoundingClientRect();
                this.hooks.context?.(this.canvas, x + r.left, y + r.top);
            },
            repaint: () => this.schedule(), status: (t) => this.hooks.status(t), selection: () => { this.hooks.selection(); this.schedule(); },
            create: (op, name, shape) => this.hooks.create(op, name, shape), move: (ops) => this.hooks.move(ops), tool: (t) => { this.hooks.tool(t); this.showPrompt(); },
        };
        this.interaction = new Interaction(env, fx);
        this.controls = new VisualControls({ get: () => this.visual, commit: (patch) => this.setVisual(patch, true), preview: (patch) => this.setVisual(patch, false) });
        this.buildBar();
        this.typedBox.addEventListener("keydown", (e) => {
            e.stopPropagation();
            if (e.key === "Enter") {
                e.preventDefault();
                const t = this.typedBox.value;
                this.typedBox.value = "";
                this.interaction.typed(t);
                this.showPrompt();
                this.canvas.focus();
            }
            else if (e.key === "Escape") {
                e.preventDefault();
                this.interaction.key("Escape");
                this.typedBox.value = "";
                this.canvas.focus();
                this.showPrompt();
            }
        });
        this.prompt.append(this.pTitle, this.pStep, this.pText, this.pHint, this.pProblem, this.typedBox);
        this.el.append(this.canvas, this.bar, this.prompt);
        new ResizeObserver(() => this.resize()).observe(this.el);
        const at = (e) => { const r = this.canvas.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
        const ev = (e) => ({ ...at(e), button: (e.button === 1 ? 1 : e.button === 2 ? 2 : 0), shift: e.shiftKey, ctrl: e.ctrlKey || e.metaKey, alt: e.altKey });
        this.canvas.addEventListener("pointerdown", (e) => {
            this.canvas.setPointerCapture(e.pointerId);
            this.canvas.focus();
            const p = at(e);
            if (e.button === 0 && !e.altKey) {
                const face = cubeHit(this.cubeFaces, p.x, p.y);
                if (face) {
                    this.camera.yaw = face.yaw;
                    this.camera.pitch = face.pitch;
                    this.touch();
                    return;
                }
            }
            if (e.button === 0 && !e.altKey && this.previewing)
                return;
            this.pointerDown = true;
            this.live = true;
            const handle = e.button === 0 && !e.altKey && this.interaction.tool.kind === "move" &&
                this.handles.find(h => Math.hypot(p.x - h.x, p.y - h.y) <= 12);
            if (handle)
                this.interaction.beginAxisDrag(p.x, p.y, handle.axis);
            else
                this.interaction.down(ev(e));
            this.showPrompt();
            this.schedule();
        });
        this.canvas.addEventListener("pointermove", (e) => { const p = at(e); this.overCube = !!cubeHit(this.cubeFaces, p.x, p.y); this.interaction.move({ ...p, shift: e.shiftKey, ctrl: e.ctrlKey, alt: e.altKey }); this.updateCursor(); if (this.pointerDown)
            this.live = true; this.showPrompt(); });
        const end = (e) => { if (!this.pointerDown)
            return; this.pointerDown = false; this.interaction.up(ev(e)); this.showPrompt(); this.settleSoon(); };
        this.canvas.addEventListener("pointerup", end);
        this.canvas.addEventListener("pointercancel", () => { this.pointerDown = false; this.interaction.setTool({ kind: "select" }); this.settleSoon(); });
        this.canvas.addEventListener("wheel", (e) => { e.preventDefault(); const p = at(e); this.interaction.wheel(e.deltaY, p.x, p.y); this.touch(); }, { passive: false });
        this.canvas.addEventListener("contextmenu", (e) => e.preventDefault());
    }
    // ------------------------------------------------------------------------------------------------------------ the display
    /** The pointer shows what a press would do: a hand over the view cube, a cross while drawing, a grabbing hand while carrying, a move cross over what is selected. */
    updateCursor() {
        const it = this.interaction;
        this.canvas.style.cursor = this.overCube ? "pointer" : it.creating() ? "crosshair" : it.carrying() ? "grabbing" : it.canGrab() ? "move" : "";
    }
    /** Switch the 3D world (dark or light). Only the colours of the world change; ``save`` remembers the choice. */
    setWorld(id, save = true) {
        this.world = WORLDS[id];
        this.el.style.background = hexOf(this.world.background);
        if (save)
            saveWorld(id);
        this.refreshBar();
        this.schedule();
    }
    load() { try {
        const raw = window.localStorage.getItem(VISUAL_KEY);
        return raw ? normaliseVisual(JSON.parse(raw)) : defaultVisual();
    }
    catch {
        return defaultVisual();
    } }
    /** The same patch the 3D view takes (see ``updatedVisual``); ``save`` is false while a slider is being dragged. */
    setVisual(patch, save) {
        try {
            this.visual = updatedVisual(this.visual, patch);
        }
        catch {
            return;
        }
        if (save) {
            try {
                window.localStorage.setItem(VISUAL_KEY, JSON.stringify(this.visual));
            }
            catch { /* storage may be unavailable: the choice then lasts for this window */ }
        }
        this.controls.update();
        this.visualToggle.textContent = `Display: ${DISPLAY_LABEL[this.visual.mode]}`;
        this.schedule();
    }
    buildBar() {
        const viewButton = h("button", { type: "button", class: "md-viewname", attrs: { title: "Choose a standard view: Top, Bottom, Left, Right, Front, Back or Home", "aria-haspopup": "menu" },
            on: { click: () => this.viewMenu(viewButton) } });
        const projection = h("button", { type: "button", class: "md-projection", attrs: { title: "Switch between perspective and orthographic projection" }, on: { click: () => this.interaction.setOrtho(!this.camera.ortho) } });
        const xray = h("button", { type: "button", class: "md-xray", text: "X-ray", attrs: { "aria-pressed": "false", title: "Select through surfaces: with X-ray on, vertices, edges and faces that are hidden behind others can be picked too" },
            on: { click: () => { this.interaction.xray = !this.interaction.xray; xray.setAttribute("aria-pressed", String(this.interaction.xray)); this.interaction.hover = null; this.schedule(); } } });
        const world = h("button", { type: "button", class: "md-world", on: { click: () => this.setWorld(otherWorld(this.world.id)) } });
        const home = h("button", { type: "button", class: "iconbtn", attrs: { "aria-label": "Home view", title: "Home view" }, on: { click: () => { this.interaction.viewTo("home"); } } }, glyph("home"));
        const fit = h("button", { type: "button", class: "iconbtn", attrs: { "aria-label": "Zoom to fit the whole model", title: "Zoom to fit the whole model (F)" }, on: { click: () => this.fit() } }, glyph("fit"));
        const body = h("div", { class: "visual-body", hidden: true }, this.controls.el);
        this.visualToggle = h("button", { type: "button", class: "visual-toggle", attrs: { "aria-expanded": "false", title: "How the 3D view is drawn: mode, edge thickness, shadows, sun" },
            on: { click: () => { body.hidden = !body.hidden; this.visualToggle.setAttribute("aria-expanded", String(!body.hidden)); } } });
        this.visualToggle.textContent = `Display: ${DISPLAY_LABEL[this.visual.mode]}`;
        const panel = h("div", { class: "visual-panel", attrs: { role: "region", "aria-label": "How the 3D view is drawn" } }, this.visualToggle, body);
        replace(this.bar, h("div", { class: "md-viewgroup" }, viewButton, projection, xray, world, home, fit), panel);
        this.refreshBar = () => {
            viewButton.textContent = `${viewLabel(this.camera)} view`;
            projection.textContent = this.camera.ortho ? "Orthographic" : "Perspective";
            projection.setAttribute("aria-pressed", String(this.camera.ortho));
            const next = WORLDS[otherWorld(this.world.id)];
            world.textContent = `${this.world.label} world`;
            world.title = `The 3D world is ${this.world.label.toLowerCase()}. Click to switch to the ${next.label.toLowerCase()} one.`;
            world.setAttribute("aria-label", `3D world: ${this.world.label.toLowerCase()}. Switch to ${next.label.toLowerCase()}`);
        };
        this.refreshBar();
    }
    refreshBar = () => undefined;
    viewMenu(anchor) {
        const entries = [...standardViews().map((v) => ({ label: v.name, icon: "cube", run: () => this.interaction.viewTo(v.id) })), "separator",
            { label: HOME.name, icon: "home", run: () => this.interaction.viewTo("home") }];
        openMenu(anchor, entries, { label: "Standard views" });
    }
    // ------------------------------------------------------------------------------------------------------------ the scene
    /** Show a new scene. ``fit`` re-frames the camera (the first scene, or "Fit"); otherwise the camera stays where the person put it. */
    handles = [];
    previewing = false;
    displayed;
    setScene(scene, fit, preview = false) {
        this.displayed = scene;
        this.previewing = preview;
        this.interaction.hover = null;
        this.bodies = placeBodies(scene);
        if (!preview)
            this.interaction.selection.prune(this.bodies);
        if (fit)
            this.fit();
        this.schedule();
    }
    fit() { const ortho = this.camera.ortho, c = frameCamera(sceneBounds(this.bodies), ortho); this.camera.target = c.target; this.camera.distance = c.distance; this.touch(); }
    setOrtho(on) { this.interaction.setOrtho(on); }
    extent() { return extentOf(sceneBounds(this.bodies)); }
    /** The selected faces as "body|face" keys, for the operations that take faces (empty unless the level is Face). */
    selectedFaceKeys() {
        const out = new Set();
        const s = this.interaction.selection;
        if (s.mode === "face")
            for (const [body, ids] of s.picked)
                for (const f of ids)
                    out.add(`${body}|${f}`);
        return out;
    }
    setMode(mode) { this.interaction.setMode(mode); }
    setTool(tool) { this.interaction.setTool(tool); this.showPrompt(); }
    key(k, mods = {}) { const used = this.interaction.key(k, mods); if (used)
        this.showPrompt(); return used; }
    resize() {
        const r = this.el.getBoundingClientRect();
        const dpr = window.devicePixelRatio || 1;
        this.size = { w: Math.max(50, Math.round(r.width)), h: Math.max(50, Math.round(r.height)) };
        this.canvas.width = Math.round(this.size.w * dpr);
        this.canvas.height = Math.round(this.size.h * dpr);
        this.canvas.style.setProperty("width", `${this.size.w}px`);
        this.canvas.style.setProperty("height", `${this.size.h}px`);
        this.ctx?.setTransform(dpr, 0, 0, dpr, 0, 0);
        this.schedule();
    }
    /** Something about the camera changed: draw at reduced size now and at full size shortly after. */
    touch() { this.live = true; this.schedule(); this.settleSoon(); }
    settleSoon() { window.clearTimeout(this.settle); this.settle = window.setTimeout(() => { this.live = false; this.schedule(); }, SETTLE_MS); }
    schedule() { if (this.dirty)
        return; this.dirty = true; window.requestAnimationFrame(() => { this.dirty = false; this.draw(); }); }
    /** The prompt panel: what the tool being used wants next, the plane it draws on, and a box for typing a size. */
    showPrompt() {
        const hud = this.interaction.hud();
        this.prompt.hidden = !hud;
        if (!hud)
            return;
        this.pTitle.textContent = hud.title;
        this.pStep.textContent = hud.stages > 1 ? ` · step ${hud.stage} of ${hud.stages}: ${hud.stageName}` : "";
        this.pText.textContent = hud.prompt;
        this.pHint.textContent = `${hud.plane ? `On the ${hud.plane}. ` : ""}${hud.snap}. Esc or a right click cancels, Backspace takes a step back.`;
        this.pProblem.hidden = !hud.problem;
        this.pProblem.textContent = hud.problem ?? "";
    }
    // ------------------------------------------------------------------------------------------------------------ drawing
    /** While a selection is being carried: each body that moves, with its vertices where the pointer has taken them (the picture shows the result before it is sent). */
    carried() {
        const out = new Map(), d = this.interaction.movingBy();
        if (!d)
            return out;
        const sel = this.interaction.selection;
        if (sel.mode === "object") {
            const objects = sel.objects();
            const children = new Map();
            for (const o of this.displayed?.objects ?? [])
                if (o.parent) {
                    const ids = children.get(o.parent) ?? [];
                    ids.push(o.id);
                    children.set(o.parent, ids);
                }
            for (const id of objects)
                for (const child of children.get(id) ?? [])
                    objects.add(child);
            for (const b of this.bodies)
                if (objects.has(b.object))
                    out.set(b.id, shiftedBody(b, d));
            return out;
        }
        for (const b of this.bodies) {
            const ids = sel.ids(b.id);
            if (!ids.size)
                continue;
            const w = shiftedVertices(b, sel.mode, ids, d);
            if (w)
                out.set(b.id, w);
        }
        return out;
    }
    raster(carried) {
        const sel = this.interaction.selection, hover = this.interaction.hover, mode = sel.mode;
        return this.bodies.map((b) => {
            const shown = b.visible && b.objectVisible;
            const out = { id: b.id, world: carried.get(b.id) ?? b.world, indices: b.indices, edges: b.edges, colour: b.colour ?? bodyColour(b.id), hidden: !shown };
            const tri = b.indices.length / 3;
            const picked = sel.picked.get(b.id), hovered = hover && hover.body === b.id ? hover : null;
            if ((picked && picked.size) || hovered || (mode === "object" && carried.has(b.id))) {
                const tint = new Uint8Array(tri);
                if (mode === "object") {
                    if ((picked && picked.size) || carried.has(b.id))
                        tint.fill(1);
                    else if (hovered)
                        tint.fill(2);
                }
                else if (mode === "face")
                    for (let t = 0; t < tri; t++) {
                        const f = b.faceIds[b.triFaces[t]];
                        if (f !== undefined)
                            tint[t] = picked?.has(f) ? 1 : hovered && hovered.id === f ? 2 : 0;
                    }
                out.triTint = tint;
            }
            return out;
        });
    }
    overlay(accent, ink, carried) {
        const lines = [];
        const points = [];
        const it = this.interaction, sel = it.selection, hover = it.hover, mode = sel.mode;
        const sel3 = [0.91, 0.35, 0.05], hov3 = [0.1, 0.55, 0.85];
        // the grid on the construction plane, then the world axes
        const world = this.world;
        if (this.settings.showGrid()) {
            for (const l of it.gridLinesNow())
                lines.push({ a: l.a, b: l.b, colour: l.major ? world.gridMajor : world.gridMinor, width: l.major ? 1.1 : 0.8, alpha: l.major ? world.gridMajorAlpha : world.gridMinorAlpha, depthTest: true });
        }
        const len = Math.max(1, this.extent() / 6);
        lines.push({ a: [0, 0, 0], b: [len, 0, 0], colour: world.axisX, width: 1.6, depthTest: false }, { a: [0, 0, 0], b: [0, len, 0], colour: world.axisY, width: 1.6, depthTest: false }, { a: [0, 0, 0], b: [0, 0, len], colour: world.axisZ, width: 1.6, depthTest: false });
        // sub-element levels show the wire of the bodies being edited and what is selected or under the pointer (where the pointer is carrying them, in their new place)
        const delta = it.movingBy();
        const W = (b) => carried.get(b.id) ?? b.world;
        const pos = (b, id, idx) => { const i = idx.get(id); if (i === undefined)
            return null; const w = W(b); return [w[i * 3], w[i * 3 + 1], w[i * 3 + 2]]; };
        const locked = new Set(this.displayed?.objects.filter(o => o.locked || o.pinned).map(o => o.id));
        const amber = [0.98, 0.72, 0.12];
        for (const [i, b] of this.bodies.entries()) {
            if (!b.visible || !b.objectVisible)
                continue;
            const pins = this.displayed?.bodies[i]?.pins;
            if (!locked.has(b.object) && !Object.values(pins ?? {}).some(ids => ids.length))
                continue;
            const topo = buildTopology(b), idx = new Map(b.vertexIds.map((v, j) => [v, j]));
            const edges = new Set(locked.has(b.object) ? topo.edgeVertices.keys() : pins?.edge);
            for (const face of pins?.face ?? [])
                for (const e of topo.faceEdges.get(face) ?? [])
                    edges.add(e);
            for (const e of edges) {
                const pair = topo.edgeVertices.get(e);
                if (!pair)
                    continue;
                const a = pos(b, pair[0], idx), c = pos(b, pair[1], idx);
                if (a && c)
                    lines.push({ a, b: c, colour: amber, width: 5, depthTest: true });
            }
            for (const v of pins?.vertex ?? []) {
                const p = pos(b, v, idx);
                if (p)
                    points.push({ p, colour: amber, size: 12 });
            }
        }
        if (mode !== "object") {
            for (const b of this.bodies) {
                if (!(b.visible && b.objectVisible))
                    continue;
                if (!(sel.picked.has(b.id) || sel.active === b.id || (hover && hover.body === b.id)))
                    continue;
                const w = W(b);
                for (let e = 0; e + 1 < b.edges.length; e += 2) {
                    const ia = b.edges[e], ic = b.edges[e + 1];
                    lines.push({ a: [w[ia * 3], w[ia * 3 + 1], w[ia * 3 + 2]], b: [w[ic * 3], w[ic * 3 + 1], w[ic * 3 + 2]], colour: ink, width: 1, alpha: 0.7, depthTest: true });
                }
                if (mode === "vertex" && b.vertexIds.length < 6000)
                    for (let i = 0; i < b.vertexIds.length; i++)
                        points.push({ p: [w[i * 3], w[i * 3 + 1], w[i * 3 + 2]], colour: world.id === "dark" ? [0.62, 0.66, 0.74] : [0.35, 0.4, 0.5], size: 4, depthTest: true });
            }
            for (const b of this.bodies) {
                const ids = sel.picked.get(b.id);
                if (!ids || !ids.size)
                    continue;
                const topo = buildTopology(b), idx = new Map(b.vertexIds.map((v, i) => [v, i]));
                const edgeIds = new Set();
                if (mode === "edge")
                    ids.forEach((e) => edgeIds.add(e));
                else if (mode === "face")
                    for (const f of ids)
                        for (const e of topo.faceEdges.get(f) ?? [])
                            edgeIds.add(e);
                for (const e of edgeIds) {
                    const v = topo.edgeVertices.get(e);
                    if (!v)
                        continue;
                    const a = pos(b, v[0], idx), c = pos(b, v[1], idx);
                    if (a && c)
                        lines.push({ a, b: c, colour: sel3, width: 2.6, depthTest: delta === null });
                }
                if (mode === "vertex")
                    for (const v of ids) {
                        const p = pos(b, v, idx);
                        if (p)
                            points.push({ p, colour: sel3, size: 8, depthTest: delta === null });
                    }
            }
            if (hover && hover.kind === mode) {
                const b = this.bodies.find((x) => x.id === hover.body);
                if (b) {
                    const topo = buildTopology(b), idx = new Map(b.vertexIds.map((v, i) => [v, i]));
                    if (mode === "vertex") {
                        const p = pos(b, hover.id, idx);
                        if (p)
                            points.push({ p, colour: hov3, size: 9 });
                    }
                    else if (mode === "edge") {
                        const v = topo.edgeVertices.get(hover.id);
                        if (v) {
                            const a = pos(b, v[0], idx), c = pos(b, v[1], idx);
                            if (a && c)
                                lines.push({ a, b: c, colour: hov3, width: 3 });
                        }
                    }
                }
            }
        }
        // the shape being drawn
        const pre = it.preview();
        if (pre) {
            for (const [a, b] of pre.segments)
                lines.push({ a, b, colour: accent, width: 2, depthTest: false });
            for (const p of pre.points)
                points.push({ p, colour: accent, size: 6, depthTest: false });
            if (pre.marker)
                points.push({ p: pre.marker, colour: accent, size: 7, depthTest: false });
        }
        return { lines, points };
    }
    draw() {
        const g = this.ctx;
        if (!g)
            return;
        const t0 = performance.now();
        const { w, h: ht } = this.size;
        const style = getComputedStyle(this.el);
        const world = this.world, bg = world.background, edge = world.edge;
        const accent = parseColour(style.getPropertyValue("--md-pick"), [0.91, 0.35, 0.05]), ink = edge;
        const carried = this.carried();
        let total = 0;
        for (const b of this.bodies)
            if (b.visible && b.objectVisible)
                total += b.indices.length / 3;
        const scale = this.live ? 0.5 : 1;
        const step = this.live && total > MAX_TRIANGLES_LIVE ? Math.ceil(total / MAX_TRIANGLES_LIVE) : 1;
        const rw = Math.max(40, Math.round(w * scale)), rh = Math.max(40, Math.round(ht * scale));
        const { lines, points } = this.overlay(accent, ink, carried);
        const f = renderFrame({ bodies: this.raster(carried), camera: this.camera, width: rw, height: rh, extent: Math.max(1, this.extent()), visual: this.visual, background: bg, edgeColour: edge,
            selectedColour: [0.91, 0.35, 0.05], hoverColour: [0.1, 0.55, 0.85], decimate: step, lines, points, ...(this.live ? { shadowSize: 512 } : {}) });
        this.paper.width = f.width;
        this.paper.height = f.height;
        const pctx = this.paper.getContext("2d");
        if (!pctx)
            return;
        pctx.putImageData(new ImageData(f.pixels, f.width, f.height), 0, 0);
        g.clearRect(0, 0, w, ht);
        g.imageSmoothingEnabled = scale < 1;
        g.drawImage(this.paper, 0, 0, w, ht);
        const inkCss = world.ink;
        // the view cube, the same one the 3D view draws (its faces are pale in either world, so its text is always dark)
        this.cubeFaces = paintViewCube(g, cameraMatrices(this.camera, w, ht, Math.max(1, this.extent())).view, w, { font: "system-ui, sans-serif", ink: WORLDS.light.ink, border: "rgba(60,70,85,0.7)" }, standardViews());
        this.labels(g, inkCss);
        if (this.interaction.marquee) {
            const m = this.interaction.marquee;
            g.save();
            g.strokeStyle = m.x1 < m.x0 ? "#24b47e" : css(accent);
            g.fillStyle = world.marqueeFill;
            g.setLineDash(m.x1 < m.x0 ? [5, 4] : []);
            g.lineWidth = 1;
            g.fillRect(Math.min(m.x0, m.x1), Math.min(m.y0, m.y1), Math.abs(m.x1 - m.x0), Math.abs(m.y1 - m.y0));
            g.strokeRect(Math.min(m.x0, m.x1), Math.min(m.y0, m.y1), Math.abs(m.x1 - m.x0), Math.abs(m.y1 - m.y0));
            g.restore();
        }
        if (!this.bodies.length && !this.interaction.creating()) {
            g.fillStyle = inkCss;
            g.font = "14px system-ui, sans-serif";
            g.textAlign = "center";
            g.fillText("Nothing here yet. Choose a shape under Create, then draw it in the view.", w / 2, ht - 28);
        }
        if (step > 1) {
            g.fillStyle = inkCss;
            g.font = "12px system-ui, sans-serif";
            g.textAlign = "left";
            g.fillText(`Showing every ${step}th face while you move the view (${Math.round(total).toLocaleString()} faces).`, 8, ht - 8);
        }
        this.refreshBar();
        this.last = { triangles: f.triangles, edges: f.edges, mode: this.visual.mode, shadows: f.shadows, decimated: step, ms: performance.now() - t0 };
        if (!this.live && this.interaction.updateHover()) {
            this.hooks.hover(this.interaction.hover);
            this.updateCursor();
            this.schedule();
        }
    }
    /** Dimension labels of the shape being drawn, and the length of the move in progress. */
    labels(g, inkCss) {
        const { w, h: ht } = this.size, vp = cameraMatrices(this.camera, w, ht, Math.max(1, this.extent())).viewProjection;
        const screen = (p) => { const [x, y, , ww] = transform(vp, p); if (!(ww > 0))
            return null; return [(x / ww * 0.5 + 0.5) * w, (1 - (y / ww * 0.5 + 0.5)) * ht]; };
        this.handles = [];
        const centre = !this.previewing && this.interaction.tool.kind === "move" ? this.interaction.centroid() : null;
        if (centre) {
            const shift = this.interaction.movingBy() ?? [0, 0, 0];
            const origin = [centre[0] + shift[0], centre[1] + shift[1], centre[2] + shift[2]];
            const start = screen(origin);
            const step = Math.max(1, this.camera.distance) * 0.001;
            g.save();
            g.textAlign = "center";
            g.textBaseline = "middle";
            g.font = "bold 12px system-ui";
            if (start)
                for (const axis of [0, 1, 2]) {
                    const point = [...origin];
                    point[axis] += step;
                    const end = screen(point);
                    if (!end)
                        continue;
                    const dx = end[0] - start[0], dy = end[1] - start[1], length = Math.hypot(dx, dy);
                    if (length < 0.01)
                        continue;
                    const x = start[0] + 62 * dx / length, y = start[1] + 62 * dy / length;
                    this.handles.push({ x, y, axis });
                    g.strokeStyle = g.fillStyle = ["#c52f3f", "#197440", "#225ace"][axis];
                    g.lineWidth = 3;
                    g.beginPath();
                    g.moveTo(...start);
                    g.lineTo(x, y);
                    g.stroke();
                    g.beginPath();
                    g.arc(x, y, 10, 0, Math.PI * 2);
                    g.fill();
                    g.fillStyle = "#fff";
                    g.fillText("XYZ"[axis], x, y);
                }
            g.restore();
        }
        const hud = this.interaction.hud();
        g.save();
        g.font = "600 12px system-ui, sans-serif";
        g.textAlign = "center";
        g.textBaseline = "middle";
        const tag = (text, p) => {
            const tw = g.measureText(text).width + 10;
            g.fillStyle = this.world.tagFill;
            g.strokeStyle = this.world.tagBorder;
            g.lineWidth = 1;
            g.beginPath();
            g.rect(p[0] - tw / 2, p[1] - 10, tw, 20);
            g.fill();
            g.stroke();
            g.fillStyle = this.world.tagInk;
            g.fillText(text, p[0], p[1]);
        };
        for (const l of hud?.labels ?? []) {
            const p = screen(l.at);
            if (p)
                tag(l.text, p);
        }
        const d = this.interaction.movingBy();
        if (d) {
            const axis = this.interaction.moveAxis();
            tag(`${axis ? `${axis} only · ` : ""}Δ ${d.map((v) => +v.toFixed(3)).join(", ")} ${this.settings.unit()}`, [w / 2, 24]);
        }
        g.restore();
    }
    /** The visual mode shown on the toggle, for the status bar and tests. */
    displayLabel() { return DISPLAY_LABEL[this.visual.mode]; }
    levelLabel() { return MODE_LABEL[this.interaction.selection.mode]; }
}
