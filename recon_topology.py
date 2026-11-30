"""Semantic-topological reconstruction: from the wall lines a reconstruction found to a consistent wall graph, closed rooms and an honest list of what is *not* known.

``reconstruct.py`` recovers walls (centre line, thickness, openings, confidence) and raster spaces from a drawing. What it cannot promise is that the walls *connect*: ends stop
a few millimetres short of the wall they should meet, one wall is drawn twice, a room is open at a doorway-wide gap. This module takes that plan (millimetres) and does only
what can be defended:

1. **Normalise** — near-axis walls become exactly axis-aligned (about their midpoint); parallel walls within ``snap_mm`` of each other share one line; collinear walls that overlap or
   nearly touch are merged into one (their openings follow).
2. **Join** — a wall end that falls short of (or runs past) another wall's centre line by at most ``max_move_mm`` is moved *along its own direction* onto that line (corner, T). A wall
   never changes direction, and nothing moves further than ``max_move_mm``; what cannot be joined within that bound is *reported*, not forced.
3. **Rooms** — the centre lines form a planar graph (T junctions and crossings split the walls); its bounded faces are the rooms that the walls *as drawn* enclose.
4. **Closures** — for a wall end that is still free, candidate closing walls are proposed (run on to the wall it points at, or join the nearest free end), never longer than
   ``closure_gap_mm``. Nothing is invented: a closure is an *inferred* wall, shown separately with its cost and the room it would close, and it becomes part of the plan only when its
   id is listed in ``accept``.
5. **Selection** — which closures to propose is a small optimisation (close as many rooms as possible with as little invented wall as possible). It is solved *exactly* by
   enumeration while there are at most ``exhaustive_limit`` candidates, else by a deterministic greedy rule that says it is not guaranteed optimal. No MILP solver is used: the
   candidate sets this problem produces (free wall ends of one drawing) are small enough for exact enumeration, and a solver would add a dependency without adding a better answer.

Every wall and room carries a ``state``: ``observed`` (as found), ``reconstructed`` (found, then adjusted by a bounded, recorded change), ``inferred`` (not in the drawing; accepted
by a person) or ``unresolved`` (an end that meets nothing). Output feeds ``reconstruct__build`` unchanged: the state travels in ``evidence.topology``.
"""
from __future__ import annotations

import copy
import itertools
import math
from typing import Any, Mapping, Sequence

from ..tools.errors import BadRequest
from .opgraph import diag

DEFAULTS = {"snap_mm": 50.0, "max_move_mm": 150.0, "closure_gap_mm": 1200.0, "angle_tol_deg": 1.5, "min_room_m2": 0.5, "exhaustive_limit": 12, "max_evals": 5000,
            "room_value_mm": 3000.0, "wall_cost_mm": 200.0, "parallel_deg": 5.0}
LIMITS = {"snap_mm": (0.1, 500.0), "max_move_mm": (0.1, 1000.0), "closure_gap_mm": (1.0, 5000.0), "angle_tol_deg": (0.0, 10.0), "min_room_m2": (0.0, 1000.0),
          "exhaustive_limit": (0, 16), "max_evals": (1, 100000), "room_value_mm": (1.0, 1e6), "wall_cost_mm": (0.0, 1e5), "parallel_deg": (0.5, 30.0)}
MAX_WALLS = 600
MIN_CLOSURE = 50.0                # mm: the shortest wall a reconstruction can build
BUDGET = 3e7                      # (graph cells) a selection may spend before it falls back to the greedy rule
EPS = 1e-6
JUSTIFICATION = ("MILP not used: the closure candidates of one drawing are few (free wall ends), enumeration is exact up to exhaustive_limit candidates and needs no solver dependency; "
                 "beyond that limit a deterministic greedy rule is used and the result is reported as not guaranteed optimal.")

Pt = tuple[float, float]


# ----------------------------------------------------------------------------------------------------------------------- small geometry
def _sub(a: Pt, b: Pt) -> Pt:
    return (a[0] - b[0], a[1] - b[1])


def _dot(a: Pt, b: Pt) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _cross(a: Pt, b: Pt) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _len(a: Pt) -> float:
    return math.hypot(a[0], a[1])


def _unit(a: Pt) -> Pt:
    n = _len(a)
    return (a[0] / n, a[1] / n)


