"""Sketch features: a planar sketch of lines and arcs pushed along its normal (``sketch_extrude``) or turned about an axis (``sketch_revolve``), as an exact B-rep, plus solids read from an SGEO
B-rep (``sgeo_brep``).

These are base shapes like the primitives: their dimensions are ordinary arguments, so a height, a radius or an angle can be a number or a formula over the model's parameters, and changing one
rebuilds the solid. The solids themselves come from ``brep.extrude`` and ``brep.revolve``; nothing is modelled here a second time. Faces have fixed names (``side0``, ``hole1_0``, ``start``,
``end``), so a reference to a wall keeps meaning that wall whatever the dimensions are.

A sketch::

    {"frame": {"origin": [x, y, z], "u": [..], "n": [..]},           # u: the sketch's first axis (for a revolve: the radial direction); n: its normal (for a revolve: the axis)
     "shape": "circle",    "center": [x, y]}                         # its size is the argument ``radius``
     "shape": "rectangle", "center": [x, y]}                         # its size is ``width`` (along u) and ``depth``
     "shape": "path", "outer": ring, "holes": [ring, ...]}           # ring = {"points": [[x, y], ...], "arcs": {"<segment>": {"center": [x, y], "ccw": bool}}} or {"circle": {...}}

``"open": [side, ...]`` lists sides of the outline that are not walls of the feature: the solid passes ``margin`` beyond them (see :func:`carried_on`).

An extrusion runs from ``start`` to ``start + height`` along n. A revolve sketch is a path in (distance from the axis, height along the axis).
"""
from __future__ import annotations

import math
from typing import Any

from . import brep as BR
from . import geom as G
from . import lineage as LN
from .errors import ModellerError
from .geom import PolyMesh

QUANTUM = 2.0 ** -30          # model units (about a billionth): corners are put on this grid, so a face two features share is the same plane to the last bit and leaves no sliver behind
#                               (a recovered part brings its own ``grid``, a fixed small share of its size, and all its features use that one)


SHAPES = ("circle", "rectangle", "path")


def _pair(v: Any, what: str) -> tuple[float, float]:
    if not isinstance(v, (list, tuple)) or len(v) != 2 or not all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) for c in v):
        raise ModellerError("%s must be [x, y]" % what)
    return float(v[0]), float(v[1])


def _positive(a: dict, key: str) -> float:
    v = a.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        raise ModellerError("'%s' must be greater than zero" % key, details={"arg": key, "value": v if isinstance(v, (int, float)) and math.isfinite(v) else None})
    return float(v)


def frame(sketch: Any) -> tuple[G.Vec, G.Vec, G.Vec, G.Vec]:
    """(origin, u, v, n) of a sketch, right-handed; refused when u and n are not perpendicular."""
    f = sketch.get("frame") if isinstance(sketch, dict) else None
    if not isinstance(f, dict):
        raise ModellerError("a sketch needs a frame {origin, u, n}")
    o = BR._v3(f.get("origin"), "the sketch origin")
    u, n = G.unit(BR._v3(f.get("u"), "the sketch axis u")), G.unit(BR._v3(f.get("n"), "the sketch normal n"))
    if abs(G.dot(u, n)) > 1e-6:
        raise ModellerError("the sketch axis u and normal n must be perpendicular")
    u = G.unit(G.sub(u, G.mul(n, G.dot(u, n))))
    return (o[0], o[1], o[2]), u, G.cross(n, u), n


def ring_of(sketch: dict, a: dict) -> tuple[dict, list[dict]]:
    """The outline and hole rings (in ``brep``'s own form) of an extrusion sketch with its dimensions filled in."""
    shape = sketch.get("shape")
    if shape == "circle":
        return {"circle": {"center": list(_pair(sketch.get("center", [0, 0]), "the centre")), "radius": _positive(a, "radius"), "phase": sketch.get("phase", 0.0), "segments": a.get("round_segments")}}, list(sketch.get("holes") or [])
    if shape == "rectangle":
        (cx, cy), w, d = _pair(sketch.get("center", [0, 0]), "the centre"), _positive(a, "width"), _positive(a, "depth")
        return {"points": [[cx - w / 2, cy - d / 2], [cx + w / 2, cy - d / 2], [cx + w / 2, cy + d / 2], [cx - w / 2, cy + d / 2]]}, list(sketch.get("holes") or [])
    if shape == "path":
        outer = sketch.get("outer")
        if not isinstance(outer, dict):
            raise ModellerError("a path sketch needs an outer ring")
        return outer, list(sketch.get("holes") or [])
    raise ModellerError("a sketch shape is one of %s" % ", ".join(SHAPES))


