"""Modeller <-> Profiler. A Profiler region becomes a Modeller profile body (extruded, revolved or swept) that remembers where it came from and can be refreshed
when the profile changes; a plane through a Modeller body becomes a new Profiler drawing of its cross-section."""
from __future__ import annotations

import math
from typing import Any, Sequence

from src.utils.spatial_formats.common import units as U

from . import geom as G
from .errors import ModellerError, ModellerNotFound
from .model import Model
from .session import Session, op

PLANE_OF_AXIS = {"x": ("y", "z"), "y": ("x", "z"), "z": ("x", "y")}


# --------------------------------------------------------------------------------------------------------------- Profiler -> Modeller
def profile_from_sketch(sk: Any, to_unit: str, *, edges: Sequence[str] | None = None, region_index: int | None = None, plane: str = "xy") -> dict[str, Any]:
    """A Modeller profile description (outline and holes in the model's unit, on ``plane``) from one region of a Profiler sketch."""
    from ..profiler import transfer as PT
    geo = PT.region_geometry(sk, edges, region_index)
    k = U.METERS_PER_UNIT[sk.d["unit"]] / U.METERS_PER_UNIT[to_unit]
    scale = lambda ring: [[p[0] * k, p[1] * k] for p in ring]
    prof: dict[str, Any] = {"plane": plane, "outer": scale(geo["outline"]), "holes": [scale(h["points"]) for h in geo["holes"]]}
    return {"profile": prof, "source": {"tool": "profiler", "sketch": sk.d["id"], "sketch_name": sk.d["name"], "revision": sk.d["revision"], "region": geo["region_key"],
                                         "edges": list(geo["edges"]), "area": geo["area"] * k * k}}


def path_from_sketch(sk: Any, to_unit: str, edge_ids: Sequence[str]) -> list[list[float]]:
    from ..profiler import transfer as PT
    geo = PT.path_geometry(sk, edge_ids)
    k = U.METERS_PER_UNIT[sk.d["unit"]] / U.METERS_PER_UNIT[to_unit]
    return [[p[0] * k, p[1] * k, 0.0] for p in geo["points"]]


@op("create_from_profiler", "Create from Profiler")
def create_from_profiler(m: Model, a: dict, S: Session):
    """One transaction: a body from a Profiler region, extruded (``depth``), revolved (``angle``, ``axis_point``, ``axis_dir``) or swept along ``path``; the object
    remembers which drawing and region it came from so it can be refreshed."""
    from . import ops as O
    kind = a.get("kind", "extrude")
    profile, source = a.get("profile"), a.get("source")
    if not profile or not source:
        raise ModellerError("create_from_profiler needs the profile and where it came from")
    if kind == "sweep":
        out = O.create_sweep(m, {"name": a.get("name"), "profile": profile, "path": a.get("path"), "position": a.get("position")}, S)
    elif kind in ("extrude", "revolve"):
        out = O.create_profile_body(m, {"name": a.get("name"), "profile": profile, "position": a.get("position"),
                                        "extrude": a.get("depth", 1000) if kind == "extrude" else None}, S)
        if kind == "revolve":
            args = {k: a[k] for k in ("angle", "segments", "axis_point", "axis_dir") if a.get(k) is not None}
            out["modifier"] = O.add_modifier(m, {"body": out["body"], "kind": "revolve", "args": args}, S)["modifier"]
    else:
        raise ModellerError("kind is extrude, revolve or sweep")
    m.object(out["object"])["meta"]["profile_source"] = dict(source, kind=kind)
    return out


@op("set_profile", "Update profile")
def set_profile(m: Model, a: dict, S: Session):
    """Replace the profile of a profile body (its modifiers stay, so a refreshed profile re-extrudes, re-revolves or re-sweeps) and record where it came from."""
    from . import construct as C
    b = m.body(a.get("body"))
    if b["base"]["kind"] not in ("profile", "sweep"):
        raise ModellerError("body %s is not made from a profile" % b["id"])
    profile = a.get("profile")
    C.profile_mesh(profile)
    b["base"]["profile"] = profile
    if a.get("source") is not None:
        m.object(b["object"])["meta"]["profile_source"] = a["source"]
    return {"body": b["id"]}


# --------------------------------------------------------------------------------------------------------------- the sketch of a feature, there and back
SKETCH_BASES = ("sketch_extrude", "sketch_revolve")


