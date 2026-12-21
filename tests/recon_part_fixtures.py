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


def prism(w: float, d: float, h: float, holes: list[tuple], *, polygon: list[tuple] | None = None, seg: int = 96) -> dict:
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
    return {"vertices": body.vertices.copy(), "faces": body.faces.copy(), "truth": truth, "volume": float(body.volume)}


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
    return {**fx, "vertices": v, "faces": fx["faces"], "truth": t, "transform": R}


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
