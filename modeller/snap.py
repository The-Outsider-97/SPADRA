"""Snapping and work planes: the maths behind picking a point in the 3D view. The client asks with a point (or a ray); the answer is the nearest snap target and, for a ray,
where it meets the work plane, so what is drawn, what is measured and what is stored agree."""
from __future__ import annotations

import math
from typing import Any

from . import geom as G
from . import xform as X
from .errors import ModellerError
from .model import Model, finite
from .session import Session, op

KINDS = ("vertex", "edge", "face", "grid", "origin", "axis")


def _plane(m: Model, a: dict) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    wp = a.get("plane") or m.d["view"].get("workplane") or {"origin": [0, 0, 0], "normal": [0, 0, 1]}
    n = G.unit(tuple(float(x) for x in wp["normal"]))
    if G.length(n) < 1e-9:
        raise ModellerError("the work plane needs a normal direction")
    return tuple(float(x) for x in wp["origin"]), n                                    # type: ignore[return-value]


@op("snap", "Snap", mutates=False)
def snap(m: Model, a: dict, S: Session):
    """The nearest snap target to a world ``point`` within ``tolerance`` (model units): a vertex, an edge midpoint, a face centre, a grid node on the work plane,
    the origin or a point on an axis. ``kinds`` limits which are considered."""
    p = tuple(float(x) for x in a.get("point") or ())
    if len(p) != 3 or not all(math.isfinite(x) for x in p):
        raise ModellerError("'point' must be three numbers [x, y, z]")
    tol = finite(a.get("tolerance", m.d["view"].get("grid", 100.0) / 2), "tolerance")
    kinds = a.get("kinds") or list(KINDS)
    bad = [k for k in kinds if k not in KINDS]
    if bad:
        raise ModellerError("unknown snap kind %s (use %s)" % (", ".join(map(str, bad)), ", ".join(KINDS)))
    best: dict[str, Any] | None = None

    def offer(kind: str, q, **info):
        nonlocal best
        d = math.dist(p, q)
        if d <= tol and (best is None or d < best["distance"] - 1e-12):
            best = {"kind": kind, "point": [float(c) for c in q], "distance": d, **info}
    objs = m.d["objects"]
    for bid, res in S.state.bodies.items():
        b = m.d["bodies"][bid]
        o = objs[b["object"]]
        if not o["visible"] or not b.get("visible", True):
            continue
        mat = X.world(objs, b["object"])
        mesh = res.mesh
        if "vertex" in kinds:
            for vid, v in mesh.v.items():
                offer("vertex", X.apply(mat, v), body=bid, element=vid)
        if "edge" in kinds:
            for e, _ in mesh.edges().items():
                x, y = e.split("|")
                offer("edge", X.apply(mat, tuple((mesh.v[x][i] + mesh.v[y][i]) / 2 for i in range(3))), body=bid, element=e)
        if "face" in kinds:
            for fid in mesh.f:
                offer("face", X.apply(mat, mesh.face_center(fid)), body=bid, element=fid)
    if "origin" in kinds:
        offer("origin", (0.0, 0.0, 0.0))
    if "axis" in kinds:
        for i, name in enumerate("xyz"):
            q = [0.0, 0.0, 0.0]
            q[i] = p[i]
            offer("axis", q, axis=name)
    if "grid" in kinds and m.d["view"].get("snap", True):
        o, n = _plane(m, a)
        g = float(m.d["view"].get("grid", 100.0))
        if g > 0:
            u = G.unit(G.cross(n, (0.0, 0.0, 1.0)) if abs(n[2]) < 0.99 else (1.0, 0.0, 0.0))
            v = G.cross(n, u)
            rel = G.sub(p, o)
            off = G.dot(rel, n)
            s, t = round(G.dot(rel, u) / g) * g, round(G.dot(rel, v) / g) * g
            q = tuple(o[i] + u[i] * s + v[i] * t for i in range(3))
            offer("grid", q)
    return {"snap": best, "point": best["point"] if best else list(p)}


@op("plane_hit", "Point on work plane", mutates=False)
def plane_hit(m: Model, a: dict, S: Session):
    """Where a ray (``origin``, ``direction``) meets the work plane, optionally snapped to the grid there."""
    ro = tuple(float(x) for x in a.get("origin") or ())
    rd = tuple(float(x) for x in a.get("direction") or ())
    if len(ro) != 3 or len(rd) != 3:
        raise ModellerError("a ray needs an 'origin' and a 'direction', each [x, y, z]")
    o, n = _plane(m, a)
    denom = G.dot(rd, n)
    if abs(denom) < 1e-12:
        return {"hit": None, "reason": "the ray is parallel to the work plane"}
    t = G.dot(G.sub(o, ro), n) / denom
    if t < 0:
        return {"hit": None, "reason": "the work plane is behind the viewpoint"}
    q = tuple(ro[i] + rd[i] * t for i in range(3))
    out = {"hit": list(q), "distance": t}
    if a.get("snap", True) and m.d["view"].get("snap", True):
        out["snapped"] = snap(m, {"point": list(q), "kinds": ["grid"], "plane": {"origin": list(o), "normal": list(n)}, "tolerance": 1e18}, S)["point"]
    return out


@op("set_workplane", "Set work plane")
def set_workplane(m: Model, a: dict, S: Session):
    """The plane new geometry is placed on. ``preset`` is "xy", "xz" or "yz" (through ``origin``), or give ``normal``; ``face`` + ``body`` aligns it to a face."""
    if a.get("face"):
        res = S.state.bodies.get(a.get("body"))
        if res is None or a["face"] not in res.mesh.f:
            raise ModellerError("body %s has no face %s" % (a.get("body"), a["face"]))
        mat = X.world(m.d["objects"], m.body(a["body"])["object"])
        origin = X.apply(mat, res.mesh.face_center(a["face"]))
        n = res.mesh.face_normal(a["face"])
        tip = X.apply(mat, tuple(res.mesh.face_center(a["face"])[i] + n[i] for i in range(3)))
        normal = G.unit(G.sub(tip, origin))
    else:
        origin = tuple(float(x) for x in a.get("origin", [0, 0, 0]))
        normal = {"xy": (0.0, 0.0, 1.0), "xz": (0.0, -1.0, 0.0), "yz": (1.0, 0.0, 0.0)}.get(a.get("preset") or "", None) or tuple(float(x) for x in a.get("normal") or (0, 0, 1))
        if G.length(normal) < 1e-9:
            raise ModellerError("the normal cannot be zero")
        normal = G.unit(normal)
    m.d["view"]["workplane"] = {"origin": [float(x) for x in origin], "normal": [float(x) for x in normal]}
    return {"workplane": m.d["view"]["workplane"]}