def _opts(user: Mapping[str, Any] | None) -> dict[str, float]:
    o = dict(DEFAULTS)
    for k, v in (user or {}).items():
        if k not in DEFAULTS:
            raise BadRequest(f"Unknown topology option '{k}'", hint="options are " + ", ".join(DEFAULTS))
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise BadRequest(f"topology option {k} must be a finite number")
        lo, hi = LIMITS[k]
        if not lo <= v <= hi:
            raise BadRequest(f"topology option {k} must be between {lo} and {hi}")
        o[k] = float(v)
    if o["snap_mm"] > o["max_move_mm"]:
        raise BadRequest("snap_mm cannot exceed max_move_mm")
    return o


class _W:
    """A wall being worked on: centre line a→b in mm, its history, and where it came from."""

    def __init__(self, raw: Mapping[str, Any]):
        self.id = str(raw["id"])
        self.a: Pt = (float(raw["start"][0]), float(raw["start"][1]))
        self.b: Pt = (float(raw["end"][0]), float(raw["end"][1]))
        self.a0, self.b0 = self.a, self.b
        self.t = float(raw["thickness_mm"])
        self.conf = float(raw.get("confidence", 0.0))
        self.openings = [dict(o) for o in raw.get("openings") or []]
        u = _unit(_sub(self.b, self.a)) if _len(_sub(self.b, self.a)) > 0 else (1.0, 0.0)
        for o in self.openings:                                          # an opening keeps its place in the world while the wall's ends move
            if isinstance(o.get("offset_mm"), (int, float)):
                o["_c"] = (self.a[0] + u[0] * o["offset_mm"], self.a[1] + u[1] * o["offset_mm"])
        self.evidence = copy.deepcopy(raw.get("evidence") or {})
        self.changes: list[dict[str, Any]] = []
        self.merged_from: list[str] = []
        self.state = "observed"
        self.inferred = False

    @property
    def length(self) -> float:
        return _len(_sub(self.b, self.a))

    @property
    def dir(self) -> Pt:
        return _unit(_sub(self.b, self.a))

    def change(self, kind: str, **extra: Any) -> None:
        self.changes.append({"change": kind, **extra})
        self.state = "reconstructed"

    def moved(self) -> float:
        return max(_len(_sub(self.a, self.a0)), _len(_sub(self.b, self.b0)))


# ----------------------------------------------------------------------------------------------------------------------- 1. normalise
def _axis_snap(ws: list[_W], tol: float, d: list[dict[str, Any]]) -> None:
    for w in ws:
        u = w.dir
        for axis, ok in (("horizontal", abs(u[1]) <= math.sin(tol) and abs(u[0]) > 0.5), ("vertical", abs(u[0]) <= math.sin(tol) and abs(u[1]) > 0.5)):
            if not ok:
                continue
            m = ((w.a[0] + w.b[0]) / 2, (w.a[1] + w.b[1]) / 2)
            h = w.length / 2
            sgn = 1.0 if (u[0] > 0 if axis == "horizontal" else u[1] > 0) else -1.0
            na = (m[0] - sgn * h, m[1]) if axis == "horizontal" else (m[0], m[1] - sgn * h)
            nb = (m[0] + sgn * h, m[1]) if axis == "horizontal" else (m[0], m[1] + sgn * h)
            if _len(_sub(na, w.a)) > EPS or _len(_sub(nb, w.b)) > EPS:
                w.a, w.b = na, nb
                w.change("axis_aligned", axis=axis, rotated_deg=round(math.degrees(math.asin(min(1.0, abs(u[1] if axis == "horizontal" else u[0])))), 4))


def _grid(ws: list[_W], snap: float) -> None:
    """Axis-aligned walls whose lines are within ``snap`` of each other share one line (the mean of the cluster)."""
    for axis in (0, 1):                                                    # axis 0: vertical walls (constant x); 1: horizontal walls (constant y)
        mine = sorted((w for w in ws if abs(w.a[axis] - w.b[axis]) <= EPS and abs(w.a[1 - axis] - w.b[1 - axis]) > EPS), key=lambda w: (w.a[axis], w.id))
        cluster: list[_W] = []
        groups: list[list[_W]] = []
        for w in mine:
            if cluster and w.a[axis] - cluster[-1].a[axis] > snap:
                groups.append(cluster)
                cluster = []
            cluster.append(w)
        if cluster:
            groups.append(cluster)
        for g in groups:
            if len(g) < 2:
                continue
            c = sum(w.a[axis] for w in g) / len(g)
            for w in g:
                if abs(w.a[axis] - c) > EPS:
                    na = (c, w.a[1]) if axis == 0 else (w.a[0], c)
                    nb = (c, w.b[1]) if axis == 0 else (w.b[0], c)
                    shift = abs(w.a[axis] - c)
                    w.a, w.b = na, nb
                    w.change("shared_line", shifted_mm=round(shift, 4))


