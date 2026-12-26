"""The modifier stack: the registry of features, argument resolution, and the incremental, dependency-aware evaluator.

A body is a *base shape* (a parametric primitive, an editable mesh, a profile, a loft or a sweep) followed by an ordered stack of modifiers. Evaluating a
body replays the stack on the base and yields a :class:`geom.PolyMesh`; nothing in the stack is destructive, so a person can reorder, disable, rename,
duplicate, remove or edit any step and the result is regenerated.

**Incremental.** Every step is cached under a key made of the previous step's key, the modifier kind and its *resolved* arguments (formulas already
evaluated). Change one parameter and only the steps whose resolved arguments (or inputs) changed are recomputed; the rest are served from the cache
(``Evaluator.stats`` counts both, which the tests assert). A step that reads another body (boolean operand, morph target, surface array) folds that body's
key into its own.

**Honest results.** Each modifier declares whether it keeps the shape exact (``polyhedral``) or yields an approximation of a smooth ideal
(``approximation``); the body reports the weakest class its stack contains. An operation that cannot be done here (the Boolean needs ``manifold3d``) raises
``ModellerUnavailable`` naming what is missing; it never falls back to something that looks like it worked.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from collections import OrderedDict
from typing import Any, Callable

from . import bevel as BV
from . import construct as C
from . import deform as D
from . import brep as BR
from . import feature as FT
from . import geom as G
from . import lineage as LN
from . import nurbs as NB
from . import surface as S
from . import xform as X
from .errors import ModellerError, ModellerNotFound, ModellerUnavailable
from .geom import PolyMesh
from .model import LEGACY_NAMES, Model, is_expr

FACES = "faces"
BASES: dict[str, dict] = {
    "mesh": {"label": "Editable mesh", "args": {}},
    "link": {"label": "Linked copy", "args": {}},
    "profile": {"label": "Profile", "args": {}},
    "loft": {"label": "Loft", "args": {"caps": ("boolean", True), "closed": ("boolean", True)}},
    "brep": {"label": "B-rep solid", "args": {"segments": ("integer", 48)}},
    "nurbs": {"label": "NURBS surface", "args": {"u_samples": ("integer", 24), "v_samples": ("integer", 24)}},
    "sketch_extrude": {"label": "Sketch extrusion", "args": {"start": ("position", 0.0), "height": ("length", 100.0), "radius": ("length", None), "width": ("length", None),
                                                             "depth": ("length", None), "margin": ("length", 0.0), "round_segments": ("integer", None), "segments": ("integer", None)}},
    "sketch_revolve": {"label": "Sketch revolution", "args": {"angle": ("angle", 360.0), "segments": ("integer", None), "turn_segments": ("integer", None)}},
    "sgeo_brep": {"label": "Imported B-rep", "args": {"segments": ("integer", 48)}},
    "sweep": {"label": "Sweep", "args": {"twist": ("angle", 0.0), "scale_end": ("number", 1.0), "closed_path": ("boolean", False), "caps": ("boolean", True)}},
}
AXIS = "choice:x|y|z"


def _m(label: str, category: str, args: dict, fn: Callable, exact: bool, doc: str = "") -> dict:
    return {"label": label, "category": category, "args": args, "fn": fn, "exact": exact, "doc": doc}


MODIFIERS: dict[str, dict] = {}


def register(kind: str, label: str, category: str, args: dict, exact: bool, doc: str = ""):
    def deco(fn):
        MODIFIERS[kind] = _m(label, category, args, fn, exact, doc)
        return fn
    return deco


# ------------------------------------------------------------------------------------------------------------ construction
@register("extrude", "Extrude", "Construction", {FACES: ("faces", None), "distance": ("length", 1000.0), "direction": ("vec3n", [0.0, 0.0, 0.0]), "cap": ("boolean", True),
                                                 "scale_top": ("number", 1.0)}, True, "Push the chosen faces (all faces of a profile) out into a solid. A zero direction means along each face's normal.")
def _extrude(mesh, a, ctx):
    d = a["direction"] if any(abs(x) > 1e-12 for x in a["direction"]) else None
    return C.extrude(mesh, a[FACES], a["distance"], d, cap=a["cap"], scale_top=a["scale_top"])


@register("revolve", "Revolve", "Construction", {FACES: ("faces", None), "angle": ("angle", 360.0), "segments": ("integer", 32), "axis_point": ("vec3l", [0.0, 0.0, 0.0]),
                                                 "axis_dir": ("vec3n", [0.0, 0.0, 1.0]), "cap": ("boolean", True)}, False, "Spin the faces of a profile about an axis.")
def _revolve(mesh, a, ctx):
    return C.revolve(mesh, a[FACES], a["axis_point"], a["axis_dir"], a["angle"], a["segments"], cap=a["cap"])


# ---------------------------------------------------------------------------------------------------------- surface modelling
@register("subdivision", "Subdivision", "Surface", {"levels": ("integer", 1)}, False, "Catmull-Clark subdivision: a smooth approximation of the limit surface.")
def _subdiv(mesh, a, ctx):
    return S.subdivide(mesh, a["levels"])


@register("smooth", "Smooth", "Surface", {"iterations": ("integer", 1), "factor": ("number", 0.5), "pin_boundary": ("boolean", True)}, False)
def _smooth(mesh, a, ctx):
    return S.smooth(mesh, a["iterations"], a["factor"], a["pin_boundary"]), None


@register("inset", "Inset", "Surface", {FACES: ("faces", None), "distance": ("length", 50.0)}, True)
def _inset(mesh, a, ctx):
    return S.inset(mesh, a[FACES], a["distance"])


@register("offset", "Offset", "Surface", {FACES: ("faces", None), "distance": ("length", 50.0)}, True, "Move the chosen faces along their normals.")
def _offset(mesh, a, ctx):
    return S.offset_faces(mesh, a[FACES], a["distance"]), None


# ---------------------------------------------------------------------------------------------------------------- deformation
@register("bend", "Bend", "Deformation", {"angle": ("angle", 30.0), "axis": (AXIS, "z"), "toward": (AXIS, "x"), "start": ("length", None), "end": ("length", None)}, False)
def _bend(mesh, a, ctx):
    return D.bend(mesh, a["angle"], a["axis"], a["toward"], a["start"], a["end"]), None


@register("twist", "Twist", "Deformation", {"angle": ("angle", 45.0), "axis": (AXIS, "z"), "start": ("length", None), "end": ("length", None), "bias": ("number", 1.0)}, False,
          "Rotate cross-sections progressively. The mesh needs enough segments along the axis to follow the twist.")
def _twist(mesh, a, ctx):
    return D.twist(mesh, a["angle"], a["axis"], a["start"], a["end"], None, a["bias"]), None


@register("taper", "Taper", "Deformation", {"top_scale": ("number", 0.75), "bottom_scale": ("number", 1.0), "axis": (AXIS, "z"), "curve": ("number", 1.0)}, True)
def _taper(mesh, a, ctx):
    return D.taper(mesh, a["top_scale"], a["axis"], a["bottom_scale"], None, None, None, a["curve"]), None


@register("stretch", "Stretch", "Deformation", {"factor": ("number", 1.5), "axis": (AXIS, "z"), "preserve_volume": ("boolean", False)}, True)
def _stretch(mesh, a, ctx):
    return D.stretch(mesh, a["factor"], a["axis"], None, a["preserve_volume"]), None


@register("skew", "Skew", "Deformation", {"angle": ("angle", 15.0), "axis": (AXIS, "z"), "toward": (AXIS, "x")}, True)
def _skew(mesh, a, ctx):
    return D.skew(mesh, a["angle"], a["axis"], a["toward"]), None


@register("lattice", "Lattice", "Deformation", {"divisions": ("vec3n", [2, 2, 2]), "offsets": ("offsets", [])}, False, "Free-form deformation through a Bezier lattice over the bounding box.")
def _lattice(mesh, a, ctx):
    return D.lattice(mesh, a["divisions"], a["offsets"]), None


# ------------------------------------------------------------------------------------------------------------------ thickness
@register("solidify", "Solidify", "Thickness", {"thickness": ("length", 100.0), "direction": ("choice:inside|outside|centre", "inside"), "even": ("boolean", True)}, True,
          "Give a surface thickness (a hollow shell for a closed one).")
def _solidify(mesh, a, ctx):
    return S.solidify(mesh, a["thickness"], a["direction"], a["even"])


@register("shell", "Shell", "Thickness", {"thickness": ("length", 100.0), "open_faces": ("faces", [])}, True, "Hollow a solid inwards, leaving the listed faces open.")
def _shell(mesh, a, ctx):
    return S.shell(mesh, a["thickness"], a["open_faces"])


# --------------------------------------------------------------------------------------------------------------------- boolean
@register("boolean", "Boolean", "Boolean", {"operation": ("choice:union|subtract|intersect", "subtract"), "operand": ("body", None)}, False,
          "Combine with another body. Uses SGEO's mesh Boolean (needs trimesh and manifold3d); the result is a tessellated solid.")
def _boolean(mesh, a, ctx):
    other = ctx.operand(a["operand"])
    if ctx.model.d.get(LEGACY_NAMES):
        return boolean_meshes(mesh, other, a["operation"]), {"faces": {}, "unresolved": "a Boolean rebuilds the surface: face references into this body must be rebound"}
    return boolean_named(mesh, other, a["operation"], a["operand"], ctx.model.d["tolerance"])


def boolean_named(a: PolyMesh, b: PolyMesh, operation: str, operand: str, tolerance: float) -> tuple[PolyMesh, dict]:
    """The Boolean with every face named after the operand face it lies on, and the record of where each source face went (see ``lineage``). Corners closer than the model's tolerance are one."""
    vertices, faces, joined = LN.heal(*_boolean_geometry(a, b, operation, tolerance), tolerance)
    mesh, remap = LN.name_result(a, b, vertices, faces, operand)
    return mesh, {**remap, "joined_corners": joined}