def _crossing(p, d, q, e) -> tuple[float, float] | None:
    det = d[0] * e[1] - d[1] * e[0]
    if abs(det) < 1e-9 * math.hypot(*d) * math.hypot(*e):
        return None
    t = ((q[0] - p[0]) * e[1] - (q[1] - p[1]) * e[0]) / det
    return p[0] + t * d[0], p[1] + t * d[1]


def carried_on(ring: dict, open_sides: list[int], margin: float) -> dict:
    """The outline a tool is really made with: its *open* sides (those that are no wall of the feature, only where the part or the space ended) moved outward by ``margin``, their neighbours made
    longer or shorter to match. An open arc becomes a straight side beyond the arc. The sketch keeps the true outline; only the solid passes beyond it, exactly as with the end faces."""
    if not open_sides or margin <= 0:
        return ring
    pts, arcs = ring["points"], ring.get("arcs") or {}
    n = len(pts)
    if n < 3:
        raise ModellerError("only an outline of three or more sides can have open sides")
    inward = 1.0 if BR._ring_area(BR._ring(ring, "the outline")) > 0 else -1.0
    line = []                                                                     # per side: a point and a direction, moved outward where the side is open; None for an arc that stays
    for i in range(n):
        p, q = pts[i], pts[(i + 1) % n]
        d = (q[0] - p[0], q[1] - p[1])
        ln = math.hypot(*d)
        a = arcs.get(str(i))
        if i not in open_sides:
            line.append(None if a else (p, d))
            continue
        push = margin
        if a:
            r = math.hypot(p[0] - a["center"][0], p[1] - a["center"][1])
            out = ((a["center"][0] - (p[0] + q[0]) / 2) * d[1] - (a["center"][1] - (p[1] + q[1]) / 2) * d[0]) * inward / ln        # the centre's distance on the outer side of the chord
            push += r + out if a.get("ccw", True) == (inward > 0) else 0.0
        o = (inward * d[1] / ln * push, -inward * d[0] / ln * push)
        line.append(((p[0] + o[0], p[1] + o[1]), d))
    new = []
    for i in range(n):
        before, here = line[i - 1], line[i]
        moved = (i - 1) % n in open_sides or i in open_sides
        if not moved:
            new.append(list(pts[i]))
            continue
        c = _crossing(before[0], before[1], here[0], here[1]) if before and here else None
        if c is None:
            raise ModellerError("side %d of the outline cannot be carried on: its neighbour is an arc or runs along it" % i)
        new.append([c[0], c[1]])
    return {"points": new, "arcs": {k: v for k, v in arcs.items() if int(k) not in open_sides}}


def brep_of(kind: str, sketch: dict, a: dict) -> tuple[BR.Brep, dict[str, str]]:
    """The exact solid in the sketch's own coordinates, and the name of every face id."""
    if not isinstance(sketch, dict):
        raise ModellerError("this body has no sketch")
    if kind == "sketch_extrude":
        outer, holes = ring_of(sketch, a)
        sides = sketch.get("open") or []
        if sides:
            if "points" not in outer or not isinstance(sides, list) or not all(isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(outer["points"]) for i in sides):
                raise ModellerError("the open sides of a sketch are numbers of its sides")
            outer = carried_on(outer, sides, float(a.get("margin") or 0.0))
        br = BR.extrude(outer, holes, _positive(a, "height"))
        counts = [len(BR._ring(r, "a ring")) for r in [outer, *holes]]
        names = ["side%d" % k for k in range(counts[0])] + ["hole%d_%d" % (h + 1, k) for h, c in enumerate(counts[1:]) for k in range(c)] + ["start", "end"]
    else:
        if sketch.get("shape") != "path" or not isinstance(sketch.get("outer"), dict):
            raise ModellerError("a revolve needs a path sketch in (radius, height)")
        if sketch.get("holes"):
            raise ModellerError("a revolve sketch has one ring; cut the hole as a second feature")
        ang = a.get("angle")
        br = BR.revolve(sketch["outer"], ang)
        ring = BR._orient_ring(BR._ring(sketch["outer"], "the profile"), True)
        eps = 1e-9 * (max(abs(x) for s in ring for p in s[:2] for x in p) or 1.0)
        names = ["side%d" % i for i, s in enumerate(ring) if s[2] or not (s[0][0] <= eps and s[1][0] <= eps)]
        if len(br.f) > len(names):
            names += ["start", "end"]
    if len(names) != len(br.f):
        raise ModellerError("internal: the sketch solid has %d faces, %d were expected" % (len(br.f), len(names)))
    rep = BR.validate(br)
    if not rep["ok"]:
        raise ModellerError("this sketch does not make a valid solid: %s" % "; ".join(rep["errors"][:3]))
    return br, dict(zip(br.f, names))


