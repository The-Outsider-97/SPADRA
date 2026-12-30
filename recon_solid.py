"""Recursive feature recovery from a solid: which extrusions and revolutions, added and cut away, give this shape again.

This is the part of the reconstruction path that starts from a *solid* (an SGEO or Modeller B-rep, a Modeller body, or a closed CAD mesh); ``recon_features`` starts from sampled points and
handles one drilled plate. Both give a candidate to the same rebuild, comparison, accept and export steps (``modeller/recon_apply``). All of it is deterministic geometry; nothing is learned.

The recursion. A node has to make a solid that covers a *required* region R and stays out of a *forbidden* region F; everything else is free. The root's R is the input and its F everything outside
it. For a node, every extrusion and revolution that R itself suggests is tried: directions from the flat faces and long parallel edges, end planes from the flat faces across that direction,
outlines from cross-sections between them, and axes from the round parts of those outlines. The primitive P with the smallest *measured* error (volume of R it misses plus volume of F it enters,
found by exact solid Booleans) is kept. What it misses becomes *added* child nodes and what it wrongly enters becomes *cut* child nodes, one per connected piece, each solved the same way.

    solid(node) = (P + added children) - cut children

Because a cut may run through space that is empty anyway, a hole crossed by a slot is still one hole, and tools can pass beyond a face instead of ending exactly on it.

Limits are part of the result: depth, number of operations and time are bounded, and a piece that no primitive explains is listed in ``unsupported`` with its volume, never dropped. The recovered
tree is one construction that gives this shape. It is not evidence of how the part was designed: wherever another primitive explains a node equally well it is listed under ``alternatives``.

Outlines are read as lines and arcs. On a tessellated input an arc is a run of equal chords with equal turns; its radius and centre are those of the circle through the corners, and the number of
chords is kept, so the rebuilt solid is compared like with like. A regular polygon of nine or more sides cannot be told from a circle on a mesh, and the report says so.
"""
from __future__ import annotations

import math
import time
from typing import Any, Callable

import numpy as np

from .numerics import issue
from .modeller.brep import _sampled
from ..tools.errors import BadRequest, DependencyMissing

SCHEMA = "spadra.recon_solid/1"
MAX_TRIANGLES = 60_000
WORK_SIZE = 1000.0                                    # the diagonal every input is scaled to while it is read
MAX_DEPTH, MAX_OPS = 6, 60
MAX_LEVELS, MAX_DIRECTIONS, MAX_CANDIDATES = 16, 8, 400
ARC_STEP = math.radians(40.5)                        # the largest turn between two chords still read as a round (a 9-sided ring)
SAME_COST = 2e-4                                      # two primitives whose errors differ by less than this share of the required volume explain it equally well
EXACT_COST = 1e-7
MAX_ERROR = (0.75, 0.55)                              # at the root and below it: a primitive whose error is a larger share of the piece than this explains nothing
ROUND = 96                                            # chords per full circle for rounds that come from a true surface and not from a mesh
MAX_OUTLINE = 48                                      # an outline of more lines and arcs than this is a free-form curve in pieces; it is only accepted if it explains the piece completely
LOOK_AHEAD = (4, 2, 1)                                # how many further primitives are followed to the end at the root, one level down, and below
LOOK_SHARE = 0.35                                     # and the share of the time limit after which no further ones are started
SKIN = 1e-4                                           # (at WORK_SIZE) trial solids are held this far off their own surface, so faces that coincide leave no film between them


def _fail(code: str, parameter: str, expected: str, actual: Any, fix: str) -> BadRequest:
    i = issue(code, "reconstruct.features", parameter, expected, actual, fix)
    return BadRequest(i["message"], hint=fix, details={"issues": [i], "operation": "reconstruct.features"})


def _manifold3d():
    try:
        import manifold3d
    except ImportError as exc:
        raise DependencyMissing("Recovering a feature tree needs exact solid Booleans (manifold3d), which is not installed", details={"missing": ["manifold3d"]}) from exc
    return manifold3d


# ----------------------------------------------------------------------------------------------------------------- 2D: lines and arcs from a ring of points
def _turn(a, b, c) -> float:
    x1, y1, x2, y2 = b[0] - a[0], b[1] - a[1], c[0] - b[0], c[1] - b[1]
    return math.atan2(x1 * y2 - y1 * x2, x1 * x2 + y1 * y2)


def ring_area(p) -> float:
    return 0.5 * sum(p[i][0] * p[(i + 1) % len(p)][1] - p[(i + 1) % len(p)][0] * p[i][1] for i in range(len(p)))


def simplify(points: list, tol: float) -> list:
    """The ring without repeated points and without corners that lie on the straight line between their neighbours."""
    pts = []
    for p in points:
        if not pts or math.dist(p, pts[-1]) > tol:
            pts.append((float(p[0]), float(p[1])))
    while len(pts) > 1 and math.dist(pts[0], pts[-1]) <= tol:
        pts.pop()
    k = 0
    while len(pts) > 3 and k < len(pts):
        a, b, c = pts[k - 1], pts[k], pts[(k + 1) % len(pts)]
        ln = math.dist(a, c)
        off = abs((c[0] - a[0]) * (b[1] - a[1]) - (c[1] - a[1]) * (b[0] - a[0])) / ln if ln > 0 else 0.0
        if off <= tol and (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1]) > 0:
            pts.pop(k)
            k = max(0, k - 1)
        else:
            k += 1
    return pts


def fit_ring(points: list, tol: float) -> dict[str, Any]:
    """A closed ring of points as lines and arcs, counter-clockwise: ``{"circle": {center, radius, phase}}`` or ``{"points", "arcs"}``, with the chord count of the rounds (``segments``, per full
    circle, 0 when there is none) and how far the round leaves its chords (``sagitta``)."""
    p = simplify(points, tol)
    if ring_area(p) < 0:
        p = p[::-1]
    n = len(p)
    if n < 3:
        raise ValueError("a ring needs three corners")
    ln = [math.dist(p[i], p[(i + 1) % n]) for i in range(n)]
    tn = [_turn(p[i - 1], p[i], p[(i + 1) % n]) for i in range(n)]
    slack = lambda L: max(2e-3 * L, 2 * tol)                                          # noqa: E731
    same_len = lambda x, y: abs(x - y) <= slack(max(x, y))                            # noqa: E731

    def same_turn(x: float, y: float, L: float) -> bool:
        return x * y > 0 and abs(x - y) <= max(0.01 * abs(x), 4 * tol / max(L, 1e-300)) and abs(x) <= ARC_STEP
    if n >= 9 and all(same_len(ln[i], ln[0]) and same_turn(tn[i], tn[0], ln[0]) for i in range(n)):
        cx, cy = sum(q[0] for q in p) / n, sum(q[1] for q in p) / n
        r = sum(math.hypot(q[0] - cx, q[1] - cy) for q in p) / n
        return {"circle": {"center": [cx, cy], "radius": r, "phase": math.atan2(p[0][1] - cy, p[0][0] - cx)}, "segments": n, "sagitta": r * (1 - math.cos(math.pi / n)), "count": 1}
    # link[i]: corners i and i+1 belong to one round (the chord between them is a full chord of it)
    link = [same_turn(tn[i], tn[(i + 1) % n], ln[i]) for i in range(n)]
    for i in range(n):                                                                # neighbouring chords of one round are equally long
        if link[i] and link[(i + 1) % n] and not same_len(ln[i], ln[(i + 1) % n]):
            link[i] = link[i] and ln[i] <= ln[(i + 1) % n]
    start = next((i for i in range(n) if not link[i - 1]), 0)
    runs = []
    i = 0
    while i < n:
        a = (start + i) % n
        m = 0
        while m < n - 1 and link[(a + m) % n]:
            m += 1
        if m >= 1:
            runs.append((a, m))                                                       # corners a .. a+m, m full chords between them
        i += m + 1
    owner: dict[int, int] = {}
    arcs = []
    for a, m in runs:
        L = sum(ln[(a + k) % n] for k in range(m)) / m
        th = sum(tn[(a + k) % n] for k in range(m + 1)) / (m + 1)
        first, last = a, (a + m) % n                                                  # corner indices where the round begins and ends
        if m == 1 and not all(same_len(ln[e], L) for e in ((a - 1) % n, (a + 1) % n)):
            continue                                                                  # one chord with equal turns at its ends proves nothing unless its neighbours are chords too
        for side in (0, 1):                                                           # the chord before the first corner and after the last one belong to it too, unless they are longer
            e = (a - 1) % n if side == 0 else (a + m) % n
            if ln[e] <= L + slack(L) and e not in owner:
                if side == 0:
                    first = (a - 1) % n
                else:
                    last = (a + m + 1) % n
        count = (last - first) % n
        if count < 3:
            continue
        r = L / (2 * math.sin(abs(th) / 2))
        for k in range(count):
            owner[(first + k) % n] = len(arcs)
        arcs.append({"first": first, "count": count, "r": r, "step": abs(th), "ccw": th > 0, "a": a, "m": m})
    # the sides in order: a line, or a round with its circle; then the corners between them
    begin = next((i for i in range(n) if owner.get(i, -1) != owner.get((i - 1) % n, -1)), 0) if owner else 0
    sides: list[dict] = []
    i = 0
    while i < n:
        e = (begin + i) % n
        k = owner.get(e)
        if k is None:
            sides.append({"from": p[e], "to": p[(e + 1) % n]})
            i += 1
            continue
        arc = arcs[k]
        r, sgn = arc["r"], 1.0 if arc["ccw"] else -1.0
        cs = []
        for j in range(arc["m"]):                                                      # each full chord gives the centre; they agree up to rounding
            q0, q1 = p[(arc["a"] + j) % n], p[(arc["a"] + j + 1) % n]
            L = math.dist(q0, q1)
            d = math.sqrt(max(0.0, r * r - L * L / 4)) * sgn / L
            cs.append(((q0[0] + q1[0]) / 2 - (q1[1] - q0[1]) * d, (q0[1] + q1[1]) / 2 + (q1[0] - q0[0]) * d))
        c = (sum(q[0] for q in cs) / len(cs), sum(q[1] for q in cs) / len(cs))
        lead = p[arc["a"]]
        sides.append({"from": p[e], "to": p[(e + arc["count"]) % n], "c": c, "r": r, "ccw": arc["ccw"], "segments": int(min(720, max(3, round(2 * math.pi / arc["step"])))),
                      "phase": math.atan2(lead[1] - c[1], lead[0] - c[0])})
        i += arc["count"]
    if len(sides) < 2:
        raise ValueError("the outline collapsed")
    out_pts, out_arcs, segs, sag = [], {}, 0, 0.0
    for k, s1 in enumerate(sides):
        out_pts.append(list(_corner(sides[k - 1], s1, tol)))
        if "c" in s1:
            out_arcs[str(k)] = {"center": list(s1["c"]), "ccw": s1["ccw"], "segments": s1["segments"], "phase": s1["phase"]}
            segs, sag = max(segs, s1["segments"]), max(sag, s1["r"] * (1 - math.cos(math.pi / s1["segments"])))
    for k, a1 in out_arcs.items():                                                     # both ends have to lie on the circle to the last digits
        q0, q1 = out_pts[int(k)], out_pts[(int(k) + 1) % len(out_pts)]
        r0, r1 = math.dist(q0, a1["center"]), math.dist(q1, a1["center"])
        if abs(r0 - r1) > 1e-9 * max(r0, r1):
            h = math.dist(q0, q1) / 2
            r = max(sides[int(k)]["r"], h * (1 + 1e-12))
            mx, my, tx, ty = (q0[0] + q1[0]) / 2, (q0[1] + q1[1]) / 2, (q1[0] - q0[0]) / (2 * h), (q1[1] - q0[1]) / (2 * h)
            d = math.sqrt(max(0.0, r * r - h * h))
            a1["center"] = list(min(((mx - ty * z, my + tx * z) for z in (d, -d)), key=lambda q: math.dist(q, a1["center"])))
    if len(out_pts) < 3 and not out_arcs:
        raise ValueError("the outline collapsed")
    return {"points": out_pts, "arcs": out_arcs, "segments": segs, "sagitta": sag, "count": len(out_pts)}


