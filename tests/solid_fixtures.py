"""Closed solids for the feature-recovery tests and benchmark, made with manifold3d (not with SPADRA's own kernel): named shapes with a known volume, and seeded random parts."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

try:
    import manifold3d as M
except ImportError:                                                     # the same optional library the mesh Booleans need
    M = None                                                            # type: ignore[assignment]


def box(x: float, y: float, z: float, at=(0, 0, 0)):
    return M.Manifold.cube((x, y, z)).translate(at)


def cyl(r: float, h: float, at=(0, 0, 0), n: int = 48, top: float | None = None):
    return M.Manifold.cylinder(h, r, r if top is None else top, n).translate(at)


def prism(points, h: float):
    return M.Manifold.extrude(M.CrossSection([np.array(points, float)]), h)


def turned(points, n: int = 48, angle: float = 360.0):
    return M.Manifold.revolve(M.CrossSection([np.array(points, float)]), n, angle)


def across(m, at):
    """A solid along z turned to lie along x, then moved."""
    return m.rotate((0, 90, 0)).translate(at)


SHAPES = {
    "box": lambda: box(100, 60, 20), "cylinder": lambda: cyl(20, 50), "wedge": lambda: prism([(0, 0), (60, 0), (0, 40)], 30),
    "plate_two_holes": lambda: box(100, 60, 10) - cyl(6, 30, (30, 30, -5)) - cyl(5, 30, (70, 30, 4)),
    "bracket": lambda: prism([(0, 0), (80, 0), (80, 10), (10, 10), (10, 60), (0, 60)], 40) - cyl(6, 30, (0, 0, -5)).rotate((90, 0, 0)).translate((45, 20, 20)),
    "stepped_shaft": lambda: cyl(20, 30) + cyl(12, 40, (0, 0, 30)) + cyl(8, 20, (0, 0, 70)),
    "shaft_with_key": lambda: cyl(20, 30) + cyl(12, 40, (0, 0, 30)) - box(6, 10, 20, (-3, 8, 40)),
    "boss_plate": lambda: box(100, 60, 10) + cyl(15, 20, (50, 30, 5)) - cyl(7, 60, (50, 30, -10)),
    "counterbore": lambda: box(60, 60, 20) - cyl(5, 40, (30, 30, -5)) - cyl(10, 40, (30, 30, 12)),
    "cross_holes": lambda: box(80, 40, 40) - across(cyl(8, 100, (0, 0, -50)), (40, 20, 20)) - cyl(6, 100, (40, 20, -30)),
    "slot_and_hole": lambda: box(100, 40, 30) - box(10, 50, 10, (45, -5, 20)) - across(cyl(5, 200, (0, 0, -100)), (0, 20, 20)),
    "tube": lambda: cyl(30, 60) - cyl(20, 80, (0, 0, -10)),
    "stadium": lambda: cyl(15, 10) + cyl(15, 10, (60, 0, 0)) + box(60, 30, 10, (0, -15, 0)),
    "pocket_with_island": lambda: box(100, 80, 20) - (box(80, 60, 20, (10, 10, 10)) - cyl(10, 40, (50, 40, 0))),
    "half_turn": lambda: turned([(10, 0), (30, 0), (30, 10), (20, 20), (10, 20)], 48, 180.0),
    "ring": lambda: M.Manifold.revolve(M.CrossSection.circle(5, 32).translate((20, 0)), 64),
}


def moved(m, seed: int):
    """The solid turned any way in space and carried off: nothing lines up with the axes any more."""
    r = np.random.default_rng(seed)
    q = np.linalg.qr(r.normal(size=(3, 3)))[0]
    if np.linalg.det(q) < 0:
        q[:, 0] *= -1
    return m.transform(np.column_stack([q, r.normal(size=3) * 50]))


def random_part(seed: int):
    """A plate, angle, disc or wedge with one to five holes, blind holes, pins, slots, pockets and blocks anywhere, also overlapping each other."""
    r = np.random.default_rng(seed)
    w, d, h = r.uniform(60, 160), r.uniform(40, 120), r.uniform(8, 30)
    k = int(r.integers(0, 4))
    m = (box(w, d, h) if k == 0 else prism([(0, 0), (w, 0), (w, d * .4), (w * .4, d * .4), (w * .4, d), (0, d)], h) if k == 1 else cyl(d / 2, h, (d / 2, d / 2, 0), n=int(r.integers(24, 80))) if k == 2
         else prism([(0, 0), (w, 0), (w * .8, d), (w * .2, d)], h))
    for _ in range(int(r.integers(1, 6))):
        c, x, y, q, n = int(r.integers(0, 7)), r.uniform(.15, .85) * w, r.uniform(.15, .85) * d, r.uniform(3, 9), int(r.integers(16, 64))
        if c == 0:
            m -= cyl(q, h * 3, (x, y, -h), n=n)
        elif c == 1:
            m -= cyl(q, h, (x, y, h * r.uniform(.3, .7)), n=n)
        elif c == 2:
            m += cyl(q, h * r.uniform(.5, 1.5) + h * .5, (x, y, h * .5), n=n)
        elif c == 3:
            m -= box(r.uniform(5, 20), d * 3, h, (x, -d, h * r.uniform(.4, .7)))
        elif c == 4:
            m -= box(r.uniform(8, 25), r.uniform(8, 25), h, (x, y, h * r.uniform(.4, .7)))
        elif c == 5:
            m += box(r.uniform(8, 25), r.uniform(8, 25), h * 1.5, (x, y, 0))
        else:
            m -= across(cyl(min(q, h * .3), w * 4, (0, 0, -w), n=n), (0, y, h * .5))
    m = max(m.decompose(), key=lambda s: s.volume())
    return moved(m, seed) if seed % 2 else m


def arrays(m) -> tuple[np.ndarray, np.ndarray]:
    mesh = m.to_mesh64()
    return np.asarray(mesh.vert_properties)[:, :3], np.asarray(mesh.tri_verts).astype(np.int64)


def source(m, scale: float = 1.0) -> dict[str, Any]:
    v, t = arrays(m)
    return {"kind": "mesh", "vertices": (v * scale).tolist(), "faces": t.tolist()}


def volume(v, t) -> float:
    p = np.asarray(v, float)[np.asarray(t)]
    return float(np.einsum("ij,ij->i", p[:, 0], np.cross(p[:, 1], p[:, 2])).sum() / 6)


def polygon_area(r: float, n: int) -> float:
    """The area of a circle drawn with n chords, corners on the circle."""
    return n * r * r * math.sin(2 * math.pi / n) / 2
