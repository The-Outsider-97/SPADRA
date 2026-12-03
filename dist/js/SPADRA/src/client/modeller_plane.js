/** Where a pixel lands on a construction plane, and how that point is snapped. Pure arithmetic (no DOM) so tests_ts/modeller_plane.test.ts drives it directly.
 *
 *  A construction plane is a frame: an origin, two axes in the plane (``u``, ``v``) and the normal ``n`` toward the viewer (v = n x u). In an axis view (Top, Front, ...)
 *  it is the plane the view looks straight at, so a shape drawn there is drawn exactly where the pointer is. In a free view it is the model's work plane (the ground,
 *  z = 0, unless the model sets another). The same frame is what the server is given to orient the new shape (``frame`` in create_primitive).
 *
 *  Snapping follows SPADRA's rule for the 3D ground: a point snaps to the grid *absolutely* (a multiple of the increment from the world origin along each world axis the
 *  plane runs along), and a plane that is not square to the axes snaps from its own origin. A length typed or dragged as a number (a radius, a height) snaps to a multiple of
 *  the increment. With snapping off nothing is rounded beyond float noise. */
import { add, cameraMatrices, cross, dot, length, normalise, rayThrough, scaleV, sub } from "./math3d.js";
import { planeOfView } from "./view_presets.js";
/** A ray more nearly parallel to the plane than this (the sine of the angle between them) is not used: its hit would run off to a far-away point. */
export const MIN_INCIDENCE = 0.02;
/** Hits farther than this many scene extents from the camera target are refused too. */
export const FAR_LIMIT = 60;
const EPS = 1e-9;
/** Float noise removed: a value written with at most nine decimals, and never negative zero. */
export const clean = (x) => { const r = +x.toFixed(9); return r === 0 ? 0 : r; };
export const cleanPt = (p) => [clean(p[0]), clean(p[1]), clean(p[2])];
export function pointerRay(cam, width, height, extent, x, y) {
    const { viewProjection } = cameraMatrices(cam, width, height, extent);
    return rayThrough(viewProjection, (x / width) * 2 - 1, 1 - (y / height) * 2);
}
/** A frame through ``origin`` with normal ``normal``. A plane square to the z axis has x and y for its axes; any other takes its first axis from n x z, like the server. */
export function frameFromNormal(origin, normal, name = "Work plane") {
    const n = normalise(normal);
    const u = Math.abs(n[2]) < 0.99 ? normalise(cross(n, [0, 0, 1])) : [1, 0, 0];
    return { origin, u, v: cross(n, u), n, name };
}
/** The plane a shape is drawn on: in an axis view the plane that view looks straight at (placed at the work plane's height along the view axis), otherwise the work plane. */
export function constructionFrame(cam, work) {
    const w = work ?? { origin: [0, 0, 0], normal: [0, 0, 1] };
    const axis = planeOfView(cam);
    if (axis) {
        const depth = dot(w.origin, axis.n);
        return { origin: cleanPt(scaleV(axis.n, depth)), u: axis.u, v: axis.v, n: axis.n, name: `${axis.name} plane` };
    }
    return frameFromNormal(w.origin, w.normal, Math.abs(normalise(w.normal)[2]) > 0.999 && length(w.origin) < EPS ? "Ground plane" : "Work plane");
}
/** The plane's own coordinates of a world point: how far along u and v from the origin, and how far off the plane along n. */
export function toPlane(f, p) {
    const d = sub(p, f.origin);
    return { s: dot(d, f.u), t: dot(d, f.v), h: dot(d, f.n) };
}
export const fromPlane = (f, s, t, h = 0) => add(f.origin, add(add(scaleV(f.u, s), scaleV(f.v, t)), scaleV(f.n, h)));
/** Where a ray meets the plane, as plane coordinates, or null: the ray runs (nearly) along the plane, the plane is behind the eye, or the hit is absurdly far. */
export function hitPlane(ray, f, farLimit = Infinity) {
    const denom = dot(ray.dir, f.n);
    if (Math.abs(denom) < MIN_INCIDENCE)
        return null;
    const distance = dot(sub(f.origin, ray.origin), f.n) / denom;
    if (!Number.isFinite(distance) || distance < 0 || distance > farLimit)
        return null;
    const point = add(ray.origin, scaleV(ray.dir, distance));
    const c = toPlane(f, point);
    return { point, s: c.s, t: c.t, distance };
}
/** Where along the line ``base + k n`` the ray comes closest, as k, or null when the ray runs along the line (looking straight down a Top view at a height, say):
 *  the position is then ambiguous and the caller uses the screen-space fallback ``heightFromScreen``. */
export function heightOnAxis(ray, base, n) {
    const b = dot(n, ray.dir), denom = 1 - b * b;
    if (denom < 1e-3)
        return null; // within about 1.8 degrees of looking along the axis
    const w = sub(base, ray.origin);
    const k = (b * dot(ray.dir, w) - dot(n, w)) / denom;
    return Number.isFinite(k) ? k : null;
}
/** The height change of a pointer that moved ``dyPixels`` up the screen (negative: down), given the model units one pixel spans at the base. */
export const heightFromScreen = (dyPixels, unitsPerPixel) => dyPixels * unitsPerPixel;
/** Model units one pixel spans at the camera target (exact in orthographic, the focal-plane value in perspective). */
export const unitsPerPixel = (cam, heightPx) => (2 * cam.distance * Math.tan(Math.PI / 8)) / Math.max(1, heightPx);
// ----------------------------------------------------------------------------------------------------------------- snapping
export const validStep = (step) => Number.isFinite(step) && step > 0 && step <= 1e9;
/** A number snapped to a multiple of the increment (round half away from zero, so +x and -x snap alike); unchanged when snapping is off. */
export function snapValue(x, p) {
    if (!p.on || !validStep(p.step))
        return clean(x);
    const k = Math.sign(x) * Math.round(Math.abs(x) / p.step);
    return clean(k * p.step);
}
const alongAxis = (v) => (Math.abs(v[0]) > 0.999999 ? 1 : 0) + (Math.abs(v[1]) > 0.999999 ? 1 : 0) + (Math.abs(v[2]) > 0.999999 ? 1 : 0) === 1;
/** Whether the plane runs along world axes (so the world grid is its grid). */
export const squareToAxes = (f) => alongAxis(f.u) && alongAxis(f.v);
/** The point grid lines count from: the world origin carried to the plane's height for a plane square to the axes, the plane's own origin otherwise. */
export const gridOrigin = (f) => (squareToAxes(f) ? scaleV(f.n, dot(f.origin, f.n)) : f.origin);
/** A point on the plane snapped to the grid: both in-plane coordinates become multiples of the increment from the grid's origin. */
export function snapOnPlane(f, s, t, p) {
    const g = gridOrigin(f);
    const off = toPlane({ ...f, origin: g }, f.origin); // where the plane's origin sits in the grid's coordinates
    const sg = snapValue(s + off.s, p) - off.s, tg = snapValue(t + off.t, p) - off.t;
    const ss = p.on && validStep(p.step) ? clean(sg) : clean(s), tt = p.on && validStep(p.step) ? clean(tg) : clean(t);
    return { point: cleanPt(fromPlane(f, ss, tt)), s: ss, t: tt };
}
/** The plane coordinates and snapped point for a ray, or null (see ``hitPlane``). */
export function pointerOnPlane(ray, f, p, farLimit = Infinity) {
    const hit = hitPlane(ray, f, farLimit);
    return hit ? snapOnPlane(f, hit.s, hit.t, p) : null;
}
