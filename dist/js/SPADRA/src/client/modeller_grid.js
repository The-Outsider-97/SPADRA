import { gridOrigin, toPlane } from "./modeller_plane.js";
import { formatGridSize as format, UNIT_MM } from "./geom2d.js";
/** The 3D ground's snap increment when the spacing is automatic. */
export const GROUND_SNAP_MM = 100;
/** Lines closer than this many pixels are not drawn at that spacing. */
export const MIN_LINE_PIXELS = 8;
export const MAX_LINES = 160;
/** Every this many lines one is drawn heavier. */
export const MAJOR_EVERY = 10;
/** The spacing in the model's unit. */
export function gridSpacing(setting, unit) {
    const mmPerUnit = UNIT_MM[unit] ?? 1;
    const mm = setting.fixedMm ?? GROUND_SNAP_MM;
    return { step: mm / mmPerUnit, auto: setting.fixedMm === null, mmPerUnit };
}
/** Model units that one pixel spans at the camera target (exact when orthographic, the focal-plane value in perspective). */
export const unitsPerPixelAtTarget = (cam, heightPx) => (2 * cam.distance * Math.tan(Math.PI / 8)) / Math.max(1, heightPx);
const NICE = [1, 2, 5];
/** The grid as it is drawn: ``step`` itself while its lines are ``minPx`` apart, otherwise ``step`` times the smallest of 1, 2, 5, 10, 20, 50 ... that spreads them
 *  enough. It is always a whole multiple of ``step``, so a drawn line is always a place the grid has. */
export function displaySpacing(step, unitsPerPixel, minPx = MIN_LINE_PIXELS) {
    if (!(step > 0) || !(unitsPerPixel > 0) || !Number.isFinite(step) || !Number.isFinite(unitsPerPixel))
        return { display: step > 0 && Number.isFinite(step) ? step : 1, collapsed: false };
    if (step / unitsPerPixel >= minPx)
        return { display: step, collapsed: false };
    const need = (minPx * unitsPerPixel) / step;
    for (let e = 0; e < 60; e++)
        for (const n of NICE) {
            const m = n * Math.pow(10, e);
            if (m >= need)
                return { display: step * m, collapsed: true };
        }
    return { display: step, collapsed: false };
}
/** The increment the pointer snaps to: the grid's spacing, or the display spacing when the lines are drawn coarser (so what is aimed at is what is drawn). */
export function snapIncrement(step, unitsPerPixel) { return displaySpacing(step, unitsPerPixel).display; }
/** The lines to draw on a construction plane around the camera target: parallel to each in-plane axis, every ``display`` units counted from the grid's origin
 *  (the world origin carried to the plane for a plane square to the axes, the plane's own origin otherwise). At most ``MAX_LINES`` per direction. */
export function gridLines(frame, cam, widthPx, heightPx, display, reach = 1.6) {
    if (!(display > 0))
        return [];
    const upp = unitsPerPixelAtTarget(cam, heightPx), half = Math.hypot(widthPx, heightPx) / 2 * upp * reach;
    const g = { ...frame, origin: gridOrigin(frame) };
    const c = toPlane(g, cam.target);
    let step = display;
    while ((2 * half) / step > MAX_LINES)
        step *= 2;
    const i0 = Math.floor((c.s - half) / step), i1 = Math.ceil((c.s + half) / step), j0 = Math.floor((c.t - half) / step), j1 = Math.ceil((c.t + half) / step);
    const P = (s, t) => [g.origin[0] + g.u[0] * s + g.v[0] * t, g.origin[1] + g.u[1] * s + g.v[1] * t, g.origin[2] + g.u[2] * s + g.v[2] * t];
    const out = [];
    for (let i = i0; i <= i1; i++)
        out.push({ a: P(i * step, j0 * step), b: P(i * step, j1 * step), major: i % MAJOR_EVERY === 0, along: "v" });
    for (let j = j0; j <= j1; j++)
        out.push({ a: P(i0 * step, j * step), b: P(i1 * step, j * step), major: j % MAJOR_EVERY === 0, along: "u" });
    return out;
}
export { formatGridSize } from "./geom2d.js";
/** The text of the readout, as SPADRA writes it ("Grid = 100.0 mm"). */
export const gridReadout = (step, unit) => `Grid = ${format(step, unit)}`;
/** The tooltip of each selection level button in the bottom bar. */
export const SELECT_TITLE = {
    object: "Select whole objects", vertex: "Select vertices (the corners of an editable mesh)", edge: "Select edges", face: "Select faces",
};
