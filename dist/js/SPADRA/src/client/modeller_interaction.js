/** What a pointer and a keyboard do in Modeller's 3D view, with no DOM: the viewport forwards its events here and paints what comes back, and
 *  tests_ts/modeller_interaction.test.ts drives the same class with synthetic events (rays built from a real camera) and checks the operations it produces.
 *
 *  Buttons:  left = create (while a shape is armed), move or select; middle = orbit; right = pan (a right click that does not move cancels what is being drawn);
 *  Alt+left also orbits. The wheel zooms about the pointer.
 *  Left, no tool: a click picks at the current level (Object, Vertex, Edge, Face); a drag that starts on something already selected carries the selection (whole
 *  objects at the Object level, vertices, edges or faces at the others); a drag that starts anywhere else draws a rectangle that picks what it wholly encloses and
 *  can see. Shift adds, Ctrl toggles; a click on nothing clears.
 *  Move tool (W): a press on something picks it if it is not picked yet and carries it; a drag from empty space carries what is already selected.
 *  While carrying: the pointer moves the selection in the plane the view looks at (the ground in a free view), snapped to the grid; Ctrl at the start, or X, Y, Z
 *  while dragging, lock it to one world axis (the same key again lets go); Esc cancels. */
import { dot, orbitAbout, sub, zoomAt } from "./math3d.js";
import { CreationSession, shapeById } from "./modeller_create.js";
import { gridLines, snapIncrement, unitsPerPixelAtTarget } from "./modeller_grid.js";
import { centreOfObjects, centreOfSelection, moveObjectsOp, moveOp, pickAt, pickRegion, Selection } from "./modeller_pick.js";
import { constructionFrame, frameFromNormal, fromPlane, heightOnAxis, hitPlane, pointerRay, snapOnPlane, snapValue, toPlane } from "./modeller_plane.js";
import { extentOf, formatLength, sceneBounds } from "./modeller_scene.js";
import { planeOfView, standardViews, HOME } from "./view_presets.js";
const CLICK_PIXELS = 4;
/** What the status line says while something can be carried. */
const MOVE_HINT = "Drag to move the selection. Ctrl, or X, Y, Z while dragging, locks one axis. Esc cancels.";
const PITCH_LIMIT = 1.5;
const AXES = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
const AXIS_NAME = ["X", "Y", "Z"];
export class Interaction {
    env;
    fx;
    tool = { kind: "select" };
    selection = new Selection();
    session = null;
    hover = null;
    marquee = null;
    /** The world displacement of a sub-element move in progress (shown, not yet sent). */
    moving = null;
    drag = null;
    pointer = { x: 0, y: 0 };
    /** When true the next picks see through surfaces (the person asked for X-ray). */
    xray = false;
    constructor(env, fx) {
        this.env = env;
        this.fx = fx;
    }
    // ------------------------------------------------------------------------------------------------------------ derived
    size() { return this.env.size(); }
    extent() { return extentOf(sceneBounds([...this.env.bodies()])); }
    upp() { return unitsPerPixelAtTarget(this.env.camera, this.size().h); }
    /** The plane a shape is drawn on now: the plane the view looks straight at, or the work plane. */
    frame() { return constructionFrame(this.env.camera, this.env.workplane()); }
    ray(x, y) { const { w, h } = this.size(); return pointerRay(this.env.camera, w, h, this.extent(), x, y); }
    /** The increment the pointer snaps to: the grid, or the coarser spacing it is drawn at when zoomed far out. */
    snapStep() { return snapIncrement(this.env.gridStep(), this.upp()); }
    snap() { return { on: this.env.snapOn(), step: this.snapStep() }; }
    ctx() {
        return { snap: () => this.snap(), unit: () => this.env.unit(), unitsPerPixel: () => this.upp(), farLimit: () => Math.max(1, this.extent()) * 60 + this.env.camera.distance * 4,
            format: (v) => formatLength(v, this.env.unit()) };
    }
    ptr(x, y, shift = false) { return { ray: this.ray(x, y), x, y, shift }; }
    // ------------------------------------------------------------------------------------------------------------ tools
    setTool(tool) {
        if (this.session && this.session.phase !== "done")
            this.session.cancel();
        this.session = null;
        this.drag = null;
        this.moving = null;
        this.marquee = null;
        this.tool = tool;
        if (tool.kind === "create") {
            const shape = shapeById(tool.shape);
            if (!shape) {
                this.tool = { kind: "select" };
                this.fx.status(`There is no shape called “${tool.shape}”.`);
            }
            else {
                this.session = new CreationSession(shape, this.ctx());
                this.fx.status(this.session.hud().prompt);
            }
        }
        else if (tool.kind === "move")
            this.fx.status(MOVE_HINT);
        this.fx.tool(this.tool);
        this.fx.repaint();
    }
    setMode(mode) {
        this.selection.setMode(mode, this.env.bodies());
        this.hover = null;
        this.fx.selection();
        this.fx.status(this.selection.describe());
        this.fx.repaint();
    }
    creating() { return this.session !== null && (this.session.phase === "armed" || this.session.phase === "placing"); }
    hud() { return this.creating() ? this.session.hud() : null; }
    preview() { return this.creating() ? this.session.preview() : null; }
    // ------------------------------------------------------------------------------------------------------------ pointer
    down(e) {
        this.pointer = { x: e.x, y: e.y };
        if (e.button === 1 || (e.button === 0 && e.alt)) {
            this.drag = { kind: "orbit", x: e.x, y: e.y, moved: false, button: e.button };
            return;
        }
        if (e.button === 2) {
            this.drag = { kind: "pan", x: e.x, y: e.y, moved: false, button: 2 };
            return;
        }
        if (e.button !== 0)
            return;
        if (this.creating()) {
            this.drag = { kind: "create" };
            this.step(this.session.press(this.ptr(e.x, e.y, e.shift), this.frame()));
            return;
        }
        if (this.tool.kind === "move") {
            this.pressInMoveTool(e);
            return;
        }
        const hit = e.shift ? null : this.hitAt(e.x, e.y);
        this.drag = { kind: "select", x: e.x, y: e.y, how: e.shift && e.ctrl ? "remove" : e.shift ? "add" : e.ctrl ? "toggle" : "replace", moved: false, grab: !!hit && this.isSelected(hit), ctrl: e.ctrl };
    }
    /** What is under the pointer at the current level. */
    hitAt(x, y) {
        const { w, h } = this.size();
        return pickAt([...this.env.bodies()], this.env.camera, w, h, this.extent(), x, y, this.selection.mode, { xray: this.xray });
    }
    /** Whether a hit is part of the selection (at the Object level any body of a picked object is). */
    isSelected(hit) {
        return this.selection.mode === "object" ? this.selection.objects().has(hit.object) : this.selection.has(hit.body, hit.id);
    }
    /** True when a press here would carry the selection: the Move tool is on, or the pointer rests on something selected. For the cursor shape. */
    canGrab() { return this.tool.kind === "move" || (this.hover !== null && this.isSelected(this.hover)); }
    /** True while a selection is being carried. */
    carrying() { return this.drag?.kind === "move"; }
    /** Move tool: pressing on something picks it (unless it is picked) and carries it; pressing on nothing carries what is selected once the pointer goes past a click,
     *  and is a click that clears when it does not. */
    pressInMoveTool(e) {
        const hit = this.hitAt(e.x, e.y);
        if (hit) {
            if (!this.isSelected(hit)) {
                this.selection.apply({ body: hit.body, id: hit.id }, e.shift ? "add" : "replace");
                this.fx.selection();
                this.fx.status(this.selection.describe());
                this.fx.repaint();
            }
            this.beginMove(e.x, e.y, e.ctrl);
            return;
        }
        this.drag = { kind: "select", x: e.x, y: e.y, how: e.shift ? "add" : "replace", moved: false, grab: this.selection.count() > 0, ctrl: e.ctrl };
    }
    move(e) {
        this.pointer = { x: e.x, y: e.y };
        const d = this.drag;
        if (!d) {
            if (this.creating()) {
                this.session.move(this.ptr(e.x, e.y, !!e.shift), this.frame());
                this.fx.repaint();
            }
            else
                this.fx.repaint(); // the hover is found on the next paint (``updateHover``)
            return;
        }
        if (d.kind === "orbit" || d.kind === "pan") {
            const dx = e.x - d.x, dy = e.y - d.y;
            if (!d.moved && Math.hypot(dx, dy) < CLICK_PIXELS)
                return;
            d.moved = true;
            d.x = e.x;
            d.y = e.y;
            if (d.kind === "orbit")
                orbitAbout(this.env.camera, this.env.camera.target, -dx * 0.008, dy * 0.008, PITCH_LIMIT);
            else
                this.pan(dx, dy);
            this.fx.repaint();
            return;
        }
        if (d.kind === "create") {
            this.session?.move(this.ptr(e.x, e.y, !!e.shift), this.frame());
            this.fx.repaint();
            return;
        }
        if (d.kind === "select") {
            if (!d.moved && Math.hypot(e.x - d.x, e.y - d.y) >= CLICK_PIXELS) {
                d.moved = true;
                if (d.grab) { // the press was on the selection: this is a move, not a rectangle
                    this.drag = null;
                    if (this.beginMove(d.x, d.y, d.ctrl)) {
                        const m = this.drag;
                        if (m && m.kind === "move")
                            this.moveTo(m, e.x, e.y);
                        this.fx.repaint();
                    }
                    return;
                }
            }
            if (d.moved) {
                this.marquee = { x0: d.x, y0: d.y, x1: e.x, y1: e.y };
                this.fx.repaint();
            }
            return;
        }
        if (d.kind === "move") {
            this.moveTo(d, e.x, e.y);
            this.fx.repaint();
        }
    }
    up(e) {
        const d = this.drag;
        this.drag = null;
        if (!d)
            return;
        if (d.kind === "orbit") {
            this.fx.repaint();
            return;
        }
        if (d.kind === "pan") {
            if (!d.moved && this.creating())
                this.cancelCreation("Cancelled.");
            else if (!d.moved && this.fx.context) {
                const hit = this.hitAt(e.x, e.y);
                if (hit && !this.isSelected(hit)) {
                    this.selection.apply(hit, "replace");
                    this.fx.selection();
                }
                this.fx.context(e.x, e.y);
            }
            this.fx.repaint();
            return;
        }
        if (d.kind === "create") {
            if (this.session)
                this.step(this.session.release(this.ptr(e.x, e.y, e.shift)));
            return;
        }
        if (d.kind === "move") {
            this.finishMove(d);
            return;
        }
        if (d.kind !== "select")
            return;
        const { w, h } = this.size(), bodies = [...this.env.bodies()], mode = this.selection.mode;
        this.marquee = null;
        if (d.moved) {
            const region = pickRegion(bodies, this.env.camera, w, h, this.extent(), { x0: d.x, y0: d.y, x1: e.x, y1: e.y }, mode, { xray: this.xray });
            this.selection.applyRegion(region, d.how);
        }
        else {
            const hit = pickAt(bodies, this.env.camera, w, h, this.extent(), e.x, e.y, mode, { xray: this.xray });
            this.selection.apply(hit ? { body: hit.body, id: hit.id } : null, hit ? d.how : "replace");
        }
        this.fx.selection();
        this.fx.status(this.selection.count() ? `${this.selection.describe()}. Drag it to move it.` : this.selection.describe());
        this.fx.repaint();
    }
    /** Where the pointer rests changes what is under it; called once per paint (a pick walks the triangles, so not on every move). */
    updateHover() {
        if (this.drag || this.creating()) {
            const had = this.hover !== null;
            this.hover = null;
            return had;
        }
        const { w, h } = this.size();
        const next = pickAt([...this.env.bodies()], this.env.camera, w, h, this.extent(), this.pointer.x, this.pointer.y, this.selection.mode, { xray: this.xray });
        const same = (a, b) => (a === null && b === null) || (!!a && !!b && a.id === b.id && a.body === b.body && a.kind === b.kind);
        const changed = !same(this.hover, next);
        this.hover = next;
        return changed;
    }
    wheel(deltaY, x, y) {
        const { w, h } = this.size();
        zoomAt(this.env.camera, deltaY > 0 ? 1.12 : 1 / 1.12, (x / w) * 2 - 1, 1 - (y / h) * 2, w, h, this.extent());
        if (this.creating())
            this.session.move(this.ptr(this.pointer.x, this.pointer.y), this.frame());
        this.fx.repaint();
    }
    // ------------------------------------------------------------------------------------------------------------ keys
    /** Returns true when the key was used. */
    key(k, mods = {}) {
        if (this.drag?.kind === "move") {
            if (k === "Escape") {
                this.cancelMove();
                return true;
            }
            const axis = { x: 0, y: 1, z: 2 }[k.toLowerCase()];
            if (axis !== undefined && !mods.ctrl && !mods.alt) {
                this.lockAxis(axis);
                return true;
            }
            return false;
        }
        if (this.creating()) {
            if (k === "Escape") {
                this.cancelCreation("Cancelled.");
                return true;
            }
            if (k === "Enter") {
                this.step(this.session.enter());
                return true;
            }
            if (k === "Backspace") {
                this.step(this.session.back());
                return true;
            }
            return false;
        }
        if (mods.alt && !mods.ctrl) {
            const mode = { "0": "object", "1": "vertex", "2": "edge", "3": "face" }[k];
            if (mode) {
                this.setMode(mode);
                return true;
            }
        }
        if ((k === "w" || k === "W") && !mods.ctrl && !mods.alt) {
            this.setTool(this.tool.kind === "move" ? { kind: "select" } : { kind: "move" });
            return true;
        }
        if (k === "Escape") {
            if (this.tool.kind !== "select") {
                this.setTool({ kind: "select" });
                return true;
            }
            if (this.selection.count()) {
                this.selection.clear();
                this.fx.selection();
                this.fx.status(this.selection.describe());
                this.fx.repaint();
                return true;
            }
        }
        return false;
    }
    /** A size typed while drawing. */
    typed(text) { if (this.creating())
        this.step(this.session.typed(text)); }
    // ------------------------------------------------------------------------------------------------------------ creation
    step(st) {
        if (st.kind === "commit") {
            this.session = null;
            this.drag = null;
            this.tool = { kind: "select" };
            this.fx.tool(this.tool);
            this.fx.create(st.op, st.name, st.shape);
        }
        else if (st.kind === "cancelled") {
            this.session = null;
            this.tool = { kind: "select" };
            this.fx.tool(this.tool);
            this.fx.status("Cancelled.");
        }
        else if (st.kind === "refused")
            this.fx.status(st.message);
        else if (st.kind === "changed")
            this.fx.status(st.message ?? this.session?.hud().prompt ?? "");
        this.fx.repaint();
    }
    cancelCreation(message) {
        this.session?.cancel();
        this.session = null;
        this.drag = null;
        this.tool = { kind: "select" };
        this.fx.tool(this.tool);
        this.fx.status(message);
        this.fx.repaint();
    }
    // ------------------------------------------------------------------------------------------------------------ camera
    pan(dx, dy) {
        const c = this.env.camera, { h } = this.size(), k = (c.distance * Math.tan(Math.PI / 8) * 2) / h, s = Math.sin(c.yaw), co = Math.cos(c.yaw), sp = Math.sin(c.pitch);
        const t = c.target;
        c.target = [t[0] - dx * co * k + dy * s * sp * k, t[1] - dx * s * k - dy * co * sp * k, t[2] + dy * Math.cos(c.pitch) * k];
    }
    /** Turn the view to a standard one (or Home), keeping what it is looking at and how far. */
    viewTo(id) {
        const c = this.env.camera;
        if (id === "home") {
            c.yaw = HOME.yaw;
            c.pitch = HOME.pitch;
        }
        else {
            const v = standardViews().find((s) => s.id === id);
            if (!v)
                return;
            c.yaw = v.yaw;
            c.pitch = v.pitch;
        }
        this.fx.repaint();
    }
    setOrtho(on) { this.env.camera.ortho = on; this.fx.repaint(); }
    // ------------------------------------------------------------------------------------------------------------ carrying the selection
    movable() {
        const out = [];
        if (this.selection.mode === "object")
            return out;
        for (const b of this.env.bodies()) {
            const ids = this.selection.ids(b.id);
            if (ids.size)
                out.push({ body: b, ids });
        }
        return out;
    }
    /** The middle of what would move: the box around the picked objects, or the centre of the vertices an edit at this level moves. */
    beginAxisDrag(x, y, axis) {
        if (this.tool.kind !== "move" || !this.beginMove(x, y, false))
            return;
        this.lockAxis(axis);
        if (this.drag?.kind === "move" && this.drag.axis === null)
            this.drag = null;
    }
    centroid() {
        if (this.selection.mode === "object")
            return centreOfObjects(this.env.bodies(), this.selection.objects());
        let n = 0, sx = 0, sy = 0, sz = 0;
        for (const { body, ids } of this.movable()) {
            const c = centreOfSelection(body, this.selection.mode, ids);
            if (c) {
                n++;
                sx += c[0];
                sy += c[1];
                sz += c[2];
            }
        }
        return n ? [sx / n, sy / n, sz / n] : null;
    }
    /** Start carrying the selection from a press at (x, y). Ctrl locks the move to the vertical. False (with the reason in the status line) when it cannot start. */
    beginMove(x, y, ctrl) {
        const centroid = this.centroid();
        if (!centroid) {
            this.fx.status(`Select ${this.selection.mode === "object" ? "an object" : `some ${this.selection.mode}s`} first (Alt+0, Alt+1, Alt+2, Alt+3 choose the level).`);
            return false;
        }
        const view = planeOfView(this.env.camera, centroid);
        const frame = view ? { origin: centroid, u: view.u, v: view.v, n: view.n, name: view.name } : frameFromNormal(centroid, [0, 0, 1], "Ground plane");
        const ray = this.ray(x, y);
        const h0 = ray ? hitPlane(ray, frame, Infinity) : null;
        const k0 = ray ? heightOnAxis(ray, centroid, AXES[2]) : null;
        if (!ctrl && !h0) {
            this.fx.status("The pointer does not reach the plane the selection moves in from here. Change the view.");
            return false;
        }
        if (ctrl && k0 === null) {
            this.fx.status("Looking straight down, up and down cannot be told apart. Tilt the view first.");
            return false;
        }
        this.drag = { kind: "move", frame, axis: ctrl ? 2 : null, start: h0 ? h0.point : centroid, k0: k0 ?? 0, ray0: ray, centroid, delta: [0, 0, 0] };
        this.fx.status(MOVE_HINT);
        return true;
    }
    /** Where the selection is for the pointer at (x, y). Whole objects keep their place on the grid (they move by whole grid steps); vertices, edges and faces land on it. */
    moveTo(d, x, y) {
        const ray = this.ray(x, y);
        if (!ray)
            return;
        const snap = this.snap(), relative = this.selection.mode === "object";
        if (d.axis !== null) {
            const a = d.axis, k = heightOnAxis(ray, d.centroid, AXES[a]);
            if (k === null)
                return;
            const v = relative ? snapValue(k - d.k0, snap) : snapValue(d.centroid[a] + (k - d.k0), snap) - d.centroid[a];
            const delta = [0, 0, 0];
            delta[a] = v;
            d.delta = delta;
        }
        else {
            const hit = hitPlane(ray, d.frame, Infinity);
            if (!hit)
                return;
            if (relative) {
                const ds = snapValue(dot(sub(hit.point, d.start), d.frame.u), snap), dt = snapValue(dot(sub(hit.point, d.start), d.frame.v), snap);
                const p = fromPlane(d.frame, ds, dt, 0);
                d.delta = [p[0] - d.frame.origin[0], p[1] - d.frame.origin[1], p[2] - d.frame.origin[2]];
            }
            else {
                const raw = toPlane(d.frame, [d.centroid[0] + hit.point[0] - d.start[0], d.centroid[1] + hit.point[1] - d.start[1], d.centroid[2] + hit.point[2] - d.start[2]]);
                const sn = snapOnPlane(d.frame, raw.s, raw.t, snap);
                const p = fromPlane(d.frame, sn.s, sn.t, 0);
                d.delta = [p[0] - d.centroid[0], p[1] - d.centroid[1], p[2] - d.centroid[2]];
            }
        }
        this.moving = d.delta;
    }
    /** X, Y or Z while carrying: lock the move to that world axis, so the selection follows the pointer's projection onto it; the same key again goes back to the plane. */
    lockAxis(axis) {
        const d = this.drag;
        if (!d || d.kind !== "move")
            return;
        if (d.axis === axis) {
            d.axis = null;
            this.fx.status(`Moving in the ${d.frame.name.toLowerCase()}. ${MOVE_HINT}`);
        }
        else {
            const k = d.ray0 ? heightOnAxis(d.ray0, d.centroid, AXES[axis]) : null;
            if (k === null) {
                this.fx.status(`Looking along the ${AXIS_NAME[axis]} axis, a move along it cannot be told apart. Turn the view first.`);
                return;
            }
            d.axis = axis;
            d.k0 = k;
            this.fx.status(`Moving along ${AXIS_NAME[axis]} only. Press ${AXIS_NAME[axis]} again to move freely.`);
        }
        this.moveTo(d, this.pointer.x, this.pointer.y);
        this.fx.repaint();
    }
    cancelMove() {
        this.drag = null;
        this.moving = null;
        this.fx.status("Move cancelled.");
        this.fx.repaint();
    }
    finishMove(d) {
        this.moving = null;
        if (d.delta.every((v) => Math.abs(v) < 1e-9)) {
            this.fx.repaint();
            return;
        }
        const ops = [];
        if (this.selection.mode === "object") {
            const op = moveObjectsOp(this.selection.objects(), d.delta);
            if ("problem" in op)
                this.fx.status(op.problem);
            else
                ops.push(op);
        }
        else {
            for (const { body, ids } of this.movable()) {
                const op = moveOp(body, this.selection.mode, ids, d.delta);
                if ("problem" in op) {
                    this.fx.status(op.problem);
                    continue;
                }
                ops.push(op);
            }
        }
        if (ops.length)
            this.fx.move(ops);
        this.fx.repaint();
    }
    /** What the selection would look like moved by the drag in progress (for the viewport's ghost), or null. */
    movingBy() { return this.moving; }
    /** The axis the move in progress is locked to ("X", "Y" or "Z"), or null when it moves freely in the plane (or nothing is being carried). */
    moveAxis() { const d = this.drag; return d && d.kind === "move" && d.axis !== null ? AXIS_NAME[d.axis] : null; }
    // ------------------------------------------------------------------------------------------------------------ the grid, for painting
    gridLinesNow() {
        const { w, h } = this.size();
        return gridLines(this.frame(), this.env.camera, w, h, this.snapStep());
    }
}