def boolean_meshes(a: PolyMesh, b: PolyMesh, operation: str) -> PolyMesh:
    """The Boolean as numbered triangles (``bool:<n>``): how models saved before lineage names were evaluated. Only those models still use it."""
    vertices, faces = _boolean_geometry(a, b, operation)
    out = PolyMesh()
    for i, p in enumerate(vertices):
        out.vertex("x%d" % i, p)
    for k, f in enumerate(faces):
        out.face("bool:%d" % k, ["x%d" % i for i in f])
    return out


def _boolean_geometry(a: PolyMesh, b: PolyMesh, operation: str, tolerance: float | None = None) -> tuple[list, list]:
    """SGEO's Boolean of two closed surfaces. With a ``tolerance``, a result SGEO refuses because surfaces that nearly coincide left triangles without area is repaired within that tolerance
    (see ``lineage.heal``) and handed to SGEO's own validation again; what still fails is refused as before."""
    from src.utils.spatial_formats.common.errors import DependencyUnavailableError, SpatialFormatError
    from src.utils.spatial_formats.common.transforms import IDENTITY
    from src.utils.spatial_formats.sgeo import modifier_ops as MO
    for name, m in (("this body", a), ("the operand", b)):
        e = m.edges()
        if not m.f or any(len(v) != 2 for v in e.values()):
            raise ModellerError("a Boolean needs closed solids; %s is an open surface" % name)

    def rec(m: PolyMesh) -> dict:
        t = G.triangulate(m)
        return {"geometry": {"kind": "mesh", "vertices": t["vertices"], "faces": t["triangles"]}}
    op = {"union": "union", "subtract": "subtract", "intersect": "intersect"}[operation]
    mod = {"kind": "sgeo.boolean", "parameters": {"operation": op}, "evaluation_policy": {"mode": "tolerance_controlled"}}
    try:
        geometry, details = MO._boolean(rec(a), [rec(b)], mod, IDENTITY, [IDENTITY])
    except DependencyUnavailableError as exc:
        raise ModellerUnavailable("%s: the Boolean modifier cannot run in this installation (install trimesh and manifold3d); nothing was changed" % exc,
                                  details={"missing": ["trimesh", "manifold3d"]})
    except SpatialFormatError as exc:
        geometry = _repaired(MO, rec(a), rec(b), op, tolerance) if tolerance else None
        if geometry is None:
            raise ModellerError("the Boolean could not make a valid solid: %s" % exc)
    if geometry is None:
        raise ModellerError("the Boolean result is empty (the bodies %s)" % ("do not overlap" if operation == "intersect" else "cancel out"))
    return geometry["vertices"], geometry["faces"]


