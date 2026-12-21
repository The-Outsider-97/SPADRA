"""Synthetic ground-truth parts for feature recovery. Built with trimesh + manifold3d, independently of the Modeller that later rebuilds them, so the comparison is not circular.

Each fixture returns ``{"vertices", "faces", "truth": [holes], "volume"}`` in mm; a hole is ``{"point", "axis", "radius", "range"}`` along +z from z = 0."""
from __future__ import annotations

import math

import numpy as np
import trimesh


def _cyl(radius: float, z0: float, z1: float, x: float, y: float, seg: int = 96) -> trimesh.Trimesh:
    c = trimesh.creation.cylinder(radius=radius, height=z1 - z0, sections=seg)
    c.apply_translation([x, y, (z0 + z1) / 2.0])
    return c


def prism(w: float, d: float, h: float, holes: list[tuple], *, polygon: list[tuple] | None = None, seg: int = 96, bosses: list[tuple] = ()) -> dict:
    """A box (or a convex polygon extruded 0..h) with holes ``(x, y, radius, kind)`` where kind is ``through``, ``top:<depth>`` or ``bottom:<depth>`` (and ``mid:<z0>:<z1>`` for a cavity)."""
    if polygon is None:
        body = trimesh.creation.box(extents=[w, d, h])
        body.apply_translation([w / 2.0, d / 2.0, h / 2.0])
    else:
        from scipy.spatial import ConvexHull
        pts = np.asarray(polygon, float)
        hull = ConvexHull(pts)
        poly = pts[hull.vertices]
        v = np.vstack([np.c_[poly, np.zeros(len(poly))], np.c_[poly, np.full(len(poly), h)]])
        body = trimesh.convex.convex_hull(v)
    return _drill(body, h, holes, seg, bosses)


def _drill(body: trimesh.Trimesh, h: float, holes: list[tuple], seg: int = 96, bosses: list[tuple] = ()) -> dict:
    truth_bosses = []
    for x, y, r, kind in bosses:                                                             # ``top:<height>`` / ``bottom:<height>``: a round pillar standing on a cap, 1 mm sunk into the part
        side, bh = kind.split(":")[0], float(kind.split(":")[1])
        z0, z1 = (h - 1.0, h + bh) if side == "top" else (-bh, 1.0)
        body = trimesh.boolean.union([body, _cyl(r, z0, z1, x, y, seg)], engine="manifold")
        truth_bosses.append({"point": [x, y, 0.0], "axis": [0.0, 0.0, 1.0], "radius": r, "range": [h, h + bh] if side == "top" else [-bh, 0.0]})
    truth = []
    for x, y, r, kind in holes:
        parts = kind.split(":")
        if parts[0] == "through":
            z0, z1 = 0.0, h
        elif parts[0] == "top":
            z0, z1 = h - float(parts[1]), h
        elif parts[0] == "bottom":
            z0, z1 = 0.0, float(parts[1])
        else:
            z0, z1 = float(parts[1]), float(parts[2])
        ex0, ex1 = (z0 - 1.0 if z0 <= 0 else z0), (z1 + 1.0 if z1 >= h else z1)               # tools overshoot the faces they cut through
        body = trimesh.boolean.difference([body, _cyl(r, ex0, ex1, x, y, seg)], engine="manifold")
        truth.append({"point": [x, y, 0.0], "axis": [0.0, 0.0, 1.0], "radius": r, "range": [z0, z1]})
    assert body.is_watertight and body.volume > 0
    return {"vertices": body.vertices.copy(), "faces": body.faces.copy(), "truth": truth, "truth_bosses": truth_bosses, "volume": float(body.volume)}


def _box(x0: float, y0: float, x1: float, y1: float, h: float) -> trimesh.Trimesh:
    b = trimesh.creation.box(extents=[x1 - x0, y1 - y0, h])
    b.apply_translation([(x0 + x1) / 2.0, (y0 + y1) / 2.0, h / 2.0])
    return b