def _corner(before: dict, after: dict, tol: float, reach: float | None = None) -> tuple[float, float]:
    """Where two sides meet. A mesh that was cut through a round ends it on one of its chords, just inside the circle; the corner meant is where the circle itself meets the other side."""
    p = after.get("at") or after["from"]
    if "c" not in before and "c" not in after:
        return p
    on = [abs(math.dist(p, s["c"]) - s["r"]) <= tol for s in (before, after) if "c" in s]
    if all(on) and reach is None:
        return p
    room = 4 * max(s["r"] * (1 - math.cos(math.pi / s["segments"])) for s in (before, after) if "c" in s) + tol
    found = []
    if "c" in before and "c" in after:
        (x0, y0), r0, (x1, y1), r1 = before["c"], before["r"], after["c"], after["r"]
        d = math.hypot(x1 - x0, y1 - y0)
        if d > tol and abs(r0 - r1) <= d <= r0 + r1:
            a = (r0 * r0 - r1 * r1 + d * d) / (2 * d)
            h = math.sqrt(max(0.0, r0 * r0 - a * a))
            ex, ey = (x1 - x0) / d, (y1 - y0) / d
            found = [(x0 + a * ex - h * ey * z, y0 + a * ey + h * ex * z) for z in (1, -1)]
    else:
        ln, rd = (after, before) if "c" in before else (before, after)
        a, b = ln["from"], ln["to"]
        L = math.dist(a, b)
        ex, ey = (b[0] - a[0]) / L, (b[1] - a[1]) / L
        t = (rd["c"][0] - a[0]) * ex + (rd["c"][1] - a[1]) * ey
        off2 = (rd["c"][0] - a[0] - t * ex) ** 2 + (rd["c"][1] - a[1] - t * ey) ** 2
        if off2 <= rd["r"] ** 2:
            h = math.sqrt(rd["r"] ** 2 - off2)
            found = [(a[0] + (t + z) * ex, a[1] + (t + z) * ey) for z in (h, -h)]
    best = min(found, key=lambda q: math.dist(q, p), default=None)
    if reach is not None:
        return best if best is not None and math.dist(best, p) <= reach else p
    return best if best is not None and math.dist(best, p) <= max(room, 0.02 * max(s["r"] for s in (before, after) if "c" in s)) else p


def curves_in_section(surfaces: list[dict], q, u, v, n, turned: bool) -> list[dict]:
    """The true curves that the source's own surfaces draw in a sketch plane. Across a direction ``n``: planes along it are lines and cylinders along it are circles. In the half plane of an axis
    (``turned``; first coordinate the distance from the axis): planes across it, coaxial cylinders and cones are lines, spheres centred on it and coaxial tori are circles."""
    out = []
    for s in surfaces:
        a, o = s["a"], s["o"]
        along = abs(float(a @ n))
        if not turned:
            if s["t"] == "plane" and along < 1e-7:
                out.append({"line": (float(a @ u), float(a @ v), float(a @ o))})
            elif s["t"] == "cylinder" and along > 1 - 1e-9:
                out.append({"c": (float(o @ u), float(o @ v)), "r": s["r"]})
            continue
        rel = o - q
        z, off = float(rel @ n), float(np.linalg.norm(rel - (rel @ n) * n))
        if s["t"] == "plane":
            if along > 1 - 1e-9:
                out.append({"line": (0.0, 1.0, z)})
        elif s["t"] == "sphere":
            if off <= 1e-6 * s["r"]:
                out.append({"c": (0.0, z), "r": s["r"]})
        elif along > 1 - 1e-9 and off <= 1e-6 * WORK_SIZE:
            if s["t"] == "cylinder":
                out.append({"line": (1.0, 0.0, s["r"])})
            elif s["t"] == "cone":
                k = s["k"] * math.copysign(1.0, float(a @ n))                          # radius = r + k (height - z)
                m = math.hypot(1.0, k)
                out.append({"line": (1.0 / m, -k / m, (s["r"] - k * z) / m)})
            elif s["t"] == "torus":
                out.append({"c": (s["R"], z), "r": s["r"]})
    out.append({"line": (1.0, 0.0, 0.0)}) if turned else None                          # the axis itself
    return out