def _merge(ws: list[_W], o: Mapping[str, float], d: list[dict[str, Any]]) -> list[_W]:
    """Collinear walls that overlap or nearly touch become one wall."""
    par = math.radians(o["parallel_deg"])
    changed = True
    passes = 0
    while changed and passes < 50:
        changed, passes = False, passes + 1
        for i in range(len(ws)):
            for j in range(i + 1, len(ws)):
                p, q = ws[i], ws[j]
                if abs(_cross(p.dir, q.dir)) > math.sin(par):
                    continue
                n = (-p.dir[1], p.dir[0])
                off = max(abs(_dot(_sub(q.a, p.a), n)), abs(_dot(_sub(q.b, p.a), n)))
                if off > o["snap_mm"] or abs(p.t - q.t) > max(p.t, q.t) * 0.5:
                    continue
                s = [0.0, p.length, _dot(_sub(q.a, p.a), p.dir), _dot(_sub(q.b, p.a), p.dir)]
                lo_q, hi_q = sorted(s[2:])
                if lo_q - p.length > o["snap_mm"] or -hi_q > o["snap_mm"]:
                    continue                                                # a real gap: two walls (an opening or a break), not one
                lo, hi = min(0.0, lo_q), max(p.length, hi_q)
                new_a = (p.a[0] + p.dir[0] * lo, p.a[1] + p.dir[1] * lo)
                new_b = (p.a[0] + p.dir[0] * hi, p.a[1] + p.dir[1] * hi)
                keep, drop = (p, q) if (p.id, 0) <= (q.id, 0) else (q, p)
                keep.a, keep.b = new_a, new_b
                keep.openings = keep.openings + drop.openings
                keep.t = max(p.t, q.t)
                keep.conf = max(p.conf, q.conf)
                keep.merged_from = sorted({*keep.merged_from, drop.id, *drop.merged_from})
                keep.change("merged", with_wall=drop.id, offset_mm=round(off, 4))
                ws[:] = [w for w in ws if w is not drop]
                changed = True
                break
            if changed:
                break
    return ws


# ----------------------------------------------------------------------------------------------------------------------- 2. join
def _line_hit(p: Pt, d: Pt, other: _W) -> tuple[float, float] | None:
    """Where the line p + t·d meets ``other``'s centre line: (t, s) with s the distance along ``other`` from its start; None when (nearly) parallel."""
    e = other.dir
    den = _cross(d, e)
    if abs(den) < 1e-9:
        return None
    r = _sub(other.a, p)
    t = _cross(r, e) / den
    s = _cross(r, d) / den
    return t, s


def _join(ws: list[_W], o: Mapping[str, float], junctions: list[dict[str, Any]], diags: list[dict[str, Any]]) -> None:
    par = math.sin(math.radians(o["parallel_deg"]))
    snap, mx = o["snap_mm"], o["max_move_mm"]
    for w in sorted(ws, key=lambda x: x.id):
        for end in ("a", "b"):
            p = getattr(w, end)
            d = w.dir if end == "b" else (-w.dir[0], -w.dir[1])           # outward from the wall at this end
            best = None
            for v in ws:
                if v is w:
                    continue
                if abs(_cross(w.dir, v.dir)) <= par:
                    continue
                hit = _line_hit(p, d, v)
                if hit is None:
                    continue
                t, s = hit
                if abs(t) > mx or s < -snap or s > v.length + snap:
                    continue
                key = (abs(t), v.id)
                if best is None or key < best[0]:
                    best = (key, t, s, v)
            if best is None:
                continue
            _, t, s, v = best
            q = (p[0] + d[0] * t, p[1] + d[1] * t)
            kind = "L" if (s <= snap or s >= v.length - snap) else "T"
            if abs(t) > EPS:
                setattr(w, end, q)
                w.change("joined", end=end, to=v.id, moved_mm=round(abs(t), 4), junction=kind)
            junctions.append({"kind": kind, "at": [round(q[0], 3), round(q[1], 3)], "walls": sorted([w.id, v.id]), "moved_mm": round(abs(t), 4)})


