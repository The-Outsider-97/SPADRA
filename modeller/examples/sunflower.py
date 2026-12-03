"""A parametric sunflower built entirely with Modeller operations (no hand-placed vertices).

One parameter, ``Height``, drives everything. Every length is a fixed fraction of it, so the whole plant scales with it, and the counts (petals, sepals, leaf
pairs) are formulas of it, so a taller plant gets a thicker stem, more petals, more leaves and a bigger head, and the highest point stays at ``Height``.

Construction notes - these are the Modeller tricks the model relies on:

* Object transforms are plain numbers, so nothing here is moved with a transform. Every part is built upright in one frame (origin at the foot of the stem,
  z up) and positioned with *modifiers*, whose arguments are formulas. A parametric translation is two reflections: reflecting about x=a and then x=b moves
  a body by 2(b-a).
* The curved neck is one ``bend`` with the same explicit start/end on the stem and every part of the head. The part beyond ``end`` turns rigidly along the
  tangent, so the head tilts forward and stays glued to the stem at any height. Bodies are symmetric about the bend axis (an even petal count), so they
  all share one bend pivot.
* A petal or leaf outline is a unit-size plane shaped by a ``displacement`` formula (scale free, because it only sees ratios), then stretched to its real
  width and length with parameters.
* Leaves come in pairs: a pair is an ``array_radial`` of two, stacked with ``array_linear``, shrunk with ``taper`` and turned with ``twist`` (each pair
  is rotated against the one below), which is how the lower leaves of a sunflower are arranged.
* The seed pattern on the disc is two crossing logarithmic spirals (21 and 34 arms, the Fibonacci pair) as a ``displacement`` formula; it is scale free too.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

from ..model import Model
from ..session import Session

# fractions of Height (the whole plant is geometrically similar at every Height)
KA = 0.662118    # where the neck starts to bend, as a fraction of Height (solved so the highest petal tip is exactly at Height)
BEND_LEN = 0.24    # length of the curved neck
BEND_DEG = 55.0    # how far the head turns from vertical
UNIT = "1000 mm"   # side of the unit plane an outline is drawn on


def _peak(a: float, b: float) -> float:
    u = a / (a + b)
    return u ** a * (1 - u) ** b


def outline(a: float, b: float) -> str:
    """Formula text: width factor (0..1) of a leaf-like outline along a unit plane, widest a/(a+b) of the way along from the base."""
    u = "((y+500 mm)/%s)" % UNIT
    return "x*(exp(%g*ln(%s+0.001))*exp(%g*ln(1.001-%s))/%.6f-1)" % (a, u, b, u, _peak(a, b))


def build(height_mm: float = 1000.0, ka: float = KA) -> Session:
    S = Session(Model("Sunflower", "mm"))
    populate(S, height_mm, ka)
    return S


def populate(S: Session, height_mm: float = 1000.0, ka: float = KA) -> None:
    """Add the whole sunflower to an empty session (any length unit: Height and its limits are converted from mm)."""
    from ..params import factor
    to_unit = 0.001 / factor(S.model.d["unit"], "length")

    def run(op: str, **a):
        return S.run(op, a)["result"]

    def param(name, expr, ptype="length", desc="", group="Derived"):
        run("define_param", name=name, type=ptype, expression=expr, description=desc, group=group)

    run("define_param", name="Height", type="length", value=height_mm * to_unit, description="Total height of the plant, foot of the stem to the highest petal tip", group="Input", min=100.0 * to_unit, max=6000.0 * to_unit)
    param("StemR", "Height/45", desc="Stem radius at the foot: grows with Height", group="Stem")
    param("StemTaper", "0.6", "number", "Radius at the neck as a fraction of the foot radius", "Stem")
    param("BendStart", "%g*Height" % ka, desc="Height where the neck starts to curve", group="Neck")
    param("BendLen", "%g*Height" % BEND_LEN, desc="Length of the curved part of the neck", group="Neck")
    param("BendAngle", "%g deg" % BEND_DEG, "angle", "How far the head turns away from vertical", "Neck")
    param("NeckLen", "0.05*Height", desc="Straight neck between the bend and the back of the head", group="Neck")
    param("DiscR", "0.052*Height", desc="Radius of the seed disc: grows with Height", group="Head")
    param("DiscT", "0.03*Height", desc="Thickness of the seed disc", group="Head")
    param("HeadZ", "BendStart+BendLen+NeckLen+DiscT/2", desc="Height of the disc centre before the neck is bent", group="Head")
    param("PetalRows", "2", "integer", "Rows of rays", "Head")
    param("PetalsPerRow", "max(8, 4*round(Height/220 mm))", "integer", "Petals in each row: more petals as the plant grows", "Head")
    param("PetalL", "0.085*Height", desc="Petal length", group="Head")
    param("PetalT", "0.0016*Height", desc="Petal thickness", group="Head")
    param("PetalBase", "0.8*DiscR", desc="Radius where petals start", group="Head")
    param("PetalW", "min(0.03*Height, 0.85*2*pi*(PetalBase+0.45*PetalL)/PetalsPerRow)",
          desc="Petal width: at most 85% of the gap between neighbours, so more petals means narrower petals and none cross", group="Head")
    param("SepalL", "0.062*Height", desc="Sepal length", group="Head")
    param("SepalW", "min(0.015*Height, 0.8*2*pi*(0.6*DiscR+0.5*SepalL)/PetalsPerRow)", desc="Sepal width: limited by the gap between neighbours", group="Head")
    param("LeafPairs", "max(2, round(Height/330 mm))", "integer", "Pairs of leaves on the stem", "Leaves")
    param("LeafL", "0.2*Height", desc="Leaf length", group="Leaves")
    param("LeafW", "0.14*Height", desc="Leaf width", group="Leaves")
    param("LeafT", "0.002*Height", desc="Leaf thickness", group="Leaves")
    param("LeafZ0", "0.13*Height", desc="Height of the lowest pair", group="Leaves")
    param("LeafSpan", "0.36*Height", desc="Height between the lowest and the highest pair", group="Leaves")
    param("LeafStep", "LeafSpan/max(LeafPairs-1, 1)", desc="Height between pairs", group="Leaves")
    run("define_param", name="PetalColour", type="color", value="#F4B400", group="Colour")
    run("define_param", name="DiscColour", type="color", value="#3B2412", group="Colour")
    run("define_param", name="GreenColour", type="color", value="#4C7A2E", group="Colour")

    for name, colour in (("stem_green", "#5B8A3A"), ("leaf_green", "#4F8A2B"), ("sepal_green", "#4C7A2E"), ("disc_brown", "#3B2412"), ("petal_yellow", "#F4B400")):
        run("define_material", name=name, colour=colour)
    root = run("new_object", name="Sunflower", category="plant")["object"]

    def part(name, kind, args, material):
        oid = run("new_object", name=name, parent=root, category="plant")["object"]
        run("set_object", object=oid, material=material)
        r = run("create_primitive", kind=kind, object=oid, args=args, body_name=name)
        return r["body"]

    def mod(bid, kind, **args):
        run("add_modifier", body=bid, kind=kind, args=args)

    def shift(bid, axis, distance):
        """Move a body along an axis by a formula (two reflections: about 0, then about half the distance)."""
        mod(bid, "reflection", axis=axis, offset="0 mm")
        mod(bid, "reflection", axis=axis, offset="(%s)/2" % distance)

    def neck_bend(bid):
        mod(bid, "bend", angle="BendAngle", axis="z", toward="x", start="BendStart", end="BendStart+BendLen")

    def unit_plane(name, material, nx, ny):
        return part(name, "plane", {"width": UNIT, "depth": UNIT, "nx": nx, "ny": ny}, material)

    heads = []

    # stem: a cylinder that runs up to the middle of the disc; thick at the foot, slimmer at the neck, then the shared neck bend
    stem = part("Stem", "cylinder", {"radius": "StemR", "height": "HeadZ", "segments": 40, "height_segments": 80}, "stem_green")
    mod(stem, "taper", top_scale="StemTaper", bottom_scale=1.0, axis="z", curve=1.0)
    neck_bend(stem)
    heads.append(stem)

    # seed disc: a unit sphere flattened to the head's proportions, two crossing Fibonacci spirals pressed into it (literal numbers: it is drawn at unit
    # size so the formula is scale free), then scaled to DiscR with parameters
    disc = part("Disc", "sphere", {"radius": "500 mm", "segments": 120, "rings": 48}, "disc_brown")
    mod(disc, "stretch", factor=0.58, axis="z")
    r = "(sqrt(x^2+y^2)+0.01 mm)"
    th = "atan2(y,x+0.001 mm)"
    lr = "ln(%s/1 mm)" % r
    mod(disc, "displacement", formula="9 mm*cos(21*%s+9 rad*%s)*cos(34*%s-15 rad*%s)" % (th, lr, th, lr), along="normal")
    for ax in "xyz":
        mod(disc, "stretch", factor="DiscR/500 mm", axis=ax)
    shift(disc, "z", "HeadZ")
    neck_bend(disc)
    heads.append(disc)

    def petal_row(name, row, tilt_deg, drop, stagger):
        b = unit_plane(name, "petal_yellow", 6, 16)
        mod(b, "displacement", formula=outline(0.65, 0.85), along="x")
        mod(b, "stretch", factor="PetalW/%s" % UNIT, axis="x")
        mod(b, "stretch", factor="PetalL/%s" % UNIT, axis="y")
        mod(b, "bend", angle="%g deg" % tilt_deg, axis="y", toward="z")
        mod(b, "solidify", thickness="PetalT", direction="centre")
        shift(b, "y", "PetalBase+PetalL/2")
        if stagger:
            shift(b, "x", "PetalBase*tan(180 deg/PetalsPerRow)")
        shift(b, "z", "HeadZ-%g*DiscT" % drop)
        mod(b, "array_radial", count="PetalsPerRow", angle=360.0, axis="z", centre=[0, 0, 0], rotate_copies=True)
        neck_bend(b)
        heads.append(b)

    petal_row("Petals front", 1, -16.0, 0.05, False)
    petal_row("Petals back", 2, -34.0, 0.18, True)

    # sepals: green bracts behind the petals, turned back
    sep = unit_plane("Sepals", "sepal_green", 4, 12)
    mod(sep, "displacement", formula=outline(1.1, 1.0), along="x")
    mod(sep, "stretch", factor="SepalW/%s" % UNIT, axis="x")
    mod(sep, "stretch", factor="SepalL/%s" % UNIT, axis="y")
    mod(sep, "bend", angle="-48 deg", axis="y", toward="z")
    mod(sep, "solidify", thickness="PetalT*1.4", direction="centre")
    shift(sep, "y", "0.6*DiscR+SepalL/2")
    shift(sep, "z", "HeadZ-0.38*DiscT")
    mod(sep, "array_radial", count="PetalsPerRow", angle=360.0, axis="z", centre=[0, 0, 0], rotate_copies=True)
    neck_bend(sep)
    heads.append(sep)

    # leaves: pairs of broad pointed leaves, each pair turned a quarter against the one below, smaller towards the top
    leaf = unit_plane("Leaves", "leaf_green", 6, 16)
    mod(leaf, "displacement", formula=outline(0.8, 0.6), along="x")
    mod(leaf, "stretch", factor="LeafW/%s" % UNIT, axis="x")
    mod(leaf, "stretch", factor="LeafL/%s" % UNIT, axis="y")
    mod(leaf, "bend", angle="-22 deg", axis="y", toward="z")
    mod(leaf, "solidify", thickness="LeafT", direction="centre")
    shift(leaf, "y", "0.8*StemR+LeafL/2")
    mod(leaf, "array_radial", count=2, angle=360.0, axis="z", centre=[0, 0, 0], rotate_copies=True)
    mod(leaf, "array_linear", count="LeafPairs", offset=[0, 0, "LeafStep"])
    mod(leaf, "taper", top_scale=0.55, bottom_scale=1.0, axis="z", curve=1.0)
    mod(leaf, "twist", angle="(LeafPairs-1)*90 deg", axis="z")
    shift(leaf, "z", "LeafZ0")


def height_of(S: Session) -> float:
    """Highest point of the plant above the foot of the stem, in mm."""
    top = -1e18
    for bid in S.model.d["bodies"]:
        b = S.run("measure", {"body": bid})["result"]["bounds"]
        top = max(top, b[1][2])
    return top


def _triangles(mesh):
    import numpy as np
    tris = []
    for loop in mesh.f.values():
        pts = [mesh.v[v] for v in loop]
        for i in range(1, len(pts) - 1):
            tris.append((pts[0], pts[i], pts[i + 1]))
    return np.array(tris, dtype=float)


def _inside(points, tris):
    """Which points lie inside a closed triangle mesh (ray cast along +z, counting crossings)."""
    import numpy as np
    out = np.zeros(len(points), dtype=bool)
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    e1, e2 = b - a, c - a
    d = np.array([0.1234, 0.2345, 0.9633])
    d = d / np.linalg.norm(d)
    h = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(det) > 1e-12
    for i, p in enumerate(points):
        s = p - a
        u = np.einsum("ij,ij->i", s, h) / np.where(ok, det, 1.0)
        q = np.cross(s, e1)
        v = (q @ d) / np.where(ok, det, 1.0)
        t = np.einsum("ij,ij->i", e2, q) / np.where(ok, det, 1.0)
        hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 1e-9)
        out[i] = int(hit.sum()) % 2 == 1
    return out


def attachment_report(S: Session) -> list[dict]:
    """For every separate piece of the plant (each petal, sepal and leaf, the disc, the stem) whether it is attached: some vertex of it lies inside the solid of
    the stem or of the disc (the disc and the stem are checked against each other). A piece that does not is floating."""
    import numpy as np
    names = {b["name"]: bid for bid, b in S.model.d["bodies"].items()}
    meshes = {n: S.state.bodies[bid].mesh for n, bid in names.items()}
    tris = {n: _triangles(meshes[n]) for n in ("Stem", "Disc")}
    rep = []
    for name, mesh in meshes.items():
        parent: dict = {v: v for v in mesh.v}

        def find(v):
            while parent[v] != v:
                parent[v] = parent[parent[v]]
                v = parent[v]
            return v
        for loop in mesh.f.values():
            for v in loop[1:]:
                parent[find(v)] = find(loop[0])
        comps: dict = {}
        for v in mesh.v:
            comps.setdefault(find(v), []).append(v)
        against = [n for n in ("Stem", "Disc") if n != name]
        for vs in comps.values():
            pts = np.array([mesh.v[v] for v in vs], dtype=float)
            touching = any(_inside(pts, tris[n]).any() for n in against)
            if not touching and name in ("Stem", "Disc"):       # a core part may instead swallow vertices of the other one
                other = np.array(list(meshes[against[0]].v.values()), dtype=float)
                touching = bool(_inside(other[::5], tris[name]).any())
            rep.append({"part": name, "vertices": len(vs), "attached": bool(touching)})
    return rep


if __name__ == "__main__":
    from .. import sgeo_io
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("sunflower.sgeo")
    S = build(float(sys.argv[2]) if len(sys.argv) > 2 else 1000.0)
    res = sgeo_io.save(S, str(out), overwrite=True)
    print("saved", res["path"], res["bytes"], "bytes; height", round(height_of(S), 3), "mm")