def _repaired(MO, first: dict, second: dict, op: str, tolerance: float) -> dict | None:
    import trimesh
    from src.utils.spatial_formats.common.errors import SpatialFormatError
    try:
        raw = MO.manifold_boolean(MO._to_trimesh(first)[0], MO._to_trimesh(second)[0], {"union": "union", "subtract": "difference", "intersect": "intersection"}[op])
        v, t, joined = LN.heal(raw.vertices.tolist(), raw.faces.tolist(), tolerance)
        return MO._from_trimesh(trimesh.Trimesh(vertices=v, faces=t, process=False)) if joined else None
    except (SpatialFormatError, ValueError, RuntimeError):
        return None


# -------------------------------------------------------------------------------------------------------------------- repetition
@register("array_linear", "Linear array", "Repetition", {"count": ("integer", 3), "offset": ("vec3l", [1000.0, 0.0, 0.0])}, True)
def _al(mesh, a, ctx):
    return D.array_linear(mesh, a["count"], a["offset"]), None


@register("array_grid", "Grid array", "Repetition", {"counts": ("vec3n", [3, 3, 1]), "spacing": ("vec3l", [1000.0, 1000.0, 1000.0])}, True)
def _ag(mesh, a, ctx):
    return D.array_grid(mesh, a["counts"], a["spacing"]), None