# ----------------------------------------------------------------------------------------------------------------------- 3. graph and faces
def _seg_cross(p: Pt, q: Pt, r: Pt, s: Pt) -> Pt | None:
    """Proper interior intersection of segments pq and rs (not at any end), or None."""
    d1, d2 = _sub(q, p), _sub(s, r)
    den = _cross(d1, d2)
    if abs(den) < 1e-12:
        return None
    t = _cross(_sub(r, p), d2) / den
    u = _cross(_sub(r, p), d1) / den
    lp, lr = _len(d1), _len(d2)
    if EPS < t * lp < lp - EPS and EPS < u * lr < lr - EPS:
        return (p[0] + d1[0] * t, p[1] + d1[1] * t)
    return None


def _key(p: Pt) -> tuple[int, int]:
    return (round(p[0] * 100), round(p[1] * 100))                           # 0.01 mm


def _graph(segs: Sequence[tuple[str, Pt, Pt, bool]]) -> tuple[dict[tuple[int, int], Pt], dict[tuple[tuple[int, int], tuple[int, int]], tuple[str, bool]]]:
    """Nodes and undirected edges after splitting every segment at T junctions and crossings. ``segs`` = (wall id, a, b, inferred)."""
    cuts: list[list[Pt]] = [[] for _ in segs]
    for i, (_, a, b, _) in enumerate(segs):
        for j, (_, c, d, _) in enumerate(segs):
            if i >= j:
                continue
            x = _seg_cross(a, b, c, d)
            if x is not None:
                cuts[i].append(x)
                cuts[j].append(x)
            for p in (c, d):                                                # an end of j on the interior of i
                if _point_on(p, a, b):
                    cuts[i].append(p)
            for p in (a, b):
                if _point_on(p, c, d):
                    cuts[j].append(p)
    nodes: dict[tuple[int, int], Pt] = {}
    edges: dict[tuple[tuple[int, int], tuple[int, int]], tuple[str, bool]] = {}
    for (wid, a, b, inf), cs in zip(segs, cuts):
        u = _unit(_sub(b, a))
        pts = sorted({_key(p): p for p in [a, b, *cs]}.values(), key=lambda p: _dot(_sub(p, a), u))
        for p, q in zip(pts, pts[1:]):
            kp, kq = _key(p), _key(q)
            if kp == kq:
                continue
            nodes.setdefault(kp, p)
            nodes.setdefault(kq, q)
            edges.setdefault((min(kp, kq), max(kp, kq)), (wid, inf))
    return nodes, edges


def _point_on(p: Pt, a: Pt, b: Pt) -> bool:
    d = _sub(b, a)
    L = _len(d)
    if L < EPS:
        return False
    t = _dot(_sub(p, a), d) / L
    if t <= EPS or t >= L - EPS:
        return False
    return abs(_cross(_sub(p, a), d)) / L <= EPS * 10


def _faces(nodes: Mapping[tuple[int, int], Pt], edges: Mapping[tuple[tuple[int, int], tuple[int, int]], tuple[str, bool]]) -> list[dict[str, Any]]:
    """Bounded faces of the planar graph (counter-clockwise rings), each with the walls and inferred walls that bound it."""
    out: dict[tuple[int, int], list[tuple[float, tuple[int, int]]]] = {}
    for (u, v) in edges:
        for a, b in ((u, v), (v, u)):
            ang = math.atan2(nodes[b][1] - nodes[a][1], nodes[b][0] - nodes[a][0])
            out.setdefault(a, []).append((ang, b))
    for a in out:
        out[a].sort()
    seen: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    faces = []
    for a in sorted(out):
        for _, b in out[a]:
            if (a, b) in seen:
                continue
            ring, u, v = [], a, b
            while (u, v) not in seen:
                seen.add((u, v))
                ring.append(u)
                nbrs = out[v]
                idx = next(i for i, (_, n) in enumerate(nbrs) if n == u)
                u, v = v, nbrs[(idx - 1) % len(nbrs)][1]                  # the neighbour clockwise from where we came: keeps the face on our left
            if len(ring) < 3:
                continue
            pts = [nodes[k] for k in ring]
            area = 0.5 * sum(_cross(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))
            if area <= EPS:
                continue                                                   # the outer boundary (clockwise) and zero-area spikes
            pts = _despike(pts)
            if len(pts) < 3:
                continue
            ids = sorted({edges[(min(ring[i], ring[(i + 1) % len(ring)]), max(ring[i], ring[(i + 1) % len(ring)]))] for i in range(len(ring))})
            faces.append({"ring": pts, "area_mm2": abs(0.5 * sum(_cross(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))), "walls": sorted({w for w, _ in ids}),
                          "inferred_walls": sorted({w for w, inf in ids if inf})})
    faces.sort(key=lambda f: (min(p[1] for p in f["ring"]), min(p[0] for p in f["ring"]), f["area_mm2"]))
    return faces