def non_convex_outline(kind: str, a: float, b: float, c: float, d: float) -> list[tuple]:
    """The outline of an L, T, U or Z (stair) footprint, counter-clockwise, from four positive dimensions with c < a and d < b."""
    if kind == "L":
        return [(0, 0), (a, 0), (a, d), (c, d), (c, b), (0, b)]
    if kind == "T":
        return [(0, 0), (a, 0), (a, d), (a / 2 + c / 2, d), (a / 2 + c / 2, b), (a / 2 - c / 2, b), (a / 2 - c / 2, d), (0, d)]
    if kind == "U":
        return [(0, 0), (a, 0), (a, b), (a - (a - c) / 2, b), (a - (a - c) / 2, d), ((a - c) / 2, d), ((a - c) / 2, b), (0, b)]
    if kind == "Z":
        return [(0, 0), (c, 0), (c, d), (a, d), (a, b), (a - c, b), (a - c, b - d), (0, b - d)]
    raise ValueError(kind)


def inside_polygon(poly: list[tuple], x: float, y: float, margin: float) -> bool:
    """True if the point is inside the polygon and at least ``margin`` from every edge."""
    ins, m = False, len(poly)
    for k in range(m):
        (x1, y1), (x2, y2) = poly[k], poly[(k + 1) % m]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            ins = not ins
        dx, dy = x2 - x1, y2 - y1
        t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)))
        if math.hypot(x - (x1 + t * dx), y - (y1 + t * dy)) < margin:
            return False
    return ins


def prism_outline(poly: list[tuple], h: float, holes: list[tuple], *, seg: int = 96, bosses: list[tuple] = ()) -> dict:
    """A (possibly non-convex) polygon extruded 0..h, built independently of the Modeller: the polygon is cut into the boxes of its own grid, which are united by the manifold engine."""
    xs = sorted({p[0] for p in poly})
    ys = sorted({p[1] for p in poly})
    cells = [(xs[i], ys[j], xs[i + 1], ys[j + 1]) for i in range(len(xs) - 1) for j in range(len(ys) - 1)
             if inside_polygon(poly, (xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2, 0.0)]
    body = trimesh.boolean.union([_box(*c, h) for c in cells], engine="manifold")
    body.merge_vertices()
    body.update_faces(body.nondegenerate_faces())
    body.remove_unreferenced_vertices()
    assert body.is_watertight and abs(body.volume - h * _area(poly)) < 1e-6 * h * _area(poly), "the unit of boxes must be the polygon prism"
    return _drill(body, h, holes, seg, bosses)


def _area(poly: list[tuple]) -> float:
    return abs(0.5 * sum(poly[k][0] * poly[(k + 1) % len(poly)][1] - poly[(k + 1) % len(poly)][0] * poly[k][1] for k in range(len(poly))))


def rotated(fx: dict, seed: int) -> dict:
    """The same part under a seeded rigid rotation and translation (truth follows)."""
    rng = np.random.default_rng(seed)
    q = rng.normal(size=4)
    q /= np.linalg.norm(q)
    R = trimesh.transformations.quaternion_matrix(q)
    R[:3, 3] = rng.uniform(-50, 50, 3)
    v = trimesh.transform_points(fx["vertices"], R)
    t = []
    for h in fx["truth"]:
        ax = R[:3, :3] @ np.asarray(h["axis"])
        t.append({"point": trimesh.transform_points([h["point"]], R)[0].tolist(), "axis": ax.tolist(), "radius": h["radius"], "range": list(h["range"])})
    tb = []
    for h in fx.get("truth_bosses", []):
        tb.append({"point": trimesh.transform_points([h["point"]], R)[0].tolist(), "axis": (R[:3, :3] @ np.asarray(h["axis"])).tolist(), "radius": h["radius"], "range": list(h["range"])})
    return {**fx, "vertices": v, "faces": fx["faces"], "truth": t, "truth_bosses": tb, "transform": R}


def to_source(fx: dict, noise: float = 0.0, seed: int = 0, points: bool = False, oriented: bool = True, n: int = 40000) -> dict:
    if not points:
        return {"kind": "mesh", "vertices": fx["vertices"].tolist(), "faces": fx["faces"].tolist()}
    m = trimesh.Trimesh(fx["vertices"], fx["faces"], process=False)
    pts, fid = trimesh.sample.sample_surface(m, n, seed=seed)
    nrm = m.face_normals[fid]
    if noise:
        pts = pts + np.random.default_rng(seed).normal(0, noise, pts.shape)
    out = {"kind": "points", "points": pts.tolist(), "normals": nrm.tolist(), "normals_oriented": oriented}
    return out
