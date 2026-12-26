"""Horrah temple parts for the library: the temple column (a mixture of the Ionic and Doric orders) and the dome tip (gilded finial).

Column, bottom to top: Ionic base (square plinth, torus, scotia, torus), Doric shaft (20 shallow flutes meeting in sharp edges, with entasis),
Doric annulets and echinus, Ionic volutes on the front and back faces, square abacus. Both models stand on z = 0, centred on x and y, and resize:
the column by ``Height`` and ``Diameter``, the dome tip by ``Height``. Every part is an ordinary closed mesh, so it can be edited in Modeller.
"""
from __future__ import annotations

import math

from .build_models import Builder

COLUMN_H, COLUMN_D, TIP_H = 3450.0, 390.0, 880.0
STONE, GOLD = "#F3ECE0", "#C29B52"


def lathe(profile, segments=48, radius_at=None):
    """A closed solid of revolution about z from a list of (radius, z) going upwards; the two ends are capped. ``radius_at(r, angle)`` may flute it."""
    verts, faces = [], []
    for r, z in profile:
        for i in range(segments):
            a = 2 * math.pi * i / segments
            q = radius_at(r, a, z) if radius_at else r
            verts.append([q * math.cos(a), q * math.sin(a), z])
    for k in range(len(profile) - 1):
        for i in range(segments):
            j = (i + 1) % segments
            faces.append([k * segments + i, k * segments + j, (k + 1) * segments + j, (k + 1) * segments + i])
    for k, up in ((0, False), (len(profile) - 1, True)):
        c = len(verts)
        verts.append([0.0, 0.0, profile[k][1]])
        for i in range(segments):
            a, b = k * segments + i, k * segments + (i + 1) % segments
            faces.append([c, a, b] if up else [c, b, a])
    return verts, faces


def box(w, d, h):
    v = [[x * w / 2, y * d / 2, z * h / 2] for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)]
    return v, [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2], [1, 3, 7, 5]]


def disc_y(radius, depth, segments=40):
    """A cylinder whose axis runs front to back (along y), centred on the origin."""
    v, f = lathe([(radius, -depth / 2), (radius, depth / 2)], segments)
    return [[x, -z, y] for x, y, z in v], f


def spiral(radius, turns=2.25, tube=9.0, sides=8, steps=90, mirror=1.0):
    """A raised volute scroll in the x-z plane (a tapering tube along a spiral), centred on the origin."""
    path = []
    for i in range(steps + 1):
        t = i / steps
        r = radius * (1 - 0.86 * t)
        a = math.pi / 2 + mirror * 2 * math.pi * turns * t
        path.append((r * math.cos(a), r * math.sin(a), tube * (1 - 0.55 * t)))
    verts, faces = [], []
    for i, (x, z, rr) in enumerate(path):
        a, b = path[max(i - 1, 0)], path[min(i + 1, steps)]
        tx, tz = b[0] - a[0], b[1] - a[1]
        n = math.hypot(tx, tz) or 1.0
        nx, nz = -tz / n, tx / n
        for s in range(sides):
            u = 2 * math.pi * s / sides
            verts.append([x + nx * rr * math.cos(u), rr * math.sin(u), z + nz * rr * math.cos(u)])
    for i in range(steps):
        for s in range(sides):
            t = (s + 1) % sides
            faces.append([i * sides + s, i * sides + t, (i + 1) * sides + t, (i + 1) * sides + s])
    faces.append([s for s in range(sides)][::-1])
    faces.append([steps * sides + s for s in range(sides)])
    return verts, faces


def _volume(v, f):
    total = 0.0
    for face in f:
        a = v[face[0]]
        for i in range(1, len(face) - 1):
            b, c = v[face[i]], v[face[i + 1]]
            total += a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0])
    return total / 6.0


class _Sized(Builder):
    """Adds meshes that keep their proportions when the model's parameters change."""

    def __init__(self, name, category, sx, sz, height):
        super().__init__(name, category)
        self.sx, self.sz, self.height = sx, sz, height

    def mesh(self, name, material, verts, faces, at=(0.0, 0.0, 0.0)):
        if _volume(verts, faces) < 0:
            faces = [f[::-1] for f in faces]
        lo = [min(p[i] for p in verts) for i in range(3)]
        hi = [max(p[i] for p in verts) for i in range(3)]
        mid = [(lo[i] + hi[i]) / 2 for i in range(3)]
        oid = self.run("new_object", name=name, parent=self.root, category="detail")["object"]
        self.run("set_object", object=oid, material=material)
        bid = self.run("create_mesh", object=oid, vertices=[[p[i] - mid[i] for i in range(3)] for p in verts], faces=faces, body_name=name)["body"]
        for axis, factor in (("x", self.sx), ("y", self.sx), ("z", self.sz)):
            self.mod(bid, "stretch", factor=factor, axis=axis)
        cx, cy, cz = (at[i] + mid[i] for i in range(3))
        for axis, value in (("x", cx), ("y", cy)):
            if abs(value) > 1e-6:
                self.shift(bid, axis, "%.4f mm * %s" % (abs(value), self.sx), negative=value < 0)
        self.shift(bid, "z", "%.4f mm * %s" % (cz, self.sz))
        return bid


