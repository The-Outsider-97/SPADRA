/** Cursor-driven shape creation for Modeller: one reusable session with shape-specific stages, and no DOM, so tests_ts/modeller_create.test.ts drives it with synthetic
 *  pointer events (rays built from a real camera) and checks the operation it would send.
 *
 *  Life of a session: ``armed`` (a shape is chosen; hovering shows where it would go) -> ``placing`` (the first press fixed the anchor and locked the construction plane;
 *  each further stage sets one dimension: a rectangle's corner, a radius, a height ...) -> ``done`` (the last stage was confirmed: ``commit`` carries the one server
 *  operation) or ``cancelled``. Nothing here touches the model: the preview is lines computed from the same numbers the operation will carry, so what is drawn and what
 *  is created agree, and a refused or cancelled session leaves nothing behind.
 *
 *  Gestures: press, drag and release sets the first stage (press = anchor, release = the dragged size); or click, move, click. Later stages are set by moving and
 *  clicking. Enter confirms the current stage, Backspace steps back, Escape (or a right click) cancels. A number typed for a stage replaces the pointer's value. */
import { add, dot, scaleV } from "./math3d.js";
import { clean, cleanPt, fromPlane, heightFromScreen, heightOnAxis, hitPlane, snapOnPlane, snapValue, validStep } from "./modeller_plane.js";
/** A drag shorter than this many pixels is a click (so click, move, click works). */
export const DRAG_PIXELS = 4;
export const MAX_SIZE = 1e8;
const S = (id, label, group, stages, stageNames, prompts, centred = false) => ({ id, label, group, stages, stageNames, prompts, centred });
const P_RECT = "Click and drag the base, or click one corner and then the opposite corner.";
const P_R = "Click the centre, then drag out the radius (or click again to set it).";
const P_H = "Move up or down to set the height, then click.";
export const SHAPES = [
    S("box", "Box", "mesh", ["rect", "height"], ["base", "height"], [P_RECT, P_H]),
    S("plane", "Plane", "mesh", ["rect"], ["corners"], [P_RECT]),
    S("sphere", "Sphere", "mesh", ["radius"], ["radius"], [P_R]),
    S("cylinder", "Cylinder", "mesh", ["radius", "height"], ["radius", "height"], [P_R, P_H]),
    S("cone", "Cone", "mesh", ["radius", "height", "radius2"], ["base radius", "height", "top radius"], [P_R, P_H, "Move to set the top radius (at the axis it is a point), then click."]),
    S("torus", "Torus", "mesh", ["radius", "radius2"], ["ring radius", "tube radius"], ["Click the centre, then drag out the ring radius.", "Move to set the tube radius, then click."]),
    S("tube", "Tube", "mesh", ["radius", "radius2", "height"], ["outer radius", "inner radius", "height"], [P_R, "Move to set the inner radius (smaller than the outer), then click.", P_H]),
    S("capsule", "Capsule", "mesh", ["radius", "height"], ["radius", "height"], [P_R, "Move up or down to set the overall height, then click."]),
    S("polyhedron", "Polyhedron", "mesh", ["radius"], ["radius"], ["Click the centre, then drag out the radius."]),
    S("brep:box", "B-rep box", "brep", ["rect", "height"], ["base", "height"], [P_RECT, P_H]),
    S("brep:cylinder", "B-rep cylinder", "brep", ["radius", "height"], ["radius", "height"], [P_R, P_H]),
    S("brep:cone", "B-rep cone", "brep", ["radius", "height", "radius2"], ["base radius", "height", "top radius"], [P_R, P_H, "Move to set the top radius (at the axis it is a point), then click."]),
    S("brep:sphere", "B-rep sphere", "brep", ["radius"], ["radius"], [P_R]),
    S("brep:torus", "B-rep torus", "brep", ["radius", "radius2"], ["ring radius", "tube radius"], ["Click the centre, then drag out the ring radius.", "Move to set the tube radius, then click."]),
    S("brep:extrude", "B-rep extrude", "brep", ["polygon", "height"], ["outline", "height"], ["Click the corners of the outline; click the first corner or press Enter to close it.", P_H]),
    S("brep:revolve", "B-rep revolve", "brep", ["polygon"], ["profile"], ["Click the corners of the profile on the Front plane, to the right of the vertical axis; close it with the first corner or Enter."]),
    S("nurbs:sphere", "NURBS sphere", "nurbs", ["radius"], ["radius"], [P_R]),
    S("nurbs:cylinder", "NURBS cylinder", "nurbs", ["radius", "height"], ["radius", "height"], [P_R, P_H]),
    S("nurbs:cone", "NURBS cone", "nurbs", ["radius", "height", "radius2"], ["base radius", "height", "top radius"], [P_R, P_H, "Move to set the top radius, then click."]),
    S("nurbs:torus", "NURBS torus", "nurbs", ["radius", "radius2"], ["ring radius", "tube radius"], ["Click the centre, then drag out the ring radius.", "Move to set the tube radius, then click."]),
    S("nurbs:points", "NURBS through points", "nurbs", ["rows"], ["points"], ["Click the points of the first row; Enter ends the row. Enter on an empty row makes the surface."]),
    S("polygon", "Polygon", "polygon", ["polygon", "height"], ["outline", "depth"], ["Click the corners; click the first corner or press Enter to close the outline.", "Move to set the depth, then click."]),
];
export const shapeById = (id) => SHAPES.find((s) => s.id === id);
// ------------------------------------------------------------------------------------------------------------------ geometry helpers
const TAU = Math.PI * 2;
function circle(f, c, r, h = 0, n = 48) {
    const at = (a) => add(add(c, scaleV(f.n, h)), add(scaleV(f.u, Math.cos(a) * r), scaleV(f.v, Math.sin(a) * r)));
    const out = [];
    for (let i = 0; i < n; i++)
        out.push([at((i / n) * TAU), at(((i + 1) / n) * TAU)]);
    return out;
}
/** A circle in the plane spanned by two unit directions (for the sphere's meridians). */
function ring(c, a, b, r, n = 48) {
    const at = (t) => add(c, add(scaleV(a, Math.cos(t) * r), scaleV(b, Math.sin(t) * r)));
    const out = [];
    for (let i = 0; i < n; i++)
        out.push([at((i / n) * TAU), at(((i + 1) / n) * TAU)]);
    return out;
}
const loop = (pts) => pts.map((p, i) => [p, pts[(i + 1) % pts.length]]);
/** A simple polygon has three or more distinct corners, an area, and no two sides crossing. Returns the reason it is not, or null. */
export function polygonProblem(pts) {
    if (pts.length < 3)
        return "A polygon needs at least three corners.";
    for (let i = 0; i < pts.length; i++)
        if (Math.hypot(pts[i][0] - pts[(i + 1) % pts.length][0], pts[i][1] - pts[(i + 1) % pts.length][1]) < 1e-9)
            return "Two neighbouring corners are in the same place.";
    const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const n = pts.length;
    for (let i = 0; i < n; i++)
        for (let j = i + 1; j < n; j++) {
            if (j === i + 1 || (i === 0 && j === n - 1))
                continue;
            const a = pts[i], b = pts[(i + 1) % n], c = pts[j], d = pts[(j + 1) % n];
            if (cross(a, b, c) * cross(a, b, d) < 0 && cross(c, d, a) * cross(c, d, b) < 0)
                return "The outline crosses itself.";
        }
    let area = 0;
    for (let i = 0; i < pts.length; i++) {
        const a = pts[i], b = pts[(i + 1) % pts.length];
        area += a[0] * b[1] - b[0] * a[1];
    }
    if (Math.abs(area) / 2 < 1e-9)
        return "The outline has no area: the corners are in a line.";
    return null;
}
export function previewBounds(p) {
    const pts = [...p.points, ...p.segments.flat()];
    if (!pts.length)
        return null;
    const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    for (const q of pts)
        for (let k = 0; k < 3; k++) {
            lo[k] = Math.min(lo[k], q[k]);
            hi[k] = Math.max(hi[k], q[k]);
        }
    return [lo, hi];
}
export class CreationSession {
    shape;
    ctx;
    phase = "armed";
    stage = 0;
    frame = null;
    a = null; // the anchor (a corner, a centre, the first point), in plane coordinates
    raw = null; // the pointer on the plane, unsnapped
    cur = null; // ... and snapped
    locked = {};
    live = {};
    pts = [];
    rows = [[]];
    down = null;
    moved = false;
    startY = 0;
    lastY = 0;
    screenMode = false;
    problem = "";
    square = false;
    hoverPoint = null;
    constructor(shape, ctx) {
        this.shape = shape;
        this.ctx = ctx;
    }
    get kind() { return this.shape.stages[Math.min(this.stage, this.shape.stages.length - 1)]; }
    fmt(v) { return this.ctx.format ? this.ctx.format(v) : `${+v.toPrecision(6)} ${this.ctx.unit()}`; }
    snap() { return this.ctx.snap(); }
    // ------------------------------------------------------------------------------------------------------------------ events
    /** Pointer movement. While armed this tracks where a press would anchor (on ``frameNow``); once placing it follows the locked plane. */
    move(ptr, frameNow) {
        if (this.phase === "armed") {
            const f = frameNow ?? this.frame;
            if (!f)
                return { kind: "none" };
            const hit = ptr.ray ? hitPlane(ptr.ray, f, this.ctx.farLimit()) : null;
            this.hoverPoint = hit ? snapOnPlane(f, hit.s, hit.t, this.snap()).point : this.hoverPoint;
            return { kind: "changed" };
        }
        if (this.phase !== "placing" || !this.frame)
            return { kind: "none" };
        if (this.down && !this.moved && Math.hypot(ptr.x - this.down.x, ptr.y - this.down.y) >= DRAG_PIXELS)
            this.moved = true;
        this.square = !!ptr.shift;
        this.lastY = ptr.y;
        this.follow(ptr);
        return { kind: "changed" };
    }
    /** The primary button went down. The first press anchors; later presses confirm the stage being set. */
    press(ptr, frameNow) {
        if (this.phase === "armed") {
            const hit = ptr.ray ? hitPlane(ptr.ray, frameNow, this.ctx.farLimit()) : null;
            if (!hit)
                return { kind: "refused", message: "The pointer does not reach the construction plane from here. Move it, or change the view." };
            const sn = snapOnPlane(frameNow, hit.s, hit.t, this.snap());
            this.frame = { ...frameNow };
            this.a = [sn.s, sn.t];
            this.raw = [hit.s, hit.t];
            this.cur = [sn.s, sn.t];
            this.phase = "placing";
            this.stage = 0;
            this.down = { x: ptr.x, y: ptr.y };
            this.moved = false;
            this.startY = ptr.y;
            this.problem = "";
            if (this.kind === "polygon")
                this.pts = [[sn.s, sn.t]];
            if (this.kind === "rows")
                this.rows = [[[sn.s, sn.t]]];
            return { kind: "changed", message: this.hud().prompt };
        }
        if (this.phase !== "placing" || !this.frame)
            return { kind: "none" };
        this.down = null;
        this.lastY = ptr.y;
        this.follow(ptr);
        return this.confirmPress(ptr);
    }
    /** The primary button came up: after a drag it confirms the first stage (press, drag, release); after a click it does nothing. */
    release(ptr) {
        if (this.phase !== "placing")
            return { kind: "none" };
        const dragged = this.down !== null && this.moved;
        this.down = null;
        this.lastY = ptr.y;
        if (dragged && this.stage === 0 && (this.kind === "rect" || this.kind === "radius")) {
            this.follow(ptr);
            return this.confirmStage();
        }
        return { kind: "none" };
    }
    /** Enter: confirm the stage (close a polygon, end a row). */
    enter() {
        if (this.phase !== "placing")
            return { kind: "none" };
        if (this.kind === "polygon")
            return this.closePolygon();
        if (this.kind === "rows")
            return this.endRow();
        return this.confirmStage();
    }
    /** Backspace: take back the last point, or the last stage. */
    back() {
        if (this.phase !== "placing")
            return { kind: "none" };
        if (this.kind === "polygon" && this.pts.length > 1) {
            this.pts.pop();
            return { kind: "changed" };
        }
        if (this.kind === "rows") {
            const row = this.rows[this.rows.length - 1];
            if (row.length > 1 || (row.length === 1 && this.rows.length === 1 && false)) {
                row.pop();
                return { kind: "changed" };
            }
            if (row.length === 0 && this.rows.length > 1) {
                this.rows.pop();
                return { kind: "changed" };
            }
        }
        if (this.stage > 0) {
            this.stage--;
            this.locked = this.withoutFrom(this.stage);
            this.live = {};
            this.screenMode = false;
            this.problem = "";
            return { kind: "changed" };
        }
        return { kind: "none" };
    }
    cancel() { if (this.phase === "done" || this.phase === "cancelled")
        return { kind: "none" }; this.phase = "cancelled"; this.live = {}; return { kind: "cancelled" }; }
    /** A number typed for the stage being set (the optional precision aid). Rectangles take "width, depth"; the other stages one value. */
    typed(text) {
        if (this.phase !== "placing" || !this.frame || !this.a)
            return { kind: "refused", message: "Place the first point before typing a size." };
        const nums = text.split(/[,;\s]+/).filter(Boolean).map(Number);
        if (!nums.length || nums.some((n) => !Number.isFinite(n)))
            return { kind: "refused", message: "Type a number (a rectangle takes two, such as 400, 200)." };
        const k = this.kind;
        if (k === "rect") {
            const w = nums[0], d = nums[1] ?? nums[0];
            if (!(w > 0 && d > 0))
                return { kind: "refused", message: "Sizes must be more than zero." };
            this.live = { b: [this.a[0] + w, this.a[1] + d] };
        }
        else if (k === "radius")
            this.live = { r: nums[0] };
        else if (k === "height")
            this.live = { h: nums[0] };
        else if (k === "radius2")
            this.live = { r2: nums[0] };
        else
            return { kind: "refused", message: "Click the points; a size cannot be typed for this step." };
        return this.confirmStage();
    }
    // ------------------------------------------------------------------------------------------------------------------ stages
    withoutFrom(stage) {
        const keep = {}, kinds = this.shape.stages.slice(0, stage);
        if (kinds.includes("rect") && this.locked.b)
            keep.b = this.locked.b;
        if (kinds.includes("radius") && this.locked.r !== undefined)
            keep.r = this.locked.r;
        if (kinds.includes("height") && this.locked.h !== undefined)
            keep.h = this.locked.h;
        if (kinds.includes("radius2") && this.locked.r2 !== undefined)
            keep.r2 = this.locked.r2;
        if (kinds.includes("polygon") && this.locked.closed)
            keep.closed = true;
        return keep;
    }
    base() {
        const a = this.a;
        const b = this.locked.b ?? this.live.b;
        return this.shape.stages.includes("rect") && b ? [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2] : this.shape.stages.includes("polygon") ? this.centroid() : a;
    }
    centroid() { const p = this.pts.length ? this.pts : [this.a]; return [p.reduce((x, q) => x + q[0], 0) / p.length, p.reduce((x, q) => x + q[1], 0) / p.length]; }
    /** Follow the pointer for the stage being set, keeping the last good value where the pointer gives none (a ray along the plane, a miss). */
    follow(ptr) {
        const f = this.frame, snap = this.snap();
        const hit = ptr.ray ? hitPlane(ptr.ray, f, this.ctx.farLimit()) : null;
        if (hit) {
            this.raw = [hit.s, hit.t];
            const sn = snapOnPlane(f, hit.s, hit.t, snap);
            this.cur = [sn.s, sn.t];
        }
        const k = this.kind, a = this.a;
        if (k === "rect") {
            if (!this.cur)
                return;
            let b = [this.cur[0], this.cur[1]];
            if (this.square) {
                const ds = b[0] - a[0], dt = b[1] - a[1], m = Math.max(Math.abs(ds), Math.abs(dt));
                b = [a[0] + (ds < 0 ? -m : m), a[1] + (dt < 0 ? -m : m)];
            }
            this.live = { b };
        }
        else if (k === "radius") {
            if (!this.raw)
                return;
            this.live = { r: snapValue(Math.hypot(this.raw[0] - a[0], this.raw[1] - a[1]), snap) };
        }
        else if (k === "radius2") {
            if (!this.raw)
                return;
            const rho = Math.hypot(this.raw[0] - a[0], this.raw[1] - a[1]);
            const R = this.locked.r ?? 0;
            this.live = { r2: snapValue(this.shape.id.endsWith("torus") ? Math.abs(rho - R) : rho, snap) };
        }
        else if (k === "height") {
            const bp = this.base(), origin = fromPlane(f, bp[0], bp[1]);
            const sign = this.heightFromRay(ptr, origin);
            if (sign !== null)
                this.live = { h: snapValue(sign, snap) };
        }
        else if (k === "polygon" || k === "rows") {
            /* the rubber band follows this.cur; nothing to store */
        }
    }
    heightFromRay(ptr, origin) {
        const f = this.frame;
        if (!this.screenMode && ptr.ray) {
            const k = heightOnAxis(ptr.ray, origin, f.n);
            if (k !== null && Math.abs(k) < MAX_SIZE)
                return k;
            this.screenMode = true;
            if (this.live.h !== undefined)
                this.startY = ptr.y + this.live.h / this.ctx.unitsPerPixel(); // looking along the axis: the pointer's vertical travel sets the height from here on
        }
        return heightFromScreen(this.startY - ptr.y, this.ctx.unitsPerPixel());
    }
    confirmPress(ptr) {
        const k = this.kind;
        if (k === "polygon")
            return this.addPoint(ptr, this.pts, true);
        if (k === "rows")
            return this.addPoint(ptr, this.rows[this.rows.length - 1], false);
        return this.confirmStage();
    }
    addPoint(ptr, into, closable) {
        const p = this.cur;
        if (!p)
            return { kind: "refused", message: "The pointer does not reach the construction plane from here." };
        if (closable && this.pts.length >= 3) {
            const tol = 8 * this.ctx.unitsPerPixel(), first = this.pts[0];
            if (Math.hypot(p[0] - first[0], p[1] - first[1]) <= Math.max(tol, 1e-9))
                return this.closePolygon();
        }
        const last = into[into.length - 1];
        if (last && Math.hypot(p[0] - last[0], p[1] - last[1]) < 1e-9)
            return { kind: "refused", message: "That point is where the last one is. Move the pointer first." };
        if (this.shape.id === "brep:revolve" && p[0] < -1e-9)
            return { kind: "refused", message: "A profile stays to the right of the vertical axis: distances from the axis cannot be negative." };
        into.push([p[0], p[1]]);
        void ptr;
        this.problem = "";
        return { kind: "changed" };
    }
    closePolygon() {
        const why = polygonProblem(this.pts);
        if (why) {
            this.problem = why;
            return { kind: "refused", message: why };
        }
        if (this.shape.id === "brep:revolve" && this.pts.some((p) => p[0] < -1e-9))
            return { kind: "refused", message: "A profile stays to the right of the vertical axis." };
        this.locked.closed = true;
        this.problem = "";
        return this.advance();
    }
    endRow() {
        const row = this.rows[this.rows.length - 1];
        if (row.length === 0) {
            const done = this.rows.slice(0, -1);
            if (done.length < 2)
                return { kind: "refused", message: "A surface needs at least two rows of points." };
            return this.finish();
        }
        if (row.length < 2)
            return { kind: "refused", message: "A row needs at least two points." };
        const first = this.rows[0];
        if (this.rows.length > 1 && row.length !== first.length)
            return { kind: "refused", message: `Every row needs the same number of points (${first.length}); this one has ${row.length}.` };
        this.rows.push([]);
        this.problem = "";
        return { kind: "changed", message: "Row done. Click the points of the next row, or press Enter to make the surface." };
    }
    confirmStage() {
        const k = this.kind;
        const v = { ...this.locked, ...this.live };
        const bad = this.stageProblem(k, v);
        if (bad) {
            this.problem = bad;
            return { kind: "refused", message: bad };
        }
        if (k === "rect" && v.b)
            this.locked.b = v.b;
        if (k === "radius" && v.r !== undefined)
            this.locked.r = v.r;
        if (k === "height" && v.h !== undefined)
            this.locked.h = v.h;
        if (k === "radius2" && v.r2 !== undefined)
            this.locked.r2 = v.r2;
        this.live = {};
        this.problem = "";
        return this.advance();
    }
    advance() {
        if (this.stage + 1 >= this.shape.stages.length)
            return this.finish();
        this.stage++;
        this.screenMode = false;
        this.live = {};
        this.problem = "";
        this.startY = this.lastY;
        return { kind: "changed", message: this.shape.prompts[this.stage] };
    }
    finish() {
        const out = this.outcome();
        if (!out.valid || !out.op) {
            this.problem = out.problem ?? "That shape is not valid.";
            return { kind: "refused", message: this.problem };
        }
        this.phase = "done";
        return { kind: "commit", op: out.op, name: this.shape.label, shape: this.shape.id };
    }
    stageProblem(k, v) {
        const eps = 1e-9, a = this.a;
        if (k === "rect") {
            if (!v.b || !a)
                return "Move the pointer to the opposite corner first.";
            if (Math.abs(v.b[0] - a[0]) < eps || Math.abs(v.b[1] - a[1]) < eps)
                return "The base has no size: move away from the first corner (sizes must be more than zero).";
        }
        if (k === "radius") {
            if (!(v.r !== undefined && v.r > eps))
                return "The radius is zero: move further from the centre (it must be more than zero).";
            if (v.r > MAX_SIZE)
                return "That radius is too large.";
        }
        if (k === "height") {
            if (v.h === undefined || Math.abs(v.h) < eps)
                return "The height is zero: move up or down (it must not be zero).";
            if (Math.abs(v.h) > MAX_SIZE)
                return "That height is too large.";
        }
        if (k === "radius2") {
            const id = this.shape.id, R = this.locked.r ?? 0, r2 = v.r2;
            if (r2 === undefined)
                return "Move the pointer to set the radius first.";
            if (id.endsWith("cone")) {
                if (r2 < 0)
                    return "The top radius cannot be negative.";
            }
            else if (id.endsWith("tube")) {
                if (!(r2 > eps))
                    return "The inner radius must be more than zero.";
                if (!(r2 < R))
                    return `The inner radius must be smaller than the outer radius (${this.fmt(R)}).`;
            }
            else if (id.endsWith("torus")) {
                if (!(r2 > eps))
                    return "The tube radius must be more than zero.";
                if (!(r2 < R))
                    return `The tube radius must be smaller than the ring radius (${this.fmt(R)}); otherwise the surface crosses itself.`;
            }
        }
        if (k === "radius" && this.shape.id.endsWith("capsule"))
            return null;
        return null;
    }
    // ------------------------------------------------------------------------------------------------------------------ results
    /** The numbers so far (locked stages and the one being set) turned into the operation to send, or the reason it cannot be sent yet. */
    outcome() {
        const f = this.frame, a = this.a;
        if (!f || !a)
            return { valid: false, problem: "Place the first point.", dims: {} };
        const v = { ...this.locked, ...this.live };
        return build(this.shape, f, a, v, this.pts, this.rows, (x) => this.fmt(x));
    }
    preview() {
        const f = this.frame;
        const none = { segments: [], points: [], labels: [], marker: this.hoverPoint };
        if (this.phase === "armed")
            return none;
        if (!f || !this.a || this.phase !== "placing")
            return { ...none, marker: null };
        const v = { ...this.locked, ...this.live };
        const out = draw(this.shape, f, this.a, v, this.stage, this.kind, this.pts, this.rows, this.cur, (x) => this.fmt(x));
        return out;
    }
    hud() {
        const sh = this.shape, st = Math.min(this.stage, sh.stages.length - 1);
        const sn = this.snap(), snap = sn.on && validStep(sn.step) ? `Snapping to ${this.fmt(sn.step)}` : "Snap off";
        const o = this.phase === "placing" ? this.outcome() : null;
        const prompt = this.phase === "armed" ? sh.prompts[0] : sh.prompts[st];
        const p = this.problem || (o && !o.valid && this.stage + 1 >= sh.stages.length && this.live && Object.keys(this.live).length ? o.problem : "");
        return { title: `Create ${sh.label}`, prompt, plane: this.frame?.name ?? "", stage: st + 1, stages: sh.stages.length, stageName: sh.stageNames[st] ?? "", snap, ...(p ? { problem: p } : {}), labels: this.phase === "placing" ? this.preview().labels : [] };
    }
}
// ------------------------------------------------------------------------------------------------------------------ the operation
const MESH_KINDS = new Set(["box", "plane", "sphere", "cylinder", "cone", "torus", "tube", "capsule", "polyhedron"]);
function build(sh, f, a, v, pts, rows, fmt) {
    const id = sh.id, bare = id.includes(":") ? id.split(":")[1] : id, group = sh.group;
    const dims = {};
    const fail = (problem) => ({ valid: false, problem, dims });
    const frameAt = (o, sign = 1) => ({ origin: cleanPt(o), u: f.u, n: sign < 0 ? [-f.n[0], -f.n[1], -f.n[2]] : f.n });
    const eps = 1e-9;
    if (group === "polygon" || id === "brep:extrude") {
        if (!v.closed)
            return fail("Close the outline first.");
        if (v.h === undefined || Math.abs(v.h) < eps)
            return fail("Set the depth: move up or down and click.");
        const sign = v.h < 0 ? -1 : 1, depth = Math.abs(v.h);
        const points = pts.map((p) => [clean(p[0]), clean(sign * p[1])]);
        dims["depth"] = depth;
        if (id === "polygon") {
            const plane = { origin: cleanPt(f.origin), u: f.u, v: sign < 0 ? [-f.v[0], -f.v[1], -f.v[2]] : f.v };
            return { valid: true, dims, op: { op: "create_profile_body", args: { profile: { plane, outer: points }, extrude: depth, name: "Polygon", body_name: "Polygon" } } };
        }
        return { valid: true, dims, op: { op: "create_brep", args: { method: "extrude", outline: { points }, height: depth, frame: frameAt(f.origin, sign), name: "B-rep extrude", body_name: "B-rep extrusion" } } };
    }
    if (id === "brep:revolve") {
        if (!v.closed)
            return fail("Close the profile first.");
        return { valid: true, dims, op: { op: "create_brep", args: { method: "revolve", profile: { points: pts.map((p) => [clean(p[0]), clean(p[1])]) }, angle: 360, name: "B-rep revolve", body_name: "B-rep revolution" } } };
    }
    if (id === "nurbs:points") {
        const done = rows.filter((r) => r.length > 0);
        if (done.length < 2)
            return fail("A surface needs at least two rows of points.");
        const grid = done.map((r) => r.map((p) => cleanPt(fromPlane(f, p[0], p[1]))));
        return { valid: true, dims, op: { op: "create_nurbs", args: { method: "interpolate", grid, degree_u: Math.min(3, grid.length - 1), degree_v: Math.min(3, grid[0].length - 1), name: "NURBS surface" } } };
    }
    const centre = v.b && sh.stages[0] === "rect" ? [(a[0] + v.b[0]) / 2, (a[1] + v.b[1]) / 2] : a;
    const origin = fromPlane(f, centre[0], centre[1]);
    const h = v.h ?? 0, sign = h < 0 ? -1 : 1, height = Math.abs(h);
    const r = v.r ?? 0, r2 = v.r2 ?? 0;
    if (sh.stages[0] === "rect") {
        if (!v.b)
            return fail("Move the pointer to the opposite corner.");
        dims["width"] = Math.abs(v.b[0] - a[0]);
        dims["depth"] = Math.abs(v.b[1] - a[1]);
        if (!(dims["width"] > eps && dims["depth"] > eps))
            return fail("The base has no size: sizes must be more than zero.");
    }
    else {
        if (!(r > eps))
            return fail("The radius must be more than zero.");
        dims["radius"] = r;
    }
    if (sh.stages.includes("height")) {
        if (height < eps)
            return fail("The height must not be zero.");
        dims["height"] = height;
    }
    if (sh.stages.includes("radius2"))
        dims["radius2"] = r2;
    if (group === "mesh" && MESH_KINDS.has(bare)) {
        const args = {};
        switch (bare) {
            case "box":
                Object.assign(args, { width: dims["width"], depth: dims["depth"], height });
                break;
            case "plane":
                Object.assign(args, { width: dims["width"], depth: dims["depth"] });
                break;
            case "sphere":
                args["radius"] = r;
                break;
            case "polyhedron":
                Object.assign(args, { radius: r, kind: "icosahedron" });
                break;
            case "cylinder":
                Object.assign(args, { radius: r, height });
                break;
            case "cone":
                Object.assign(args, { radius: r, radius_top: r2, height });
                break;
            case "torus":
                if (!(r2 > eps && r2 < r))
                    return fail(r2 >= r ? `The tube radius must be smaller than the ring radius (${fmt(r)}).` : "The tube radius must be more than zero.");
                Object.assign(args, { major_radius: r, minor_radius: r2 });
                break;
            case "tube":
                if (!(r2 > eps && r2 < r))
                    return fail(r2 >= r ? `The inner radius must be smaller than the outer radius (${fmt(r)}).` : "The inner radius must be more than zero.");
                Object.assign(args, { radius: r, inner_radius: r2, height });
                break;
            case "capsule":
                if (!(height > 2 * r + eps))
                    return fail(`The height must be more than the diameter (${fmt(2 * r)}) so the capsule has a straight part.`);
                Object.assign(args, { radius: r, height: clean(height - 2 * r) });
                break;
        }
        const standing = bare !== "sphere" && bare !== "torus" && bare !== "polyhedron" && bare !== "plane";
        const o = standing ? origin : origin;
        return { valid: true, dims, op: { op: "create_primitive", args: { kind: bare, args: roundArgs(args), frame: frameAt(o, standing ? sign : 1), name: sh.label, body_name: sh.label } } };
    }
    // exact solids and NURBS shapes are centred on their origin, so the origin sits half the height along the way the shape grows
    const grows = bare === "box" || bare === "cylinder" || bare === "cone";
    const centred = grows ? add(origin, scaleV(f.n, (sign * height) / 2)) : origin;
    let size = {};
    switch (bare) {
        case "box":
            size = { width: dims["width"], depth: dims["depth"], height };
            break;
        case "cylinder":
            size = { radius: r, height };
            break;
        case "cone":
            size = { radius: r, radius_top: r2, height };
            break;
        case "sphere":
            size = { radius: r };
            break;
        case "torus":
            if (!(r2 > eps && r2 < r))
                return fail(r2 >= r ? `The tube radius must be smaller than the ring radius (${fmt(r)}).` : "The tube radius must be more than zero.");
            size = { major: r, minor: r2 };
            break;
        default: return fail(`${sh.label} cannot be created from the cursor.`);
    }
    const op = group === "brep" ? "create_brep" : "create_nurbs";
    return { valid: true, dims, op: { op, args: { method: "primitive", shape: bare, size: roundArgs(size), frame: frameAt(centred, grows ? sign : 1), name: sh.label, body_name: sh.label } } };
}
const roundArgs = (o) => { const out = {}; for (const [k, x] of Object.entries(o))
    out[k] = typeof x === "number" ? clean(x) : x; return out; };
