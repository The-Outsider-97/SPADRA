/** The 3D model view: a WebGL renderer for the tessellated SGEO model, an orbit camera, picking, a view cube and wall placement.
 *  The geometry drawn is exactly what the server tessellated; nothing here invents shapes. */
import { h } from "../../../tools/web/src/dom.js";
import { glyph } from "../../../tools/web/src/icons.js";
import { toast } from "../../../tools/web/src/ui.js";
import { cameraEye, cameraMatrices, centreOf, cross, featureEdges, HOME_VIEW, lookAround, normalise, orbitAbout, rayPlaneZ, rayThrough, rayTriangle, sub, transform, viewerDirection, walk, zoomAt, } from "./math3d.js";
import { cssColor, rgba, hexRgb01, withAlpha } from "./palette.js";
import { niceStep, snapToGrid, wallCentreShift } from "./geom2d.js";
import { addLayerDialog } from "./dialogs.js";
import { canMove, groundOffset, isStill, liftOffset, moveLabel } from "./element_move.js";
import { downpipeComponentsDialog } from "./gutters.js";
import { dragAngle, leafPoint, partOfFace } from "./assembly.js";
import { MeasureTool } from "./measure_ui.js";
import { regulationDialog } from "./regulation_ui.js";
import { ALERT_STYLE, alertBox, alertDistance, alertColor, alertFillAlpha } from "./regulation_alerts.js";
import { meshArrays } from "./snapshot_render.js";
import { VisualControls } from "./visual_ui.js";
import { boxSelect, boxStatus, combine, isCrossing, onScreen } from "./box_select.js";
import { edgeOffsetFactor, EdgeRenderer, GlUnavailable, placeholderShadowTexture, ShadowPass } from "./visual_gl.js";
import { cubeHit, paintViewCube } from "./view_cube.js";
import { standardViews } from "./view_presets.js";
import { edgePixels, FLAT_SHADOW_KEEP, MESH_FS, MESH_VS, MODE_LABEL, renderPlan } from "./visual_shading.js";
const MM_PER = { mm: 1, cm: 10, m: 1000 };
const MATERIAL_COLOR = {
    Concrete: [0.72, 0.73, 0.75], Timber: [0.70, 0.50, 0.30], Glass: [0.55, 0.75, 0.88], Masonry: [0.72, 0.42, 0.34], Steel: [0.50, 0.56, 0.64], Plasterboard: [0.92, 0.91, 0.88],
};
const FALLBACK_COLOR = [0.75, 0.75, 0.78];
const VOID_COLOR = [0.86, 0.30, 0.30];
const VOID_ALPHA = 0.3;
const PITCH_LIMIT = Math.PI / 2 - 0.02;
const SHADOW_MAP_SIZE = 2048;
const IDENTITY = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
/** What a related element is tinted when something it is linked to or grouped with is selected: colour and strength by role. */
const ROLE_TINT = {
    parent: { colour: [0.88, 0.55, 0.05], amount: 0.5 }, ancestor: { colour: [0.88, 0.55, 0.05], amount: 0.28 },
    child: { colour: [0.12, 0.62, 0.55], amount: 0.5 }, descendant: { colour: [0.12, 0.62, 0.55], amount: 0.28 },
    group: { colour: [0.58, 0.37, 0.82], amount: 0.3 },
};
export class ModelView {
    store;
    el;
    gl;
    canvas;
    overlay;
    octx;
    hud;
    layerControls = h("div", { class: "layer-controls", attrs: { "aria-label": "Add layer on selected faces" } });
    // Anchor only; this is not an actionable control or tab stop.
    contextAnchor = h("span", { attrs: { "aria-hidden": "true" } });
    levelSelect;
    hudGroups = [];
    fields = {};
    polyPts = [];
    openingAt = null;
    pendingTool = "";
    visualControls;
    visualPanel;
    edges = null;
    shadow = null;
    shadowPlaceholder = null;
    /** What this view draws now, for the tests and the status of the render: the mode and whether a shadow map was drawn. */
    lastRender = { mode: "", shadows: false, edgePx: 0, shadowDraws: 0 };
    shadowDraws = 0;
    meshProgram = null;
    lineProgram = null;
    gridBuffer = null;
    axisBuffer = null; // the world X and Y axes on the ground: two lines, X then Y
    alertBuffer = null;
    alertSerial = -1;
    alertMap = null;
    alertBoxes = [];
    gridCount = 0;
    drawables = [];
    /** The element being carried by its ✥ handle and how far, drawn as a dashed box until it is let go; ``cancelMove`` is set only during such a drag (Esc). */
    moving = null;
    cancelMove = null;
    bounds = null;
    sceneRevision = -1;
    /** Counts every time the drawn geometry is replaced (also for an animation frame, whose revision does not change): a shadow map is valid for one serial. */
    sceneSerial = 0;
    width = 1;
    height = 1;
    frame = 0;
    cam = { ...HOME_VIEW, distance: 30, target: [0, 0, 0], ortho: true };
    extent = 10;
    panMode = false;
    orbitButton = null;
    gesture = null;
    /** True only while a frame is being captured for export: no selection tint, hover or overlay. */
    clean = false;
    hover = null;
    wallStart = null;
    ground = null;
    cubeFaces = [];
    matrices = null;
    measure = null;
    constructor(store) {
        this.store = store;
        this.canvas = h("canvas", { class: "view-canvas", attrs: { "aria-hidden": "true" } });
        this.overlay = h("canvas", { class: "view-overlay", attrs: { tabindex: "0", "aria-label": "3D model view" } });
        this.overlay.spadraView = this; // read by the browser tests (see screenOf)
        const octx = this.overlay.getContext("2d");
        if (!octx)
            throw new Error("This browser cannot draw on a canvas.");
        this.octx = octx;
        this.gl = this.canvas.getContext("webgl2", { antialias: true, alpha: false });
        this.levelSelect = h("select", { attrs: { "aria-label": "Level for new walls" } });
        const num = (key, label, value, min, step) => {
            const input = h("input", { type: "number", value, min, step, attrs: { "aria-label": label } });
            this.fields[key] = input;
            return h("label", {}, label, input);
        };
        const pick = (key, label, options) => {
            const select = h("select", { attrs: { "aria-label": label } }, ...options.map(([value, text]) => h("option", { value, text })));
            this.fields[key] = select;
            return h("label", {}, label, select);
        };
        const group = (tool, hint, ...inputs) => h("div", { class: "hud-group", hidden: true, data: { tool } }, ...inputs, h("span", { class: "muted", text: hint }));
        this.hudGroups = [
            group("wall", "Click two points. Shift keeps it straight. Esc ends.", num("wall.height", "Height (m)", "3.2", "0.1", "0.1"), num("wall.thickness", "Thickness (mm)", "250", "10", "10"), pick("wall.reference", "Reference line", [["near", "Near face"], ["centre", "Centre"], ["far", "Far face"]]), num("wall.offset", "Offset (mm)", "0", "-100000", "10")),
            group("door", "Click on a wall to place a door.", num("door.width", "Width (mm)", "900", "100", "50"), num("door.height", "Height (mm)", "2100", "100", "50")),
            group("window", "Click on a wall to place a window.", num("window.width", "Width (mm)", "1200", "100", "50"), num("window.height", "Height (mm)", "1200", "100", "50"), num("window.sill", "Sill (mm)", "900", "0", "50")),
            group("reference_polyline", "Pick reference vertices. Enter or double-click finishes, Esc cancels."),
            group("floor", "Click the corners. Enter or double-click finishes, Esc cancels.", num("floor.thickness", "Thickness (mm)", "200", "10", "10")),
            group("roof", "Click the corners (four, at right angles, for a shed, gable or hip roof). Enter or double-click finishes. Change the type and the pitch later in Properties.", pick("roof.kind", "Roof", [["flat", "Flat"], ["shed", "Shed"], ["gable", "Gable"], ["hip", "Hip"]]), num("roof.pitch", "Pitch (°)", "30", "1", "1"), num("roof.thickness", "Thickness (mm)", "200", "10", "10")),
            group("section", "Click the two ends of the section line. It looks to the left of the line you draw. Esc cancels."),
            group("column", "Click where the column goes. Esc ends.", num("column.top", "Top above level (m)", "3.0", "0.1", "0.1"), num("column.width", "Width (mm)", "300", "10", "10"), num("column.depth", "Depth (mm)", "300", "10", "10")),
            group("beam", "Click two points. Esc ends. Profile sizes are nominal table sizes: check them against your supplier's table.", num("beam.top", "Top above level (m)", "3.0", "0.1", "0.1"), pick("beam.profile", "Profile", [["rect", "Rectangular"]]), pick("beam.size", "Size", [["", ""]]), num("beam.width", "Width (mm)", "200", "10", "10"), num("beam.depth", "Depth (mm)", "400", "10", "10"), num("beam.roll", "Roll (°)", "0", "-360", "90")),
        ];
        void this.loadProfiles();
        for (const [key, option] of [["wall.height", "height"], ["wall.thickness", "thickness"]]) { // the wall options are shared with the plan's wall tool
            const input = this.fields[key];
            input?.addEventListener("input", () => { const n = Number(input.value); if (n > 0)
                this.store.wallOptions[option] = n; });
        }
        const wallRef = this.fields["wall.reference"], wallOffset = this.fields["wall.offset"];
        if (wallRef)
            wallRef.value = this.store.wallOptions.reference;
        wallRef?.addEventListener("change", () => { this.store.wallOptions.reference = wallRef.value; this.draw(); });
        wallOffset?.addEventListener("input", () => { const n = Number(wallOffset.value); if (wallOffset.value !== "" && Number.isFinite(n)) {
            this.store.wallOptions.offset = n;
            this.draw();
        } });
        const roof = this.store.roofOptions;
        const roofKind = this.fields["roof.kind"];
        roofKind?.addEventListener("change", () => { roof.kind = roofKind.value; });
        for (const [key, field] of [["roof.pitch", "pitch"], ["roof.thickness", "thickness"]]) {
            const input = this.fields[key];
            input?.addEventListener("input", () => { const n = Number(input.value); if (Number.isFinite(n) && n > 0)
                roof[field] = n; });
        }
        this.hud = h("div", { class: "wall-hud", hidden: true }, h("label", {}, "Level", this.levelSelect), ...this.hudGroups);
        const rail = h("div", { class: "view-rail", attrs: { role: "toolbar", "aria-label": "View tools" } }, this.railButton("home", "Home view", () => { this.home(); }), this.railButton("search", "Zoom to selection", () => { this.zoomSelection(); }), this.railButton("pan", "Pan (hold the right mouse button, or toggle here)", (b) => { this.panMode = !this.panMode; b.setAttribute("aria-pressed", String(this.panMode)); }), this.orbitButton = this.railButton("orbit", "Orbit around the selected element (turn off to orbit around the point in the middle of the view)", () => { this.store.setOrbitSelection(!this.store.orbitSelection); this.orbitButton?.setAttribute("aria-pressed", String(this.store.orbitSelection)); }), this.railButton("fit", "Zoom to fit the whole model", () => { this.fit(); }));
        const unavailable = h("div", { class: "view-unavailable", hidden: !!this.gl, text: "3D view needs WebGL 2, which this browser does not provide. The model, properties and exports still work." });
        this.contextAnchor.style.cssText = "position:absolute;width:1px;height:1px;opacity:0;pointer-events:none;padding:0;border:0";
        this.visualControls = new VisualControls({ get: () => this.store.activeVisual(), commit: (patch) => { void this.store.setVisual(patch); }, preview: (patch) => this.store.previewVisual(patch) });
        // Closed, the panel is one small button in the top right corner, so it never covers the model; open, it lists the modes and only the controls the mode uses.
        const body = h("div", { class: "visual-body", hidden: true }, this.visualControls.el);
        const toggle = h("button", { type: "button", class: "visual-toggle", attrs: { "aria-expanded": "false", title: "How the 3D view is drawn: mode, edge thickness, shadows, sun" },
            on: { click: () => { body.hidden = !body.hidden; toggle.setAttribute("aria-expanded", String(!body.hidden)); } } });
        const showMode = () => { toggle.textContent = `Display: ${MODE_LABEL[this.store.activeVisual().mode]}`; };
        const visualPanel = h("div", { class: "visual-panel", attrs: { role: "region", "aria-label": "How the 3D view is drawn" } }, toggle, body);
        this.visualPanel = visualPanel;
        showMode();
        this.store.visualChanged.on(() => { this.visualControls.update(); showMode(); this.draw(); });
        this.el = h("div", { class: "canvas-wrap" }, this.canvas, this.overlay, this.layerControls, this.hud, rail, visualPanel, unavailable, this.contextAnchor);
        if (this.gl)
            this.setup(this.gl);
        this.measure = new MeasureTool({ store: this.store, el: this.el, project: (p) => this.project(p), redraw: () => this.draw(),
            hit: (x, y) => { const c = this.hitCandidates(x, y)[0]; return c ? { id: c.id, point: c.point } : null; } });
        new ResizeObserver(() => this.resize()).observe(this.el);
        this.bind();
    }
    railButton(icon, label, run) {
        const button = h("button", { class: "iconbtn rail-btn", type: "button", attrs: { "aria-label": label, title: label }, on: { click: () => run(button) } }, glyph(icon));
        return button;
    }
    // ------------------------------------------------------------------------------------------------------------- GL setup
    compile(gl, vs, fs) {
        const make = (type, src) => {
            const sh = gl.createShader(type);
            if (!sh)
                return null;
            gl.shaderSource(sh, src);
            gl.compileShader(sh);
            if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
                console.error(gl.getShaderInfoLog(sh));
                return null;
            }
            return sh;
        };
        const v = make(gl.VERTEX_SHADER, vs), f = make(gl.FRAGMENT_SHADER, fs);
        const prog = gl.createProgram();
        if (!v || !f || !prog)
            return null;
        gl.attachShader(prog, v);
        gl.attachShader(prog, f);
        gl.linkProgram(prog);
        if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
            console.error(gl.getProgramInfoLog(prog));
            return null;
        }
        return prog;
    }
    setup(gl) {
        this.meshProgram = this.compile(gl, MESH_VS, MESH_FS); // the same shader the snapshot renderer draws with
        this.lineProgram = this.compile(gl, `#version 300 es
      in vec3 a_pos; uniform mat4 u_vp; void main() { gl_Position = u_vp * vec4(a_pos, 1.0); }`, `#version 300 es
      precision highp float; uniform vec4 u_color; out vec4 o; void main() { o = u_color; }`);
        try {
            this.edges = new EdgeRenderer(gl);
        }
        catch (error) {
            if (!(error instanceof GlUnavailable))
                throw error;
            console.error(error.message);
        }
        this.gridBuffer = gl.createBuffer();
        this.axisBuffer = gl.createBuffer();
        this.alertBuffer = gl.createBuffer();
        gl.enable(gl.DEPTH_TEST);
        gl.enable(gl.POLYGON_OFFSET_FILL);
        gl.polygonOffset(1, 1); // so edges drawn on the faces are not eaten by them
    }
    // ------------------------------------------------------------------------------------------------------------- scene
    setScene(scene) {
        // Frame the model the first time it has content (a new project is empty, so the first wall would otherwise land off screen).
        // (While an animation exists the view can legitimately be empty for a moment, when everything is hidden; the camera must not jump then.)
        const first = this.sceneRevision < 0 || (this.drawables.length === 0 && !this.store.animation?.animation && (scene?.objects.length ?? 0) > 0);
        this.sceneRevision = scene?.revision ?? -1;
        this.sceneSerial++;
        this.disposeDrawables();
        this.bounds = scene?.bounds ?? null;
        const gl = this.gl;
        if (scene && gl) {
            for (const o of scene.objects) {
                const pos = [];
                for (const f of o.faces) {
                    const [i, j, k] = f;
                    const a = o.vertices[i ?? -1], b = o.vertices[j ?? -1], c = o.vertices[k ?? -1];
                    if (!a || !b || !c)
                        continue;
                    const n = normalise(cross(sub(b, a), sub(c, a)));
                    pos.push(...a, ...n, ...b, ...n, ...c, ...n);
                }
                const edges = [], lines = [];
                for (const [p, q] of featureEdges(o.vertices, o.faces)) {
                    const a = o.vertices[p], b = o.vertices[q];
                    if (a && b) {
                        edges.push(...a, ...b);
                        lines.push([a, b]);
                    }
                }
                const tri = gl.createBuffer(), edge = gl.createBuffer();
                if (!tri || !edge)
                    continue;
                gl.bindBuffer(gl.ARRAY_BUFFER, tri);
                gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(pos), gl.STATIC_DRAW);
                gl.bindBuffer(gl.ARRAY_BUFFER, edge);
                gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(edges), gl.STATIC_DRAW);
                let zMin = Infinity, zMax = -Infinity;
                for (const v of o.vertices) {
                    zMin = Math.min(zMin, v[2]);
                    zMax = Math.max(zMax, v[2]);
                }
                this.drawables.push({ id: o.id, name: o.name, material: o.material, color: o.color ?? null, layerColors: o.layer_colors ?? [],
                    gradient: o.gradient ?? null, layerGradients: o.layer_gradients ?? null,
                    zMin: Number.isFinite(zMin) ? zMin : 0, zMax: Number.isFinite(zMax) ? zMax : 1,
                    ridgeHandle: o.ridge_handle ?? null, category: o.category, tri, triCount: pos.length / 6, edge, edgeCount: edges.length / 3, lines, verts: o.vertices, faces: o.faces, layerPoints: o.layer_points ?? [], components: o.components ?? [], doorHandles: o.door_handles ?? [] });
            }
        }
        this.buildGrid();
        this.refreshLevels();
        this.visualControls.update();
        if (first || !scene)
            this.fit();
        this.draw();
    }
    /** Free every GPU object this view holds (buffers, programs, the shadow map). The view is not usable afterwards. */
    dispose() {
        const gl = this.gl;
        if (!gl)
            return;
        if (this.frame) {
            cancelAnimationFrame(this.frame);
            this.frame = 0;
        }
        if (this.alertBuffer) {
            gl.deleteBuffer(this.alertBuffer);
            this.alertBuffer = null;
        }
        this.alertBoxes = [];
        this.alertMap = null;
        this.disposeDrawables();
        this.shadow?.dispose();
        this.shadow = null;
        this.edges?.dispose();
        this.edges = null;
        if (this.shadowPlaceholder) {
            gl.deleteTexture(this.shadowPlaceholder);
            this.shadowPlaceholder = null;
        }
        if (this.gridBuffer) {
            gl.deleteBuffer(this.gridBuffer);
            this.gridBuffer = null;
        }
        if (this.axisBuffer) {
            gl.deleteBuffer(this.axisBuffer);
            this.axisBuffer = null;
        }
        if (this.meshProgram) {
            gl.deleteProgram(this.meshProgram);
            this.meshProgram = null;
        }
        if (this.lineProgram) {
            gl.deleteProgram(this.lineProgram);
            this.lineProgram = null;
        }
    }
    disposeDrawables() {
        const gl = this.gl;
        if (gl)
            for (const d of this.drawables) {
                gl.deleteBuffer(d.tri);
                gl.deleteBuffer(d.edge);
            }
        this.drawables = [];
    }
    refreshLevels() {
        const keep = this.levelSelect.value;
        while (this.levelSelect.firstChild)
            this.levelSelect.removeChild(this.levelSelect.firstChild);
        for (const l of this.store.levels)
            this.levelSelect.appendChild(h("option", { value: l.id, text: `${l.name} (${l.elevation} m)` }));
        if (keep && this.store.levels.some((l) => l.id === keep))
            this.levelSelect.value = keep;
    }
    /** The ground grid and the world axes for the model's extent: line end points (x, y, z) and the axes' reach. */
    gridGeometry() {
        const [lo, hi] = this.bounds ?? [[-10, -10, 0], [10, 10, 0]];
        const span = Math.max(hi[0] - lo[0], hi[1] - lo[1], 10);
        let step = span > 80 ? 10 : span > 30 ? 5 : span > 12 ? 2 : 1;
        const fixed = this.store.gridSpacingMm === null ? null : this.store.gridSpacingMm / 1000; // a fixed spacing: lines at 1, 2, 5, 10... times it, never finer than the view can show
        if (fixed)
            step = fixed * (step / fixed > 1 ? niceStep(step / fixed) : 1);
        const cx = Math.round((lo[0] + hi[0]) / 2 / step), cy = Math.round((lo[1] + hi[1]) / 2 / step); // in whole steps, so every line is a multiple of the step from the world origin
        const n = Math.min(400, Math.ceil((span * 0.9) / step));
        const pts = [];
        for (let i = -n; i <= n; i++) {
            const x = (cx + i) * step, y = (cy + i) * step, x0 = (cx - n) * step, x1 = (cx + n) * step, y0 = (cy - n) * step, y1 = (cy + n) * step;
            pts.push(x, y0, 0, x, y1, 0, x0, y, 0, x1, y, 0);
        }
        const reach = Math.max(Math.abs(cx) + n, Math.abs(cy) + n, 10) * step; // the axes run through the origin as far as the grid reaches from it
        return { pts, axes: [-reach, 0, 0, reach, 0, 0, 0, -reach, 0, 0, reach, 0] };
    }
    buildGrid() {
        const gl = this.gl;
        if (!gl || !this.gridBuffer)
            return;
        const { pts, axes } = this.gridGeometry();
        this.gridCount = pts.length / 3;
        gl.bindBuffer(gl.ARRAY_BUFFER, this.gridBuffer);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(pts), gl.STATIC_DRAW);
        if (this.axisBuffer) {
            gl.bindBuffer(gl.ARRAY_BUFFER, this.axisBuffer);
            gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(axes), gl.STATIC_DRAW);
        }
    }
    /** What an offscreen snapshot needs from this view, as plain copies: the meshes with their colours, the camera and the theme. The snapshot is drawn elsewhere
     *  (``snapshot_render.ts``) at the size asked for, so nothing here is resized, redrawn or changed. Null where the browser has no WebGL 2. */
    snapshotInput() {
        if (!this.gl)
            return null;
        const items = this.drawables.map((d) => {
            const { positions, edges } = meshArrays(d.verts, d.faces, featureEdges(d.verts, d.faces));
            const split = d.layerColors.length && d.layerColors.reduce((n, x) => n + x.count * 3, 0) === d.triCount
                ? d.layerColors.map((x) => ({ count: x.count * 3, color: x.color })) : [{ count: d.triCount, color: d.color }];
            const parts = split.map((part, index) => {
                const g = d.layerGradients?.[index] ?? d.gradient;
                const hex = part.color && /^#[0-9a-f]{6}$/i.test(part.color) ? part.color : null;
                const color = hex ? hexRgb01(hex) : MATERIAL_COLOR[d.material ?? ""] ?? FALLBACK_COLOR;
                return { count: part.count, color, gradient: g ? { top: hexRgb01(g.top), bottom: hexRgb01(g.bottom), position: g.position / 100, fade: g.fade_width / 100, abrupt: g.transition === "abrupt" } : null };
            });
            return { id: d.id, construction: d.category === "void", positions, edges, parts, zMin: d.zMin, zMax: d.zMax };
        });
        const { pts, axes } = this.gridGeometry();
        const c = (name, fallback) => { const [r, g, b] = this.parseColor(this.css(name, fallback)); return [r, g, b]; };
        return { items, visual: structuredClone(this.store.activeVisual()), viewHeight: this.height, bounds: this.bounds, camera: { ...this.cam, target: [...this.cam.target] }, extent: this.extent, grid: new Float32Array(pts), axes: new Float32Array(axes),
            colours: { paper: c("--paper", "#ffffff"), ink: c("--ink", "#1a1d23"), grid: c("--grid-major", "#cfd4dc"), axisX: c("--axis-x", "#d9483b"), axisY: c("--axis-y", "#3aa655") } };
    }
    /** Width over height of the view on screen, for "same as the view" snapshots. */
    viewAspect() { return this.width / Math.max(1, this.height); }
    // ------------------------------------------------------------------------------------------------------------ camera
    home() { this.cam.yaw = HOME_VIEW.yaw; this.cam.pitch = HOME_VIEW.pitch; this.fit(); }
    fit() {
        const [lo, hi] = this.bounds ?? [[-10, -10, 0], [10, 10, 3]];
        this.cam.target = [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2];
        const radius = Math.max(Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2, 1);
        this.extent = radius;
        this.cam.distance = radius * 2.9;
        this.draw();
    }
    zoomSelection() {
        const ids = this.selectedIds();
        const picked = this.drawables.filter((d) => ids.includes(d.id));
        if (!picked.length) {
            toast("Select something first, or use Zoom to fit.", { kind: "info" });
            return;
        }
        const all = picked.flatMap((d) => d.verts);
        const lo = [Math.min(...all.map((v) => v[0])), Math.min(...all.map((v) => v[1])), Math.min(...all.map((v) => v[2]))];
        const hi = [Math.max(...all.map((v) => v[0])), Math.max(...all.map((v) => v[1])), Math.max(...all.map((v) => v[2]))];
        this.cam.target = [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2];
        this.cam.distance = Math.max(Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2, 0.5) * 2.9;
        this.draw();
    }
    /** Whether the browser gave this view a WebGL 2 context (frames cannot be rendered for export without it). */
    get hasWebGl() { return this.gl !== null; }
    setOrtho(ortho) { this.cam.ortho = ortho; this.draw(); }
    selectedIds() { return this.store.selection?.kind === "model" ? this.store.selection.ids : []; }
    // -------------------------------------------------------------------------------------------------------- interaction
    pointer(e) {
        const r = this.canvas.getBoundingClientRect();
        return [e.clientX - r.left, e.clientY - r.top];
    }
    rayAt(x, y) {
        if (!this.matrices)
            return null;
        return rayThrough(this.matrices.viewProjection, (x / this.width) * 2 - 1, 1 - (y / this.height) * 2);
    }
    bind() {
        const c = this.overlay; // the overlay sits on top, so it receives the pointer
        c.addEventListener("contextmenu", (e) => {
            e.preventDefault();
            const [x, y] = this.pointer(e);
            const candidates = this.hitCandidates(x, y);
            // A wall and its foundation may share a ray. If the user has already
            // selected one of them, respect that selection for its context actions.
            const hit = candidates.find((candidate) => this.selectedIds().includes(candidate.id)) ?? candidates[0];
            if (!hit)
                return;
            const category = this.drawables.find((d) => d.id === hit.id)?.category;
            if (!category)
                return;
            this.placeContextAnchor(e.clientX, e.clientY);
            this.store.openModelContextMenu(hit.id, category, this.contextAnchor);
        });
        c.addEventListener("wheel", (e) => {
            e.preventDefault();
            const [x, y] = this.pointer(e);
            zoomAt(this.cam, Math.exp(e.deltaY * 0.0015), (x / this.width) * 2 - 1, 1 - (y / this.height) * 2, this.width, this.height, this.extent); // towards the pointer, not the middle
            this.draw();
        }, { passive: false });
        c.addEventListener("pointerdown", (e) => this.press(c, e));
        c.addEventListener("pointermove", (e) => this.move(e));
        c.addEventListener("pointerup", (e) => { void this.up(e); });
        c.addEventListener("pointerleave", () => { this.hover = null; this.ground = null; this.openingAt = null; this.draw(); });
        c.addEventListener("dblclick", (e) => {
            if (this.store.tool === "reference_polyline" || this.store.tool === "floor" || this.store.tool === "roof") {
                void this.commitOutline();
                return;
            }
            if (this.store.tool === "select") {
                const [x, y] = this.pointer(e);
                void this.editPartAt(x, y);
            }
        });
        c.addEventListener("keydown", (e) => { void this.key(e); });
        this.canvas.addEventListener("keydown", (e) => { void this.key(e); });
    }
    press(c, e) {
        c.setPointerCapture(e.pointerId);
        c.focus(); // the overlay is what is clicked, so it takes the keyboard (Enter, Esc, Delete)
        const [x, y] = this.pointer(e);
        // The same buttons as in the Modeller: left selects (a drag draws a box), middle turns the view, right moves it. Alt+left and dragging the view cube turn it too, for a mouse or touchpad
        // without a middle button; while a drawing tool is on, a left drag still turns, because there is nothing to box then.
        const left = e.button === 0 && !this.panMode;
        this.gesture = { x, y, button: e.button, moved: false, pan: (this.panMode && e.button === 0) || e.button === 2, look: e.ctrlKey && left, pivot: this.orbitPivot(),
            box: left && !e.ctrlKey && !e.altKey && this.store.tool === "select" && !this.cubeHit(x, y) ? { from: [x, y], to: [x, y] } : null };
        this.beginElementDrag(this.gesture, x, y, e);
    }
    /** A button that floats over the model is for clicking: a press that turns into a drag belongs to the view under it (orbit, or dragging the element). */
    yieldDrags(button, view) {
        button.addEventListener("pointerdown", (down) => {
            if (down.button !== 0)
                return;
            const stop = () => {
                window.removeEventListener("pointermove", watch, true);
                window.removeEventListener("pointerup", stop, true);
                window.removeEventListener("pointercancel", stop, true);
            };
            const watch = (e) => {
                if (e.pointerId !== down.pointerId || Math.hypot(e.clientX - down.clientX, e.clientY - down.clientY) <= 4)
                    return;
                stop();
                this.press(view, down); // from where the button was pressed; capturing the pointer also means the button gets no click
                this.move(e);
            };
            window.addEventListener("pointermove", watch, true);
            window.addEventListener("pointerup", stop, true);
            window.addEventListener("pointercancel", stop, true);
        });
    }
    move(e) {
        const [x, y] = this.pointer(e);
        const g = this.gesture;
        if (g) {
            const dx = x - g.x, dy = y - g.y;
            if (!g.moved && Math.hypot(dx, dy) > 4)
                g.moved = true;
            if (g.drag) {
                if (g.moved)
                    this.dragElement(g.drag, x, y, e.shiftKey);
                return;
            }
            if (g.moved && g.box) {
                g.box.to = [x, y];
                this.hover = null;
                this.draw();
                return;
            }
            if (g.moved) {
                if (g.pan)
                    this.panBy(dx, dy);
                else if (g.look)
                    lookAround(this.cam, dx * 0.008, -dy * 0.008, PITCH_LIMIT);
                else
                    this.orbitBy(dx, dy, g.pivot);
                g.x = x;
                g.y = y;
                this.draw();
                return;
            }
        }
        if (this.store.tool === "measure" && !g) {
            this.measure?.move(x, y);
            return;
        }
        const tool = this.store.tool;
        if (tool === "reference_line" || tool === "wall" || tool === "beam" || tool === "column" || tool === "reference_polyline" || tool === "floor" || tool === "roof" || tool === "section")
            this.ground = this.groundPoint(x, y, e.shiftKey);
        else if (tool === "door" || tool === "window") {
            const hit = this.hitAt(x, y, "wall");
            this.hover = hit?.id ?? null;
            this.openingAt = hit?.point ?? null;
        }
        else
            this.hover = this.pickAt(x, y);
        this.draw();
    }
    /** The point the camera turns about: the middle of the selected elements when "orbit around selection" is on, otherwise the point it looks at. */
    orbitPivot() {
        if (!this.store.orbitSelection)
            return null;
        const ids = this.selectedIds();
        return centreOf(this.drawables.filter((d) => ids.includes(d.id)).flatMap((d) => d.verts));
    }
    orbitBy(dx, dy, pivot = null) {
        orbitAbout(this.cam, pivot ?? this.cam.target, -dx * 0.008, dy * 0.008, PITCH_LIMIT);
    }
    panBy(dx, dy) {
        const eye = cameraEye(this.cam);
        const forward = normalise(sub(this.cam.target, eye));
        const right = normalise(cross(forward, [0, 0, 1]));
        const up = cross(right, forward);
        const perPixel = (2 * this.cam.distance * Math.tan(Math.PI / 8)) / Math.max(1, this.height);
        for (let i = 0; i < 3; i++)
            this.cam.target[i] = (this.cam.target[i] ?? 0) - (right[i] ?? 0) * dx * perPixel + (up[i] ?? 0) * dy * perPixel;
    }
    async up(e) {
        const g = this.gesture;
        this.gesture = null;
        if (g?.drag) {
            await this.endElementDrag(g.drag, g.moved);
            return;
        }
        if (g?.box && g.moved) {
            await this.selectBox(g.box.from, g.box.to, e.shiftKey);
            return;
        }
        if (!g || g.moved || e.button !== 0)
            return;
        const [x, y] = this.pointer(e);
        const cube = this.cubeHit(x, y);
        if (cube) {
            this.cam.yaw = cube.yaw;
            this.cam.pitch = cube.pitch;
            this.draw();
            return;
        }
        const tool = this.store.tool;
        if (tool === "measure") {
            await this.measure?.click();
            return;
        }
        if (tool === "reference_line") {
            const point = this.hitAt(x, y)?.point ?? this.groundPoint(x, y, e.shiftKey);
            if (!point)
                return;
            if (!this.wallStart)
                this.wallStart = point;
            else {
                const scale = 1000 / MM_PER[this.store.unit];
                const result = await this.store.run("model.add_reference_line", { start: this.wallStart.map(v => v * scale), end: point.map(v => v * scale) });
                if (result)
                    this.wallStart = null;
            }
            this.draw();
            return;
        }
        if (tool === "wall") {
            await this.placeWall(this.groundPoint(x, y, e.shiftKey));
            return;
        }
        if (tool === "beam") {
            await this.placeBeam(this.groundPoint(x, y, e.shiftKey));
            return;
        }
        if (tool === "column") {
            await this.placeColumn(this.groundPoint(x, y, false));
            return;
        }
        if (tool === "section") {
            await this.placeSection(this.groundPoint(x, y, e.shiftKey));
            return;
        }
        if (tool === "reference_polyline" || tool === "floor" || tool === "roof") {
            const p = this.groundPoint(x, y, false);
            if (p) {
                this.polyPts.push(p);
                this.draw();
            }
            return;
        }
        if (tool === "door" || tool === "window") {
            await this.placeOpening(tool, this.hitAt(x, y, "wall"));
            return;
        }
        const candidates = this.hitCandidates(x, y);
        if (tool === "select" && !e.shiftKey && !e.ctrlKey && !e.altKey) {
            const id = this.pickRegulation(x, y, candidates[0]?.distance ?? Infinity);
            if (id) {
                await regulationDialog(this.store, id);
                return;
            }
        }
        // Alt+click cycles through *every* solid under this ray, including a wall
        // and its overlapping foundation. Nearest-surface selection is still the
        // default, but a concealed element remains selectable without hiding one.
        const current = this.selectedIds()[0];
        const currentIndex = candidates.findIndex((hit) => hit.id === current);
        const hit = e.altKey ? candidates[(currentIndex + 1) % candidates.length]?.id ?? null : candidates[0]?.id ?? null;
        if (candidates.length > 1)
            this.store.setStatus(`${candidates.length} overlapping elements: Alt+click cycles between them.`);
        if (hit && e.shiftKey) {
            const cur = this.selectedIds();
            const ids = cur.includes(hit) ? cur.filter((i) => i !== hit) : [...cur, hit];
            await this.store.select(ids.length ? { kind: "model", ids, member: true } : null);
        }
        else
            await this.store.select(hit ? { kind: "model", ids: [hit], member: e.ctrlKey } : null); // a group is picked as one; Ctrl+click picks one member
    }
    /** Select every element the box holds, also those hidden behind others. */
    async selectBox(from, to, add) {
        if (!this.matrices)
            return;
        const m = this.matrices.viewProjection, crossing = isCrossing(from, to), shapes = [];
        const show = (id, lines) => {
            const { segments, whole } = onScreen(lines, m, this.width, this.height);
            if (segments.length && (whole || crossing))
                shapes.push({ id, segments });
        };
        for (const d of this.drawables)
            show(d.id, d.lines);
        for (const r of this.store.scene?.references ?? [])
            show(r.id, r.points.slice(1).map((q, i) => [r.points[i], q]));
        const current = add ? this.selectedIds() : [];
        const ids = combine(current, boxSelect(shapes, from, to), add);
        await this.store.select(ids.length ? { kind: "model", ids } : null);
        this.store.setStatus(boxStatus(this.selectedIds().length, crossing));
    }
    /** Move the camera from the keyboard: arrows orbit (Shift for bigger steps), Ctrl+arrows walk, Page Up and Page Down raise and lower it. */
    navigate(e) {
        if (e.altKey || e.metaKey)
            return false;
        const step = this.cam.distance * 0.1 * (e.shiftKey ? 4 : 1);
        const turn = ((e.shiftKey ? 15 : 5) * Math.PI) / 180;
        if (e.key === "PageUp" || e.key === "PageDown") {
            walk(this.cam, 0, 0, e.key === "PageUp" ? step : -step);
        }
        else if (e.ctrlKey && e.key === "ArrowUp")
            walk(this.cam, step, 0, 0);
        else if (e.ctrlKey && e.key === "ArrowDown")
            walk(this.cam, -step, 0, 0);
        else if (e.ctrlKey && e.key === "ArrowLeft")
            walk(this.cam, 0, -step, 0);
        else if (e.ctrlKey && e.key === "ArrowRight")
            walk(this.cam, 0, step, 0);
        else if (e.ctrlKey)
            return false;
        else if (e.key === "ArrowLeft")
            orbitAbout(this.cam, this.orbitPivot() ?? this.cam.target, turn, 0, PITCH_LIMIT);
        else if (e.key === "ArrowRight")
            orbitAbout(this.cam, this.orbitPivot() ?? this.cam.target, -turn, 0, PITCH_LIMIT);
        else if (e.key === "ArrowUp")
            orbitAbout(this.cam, this.orbitPivot() ?? this.cam.target, 0, turn, PITCH_LIMIT);
        else if (e.key === "ArrowDown")
            orbitAbout(this.cam, this.orbitPivot() ?? this.cam.target, 0, -turn, PITCH_LIMIT);
        else
            return false;
        e.preventDefault();
        this.draw();
        return true;
    }
    async key(e) {
        if (this.measure?.key(e)) {
            e.preventDefault();
            return;
        }
        if (e.key === "Escape" && this.cancelMove) {
            this.cancelMove();
            return;
        }
        if (e.key === "Escape" && this.gesture?.box) {
            this.gesture = null;
            this.draw();
            return;
        }
        if (e.key === "Escape" && this.store.tool === "select" && !this.wallStart && !this.polyPts.length && this.store.selection) {
            await this.store.select(null);
            return;
        }
        if (e.key === "Escape") {
            if (this.wallStart || this.polyPts.length) {
                this.wallStart = null;
                this.polyPts = [];
                this.draw();
            }
            else
                this.store.setTool("select");
            return;
        }
        if (e.key === "Enter" && (this.store.tool === "reference_polyline" || this.store.tool === "floor" || this.store.tool === "roof")) {
            await this.commitOutline();
            return;
        }
        if (e.key === "Home") {
            this.home();
            return;
        }
        if (e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey)) {
            const id = this.selectedIds()[0], obj = this.drawables.find((d) => d.id === id);
            if (id && obj) {
                e.preventDefault();
                const box = this.overlay.getBoundingClientRect();
                this.placeContextAnchor(box.left + box.width / 2, box.top + box.height / 2);
                this.store.openModelContextMenu(id, obj.category, this.contextAnchor);
            }
            return;
        }
        if (this.navigate(e))
            return;
        const ids = this.selectedIds();
        if ((e.key === "Delete" || e.key === "Backspace") && ids.length) {
            e.preventDefault();
            await this.store.deleteElements(ids);
        }
    }
    // --------------------------------------------------------------------------------------------------------- drag to key
    /** With "Drag in 3D view" on, pressing on the selected element starts moving it for the key at the playhead instead of orbiting. */
    beginElementDrag(g, x, y, e) {
        const sel = this.selectedIds();
        const pose = this.store.pose;
        if (!this.store.dragToKey || this.store.tool !== "select" || e.button !== 0 || sel.length !== 1 || !pose || pose.id !== sel[0])
            return;
        const hit = this.hitAt(x, y);
        if (!hit || hit.id !== sel[0])
            return;
        g.drag = { id: hit.id, start: hit.point, base: [...pose.pose.translation], delta: [0, 0, 0], y0: y };
    }
    dragElement(d, x, y, vertical) {
        if (vertical) {
            const perPixel = (2 * this.cam.distance * Math.tan(Math.PI / 8)) / Math.max(1, this.height);
            d.delta = [0, 0, Math.round(((d.y0 - y) * perPixel) / 0.05) * 0.05];
        }
        else {
            const ray = this.rayAt(x, y);
            const p = ray ? rayPlaneZ(ray, d.start[2]) : null;
            if (p)
                d.delta = [Math.round((p[0] - d.start[0]) / 0.05) * 0.05, Math.round((p[1] - d.start[1]) / 0.05) * 0.05, 0];
        }
        this.draw();
    }
    async endElementDrag(d, moved) {
        this.draw();
        if (!moved || d.delta.every((v) => v === 0))
            return;
        const translation = d.base.map((v, i) => Math.round((v + (d.delta[i] ?? 0)) * 1e6) / 1e6);
        await this.store.animate("pose", { id: d.id, time: this.store.animTime, values: { translation } });
    }
    /** The dragged element's box where it would be keyed or moved to, so the person sees the result before letting go. */
    paintGhost(ctx, font, select) {
        const key = this.gesture?.drag;
        const d = key ? { id: key.id, delta: key.delta, label: `Key at ${this.store.animTime.toFixed(2)} s: move ${key.delta.map((v) => v.toFixed(2)).join(", ")} m` }
            : this.moving ? { id: this.moving.id, delta: this.moving.delta, label: moveLabel(this.moving.delta) } : null;
        if (!d || isStill(d.delta))
            return;
        const mesh = this.drawables.find((o) => o.id === d.id);
        if (!mesh || mesh.verts.length === 0)
            return;
        const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
        for (const v of mesh.verts)
            for (let i = 0; i < 3; i++) {
                lo[i] = Math.min(lo[i] ?? 0, v[i] ?? 0);
                hi[i] = Math.max(hi[i] ?? 0, v[i] ?? 0);
            }
        const corner = (i) => [(i & 1 ? hi[0] : lo[0]) + (d.delta[0] ?? 0), (i & 2 ? hi[1] : lo[1]) + (d.delta[1] ?? 0), (i & 4 ? hi[2] : lo[2]) + (d.delta[2] ?? 0)];
        ctx.strokeStyle = select;
        ctx.lineWidth = 1.5;
        ctx.setLineDash([5, 4]);
        for (let i = 0; i < 8; i++)
            for (const bit of [1, 2, 4]) {
                if (i & bit)
                    continue;
                const a = this.project(corner(i)), b = this.project(corner(i | bit));
                if (a && b) {
                    ctx.beginPath();
                    ctx.moveTo(a[0], a[1]);
                    ctx.lineTo(b[0], b[1]);
                    ctx.stroke();
                }
            }
        ctx.setLineDash([]);
        const at = this.project(corner(7));
        if (at) {
            const label = d.label;
            ctx.font = `12px ${font}`;
            const w = ctx.measureText(label).width + 10;
            ctx.fillStyle = this.css("--paper", "#fff");
            ctx.fillRect(at[0] + 10, at[1] - 10, w, 20);
            ctx.strokeRect(at[0] + 10.5, at[1] - 9.5, w, 20);
            ctx.fillStyle = this.css("--ink", "#1a1d23");
            ctx.textBaseline = "middle";
            ctx.fillText(label, at[0] + 15, at[1]);
        }
    }
    // ------------------------------------------------------------------------------------------------------------ export frames
    /** Draw ``scene`` without selection, hover or overlay and return a copy of the picture, for the frame and video exports. */
    capture(scene) {
        if (!this.gl)
            return null;
        const saved = { ...this.cam, target: [...this.cam.target] };
        this.clean = true;
        try {
            this.setScene(scene);
            this.matrices = cameraMatrices(this.cam, this.width, this.height, this.extent);
            this.paintScene(); // same task as the copy below: the GL buffer is still there
            const out = document.createElement("canvas");
            out.width = this.canvas.width;
            out.height = this.canvas.height;
            const ctx = out.getContext("2d");
            if (!ctx)
                return null;
            ctx.drawImage(this.canvas, 0, 0);
            return out;
        }
        finally {
            this.clean = false;
            Object.assign(this.cam, saved); // framing the export must not move the person's camera
        }
    }
    /** Where the camera stands, in the terms a sheet's 3D view uses: degrees from +X counter-clockwise in plan, and degrees above the horizon (kept inside ±89). */
    cameraDirection() { return viewerDirection(this.cam); }
    /** The picture the view shows now, without selection, hover or overlay, as PNG data (null where the browser has no WebGL 2). The view is drawn again afterwards. */
    snapshot() {
        if (!this.gl || this.width < 2 || this.height < 2)
            return null;
        this.clean = true;
        try {
            this.matrices = cameraMatrices(this.cam, this.width, this.height, this.extent);
            this.paintScene(); // the copy below must happen in the same task: the GL buffer is still there
            const out = document.createElement("canvas");
            out.width = this.canvas.width;
            out.height = this.canvas.height;
            const ctx = out.getContext("2d");
            if (!ctx)
                return null;
            ctx.drawImage(this.canvas, 0, 0);
            return out.toDataURL("image/png");
        }
        finally {
            this.clean = false;
            this.draw();
        }
    }
    pickAt(x, y) { return this.hitAt(x, y)?.id ?? null; }
    placeContextAnchor(clientX, clientY) {
        const rect = this.el.getBoundingClientRect();
        this.contextAnchor.style.left = `${clientX - rect.left}px`;
        this.contextAnchor.style.top = `${clientY - rect.top}px`;
    }
    hitCandidates(x, y, only) {
        const ray = this.rayAt(x, y);
        if (!ray)
            return [];
        const hits = [];
        for (const d of this.drawables) {
            if (only && d.category !== only)
                continue;
            let best = Infinity;
            for (const f of d.faces) {
                const a = d.verts[f[0] ?? -1], b = d.verts[f[1] ?? -1], c = d.verts[f[2] ?? -1];
                if (!a || !b || !c)
                    continue;
                const t = rayTriangle(ray, a, b, c);
                if (t !== null && t < best)
                    best = t;
            }
            if (Number.isFinite(best))
                hits.push({ id: d.id, distance: best,
                    point: [ray.origin[0] + ray.dir[0] * best, ray.origin[1] + ray.dir[1] * best, ray.origin[2] + ray.dir[2] * best] });
        }
        if (!only && !this.clean) {
            for (const d of this.store.scene?.references ?? []) {
                let best;
                for (let i = 1; i < d.points.length; i++) {
                    const a = d.points[i - 1], b = d.points[i];
                    const p = this.project(a), q = this.project(b);
                    if (!p || !q)
                        continue;
                    const dx = q[0] - p[0], dy = q[1] - p[1];
                    const t = Math.max(0, Math.min(1, ((x - p[0]) * dx + (y - p[1]) * dy) / (dx * dx + dy * dy || 1)));
                    if (Math.hypot(x - p[0] - t * dx, y - p[1] - t * dy) > 6)
                        continue;
                    const point = [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]), a[2] + t * (b[2] - a[2])];
                    const distance = Math.hypot(point[0] - ray.origin[0], point[1] - ray.origin[1], point[2] - ray.origin[2]);
                    if (!best || distance < best.distance)
                        best = { id: d.id, point, distance };
                }
                if (best)
                    hits.push(best);
            }
        }
        return hits.sort((a, b) => a.distance - b.distance || a.id.localeCompare(b.id));
    }
    /** The component of an assembly under the pointer: the nearest face the ray meets, looked up in the element's face runs. */
    partAt(x, y) {
        const ray = this.rayAt(x, y);
        const hit = this.hitAt(x, y);
        const d = hit ? this.drawables.find((o) => o.id === hit.id) : undefined;
        if (!ray || !d || !d.components.length)
            return null;
        let best = Infinity, face = -1;
        d.faces.forEach((f, i) => {
            const a = d.verts[f[0] ?? -1], b = d.verts[f[1] ?? -1], c = d.verts[f[2] ?? -1];
            if (!a || !b || !c)
                return;
            const t = rayTriangle(ray, a, b, c);
            if (t !== null && t < best) {
                best = t;
                face = i;
            }
        });
        const part = partOfFace(d.components, face);
        return part ? { id: d.id, part, category: d.category } : null;
    }
    /** Double-click: select the panel, member or fitting under the pointer, so Properties edits that one part of the curtain wall or downpipe. */
    async editPartAt(x, y) {
        const hit = this.partAt(x, y);
        if (!hit)
            return;
        await this.store.select({ kind: "model", ids: [hit.id], part: hit.part });
        this.store.setStatus(`${this.store.properties?.title ?? "Part"} selected: edit it in Properties.${hit.category === "downpipe" ? " Right-click the downpipe to add or remove components." : ""}`);
        if (hit.category === "downpipe" && !this.store.properties)
            await downpipeComponentsDialog(this.store, hit.id);
    }
    /** The nearest thing under the pointer (optionally only of one category) and the exact point of the ray on it. */
    hitAt(x, y, only) {
        return this.hitCandidates(x, y, only)[0] ?? null;
    }
    // ---------------------------------------------------------------------------------------------------------------- walls
    levelElevation() { return this.store.levels.find((l) => l.id === this.levelSelect.value)?.elevation ?? 0; }
    /** The ground point under the pointer on the active level, snapped to a vertex of the model when one is near, else (when grid snap is on) to the grid spacing (100 mm unless fixed). */
    groundPoint(x, y, ortho) {
        const ray = this.rayAt(x, y);
        const z = this.levelElevation();
        const hit = ray ? rayPlaneZ(ray, z) : null;
        if (!hit || !this.matrices)
            return null;
        const step = (this.store.gridSpacingMm ?? 100) / 1000; // metres: the status bar's fixed spacing, else the 100 mm ground grid
        const onGrid = snapToGrid([hit[0], hit[1]], step);
        let point = this.store.snapGrid ? [onGrid[0], onGrid[1], z] : [hit[0], hit[1], z];
        let best = 12;
        for (const d of this.drawables)
            for (const v of d.verts) {
                if (Math.abs(v[2] - z) > 0.01)
                    continue;
                const [cx, cy, , w] = transform(this.matrices.viewProjection, v);
                if (w === 0)
                    continue;
                const sx = ((cx / w + 1) / 2) * this.width, sy = ((1 - cy / w) / 2) * this.height;
                const dist = Math.hypot(sx - x, sy - y);
                if (dist < best) {
                    best = dist;
                    point = [v[0], v[1], z];
                }
            }
        if (ortho && this.wallStart)
            point = Math.abs(point[0] - this.wallStart[0]) >= Math.abs(point[1] - this.wallStart[1]) ? [point[0], this.wallStart[1], z] : [this.wallStart[0], point[1], z];
        return point;
    }
    async placeWall(p) {
        if (!p)
            return;
        if (!this.wallStart) {
            this.wallStart = p;
            this.draw();
            return;
        }
        const start = this.wallStart;
        if (Math.hypot(p[0] - start[0], p[1] - start[1]) < 1e-6)
            return;
        const f = 1000 / MM_PER[this.store.unit]; // metres to the project's drawing unit
        const height = this.num("wall.height"), thickness = this.num("wall.thickness");
        if (!(height > 0) || !(thickness > 0)) {
            toast("Enter a positive wall height and thickness.", { kind: "error" });
            return;
        }
        const level = this.levelSelect.value;
        this.wallStart = p; // the chain goes on from the new end at once: the next click may come before the server answers
        this.draw();
        const out = await this.store.run("model.add_wall", { start: [start[0] * f, start[1] * f], end: [p[0] * f, p[1] * f], level, height, thickness,
            reference: this.store.wallOptions.reference, reference_offset: this.store.wallOptions.offset });
        if (!out && this.wallStart === p)
            this.wallStart = start; // refused: try again from the same start, unless the chain was ended or went on meanwhile
        this.draw();
    }
    num(key) { return Number(this.fields[key]?.value); }
    /** A door or window where the pointer is on a wall. The server keeps it inside the wall and refuses overlaps. */
    async placeOpening(kind, hit) {
        if (!hit) {
            toast(`Click on a wall to place the ${kind}.`, { kind: "info" });
            return;
        }
        const f = 1000 / MM_PER[this.store.unit];
        const params = { wall: hit.id, point: [hit.point[0] * f, hit.point[1] * f], width: this.num(`${kind}.width`), height: this.num(`${kind}.height`) };
        if (kind === "window")
            params["sill"] = this.num("window.sill");
        const out = await this.store.run(`model.add_${kind}`, params);
        if (out) {
            const id = out.result?.id;
            if (id)
                await this.store.select({ kind: "model", ids: [id] });
        }
    }
    /** A section along the line between two clicked points; it opens in its own tab. */
    async placeSection(p) {
        if (!p)
            return;
        if (!this.wallStart) {
            this.wallStart = p;
            this.draw();
            return;
        }
        const start = this.wallStart;
        if (Math.hypot(p[0] - start[0], p[1] - start[1]) < 0.01)
            return;
        const f = 1000 / MM_PER[this.store.unit];
        this.wallStart = null;
        const out = await this.store.run("view.add_section", { a: [start[0] * f, start[1] * f], b: [p[0] * f, p[1] * f] });
        this.draw();
        const made = out?.result;
        if (made?.id)
            await this.store.openTab({ kind: "drawing", id: made.id }, made.name ?? "Section");
    }
    /** A column centred on the clicked point of the active level. */
    async placeColumn(p) {
        if (!p)
            return;
        const f = 1000 / MM_PER[this.store.unit];
        const out = await this.store.run("model.add_column", { point: [p[0] * f, p[1] * f], level: this.levelSelect.value,
            top: this.num("column.top"), width: this.num("column.width"), depth: this.num("column.depth") });
        const id = out?.result?.id;
        if (id)
            await this.store.select({ kind: "model", ids: [id] });
        this.draw();
    }
    /** What the beam tool's boxes say about the section: a width and depth, or a profile family, its size and its roll. */
    beamProfile() {
        const profile = this.fields["beam.profile"]?.value ?? "rect";
        if (profile === "rect")
            return { width: this.num("beam.width"), depth: this.num("beam.depth") };
        return { profile, size: this.fields["beam.size"]?.value, roll: this.num("beam.roll"), material: "Steel" };
    }
    /** The profile families and sizes the server offers for beams; the beam tool's Profile and Size boxes are filled from them. */
    async loadProfiles() {
        let cat;
        try {
            cat = await this.store.api.get("/profiles");
        }
        catch {
            return;
        } // without the list the beam tool still draws rectangular beams
        const profile = this.fields["beam.profile"], size = this.fields["beam.size"];
        if (!profile || !size)
            return;
        for (const f of cat.families)
            profile.append(h("option", { value: f.key, text: f.label }));
        const show = () => {
            const rect = profile.value === "rect";
            for (const key of ["beam.width", "beam.depth"]) {
                const label = this.fields[key]?.parentElement;
                if (label)
                    label.hidden = !rect;
            }
            for (const key of ["beam.size", "beam.roll"]) {
                const label = this.fields[key]?.parentElement;
                if (label)
                    label.hidden = rect;
            }
            size.replaceChildren();
            const fam = cat.families.find((f) => f.key === profile.value);
            for (const sz of fam?.sizes ?? [])
                size.append(h("option", { value: sz.name, text: sz.name, selected: sz.name === fam?.default }));
        };
        profile.addEventListener("change", show);
        show();
    }
    /** A beam from two clicked points on the active level. */
    async placeBeam(p) {
        if (!p)
            return;
        if (!this.wallStart) {
            this.wallStart = p;
            this.draw();
            return;
        }
        const start = this.wallStart;
        if (Math.hypot(p[0] - start[0], p[1] - start[1]) < 1e-6)
            return;
        const f = 1000 / MM_PER[this.store.unit];
        this.wallStart = null;
        const out = await this.store.run("model.add_beam", { start: [start[0] * f, start[1] * f], end: [p[0] * f, p[1] * f], level: this.levelSelect.value,
            top: this.num("beam.top"), ...(this.beamProfile()) });
        if (!out && !this.wallStart)
            this.wallStart = start;
        this.draw();
    }
    /** Finish a floor or roof outline from the clicked corners. */
    async commitOutline() {
        const tool = this.store.tool;
        const pts = this.polyPts.filter((p, i) => i === 0 || Math.hypot(p[0] - (this.polyPts[i - 1]?.[0] ?? p[0]), p[1] - (this.polyPts[i - 1]?.[1] ?? p[1])) > 1e-6);
        if (tool === "reference_polyline") {
            if (pts.length < 2) {
                toast("Pick at least two reference vertices.", { kind: "info" });
                return;
            }
            const scale = 1000 / MM_PER[this.store.unit];
            if (await this.store.run("model.add_reference_polyline", { points: pts.map(p => p.map(v => v * scale)) }))
                this.polyPts = [];
            this.draw();
            return;
        }
        if (pts.length < 3) {
            toast("An outline needs at least three corners.", { kind: "info" });
            return;
        }
        const f = 1000 / MM_PER[this.store.unit];
        const points = pts.map((p) => [p[0] * f, p[1] * f]);
        const level = this.levelSelect.value;
        const out = tool === "floor"
            ? await this.store.run("model.add_floor", { points, level, thickness: this.num("floor.thickness") })
            : await this.store.run("model.add_roof", { points, level, roof: this.store.roofOptions.kind, pitch: this.store.roofOptions.pitch, thickness: this.store.roofOptions.thickness });
        if (out)
            this.polyPts = [];
        this.draw();
    }
    // --------------------------------------------------------------------------------------------------------------- render
    resize() {
        const r = this.el.getBoundingClientRect();
        const dpr = window.devicePixelRatio || 1;
        this.width = Math.max(1, Math.round(r.width));
        this.height = Math.max(1, Math.round(r.height));
        for (const cv of [this.canvas, this.overlay]) {
            cv.width = Math.round(this.width * dpr);
            cv.height = Math.round(this.height * dpr);
            cv.style.setProperty("width", `${this.width}px`);
            cv.style.setProperty("height", `${this.height}px`);
        }
        this.octx.setTransform(dpr, 0, 0, dpr, 0, 0);
        this.draw();
    }
    draw() {
        if (this.frame)
            return;
        this.frame = requestAnimationFrame(() => { this.frame = 0; this.paint(); });
    }
    css(name, fallback) { return name === "--font-ui" ? getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback : cssColor(name, fallback); }
    paint() {
        const tool = this.store.tool;
        const hudTool = ["reference_line", "reference_polyline", "wall", "door", "window", "floor", "roof", "beam", "column", "section"].includes(tool);
        this.hud.hidden = !hudTool;
        this.orbitButton?.setAttribute("aria-pressed", String(this.store.orbitSelection));
        for (const g of this.hudGroups)
            g.hidden = g.dataset["tool"] !== tool;
        this.measure?.setActive(tool === "measure");
        if (tool === "wall")
            for (const [key, option] of [["wall.height", "height"], ["wall.thickness", "thickness"]]) {
                const input = this.fields[key];
                if (input && document.activeElement !== input && Number(input.value) !== this.store.wallOptions[option])
                    input.value = String(this.store.wallOptions[option]);
            }
        if (tool === "wall") {
            const ref = this.fields["wall.reference"], off = this.fields["wall.offset"];
            if (ref && ref.value !== this.store.wallOptions.reference)
                ref.value = this.store.wallOptions.reference;
            if (off && document.activeElement !== off && Number(off.value) !== this.store.wallOptions.offset)
                off.value = String(this.store.wallOptions.offset);
        }
        if (tool === "roof")
            for (const [key, value] of [["roof.kind", this.store.roofOptions.kind], ["roof.pitch", this.store.roofOptions.pitch], ["roof.thickness", this.store.roofOptions.thickness]]) {
                const input = this.fields[key];
                if (input && document.activeElement !== input && input.value !== String(value))
                    input.value = String(value);
            }
        if (tool !== this.pendingTool) {
            this.wallStart = null;
            this.polyPts = [];
            this.openingAt = null;
            this.pendingTool = tool;
        }
        this.matrices = cameraMatrices(this.cam, this.width, this.height, this.extent);
        this.paintScene();
        this.paintOverlay();
        this.syncLayerControls();
    }
    syncLayerControls() {
        this.layerControls.replaceChildren();
        const selection = this.store.selection;
        if (this.clean || this.store.tool !== "select" || selection?.kind !== "model" || selection.ids.length !== 1)
            return;
        const id = selection.ids[0];
        const leaves = this.drawables.find((d) => d.id === id && d.doorHandles.length > 0);
        if (leaves)
            this.syncDoorGrips(leaves);
        const mover = this.drawables.find((d) => d.id === id && canMove(d.category));
        if (mover)
            this.syncMoveGrip(mover);
        const pipe = this.drawables.find((d) => d.id === id && d.category === "downpipe");
        if (pipe) {
            this.syncDownpipeGrip(pipe);
            return;
        }
        const opening = this.drawables.find((d) => d.id === id && (d.category === "door" || d.category === "window"));
        if (opening) {
            this.syncElevationGrip(opening);
            return;
        }
        const item = this.drawables.find((d) => d.id === id && ["wall", "floor", "roof"].includes(d.category));
        if (!item)
            return;
        for (const { side, point } of item.layerPoints) {
            const pos = this.project(point);
            if (!pos || pos[0] < 8 || pos[1] < 8 || pos[0] > this.width - 8 || pos[1] > this.height - 8)
                continue;
            const button = h("button", { class: "layer-plus", type: "button", text: "+", attrs: { title: `Add ${side} ${item.category} layer`, "aria-label": `Add ${side} ${item.category} layer` },
                on: { click: (event) => { event.stopPropagation(); void addLayerDialog(this.store, id, item.category, side); } } });
            button.style.left = `${pos[0]}px`;
            button.style.top = `${pos[1]}px`;
            this.yieldDrags(button, this.overlay);
            this.layerControls.appendChild(button);
        }
        if (item.ridgeHandle) {
            const { point, across, offset_mm } = item.ridgeHandle;
            const pos = this.project(point);
            const transverse = this.project([point[0] + across[0], point[1] + across[1], point[2]]);
            if (pos && transverse && pos[0] >= 8 && pos[1] >= 8 && pos[0] <= this.width - 8 && pos[1] <= this.height - 8) {
                const vx = transverse[0] - pos[0], vy = transverse[1] - pos[1];
                const norm2 = vx * vx + vy * vy;
                const grip = h("button", { class: "ridge-grip", type: "button", text: "◆",
                    attrs: { title: "Drag the gable ridge sideways without changing its elevation", "aria-label": "Move roof ridge" } });
                grip.style.left = `${pos[0]}px`;
                grip.style.top = `${pos[1]}px`;
                let origin = null;
                let delta = 0;
                grip.addEventListener("pointerdown", e => { if (e.button !== 0)
                    return; e.preventDefault(); e.stopPropagation(); grip.setPointerCapture(e.pointerId); origin = [e.clientX, e.clientY]; });
                grip.addEventListener("pointermove", e => {
                    if (!origin || norm2 < 1e-8)
                        return;
                    delta = ((e.clientX - origin[0]) * vx + (e.clientY - origin[1]) * vy) / norm2;
                    grip.style.left = `${pos[0] + vx * delta}px`;
                    grip.style.top = `${pos[1] + vy * delta}px`;
                    grip.title = `Ridge offset ${(offset_mm + delta * 1000).toFixed(0)} mm (release to apply)`;
                });
                grip.addEventListener("pointerup", e => {
                    if (!origin)
                        return;
                    origin = null;
                    grip.releasePointerCapture(e.pointerId);
                    if (Math.abs(delta) > 1e-5)
                        void this.store.run("model.set_property", { id, key: "ridge_offset", value: offset_mm + delta * 1000 });
                });
                grip.addEventListener("pointercancel", () => { origin = null; delta = 0; grip.style.left = `${pos[0]}px`; grip.style.top = `${pos[1]}px`; });
                this.layerControls.appendChild(grip);
            }
        }
    }
    /** A ✥ handle under the selected element: drag it along the ground and the whole element moves (Shift: up and down), a dashed box showing where it will
     *  land; letting go is one undoable ``model.move``, Esc drops it. Steps follow the status bar's grid snap. The server refuses what cannot move alone. */
    syncMoveGrip(item) {
        if (!item.verts.length)
            return;
        const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
        for (const v of item.verts)
            for (let i = 0; i < 3; i++) {
                lo[i] = Math.min(lo[i] ?? 0, v[i] ?? 0);
                hi[i] = Math.max(hi[i] ?? 0, v[i] ?? 0);
            }
        const anchor = [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]];
        const home = this.project(anchor);
        if (!home || home[0] < 8 || home[1] < 8 || home[0] > this.width - 8 || home[1] > this.height - 8)
            return;
        const grip = h("button", { class: "ridge-grip move-grip", type: "button", text: "✥",
            attrs: { "aria-label": `Move ${item.name}`, title: "Drag to move along the ground (Shift: up and down, Esc: cancel)" } });
        grip.style.left = `${home[0]}px`;
        grip.style.top = `${home[1]}px`;
        this.layerControls.append(grip);
        const step = () => this.store.snapGrid ? (this.store.gridSpacingMm ?? 100) / 1000 : null;
        let from = null;
        const finish = () => {
            from = null;
            this.moving = null;
            this.cancelMove = null;
            grip.style.left = `${home[0]}px`;
            grip.style.top = `${home[1]}px`;
            grip.title = "Drag to move along the ground (Shift: up and down, Esc: cancel)";
            this.paintOverlay();
        };
        grip.addEventListener("pointerdown", (e) => {
            if (e.button !== 0)
                return;
            e.preventDefault();
            e.stopPropagation();
            const [x, y] = this.pointer(e);
            const ray = this.rayAt(x, y), p = ray ? rayPlaneZ(ray, anchor[2]) : null;
            if (!p)
                return;
            grip.setPointerCapture(e.pointerId);
            from = { ground: [p[0], p[1]], y };
            this.moving = { id: item.id, delta: [0, 0, 0] };
            this.cancelMove = finish;
        });
        grip.addEventListener("pointermove", (e) => {
            if (!from || !this.moving)
                return;
            const [x, y] = this.pointer(e);
            let delta;
            if (e.shiftKey) {
                const perPixel = (2 * this.cam.distance * Math.tan(Math.PI / 8)) / Math.max(1, this.height);
                delta = liftOffset(from.y - y, perPixel, step());
            }
            else {
                const ray = this.rayAt(x, y), p = ray ? rayPlaneZ(ray, anchor[2]) : null;
                if (!p)
                    return;
                delta = groundOffset(from.ground, [p[0], p[1]], step());
            }
            this.moving.delta = delta;
            const q = this.project([anchor[0] + delta[0], anchor[1] + delta[1], anchor[2] + delta[2]]);
            if (q) {
                grip.style.left = `${q[0]}px`;
                grip.style.top = `${q[1]}px`;
            }
            grip.title = `${moveLabel(delta)} — release to apply`;
            this.paintOverlay();
        });
        grip.addEventListener("pointerup", (e) => {
            if (!from || !this.moving)
                return;
            const delta = this.moving.delta;
            grip.releasePointerCapture(e.pointerId);
            finish();
            if (!isStill(delta))
                void this.store.run("model.move", { id: item.id, dx: delta[0], dy: delta[1], dz: delta[2] });
        });
        grip.addEventListener("pointercancel", finish);
    }
    /** Direct downpipe-length edit: only the free bottom endpoint moves.
     *  Projected world Z supplies the drag axis; the gutter-attached top never
     *  changes. The guide is temporary and the backend validates the final mesh. */
    /** A door's or window's elevation grip at the middle of its head: drag it up or down and the whole opening (frame, leaf and the cut in its wall) is
     *  raised or lowered, its size untouched. The server refuses a head above the wall or a base below it. Shift snaps to 50 mm. */
    syncElevationGrip(item) {
        if (!item.verts.length)
            return;
        const z0 = Math.min(...item.verts.map(v => v[2])), z1 = Math.max(...item.verts.map(v => v[2]));
        const cx = (Math.min(...item.verts.map(v => v[0])) + Math.max(...item.verts.map(v => v[0]))) / 2;
        const cy = (Math.min(...item.verts.map(v => v[1])) + Math.max(...item.verts.map(v => v[1]))) / 2;
        const base = this.project([cx, cy, z1]), unit = this.project([cx, cy, z1 + 1]);
        if (!base || !unit || base[0] < 8 || base[1] < 8 || base[0] > this.width - 8 || base[1] > this.height - 8)
            return;
        const vertical = [unit[0] - base[0], unit[1] - base[1]];
        const norm2 = vertical[0] ** 2 + vertical[1] ** 2;
        if (norm2 < 1e-6)
            return; // looking straight down: use Base Elevation in Properties
        const grip = h("button", { class: "ridge-grip", type: "button", text: "◆", attrs: { "aria-label": "Raise or lower this opening", title: "Drag to raise or lower the opening (Shift: 50 mm steps)" } });
        grip.style.left = `${base[0]}px`;
        grip.style.top = `${base[1]}px`;
        this.layerControls.append(grip);
        let origin = null, dz = 0;
        grip.addEventListener("pointerdown", e => { if (e.button !== 0)
            return; e.preventDefault(); e.stopPropagation(); grip.setPointerCapture(e.pointerId); origin = [e.clientX, e.clientY]; dz = 0; });
        grip.addEventListener("pointermove", e => {
            if (!origin)
                return;
            const raw = ((e.clientX - origin[0]) * vertical[0] + (e.clientY - origin[1]) * vertical[1]) / norm2;
            dz = Math.max(-z0 + 0, e.shiftKey ? Math.round(raw * 20) / 20 : raw); // never below the level the opening is measured from; the server checks the wall
            grip.style.left = `${base[0] + dz * vertical[0]}px`;
            grip.style.top = `${base[1] + dz * vertical[1]}px`;
            grip.title = `${dz >= 0 ? "+" : ""}${(dz * 1000).toFixed(0)} mm — release to apply`;
        });
        grip.addEventListener("pointerup", e => {
            if (!origin)
                return;
            origin = null;
            grip.releasePointerCapture(e.pointerId);
            if (Math.abs(dz) > 1e-4)
                void this.store.run("model.move", { id: item.id, dx: 0, dy: 0, dz });
            else {
                grip.style.left = `${base[0]}px`;
                grip.style.top = `${base[1]}px`;
            }
        });
        grip.addEventListener("pointercancel", () => { origin = null; grip.style.left = `${base[0]}px`; grip.style.top = `${base[1]}px`; });
    }
    /** Door leaves in a wall or a curtain wall: a grip on each swinging leaf's free edge. Dragging it turns the leaf about its hinge in the 3D view and,
     *  on release, stores that opening angle and shows the leaf open (one undoable edit; the server keeps it within 5–170°). Shift snaps to 15°. */
    syncDoorGrips(item) {
        for (const hd of item.doorHandles) {
            if (Math.hypot(hd.closed[0] - hd.hinge[0], hd.closed[1] - hd.hinge[1]) < 1e-6)
                continue;
            const at = (deg) => leafPoint(hd, deg);
            const start = this.project(hd.open ? at(hd.angle) : hd.closed);
            const hinge = this.project(hd.hinge);
            if (!start || !hinge || start[0] < 8 || start[1] < 8 || start[0] > this.width - 8 || start[1] > this.height - 8)
                continue;
            const grip = h("button", { class: "ridge-grip", type: "button", text: "◐",
                attrs: { "aria-label": "Open or close this door leaf", title: `Drag to open the leaf (now ${hd.open ? `${hd.angle.toFixed(0)}° open` : "shown closed"}); Shift snaps to 15°` } });
            grip.style.left = `${start[0]}px`;
            grip.style.top = `${start[1]}px`;
            const guide = h("div", { attrs: { "aria-hidden": "true" } });
            guide.style.cssText = "display:none;position:absolute;pointer-events:none;border-top:2px dashed #FFD400;transform-origin:left center";
            this.layerControls.append(guide, grip);
            let dragging = false, angle = hd.angle;
            const place = (deg) => {
                const q = this.project(at(deg));
                if (!q)
                    return;
                grip.style.left = `${q[0]}px`;
                grip.style.top = `${q[1]}px`;
                const dx = q[0] - hinge[0], dy = q[1] - hinge[1];
                guide.style.display = "";
                guide.style.left = `${hinge[0]}px`;
                guide.style.top = `${hinge[1]}px`;
                guide.style.width = `${Math.hypot(dx, dy)}px`;
                guide.style.transform = `rotate(${Math.atan2(dy, dx)}rad)`;
            };
            grip.addEventListener("pointerdown", (e) => { if (e.button !== 0)
                return; e.preventDefault(); e.stopPropagation(); grip.setPointerCapture(e.pointerId); dragging = true; });
            grip.addEventListener("pointermove", (e) => {
                if (!dragging)
                    return;
                const [x, y] = this.pointer(e);
                const ray = this.rayAt(x, y);
                const p = ray ? rayPlaneZ(ray, hd.hinge[2]) : null;
                if (!p)
                    return;
                angle = dragAngle(hd, [p[0], p[1]], e.shiftKey);
                place(angle);
                grip.title = `${angle}° open — release to apply`;
            });
            grip.addEventListener("pointerup", (e) => {
                if (!dragging)
                    return;
                dragging = false;
                grip.releasePointerCapture(e.pointerId);
                if (Math.abs(angle - hd.angle) > 0.5 || !hd.open)
                    void this.store.run("model.set_property", { id: item.id, key: hd.key ? `${hd.key}:open_to` : "open_to", value: angle });
            });
            grip.addEventListener("pointercancel", () => { dragging = false; guide.style.display = "none"; grip.style.left = `${start[0]}px`; grip.style.top = `${start[1]}px`; });
        }
    }
    syncDownpipeGrip(item) {
        if (!item.verts.length)
            return;
        const z0 = Math.min(...item.verts.map(v => v[2]));
        const z1 = Math.max(...item.verts.map(v => v[2]));
        const x0 = Math.min(...item.verts.map(v => v[0])), x1 = Math.max(...item.verts.map(v => v[0]));
        const y0 = Math.min(...item.verts.map(v => v[1])), y1 = Math.max(...item.verts.map(v => v[1]));
        const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
        const bottom = this.project([cx, cy, z0]), top = this.project([cx, cy, z1]);
        const unit = this.project([cx, cy, z0 + 1]);
        if (!bottom || !top || !unit || bottom[0] < 8 || bottom[1] < 8 ||
            bottom[0] > this.width - 8 || bottom[1] > this.height - 8)
            return;
        const vertical = [unit[0] - bottom[0], unit[1] - bottom[1]];
        const norm2 = vertical[0] ** 2 + vertical[1] ** 2;
        if (norm2 < 1e-6)
            return; // End-on view: use numerical Length in Properties instead.
        const grip = h("button", { class: "ridge-grip", type: "button", text: "◆",
            attrs: { "aria-label": "Adjust downpipe length", title: "Drag the free bottom endpoint; the gutter connection stays fixed" } });
        grip.style.left = `${bottom[0]}px`;
        grip.style.top = `${bottom[1]}px`;
        const guide = h("div", { attrs: { "aria-hidden": "true" } });
        guide.style.cssText = "display:none;position:absolute;pointer-events:none;border-top:2px dashed #FFD400;transform-origin:left center";
        this.layerControls.append(guide, grip);
        let origin = null;
        let length = z1 - z0;
        const paintGuide = (point) => {
            const dx = point[0] - top[0], dy = point[1] - top[1];
            guide.style.display = "";
            guide.style.left = `${top[0]}px`;
            guide.style.top = `${top[1]}px`;
            guide.style.width = `${Math.hypot(dx, dy)}px`;
            guide.style.transform = `rotate(${Math.atan2(dy, dx)}rad)`;
            grip.style.left = `${point[0]}px`;
            grip.style.top = `${point[1]}px`;
        };
        grip.addEventListener("pointerdown", e => {
            if (e.button !== 0)
                return;
            e.preventDefault();
            e.stopPropagation();
            grip.setPointerCapture(e.pointerId);
            origin = [e.clientX, e.clientY];
            length = z1 - z0;
        });
        grip.addEventListener("pointermove", e => {
            if (!origin)
                return;
            const dz = ((e.clientX - origin[0]) * vertical[0] + (e.clientY - origin[1]) * vertical[1]) / norm2;
            const raw = Math.max(0.1, (z1 - z0) - dz);
            length = e.shiftKey ? Math.round(raw * 10) / 10 : raw;
            const actualDz = (z1 - z0) - length;
            paintGuide([bottom[0] + actualDz * vertical[0], bottom[1] + actualDz * vertical[1]]);
            grip.title = `Downpipe length ${(length * 1000).toFixed(0)} mm — release to apply (Shift: 100 mm steps)`;
        });
        grip.addEventListener("pointerup", e => {
            if (!origin)
                return;
            origin = null;
            grip.releasePointerCapture(e.pointerId);
            guide.style.display = "none";
            if (Math.abs(length - (z1 - z0)) > 1e-5)
                void this.store.run("model.set_property", { id: item.id, key: "length", value: length });
            else {
                grip.style.left = `${bottom[0]}px`;
                grip.style.top = `${bottom[1]}px`;
            }
        });
        grip.addEventListener("pointercancel", () => {
            origin = null;
            guide.style.display = "none";
            grip.style.left = `${bottom[0]}px`;
            grip.style.top = `${bottom[1]}px`;
        });
    }
    parseColor(value) { return rgba(value); }
    paintScene() {
        const gl = this.gl, m = this.matrices;
        if (!gl || !m || !this.meshProgram || !this.lineProgram)
            return;
        const dpr = window.devicePixelRatio || 1;
        gl.viewport(0, 0, Math.round(this.width * dpr), Math.round(this.height * dpr));
        const [pr, pg, pb] = this.parseColor(this.css("--paper", "#ffffff"));
        gl.clearColor(pr, pg, pb, 1);
        gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
        const ink = this.parseColor(this.css("--ink", "#1a1d23"));
        const select = this.parseColor(this.css("--select", "#1a5fd1"));
        const gridColor = this.parseColor(this.css("--grid-major", "#cfd4dc"));
        const vp = m.viewProjection;
        const line = this.lineProgram;
        gl.useProgram(line);
        gl.uniformMatrix4fv(gl.getUniformLocation(line, "u_vp"), false, vp);
        const aPos = gl.getAttribLocation(line, "a_pos"), uColor = gl.getUniformLocation(line, "u_color");
        gl.bindBuffer(gl.ARRAY_BUFFER, this.gridBuffer);
        gl.enableVertexAttribArray(aPos);
        gl.vertexAttribPointer(aPos, 3, gl.FLOAT, false, 0, 0);
        gl.uniform4f(uColor, gridColor[0], gridColor[1], gridColor[2], 1);
        if (this.store.showGrid)
            gl.drawArrays(gl.LINES, 0, this.gridCount); // a hidden grid keeps its axes
        if (this.axisBuffer) { // the world axes on the ground: X (y = 0) red, Y (x = 0) green
            const ax = this.parseColor(this.css("--axis-x", "#d9483b")), ay = this.parseColor(this.css("--axis-y", "#3aa655"));
            gl.bindBuffer(gl.ARRAY_BUFFER, this.axisBuffer);
            gl.enableVertexAttribArray(aPos);
            gl.vertexAttribPointer(aPos, 3, gl.FLOAT, false, 0, 0);
            gl.uniform4f(uColor, ax[0], ax[1], ax[2], 1);
            gl.drawArrays(gl.LINES, 0, 2);
            gl.uniform4f(uColor, ay[0], ay[1], ay[2], 1);
            gl.drawArrays(gl.LINES, 2, 2);
        }
        const visual = this.store.activeVisual();
        const plan = renderPlan(visual);
        const ids = new Set(this.clean ? [] : this.selectedIds());
        const hover = this.clean ? null : this.hover;
        const roles = this.clean ? null : this.store.relationRoles;
        const solids = this.drawables.filter((d) => d.category !== "void");
        // the sun's shadow map (drawn again only when the model or the sun changes)
        let shadowTex = null, lightVp = IDENTITY, shadowSize = 1;
        if (plan.shadows && plan.faces !== "none" && solids.length) {
            try {
                this.shadow ??= new ShadowPass(gl, SHADOW_MAP_SIZE);
                const meshes = solids.map((d) => ({ buf: d.tri, count: d.triCount }));
                if (this.shadow.render(this.bounds, plan.sun, meshes, `${this.sceneSerial}|${plan.sun.map((x) => x.toFixed(5)).join(",")}`))
                    this.shadowDraws++;
                shadowTex = this.shadow.texture;
                lightVp = this.shadow.lightVp;
                shadowSize = this.shadow.size;
            }
            catch (error) {
                if (!(error instanceof GlUnavailable))
                    throw error;
                toast(error.message, { kind: "error" });
            }
        }
        this.shadowPlaceholder ??= placeholderShadowTexture(gl);
        const mesh = this.meshProgram;
        gl.useProgram(mesh);
        const loc = {};
        const at = (name) => (loc[name] ??= gl.getUniformLocation(mesh, name));
        const eye = cameraEye(this.cam);
        const toTarget = [this.cam.target[0] - eye[0], this.cam.target[1] - eye[1], this.cam.target[2] - eye[2]];
        const reach = Math.hypot(...toTarget) || 1;
        gl.uniformMatrix4fv(at("u_vp"), false, vp);
        gl.uniformMatrix4fv(at("u_light"), false, lightVp);
        gl.uniform3f(at("u_sun"), plan.sun[0], plan.sun[1], plan.sun[2]);
        gl.uniform3f(at("u_eye"), eye[0], eye[1], eye[2]);
        gl.uniform3f(at("u_viewDir"), toTarget[0] / reach, toTarget[1] / reach, toTarget[2] / reach);
        gl.uniform1f(at("u_ortho"), this.cam.ortho ? 1 : 0);
        gl.uniform1f(at("u_encode"), 1);
        gl.uniform1f(at("u_flatKeep"), FLAT_SHADOW_KEEP);
        gl.uniform1f(at("u_shadowTexel"), 1 / shadowSize);
        gl.uniform1i(at("u_shadowMap"), 0);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, shadowTex ?? this.shadowPlaceholder);
        const mPos = gl.getAttribLocation(mesh, "a_pos"), mNor = gl.getAttribLocation(mesh, "a_normal");
        const paintSolids = (voids) => {
            gl.uniform1f(at("u_mode"), voids ? 1 : plan.shaderMode); // a construction cutter is always a plain translucent colour
            gl.uniform1f(at("u_shadowOn"), !voids && shadowTex ? 1 : 0);
            for (const d of this.drawables) {
                if ((d.category === "void") !== voids)
                    continue;
                const role = !ids.has(d.id) && roles ? ROLE_TINT[roles[d.id] ?? ""] : undefined; // related to the selection: parent, children, group-mates
                const tint = role?.colour ?? select;
                gl.uniform3f(at("u_tint"), tint[0], tint[1], tint[2]);
                gl.uniform1f(at("u_tintAmount"), ids.has(d.id) ? 0.45 : role ? role.amount : d.id === hover ? 0.18 : 0);
                gl.uniform1f(at("u_alpha"), voids ? VOID_ALPHA : 1);
                gl.bindBuffer(gl.ARRAY_BUFFER, d.tri);
                gl.enableVertexAttribArray(mPos);
                gl.vertexAttribPointer(mPos, 3, gl.FLOAT, false, 24, 0);
                gl.enableVertexAttribArray(mNor);
                gl.vertexAttribPointer(mNor, 3, gl.FLOAT, false, 24, 12);
                const parts = d.layerColors.length && d.layerColors.reduce((n, x) => n + x.count * 3, 0) === d.triCount
                    ? d.layerColors.map(x => ({ count: x.count * 3, color: x.color })) : [{ count: d.triCount, color: d.color }];
                let first = 0;
                for (const [index, part] of parts.entries()) {
                    const gradient = d.layerGradients?.[index] ?? d.gradient;
                    gl.uniform1f(at("u_gradient"), gradient ? 1 : 0);
                    if (gradient) {
                        const top = hexRgb01(gradient.top), bottom = hexRgb01(gradient.bottom);
                        gl.uniform3f(at("u_top"), top[0], top[1], top[2]);
                        gl.uniform3f(at("u_bottom"), bottom[0], bottom[1], bottom[2]);
                        gl.uniform1f(at("u_zMin"), d.zMin);
                        gl.uniform1f(at("u_zMax"), d.zMax);
                        gl.uniform1f(at("u_boundary"), gradient.position / 100);
                        gl.uniform1f(at("u_fadeWidth"), gradient.fade_width / 100);
                        gl.uniform1f(at("u_abrupt"), gradient.transition === "abrupt" ? 1 : 0);
                    }
                    const hex = part.color && /^#[0-9a-f]{6}$/i.test(part.color) ? part.color : null;
                    const base = voids ? VOID_COLOR : hex
                        ? hexRgb01(hex)
                        : MATERIAL_COLOR[d.material ?? ""] ?? FALLBACK_COLOR;
                    gl.uniform3f(at("u_color"), base[0], base[1], base[2]);
                    gl.drawArrays(gl.TRIANGLES, first, part.count);
                    first += part.count;
                }
            }
        };
        const widthPx = edgePixels(plan) * dpr;
        gl.polygonOffset(edgeOffsetFactor(plan.edges ? widthPx : 0), 1); // faces yield to the edges drawn over them, as far as the line is wide
        if (plan.faces !== "none")
            paintSolids(false); // wireframe fills nothing
        if (!this.clean && this.drawables.some((d) => d.category === "void")) { // construction cutters appear only while editing, never in snapshots or exported frames
            gl.enable(gl.BLEND);
            gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
            gl.depthMask(false);
            paintSolids(true);
            gl.depthMask(true);
            gl.disable(gl.BLEND);
        }
        gl.disableVertexAttribArray(mNor);
        // edges: quads of the width the mode asks for (WebGL's own lines are always one pixel)
        if (plan.edges && this.edges) {
            const target = [Math.round(this.width * dpr), Math.round(this.height * dpr)];
            for (const d of this.drawables) {
                if (this.clean && d.category === "void")
                    continue;
                const c = ids.has(d.id) ? select : ink;
                this.edges.draw(d.edge, d.edgeCount / 2, vp, target, widthPx, [c[0], c[1], c[2], 1]);
            }
        }
        else if (plan.edges) { // no edge renderer on this GPU: one-pixel lines
            gl.useProgram(line);
            gl.enableVertexAttribArray(aPos);
            for (const d of this.drawables) {
                if (this.clean && d.category === "void")
                    continue;
                const c = ids.has(d.id) ? select : ink;
                gl.uniform4f(uColor, c[0], c[1], c[2], 1);
                gl.bindBuffer(gl.ARRAY_BUFFER, d.edge);
                gl.vertexAttribPointer(aPos, 3, gl.FLOAT, false, 0, 0);
                gl.drawArrays(gl.LINES, 0, d.edgeCount);
            }
        }
        this.paintRegulationBoxes();
        this.lastRender = { mode: visual.mode, shadows: !!shadowTex, edgePx: plan.edges ? widthPx : 0, shadowDraws: this.shadowDraws };
    }
    updateRegulationBoxes() {
        const map = this.store.regulationHighlights;
        if (this.alertSerial === this.sceneSerial && this.alertMap === map)
            return;
        this.alertSerial = this.sceneSerial;
        this.alertMap = map;
        this.alertBoxes = [];
        const gl = this.gl;
        if (!gl || !this.alertBuffer || !map.size)
            return;
        const positions = [];
        // One box per flagged element, however many drawables it is made of: two boxes on one element would add their opacity.
        const parts = new Map();
        for (const d of this.drawables) {
            if (!map.has(d.id))
                continue;
            const verts = parts.get(d.id) ?? [];
            for (const v of d.verts)
                verts.push(v);
            parts.set(d.id, verts);
        }
        for (const [id, verts] of parts) {
            const kind = map.get(id), box = kind ? alertBox(verts) : null;
            if (!kind || !box)
                continue;
            this.alertBoxes.push({ id, kind, box, first: positions.length / 3 });
            for (const v of box.triangles)
                positions.push(v);
            for (const v of box.edges)
                positions.push(v);
        }
        gl.bindBuffer(gl.ARRAY_BUFFER, this.alertBuffer);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(positions), gl.STATIC_DRAW);
    }
    pickRegulation(x, y, nearest) {
        if (this.clean)
            return null;
        this.updateRegulationBoxes();
        const ray = this.rayAt(x, y);
        if (!ray)
            return null;
        let id = null, best = nearest + 1e-6;
        for (const item of this.alertBoxes) {
            const distance = alertDistance(ray.origin, ray.dir, item.box);
            if (distance !== null && distance < best) {
                id = item.id;
                best = distance;
            }
        }
        return id;
    }
    paintRegulationBoxes() {
        if (this.clean)
            return;
        this.updateRegulationBoxes();
        const gl = this.gl, m = this.matrices, program = this.lineProgram;
        if (!gl || !m || !program || !this.alertBuffer || !this.alertBoxes.length)
            return;
        gl.useProgram(program);
        gl.uniformMatrix4fv(gl.getUniformLocation(program, "u_vp"), false, m.viewProjection);
        const pos = gl.getAttribLocation(program, "a_pos"), color = gl.getUniformLocation(program, "u_color");
        gl.bindBuffer(gl.ARRAY_BUFFER, this.alertBuffer);
        gl.enableVertexAttribArray(pos);
        gl.vertexAttribPointer(pos, 3, gl.FLOAT, false, 0, 0);
        const blended = gl.isEnabled(gl.BLEND), culled = gl.isEnabled(gl.CULL_FACE), offset = gl.isEnabled(gl.POLYGON_OFFSET_FILL);
        const depthMask = gl.getParameter(gl.DEPTH_WRITEMASK), depthFunc = gl.getParameter(gl.DEPTH_FUNC);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
        gl.depthMask(false);
        gl.enable(gl.CULL_FACE);
        gl.disable(gl.POLYGON_OFFSET_FILL);
        try {
            for (const item of this.alertBoxes) {
                const [r, g, b] = this.parseColor(alertColor(item.kind));
                gl.uniform4f(color, r, g, b, alertFillAlpha());
                gl.drawArrays(gl.TRIANGLES, item.first, item.box.triangles.length / 3);
                // A door or window sits inside its wall, which would hide the whole outline: the hidden part is drawn first, fainter, then the part in sight.
                const edges = [gl.LINES, item.first + item.box.triangles.length / 3, item.box.edges.length / 3];
                gl.depthFunc(gl.ALWAYS);
                gl.uniform4f(color, r, g, b, ALERT_STYLE.hiddenAlpha);
                gl.drawArrays(...edges);
                gl.depthFunc(depthFunc);
                gl.uniform4f(color, r, g, b, ALERT_STYLE.outlineAlpha);
                gl.drawArrays(...edges);
            }
        }
        finally {
            gl.depthMask(depthMask);
            gl.depthFunc(depthFunc);
            if (!blended)
                gl.disable(gl.BLEND);
            if (!culled)
                gl.disable(gl.CULL_FACE);
            if (offset)
                gl.enable(gl.POLYGON_OFFSET_FILL);
        }
    }
    paintRegulationLegend(ctx, font, ink) {
        if (this.clean || !this.alertBoxes.length)
            return;
        const kinds = new Set(this.alertBoxes.map(a => a.kind));
        const labels = [["verified_rule", ALERT_STYLE.labels.verified_rule], ["screening", ALERT_STYLE.labels.screening]];
        ctx.save();
        ctx.font = "12px " + font;
        ctx.textAlign = "right";
        ctx.textBaseline = "bottom";
        let y = this.height - 16;
        for (const [kind, label] of labels)
            if (kinds.has(kind)) {
                const line = `${label} · ${ALERT_STYLE.hint}`, width = ctx.measureText(line).width;
                ctx.fillStyle = this.css("--paper", "#fff");
                ctx.fillRect(this.width - width - 26, y - 16, width + 20, 18);
                ctx.fillStyle = alertColor(kind);
                ctx.fillRect(this.width - width - 22, y - 11, 8, 8);
                ctx.fillStyle = ink;
                ctx.fillText(line, this.width - 8, y);
                y -= 20;
            }
        ctx.restore();
    }
    project(p) {
        if (!this.matrices)
            return null;
        const [x, y, , w] = transform(this.matrices.viewProjection, p);
        if (w <= 0)
            return null;
        return [((x / w + 1) / 2) * this.width, ((1 - y / w) / 2) * this.height];
    }
    /** An arrow from each parent to its child for the selection's relationships, and a legend of what the tints mean. */
    paintRelations(ctx) {
        const roles = this.store.relationRoles;
        if (!roles)
            return;
        const centre = (id) => {
            const d = this.drawables.find((o) => o.id === id);
            if (!d || !d.verts.length)
                return null;
            const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
            for (const v of d.verts)
                for (let i = 0; i < 3; i++) {
                    lo[i] = Math.min(lo[i] ?? 0, v[i] ?? 0);
                    hi[i] = Math.max(hi[i] ?? 0, v[i] ?? 0);
                }
            return this.project([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2]);
        };
        ctx.save();
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = "rgba(224, 140, 12, 0.95)";
        ctx.fillStyle = "rgba(224, 140, 12, 0.95)";
        ctx.setLineDash([6, 4]);
        for (const [parent, child] of this.store.relationEdges) {
            const a = centre(parent ?? ""), b = centre(child ?? "");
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
    paintOverlay() {
        const ctx = this.octx;
        ctx.clearRect(0, 0, this.width, this.height);
        const font = this.css("--font-ui", "sans-serif");
        const ink = this.css("--ink", "#1a1d23"), select = this.css("--select", "#1a5fd1");
        if (!this.clean) {
            for (const datum of this.store.scene?.references ?? []) {
                const points = datum.points.map(p => this.project(p));
                ctx.strokeStyle = this.store.selection?.kind === "model" && this.store.selection.ids.includes(datum.id) ? select : "#148949";
                ctx.lineWidth = 1.5;
                ctx.beginPath();
                points.forEach((p, i) => { if (p) {
                    if (i && points[i - 1])
                        ctx.lineTo(...p);
                    else
                        ctx.moveTo(...p);
                } });
                ctx.stroke();
            }
        }
        this.paintPlacement(ctx, font, select);
        if (!this.clean) {
            this.paintRelations(ctx);
            this.measure?.paint(ctx, font, select, this.css("--paper", "#fff"), ink);
        }
        const box = this.gesture?.moved ? this.gesture.box : null;
        if (box && !this.clean) {
            const [x, y, w, h2] = [box.from[0], box.from[1], box.to[0] - box.from[0], box.to[1] - box.from[1]];
            ctx.save();
            ctx.strokeStyle = select;
            ctx.fillStyle = select;
            ctx.lineWidth = 1;
            ctx.setLineDash(isCrossing(box.from, box.to) ? [5, 4] : []); // dashed: takes what it touches
            ctx.globalAlpha = 0.13;
            ctx.fillRect(x, y, w, h2);
            ctx.globalAlpha = 1;
            ctx.strokeRect(x, y, w, h2);
            ctx.restore();
        }
        // wall rubber band
        if ((this.store.tool === "reference_line" || this.store.tool === "wall" || this.store.tool === "beam" || this.store.tool === "column" || this.store.tool === "section") && this.ground) {
            const g = this.project(this.ground);
            if (g) {
                ctx.strokeStyle = select;
                ctx.lineWidth = 1.5;
                ctx.beginPath();
                ctx.arc(g[0], g[1], 5, 0, Math.PI * 2);
                ctx.stroke();
            }
            if (this.wallStart && g) {
                const s = this.project(this.wallStart);
                if (s) {
                    if (this.store.tool === "wall") { // the footprint the wall will have, beside the line that is drawn
                        const wo = this.store.wallOptions, a = this.wallStart, b = this.ground, len = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
                        const ux = -(b[1] - a[1]) / len, uy = (b[0] - a[0]) / len, half = wo.thickness / 2000, shift = wallCentreShift(wo.reference, wo.offset, wo.thickness) / 1000;
                        const quad = [[a, 1], [b, 1], [b, -1], [a, -1]].map(([q, sgn]) => this.project([q[0] + ux * (shift + sgn * half), q[1] + uy * (shift + sgn * half), q[2]]));
                        if (quad.every((q) => q)) {
                            ctx.beginPath();
                            quad.forEach((q, i) => (i ? ctx.lineTo(q[0], q[1]) : ctx.moveTo(q[0], q[1])));
                            ctx.closePath();
                            ctx.fillStyle = withAlpha(select, 0.14);
                            ctx.fill();
                        }
                    }
                    ctx.setLineDash([6, 4]);
                    ctx.beginPath();
                    ctx.moveTo(s[0], s[1]);
                    ctx.lineTo(g[0], g[1]);
                    ctx.stroke();
                    ctx.setLineDash([]);
                    const len = Math.hypot(this.ground[0] - this.wallStart[0], this.ground[1] - this.wallStart[1]);
                    ctx.font = `12px ${font}`;
                    const label = `${len.toFixed(2)} m`;
                    const w = ctx.measureText(label).width + 10;
                    ctx.fillStyle = this.css("--paper", "#fff");
                    ctx.fillRect(g[0] + 12, g[1] + 12, w, 20);
                    ctx.strokeRect(g[0] + 12.5, g[1] + 12.5, w, 20);
                    ctx.fillStyle = ink;
                    ctx.textBaseline = "middle";
                    ctx.fillText(label, g[0] + 17, g[1] + 22.5);
                }
            }
        }
        this.paintGhost(ctx, font, select);
        const turning = this.gesture;
        if (turning?.moved && !turning.pan && !turning.look && turning.pivot) { // show what the view is turning about
            const at = this.project(turning.pivot);
            if (at) {
                ctx.strokeStyle = select;
                ctx.lineWidth = 1.5;
                ctx.beginPath();
                ctx.arc(at[0], at[1], 6, 0, Math.PI * 2);
                ctx.moveTo(at[0] - 10, at[1]);
                ctx.lineTo(at[0] + 10, at[1]);
                ctx.moveTo(at[0], at[1] - 10);
                ctx.lineTo(at[0], at[1] + 10);
                ctx.stroke();
            }
        }
        this.paintRegulationLegend(ctx, font, ink);
        this.paintAxes(ctx, font);
        this.paintCube(ctx, font, ink);
    }
    /** Feedback for the floor, roof and opening tools: the outline so far, and where a door or window would land. */
    paintPlacement(ctx, font, color) {
        const tool = this.store.tool;
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.lineWidth = 1.5;
        if ((tool === "reference_polyline" || tool === "floor" || tool === "roof") && (this.polyPts.length || this.ground)) {
            const pts = [...this.polyPts, ...(this.ground ? [this.ground] : [])].map((p) => this.project(p)).filter((q) => !!q);
            ctx.setLineDash([6, 4]);
            ctx.beginPath();
            pts.forEach((q, i) => { if (i)
                ctx.lineTo(q[0], q[1]);
            else
                ctx.moveTo(q[0], q[1]); });
            if (tool !== "reference_polyline" && this.polyPts.length > 1)
                ctx.lineTo((pts[0] ?? [0, 0])[0], (pts[0] ?? [0, 0])[1]);
            ctx.stroke();
            ctx.setLineDash([]);
            for (const q of pts) {
                ctx.beginPath();
                ctx.arc(q[0], q[1], 3.5, 0, Math.PI * 2);
                ctx.fill();
            }
        }
        if ((tool === "door" || tool === "window") && this.openingAt) {
            const q = this.project(this.openingAt);
            if (q) {
                ctx.beginPath();
                ctx.arc(q[0], q[1], 6, 0, Math.PI * 2);
                ctx.stroke();
                ctx.font = `12px ${font}`;
                ctx.textBaseline = "middle";
                ctx.fillText(tool === "door" ? "Door" : "Window", q[0] + 12, q[1]);
            }
        }
    }
    /** The XYZ triad, bottom-left: the real axes of the model, rotated with the camera. */
    paintAxes(ctx, font) {
        if (!this.matrices)
            return;
        const o = [56, this.height - 56];
        const axes = [["X", [1, 0, 0], "#e0452f"], ["Y", [0, 1, 0], "#2fa84f"], ["Z", [0, 0, 1], "#2f6de0"]];
        const view = this.matrices.view;
        ctx.lineWidth = 2;
        ctx.font = `bold 12px ${font}`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        for (const [name, v, color] of axes) {
            const [x, y] = transform(view, [v[0], v[1], v[2]]);
            const [x0, y0] = transform(view, [0, 0, 0]);
            const dx = (x - x0) * 34, dy = -(y - y0) * 34;
            ctx.strokeStyle = color;
            ctx.fillStyle = color;
            ctx.beginPath();
            ctx.moveTo(o[0], o[1]);
            ctx.lineTo(o[0] + dx, o[1] + dy);
            ctx.stroke();
            ctx.fillText(name, o[0] + dx * 1.3, o[1] + dy * 1.3);
        }
    }
    /** The view cube, top-right. Click a face to look straight at it. Drawn by the module Modeller shares (view_cube.ts) from the shared view table (view_presets.ts). */
    paintCube(ctx, font, ink) {
        if (!this.matrices)
            return;
        this.cubeFaces = paintViewCube(ctx, this.matrices.view, this.width, { font, ink, border: this.css("--border", "#999999") }, standardViews(PITCH_LIMIT));
    }
    cubeHit(x, y) { return cubeHit(this.cubeFaces, x, y); }
    /** For tests: how many triangles are being drawn, and the camera, without touching GL state. */
    get stats() {
        return { objects: this.drawables.length, triangles: this.drawables.reduce((n, d) => n + d.triCount / 3, 0), webgl: !!this.gl };
    }
    /** Where a world point is on screen, for tests that click on model geometry. */
    screenOf(p) { return this.project(p); }
}