def _despike(pts: list[Pt]) -> list[Pt]:
    """Remove vertices that add nothing: repeated points, collinear points and the apex of a spike (a dangling wall walked out and back)."""
    changed = True
    while changed and len(pts) >= 3:
        changed = False
        for i in range(len(pts)):
            p, q, r = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            lq, lr = _len(_sub(q, p)), _len(_sub(r, q))
            if lq <= EPS or lr <= EPS or abs(_cross(_sub(q, p), _sub(r, q))) <= 1e-9 * lq * lr:
                del pts[i]
                changed = True
                break
    return pts


def _centroid(ring: Sequence[Pt]) -> Pt:
    a = 0.5 * sum(_cross(ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring)))
    if abs(a) < 1e-9:
        return (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
    cx = sum((ring[i][0] + ring[(i + 1) % len(ring)][0]) * _cross(ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring))) / (6 * a)
    cy = sum((ring[i][1] + ring[(i + 1) % len(ring)][1]) * _cross(ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring))) / (6 * a)
    return (cx, cy)


def _inside(p: Pt, ring: Sequence[Sequence[float]]) -> bool:
    inside = False
    n = len(ring)
    for i in range(n):
        (x1, y1), (x2, y2) = ring[i], ring[(i + 1) % n]
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


# ----------------------------------------------------------------------------------------------------------------------- 4/5. closures and selection
def _free_ends(ws: Sequence[_W], nodes: Mapping[tuple[int, int], Pt], edges: Mapping[Any, Any]) -> list[dict[str, Any]]:
    degree: dict[tuple[int, int], int] = {}
    for (u, v) in edges:
        degree[u] = degree.get(u, 0) + 1
        degree[v] = degree.get(v, 0) + 1
    out = []
    for w in sorted(ws, key=lambda x: x.id):
        for end in ("a", "b"):
            p = getattr(w, end)
            if degree.get(_key(p), 0) <= 1:
                out.append({"wall": w.id, "end": end, "at": p, "dir": w.dir if end == "b" else (-w.dir[0], -w.dir[1]), "thickness": w.t, "conf": w.conf})
    return out