// ------------------------------------------------------------------------------------------------------------------ the preview
function draw(sh, f, a, v, stage, kind, pts, rows, cur, fmt) {
    const segments = [], points = [], labels = [];
    const P = (s, t, h = 0) => fromPlane(f, s, t, h);
    const A = P(a[0], a[1]);
    points.push(A);
    const bare = sh.id.includes(":") ? sh.id.split(":")[1] : sh.id;
    const label = (text, at) => { labels.push({ text, at }); };
    const h = v.h ?? 0;
    if (kind === "polygon" || sh.stages[0] === "polygon") {
        const closed = !!v.closed, list = pts.length ? pts : [a];
        const ring3 = list.map((p) => P(p[0], p[1]));
        for (let i = 0; i + 1 < ring3.length; i++)
            segments.push([ring3[i], ring3[i + 1]]);
        if (!closed && cur && ring3.length)
            segments.push([ring3[ring3.length - 1], P(cur[0], cur[1])]);
        if (closed && ring3.length > 2)
            segments.push([ring3[ring3.length - 1], ring3[0]]);
        points.push(...ring3);
        if (closed && sh.stages.includes("height") && Math.abs(h) > 0) {
            const up = ring3.map((p) => add(p, scaleV(f.n, h)));
            for (let i = 0; i < up.length; i++) {
                segments.push([up[i], up[(i + 1) % up.length]]);
                segments.push([ring3[i], up[i]]);
            }
            label(`Depth ${fmt(Math.abs(h))}`, add(ring3[0], scaleV(f.n, h / 2)));
        }
        return { segments, points, labels, marker: null };
    }
    if (kind === "rows" || sh.stages[0] === "rows") {
        for (const row of rows) {
            const r3 = row.map((p) => P(p[0], p[1]));
            for (let i = 0; i + 1 < r3.length; i++)
                segments.push([r3[i], r3[i + 1]]);
            points.push(...r3);
        }
        const last = rows[rows.length - 1];
        if (last && last.length && cur)
            segments.push([P(last[last.length - 1][0], last[last.length - 1][1]), P(cur[0], cur[1])]);
        for (let i = 0; i + 1 < rows.length; i++) {
            const r0 = rows[i], r1 = rows[i + 1];
            for (let j = 0; j < Math.min(r0.length, r1.length); j++)
                segments.push([P(r0[j][0], r0[j][1]), P(r1[j][0], r1[j][1])]);
        }
        return { segments, points, labels, marker: null };
    }
    if (sh.stages[0] === "rect") {
        const b = v.b ?? (cur ? [cur[0], cur[1]] : a);
        const c = [P(a[0], a[1]), P(b[0], a[1]), P(b[0], b[1]), P(a[0], b[1])];
        segments.push(...loop(c));
        points.push(...c);
        const w = Math.abs(b[0] - a[0]), d = Math.abs(b[1] - a[1]);
        if (w > 0)
            label(`W ${fmt(w)}`, P((a[0] + b[0]) / 2, a[1]));
        if (d > 0)
            label(`D ${fmt(d)}`, P(b[0], (a[1] + b[1]) / 2));
        if (sh.stages.includes("height") && stage >= 1 && Math.abs(h) > 0) {
            const top = c.map((p) => add(p, scaleV(f.n, h)));
            segments.push(...loop(top));
            for (let i = 0; i < 4; i++)
                segments.push([c[i], top[i]]);
            points.push(...top);
            label(`H ${fmt(Math.abs(h))}`, add(c[2], scaleV(f.n, h / 2)));
        }
        return { segments, points, labels, marker: null };
    }
    // radius-based shapes: the circle about the anchor, then what the later stages add
    const r = v.r ?? (stage === 0 && cur ? 0 : 0);
    if (r > 0) {
        const dir = Math.hypot(0, 0);
        void dir;
        segments.push(...circle(f, A, r));
        points.push(P(a[0] + r, a[1]), P(a[0] - r, a[1]), P(a[0], a[1] + r), P(a[0], a[1] - r));
        label(`R ${fmt(r)}`, P(a[0] + r / 2, a[1]));
        segments.push([A, P(a[0] + r, a[1])]);
        const z = (x) => add(A, scaleV(f.n, x));
        switch (bare) {
            case "sphere":
            case "polyhedron":
                segments.push(...ring(A, f.u, f.n, r), ...ring(A, f.v, f.n, r));
                points.push(add(A, scaleV(f.n, r)), add(A, scaleV(f.n, -r)));
                break;
            case "cylinder":
                if (Math.abs(h) > 0) {
                    segments.push(...circle(f, A, r, h));
                    for (const [du, dv] of [[1, 0], [-1, 0], [0, 1], [0, -1]])
                        segments.push([add(A, add(scaleV(f.u, du * r), scaleV(f.v, dv * r))), add(add(A, scaleV(f.n, h)), add(scaleV(f.u, du * r), scaleV(f.v, dv * r)))]);
                    points.push(z(h));
                    label(`H ${fmt(Math.abs(h))}`, z(h / 2));
                }
                break;
            case "capsule":
                if (Math.abs(h) > 0) {
                    const H = h, s = Math.sign(H) || 1, lo = s * r, hi = H - s * r;
                    segments.push(...circle(f, A, r, lo), ...circle(f, A, r, hi));
                    for (const [du, dv] of [[1, 0], [-1, 0], [0, 1], [0, -1]])
                        segments.push([add(add(A, scaleV(f.n, lo)), add(scaleV(f.u, du * r), scaleV(f.v, dv * r))), add(add(A, scaleV(f.n, hi)), add(scaleV(f.u, du * r), scaleV(f.v, dv * r)))]);
                    points.push(A, z(H));
                    label(`H ${fmt(Math.abs(H))}`, z(H / 2));
                }
                break;
            case "cone":
                if (Math.abs(h) > 0) {
                    const rt = v.r2 ?? 0;
                    if (rt > 0)
                        segments.push(...circle(f, A, rt, h));
                    for (const [du, dv] of [[1, 0], [-1, 0], [0, 1], [0, -1]])
                        segments.push([add(A, add(scaleV(f.u, du * r), scaleV(f.v, dv * r))), add(add(A, scaleV(f.n, h)), add(scaleV(f.u, du * rt), scaleV(f.v, dv * rt)))]);
                    points.push(z(h));
                    label(`H ${fmt(Math.abs(h))}`, z(h / 2));
                    if (rt > 0)
                        label(`R top ${fmt(rt)}`, add(z(h), scaleV(f.u, rt / 2)));
                }
                break;
            case "tube":
                {
                    const ri = v.r2 ?? 0;
                    if (ri > 0) {
                        segments.push(...circle(f, A, ri));
                        label(`R in ${fmt(ri)}`, P(a[0] - ri / 2, a[1]));
                    }
                    if (Math.abs(h) > 0) {
                        segments.push(...circle(f, A, r, h));
                        if (ri > 0)
                            segments.push(...circle(f, A, ri, h));
                        points.push(z(h));
                        label(`H ${fmt(Math.abs(h))}`, add(z(h / 2), scaleV(f.u, r)));
                    }
                }
                break;
            case "torus":
                {
                    const rm = v.r2 ?? 0;
                    if (rm > 0) {
                        for (const [du, dv] of [[1, 0], [-1, 0], [0, 1], [0, -1]])
                            segments.push(...ring(add(A, add(scaleV(f.u, du * r), scaleV(f.v, dv * r))), du !== 0 ? f.u : f.v, f.n, rm, 24));
                        segments.push(...circle(f, A, r + rm), ...circle(f, A, Math.max(r - rm, 0)));
                        points.push(add(A, scaleV(f.n, rm)), add(A, scaleV(f.n, -rm)), P(a[0] + r + rm, a[1]), P(a[0] - r - rm, a[1]));
                        label(`r ${fmt(rm)}`, P(a[0] + r + rm / 2, a[1]));
                    }
                }
                break;
            default: break;
        }
    }
    return { segments, points, labels, marker: null };
}
/** For tests and the UI: the model units of a drag, given plane coordinates (exported so a caller can show the same figures the preview does). */
export const _internals = { build, draw, dot };