@register("array_radial", "Radial array", "Repetition", {"count": ("integer", 6), "angle": ("angle", 360.0), "axis": (AXIS, "z"), "centre": ("vec3l", [0.0, 0.0, 0.0]),
                                                         "rotate_copies": ("boolean", True)}, True)
def _ar(mesh, a, ctx):
    return D.array_radial(mesh, a["count"], a["angle"], a["axis"], a["centre"], a["rotate_copies"]), None


@register("array_path", "Path array", "Repetition", {"count": ("integer", 5), "path": ("points", [[0.0, 0.0, 0.0], [5000.0, 0.0, 0.0]]), "align": ("boolean", False)}, True)
def _ap(mesh, a, ctx):
    return D.array_path(mesh, a["count"], a["path"], a["align"]), None


@register("array_surface", "Surface array", "Repetition", {"target": ("body", None), "align": ("boolean", True), "max_instances": ("integer", 500)}, True,
          "One copy at the centre of each face of another body.")
def _asf(mesh, a, ctx):
    target = ctx.operand(a["target"])
    if len(target.f) > a["max_instances"]:
        raise ModellerError("the target has %d faces; the limit for this array is %d (raise 'max_instances' deliberately)" % (len(target.f), a["max_instances"]))
    out = PolyMesh()
    base = mesh.bounds()
    origin = tuple((base[0][i] + base[1][i]) / 2 for i in range(3)) if base else (0.0, 0.0, 0.0)
    for k, fid in enumerate(target.f):
        c, n = target.face_center(fid), target.face_normal(fid)
        ax = (0.0, 0.0, 1.0)
        v = G.cross(ax, n)
        s, cth = G.length(v), G.dot(ax, n)
        if not a["align"] or s < 1e-12:
            rot = (lambda p, f=-1.0 if (a["align"] and cth < 0) else 1.0: (p[0], p[1] * f, p[2] * f))
        else:
            kx = G.unit(v)

            def rot(p, kx=kx, s=s, cth=cth):
                r = G.sub(p, origin)
                th_c, th_s = cth, s
                rr = G.add(G.add(G.mul(r, th_c), G.mul(G.cross(kx, r), th_s)), G.mul(kx, G.dot(kx, r) * (1 - th_c)))
                return G.add(origin, rr)
        D._copy_into(out, mesh, "@%s" % fid, lambda p, c=c, rot=rot: G.add(G.sub(rot(p), origin), c))
    if not out.f:
        raise ModellerError("the target body has no faces to place copies on")
    return out, {"faces": {}}


# ----------------------------------------------------------------------------------------------------------------------- symmetry
@register("mirror", "Mirror", "Symmetry", {"axis": (AXIS, "x"), "offset": ("length", 0.0), "keep_original": ("boolean", True), "weld": ("boolean", True)}, True)
def _mirror(mesh, a, ctx):
    return D.mirror(mesh, a["axis"], a["offset"], a["keep_original"], a["weld"]), None


@register("symmetry", "Symmetry", "Symmetry", {"axis": (AXIS, "x"), "offset": ("length", 0.0)}, True, "Complete a half model: the mirrored half is joined at the plane.")
def _symmetry(mesh, a, ctx):
    return D.mirror(mesh, a["axis"], a["offset"], True, True), None


@register("reflection", "Reflection", "Symmetry", {"axis": (AXIS, "x"), "offset": ("length", 0.0)}, True, "Reflect the body across a plane (no copy kept).")
def _reflection(mesh, a, ctx):
    return D.mirror(mesh, a["axis"], a["offset"], False, False), None


# ----------------------------------------------------------------------------------------------------------------------- topology
@register("weld", "Weld", "Topology", {"distance": ("length", 1.0)}, True)
def _weld(mesh, a, ctx):
    return S.weld(mesh, a["distance"])


@register("triangulate", "Triangulate", "Topology", {}, True)
def _tri(mesh, a, ctx):
    return S.triangulate_mesh(mesh)


@register("dissolve", "Dissolve", "Topology", {"angle": ("angle", 1.0)}, True, "Merge neighbouring faces that lie in the same plane.")
def _dissolve(mesh, a, ctx):
    return S.dissolve(mesh, a["angle"])


@register("bridge", "Bridge", "Topology", {"first": ("ids", []), "second": ("ids", []), "twist": ("integer", 0)}, True, "Join two open boundary loops with a band of faces.")
def _bridge(mesh, a, ctx):
    return S.bridge(mesh, a["first"], a["second"], a["twist"])