def fit_curves(points: list, curves: list[dict], slack: float, tol: float) -> dict[str, Any]:
    """The same result as :func:`fit_ring`, but the lines and arcs are the given true curves: each piece of the ring is assigned to the curve it lies on (its corners are on chords, so up to
    ``slack`` inside it) and the corners are where neighbouring curves meet. Raises ``ValueError`` when a piece lies on none of them."""
    p = simplify(points, tol)
    if ring_area(p) < 0:
        p = p[::-1]
    n = len(p)

    def away(c: dict, q) -> float:
        if "line" in c:
            return abs(c["line"][0] * q[0] + c["line"][1] * q[1] - c["line"][2])
        return abs(math.dist(q, c["c"]) - c["r"])
    who = []
    for i in range(n):
        a, b = p[i], p[(i + 1) % n]
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        cost = [max(away(c, a), away(c, b), away(c, mid)) for c in curves]
        k = min(range(len(curves)), key=lambda j: (round(cost[j] / max(slack, 1e-12), 3), j), default=None)
        if k is None or cost[k] > slack:
            raise ValueError("a side lies on none of the source's surfaces")
        who.append(k)
    begin = next((i for i in range(n) if who[i] != who[i - 1]), None)
    if begin is None:
        c = curves[who[0]]
        if "c" not in c:
            raise ValueError("the outline collapsed")
        return {"circle": {"center": list(c["c"]), "radius": c["r"], "phase": 0.0}, "segments": ROUND, "sagitta": c["r"] * (1 - math.cos(math.pi / ROUND)), "count": 1}
    sides: list[dict] = []
    i = 0
    while i < n:
        a = (begin + i) % n
        k = 1
        while i + k < n and who[(a + k) % n] == who[a]:
            k += 1
        c = curves[who[a]]
        side: dict[str, Any] = {"from": p[a], "to": p[(a + k) % n], "curve": c}
        if "c" in c:
            m = p[(a + max(1, k // 2)) % n] if k > 1 else ((p[a][0] + p[(a + 1) % n][0]) / 2, (p[a][1] + p[(a + 1) % n][1]) / 2)
            side.update({"c": c["c"], "r": c["r"], "segments": ROUND, "ccw": (p[a][0] - c["c"][0]) * (m[1] - c["c"][1]) - (p[a][1] - c["c"][1]) * (m[0] - c["c"][0]) > 0})
        sides.append(side)
        i += k
    out_pts, out_arcs = [], {}
    for k, s1 in enumerate(sides):
        s0 = sides[k - 1]
        if "line" in s0["curve"] and "line" in s1["curve"]:
            (a0, b0, c0), (a1, b1, c1) = s0["curve"]["line"], s1["curve"]["line"]
            det = a0 * b1 - a1 * b0
            q = ((c0 * b1 - c1 * b0) / det, (a0 * c1 - a1 * c0) / det) if abs(det) > 1e-6 else s1["from"]
        else:
            true = [dict(x) for x in (s0, s1)]
            for x in true:                                                             # the line itself, not the piece of it between two rounded corners
                if "line" in x["curve"]:
                    a, b, c = x["curve"]["line"]
                    x["from"], x["to"] = ((q[0] - (a * q[0] + b * q[1] - c) * a, q[1] - (a * q[0] + b * q[1] - c) * b) for q in (x["from"], x["to"]))
            q = _corner({**true[0], "r": true[0].get("r")} if "c" in true[0] else true[0], {**true[1], "at": s1["from"]}, tol, 40 * slack)
        if math.dist(q, s1["from"]) > 40 * slack:
            raise ValueError("two sides do not meet where the outline has its corner")
        out_pts.append([max(0.0, q[0]) if abs(q[0]) < tol else q[0], q[1]])
        if "c" in s1:
            out_arcs[str(k)] = {"center": list(s1["c"]), "ccw": s1["ccw"], "segments": ROUND}
    if len(out_pts) < 3 and not out_arcs or len(out_pts) < 2:
        raise ValueError("the outline collapsed")
    big = max((s1["r"] for s1 in sides if "c" in s1), default=0.0)
    return {"points": out_pts, "arcs": out_arcs, "segments": ROUND if out_arcs else 0, "sagitta": big * (1 - math.cos(math.pi / ROUND)), "count": len(out_pts)}


def as_rectangle(ring: dict, tol: float) -> tuple[float, list[float], float, float] | None:
    """``(angle of the width axis, centre in the axes turned by that angle, width, depth)`` when the ring is a rectangle; the width axis is the one nearest the ring's own first axis."""
    p = ring.get("points")
    if not p or ring.get("arcs") or len(p) != 4:
        return None
    for i in range(4):
        if abs(abs(_turn(p[i - 1], p[i], p[(i + 1) % 4])) - math.pi / 2) > 1e-6 + 4 * tol / max(1e-300, min(math.dist(p[i - 1], p[i]), math.dist(p[i], p[(i + 1) % 4]))):
            return None
    ang = math.atan2(p[1][1] - p[0][1], p[1][0] - p[0][0])
    ang = (ang + math.pi / 4) % (math.pi / 2) - math.pi / 4
    c, s = math.cos(ang), math.sin(ang)
    q = [(x * c + y * s, -x * s + y * c) for x, y in p]
    xs, ys = [a for a, _ in q], [b for _, b in q]
    return ang, [(min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2], max(xs) - min(xs), max(ys) - min(ys)


# ----------------------------------------------------------------------------------------------------------------- the solid being read
def weld(v: np.ndarray, t: np.ndarray, tol: float) -> tuple[np.ndarray, np.ndarray]:
    """Vertices closer than ``tol`` become one, triangles that collapse are dropped."""
    from scipy.spatial import cKDTree
    pairs = cKDTree(v).query_pairs(tol, output_type="ndarray")
    root = np.arange(len(v))

    def find(x: int) -> int:
        while root[x] != x:
            root[x] = root[root[x]]
            x = root[x]
        return x
    for a, b in pairs:
        ra, rb = find(int(a)), find(int(b))
        if ra != rb:
            root[max(ra, rb)] = min(ra, rb)
    full = np.array([find(i) for i in range(len(v))])
    used, idx = np.unique(full, return_inverse=True)
    t2 = idx.reshape(-1)[t]
    ok = (t2[:, 0] != t2[:, 1]) & (t2[:, 1] != t2[:, 2]) & (t2[:, 0] != t2[:, 2])
    return v[used], t2[ok]


class Region:
    """A solid with the quantities the search needs, computed once."""

    def __init__(self, m: Any, exact: Any = None, planes: list[np.ndarray] | None = None) -> None:
        me = m.to_mesh64()
        self.V = np.asarray(me.vert_properties, dtype=float)[:, :3]
        self.T = np.asarray(me.tri_verts, dtype=np.int64)
        if exact is not None:                                                         # a piece is a skin short of the surface it was cut from: put its corners back on the corners they came from
            d, i = exact.query(self.V)
            near = d <= 4 * SKIN
            V = np.where(near[:, None], exact.data[i], self.V)
            for a, known in enumerate(planes or []):                                  # and the rest at least back into the flat faces of the input they lie in
                if len(known):
                    j = np.clip(np.searchsorted(known, V[:, a]), 1, len(known) - 1) if len(known) > 1 else np.zeros(len(V), int)
                    best = known[j] if len(known) == 1 else np.where(np.abs(known[j] - V[:, a]) < np.abs(known[j - 1] - V[:, a]), known[j], known[j - 1])
                    V[:, a] = np.where(~near & (np.abs(best - V[:, a]) <= 4 * SKIN), best, V[:, a])
            M = _manifold3d()
            s = M.Manifold(M.Mesh64(vert_properties=np.ascontiguousarray(V, dtype=np.float64), tri_verts=np.ascontiguousarray(self.T, dtype=np.uint64)))
            if s.status() == M.Error.NoError and abs(s.volume() - m.volume()) <= 8 * SKIN * m.surface_area() and len(s.decompose()) == 1:
                m, self.V = s, V
        self.m = m
        A, B, C = self.V[self.T[:, 0]], self.V[self.T[:, 1]], self.V[self.T[:, 2]]
        n = np.cross(B - A, C - A)
        self.area2 = np.linalg.norm(n, axis=1)
        self.N = n / np.maximum(self.area2, 1e-300)[:, None]
        self.volume = float(m.volume())
        self.area = float(self.area2.sum() / 2)
        self.lo, self.hi = self.V.min(axis=0), self.V.max(axis=0)


def _cluster(vectors: np.ndarray, weights: np.ndarray, limit: int) -> list[np.ndarray]:
    """Directions (sign ignored), heaviest first."""
    order = np.argsort(-weights, kind="stable")
    left = np.ones(len(vectors), bool)
    out: list[tuple[float, np.ndarray]] = []
    for i in order:
        if not left[i]:
            continue
        near = left & (np.abs(vectors @ vectors[i]) > 1 - 1e-8)
        s = np.sign(vectors[near] @ vectors[i])
        d = ((vectors[near] * s[:, None]) * weights[near][:, None]).sum(axis=0)
        left &= ~near
        d /= max(np.linalg.norm(d), 1e-300)
        k = int(np.argmax(np.abs(d)))
        out.append((float(weights[near].sum()), d if d[k] > 0 else -d))
        if len(out) >= 400:
            break
    out.sort(key=lambda x: -x[0])
    return [d for _, d in out[:limit]]


def _snap(d: np.ndarray) -> np.ndarray:
    """A direction within rounding of a coordinate axis is that axis."""
    r = np.round(d)
    return r / np.linalg.norm(r) if np.abs(d - r).max() < 1e-9 and np.linalg.norm(r) > 0 else d


def directions(R: Region) -> list[np.ndarray]:
    """Where an extrusion could run: across the largest flat faces, and along the longest families of parallel edges."""
    flat = _cluster(R.N, R.area2, MAX_DIRECTIONS)
    e = np.concatenate([R.T[:, [0, 1]], R.T[:, [1, 2]], R.T[:, [2, 0]]])
    f = np.concatenate([np.arange(len(R.T))] * 3)
    key = np.sort(e, axis=1)
    o = np.lexsort((key[:, 1], key[:, 0]))
    key, f = key[o], f[o]
    same = np.flatnonzero((key[1:] == key[:-1]).all(axis=1))
    sharp = same[np.einsum("ij,ij->i", R.N[f[same]], R.N[f[same + 1]]) < 1 - 1e-7]
    out = list(flat)
    if len(sharp):
        d = R.V[key[sharp, 1]] - R.V[key[sharp, 0]]
        L = np.linalg.norm(d, axis=1)
        for c in _cluster(d / np.maximum(L, 1e-300)[:, None], L, MAX_DIRECTIONS):
            if not any(abs(float(c @ x)) > 1 - 1e-8 for x in out):
                out.append(c)
    return [_snap(d) for d in out[:2 * MAX_DIRECTIONS]]


def principal_axes(R: Region) -> list[tuple[np.ndarray, np.ndarray]]:
    """The centre of mass with the three axes of inertia of the solid (exact integrals over its triangles)."""
    a, b, c = (R.V[R.T[:, i]] - R.lo for i in range(3))
    det = np.einsum("ij,ij->i", a, np.cross(b, c))
    vol = det.sum() / 6
    if vol <= 0:
        return []
    s = a + b + c
    com = (det[:, None] * s).sum(axis=0) / 24 / vol
    second = sum(np.einsum("i,ij,ik->jk", det, x, x) for x in (a, b, c, s)) / 120
    w, vec = np.linalg.eigh(second / vol - np.outer(com, com))
    out = []
    for i in range(3):
        others = [w[j] for j in range(3) if j != i]
        if abs(others[0] - others[1]) <= 1e-3 * max(abs(w).max(), 1e-300):             # round about it means equal inertia across it
            out.append((com + R.lo, _snap(vec[:, i])))
    return out


def basis(n: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """In-plane axes across ``n``, along the coordinate axes where that is possible: (u, v) with u x v = n."""
    k = int(np.argmin(np.abs(n)))
    h = np.zeros(3)
    h[0 if abs(n[0]) < 0.9 else 1] = 1.0
    if abs(n[0]) >= 0.9 and abs(n[1]) >= 0.9:
        h = np.eye(3)[k]
    u = h - (h @ n) * n
    u /= np.linalg.norm(u)
    return u, np.cross(n, u)


def section(R: Region, d: np.ndarray, pq: tuple[np.ndarray, np.ndarray], tol: float) -> list[list[tuple[float, float]]]:
    """Closed outlines where the surface crosses ``d == 0`` (``d``: a signed value per vertex), in the in-plane coordinates ``pq`` (two values per vertex). Where a crossed edge has the same
    coordinates at both ends the outline corner is exact; crossings of the triangulation's own diagonals are only kept if they are not on the line between exact ones."""
    above = d > 0
    s = above[R.T]
    cut = np.flatnonzero(s.any(axis=1) & ~s.all(axis=1))
    if not len(cut):
        return []
    P, Q = pq
    nxt: dict[tuple[int, int], tuple[int, int]] = {}
    T = R.T
    for i in cut:
        a, b, c = (int(x) for x in T[i])
        ins = outs = None
        for x, y in ((a, b), (b, c), (c, a)):
            if above[x] and not above[y]:
                outs = (min(x, y), max(x, y))
            elif above[y] and not above[x]:
                ins = (min(x, y), max(x, y))
        if ins is not None and outs is not None:
            nxt[ins] = outs
    loops = []
    while nxt:
        k0, k = next(iter(nxt.items()))
        chain = [k0]
        del nxt[k0]
        while k != k0 and k in nxt:
            chain.append(k)
            k = nxt.pop(k)
        if k != k0 or len(chain) < 3:
            continue
        pts, exact = [], []
        for a, b in chain:
            s0 = d[a] / (d[a] - d[b])
            pts.append((float(P[a] + (P[b] - P[a]) * s0), float(Q[a] + (Q[b] - Q[a]) * s0)))
            exact.append(math.hypot(P[a] - P[b], Q[a] - Q[b]) <= tol)
        if sum(exact) >= 3:                                                           # drop a diagonal's crossing when it adds nothing to the exact corners around it
            keep = [p for p, e in zip(pts, exact) if e]
            m = len(pts)
            idx = [i for i in range(m) if exact[i]]
            fine = True
            for j, i0 in enumerate(idx):
                i1 = idx[(j + 1) % len(idx)]
                a, b = pts[i0], pts[i1]
                span = math.dist(a, b)
                k2 = (i0 + 1) % m
                while k2 != i1:
                    p = pts[k2]
                    off = abs((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) / span if span > 0 else math.dist(a, p)
                    if off > tol:
                        fine = False
                    k2 = (k2 + 1) % m
            if fine:
                pts = keep
        loops.append(pts[::-1])                                                       # material on the left: outer outlines run counter-clockwise, holes clockwise
    return loops


# ----------------------------------------------------------------------------------------------------------------- candidates
class Candidate:
    """One primitive: ``inner`` and ``outer`` are the same solid a skin smaller and larger, for asking what it enters and what it misses."""
    __slots__ = ("op", "o", "u", "n", "ring", "fitted", "z0", "z1", "inner", "outer", "volume", "cost", "missing", "entering", "why", "thin", "axes")

    def __init__(self, op: str, o, u, n, ring, fitted, z0: float, z1: float, inner: Any, outer: Any, volume: float, why: str, thin: float = 0.0) -> None:
        self.op, self.o, self.u, self.n, self.ring, self.fitted, self.z0, self.z1, self.inner, self.outer, self.volume, self.why, self.thin = op, o, u, n, ring, fitted, z0, z1, inner, outer, volume, why, thin
        self.cost, self.axes = math.inf, 0
        self.missing = self.entering = None

    def reading(self) -> dict[str, Any]:
        """What this primitive is, as numbers; ``_worded`` turns them into a sentence once the tree is back at the input's own size and direction."""
        return {"op": self.op, "outline": None if "circle" in self.fitted else self.fitted["count"], "length": self.z1 - self.z0 if self.op == "extrude" else None, "along": [float(x) for x in self.n]}


def _prism(M, ring, z0: float, z1: float, o, u, v, n, skin: float = 0.0):
    cs = M.CrossSection([np.asarray(ring, dtype=float)], M.FillRule.NonZero)
    if skin:
        cs = cs.offset(skin, M.JoinType.Miter, 4.0)
        z0, z1 = z0 - skin, z1 + skin
    if cs.is_empty() or z1 <= z0:
        return None
    s = M.Manifold.extrude(cs, z1 - z0)
    if s.is_empty():
        return None
    X = np.column_stack([u, v, n, o + n * z0])
    s = s.transform(X)
    return s if s.status() == M.Error.NoError and s.volume() > 0 else None


def _spin(M, ring, angles: list[float], full: bool, o, u, w, n, skin: float = 0.0):
    """The outline (radius, height) turned through the given angles (the input's own, so that chords fall on chords)."""
    prof = [tuple(q) for q in ring]
    if skin:
        polys = M.CrossSection([np.asarray(prof, dtype=float)], M.FillRule.NonZero).offset(skin, M.JoinType.Miter, 4.0).to_polygons()
        if not polys:
            return None
        big = max(polys, key=lambda q: abs(ring_area(q)))
        prof = simplify([(0.0 if q[0] <= 3 * abs(skin) else float(q[0]), float(q[1])) for q in np.asarray(big)], 1e-9)
        if len(prof) < 3:
            return None
        if not full:
            d = skin / max(q[0] for q in prof)
            angles = [angles[0] - d, *angles[1:-1], angles[-1] + d]
    k = len(prof)
    verts: list = []
    index: dict = {}
    A = len(angles)

    def vid(i: int, j: int) -> int:
        r, z = prof[i]
        key = (i, -1) if r <= 0 else (i, j % A if full else j)
        if key not in index:
            a = angles[j % A if full else j]
            index[key] = len(verts)
            verts.append(o + u * (r * math.cos(a)) + w * (r * math.sin(a)) + n * z if r > 0 else o + n * z)
        return index[key]
    tris = []
    for j in range(A if full else A - 1):
        for i in range(k):
            a, b, c, d = vid(i, j), vid((i + 1) % k, j), vid((i + 1) % k, j + 1), vid(i, j + 1)
            for t in ((a, d, c), (a, c, b)):                                         # the outline runs counter-clockwise in (r, z): seen from outside the wall runs this way round
                if len(set(t)) == 3:
                    tris.append(t)
    if not full:
        cap = M.triangulate([np.asarray(prof, dtype=float)])
        for a, b, c in np.asarray(cap).tolist():
            tris.append((vid(a, 0), vid(b, 0), vid(c, 0)))
            tris.append((vid(a, A - 1), vid(c, A - 1), vid(b, A - 1)))
    s = M.Manifold(M.Mesh64(vert_properties=np.asarray(verts, dtype=np.float64), tri_verts=np.asarray(tris, dtype=np.uint64)))
    if s.status() != M.Error.NoError or s.is_empty():
        return None
    if s.volume() < 0:
        s = M.Manifold(M.Mesh64(vert_properties=np.asarray(verts, dtype=np.float64), tri_verts=np.asarray(tris, dtype=np.uint64)[:, ::-1].copy()))
    return s if s.status() == M.Error.NoError and s.volume() > 0 else None


def _between(values: np.ndarray, a: float, b: float) -> float:
    """A height strictly between a and b that no vertex has: the middle of the widest gap near the centre."""
    inside = values[(values > a) & (values < b)]
    pts = np.unique(np.concatenate([[a, b], inside]))
    gaps = np.diff(pts)
    mid = (pts[:-1] + pts[1:]) / 2
    score = gaps * (1.0 - 0.5 * np.abs(mid - (a + b) / 2) / max(b - a, 1e-300))
    return float(mid[int(np.argmax(score))])


class _TooLong(Exception):
    """A trial tree has become longer than a complete one already found."""


class Search:
    def __init__(self, M, tol: float, thin: float, deadline: float, cancel: Callable[[], bool] | None) -> None:
        self.M, self.tol, self.thin, self.deadline, self.cancel = M, tol, thin, deadline, cancel
        self.ops = 0
        self.tried = 0
        self.limits: set[str] = set()
        self.unsupported: list[dict] = []
        self.ignored = {"pieces": 0, "volume": 0.0}
        self.total = 1.0
        self.started = time.monotonic()
        self.accept = 1e-6                                                            # a share of the volume this small left over still counts as fully explained when trees are compared
        self.bound = math.inf
        self.corners = np.zeros((0, 3))
        self.planes: list[np.ndarray] = []
        self.grid = 0.0
        self.surfaces: list[dict] = []                                                # the source's own surfaces, when it has them
        self.slack = 0.0                                                              # how far the source's triangles leave those surfaces

    def read(self, lp: list, q, u, v, n, turned: bool) -> tuple[dict, list]:
        """The outline as lines and arcs, and the ring of points the trial solid is made from."""
        if self.surfaces:
            try:
                fit = fit_curves(lp, curves_in_section(self.surfaces, q, u, v, n, turned), self.slack, self.tol)
                ring = _flatten(fit) if "points" in fit else [(fit["circle"]["center"][0] + fit["circle"]["radius"] * math.cos(2 * math.pi * k / ROUND),
                                                                 fit["circle"]["center"][1] + fit["circle"]["radius"] * math.sin(2 * math.pi * k / ROUND)) for k in range(ROUND)]
                return fit, ring
            except (ValueError, ZeroDivisionError):
                pass
        return fit_ring(lp, self.tol), lp

    def _tick(self) -> bool:
        if self.cancel is not None and self.cancel():
            from .recon_features import Cancelled
            raise Cancelled()
        if time.monotonic() > self.deadline:
            self.limits.add("time_budget")
            return False
        return True

    # -- what R suggests
    def candidates(self, R: Region) -> list[Candidate]:
        out: list[Candidate] = []
        seen: set = set()
        axes: list[tuple[np.ndarray, np.ndarray]] = []
        found = directions(R)
        for f in self.surfaces:                                                       # and along the axes of the source's own round surfaces
            if f["t"] in ("cylinder", "cone", "torus") and not any(abs(float(f["a"] @ d)) > 1 - 1e-9 for d in found):
                found.append(f["a"])
        for f in self.surfaces:
            if f["t"] in ("cylinder", "cone", "torus") and not any(abs(float(f["a"] @ n2)) > 1 - 1e-8 and np.linalg.norm(f["o"] - q2 - ((f["o"] - q2) @ f["a"]) * f["a"]) <= 8 * self.tol for q2, n2 in axes):
                axes.append((f["o"], f["a"]))
            elif f["t"] == "sphere":
                axes.append((f["o"], np.array([0.0, 0.0, 1.0])))
        for n in found:
            if not self._tick() or len(out) >= MAX_CANDIDATES:
                break
            u, v = basis(n)
            h = R.V @ n
            P, Q = R.V @ u, R.V @ v
            flat = np.abs(R.N @ n) > 1 - 1e-8
            lv = np.sort(np.concatenate([h[R.T[flat, 0]], [h.min(), h.max()]]))
            levels = [float(lv[0])]
            for x in lv[1:]:
                if x - levels[-1] > 4 * self.tol:
                    levels.append(float(x))
            if len(levels) < 2:
                continue
            if len(levels) > MAX_LEVELS:                                             # keep the levels with the most flat area
                w = [float(R.area2[flat][np.abs(h[R.T[flat, 0]] - x) <= 4 * self.tol].sum()) for x in levels]
                inner = sorted(sorted(range(1, len(levels) - 1), key=lambda i: -w[i])[:MAX_LEVELS - 2])
                levels = [levels[0]] + [levels[i] for i in inner] + [levels[-1]]
                self.limits.add("levels")
            slabs = []
            for a, b in zip(levels, levels[1:]):
                c = _between(h, a, b)
                loops = [simplify(lp, self.tol) for lp in section(R, h - c, (P, Q), self.tol)]
                slabs.append([lp for lp in loops if len(lp) >= 3])
            cs = [self.M.CrossSection([np.asarray(lp) for lp in s], self.M.FillRule.EvenOdd) if s else None for s in slabs]
            for i, s in enumerate(slabs):
                for lp in s:
                    area = ring_area(lp)
                    if abs(area) <= (4 * self.tol) ** 2:
                        continue
                    try:
                        fit, lp = self.read(lp, np.zeros(3), u, v, n, False)
                    except (ValueError, ZeroDivisionError):
                        continue
                    for c in ([fit["circle"]["center"]] if "circle" in fit else [a["center"] for a in fit["arcs"].values()]):
                        q = u * c[0] + v * c[1]
                        if not any(abs(float(n @ n2)) > 1 - 1e-8 and np.linalg.norm(q - q2 - ((q - q2) @ n) * n) <= 8 * self.tol for q2, n2 in axes):
                            axes.append((q, n))
                    if self.surfaces and area > 0:
                        area = ring_area(lp)
                    if area < 0:                                                      # an inner ring of the section: a hole, found as a cut of its own
                        continue
                    if len(lp) > 720:
                        continue
                    for lp, fit in [(lp, fit), *self.completed(lp, fit)]:
                        area = ring_area(lp)
                        me = self.M.CrossSection([np.asarray(lp)], self.M.FillRule.NonZero)
                        inside = lambda k: cs[k] is not None and (me - cs[k]).area() <= 1e-6 * area          # noqa: E731,B023
                        a = b = i
                        while a > 0 and inside(a - 1):
                            a -= 1
                        while b < len(slabs) - 1 and inside(b + 1):
                            b += 1
                        for z0, z1 in sorted({(levels[i], levels[i + 1]), (levels[0], levels[-1]), (levels[a], levels[b + 1]), (levels[i], levels[b + 1]), (levels[a], levels[i + 1]),
                                              (levels[0], levels[i + 1]), (levels[i], levels[-1])}):
                            key = (tuple(np.round(n, 7)), round(z0 / (8 * self.tol)), round(z1 / (8 * self.tol)), round(area / (64 * self.tol)), len(lp), tuple(np.round(np.mean(lp, axis=0), 2)))
                            if key in seen or len(out) >= MAX_CANDIDATES:
                                continue
                            seen.add(key)
                            inner, outer = (_prism(self.M, lp, z0, z1, np.zeros(3), u, v, n, d) for d in (-SKIN, SKIN))
                            if inner is not None and outer is not None:
                                out.append(Candidate("extrude", np.zeros(3), u, n, lp, fit, z0, z1, inner, outer, area * (z1 - z0), "flat faces at both ends and the outline between them"))
        for q, n in principal_axes(R):                                                # a solid of revolution without flat ends (a ring, a vase) turns about one of its own axes of inertia
            if not any(abs(float(n @ n2)) > 1 - 1e-7 and np.linalg.norm(q - q2 - ((q - q2) @ n) * n) <= 8 * self.tol for q2, n2 in axes):
                axes.append((q, n))
        for c in out:
            c.axes = sum(1 for _, n2 in axes if abs(float(n2 @ c.n)) > 1 - 1e-8)
        for q, n in axes[:9] + axes[9:][-3:]:
            if not self._tick() or len(out) >= MAX_CANDIDATES + 40:
                break
            out += self.revolved(R, q, n)
        return out + self.ball(R)

    def completed(self, lp: list, fit: dict) -> list[tuple[list, dict]]:
        """Plainer outlines an outline may be a part of: the whole circle behind each outward arc and the rectangle around it. A round pocket that runs into another one shows only a crescent, a
        boss half inside a block only its outer half; the rest of the circle lies where it changes nothing, and only the measured error decides whether that is so."""
        if "circle" in fit or fit["count"] > 16:
            return []
        out = []
        for a in fit["arcs"].values():
            if not a["ccw"]:
                continue
            r = next(math.dist(p, a["center"]) for k, p in enumerate(fit["points"]) if fit["arcs"].get(str(k)) is a)
            m, ph = a["segments"], a.get("phase") or 0.0
            ring = [(a["center"][0] + r * math.cos(ph + 2 * math.pi * k / m), a["center"][1] + r * math.sin(ph + 2 * math.pi * k / m)) for k in range(m)]
            if len(out) < 4 and not any(math.dist(a["center"], f["circle"]["center"]) <= 8 * self.tol and abs(r - f["circle"]["radius"]) <= 8 * self.tol for _, f in out):
                out.append((ring, {"circle": {"center": list(a["center"]), "radius": r, "phase": ph}, "segments": m, "sagitta": r * (1 - math.cos(math.pi / m)), "count": 1}))
        pts, n = fit["points"], len(fit["points"])
        straight = [i for i in range(n) if str(i) not in fit["arcs"]]
        if straight and not (n == 4 and not fit["arcs"] and as_rectangle(fit, self.tol)):
            i = max(straight, key=lambda i: math.dist(pts[i], pts[(i + 1) % n]))
            d = math.dist(pts[i], pts[(i + 1) % n])
            c, s = (pts[(i + 1) % n][0] - pts[i][0]) / d, (pts[(i + 1) % n][1] - pts[i][1]) / d
            q = [(x * c + y * s, -x * s + y * c) for x, y in lp]
            x0, x1, y0, y1 = min(p[0] for p in q), max(p[0] for p in q), min(p[1] for p in q), max(p[1] for p in q)
            ring = [(x * c - y * s, x * s + y * c) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            out.append((ring, {"points": [list(p) for p in ring], "arcs": {}, "segments": 0, "sagitta": 0.0, "count": 4}))
        return out

    def ball(self, R: Region) -> list[Candidate]:
        """A whole sphere has no edges or flat faces to start from: every corner of the piece lies on one sphere, or this is none."""
        if len(R.V) < 40:
            return []
        c0 = R.V.mean(axis=0)
        A = np.c_[2 * (R.V - c0), np.ones(len(R.V))]
        x = np.linalg.lstsq(A, ((R.V - c0) ** 2).sum(axis=1), rcond=None)[0]
        c, r = c0 + x[:3], math.sqrt(max(0.0, float(x[3] + x[:3] @ x[:3])))
        if r <= 0 or np.abs(np.linalg.norm(R.V - c, axis=1) - r).max() > 4 * self.tol:
            return []
        edge = float(np.median(np.linalg.norm(R.V[R.T[:, 0]] - R.V[R.T[:, 1]], axis=1)))
        k = int(min(256, max(12, round(2 * math.pi * r / max(edge, 1e-300)))))
        k += k % 2
        n, u, w = np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0])
        pts = [(max(0.0, r * math.cos(a)), r * math.sin(a)) for a in (-math.pi / 2 + math.pi * i / (k // 2) for i in range(k // 2 + 1))]
        sag = r * (1 - math.cos(math.pi / k))
        gap = 1.0 - 2 * (r - float(np.min(np.abs(np.einsum("ij,ij->i", R.V[R.T[:, 0]] - c, R.N))))) / r            # the input's own flats leave the sphere by this much
        thin = 4 * max(sag, r * (1 - gap))
        inner, outer = (_spin(self.M, pts, [2 * math.pi * i / k for i in range(k)], True, c, u, w, n, d) for d in (-SKIN, SKIN))
        if inner is None or outer is None:
            return []
        fit = {"points": [[0.0, -r], [0.0, r]], "arcs": {"0": {"center": [0.0, 0.0], "ccw": True, "segments": k}}, "segments": k, "sagitta": sag, "count": 2, "turn_segments": k}
        return [Candidate("revolve", c, u, n, pts, fit, 0.0, 2 * math.pi, inner, outer, 4 / 3 * math.pi * r ** 3, "every corner lies on one sphere", thin)]

    def revolved(self, R: Region, q: np.ndarray, n: np.ndarray) -> list[Candidate]:
        o = q - (q @ n) * n
        u, w = basis(n)
        rel = R.V - o
        z = rel @ n
        x, y = rel @ u, rel @ w
        rho = np.hypot(x, y)
        off = rho > 4 * self.tol
        if off.sum() < 6:
            return []
        ang = np.sort(np.mod(np.arctan2(y[off], x[off]), 2 * math.pi))
        rmax = float(rho.max())
        step = 16 * self.tol / rmax + 1e-9
        uniq = [float(ang[0])]
        for a in ang[1:]:
            if a - uniq[-1] > step:
                uniq.append(float(a))
        if len(uniq) > 1 and uniq[0] + 2 * math.pi - uniq[-1] <= step:
            uniq.pop()
        if self.surfaces and len(uniq) >= 3:                                         # a free triangulation has no regular angles: turn through regular ones of our own
            gaps = [(uniq[(i + 1) % len(uniq)] - uniq[i]) % (2 * math.pi) for i in range(len(uniq))]
            b = int(np.argmax(gaps))
            a0, sweep = (0.0, 2 * math.pi) if gaps[b] < 0.35 else (uniq[(b + 1) % len(uniq)], 2 * math.pi - gaps[b])
            m = max(4, int(math.ceil(ROUND * sweep / (2 * math.pi) - 1e-6)))
            uniq = [a0 + sweep * i / m for i in range(m if gaps[b] < 0.35 else m + 1)]
            uniq = [a % (2 * math.pi) for a in uniq]
        if len(uniq) < 3 or len(uniq) > 720:
            return []
        gaps = [(uniq[(i + 1) % len(uniq)] - uniq[i]) % (2 * math.pi) for i in range(len(uniq))]
        common = np.round(np.asarray(gaps) / max(step, 1e-6))
        val, cnt = np.unique(common[common > 0], return_counts=True)
        if len(val):                                                                 # corners made by other features fall between the regular ones: keep the regular ones
            g = float(np.median([x for x, k in zip(gaps, common) if k == val[int(np.argmax(cnt * (val > 0)))]]))
            N = int(round(2 * math.pi / g))
            if 9 <= N <= 720 and abs(g * N - 2 * math.pi) <= 0.02 * g * N:
                w0 = np.exp(1j * np.asarray(uniq) * N)
                best_phase = max((np.angle(p) for p in w0), key=lambda q: int((np.abs(np.angle(w0 * np.exp(-1j * q))) <= step * N).sum()))
                on = [a for a, p in zip(uniq, w0) if abs(np.angle(p * np.exp(-1j * best_phase))) <= step * N]
                if len(on) >= max(4, 0.4 * len(uniq)) and len(on) >= 0.2 * N:
                    uniq = on
                    gaps = [(uniq[(i + 1) % len(uniq)] - uniq[i]) % (2 * math.pi) for i in range(len(uniq))]
                    if max(gaps) < math.pi / 2:                                       # all the way round: fill in the regular angles another feature cut away
                        a0 = float(best_phase) / N
                        uniq = [a0 + 2 * math.pi * i / N for i in range(N)]
                        gaps = [2 * math.pi / N] * N
        big = int(np.argmax(gaps))
        typical = sorted(gaps)[len(gaps) // 2]
        full = gaps[big] <= max(ARC_STEP * 1.01, 1.5 * typical) and gaps[big] < math.pi / 2
        angles = uniq if full else uniq[big + 1:] + [a + 2 * math.pi for a in uniq[:big + 1]]
        if not full:
            angles = [a - 2 * math.pi if angles[0] >= 2 * math.pi - 1e-12 else a for a in angles]
            if len(angles) < 4:
                return []
        out, best = [], None
        slots = len(angles) if full else len(angles) - 1
        for k in sorted({int(slots * f) for f in (0.0, 0.27, 0.52, 0.77)}):
            k = min(k, slots - 1)
            a0, a1 = angles[k], angles[(k + 1) % len(angles)] + (2 * math.pi if full and k + 1 == len(angles) else 0.0)
            am = (a0 + a1) / 2
            ca, sa = math.cos(am), math.sin(am)
            d = -x * sa + y * ca                                                       # signed distance from the half plane
            front = x * ca + y * sa
            loops = section(R, np.where(d == 0, 1e-300, d), (np.where(front < 0, -rho, rho), z), max(self.tol, 1e-9 * rmax))
            for lp in loops:
                if max(p[0] for p in lp) <= 4 * self.tol:
                    continue
                pts = []
                for i in range(len(lp)):                                              # the plane cuts a solid on the axis on both sides: keep the half with r >= 0
                    a, b = lp[i], lp[(i + 1) % len(lp)]
                    if a[0] >= -self.tol:
                        pts.append((0.0 if a[0] <= 4 * self.tol else a[0], a[1]))
                    if (a[0] < -self.tol) != (b[0] < -self.tol):
                        s = a[0] / (a[0] - b[0]) if a[0] != b[0] else 0.0
                        pts.append((0.0, a[1] + (b[1] - a[1]) * s))
                pts = simplify(pts, self.tol)
                if len(pts) < 3:
                    continue
                if ring_area(pts) < 0:
                    pts = pts[::-1]
                ar = ring_area(pts)
                if ar > (4 * self.tol) ** 2 and (best is None or ar > best[0] * (1 + 1e-6)):
                    best = (ar, pts)
        if best is None:
            return []
        pts = best[1]
        try:
            fit, pts = self.read(pts, o, u, w, n, True)
        except (ValueError, ZeroDivisionError):
            return []
        if fit["count"] > MAX_OUTLINE:
            return []
        if full and "points" in fit and not fit["arcs"] and all(min(abs(a[0] - b[0]), abs(a[1] - b[1])) <= 2 * self.tol for a, b in zip(fit["points"], fit["points"][1:] + fit["points"][:1])):
            return []                                                                 # only plain steps: that is a stack of cylinders, whose radii and lengths can be edited one by one
        a0 = angles[0]
        ua = u * math.cos(a0) + w * math.sin(a0)
        inner, outer = (_spin(self.M, pts, [a - a0 for a in angles], full, o, ua, np.cross(n, ua), n, d) for d in (-SKIN, SKIN))
        if inner is None or outer is None:
            return []
        sweep = 2 * math.pi if full else angles[-1] - angles[0]
        c = Candidate("revolve", o, ua, n, pts, fit, 0.0, sweep, inner, outer, float(inner.volume()), "round about one axis")
        c.fitted = {**fit, "turn_segments": ROUND if self.surfaces else int(round(2 * math.pi / typical))}
        out.append(c)
        return out

    # -- how well one explains it
    def pieces(self, m: Any, thin: float = 0.0) -> tuple[list[Any], float]:
        """The connected parts of a difference that are thicker than rounding, and the volume of all of it that counts."""
        if m.is_empty():
            return [], 0.0
        out, vol = [], 0.0
        for c in m.decompose():
            v, a = float(c.volume()), float(c.surface_area())
            if v <= 0 or a <= 0:
                continue
            if 2 * v / a <= max(self.thin, thin):
                self.ignored["pieces"] += 1
                self.ignored["volume"] += v
                continue
            out.append(c)
            vol += v
        return out, vol

    def hollow(self, c: Candidate) -> bool:
        """Whether an extrusion holds the whole piece, and what it holds too much of lies clear of its outline everywhere: a cavity along it, not a corner it should not have."""
        if c.op != "extrude" or c.missing or not c.entering:
            return False
        v = np.cross(c.n, c.u)
        a = np.asarray(c.ring, dtype=float)
        d = np.roll(a, -1, axis=0) - a
        long2 = np.maximum((d * d).sum(axis=1), 1e-300)
        for m in c.entering:
            V = np.asarray(m.to_mesh64().vert_properties, dtype=float)[:, :3] - c.o
            for x in np.column_stack([V @ c.u, V @ v]):
                t = np.clip(((x - a) * d).sum(axis=1) / long2, 0.0, 1.0)
                if np.hypot(*(a + d * t[:, None] - x).T).min() <= 8 * max(self.tol, SKIN):
                    return False
        return True

    def enter(self, P: Any, forbidden: tuple[Any, bool]) -> Any:
        m, outside = forbidden
        return P - m if outside else P ^ m

    def solve(self, R: Region, forbidden: tuple[Any, bool], depth: int, role: str, path: str, choose: dict[str, int]) -> dict | None:
        """The best node for a required region, or None (with the reason recorded) when nothing explains it."""
        def give_up(reason: str) -> None:
            c = ((R.lo + R.hi) / 2).tolist()
            self.unsupported.append({"what": path, "role": role, "reason": reason, "volume": R.volume, "share": R.volume / self.total, "near": c})
        if self.ops >= MAX_OPS:
            self.limits.add("operations")
            give_up("the limit of %d operations was reached" % MAX_OPS)
            return None
        if depth > MAX_DEPTH:
            self.limits.add("depth")
            give_up("the limit of %d nested levels was reached" % MAX_DEPTH)
            return None
        if not self._tick():
            give_up("the time limit was reached before this piece was read")
            return None
        self.ops += 1
        if self.ops > self.bound:
            raise _TooLong()
        ranked: list[Candidate] = []
        floor = lambda c: 1.0 - c.volume / R.volume - c.thin * R.area / R.volume              # noqa: E731  (what it misses is at least the volume it lacks)
        for c in sorted(self.candidates(R), key=floor):
            if ranked and floor(c) > 0.15 + min(x.cost for x in ranked):
                break
            self.tried += 1
            snap = dict(self.ignored)
            miss, a = self.pieces(R.m - c.outer, c.thin)
            enter, b = self.pieces(self.enter(c.inner, forbidden), c.thin)
            self.ignored = snap                                                        # trials do not count, only what is kept
            c.missing, c.entering, c.cost = miss, enter, (a + b) / (R.volume + b)      # one minus the overlap ratio (IoU) with a region that just suits it
            ranked.append(c)
            if not self._tick():
                break
        if not ranked:
            give_up("no flat ends with an outline between them and no axis of revolution were found (a free-form, doubly curved or blended shape)")
            return None
        # a free-form outline in pieces, or a turn of less than a full circle, is easily found where there is none: it has to fit
        ranked = [c for c in ranked if (c.fitted["count"] <= MAX_OUTLINE or c.cost <= SAME_COST) and (c.op == "extrude" or c.z1 > 2 * math.pi - 1e-9 or c.cost <= 0.05)]
        if not ranked:
            give_up("only free-form outlines explain it")
            return None
        ranked.sort(key=lambda c: (c.cost, c.fitted["count"]))
        low = ranked[0].cost
        if low > MAX_ERROR[min(depth, 1)]:
            hollow = [c for c in ranked if self.hollow(c)]                             # a thin-walled section is mostly air: its outline is right however little of it is filled
            if hollow:
                ranked, low = hollow, hollow[0].cost
        if low > MAX_ERROR[min(depth, 1)] and not hollow:
            give_up("the best single extrusion or revolution explains only %.0f%% of it" % (max(0.0, 1 - low) * 100))
            return None
        # of equally good explanations the plainest first: fewest follow-up features, fewest outline segments, an extrusion before a revolution, along the axis the round features share, the shortest
        plain = lambda c: (len(c.missing) + len(c.entering), c.fitted["count"], c.op != "extrude", -c.axes, round((c.z1 - c.z0) / max(1e-300, 8 * self.tol)) if c.op == "extrude" else 0,
                           tuple(-round(float(x), 6) for x in np.abs(c.n)[::-1]))      # noqa: E731
        near = lambda x, y: abs(x - y) <= 1e-5 * max(abs(x), abs(y), 1.0)              # noqa: E731
        same = lambda c, d: (c.op == d.op and c.fitted["count"] == d.fitted["count"] and near(c.volume, d.volume) and near(c.z1 - c.z0, d.z1 - d.z0)            # noqa: E731
                             and (near(c.z0, d.z0) or abs(float(c.n @ d.n)) < 1 - 1e-8))        # turned copies of one primitive (a symmetric part) are one choice, not many
        options: list[Candidate] = []
        for c in sorted((c for c in ranked if c.cost <= low + SAME_COST), key=plain):
            if not any(same(c, d) for d in options):
                options.append(c)
        equal = len(options)
        if low > SAME_COST:                                                            # the smallest error now is not always the simplest tree: these are followed to the end as well
            simple = min((c for c in ranked if c.cost <= MAX_ERROR[1]), key=lambda c: (c.fitted["count"], c.cost), default=None)
            for c in ([simple] if simple else []) + ranked:
                if len(options) >= equal + LOOK_AHEAD[min(depth, 2)]:
                    break
                if c.cost <= MAX_ERROR[1] and not any(same(c, d) for d in options):
                    options.append(c)
            if low > MAX_ERROR[1]:                                                     # nothing comes close: a thin-walled section read as one outline with a cavity, against the walls one by one
                tube = next((c for c in ranked if c.cost > MAX_ERROR[1] and not any(same(c, d) for d in options) and self.hollow(c)), None)
                if tube is not None:
                    options.append(tube)
        forced = choose.get(path)
        if forced is not None and not 0 <= forced < len(options):
            raise _fail("recon.choice", "choose." + path, "0 to %d" % (len(options) - 1), forced, "Choose one of the alternatives listed for this feature")
        trials = [forced] if forced is not None else sorted([0, *range(equal, len(options))], key=lambda k: options[k].cost + 0.01 * options[k].fitted["count"])
        best = None
        outer_bound = self.bound
        for n, k in enumerate(trials):
            if best is not None and (time.monotonic() - self.started > LOOK_SHARE * (self.deadline - self.started) or best[0][0] == 0 and best[0][1] <= 1):
                break
            keep = (self.ops, set(self.limits), list(self.unsupported), dict(self.ignored))
            if best is not None and best[0][0] == 0:                                   # a tree that is already longer than a complete one is not followed further
                self.bound = min(outer_bound, self.ops - 1 + best[0][1])
            try:
                node = self.follow(options[k], R, forbidden, depth, role, path, choose)
            except _TooLong:
                self.ops, self.limits, self.unsupported, self.ignored = keep[0], keep[1], keep[2], keep[3]
                if best is None and k == trials[-1]:
                    self.bound = outer_bound
                    raise
                continue
            finally:
                self.bound = outer_bound
            left = sum(u["volume"] for u in self.unsupported[len(keep[2]):])
            score = (0 if left <= self.accept * self.total else round(left / self.total, 9), _weight(node), n)
            state = (self.ops, set(self.limits), list(self.unsupported), dict(self.ignored))
            if best is None or score < best[0]:
                best = (score, k, node, state)
            self.ops, self.limits, self.unsupported, self.ignored = keep[0], keep[1], keep[2], keep[3]
        if best is None:
            raise _TooLong()
        _, pick, node, state = best
        self.ops, self.limits, self.unsupported, self.ignored = state
        node["options"] = [{"index": i, "equal": i < equal, **c.reading()} for i, c in enumerate(options)]
        node["chosen"] = pick
        return node

    def follow(self, c: Candidate, R: Region, forbidden: tuple[Any, bool], depth: int, role: str, path: str, choose: dict[str, int]) -> dict:
        """The node for one primitive, with what it misses and what it wrongly enters solved in turn."""
        node: dict[str, Any] = {"path": path, "role": role, "candidate": c, "children": [], "cost": c.cost, "region": R, "forbidden": forbidden}
        miss, _ = self.pieces(R.m - c.outer, c.thin)
        enter, _ = self.pieces(self.enter(c.inner, forbidden), c.thin)
        from scipy.spatial import cKDTree
        corners = [self.corners, R.V]
        if c.op == "extrude":
            q = np.asarray(c.ring, dtype=float)
            flat = np.outer(q[:, 0], c.u) + np.outer(q[:, 1], np.cross(c.n, c.u))
            corners += [flat + c.n * c.z0, flat + c.n * c.z1]
        exact = cKDTree(np.concatenate(corners))
        order = lambda m: (-round(m.volume(), 6), tuple(round(x, 3) for x in m.bounding_box()))          # noqa: E731
        # what is missing is added, and may go anywhere this node may go; what is too much is cut, and the cut may go anywhere but into what this node has to make
        for kind, rest, limit in (("add", sorted(miss, key=order), forbidden), ("cut", sorted(enter, key=order), (R.m, False))):
            k = 0
            while rest:
                k += 1
                ch = self.solve(Region(rest.pop(0), exact, self.planes), limit, depth + 1, kind, "%s.%s%d" % (path, kind[0], k), choose)
                if ch is None:
                    continue
                node["children"].append(ch)
                for x in [ch, *ch.get("beside", [])]:
                    if rest:
                        rest = self.absorb(x, rest, limit, R)
        if role != "base":                                                            # what a tool lacks is a second tool of the same kind next to it: both stay out of the same region
            node["beside"] = [x for x in node["children"] if x["role"] == "add"]
            node["children"] = [x for x in node["children"] if x["role"] != "add"]
        lifted = []
        for ch in node["children"]:
            stack = [ch]
            while stack:
                y = stack.pop(0)
                y["role"] = ch["role"]
                stack += y.pop("beside", [])
                lifted.append(y)
        if role != "base":
            out = []
            for y in node["beside"]:
                out += [y, *y.pop("beside", [])]
            node["beside"] = out
        node["children"] = [x for x in lifted if x["role"] == "add"] + [x for x in lifted if x["role"] == "cut"]
        return node

    def absorb(self, node: dict, rest: list[Any], forbidden: tuple[Any, bool], R: Region) -> list[Any]:
        """A tool that could simply run on through empty space and make some of the other pieces as well does so: a hole on both sides of a slot is one hole."""
        c: Candidate = node["candidate"]
        if c.op != "extrude" or node["children"]:
            return rest
        u, v = c.u, np.cross(c.n, c.u)
        reach = []
        for m in rest:
            me = Region(m)
            h = me.V @ c.n
            reach.append((float(h.min()), float(h.max())))
        for z0, z1 in sorted({(min(c.z0, a), max(c.z1, b)) for a, b in reach} | {(min(c.z0, *(a for a, _ in reach)), max(c.z1, *(b for _, b in reach)))}, key=lambda z: z[0] - z[1]):
            inner, outer = (_prism(self.M, c.ring, z0, z1, np.zeros(3), u, v, c.n, d) for d in (-SKIN, SKIN))
            if inner is None or outer is None or self.pieces(self.enter(inner, forbidden))[0]:
                continue
            left = [m for m in rest if self.pieces(m - outer)[0]]
            if len(left) < len(rest):
                node["candidate"] = Candidate("extrude", c.o, c.u, c.n, c.ring, c.fitted, z0, z1, inner, outer, c.volume * (z1 - z0) / (c.z1 - c.z0), c.why + ", carried on through empty space")
                node["candidate"].cost = c.cost
                return left
        return rest


def _weight(node: dict) -> float:
    """How complicated a tree is: its features, and a little for the lines and arcs of their outlines."""
    c = node["candidate"]
    return round(1 + 0.04 * c.fitted["count"] + sum(_weight(x) for x in node["children"]) + sum(_weight(x) for x in node.get("beside", [])), 6)


# ----------------------------------------------------------------------------------------------------------------- the candidate as data
def _export(node: dict, S: Search, parent: dict | None, counter: dict[str, int], M) -> dict[str, Any]:
    c: Candidate = node["candidate"]
    role = node["role"]
    counter[role] = counter.get(role, 0) + 1
    name = "base" if role == "base" else "%s%d" % (role, counter[role])
    tol = S.tol
    out: dict[str, Any] = {"id": name, "path": node["path"], "role": role, "op": c.op}
    level = node["path"].count(".")                                                     # a tool inside a tool passes further than the tool it is in
    reach = max(1, level) * max(20 * tol, 0.02 * float(np.linalg.norm(node["region"].hi - node["region"].lo)))
    fit = c.fitted
    if c.op == "extrude":
        n, u, z0, z1, ring = c.n, c.u, c.z0, c.z1, fit
        if parent is not None and parent["op"] == "extrude" and abs(float(n @ parent["_n"])) > 1 - 1e-8:       # draw it in the parent's own sketch plane, so its ends can be tied to the parent's
            pn, pu, po = parent["_n"], parent["_u"], parent["_o"]
            v = np.cross(n, u)
            pv = np.cross(pn, pu)
            put = lambda p: (float((u * p[0] + v * p[1] - po) @ pu), float((u * p[0] + v * p[1] - po) @ pv))          # noqa: E731
            sgn = 1.0 if n @ pn > 0 else -1.0
            base = float(po @ pn)
            z0, z1 = (_near(z, parent["_ends"], 4 * tol) for z in sorted((sgn * z0 - base, sgn * z1 - base)))
            ring = _moved(fit, put, sgn < 0)
            n, u, o = pn, pu, po
            tied = True
        else:
            o = n * z0
            v = np.cross(n, u)
            # sketch axes along the part's own directions: those of the feature it belongs to, or for the base its longest straight side. Faces that belong together then get the same coordinates
            want = None
            if parent is not None:
                want = next((w for w in (parent["_n"], parent["_u"]) if np.linalg.norm(w - (w @ n) * n) > 1e-3), None)
            elif "points" in fit:
                m = len(fit["points"])
                straight = [i for i in range(m) if str(i) not in fit["arcs"]]
                if straight:
                    i = max(straight, key=lambda i: math.dist(fit["points"][i], fit["points"][(i + 1) % m]))
                    a, b = fit["points"][i], fit["points"][(i + 1) % m]
                    want = u * (b[0] - a[0]) + v * (b[1] - a[1])
            if want is not None:
                w = want - (want @ n) * n
                w = _snap(w / np.linalg.norm(w))
                cu, cv, w2 = u, v, np.cross(n, w)
                ring = _moved(fit, lambda p: (float((cu * p[0] + cv * p[1]) @ w), float((cu * p[0] + cv * p[1]) @ w2)), False)
                u = w
            else:
                ring = fit
            z0, z1 = 0.0, z1 - z0
            tied = False
        v = np.cross(n, u)
        sketch: dict[str, Any]
        dims: dict[str, float]
        rect = as_rectangle(ring, tol)
        if "circle" in ring:
            q = ring["circle"]
            sketch, dims = {"shape": "circle", "center": q["center"], "phase": q["phase"]}, {"radius": q["radius"]}
        elif rect is not None:
            ang, ctr, w, d = rect
            u = u * math.cos(ang) + v * math.sin(ang)
            u /= np.linalg.norm(u)
            sketch, dims = {"shape": "rectangle", "center": ctr}, {"width": w, "depth": d}
        else:
            sketch, dims = {"shape": "path", "outer": {"points": ring["points"], "arcs": ring["arcs"]}}, {}
        if role == "base":                                                              # the base sketch is drawn about its own centre
            shift = sketch.get("center") or [float(np.mean([p[0] for p in ring["points"]])), float(np.mean([p[1] for p in ring["points"]]))]
            shift = [round(x / S.grid) * S.grid for x in shift]
            o = o + u * shift[0] + np.cross(n, u) * shift[1]
            if sketch["shape"] == "path":
                sketch["outer"] = _moved({"points": ring["points"], "arcs": ring["arcs"]}, lambda p: (p[0] - shift[0], p[1] - shift[1]), False)
            else:
                sketch["center"] = [sketch["center"][0] - shift[0], sketch["center"][1] - shift[1]]
        ends, sides = [False, False], []
        if role != "base":
            ax, ay = u, np.cross(n, u)
            outline = {"points": _box(sketch["center"], dims), "arcs": {}} if sketch["shape"] == "rectangle" else sketch.get("outer")
            if outline:
                node["_at"], node["_true"] = o, c.inner
                sides = _open_sides(outline, c, node, S, M, reach, ax, ay, n, z0, z1)
        if role != "base":                                                              # may the tool pass beyond an end? only if the extra slice touches nothing it must not touch
            uu, vv = c.u, np.cross(c.n, c.u)
            flip = bool(parent is not None and tied and c.n @ n < 0)
            for k, (a, b) in enumerate(((c.z0 - reach, c.z0), (c.z1, c.z1 + reach))):
                slab = _prism(M, c.ring, a, b, np.zeros(3), uu, vv, c.n, -SKIN)
                if slab is not None and S.pieces(S.enter(slab, node["forbidden"]))[1] <= EXACT_COST * S.total:
                    ends[1 - k if flip else k] = True
        out.update({"frame": {"origin": o.tolist(), "u": u.tolist(), "v": np.cross(n, u).tolist(), "n": n.tolist()}, "sketch": sketch, "dims": {**dims, "height": z1 - z0}, "start": z0,
                    "tied": tied, "passes": ends, "open": sides, "overshoot": reach / max(1, level), "segments": int(fit["segments"]) or None})
        me = {"op": "extrude", "_n": n, "_u": u if not tied else parent["_u"], "_o": o if not tied else parent["_o"], "_ends": [z0, z1]}
        if tied:
            parent["_ends"] += [z0, z1]                                                 # the ends of earlier features are known levels for the later ones
    else:
        ring = {"points": fit["points"], "arcs": fit["arcs"]} if "points" in fit else _halves(fit)
        angle = math.degrees(c.z1)
        caps = [False, False]
        if role != "base":
            ring, caps = _open_ends(ring, c, node, S, M, reach)
        out.update({"frame": {"origin": c.o.tolist(), "u": c.u.tolist(), "v": np.cross(c.n, c.u).tolist(), "n": c.n.tolist()}, "sketch": {"shape": "path", "outer": ring}, "dims": {"angle": min(360.0, angle)},
                    "start": 0.0, "tied": False, "passes": caps, "segments": int(fit["segments"]) or None, "turn_segments": int(fit.get("turn_segments") or 0) or None})
        me = {"op": "revolve", "_n": c.n, "_u": c.u, "_o": c.o}
    out["sketch"]["grid"] = S.grid
    out["evidence"] = {"error_share": c.cost, "why": c.why, "volume": c.volume, "sagitta": fit["sagitta"],
                       "round_note": ("read as round from %d chords; a regular polygon with that many sides looks the same on a mesh" % fit["segments"]) if fit["segments"] else None}
    out["alternatives"] = [x for x in node["options"] if x["equal"] or x["index"] == node["chosen"]] if sum(x["equal"] for x in node["options"]) > 1 else []
    out["options"] = node["options"]
    out["chosen"] = node["chosen"]
    out["children"] = [_export(ch, S, me, counter, M) for ch in node["children"]]
    return out


def _box(c: list[float], d: dict[str, float]) -> list[list[float]]:
    w, h = d["width"] / 2, d["depth"] / 2
    return [[c[0] - w, c[1] - h], [c[0] + w, c[1] - h], [c[0] + w, c[1] + h], [c[0] - w, c[1] + h]]


def _near(z: float, known: list[float], tol: float) -> float:
    best = min(known, key=lambda k: abs(k - z), default=None)
    return best if best is not None and abs(best - z) <= tol else z


def _moved(ring: dict, put: Callable, mirrored: bool) -> dict:
    if "circle" in ring:
        q = ring["circle"]
        c = put(q["center"])
        e = put((q["center"][0] + q["radius"] * math.cos(q["phase"]), q["center"][1] + q["radius"] * math.sin(q["phase"])))
        return {**ring, "circle": {"center": list(c), "radius": q["radius"], "phase": math.atan2(e[1] - c[1], e[0] - c[0])}}
    pts = [list(put(p)) for p in ring["points"]]
    arcs = {k: {**a, "center": list(put(a["center"])), "ccw": a["ccw"] != mirrored} for k, a in ring["arcs"].items()}
    for k, a in ring["arcs"].items():
        if a.get("phase") is not None:
            e, c = put((a["center"][0] + math.cos(a["phase"]), a["center"][1] + math.sin(a["phase"]))), arcs[k]["center"]
            arcs[k]["phase"] = math.atan2(e[1] - c[1], e[0] - c[0])
    out = {**ring, "points": pts, "arcs": arcs}
    if mirrored:                                                                        # keep outlines counter-clockwise
        n = len(pts)
        out["points"] = pts[::-1]
        out["arcs"] = {str((n - 2 - int(k)) % n): {**a, "ccw": not a["ccw"]} for k, a in arcs.items()}
    return out


def _halves(fit: dict) -> dict:
    """A whole circle as two arcs (a ring that is revolved has to have corners)."""
    q = fit["circle"]
    (x, y), r, a = q["center"], q["radius"], q["phase"]
    p = [x + r * math.cos(a), y + r * math.sin(a)]
    half = {"center": [x, y], "ccw": True, "segments": int(fit["segments"])}
    return {"points": [p, [2 * x - p[0], 2 * y - p[1]]], "arcs": {"0": half, "1": dict(half)}}


def _open_sides(ring: dict, c: Candidate, node: dict, S: Search, M, reach: float, u, v, n, z0: float, z1: float) -> list[int]:
    """The sides of a tool's outline that are no wall of the feature: beyond them the tool touches nothing it must not touch, so it may pass them (a notch in an edge is open to the outside; the
    round side of a keyway is only where the shaft ended). Each side is tried on its own and then all of them together."""
    from .modeller.errors import ModellerError
    from .modeller.feature import carried_on
    pts = ring.get("points") or []
    if len(pts) < 3:
        return []

    def free(sides: list[int]) -> bool:
        try:
            r = carried_on({"points": pts, "arcs": ring["arcs"]}, sides, reach)
        except ModellerError:
            return False
        p = _flatten(r)
        if ring_area(p) <= 0 or len(M.CrossSection([np.asarray(p)], M.FillRule.Positive).to_polygons()) != 1:
            return False
        s = _prism(M, p, z0, z1, node["_at"], u, v, n, -SKIN)
        return s is not None and S.pieces(S.enter(s, node["forbidden"]))[1] <= EXACT_COST * S.total and not S.pieces(node["_true"] - _prism(M, p, z0, z1, node["_at"], u, v, n, SKIN))[0]
    good = [i for i in range(len(pts)) if free([i])]
    while good and not free(good):
        good.pop()
    return good


def _flatten(ring: dict) -> list[tuple[float, float]]:
    """The corners of an outline with its arcs sampled the way the solid will be."""
    out = []
    n = len(ring["points"])
    for i, p in enumerate(ring["points"]):
        out.append((p[0], p[1]))
        a = ring["arcs"].get(str(i))
        if a:
            q, (cx, cy) = ring["points"][(i + 1) % n], a["center"]
            t0, t1, r = math.atan2(p[1] - cy, p[0] - cx), math.atan2(q[1] - cy, q[0] - cx), math.dist(p, a["center"])
            sweep = (t1 - t0) % (2 * math.pi) if a["ccw"] else -((t0 - t1) % (2 * math.pi))
            lo, hi = (t0, t0 + sweep) if sweep > 0 else (t0 + sweep, t0)
            ts = _sampled(lo, hi, a.get("segments") or 96, a.get("phase"))[1:-1]
            out += [(cx + r * math.cos(t), cy + r * math.sin(t)) for t in (ts if sweep > 0 else ts[::-1])]
    return out


def _open_ends(ring: dict, c: Candidate, node: dict, S: Search, M, reach: float) -> tuple[dict, list[bool]]:
    """A turned tool whose flat end lies on the surface it opens through is carried on past it, where that touches nothing it must not touch. The wall next to that end is simply made longer
    (a cone stays the same cone), so no corner of the tool is left lying in the surface."""
    pts, arcs = [list(p) for p in ring["points"]], dict(ring["arcs"])
    done = [False, False]
    if c.z1 < 2 * math.pi - 1e-9:
        return ring, done
    v = np.cross(c.n, c.u)
    m = max(12, int(c.fitted.get("turn_segments") or 48))
    for k, pickz in enumerate((min, max)):
        zs = pickz(p[1] for p in pts)
        n = len(pts)
        i = next((i for i in range(n) if str(i) not in arcs and abs(pts[i][1] - zs) <= S.tol and abs(pts[(i + 1) % n][1] - zs) <= S.tol), None)
        if i is None or min(pts[i][0], pts[(i + 1) % n][0]) > 4 * S.tol:
            continue
        j = (i + 1) % n
        rim, axis = (i, j) if pts[i][0] > pts[j][0] else (j, i)                        # the corner on the rim and the one on the axis
        wall = (rim - 1) % n if rim == i else rim                                      # the segment that comes up to the rim
        far = pts[(rim - 1) % n] if rim == i else pts[(rim + 1) % n]
        z2 = zs + (reach if k else -reach)
        r1 = pts[rim][0]
        if str(wall) in arcs:                                                          # a round wall: carry on along its circle
            q = arcs[str(wall)]["center"]
            rr = math.dist(q, pts[rim])
            dz = z2 - q[1]
            side = 1.0 if pts[rim][0] >= q[0] else -1.0
            r2 = q[0] + side * math.sqrt(rr * rr - dz * dz) if abs(dz) < 0.98 * rr and (pts[rim][1] - q[1]) * (dz) >= 0 else None
        else:
            dz0 = zs - far[1]
            slope = (r1 - far[0]) / dz0 if abs(dz0) > S.tol else None
            r2 = r1 + slope * (z2 - zs) if slope is not None and abs(slope) <= 8 else None
        if r2 is None or r2 <= 4 * S.tol:
            continue
        rad = max(r1, r2)
        disc = _prism(M, [(rad * math.cos(2 * math.pi * t / m), rad * math.sin(2 * math.pi * t / m)) for t in range(m)], min(zs, z2), max(zs, z2), c.o, c.u, v, c.n, -SKIN)
        if disc is None or S.pieces(S.enter(disc, node["forbidden"]))[1] > EXACT_COST * S.total:
            continue
        pts[rim] = [r2, z2]
        pts[axis] = [pts[axis][0], z2]
        done[k] = True
    return {"points": pts, "arcs": arcs}, done


def _align(m: Any, grid: float) -> tuple[Any, tuple[np.ndarray, np.ndarray]]:
    """The solid turned so that its largest flat face and longest edge lie along the axes, with coordinates that differ only by rounding made equal, and the way back (rotation, offset).

    A part that lies askew in space has flat faces whose corners agree only to the last digits. In its own axes, one face is one number, and features that share a face share it exactly."""
    M = _manifold3d()
    R = Region(m)
    ds = directions(R)
    n = ds[0]
    rest = [d - (d @ n) * n for d in ds[1:]]
    u = next((d / np.linalg.norm(d) for d in rest if np.linalg.norm(d) > 0.999), None)
    if u is None:
        u, _ = basis(n)
    Q = np.column_stack([u, np.cross(n, u), n])
    if np.abs(Q - np.round(Q)).max() < 1e-12:                                         # already along the axes: keep the part's own orientation
        Q = np.eye(3)
    V = R.V @ Q
    for a in range(3):
        o = np.argsort(V[:, a], kind="stable")
        x = V[o, a]
        group = np.concatenate([[0], np.cumsum(np.diff(x) > 2 * SKIN * 1e-2)])
        mean = np.bincount(group, x) / np.bincount(group)
        first = x[np.concatenate([[True], np.diff(group) > 0])]
        last = x[np.concatenate([np.diff(group) > 0, [True]])]
        V[o, a] = np.where((last - first)[group] <= 2 * SKIN * 1e-1, np.round(mean[group] / grid) * grid, x)
    s = M.Manifold(M.Mesh64(vert_properties=np.ascontiguousarray(V, dtype=np.float64), tri_verts=np.ascontiguousarray(R.T, dtype=np.uint64)))
    if s.status() != M.Error.NoError or abs(s.volume() - R.volume) > 1e-6 * R.volume or len(s.decompose()) != 1:
        return m, (np.eye(3), np.zeros(3))
    return s, (Q, np.zeros(3))


def _turned(node: dict, back: tuple[np.ndarray, np.ndarray]) -> dict:
    Q, o = back
    f = node["frame"]
    fr = {"origin": (Q @ np.asarray(f["origin"]) + o).tolist(), **{k: (Q @ np.asarray(f[k])).tolist() for k in ("u", "v", "n")}}
    return {**node, "frame": fr, "children": [_turned(c, back) for c in node["children"]]}


def _scaled(node: dict, f: float) -> dict:
    """The exported tree at the input's own size."""
    pair = lambda p: [p[0] * f, p[1] * f]                                             # noqa: E731
    sk = dict(node["sketch"])
    sk["grid"] = sk["grid"] * f
    if "center" in sk:
        sk["center"] = pair(sk["center"])
    if "outer" in sk:
        sk["outer"] = {"points": [pair(p) for p in sk["outer"]["points"]], "arcs": {i: {**a, "center": pair(a["center"])} for i, a in sk["outer"]["arcs"].items()}}
    ev = {**node["evidence"], "volume": node["evidence"]["volume"] * f ** 3, "sagitta": node["evidence"]["sagitta"] * f}
    return {**node, "sketch": sk, "start": node["start"] * f, "overshoot": node["overshoot"] * f if node.get("overshoot") else None, "dims": {n: (v if n == "angle" else v * f) for n, v in node["dims"].items()}, "evidence": ev,
            "frame": {**node["frame"], "origin": [c * f for c in node["frame"]["origin"]]}, "children": [_scaled(c, f) for c in node["children"]]}


def _worded(node: dict, unit: str, f: float, Q: np.ndarray) -> dict:
    """The tree with its alternatives in words: their lengths in the input's unit, their directions in the input's axes."""
    def text(o: dict) -> dict:
        n = Q @ np.asarray(o["along"])
        n = n if n[int(np.argmax(np.abs(n)))] > 0 else -n
        k = int(np.argmax(np.abs(n)))
        along = "xyz"[k] if abs(n[k]) > 1 - 1e-9 else "(" + ", ".join("%.3g" % (x + 0.0) for x in n) + ")"
        what = "a circle" if o["outline"] is None else "an outline of %d sides" % o["outline"]
        said = "%s extruded %.6g %s along %s" % (what, o["length"] * f, unit, along) if o["op"] == "extrude" else "%s turned about an axis along %s" % (what, along)
        return {"index": o["index"], "text": said[0].upper() + said[1:], "equal": o["equal"]}
    return {**node, "options": [text(o) for o in node["options"]], "alternatives": [text(o) for o in node["alternatives"]], "children": [_worded(c, unit, f, Q) for c in node["children"]]}


def count_nodes(node: dict) -> int:
    return 1 + sum(count_nodes(c) for c in node["children"])


def walk(node: dict, parent: dict | None = None):
    yield node, parent
    for c in node["children"]:
        yield from walk(c, node)


def load_solid(vertices: Any, faces: Any, tol: float | None = None) -> tuple[Any, np.ndarray, np.ndarray, float]:
    """The input as one closed solid (or a refusal that says what is wrong with it), its welded triangles and its diagonal."""
    M = _manifold3d()
    v, t = np.asarray(vertices, dtype=float), np.asarray(faces, dtype=np.int64)
    if len(t) > MAX_TRIANGLES:
        raise _fail("recon.input_size", "faces", "at most %d triangles for a feature tree" % MAX_TRIANGLES, len(t), "Simplify the mesh, or use fewer segments for its curves")
    diag = float(np.linalg.norm(v.max(axis=0) - v.min(axis=0)))
    if diag <= 0:
        raise _fail("recon.degenerate", "source", "a solid with an extent", 0.0, "The input has no extent")
    v, t = weld(v, t, 1e-7 * diag if tol is None else tol)
    m = M.Manifold(M.Mesh64(vert_properties=np.ascontiguousarray(v, dtype=np.float64), tri_verts=np.ascontiguousarray(t, dtype=np.uint64)))
    if m.status() != M.Error.NoError or m.is_empty():
        raise _fail("recon.not_solid", "source", "a closed, manifold solid", str(m.status()).split(".")[-1], "Repair the mesh first: every edge must be shared by exactly two faces")
    if m.volume() < 0:
        t = t[:, ::-1]
        m = M.Manifold(M.Mesh64(vert_properties=np.ascontiguousarray(v, dtype=np.float64), tri_verts=np.ascontiguousarray(t, dtype=np.uint64)))
    if m.volume() <= 1e-12 * diag ** 3:
        raise _fail("recon.degenerate", "source", "a solid with a volume", float(m.volume()), "The input encloses no volume")
    return m, v, t, diag


def analyze_solid(vertices: Any, faces: Any, *, unit: str, tolerance: float | None = None, time_budget: float = 30.0, cancel: Callable[[], bool] | None = None,
                  choose: dict[str, int] | None = None, origin: str = "closed mesh", surfaces: list[dict] | None = None, deviation: float = 0.0) -> dict[str, Any]:
    """The report for a solid in the model's unit: the ``feature_tree`` candidate (or None), what no feature explains, the limits that were hit and the evidence."""
    t0 = time.monotonic()
    M = _manifold3d()
    m, v, t, true_diag = load_solid(vertices, faces)
    k = 2.0 ** round(math.log2(WORK_SIZE / true_diag))                                                          # the 2D kernel works with a fixed number of decimals: every input is read at the same size, whatever its unit
    m = m.scale((k, k, k))
    diag = true_diag * k
    S = Search(M, tol=2e-6 * diag, thin=1e-5 * diag, deadline=t0 + float(time_budget), cancel=cancel)
    S.total = float(m.volume())
    choose = dict(choose or {})
    roots = []
    parts = m.decompose()
    if len(parts) > 1:
        S.unsupported.append({"what": "input", "role": "base", "reason": "the input is %d separate solids; only the largest was read" % len(parts), "volume": 0.0, "share": 0.0, "near": None})
        parts.sort(key=lambda x: -x.volume())
        for extra in parts[1:]:
            S.unsupported.append({"what": "separate solid", "role": "base", "reason": "a second solid in the same input; recover it on its own", "volume": float(extra.volume()),
                                  "share": float(extra.volume()) / S.total, "near": None})
    S.grid = 2.0 ** (math.floor(math.log2(diag)) - 36)
    turn, back = _align(parts[0], S.grid)
    parts[0] = turn
    first = Region(turn)
    S.planes = [np.unique(np.round(first.V[first.T[np.abs(first.N[:, a]) > 1 - 1e-9].reshape(-1), a] / S.grid) * S.grid) for a in range(3)]
    S.corners = np.asarray(parts[0].to_mesh64().vert_properties, dtype=float)[:, :3]
    if surfaces:                                                                       # the source's true surfaces, brought to where the search works
        Q = back[0]
        S.surfaces = [{**f, "o": (np.asarray(f["o"], dtype=float) * k) @ Q, "a": _snap(np.asarray(f["a"], dtype=float) @ Q), **{x: f[x] * k for x in ("r", "R") if x in f}} for f in surfaces]
        S.slack = max(1.5 * deviation * k, 10 * S.tol)
        S.thin = max(S.thin, 2.5 * deviation * k)
    root = S.solve(Region(parts[0]), (parts[0], True), 0, "base", "b", choose)
    candidate = None
    if root is not None:
        roots.append(root)
        tree = _scaled(_turned(_export(root, S, None, {}, M), back), 1.0 / k)
        tree = _worded(tree, unit, 1.0 / k, back[0])
        nodes = [n for n, _ in walk(tree)]
        candidate = {"state": "candidate", "unit": unit, "kind": "feature_tree", "closed_input": True, "root": tree, "features": len(nodes),
                     "ambiguous": [{"id": n["id"], "path": n["path"], "alternatives": n["alternatives"], "chosen": n["chosen"]} for n in nodes if n["alternatives"]]}
    for x in S.unsupported:
        x["volume"] /= k ** 3
        x["near"] = [float(c) / k for c in back[0] @ np.asarray(x["near"]) + back[1]] if x["near"] else None
    total, diag = S.total / k ** 3, true_diag
    left = sum(x["volume"] for x in S.unsupported)
    return {"schema": SCHEMA, "unit": unit, "tolerance": float(tolerance) if tolerance is not None else 0.002 * diag, "tolerance_source": "caller" if tolerance is not None else "0.2% of the bounding diagonal",
            "state": "observed", "seed": 0, "planes": [], "cylinders": [], "associations": [], "not_merged": [],
            "input": {"points": int(len(v)), "triangles": int(len(t)), "normals": "from the faces", "normals_oriented": True, "closed_mesh": True, "bbox_min": v.min(axis=0).tolist(), "bbox_max": v.max(axis=0).tolist(),
                      "diagonal": diag, "volume": total, "origin": origin},
            "unexplained_points": 0, "unexplained_fraction": left / total,
            "candidate": candidate, "unsupported": S.unsupported, "diagnostics": [], "limits_hit": sorted(S.limits),
            "search": {"operations": S.ops, "primitives_tried": S.tried, "ignored_pieces": S.ignored["pieces"], "ignored_volume": S.ignored["volume"] / k ** 3, "ignored_below": S.thin / k},
            "seconds": round(time.monotonic() - t0, 4),
            "scope": "Solids made of extrusions (outlines of lines and arcs) and revolutions, added and cut away, to %d levels and %d operations. Lofts, sweeps, blends and free-form surfaces are listed as "
                     "unsupported. The tree is one construction of this shape, not evidence of the original design history." % (MAX_DEPTH, MAX_OPS)}