def _candidates(ws: Sequence[_W], ends: Sequence[dict[str, Any]], gap: float) -> list[dict[str, Any]]:
    segs = [(w.id, w.a, w.b) for w in ws]
    cands: dict[tuple[tuple[int, int], tuple[int, int]], dict[str, Any]] = {}

    def clear(p: Pt, q: Pt, skip: set[str]) -> bool:
        return all(_seg_cross(p, q, a, b) is None for wid, a, b in segs if wid not in skip)

    def add(p: Pt, q: Pt, kind: str, ends_: list[dict[str, Any]], target: str | None) -> None:
        k = (min(_key(p), _key(q)), max(_key(p), _key(q)))
        if k in cands or _len(_sub(p, q)) < MIN_CLOSURE or _len(_sub(p, q)) > gap:
            return
        thick = sum(e["thickness"] for e in ends_) / len(ends_)
        conf = round(0.5 * min(e["conf"] for e in ends_), 3)
        cands[k] = {"a": p, "b": q, "kind": kind, "length_mm": _len(_sub(p, q)), "from": [f"{e['wall']}.{e['end']}" for e in ends_], "to": target, "thickness_mm": round(thick, 2), "confidence": conf}

    for e in ends:                                                         # (a) run on along the wall's own direction until it meets another wall
        best = None
        for wid, a, b in segs:
            if wid == e["wall"]:
                continue
            v = _unit(_sub(b, a))
            den = _cross(e["dir"], v)
            if abs(den) < 1e-9:
                continue
            r = _sub(a, e["at"])
            t, s = _cross(r, v) / den, _cross(r, e["dir"]) / den
            if EPS < t <= gap and -EPS <= s <= _len(_sub(b, a)) + EPS and (best is None or (t, wid) < best[:2]):
                best = (t, wid)
        if best:
            q = (e["at"][0] + e["dir"][0] * best[0], e["at"][1] + e["dir"][1] * best[0])
            add(e["at"], q, "extend", [e], best[1])
    for e1, e2 in itertools.combinations(ends, 2):                          # (b) join two free ends
        if e1["wall"] == e2["wall"]:
            continue
        if clear(e1["at"], e2["at"], {e1["wall"], e2["wall"]}):
            add(e1["at"], e2["at"], "join", [e1, e2], None)
    out = sorted(cands.values(), key=lambda c: (round(c["length_mm"], 6), c["from"], c["to"] or ""))
    for i, c in enumerate(out):
        c["id"] = f"c{i}"
    return out


def _count_rooms(ws: Sequence[_W], extra: Sequence[dict[str, Any]], min_mm2: float) -> tuple[int, list[dict[str, Any]]]:
    segs = [(w.id, w.a, w.b, False) for w in ws] + [(c["id"], c["a"], c["b"], True) for c in extra]
    nodes, edges = _graph(segs)
    faces = [f for f in _faces(nodes, edges) if f["area_mm2"] >= min_mm2]
    return len(faces), faces


def _select(ws: Sequence[_W], cands: Sequence[dict[str, Any]], o: Mapping[str, float]) -> dict[str, Any]:
    min_mm2 = o["min_room_m2"] * 1e6
    base, _ = _count_rooms(ws, [], min_mm2)
    value = lambda subset: o["room_value_mm"] * (_count_rooms(ws, subset, min_mm2)[0] - base) - sum(c["length_mm"] + o["wall_cost_mm"] for c in subset)
    evals = 0
    if not cands:
        return {"chosen": [], "method": "none", "optimal": True, "evaluated": 0, "objective": 0.0, "justification": JUSTIFICATION}
    cells = (len(ws) + len(cands)) ** 2
    if len(cands) <= o["exhaustive_limit"] and 2 ** len(cands) <= o["max_evals"] and (2 ** len(cands)) * cells <= BUDGET:
        best: tuple[float, int, tuple[int, ...]] = (0.0, 0, ())
        for r in range(1, len(cands) + 1):
            for combo in itertools.combinations(range(len(cands)), r):
                evals += 1
                v = value([cands[i] for i in combo])
                if v > best[0] + 1e-9 or (abs(v - best[0]) <= 1e-9 and v > 0 and (r, combo) < (best[1], best[2])):
                    best = (v, r, combo)
        return {"chosen": [cands[i]["id"] for i in best[2]], "method": "exhaustive", "optimal": True, "evaluated": evals, "objective": round(best[0], 3), "justification": JUSTIFICATION}
    chosen: list[dict[str, Any]] = []
    cur = 0.0
    while evals < o["max_evals"] and evals * cells <= BUDGET:
        step = None
        for c in cands:
            if c in chosen:
                continue
            evals += 1
            v = value(chosen + [c])
            if v > cur + 1e-9 and (step is None or v > step[0] + 1e-9):
                step = (v, c)
        if step is None:
            break
        cur = step[0]
        chosen.append(step[1])
    return {"chosen": [c["id"] for c in chosen], "method": "greedy", "optimal": False, "evaluated": evals, "objective": round(cur, 3), "justification": JUSTIFICATION,
            "note": f"{len(cands)} candidates exceed the exhaustive limit ({int(o['exhaustive_limit'])}); the proposal is a deterministic greedy result, not guaranteed optimal"}