def _sketch_body(m: Model, bid: Any) -> dict:
    b = m.body(bid)
    if b["base"]["kind"] not in SKETCH_BASES:
        raise ModellerError("body %s is not made from a sketch" % b["id"])
    return b


def sketch_rings(S: Session, bid: str) -> list[dict]:
    """The outline and the holes of a feature's sketch with the sizes they have now, as lines, arcs and circles."""
    from . import feature as FT
    b = _sketch_body(S.model, bid)
    sketch, ev = b["base"]["sketch"], S.state.ev
    if b["base"]["kind"] == "sketch_revolve":
        return [sketch["outer"]]
    from .modifiers import BASES, _resolve_base
    outer, holes = FT.ring_of(sketch, _resolve_base(BASES["sketch_extrude"]["args"], b["base"]["args"], b["id"], ev))
    return [outer, *holes]


def sketch_session(S: Session, bid: str, name: str | None = None):
    """A feature's sketch as a new Profiler drawing: true lines, arcs and circles in the sketch's own axes. For a turned feature x is the distance from the axis and the axis is drawn as a
    construction line."""
    from ..profiler import templates as TP
    b = _sketch_body(S.model, bid)
    P = TP.build("blank", name or "%s sketch" % b["name"], S.model.unit, None)
    ys = []
    for ring in sketch_rings(S, bid):
        c = ring.get("circle")
        if c:
            P.run("circle", {"center": list(c["center"]), "radius": c["radius"]})
            continue
        pts, arcs = ring["points"], ring.get("arcs") or {}
        ys += [p[1] for p in pts]
        for i, p in enumerate(pts):
            q, arc = pts[(i + 1) % len(pts)], arcs.get(str(i))
            if arc:
                P.run("arc_center_ends", {"center": list(arc["center"]), "start": list(p), "end": list(q), "ccw": arc.get("ccw", True)})
            else:
                P.run("line", {"a": list(p), "b": list(q)})
    if b["base"]["kind"] == "sketch_revolve":
        pad = 0.1 * (max(ys) - min(ys)) or 1.0
        P.run("construction_line", {"a": [0.0, min(ys) - pad], "b": [0.0, max(ys) + pad]})
    return P, {"body": bid, "source": {"tool": "profiler", "sketch": P.sk.d["id"], "sketch_name": P.sk.d["name"], "kind": "sketch"}}


def _loop_ring(sk: Any, loop: dict, k: float) -> dict:
    """One boundary loop of a Profiler region as a sketch ring. Lines, arcs and circles stay what they are; a spline or an ellipse becomes short lines."""
    edges = list(loop["edges"])
    if len(edges) == 1 and sk.edge(edges[0])["type"] == "circle":
        c, r = sk.center_radius(edges[0])
        return {"circle": {"center": [c[0] * k, c[1] * k], "radius": r * k}}
    halves = loop.get("halves")
    if not halves:
        from ..profiler import topo as PT
        try:
            halves, closed = PT.order_chain(sk, edges)
        except Exception as exc:                                                       # noqa: BLE001 - Profiler says in words why the edges are not one path
            raise ModellerError("a boundary of the drawing cannot be followed: %s" % exc)
        if not closed:
            raise ModellerError("a boundary of the drawing is not closed")
    pts: list[list[float]] = []
    arcs: dict[str, dict] = {}
    for eid, forward in halves:
        e = sk.edge(eid)
        if e["type"] in ("line", "arc"):
            a, _ = sk.edge_ends(eid) if forward else sk.edge_ends(eid)[::-1]
            if e["type"] == "arc":
                c = sk.pos(e["c"])
                arcs[str(len(pts))] = {"center": [c[0] * k, c[1] * k], "ccw": bool(forward)}      # Profiler keeps every arc counter-clockwise from its first to its second point
            p = sk.pos(a)
            pts.append([p[0] * k, p[1] * k])
        else:
            line = sk.edge_polyline(eid, 0.01)
            pts += [[p[0] * k, p[1] * k] for p in (line if forward else line[::-1])[:-1]]
    return {"points": pts, "arcs": arcs}


