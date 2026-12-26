import { transform } from "./math3d.js";
export const isCrossing = (from, to) => to[0] < from[0];
/** The closed ring through ``points`` as segments; ``open`` leaves the last side out. */
export function ringSegments(points, open = false) {
    const out = [];
    for (let i = 0; i + 1 < points.length; i++)
        out.push([points[i], points[i + 1]]);
    if (!open && points.length > 2)
        out.push([points[points.length - 1], points[0]]);
    return out;
}
/** Whether any part of the segment lies in the rectangle (Liang and Barsky's clipping). */
export function segmentInBox([a, b], lo, hi) {
    let t0 = 0, t1 = 1;
    for (const k of [0, 1]) {
        const d = b[k] - a[k];
        if (d === 0) {
            if (a[k] < lo[k] || a[k] > hi[k])
                return false;
            continue;
        }
        const p = (lo[k] - a[k]) / d, q = (hi[k] - a[k]) / d;
        t0 = Math.max(t0, Math.min(p, q));
        t1 = Math.min(t1, Math.max(p, q));
        if (t0 > t1)
            return false;
    }
    return true;
}
/** The ids the box from ``from`` to ``to`` selects, each once, in the order they were given. */
export function boxSelect(shapes, from, to) {
    const lo = [Math.min(from[0], to[0]), Math.min(from[1], to[1])], hi = [Math.max(from[0], to[0]), Math.max(from[1], to[1])];
    const inside = (p) => p[0] >= lo[0] && p[0] <= hi[0] && p[1] >= lo[1] && p[1] <= hi[1];
    const crossing = isCrossing(from, to), found = new Map();
    for (const s of shapes) {
        if (!s.segments.length)
            continue;
        const hit = crossing ? s.segments.some((g) => segmentInBox(g, lo, hi)) : s.segments.every(([a, b]) => inside(a) && inside(b));
        const old = found.get(s.id);
        found.set(s.id, old === undefined ? hit : crossing ? old || hit : old && hit);
    }
    return [...found].filter(([, hit]) => hit).map(([id]) => id);
}
/** Lines in the model as the camera shows them, in pixels. What is behind the camera is cut off; ``whole`` is false when something was, because such an element cannot be wholly inside a box. */
export function onScreen(lines, viewProjection, width, height) {
    const NEAR = 1e-6, segments = [];
    let whole = true;
    const pixel = (x, y, w) => [((x / w + 1) / 2) * width, ((1 - y / w) / 2) * height];
    for (const [p, q] of lines) {
        let [ax, ay, , aw] = transform(viewProjection, p), [bx, by, , bw] = transform(viewProjection, q);
        if (aw <= NEAR || bw <= NEAR)
            whole = false;
        if (aw <= NEAR && bw <= NEAR)
            continue;
        if (aw <= NEAR) {
            const t = (NEAR - aw) / (bw - aw);
            ax += (bx - ax) * t;
            ay += (by - ay) * t;
            aw = NEAR;
        }
        else if (bw <= NEAR) {
            const t = (NEAR - bw) / (aw - bw);
            bx += (ax - bx) * t;
            by += (ay - by) * t;
            bw = NEAR;
        }
        segments.push([pixel(ax, ay, aw), pixel(bx, by, bw)]);
    }
    return { segments, whole };
}
/** The new selection: a plain box replaces the old one, Shift adds to it. */
export const combine = (current, found, add) => (add ? [...new Set([...current, ...found])] : [...found]);
/** What the status bar says after a box. */
export function boxStatus(count, crossing) {
    if (!count)
        return crossing ? "The box touches nothing." : "Nothing lies wholly inside the box. Drag to the left instead to take everything the box touches.";
    return `${count} ${count === 1 ? "element" : "elements"} selected. Shift+drag adds more, Esc clears.`;
}