# ----------------------------------------------------------------------------------------------------------------------- public
def analyse(plan: Mapping[str, Any], options: Mapping[str, Any] | None = None, *, accept: Sequence[str] = ()) -> dict[str, Any]:
    """Topology of a reconstruction plan. Returns ``{"model", "topology", "diagnostics"}``: ``model`` is the plan with adjusted walls (and the accepted closures), ready for
    ``reconstruct__build``; ``topology`` lists junctions, rooms (with their state), free ends, closure candidates, the proposal and every change made."""
    o = _opts(options)
    if not isinstance(plan, Mapping) or not isinstance(plan.get("walls"), list):
        raise BadRequest("plan.walls must be a list (the walls of a reconstruction)")
    if len(plan["walls"]) > MAX_WALLS:
        raise BadRequest(f"Topology analysis is limited to {MAX_WALLS} walls")
    diags: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    ws: list[_W] = []
    for raw in plan["walls"]:
        try:
            w = _W(raw)
            if not all(math.isfinite(c) for c in (*w.a, *w.b, w.t)) or w.length < 1.0 or w.t <= 0:
                raise ValueError("non-finite or zero-length wall")
            ws.append(w)
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            rid = raw.get("id") if isinstance(raw, Mapping) else None
            rejected.append({"id": rid, "state": "invalid", "reason": str(exc)})
            diags.append(diag("topology.invalid_wall", "error", f"wall {rid!r} is not usable: {exc}", wall=rid))
    ws.sort(key=lambda w: w.id)
    if len({w.id for w in ws}) != len(ws):
        raise BadRequest("wall ids must be unique")
    _axis_snap(ws, math.radians(o["angle_tol_deg"]), diags)
    _grid(ws, o["snap_mm"])
    ws = _merge(ws, o, diags)
    ws.sort(key=lambda w: w.id)
    junctions: list[dict[str, Any]] = []
    _join(ws, o, junctions, diags)
    junctions = sorted({(j["kind"], tuple(j["at"]), tuple(j["walls"])): j for j in junctions}.values(), key=lambda j: (j["at"], j["walls"]))
    min_mm2 = o["min_room_m2"] * 1e6
    nodes, edges = _graph([(w.id, w.a, w.b, False) for w in ws])
    ends = _free_ends(ws, nodes, edges)
    cands = _candidates(ws, ends, o["closure_gap_mm"])
    proposal = _select(ws, cands, o)
    by_id = {c["id"]: c for c in cands}
    unknown = [a for a in accept if a not in by_id]
    if unknown:
        raise BadRequest("Unknown closure id(s): " + ", ".join(map(str, unknown)), hint="closures are " + (", ".join(by_id) or "(none: the walls have no closable free ends)"))
    accepted = [by_id[a] for a in dict.fromkeys(accept)]
    _, observed_faces = _count_rooms(ws, [], min_mm2)
    _, final_faces = _count_rooms(ws, accepted, min_mm2)
    _, proposed_faces = _count_rooms(ws, [by_id[i] for i in proposal["chosen"]], min_mm2)
    spaces_in = [s for s in plan.get("spaces", []) if isinstance(s, Mapping) and isinstance(s.get("polygon"), list)]

    def room_rows(faces: Sequence[Mapping[str, Any]], tag: str) -> list[dict[str, Any]]:
        rows = []
        for i, f in enumerate(faces):
            c = _centroid(f["ring"])
            match = next((s for s in spaces_in if _inside(c, s["polygon"])), None)
            inferred = bool(f["inferred_walls"])
            rows.append({"id": f"{tag}{i}", "polygon": [[round(p[0], 3), round(p[1], 3)] for p in f["ring"]], "area_m2": round(f["area_mm2"] / 1e6, 4), "centroid": [round(c[0], 3), round(c[1], 3)],
                         "state": "inferred" if inferred else "observed", "walls": f["walls"], "needs": f["inferred_walls"], "matches_space": match.get("id") if match else None,
                         "area_ratio_to_space": round((f["area_mm2"] / 1e6) / match["area_m2"], 4) if match and match.get("area_m2") else None,
                         "note": "centre-line area: the walls' own thickness is not subtracted"})
        return rows

    model = copy.deepcopy(dict(plan))
    out_walls = []
    nodes_after, edges_after = _graph([(w.id, w.a, w.b, False) for w in ws] + [(c["id"], c["a"], c["b"], True) for c in accepted])
    free_after = _free_ends(ws, nodes_after, edges_after)                   # an end is met when something *meets* it: an accepted closure that lands exactly on a wall's end meets that end too
    all_ends = {(e["wall"], e["end"]) for e in free_after}
    for w in ws:
        unresolved = [e for (wid, e) in sorted(all_ends) if wid == w.id]
        ops = []
        for r in sorted(w.openings, key=lambda r: (_dot(_sub(r["_c"], w.a), w.dir) if "_c" in r else 0.0, str(r.get("id")))):
            if "_c" in r:
                r = {k: v for k, v in r.items() if k != "_c"} | {"offset_mm": round(_dot(_sub(r["_c"], w.a), w.dir), 3)}
            if "offset_mm" in r and "width_mm" in r and (not (0.0 <= r["offset_mm"] <= w.length) or r["width_mm"] > w.length):
                diags.append(diag("topology.opening_dropped", "warning", f"opening {r.get('id')} no longer lies inside wall {w.id} after its ends moved", wall=w.id, opening=r.get("id")))
                continue
            ops.append(r)
        ev = dict(w.evidence)
        ev["topology"] = {"state": "unresolved_end" if unresolved and w.state == "observed" else w.state, "changes": w.changes, "merged_from": w.merged_from,
                          "moved_max_mm": round(w.moved(), 4), "unresolved_ends": [{"end": "start" if e == "a" else "end"} for e in unresolved]}
        out_walls.append({"id": w.id, "start": [round(w.a[0], 3), round(w.a[1], 3)], "end": [round(w.b[0], 3), round(w.b[1], 3)], "thickness_mm": round(w.t, 2), "length_mm": round(w.length, 3),
                          "openings": ops, "confidence": w.conf, "ifc": "IfcWall", "evidence": ev})
    for c in accepted:
        out_walls.append({"id": f"i-{c['id']}", "start": [round(c["a"][0], 3), round(c["a"][1], 3)], "end": [round(c["b"][0], 3), round(c["b"][1], 3)], "thickness_mm": c["thickness_mm"],
                          "length_mm": round(c["length_mm"], 3), "openings": [], "confidence": c["confidence"], "ifc": "IfcWall",
                          "evidence": {"topology": {"state": "inferred", "kind": c["kind"], "from": c["from"], "to": c["to"], "accepted_by": "person",
                                                    "why": "closes a gap between wall ends; not present in the drawing"}}})
    model["walls"] = out_walls
    for e in free_after:
        diags.append(diag("topology.free_end", "warning", f"wall {e['wall']} ({'start' if e['end'] == 'a' else 'end'}) meets no other wall", wall=e["wall"], at=[round(e["at"][0], 3), round(e["at"][1], 3)],
                          hint="Accept a proposed closure, or correct the wall"))
    topology = {
        "version": "spadra.topology.v1", "options": o,
        "walls": {"observed": sum(1 for w in out_walls if w["evidence"]["topology"]["state"] == "observed"), "reconstructed": sum(1 for w in out_walls if w["evidence"]["topology"]["state"] == "reconstructed"),
                  "inferred": len(accepted), "unresolved_end": sum(1 for w in out_walls if w["evidence"]["topology"]["state"] == "unresolved_end"), "invalid": rejected},
        "junctions": junctions,
        "free_ends": [{"wall": e["wall"], "end": "start" if e["end"] == "a" else "end", "at": [round(e["at"][0], 3), round(e["at"][1], 3)], "state": "unresolved"} for e in free_after],
        "rooms": room_rows(final_faces, "r"),
        "rooms_as_drawn": room_rows(observed_faces, "o"),
        "rooms_if_proposal_accepted": room_rows(proposed_faces, "p"),
        "closures": [{**{k: v for k, v in c.items() if k not in ("a", "b")}, "start": [round(c["a"][0], 3), round(c["a"][1], 3)], "end": [round(c["b"][0], 3), round(c["b"][1], 3)],
                      "state": "inferred", "accepted": c["id"] in {a["id"] for a in accepted}, "proposed": c["id"] in proposal["chosen"]} for c in cands],
        "proposal": proposal,
        "nothing_invented": not accepted,
    }
    model["topology"] = {"version": topology["version"], "closures_accepted": [c["id"] for c in accepted]}
    return {"model": model, "topology": topology, "diagnostics": diags, "ok": not any(d["severity"] == "error" for d in diags)}