def rings_from_sketch(sk: Any, to_unit: str) -> dict[str, Any]:
    """The one region of a Profiler drawing as rings (outline first) in ``to_unit``."""
    from ..profiler import geom as PG
    from ..profiler import regions as PR
    k = U.METERS_PER_UNIT[sk.d["unit"]] / U.METERS_PER_UNIT[to_unit]
    found = PR.analyse(sk)["regions"]
    top = [r for r in found if not any(r is not o and PG.point_in_ring(r["outer"]["points"][0], o["outer"]["points"]) for o in found)]
    if len(top) != 1:
        raise ModellerError("the drawing has %s; a feature needs exactly one closed outline (with holes inside it if you like)" % ("no closed outline" if not top else "%d separate outlines" % len(top)))
    return {"rings": [_loop_ring(sk, r, k) for r in [top[0]["outer"], *top[0]["holes"]]],
            "source": {"tool": "profiler", "sketch": sk.d["id"], "sketch_name": sk.d["name"], "revision": sk.d["revision"], "kind": "sketch"}}


def _area(points: list) -> float:
    return sum(points[i - 1][0] * p[1] - p[0] * points[i - 1][1] for i, p in enumerate(points)) / 2


def _turned_to(new: dict, old: dict | None) -> dict:
    """``new`` starting at the corner, and running the way, that keep most of the old sides in their old places: a side's number is its face's name, so faces that were not touched keep theirs.
    Corners and arcs that did not move get their old values back to the last digit."""
    if old is None:
        return new
    if "circle" in new:
        c, was = new["circle"], old.get("circle")
        if was and math.dist(c["center"], was["center"]) <= 1e-9 * was["radius"] and abs(c["radius"] - was["radius"]) <= 1e-9 * was["radius"]:
            return old
        return new
    if "points" not in old:
        return new
    P, A, Q, B = new["points"], new.get("arcs") or {}, old["points"], old.get("arcs") or {}
    n = len(P)
    if _area(P) * _area(Q) < 0:                                                        # run it the other way round
        A = {str((n - 2 - int(i)) % n): {**a, "ccw": not a.get("ccw", True)} for i, a in A.items()}
        P = P[::-1]
    size = max(max(abs(c) for p in Q for c in p), 1e-300)
    near = lambda p, q: math.dist(p, q) <= 1e-9 * size                                 # noqa: E731
    first = max(range(n), key=lambda s: (sum(near(P[(s + i) % n], Q[i]) for i in range(min(n, len(Q)))), -math.dist(P[s], Q[0])))
    P = [P[(first + i) % n] for i in range(n)]
    P = [next((list(q) for q in Q if near(p, q)), p) for p in P]
    arcs = {}
    for i, a in A.items():
        j = (int(i) - first) % n
        ends = P[j], P[(j + 1) % n]
        was = next((b for i0, b in B.items() if near(b["center"], a["center"]) and b.get("ccw", True) == a["ccw"] and near(Q[int(i0)], ends[0]) and near(Q[(int(i0) + 1) % len(Q)], ends[1])), None)
        arcs[str(j)] = was or a
    return {"points": P, "arcs": arcs}


def _open_again(ring: dict, old: dict, sides: list[int]) -> list[int]:
    """The numbers the open sides have in the new outline. An open side is where the feature runs on beyond the part, so it has to be found again."""
    Q, P = old["points"], ring.get("points") or []
    size = max(max(abs(c) for p in Q for c in p), 1e-300)
    out = []
    for i in sides:
        a, b = Q[i], Q[(i + 1) % len(Q)]
        d = [(b[k] - a[k]) / (math.dist(a, b) or 1.0) for k in (0, 1)]
        same = [j for j in range(len(P)) if str(j) not in (ring.get("arcs") or {}) and all(abs((q[0] - a[0]) * d[1] - (q[1] - a[1]) * d[0]) <= 1e-7 * size for q in (P[j], P[(j + 1) % len(P)]))] \
            if str(i) not in (old.get("arcs") or {}) else [j for j in range(len(P)) if math.dist(P[j], a) <= 1e-7 * size and math.dist(P[(j + 1) % len(P)], b) <= 1e-7 * size]
        if len(same) != 1:
            raise ModellerError("the side from (%.6g, %.6g) to (%.6g, %.6g) is where this feature runs on past the part, so it has to stay on its line; put it back and refresh again" % (*a, *b))
        out.append(same[0])
    return sorted(out)