# ----------------------------------------------------------------------------------------------------------------------- edges
def _bevel(mesh, a, ctx, mode: str, size: float, segments: int, profile: str = "round"):
    out, rep = BV.bevel(mesh, mode=mode, size=size, segments=segments, faces=a[FACES], angle=a["angle"], profile=profile)
    return out, {"faces": rep["faces"], "unresolved": rep["unresolved"]}


@register("chamfer", "Chamfer", "Edges", {FACES: ("faces", None), "width": ("length", 50.0), "angle": ("angle", 30.0)}, True,
          "Cut a flat bevel on sharp edges: 'width' is how far the cut reaches along each face. Edges of the selected faces (all edges when none are selected) that turn the surface by at least 'angle'.")
def _chamfer(mesh, a, ctx):
    return _bevel(mesh, a, ctx, "chamfer", a["width"], 1)


@register("bevel", "Bevel", "Edges", {FACES: ("faces", None), "width": ("length", 50.0), "segments": ("integer", 4), "profile": ("choice:round|flat", "round"), "angle": ("angle", 30.0)}, False,
          "Cut a bevel with several slices on sharp edges: 'width' is how far it reaches along each face; a round profile is tangent to both faces (the result is polygonal).")
def _bevel_mod(mesh, a, ctx):
    return _bevel(mesh, a, ctx, "bevel", a["width"], a["segments"], a["profile"])


@register("fillet", "Fillet", "Edges", {FACES: ("faces", None), "radius": ("length", 50.0), "segments": ("integer", 6), "angle": ("angle", 30.0)}, False,
          "Round sharp edges with a circular arc of the given radius, tangent to both faces (the arc is made of 'segments' flat slices).")
def _fillet(mesh, a, ctx):
    return _bevel(mesh, a, ctx, "fillet", a["radius"], a["segments"])


# ---------------------------------------------------------------------------------------------------------------------- advanced
@register("displacement", "Displacement", "Advanced", {"formula": ("text", "0 mm"), "along": ("choice:normal|x|y|z", "normal")}, False,
          "Move every vertex by the value of a formula of its position (x, y, z as lengths).")
def _disp(mesh, a, ctx):
    from .params import factor
    return S.displace(mesh, a["formula"], factor(ctx.unit, "length"), 1.0, a["along"]), None


@register("morph", "Surface morph", "Advanced", {"target": ("body", None), "amount": ("number", 0.5)}, False, "Blend towards another body with identical topology.")
def _morph(mesh, a, ctx):
    return S.morph(mesh, ctx.operand(a["target"]), a["amount"]), None


@register("curve_deform", "Curve deformation", "Advanced", {"path": ("points", [[0.0, 0.0, 0.0], [0.0, 0.0, 5000.0]]), "axis": (AXIS, "z")}, False,
          "Carry the body along a 3D curve: its length axis follows the path (parallel-transport frames).")
def _curve(mesh, a, ctx):
    ax = D._axis(a["axis"])
    p_a, p_b, p_c = D._perm(ax)
    lo, hi = D._extent(mesh, ax, None, None)
    pts = [tuple(p) for p in a["path"]]
    fr = C._frames(pts, False)
    lens = [0.0]
    for u, v in zip(pts, pts[1:]):
        lens.append(lens[-1] + G.length(G.sub(v, u)))
    total = lens[-1]
    cen = D._centre(mesh, None)

    def f(p):
        s = min(max((p[ax] - lo) / (hi - lo), 0.0), 1.0) * total
        i = max(k for k in range(len(lens) - 1) if lens[k] <= s + 1e-12) if len(lens) > 1 else 0
        i = min(i, len(pts) - 2)
        t = (s - lens[i]) / max(lens[i + 1] - lens[i], 1e-300)
        pos = G.lerp(pts[i], pts[i + 1], t)
        nrm = G.unit(G.lerp(fr[i][1], fr[i + 1][1], t))
        bn = G.unit(G.lerp(fr[i][2], fr[i + 1][2], t))
        return G.add(pos, G.add(G.mul(nrm, p[p_b] - cen[p_b]), G.mul(bn, p[p_c] - cen[p_c])))
    return mesh.transformed(f), None


