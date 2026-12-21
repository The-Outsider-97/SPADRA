export const NAME_ID = "@name"; // the sheet-name element takes part in selection like a viewport, under this id
export const DEFAULT_SNAP = { enabled: true, edges: true, centres: true, guides: true, grid: 0, tolerance: 3 };
// ------------------------------------------------------------------------------------------------------------------------------ rectangles
export function width(r) { return r[2] - r[0]; }
export function height(r) { return r[3] - r[1]; }
export function union(rects) {
    if (!rects.length)
        return null;
    return [Math.min(...rects.map((r) => r[0])), Math.min(...rects.map((r) => r[1])), Math.max(...rects.map((r) => r[2])), Math.max(...rects.map((r) => r[3]))];
}
export function shift(r, dx, dy) { return [r[0] + dx, r[1] + dy, r[2] + dx, r[3] + dy]; }
export function overlaps(a, b, eps = 1e-3) { return a[0] < b[2] - eps && b[0] < a[2] - eps && a[1] < b[3] - eps && b[1] < a[3] - eps; }
export function contains(outer, inner) { return inner[0] >= outer[0] && inner[1] >= outer[1] && inner[2] <= outer[2] && inner[3] <= outer[3]; }
export function normalised(a, b) { return [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])]; }
/** Where a viewport's own coordinates (relative to its origin, not turned) are on the paper. */
export function toPaper(vp, lx, ly) {
    const a = ((vp.rot ?? 0) * Math.PI) / 180, c = Math.cos(a), s = Math.sin(a);
    return [vp.x + lx * c - ly * s, vp.y + lx * s + ly * c];
}
export function toLocal(vp, x, y) {
    const a = ((vp.rot ?? 0) * Math.PI) / 180, c = Math.cos(a), s = Math.sin(a), dx = x - vp.x, dy = y - vp.y;
    return [dx * c + dy * s, -dx * s + dy * c];
}
/** The four corners of what a viewport occupies, on the paper (turned as the viewport is). */
export function corners(vp) {
    const e = vp.local_extent_mm ?? vp.bounds_mm;
    if (!e)
        return [];
    if (!vp.local_extent_mm)
        return [[e[0], e[1]], [e[2], e[1]], [e[2], e[3]], [e[0], e[3]]];
    return [[e[0], e[1]], [e[2], e[1]], [e[2], e[3]], [e[0], e[3]]].map(([x, y]) => toPaper(vp, x, y));
}
export function boundsOf(vp) {
    if (vp.bounds_mm)
        return vp.bounds_mm;
    const c = corners(vp);
    return c.length ? [Math.min(...c.map((p) => p[0])), Math.min(...c.map((p) => p[1])), Math.max(...c.map((p) => p[0])), Math.max(...c.map((p) => p[1]))] : null;
}
// ------------------------------------------------------------------------------------------------------------------------------- picking
/** The viewport under a point, the one drawn last when several are (a turned viewport is hit where it really is, not in its bounding box). */
export function hitViewport(d, x, y) {
    for (let i = d.viewports.length - 1; i >= 0; i--) {
        const vp = d.viewports[i];
        const e = vp.local_extent_mm;
        if (!e) {
            const b = vp.bounds_mm;
            if (b && x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3])
                return vp;
            continue;
        }
        const [lx, ly] = toLocal(vp, x, y);
        if (lx >= e[0] && lx <= e[2] && ly >= e[1] && ly <= e[3])
            return vp;
    }
    return null;
}
export function hitName(d, x, y, slack = 1) {
    const r = d.name_element?.rect_mm;
    return !!r && x >= r[0] - slack && x <= r[2] + slack && y >= r[1] - slack && y <= r[3] + slack;
}
/** What a rubber band from ``a`` to ``b`` selects: dragging to the right takes what lies wholly inside it, dragging to the left takes what it touches. */
export function marquee(d, a, b) {
    const box = normalised(a, b);
    const crossing = b[0] < a[0];
    const out = d.viewports.filter((vp) => { const r = boundsOf(vp); return !!r && (crossing ? overlaps(box, r, 0) : contains(box, r)); }).map((vp) => vp.id);
    const n = d.name_element?.rect_mm;
    if (n && (crossing ? overlaps(box, n, 0) : contains(box, n)))
        out.push(NAME_ID);
    return out;
}
/** The selection after a click: a plain click selects only what it hit (or nothing), Ctrl/Shift add or remove it. */
export function clicked(selection, id, additive) {
    if (id === null)
        return additive ? [...selection] : [];
    if (!additive)
        return selection.length === 1 && selection[0] === id ? [...selection] : selection.includes(id) && selection.length > 1 ? [...selection] : [id];
    return selection.includes(id) ? selection.filter((s) => s !== id) : [...selection, id];
}
export function selectionRect(d, ids) {
    const rects = [];
    for (const id of ids) {
        if (id === NAME_ID) {
            const r = d.name_element?.rect_mm;
            if (r)
                rects.push(r);
            continue;
        }
        const vp = d.viewports.find((v) => v.id === id);
        const r = vp && boundsOf(vp);
        if (r)
            rects.push(r);
    }
    return union(rects);
}
// ------------------------------------------------------------------------------------------------------------------------------ snapping
/** The lines a dragged rectangle may snap to. ``exclude`` are the things being dragged. */
export function snapLines(d, exclude, settings) {
    const xs = [], ys = [];
    const edge = (r, label, centre = true) => {
        if (settings.edges) {
            xs.push({ at: r[0], label }, { at: r[2], label });
            ys.push({ at: r[1], label }, { at: r[3], label });
        }
        if (settings.centres && centre) {
            xs.push({ at: (r[0] + r[2]) / 2, label });
            ys.push({ at: (r[1] + r[3]) / 2, label });
        }
    };
    if (d.area_mm)
        edge(d.area_mm, "margin", false);
    if (settings.centres) {
        xs.push({ at: d.width / 2, label: "centre of the sheet" });
        ys.push({ at: d.height / 2, label: "centre of the sheet" });
    }
    for (const vp of d.viewports) {
        const r = exclude.has(vp.id) ? null : boundsOf(vp);
        if (r)
            edge(r, "viewport");
    }
    for (const part of d.reserved_mm ?? []) {
        if (part.name === "sheet name" && exclude.has(NAME_ID))
            continue;
        edge(part.rect, part.name);
    }
    if (settings.guides)
        for (const g of d.guides ?? [])
            (g.axis === "x" ? xs : ys).push({ at: g.at, label: "guide" });
    return { xs, ys };
}
/** How far a dragged rectangle moves to land on a line (or the grid), and which lines it landed on. */
export function snapMove(rect, lines, settings, override = false) {
    if (!settings.enabled || override)
        return { dx: 0, dy: 0, guides: [] };
    const pull = (edges, candidates, axis, low) => {
        let best = null;
        for (const e of edges)
            for (const line of candidates) {
                const d = line.at - e;
                if (Math.abs(d) <= settings.tolerance && (!best || Math.abs(d) < Math.abs(best.d) - 1e-9))
                    best = { d, line };
            }
        if (best)
            return { d: best.d, guide: { axis, at: best.line.at, label: best.line.label } };
        return { d: settings.grid > 0 ? Math.round(low / settings.grid) * settings.grid - low : 0, guide: null };
    };
    const w = width(rect), h = height(rect);
    const mid = settings.centres;
    const px = pull(mid ? [rect[0], rect[0] + w / 2, rect[2]] : [rect[0], rect[2]], lines.xs, "x", rect[0]);
    const py = pull(mid ? [rect[1], rect[1] + h / 2, rect[3]] : [rect[1], rect[3]], lines.ys, "y", rect[1]);
    return { dx: px.d, dy: py.d, guides: [px.guide, py.guide].filter((g) => !!g) };
}
/** The clear distance from a rectangle to its nearest neighbour on each side, where the two face each other: what the spacing indicators show while dragging. */
export function gaps(rect, others) {
    const out = [];
    const nearest = (axis, sign) => {
        let best = null;
        const [a0, a1, b0, b1] = axis === "x" ? [0, 2, 1, 3] : [1, 3, 0, 2];
        for (const o of others) {
            const lo = Math.max(rect[b0], o.rect[b0]), hi = Math.min(rect[b1], o.rect[b1]);
            if (hi <= lo)
                continue; // they do not face one another
            const size = sign > 0 ? o.rect[a0] - rect[a1] : rect[a0] - o.rect[a1];
            if (size < 0)
                continue;
            if (!best || size < best.size)
                best = { axis, from: sign > 0 ? rect[a1] : o.rect[a1], to: sign > 0 ? o.rect[a0] : rect[a0], across: (lo + hi) / 2, size, other: o.id };
        }
        return best;
    };
    for (const g of [nearest("x", 1), nearest("x", -1), nearest("y", 1), nearest("y", -1)])
        if (g)
            out.push(g);
    return out;
}
/** The ids of everything in ``rects`` that overlaps something else in it (what an overlap warning marks). */
export function overlapping(rects) {
    const out = new Set();
    for (let i = 0; i < rects.length; i++)
        for (let j = i + 1; j < rects.length; j++) {
            if (overlaps(rects[i].rect, rects[j].rect)) {
                out.add(rects[i].id);
                out.add(rects[j].id);
            }
        }
    return out;
}
// -------------------------------------------------------------------------------------------------------------------------------- keys, turning
/** How far an arrow key nudges, in millimetres: 1, a tenth with Shift, ten with Ctrl or Cmd. */
export function nudgeStep(e) { return e.shiftKey ? 0.1 : e.ctrlKey || e.metaKey ? 10 : 1; }
export function nudgeDelta(key, step) {
    return key === "ArrowLeft" ? [-step, 0] : key === "ArrowRight" ? [step, 0] : key === "ArrowUp" ? [0, step] : key === "ArrowDown" ? [0, -step] : null;
}
export function normaliseAngle(degrees) {
    const a = ((degrees % 360) + 360) % 360;
    return a > 180 ? a - 360 : a;
}
/** The rotation a viewport takes when its turning handle is dragged to ``pointer``: it follows the pointer around the middle of the viewport, and with ``step`` it
 *  lands on multiples of that angle (the handle snaps to every 15° unless Alt is held). */
export function rotationFromPointer(centre, pointer, grabbed, startRot, step = 0) {
    const at = (p) => (Math.atan2(p[1] - centre[1], p[0] - centre[0]) * 180) / Math.PI;
    const raw = startRot + (at(pointer) - at(grabbed));
    return normaliseAngle(step > 0 ? Math.round(raw / step) * step : Math.round(raw * 10) / 10);
}