def _resize(m: Model, b: dict, name: str, value: float) -> None:
    """Give a size of a feature a new value: through its parameter when it is one, so the part's other formulas follow."""
    from . import params as PM
    now = b["base"]["args"].get(name)
    if isinstance(now, dict) and "expr" in now:
        key = PM.key_of(now["expr"].strip(), "document", None) if now["expr"].strip().isidentifier() else None
        p = m.d["params"].get(key) if key else None
        if p is None or p.get("expression"):
            raise ModellerError("the %s of this feature follows the formula %s; change that instead" % (name, now["expr"]))
        PM.set_value(m, key, value)                                                    # type: ignore[arg-type]
    else:
        b["base"]["args"][name] = value


@op("set_sketch", "Change sketch")
def set_sketch(m: Model, a: dict, S: Session):
    """Replace the sketch a feature is made from. ``rings`` is the outline and any holes, each ``{points, arcs}`` or ``{circle}``, in the model's unit and the sketch's own axes. The feature keeps
    its place, direction, depth and formulas. A circle that stays a circle and a rectangle that stays one keep their named sizes; any other outline becomes a free path."""
    b = _sketch_body(m, a.get("body"))
    rings = a.get("rings")
    if not isinstance(rings, list) or not 1 <= len(rings) <= 65 or not all(isinstance(r, dict) and ("circle" in r) != ("points" in r) for r in rings):
        raise ModellerError("a sketch is an outline and its holes, each with points or a circle")
    base, sk = b["base"], b["base"]["sketch"]
    old = [r if "circle" in r else {"points": r["points"], "arcs": r.get("arcs") or {}} for r in sketch_rings(S, b["id"])]
    for r in rings:
        _checked_ring(r)
    new = [_turned_to(r, old[i] if i < len(old) else None) for i, r in enumerate(rings)]
    out: dict[str, Any] = {"body": b["id"], "changed": new != old, "freed": []}
    if new != old:
        outer = new[0]
        if base["kind"] == "sketch_revolve":
            if len(new) > 1:
                raise ModellerError("a turned sketch has one outline; cut the hole as a second feature")
            if "points" not in outer:
                raise ModellerError("a turned sketch is an outline of lines and arcs")
            base["sketch"] = {**sk, "outer": outer}
        else:
            keep = {k: v for k, v in sk.items() if k not in ("shape", "center", "phase", "outer", "holes", "open")}
            if new[1:]:
                keep["holes"] = new[1:]
            box = _rectangle(outer)
            if outer == old[0]:
                keep.update({k: sk[k] for k in ("shape", "center", "phase", "outer", "open") if k in sk})
            elif sk["shape"] == "circle" and "circle" in outer:
                _resize(m, b, "radius", outer["circle"]["radius"])
                keep.update({"shape": "circle", "center": outer["circle"]["center"], **({"phase": sk["phase"]} if "phase" in sk else {})})
            elif sk["shape"] == "rectangle" and box:
                keep.update({"shape": "rectangle", "center": box[0]})
                _resize(m, b, "width", box[1])
                _resize(m, b, "depth", box[2])
                if sk.get("open"):
                    keep["open"] = _open_again(outer, old[0], sk["open"])
            else:
                if sk.get("open"):
                    keep["open"] = _open_again(outer, old[0], sk["open"])
                out["freed"] = [n for n in ("radius", "width", "depth") if base["args"].pop(n, None) is not None]
                if "circle" in outer and sk["shape"] != "circle":
                    base["args"]["radius"] = outer["circle"]["radius"]
                    keep.update({"shape": "circle", "center": outer["circle"]["center"]})
                else:
                    keep.update({"shape": "path", "outer": outer})
            base["sketch"] = keep
    if a.get("source") is not None and out["changed"]:
        m.object(b["object"])["meta"].setdefault("sketch_sources", {})[b["id"]] = a["source"]
    return out


def _checked_ring(r: dict) -> None:
    from . import brep as BR
    try:
        BR._ring(r, "the sketch")
    except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
        raise ModellerError("the sketch cannot be read: %s %s" % (type(exc).__name__, exc)) from exc
    #                                                                                    lengths, arcs that really pass through their ends, finite numbers: ``brep``'s own rules