def column() -> "object":
    b = _Sized("Column - Horrah Ionic-Doric", "structure", "(Diameter / %g mm)" % COLUMN_D, "(Height / %g mm)" % COLUMN_H, COLUMN_H)
    b.material("white stone", STONE)
    b.material("gold", GOLD)
    b.param("Height", COLUMN_H, desc="Floor to underside of the entablature", group="Size", lo=1200, hi=8000)
    b.param("Diameter", COLUMN_D, desc="Diameter at the foot of the shaft", group="Size", lo=150, hi=1000)
    r = COLUMN_D / 2
    # Ionic base: square plinth, then torus, scotia and torus turned in one piece with the Doric shaft, annulets and echinus
    b.mesh("Plinth", "white stone", *box(520, 520, 80), at=(0, 0, 40))
    torus = lambda z0, h, core, out: [(core + out * math.sin(math.pi * i / 4), z0 + h * i / 4) for i in range(5)]
    z0, z1 = 236.0, 3170.0
    profile = torus(80, 62, 222, 34) + [(208, 154), (202, 168), (206, 182)] + torus(192, 44, 208, 24)[:-1] + [(207, 235)]
    profile += [(r + (162.0 - r) * t + 6.0 * math.sin(math.pi * t), z0 + (z1 - z0) * t) for t in (i / 6 for i in range(7))]
    for i in range(3):
        profile += [(166 + 5 * i, 3171 + 14 * i), (170 + 5 * i, 3175 + 14 * i), (170 + 5 * i, 3181 + 14 * i), (166 + 5 * i, 3184 + 14 * i)]
    profile += [(178, 3214), (205, 3228), (232, 3250), (248, 3274), (252, 3296), (246, 3310)]

    def flute(rad, a, z):      # 20 shallow flutes with sharp arrises, on the shaft only
        return rad * (1.0 - 0.075 * math.sin(math.pi * ((a * 20 / (2 * math.pi)) % 1.0))) if z0 <= z <= z1 else rad

    b.mesh("Base and fluted shaft", "white stone", *lathe(profile, 60, flute))
    # Ionic volutes: one capital block with a rounded lobe at each side, extruded front to back
    lobe = lambda cx, a0, a1: [(cx + 80 * math.cos(a), 3300 + 80 * math.sin(a)) for a in (a0 + (a1 - a0) * i / 16 for i in range(17))]
    outline = lobe(-243.0, math.pi / 2, 2 * math.pi) + lobe(243.0, math.pi, 2.5 * math.pi)
    n = len(outline)
    verts = [[x, y, z] for y in (-220.0, 220.0) for x, z in outline]
    faces = [list(range(n)), [n + i for i in range(n)][::-1]] + [[i, n + i, n + (i + 1) % n, (i + 1) % n] for i in range(n)]
    b.mesh("Volute capital", "white stone", verts, faces)
    scroll_v, scroll_f = [], []
    for x in (-243.0, 243.0):
        for y in (-222.0, 222.0):
            v, f = spiral(68, sides=5, steps=32, mirror=1.0 if x < 0 else -1.0)
            if _volume(v, f) < 0:
                f = [face[::-1] for face in f]
            scroll_f += [[k + len(scroll_v) for k in face] for face in f]
            scroll_v += [[p[0] + x, p[1] + y, p[2] + 3300] for p in v]
    b.mesh("Volute scrolls", "gold", scroll_v, scroll_f)
    b.mesh("Abacus", "white stone", *box(646, 540, 70), at=(0, 0, 3415))
    return b.S


def dome_tip() -> "object":
    k = "(Height / %g mm)" % TIP_H
    b = _Sized("Dome tip - Horrah finial", "detail", k, k, TIP_H)
    b.material("gold", GOLD)
    b.param("Height", TIP_H, desc="Foot of the collar to the point", group="Size", lo=200, hi=4000)
    ball = lambda c, r, a0, a1: [(r * math.cos(a), c + r * math.sin(a)) for a in (a0 + (a1 - a0) * i / 12 for i in range(13))]
    profile = [(190, 0), (200, 25), (170, 50), (105, 70), (66, 90)]
    profile += ball(210, 132, -1.0, 1.15)
    profile += [(48, 345), (62, 370), (44, 395), (50, 510), (72, 530), (54, 545)]
    profile += ball(650, 112, -0.95, 1.1)
    profile += [(34, 765), (44, 785), (20, 815), (4, TIP_H)]
    b.mesh("Finial", "gold", *lathe(profile, 40))
    return b.S


MODELS = {
    "temple_column": (column, "structure", ["column", "ionic", "doric", "classical", "temple", "horrah"],
                      "Temple column mixing the orders: Ionic base and volutes, Doric fluted shaft and echinus. 3450 mm high, 390 mm at the foot of the shaft."),
    "temple_dome_tip": (dome_tip, "detail", ["finial", "dome", "gold", "temple", "horrah"], "Gilded dome tip: collar, two balls and a point. 880 mm high."),
}
