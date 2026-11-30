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