def _rectangle(ring: dict) -> tuple[list[float], float, float] | None:
    p = ring.get("points") or []
    if len(p) != 4 or ring.get("arcs"):
        return None
    xs, ys = sorted(q[0] for q in p), sorted(q[1] for q in p)
    tol = 1e-9 * max(xs[3] - xs[0], ys[3] - ys[0])
    if xs[1] - xs[0] > tol or xs[3] - xs[2] > tol or ys[1] - ys[0] > tol or ys[3] - ys[2] > tol:
        return None
    if p[0][0] > (xs[0] + xs[3]) / 2 or p[0][1] > (ys[0] + ys[3]) / 2 or _area(p) < 0:    # ``ring_of`` starts a rectangle at its lower left corner: another start would rename its faces
        return None
    return [(xs[0] + xs[3]) / 2, (ys[0] + ys[3]) / 2], xs[3] - xs[0], ys[3] - ys[0]


# --------------------------------------------------------------------------------------------------------------- Modeller -> Profiler
def slice_mesh(mesh: G.PolyMesh, axis: str, offset: float) -> list[tuple[list[tuple[float, float]], bool]]:
    """The closed loops where the plane ``axis = offset`` cuts the mesh, as 2D rings in the plane's own coordinates (x,y for z; y,z for x; x,z for y).
    Each loop comes with whether it closes; an open chain (a cut through an open surface) is reported as open, never closed for the caller."""
    k = "xyz".index(axis)
    other = [i for i in range(3) if i != k]
    t = G.triangulate(mesh)
    V = t["vertices"]
    b = mesh.bounds()
    eps = 1e-9 * max(1.0, G.length(G.sub(b[1], b[0])) if b else 1.0)
    d = [v[k] - offset for v in V]
    if any(abs(x) < eps for x in d):                                                   # a vertex exactly on the plane makes degenerate crossings: nudge the plane
        d = [x - 4 * eps for x in d]
    segs: list[tuple[tuple, tuple]] = []
    pts: dict[tuple, tuple[float, float]] = {}

    def cross(i: int, j: int):
        key = (min(i, j), max(i, j))
        if key not in pts:
            s = d[i] / (d[i] - d[j])
            p = [V[i][c] + (V[j][c] - V[i][c]) * s for c in range(3)]
            pts[key] = (p[other[0]], p[other[1]])
        return key
    for a, b_, c in t["triangles"]:
        hits = []
        for i, j in ((a, b_), (b_, c), (c, a)):
            if (d[i] > 0) != (d[j] > 0):
                hits.append(cross(i, j))
        if len(hits) == 2:
            segs.append((hits[0], hits[1]))
    nxt: dict[tuple, list[tuple]] = {}
    for p, q in segs:
        nxt.setdefault(p, []).append(q)
        nxt.setdefault(q, []).append(p)
    loops: list[tuple[list[tuple[float, float]], bool]] = []
    used: set[tuple] = set()
    for start in list(nxt):
        if start in used:
            continue
        chain = [start]
        used.add(start)
        cur = start
        while True:
            options = [q for q in nxt[cur] if q not in used]
            if not options:
                break
            cur = options[0]
            used.add(cur)
            chain.append(cur)
        loops.append(([pts[p] for p in chain], len(chain) > 2 and chain[0] in nxt[chain[-1]]))
    return loops


def section_session(S: Session, bid: str, axis: str, offset: float, name: str | None, profile_unit: str | None = None):
    """A new Profiler session holding the cross-section of a body, in the model's unit, one closed polyline per loop."""
    from ..profiler import templates as TP
    res = S.state.bodies.get(bid)
    if res is None:
        raise ModellerNotFound("there is no body %s" % bid)
    if axis not in PLANE_OF_AXIS:
        raise ModellerError("axis is x, y or z")
    d = S.model.d
    from . import xform as X
    mat = X.world(d["objects"], d["bodies"][bid]["object"])
    world = res.mesh.transformed(lambda p: X.apply(mat, p))
    loops = slice_mesh(world, axis, float(offset))
    if not loops:
        raise ModellerError("the plane %s = %g does not cut %s" % (axis, offset, d["bodies"][bid]["name"]))
    P = TP.build("blank", name or "%s section" % d["bodies"][bid]["name"], profile_unit or d["unit"], None)
    drawn = 0
    for loop, closed in loops:
        if len(loop) < 2:
            continue
        P.run("polyline", {"points": [list(p) for p in loop], "closed": closed})
        drawn += 1
    if not drawn:
        raise ModellerError("the cut leaves nothing to draw")
    return P, {"loops": drawn, "closed_loops": sum(1 for _, c in loops if c), "plane": {"axis": axis, "offset": offset},
               "open_surface": S.state.reports[bid]["class"] != "closed_solid"}