def _resampled(sketch: Any) -> Any:
    if not isinstance(sketch, dict) or not isinstance(sketch.get("outer"), dict):
        return sketch
    o = sketch["outer"]
    return {**sketch, "outer": {**o, "arcs": {k: {n: v for n, v in x.items() if n not in ("segments", "phase")} for k, x in (o.get("arcs") or {}).items()}}}


def build(kind: str, sketch: Any, a: dict) -> PolyMesh:
    seg = a.get("segments")
    if seg is None:
        seg = 96                                                                   # rounds that say how many chords they have use that; the rest get this many
    elif isinstance(seg, bool) or not isinstance(seg, (int, float)) or seg != int(seg):
        raise ModellerError("'segments' must be a whole number")
    else:
        sketch = _resampled(sketch)                                                 # a number typed here is for every round of the feature
        a = {**a, "round_segments": None, "turn_segments": None}
    o, u, v, n = frame(sketch)
    br, names = brep_of(kind, sketch, a)
    start = a.get("start", 0.0) if kind == "sketch_extrude" else 0.0
    if isinstance(start, bool) or not isinstance(start, (int, float)) or not math.isfinite(start):
        raise ModellerError("'start' must be a finite number")
    turn = a.get("turn_segments") if kind == "sketch_revolve" else None
    raw = BR.to_mesh(br, int(seg), int(turn) if turn else None)
    m = PolyMesh()
    q = sketch.get("grid", QUANTUM)
    if isinstance(q, bool) or not isinstance(q, (int, float)) or not 0 < q <= 1e-3:
        raise ModellerError("a sketch grid is a small positive number")
    _grid = lambda x: round(x / q) * q if abs(x) < q * 2.0 ** 50 else x                # noqa: E731
    for k, p in raw.v.items():
        z = p[2] + start
        m.vertex(k, tuple(_grid(o[i] + p[0] * u[i] + p[1] * v[i] + z * n[i]) for i in range(3)))
    for fid, loop in raw.f.items():
        head, sep, tail = fid.partition(":")
        m.face(names[head] + sep + tail, loop, raw.h.get(fid))
    return m


# ----------------------------------------------------------------------------------------------------------------- SGEO B-reps
def imported_mesh(geometry: Any, segments: int) -> PolyMesh:
    """An SGEO ``brep`` (trimmed planes, cylinders, cones, spheres, tori, NURBS) tessellated by SGEO itself, with every triangle named after the B-rep face it lies on (``F<k>``)."""
    from src.utils.spatial_formats.common.errors import SpatialFormatError
    from src.utils.spatial_formats.sgeo.brep_mesh import tessellate_brep
    if isinstance(segments, bool) or not isinstance(segments, (int, float)) or segments != int(segments):
        raise ModellerError("'segments' must be a whole number")
    try:
        t = tessellate_brep(geometry, radial_segments=int(segments), uvs=True)                      # with uvs SGEO keeps the faces apart, face by face: that is the only face record it gives
    except SpatialFormatError as exc:
        raise ModellerError("this B-rep cannot be tessellated: %s" % (exc.args[0] if exc.args else exc))
    parent = list(range(len(t["vertices"])))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b, c in t["faces"]:
        parent[find(b)] = find(a)
        parent[find(c)] = find(a)
    order: dict[int, int] = {}
    owner = [order.setdefault(find(f[0]), len(order)) for f in t["faces"]]
    if len(order) != len(geometry["faces"]):
        raise ModellerError("the tessellation has %d faces for a B-rep of %d; its faces cannot be told apart" % (len(order), len(geometry["faces"])))
    m = PolyMesh()
    at: dict[tuple, str] = {}
    ids = [at.setdefault(tuple(p), "b%d" % len(at)) for p in t["vertices"]]
    for p, k in at.items():
        m.vertex(k, p)
    groups: dict[int, list[list[str]]] = {}
    for k, f in zip(owner, t["faces"]):
        loop = [ids[i] for i in f]
        if len(set(loop)) == 3:
            groups.setdefault(k, []).append(loop)
    for k, tris in groups.items():
        flat = geometry["surfaces"][geometry["faces"][k]["surface"]]["type"] == "plane"
        LN.add_piece(m, "F%d" % k, tris, flat, sep=":")
    return m.prune()