# -------------------------------------------------------------------------------------------------------- argument resolution
def _num(v: Any, what: str, owner: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ModellerError("%s: '%s' must be a finite number" % (owner, what), details={"owner": owner, "arg": what})
    return float(v)


def resolve(reg: dict, raw: dict, owner: str, ev) -> dict:
    """Literal arguments with every formula replaced by its evaluated value, defaults filled in and each value checked against its declared type."""
    out: dict[str, Any] = {}
    unknown = set(raw) - set(reg)
    if unknown:
        raise ModellerError("%s: unknown argument %s" % (owner, ", ".join(sorted(unknown))), details={"owner": owner, "known": sorted(reg)})
    for name, (typ, default) in reg.items():
        v = raw.get(name, default)
        if is_expr(v):
            v = ev.args[(owner, name)]
        elif isinstance(v, list) and typ in ("vec3l", "vec3n"):
            v = [ev.args[(owner, name, i)] if is_expr(c) else c for i, c in enumerate(v)]
        t = typ
        if v is None:
            if default is None or t in ("faces", "length") and default is None:
                out[name] = None
                continue
            raise ModellerError("%s: '%s' is required" % (owner, name), details={"owner": owner, "arg": name})
        if t in ("length", "angle", "number"):
            out[name] = _num(v, name, owner)
        elif t == "integer":
            x = _num(v, name, owner)
            if abs(x - round(x)) > 1e-9:
                raise ModellerError("%s: '%s' must be a whole number" % (owner, name), details={"owner": owner, "arg": name})
            out[name] = int(round(x))
        elif t == "boolean":
            if not isinstance(v, bool):
                raise ModellerError("%s: '%s' must be true or false" % (owner, name), details={"owner": owner, "arg": name})
            out[name] = v
        elif t in ("vec3l", "vec3n"):
            if not isinstance(v, (list, tuple)) or len(v) != 3:
                raise ModellerError("%s: '%s' must be three numbers" % (owner, name), details={"owner": owner, "arg": name})
            out[name] = [_num(c, name, owner) for c in v]
            if name in ("divisions", "counts"):
                out[name] = [int(round(c)) for c in out[name]]
        elif t.startswith("choice:"):
            if v not in t[7:].split("|"):
                raise ModellerError("%s: '%s' must be one of %s" % (owner, name, ", ".join(t[7:].split("|"))), details={"owner": owner, "arg": name})
            out[name] = v
        elif t == "faces":
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise ModellerError("%s: '%s' is a list of face ids (or empty for all faces)" % (owner, name))
            out[name] = list(v) if (v or name != FACES) else None
        elif t == "ids":
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise ModellerError("%s: '%s' is a list of vertex ids" % (owner, name))
            out[name] = list(v)
        elif t == "points":
            if not isinstance(v, list) or not 2 <= len(v) <= 4096:
                raise ModellerError("%s: '%s' is a list of 2 to 4096 points" % (owner, name))
            out[name] = [[_num(c, name, owner) for c in p] for p in v]
            if any(len(p) != 3 for p in out[name]):
                raise ModellerError("%s: every point of '%s' is [x, y, z]" % (owner, name))
        elif t == "body":
            if not isinstance(v, str):
                raise ModellerError("%s: '%s' names a body" % (owner, name))
            out[name] = v
        elif t == "text":
            if not isinstance(v, str) or len(v) > 512 or "\n" in v:
                raise ModellerError("%s: '%s' is one line of text (up to 512 characters)" % (owner, name))
            out[name] = v
        elif t == "offsets":
            if not isinstance(v, list) or len(v) > 512:
                raise ModellerError("%s: '%s' is a list of offsets" % (owner, name))
            out[name] = v
        else:
            raise ModellerError("internal: unknown argument type %r" % t)
    return out


# ------------------------------------------------------------------------------------------------------------------- evaluation
class BodyResult:
    def __init__(self) -> None:
        self.mesh: PolyMesh | None = None
        self.steps: list[dict] = []
        self.remaps: list[tuple[str, dict]] = []
        self.exact = True
        self.key = ""
        self.error: str | None = None


class _Ctx:
    def __init__(self, evaluator: "Evaluator", model: Model, ev, bid: str, trail: tuple[str, ...]):
        self.evaluator, self.model, self.ev, self.bid, self.trail = evaluator, model, ev, bid, trail
        self.unit = model.unit
        self.deps: list[str] = []

    def operand(self, other: str) -> PolyMesh:
        """The evaluated mesh of another body, brought into this body's object space."""
        if other == self.bid:
            raise ModellerError("a body cannot use itself as an operand", details={"body": other})
        if other in self.trail:
            raise ModellerError("bodies depend on each other in a circle (%s)" % " -> ".join(self.trail + (other,)), details={"cycle": list(self.trail + (other,))})
        if other not in self.model.d["bodies"]:
            raise ModellerNotFound("the operand body %s does not exist" % other)
        res = self.evaluator.body(self.model, other, self.ev, self.trail + (self.bid,))
        objs = self.model.d["objects"]
        mine, theirs = self.model.d["bodies"][self.bid]["object"], self.model.d["bodies"][other]["object"]
        if mine == theirs:
            self.deps.append([res.key, None])
            return res.mesh                                                                                  # type: ignore[return-value]
        mat = X.matmul(X.invert_affine(X.world(objs, mine)), X.world(objs, theirs))
        self.deps.append([res.key, [round(x, 9) for x in X.flat(mat)]])                                      # the operand's place relative to this body is part of the result
        out = res.mesh.transformed(lambda p: X.apply(mat, p))                                                # type: ignore[union-attr]
        if X.det3(mat) < 0:
            out.flip()
        return out


class Evaluator:
    """Evaluates bodies with a bounded cache. One per session; thread-safety is the session's lock."""

    def __init__(self, capacity: int = 512) -> None:
        self.cache: "OrderedDict[str, tuple[PolyMesh, dict | None]]" = OrderedDict()
        self.capacity = capacity
        self.stats = {"computed": 0, "reused": 0}

    def clear(self) -> None:
        self.cache.clear()

    def _get(self, key: str):
        hit = self.cache.get(key)
        if hit is not None:
            self.cache.move_to_end(key)
        return hit

    def _put(self, key: str, mesh: PolyMesh, remap: dict | None) -> None:
        self.cache[key] = (mesh, remap)
        while len(self.cache) > self.capacity:
            self.cache.popitem(last=False)

    @staticmethod
    def _key(*parts: Any) -> str:
        return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False).encode()).hexdigest()

    def body(self, model: Model, bid: str, ev, trail: tuple[str, ...] = ()) -> BodyResult:
        b = model.body(bid)
        res = BodyResult()
        base = b["base"]
        kind = base["kind"]
        reg = G.PRIMITIVES.get(kind, {}).get("args") or BASES.get(kind, {}).get("args")
        if reg is None:
            raise ModellerError("body %s has an unknown base shape %r" % (bid, kind), details={"body": bid})
        raw_args = base.get("args") or {}
        args = _resolve_base(reg, raw_args, bid, ev)
        data = {k: base[k] for k in ("mesh", "profile", "sections", "path", "surface", "brep", "sketch") if k in base}
        link_exact = None
        if kind == "link":
            src = base.get("source")
            if src not in model.d["bodies"]:
                raise ModellerError("the linked copy %s points at a body that no longer exists (%s)" % (bid, src), details={"body": bid})
            if src == bid or src in trail:
                raise ModellerError("linked copies depend on each other in a circle (%s)" % " -> ".join(trail + (bid, src)), details={"cycle": list(trail + (bid, src))})
            source = self.body(model, src, ev, trail + (bid,))                       # the source's own geometry, in its own object space: the copy places it with its own transform
            data = {"source_key": source.key}
            link_exact = source.exact
        key = self._key("base", kind, args, data)
        hit = self._get(key)
        if hit is None and kind == "link":
            mesh = source.mesh.clone()                                               # type: ignore[union-attr]
            self._put(key, mesh, None)
            self.stats["computed"] += 1
            reused = False
        elif hit is None:
            try:
                mesh = self._build_base(kind, args, base)
            except ModellerError as exc:
                exc.details = {**(exc.details or {}), "body": bid}
                raise
            self._put(key, mesh, None)
            self.stats["computed"] += 1
            reused = False
        else:
            mesh, reused = hit[0], True
            self.stats["reused"] += 1
        res.steps.append({"id": bid, "kind": kind, "role": "base", "status": "ok", "reused": reused, "faces": len(mesh.f), "vertices": len(mesh.v)})
        res.exact = link_exact if kind == "link" else (kind in ("box", "plane", "polyhedron", "mesh", "profile") or (kind == "loft"))
        ctx = _Ctx(self, model, ev, bid, trail)
        legacy = bool(model.d.get(LEGACY_NAMES))
        for mid in b["stack"]:
            m = model.modifier(mid)
            spec = MODIFIERS.get(m["kind"])
            if spec is None:
                raise ModellerError("modifier %s has an unknown kind %r" % (mid, m["kind"]), details={"modifier": mid})
            if not m["enabled"]:
                res.steps.append({"id": mid, "kind": m["kind"], "name": m["name"], "status": "disabled", "reused": True, "faces": len(mesh.f), "vertices": len(mesh.v)})
                continue
            try:
                a = resolve(spec["args"], m["args"], mid, ev)
                ctx.deps = []
                for name, (typ, _) in spec["args"].items():
                    if typ == "body" and a.get(name):
                        ctx.operand(a[name])                                                                 # evaluates it now so its key is part of this step's key
                key = self._key("step", key, m["kind"], a, ctx.deps, legacy, model.d["tolerance"] if m["kind"] == "boolean" else None)
                hit = self._get(key)
                if hit is None:
                    t0 = time.perf_counter()
                    out = spec["fn"](mesh, a, ctx)
                    new, remap = out if isinstance(out, tuple) else (out, None)
                    self._put(key, new, remap)
                    self.stats["computed"] += 1
                    mesh, reused = new, False
                    ms = (time.perf_counter() - t0) * 1000.0
                else:
                    mesh, remap = hit
                    reused = True
                    ms = 0.0
                    self.stats["reused"] += 1
            except ModellerError as exc:
                exc.details = {**(exc.details or {}), "body": bid, "modifier": mid, "kind": m["kind"]}
                if not str(exc).startswith("%s" % m["name"]):
                    exc.args = ("%s: %s" % (m["name"], exc.args[0] if exc.args else exc),)
                raise
            if len(mesh.f) > 600_000:
                raise ModellerError("%s: the result has %d faces; the limit is 600,000" % (m["name"], len(mesh.f)), details={"body": bid, "modifier": mid})
            res.exact = res.exact and spec["exact"]
            res.steps.append({"id": mid, "kind": m["kind"], "name": m["name"], "status": "ok", "reused": reused, "faces": len(mesh.f), "vertices": len(mesh.v), "ms": round(ms, 3)})
            if remap:
                res.remaps.append((mid, remap))
        for vid, v in model.d["voids"].items():
            if v.get("enabled", True) and bid in v["targets"] and v["cutter"] != bid:
                other = ctx.operand(v["cutter"])
                key = self._key("void", key, vid, ctx.deps[-1:], legacy, model.d["tolerance"])
                hit = self._get(key)
                if hit is None:
                    mesh, remap = (boolean_meshes(mesh, other, "subtract"), None) if legacy else boolean_named(mesh, other, "subtract", v["cutter"], model.d["tolerance"])
                    self._put(key, mesh, remap)
                    self.stats["computed"] += 1
                else:
                    mesh, remap = hit
                    self.stats["reused"] += 1
                if remap:
                    res.remaps.append((vid, remap))
                res.exact = False
                res.steps.append({"id": vid, "kind": "void", "name": "Void", "status": "ok", "reused": hit is not None, "faces": len(mesh.f), "vertices": len(mesh.v)})
        res.mesh, res.key = mesh, key
        return res

    @staticmethod
    def _build_base(kind: str, a: dict, base: dict) -> PolyMesh:
        if kind in G.PRIMITIVES:
            return G.build_primitive(kind, a)
        if kind == "mesh":
            return PolyMesh.from_dict(base["mesh"])
        if kind == "profile":
            return C.profile_mesh(base["profile"])
        if kind == "loft":
            return C.loft(base["sections"], caps=a["caps"], closed=a["closed"])
        if kind == "sweep":
            return C.sweep(base["profile"], base["path"], twist_deg=a["twist"], scale_end=a["scale_end"], closed_path=a["closed_path"], caps=a["caps"])
        if kind == "brep":
            return BR.to_mesh(BR.Brep(base["brep"]), a["segments"])
        if kind == "sketch_extrude" or kind == "sketch_revolve":
            return FT.build(kind, base.get("sketch"), a)
        if kind == "sgeo_brep":
            return FT.imported_mesh(base["brep"], a["segments"])
        if kind == "nurbs":
            return NB.tessellate(NB.Surface.from_dict(base["surface"]), a["u_samples"], a["v_samples"])
        raise ModellerError("unknown base %r" % kind)


def _resolve_base(reg: dict, raw: dict, bid: str, ev) -> dict:
    out: dict[str, Any] = {}
    for name, (typ, default) in reg.items():
        v = raw.get(name, default)
        if is_expr(v):
            v = ev.args[(bid, name)]
        if typ == "choice":
            out[name] = v
        elif typ == "integer":
            out[name] = v if isinstance(v, int) and not isinstance(v, bool) else v
        else:
            out[name] = v
    unknown = set(raw) - set(reg)
    if unknown:
        raise ModellerError("body %s: unknown dimension %s" % (bid, ", ".join(sorted(unknown))), details={"body": bid, "known": sorted(reg)})
    return out


def catalog() -> list[dict]:
    """What the UI offers: every modifier with its category, arguments and defaults."""
    return [{"kind": k, "label": s["label"], "category": s["category"], "doc": s["doc"], "exact": s["exact"],
             "args": [{"name": n, "type": t, "default": d} for n, (t, d) in s["args"].items()]} for k, s in MODIFIERS.items()]
