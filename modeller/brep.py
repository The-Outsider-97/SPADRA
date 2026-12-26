"""B-rep: a solid as explicit topology (vertices, edges, faces with loops) carrying exact geometry (lines and circular arcs; planes, cylinders, cones, spheres, tori).

A **B-rep** is the model a CAD kernel keeps: faces are not triangles but pieces of true surfaces, so a cylinder stays a cylinder, area and volume are computed from the
surface formulas, and a fillet is a true cylindrical face. The mesh the viewport and the rest of Modeller use is produced from it by sampling (``to_mesh``).

Data (plain JSON, so it saves with the model)::

    vertices {id: [x, y, z]}
    edges    {id: {"v": [start, end], "curve": {"t": "line"} | {"t": "arc", "c": centre, "n": unit normal, "x": unit start direction, "r": radius, "a0": rad, "a1": rad}}}
    faces    {id: {"surface": {...}, "loops": [[[edge, +1|-1], ...], ...], "domain": [u0, u1, v0, v1], "flip": bool}}   # domain and flip: patch faces only

Every loop runs counter-clockwise seen from outside the solid, the first loop is the outer boundary and the others are holes. A plane face stores its *outward* normal.
A patch face (cylinder, cone, sphere, torus) covers the whole parameter rectangle ``domain``; ``flip`` says whether ``Su x Sv`` points into the solid. A closed seam or a
pole is expressed as in any B-rep: the same edge appears twice in a loop, once in each direction, and a collapsed boundary has no edge.

What is supported, stated plainly: lines and circular arcs only; faces that are a plane with any loops, or a whole untrimmed patch of a cylinder, cone, sphere or torus; solids
made by ``box``, ``cylinder``, ``cone``, ``sphere``, ``torus``, ``extrude`` (a profile of lines and arcs, with holes) and ``revolve`` (a profile of lines and arcs, any angle);
``fillet`` and ``chamfer`` of a straight edge between two planar faces whose end faces are perpendicular to it. There are no trimmed curved faces, no boolean operations on
B-reps (use Void or the mesh Boolean), no free-form faces (NURBS surfaces are a separate body type) and no import of STEP.
"""
from __future__ import annotations

import json
import math
from copy import deepcopy
from typing import Any, Sequence

from . import geom as G
from .errors import ModellerError
from .geom import PolyMesh

TAU = 2.0 * math.pi
Vec = tuple[float, float, float]
MAX_FACES = 2000


def _need(cond: bool, message: str) -> None:
    if not cond:
        raise ModellerError(message)


def _v3(p: Sequence[float], what: str = "a point") -> list[float]:
    _need(isinstance(p, (list, tuple)) and len(p) == 3 and all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) for c in p), "%s must be [x, y, z]" % what)
    return [float(c) for c in p]


# --------------------------------------------------------------------------------------------------------------------- geometry
def _basis(s: dict) -> tuple[Vec, Vec, Vec]:
    x, a = G.unit(s["x"]), G.unit(s["a"])
    return x, G.cross(a, x), a


def surface_point(s: dict, u: float, v: float) -> Vec:
    t, o = s["t"], s["o"]
    x, y, a = _basis(s)
    ru = G.add(G.mul(x, math.cos(u)), G.mul(y, math.sin(u)))
    if t == "cylinder":
        return G.add(G.add(o, G.mul(a, v)), G.mul(ru, s["r"]))
    if t == "cone":
        return G.add(G.add(o, G.mul(a, v)), G.mul(ru, s["r"] + s["k"] * v))
    if t == "sphere":
        return G.add(o, G.mul(G.add(G.mul(ru, math.cos(v)), G.mul(a, math.sin(v))), s["r"]))
    if t == "torus":
        return G.add(G.add(o, G.mul(ru, s["R"] + s["r"] * math.cos(v))), G.mul(a, s["r"] * math.sin(v)))
    raise ModellerError("unknown surface type %r" % t)


def surface_normal_vector(s: dict, u: float, v: float) -> Vec:
    """Su x Sv (not normalised)."""
    t = s["t"]
    x, y, a = _basis(s)
    ru = G.add(G.mul(x, math.cos(u)), G.mul(y, math.sin(u)))
    tu = G.add(G.mul(x, -math.sin(u)), G.mul(y, math.cos(u)))
    if t == "cylinder":
        return G.cross(G.mul(tu, s["r"]), a)
    if t == "cone":
        return G.cross(G.mul(tu, s["r"] + s["k"] * v), G.add(a, G.mul(ru, s["k"])))
    if t == "sphere":
        r = s["r"]
        return G.cross(G.mul(tu, r * math.cos(v)), G.mul(G.add(G.mul(ru, -math.sin(v)), G.mul(a, math.cos(v))), r))
    if t == "torus":
        r = s["r"]
        return G.cross(G.mul(tu, s["R"] + r * math.cos(v)), G.mul(G.add(G.mul(ru, -math.sin(v)), G.mul(a, math.cos(v))), r))
    raise ModellerError("unknown surface type %r" % t)


def distance_to_surface(s: dict, p: Sequence[float]) -> float:
    t = s["t"]
    if t == "plane":
        return abs(G.dot(G.sub(p, s["o"]), G.unit(s["n"])))
    rel = G.sub(p, s["o"])
    a = G.unit(s["a"])
    z = G.dot(rel, a)
    rho = G.length(G.sub(rel, G.mul(a, z)))
    if t == "cylinder":
        return abs(rho - s["r"])
    if t == "cone":
        return abs(rho - (s["r"] + s["k"] * z)) / math.sqrt(1 + s["k"] ** 2)
    if t == "sphere":
        return abs(G.length(rel) - s["r"])
    if t == "torus":
        return abs(math.hypot(rho - s["R"], z) - s["r"])
    raise ModellerError("unknown surface type %r" % t)


def arc_point(c: dict, theta: float) -> Vec:
    x = G.unit(c["x"])
    y = G.cross(G.unit(c["n"]), x)
    return G.add(c["c"], G.add(G.mul(x, c["r"] * math.cos(theta)), G.mul(y, c["r"] * math.sin(theta))))


def _arc_tangent(c: dict, theta: float) -> Vec:
    x = G.unit(c["x"])
    y = G.cross(G.unit(c["n"]), x)
    return G.add(G.mul(x, -c["r"] * math.sin(theta)), G.mul(y, c["r"] * math.cos(theta)))


_GL: dict[int, tuple[list[float], list[float]]] = {}


def gauss_legendre(n: int) -> tuple[list[float], list[float]]:
    if n not in _GL:
        xs, ws = [], []
        for i in range(n):
            x = math.cos(math.pi * (i + 0.75) / (n + 0.5))
            for _ in range(100):
                p0, p1 = 1.0, x
                for k in range(2, n + 1):
                    p0, p1 = p1, ((2 * k - 1) * x * p1 - (k - 1) * p0) / k
                dp = n * (x * p1 - p0) / (x * x - 1)
                dx = p1 / dp
                x -= dx
                if abs(dx) < 1e-15:
                    break
            xs.append(x)
            ws.append(2.0 / ((1 - x * x) * dp * dp))
        _GL[n] = (xs, ws)
    return _GL[n]


def _integrate(f, a: float, b: float, pieces: int = 1, n: int = 10) -> float:
    xs, ws = gauss_legendre(n)
    total = 0.0
    for k in range(pieces):
        lo, hi = a + (b - a) * k / pieces, a + (b - a) * (k + 1) / pieces
        m, h = 0.5 * (lo + hi), 0.5 * (hi - lo)
        total += h * sum(w * f(m + h * x) for x, w in zip(xs, ws))
    return total


# -------------------------------------------------------------------------------------------------------------------- the model
class Brep:
    def __init__(self, d: dict | None = None) -> None:
        d = d or {}
        self.v: dict[str, list[float]] = {k: list(p) for k, p in (d.get("vertices") or {}).items()}
        self.e: dict[str, dict] = deepcopy(d.get("edges") or {})
        self.f: dict[str, dict] = deepcopy(d.get("faces") or {})
        self._n = int(d.get("next", 0))

    def to_dict(self) -> dict:
        return {"vertices": {k: list(p) for k, p in self.v.items()}, "edges": deepcopy(self.e), "faces": deepcopy(self.f), "next": self._n}

    def clone(self) -> "Brep":
        return Brep(json.loads(json.dumps(self.to_dict())))

    def _id(self, prefix: str) -> str:
        self._n += 1
        return "%s%d" % (prefix, self._n)

    # -- building
    def vertex(self, p: Sequence[float]) -> str:
        i = self._id("V")
        self.v[i] = _v3(p)
        return i

    def line(self, a: str, b: str) -> str:
        i = self._id("E")
        self.e[i] = {"v": [a, b], "curve": {"t": "line"}}
        return i

    def arc(self, a: str, b: str, centre: Sequence[float], normal: Sequence[float], x: Sequence[float], radius: float, a0: float, a1: float) -> str:
        i = self._id("E")
        self.e[i] = {"v": [a, b], "curve": {"t": "arc", "c": _v3(centre), "n": list(G.unit(normal)), "x": list(G.unit(x)), "r": float(radius), "a0": float(a0), "a1": float(a1)}}
        return i

    def edge_points(self, eid: str, segments: int = 48) -> list[Vec]:
        """The edge from its first to its last vertex as a polyline (a line is one segment; an arc is split in proportion to its angle)."""
        e = self.e[eid]
        c = e["curve"]
        if c["t"] == "line":
            return [tuple(self.v[e["v"][0]]), tuple(self.v[e["v"][1]])]                                   # type: ignore[list-item]
        pts = [arc_point(c, t) for t in _sampled(c["a0"], c["a1"], c.get("s") or segments, c.get("ph"))]
        pts[0], pts[-1] = tuple(self.v[e["v"][0]]), tuple(self.v[e["v"][1]])                                 # type: ignore[assignment]
        return pts

    def loop_points(self, loop: Sequence, segments: int = 48, per_edge: dict[str, int] | None = None) -> list[Vec]:
        out: list[Vec] = []
        for eid, s in loop:
            pts = self.edge_points(eid, per_edge.get(eid, segments) if per_edge else segments)
            if s < 0:
                pts = pts[::-1]
            out.extend(pts[:-1])
        return out

    def chain(self, edge_ids: Sequence[str]) -> list[list]:
        """Give the senses that make these edges a closed chain (the first edge keeps +1 unless the next edge says otherwise)."""
        es = [self.e[i] for i in edge_ids]
        if len(es) == 1:
            return [[edge_ids[0], 1]]
        out: list[list] = []
        a, b = es[0]["v"]
        n0 = set(es[1]["v"])
        first = 1 if (b in n0 or a == b) else (-1 if a in n0 else 1)
        cur = es[0]["v"][1] if first > 0 else es[0]["v"][0]
        out.append([edge_ids[0], first])
        for eid, e in zip(edge_ids[1:], es[1:]):
            if e["v"][0] == cur:
                out.append([eid, 1]); cur = e["v"][1]
            elif e["v"][1] == cur:
                out.append([eid, -1]); cur = e["v"][0]
            else:
                raise ModellerError("edges %s do not form a closed chain" % ", ".join(edge_ids))
        _need(cur == (es[0]["v"][0] if first > 0 else es[0]["v"][1]), "edges %s do not close up" % ", ".join(edge_ids))
        return out

    def _signed_area(self, loop: Sequence, n: Vec, segments: int = 24) -> float:
        pts = self.loop_points(loop, segments)
        return 0.5 * G.dot(G.newell(pts), n) if len(pts) >= 3 else 0.0

    def plane_face(self, origin: Sequence[float], n_out: Sequence[float], loops: Sequence[Sequence]) -> str:
        """A planar face with outward normal ``n_out``. ``loops`` are lists of edge ids (senses are worked out) or of [edge, sense]; orientation is set so the biggest loop is the
        outer boundary, counter-clockwise from outside, and the others are holes."""
        n = G.unit(n_out)
        built: list[list[list]] = []
        for lp in loops:
            built.append([list(x) for x in lp] if lp and isinstance(lp[0], (list, tuple)) else self.chain(list(lp)))
        areas = [self._signed_area(lp, n) for lp in built]
        outer = max(range(len(built)), key=lambda k: abs(areas[k]))
        final = []
        for k, lp in enumerate(built):
            want_ccw = (k == outer)
            if (areas[k] > 0) != want_ccw:
                lp = [[e, -s] for e, s in lp[::-1]]
            final.append(lp)
        final.insert(0, final.pop(outer))
        fid = self._id("F")
        self.f[fid] = {"surface": {"t": "plane", "o": _v3(origin), "n": list(n)}, "loops": final}
        return fid

    def patch_face(self, surface: dict, domain: Sequence[float], recipe: dict, outward: Sequence[float]) -> str:
        """A whole parameter rectangle of a curved surface. ``recipe`` names the boundary edges as ``{"bottom": (edge, sense)|None, "right": ..., "top": ..., "left": ...}`` already in
        (u, v) counter-clockwise order; ``outward`` is a direction that points out of the solid somewhere on the face (it fixes ``flip``)."""
        u0, u1, v0, v1 = (float(x) for x in domain)
        uc, vc = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
        nv = surface_normal_vector(surface, uc, vc)
        if G.length(nv) < 1e-12:
            nv = surface_normal_vector(surface, uc, 0.5 * (vc + v1))
        flip = G.dot(nv, outward) < 0
        loop = [list(recipe[k]) for k in ("bottom", "right", "top", "left") if recipe.get(k)]
        if flip:
            loop = [[e, -s] for e, s in loop[::-1]]
        fid = self._id("F")
        self.f[fid] = {"surface": surface, "domain": [u0, u1, v0, v1], "flip": bool(flip), "loops": [loop]}
        return fid

    # -- queries
    def edge_faces(self) -> dict[str, list[tuple[str, int]]]:
        out: dict[str, list[tuple[str, int]]] = {k: [] for k in self.e}
        for fid, f in self.f.items():
            for lp in f["loops"]:
                for eid, s in lp:
                    out.setdefault(eid, []).append((fid, s))
        return out

    def vertex_edges(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {k: [] for k in self.v}
        for eid, e in self.e.items():
            for vid in dict.fromkeys(e["v"]):
                out.setdefault(vid, []).append(eid)
        return out

    def closed(self, eid: str) -> bool:
        return self.e[eid]["v"][0] == self.e[eid]["v"][1]


# ------------------------------------------------------------------------------------------------------------------ validation
def validate(b: Brep, tol: float = 1e-6) -> dict:
    """Topology and geometry checks. ``errors`` is empty for a valid solid."""
    errs: list[str] = []
    scale = max([abs(c) for p in b.v.values() for c in p] + [1.0])
    t = tol * scale
    if not b.f:
        errs.append("there are no faces")
    for eid, e in b.e.items():
        if any(v not in b.v for v in e["v"]):
            errs.append("edge %s refers to a vertex that does not exist" % eid)
            continue
        c = e["curve"]
        pa, pb = b.v[e["v"][0]], b.v[e["v"][1]]
        if c["t"] == "arc":
            if not (c["r"] > 0 and c["a1"] > c["a0"] and c["a1"] - c["a0"] <= TAU + 1e-9):
                errs.append("arc %s has a bad radius or angle range" % eid)
                continue
            if G.length(G.sub(arc_point(c, c["a0"]), pa)) > t or G.length(G.sub(arc_point(c, c["a1"]), pb)) > t:
                errs.append("arc %s does not start and end on its vertices" % eid)
        elif G.length(G.sub(pa, pb)) <= t:
            errs.append("line %s has zero length" % eid)
    use = b.edge_faces()
    for fid, f in b.f.items():
        if not f["loops"]:
            errs.append("face %s has no boundary" % fid)
        for lp in f["loops"]:
            cur = None
            for k, (eid, s) in enumerate(lp):
                if eid not in b.e:
                    errs.append("face %s uses edge %s that does not exist" % (fid, eid)); break
                a, z = (b.e[eid]["v"] if s > 0 else b.e[eid]["v"][::-1])
                if k and a != cur:
                    errs.append("the boundary of face %s is not a closed chain at edge %s" % (fid, eid)); break
                cur = z
            else:
                first = lp[0]
                start = b.e[first[0]]["v"][0] if first[1] > 0 else b.e[first[0]]["v"][1]
                if cur != start:
                    errs.append("the boundary of face %s does not close" % fid)
        s = f["surface"]
        for lp in f["loops"]:
            for eid, _ in lp:
                if eid in b.e:
                    for vid in b.e[eid]["v"]:
                        if vid in b.v and distance_to_surface(s, b.v[vid]) > t:
                            errs.append("vertex %s is not on the surface of face %s" % (vid, fid))
        if s["t"] == "plane":
            outer = f["loops"][0] if f["loops"] else []
            if outer and b._signed_area(outer, G.unit(s["n"])) <= 0:
                errs.append("the outer boundary of plane face %s is not counter-clockwise seen from outside" % fid)
    for eid, uses in use.items():
        if len(uses) != 2:
            errs.append("edge %s is used %d time(s); a closed solid uses every edge twice" % (eid, len(uses)))
        elif uses[0][1] == uses[1][1]:
            errs.append("edge %s is traversed twice in the same direction: two faces disagree about which side is outside" % eid)
    shells = _shells(b)
    used_v = {v for e in b.e.values() for v in e["v"]}
    holes = sum(len(f["loops"]) - 1 for f in b.f.values())
    chi = len(used_v) - len(b.e) + len(b.f) - holes
    genus = (2 * shells - chi) / 2.0 if shells else 0.0
    if not errs and (genus < 0 or genus != int(genus)):
        errs.append("the Euler characteristic %d is impossible for %d closed shell(s)" % (chi, shells))
    return {"ok": not errs, "errors": errs, "vertices": len(used_v), "edges": len(b.e), "faces": len(b.f), "shells": shells, "euler": chi, "genus": int(genus) if not errs else None}


def _shells(b: Brep) -> int:
    parent = {f: f for f in b.f}
    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x
    for uses in b.edge_faces().values():
        for (f1, _), (f2, _) in zip(uses, uses[1:]):
            parent[find(f1)] = find(f2)
    return len({find(f) for f in b.f})


# ----------------------------------------------------------------------------------------------------------- exact properties
def properties(b: Brep) -> dict:
    """Area, volume and centroid from the surface formulas (quadrature of smooth integrands: accurate to rounding for these surfaces), not from a mesh."""
    area = vol = 0.0
    mom = [0.0, 0.0, 0.0]
    for f in b.f.values():
        s = f["surface"]
        if s["t"] == "plane":
            n = G.unit(s["n"])
            A = 0.0
            for lp in f["loops"]:
                for eid, sense in lp:
                    A += sense * _edge_green(b, eid, n)
            area += A
            vol += G.dot(s["o"], n) * A / 3.0
            continue
        u0, u1, v0, v1 = f["domain"]
        sign = -1.0 if f["flip"] else 1.0
        pu, pv = max(1, math.ceil((u1 - u0) / (math.pi / 2) - 1e-9)), max(1, math.ceil((v1 - v0) / (math.pi / 2) - 1e-9))
        if s["t"] in ("cylinder", "cone"):
            pv = 1
        def inner_area(u, s=s):
            return _integrate(lambda v: G.length(surface_normal_vector(s, u, v)), v0, v1, pv)
        def inner_vol(u, s=s):
            return _integrate(lambda v: G.dot(surface_point(s, u, v), surface_normal_vector(s, u, v)), v0, v1, pv)
        area += _integrate(inner_area, u0, u1, pu)
        vol += sign * _integrate(inner_vol, u0, u1, pu) / 3.0
    return {"area": area, "volume": vol}


def _edge_green(b: Brep, eid: str, n: Vec) -> float:
    """0.5 * integral of (P x dP) . n along the edge in its own direction."""
    e = b.e[eid]
    c = e["curve"]
    if c["t"] == "line":
        return 0.5 * G.dot(G.cross(b.v[e["v"][0]], b.v[e["v"][1]]), n)
    f = lambda th: 0.5 * G.dot(G.cross(arc_point(c, th), _arc_tangent(c, th)), n)
    return _integrate(f, c["a0"], c["a1"], max(1, math.ceil((c["a1"] - c["a0"]) / (math.pi / 2) - 1e-9)))


# --------------------------------------------------------------------------------------------------------------------- mesh
class _Weld:
    def __init__(self, tol: float) -> None:
        self.tol, self.cells, self.mesh, self.n = tol, {}, PolyMesh(), 0

    def add(self, p: Sequence[float]) -> str:
        t = self.tol
        key = (round(p[0] / t), round(p[1] / t), round(p[2] / t))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    hit = self.cells.get((key[0] + dx, key[1] + dy, key[2] + dz))
                    if hit is not None and G.length(G.sub(self.mesh.v[hit], p)) <= t:
                        return hit
        vid = "b%d" % self.n
        self.n += 1
        self.mesh.vertex(vid, p)
        self.cells[key] = vid
        return vid


def _sampled(a0: float, a1: float, segments: int, phase: float | None) -> list[float]:
    """The angles an arc is cut at: evenly from end to end, or with a ``phase`` at the regular angles of the full circle that fall inside it (so a round that something trimmed keeps the chords
    it had) and at its two ends."""
    if phase is None:
        n = max(1, math.ceil(abs(a1 - a0) / TAU * segments - 1e-6))
        return [a0 + (a1 - a0) * k / n for k in range(n + 1)]
    step = TAU / segments
    k = math.ceil((a0 - phase) / step + 1e-6)
    out = [a0]
    while phase + k * step < a1 - 1e-6 * step:
        out.append(phase + k * step)
        k += 1
    return out + [a1]


def _turns(c: dict) -> bool:
    """A circle a profile corner draws when it is turned about the z axis."""
    return c["t"] == "arc" and abs(c["c"][0]) + abs(c["c"][1]) <= 1e-12 * max(1.0, c["r"]) and abs(abs(c["n"][2]) - 1.0) <= 1e-12


def to_mesh(b: Brep, segments: int = 48, turn_segments: int | None = None) -> PolyMesh:
    """Sample every face: arcs are cut in proportion to their angle (``segments`` per full circle), a patch is a grid in its parameter rectangle. Vertices that meet are welded,
    so a valid B-rep gives a closed mesh. ``turn_segments`` samples circles about the z axis (a revolve's own turn) differently from the arcs of its profile. Face ids: a plane face keeps its id; a patch face gives ``<id>:<i>:<j>``."""
    _need(isinstance(segments, int) and 3 <= segments <= 720, "the number of segments is 3 to 720 for a full circle")
    turn = turn_segments or segments
    _need(isinstance(turn, int) and 3 <= turn <= 720, "the number of turn segments is 3 to 720 for a full circle")
    edge_seg = {eid: (turn if _turns(e["curve"]) else segments) for eid, e in b.e.items()} if turn != segments else {}
    pts = [c for p in b.v.values() for c in p]
    scale = max([abs(c) for c in pts] + [1.0])
    W = _Weld(1e-7 * scale)
    m = W.mesh
    for fid, f in b.f.items():
        s = f["surface"]
        if s["t"] == "plane":
            loops = []
            for lp in f["loops"]:
                ids = []
                for p in b.loop_points(lp, segments, edge_seg):
                    vid = W.add(p)
                    if not ids or ids[-1] != vid:
                        ids.append(vid)
                while len(ids) > 1 and ids[0] == ids[-1]:
                    ids.pop()
                loops.append(ids)
            if len(loops[0]) >= 3 and len(set(loops[0])) == len(loops[0]):
                m.face(fid, loops[0], [h for h in loops[1:] if len(h) >= 3 and len(set(h)) == len(h)])
            continue
        u0, u1, v0, v1 = f["domain"]
        us = _sampled(u0, u1, f.get("su") or turn, f.get("pu"))
        vs = [v0, v1] if s["t"] in ("cylinder", "cone") else _sampled(v0, v1, f.get("sv") or segments, f.get("pv"))
        nu, nv = len(us) - 1, len(vs) - 1
        grid = [[W.add(surface_point(s, u, v)) for v in vs] for u in us]
        for i in range(nu):
            for j in range(nv):
                loop: list[str] = []
                for vid in (grid[i][j], grid[i + 1][j], grid[i + 1][j + 1], grid[i][j + 1]):
                    if not loop or loop[-1] != vid:
                        loop.append(vid)
                while len(loop) > 1 and loop[0] == loop[-1]:
                    loop.pop()
                if len(loop) >= 3 and len(set(loop)) == len(loop):
                    m.face("%s:%d:%d" % (fid, i, j), loop[::-1] if f["flip"] else loop)
    return m.prune()


# ------------------------------------------------------------------------------------------------------------------- primitives
def _radial_hint(surface: dict, domain: Sequence[float]) -> Vec:
    uc, vc = 0.5 * (domain[0] + domain[1]), 0.5 * (domain[2] + domain[3])
    p = surface_point(surface, uc, vc)
    o, a = surface["o"], G.unit(surface["a"])
    if surface["t"] == "sphere":
        return G.sub(p, o)
    x, y, _ = _basis(surface)
    ru = G.add(G.mul(x, math.cos(uc)), G.mul(y, math.sin(uc)))
    if surface["t"] == "torus":
        return G.sub(p, G.add(o, G.mul(ru, surface["R"])))
    return G.sub(p, G.add(o, G.mul(a, G.dot(G.sub(p, o), a))))


def box(width: float, depth: float, height: float) -> Brep:
    for k, v in (("width", width), ("depth", depth), ("height", height)):
        _need(isinstance(v, (int, float)) and math.isfinite(v) and v > 0, "%s must be greater than zero" % k)
    b = Brep()
    hx, hy, hz = width / 2, depth / 2, height / 2
    idx = {}
    for i in range(8):
        sx, sy, sz = (1 if i & 1 else -1), (1 if i & 2 else -1), (1 if i & 4 else -1)
        idx[i] = b.vertex((sx * hx, sy * hy, sz * hz))
    ed: dict[frozenset, str] = {}
    def E(i: int, j: int) -> str:
        k = frozenset((i, j))
        if k not in ed:
            ed[k] = b.line(idx[min(i, j)], idx[max(i, j)])
        return ed[k]
    quads = (((0, 0, -1), (0, 1, 3, 2)), ((0, 0, 1), (4, 5, 7, 6)), ((0, -1, 0), (0, 1, 5, 4)), ((0, 1, 0), (2, 3, 7, 6)), ((-1, 0, 0), (0, 2, 6, 4)), ((1, 0, 0), (1, 3, 7, 5)))
    for n, q in quads:
        b.plane_face(b.v[idx[q[0]]], n, [[E(q[k], q[(k + 1) % 4]) for k in range(4)]])
    return b


def _check_pos(**kw: float) -> None:
    for k, v in kw.items():
        _need(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0, "%s must be greater than zero" % k)


def cone(radius: float, radius_top: float, height: float) -> Brep:
    """A cone, truncated cone or cylinder along z, centred on the origin (``radius`` at the bottom, ``radius_top`` at the top; either may be zero, not both)."""
    _check_pos(height=height)
    _need(radius >= 0 and radius_top >= 0 and radius + radius_top > 0 and math.isfinite(radius) and math.isfinite(radius_top), "the radii cannot be negative and cannot both be zero")
    b = Brep()
    h2 = height / 2
    surf = {"t": "cylinder", "o": [0.0, 0.0, 0.0], "a": [0.0, 0.0, 1.0], "x": [1.0, 0.0, 0.0], "r": float(radius)} if abs(radius - radius_top) < 1e-12 * max(radius, radius_top) else \
        {"t": "cone", "o": [0.0, 0.0, 0.0], "a": [0.0, 0.0, 1.0], "x": [1.0, 0.0, 0.0], "r": (radius + radius_top) / 2, "k": (radius_top - radius) / height}
    vb, vt = b.vertex((radius, 0.0, -h2)), b.vertex((radius_top, 0.0, h2))
    seam = b.line(vb, vt)
    rec: dict[str, Any] = {"right": (seam, 1), "left": (seam, -1)}
    if radius > 0:
        cb = b.arc(vb, vb, (0, 0, -h2), (0, 0, 1), (1, 0, 0), radius, 0.0, TAU)
        b.plane_face((0, 0, -h2), (0, 0, -1), [[[cb, 1]]])
        rec["bottom"] = (cb, 1)
    if radius_top > 0:
        ct = b.arc(vt, vt, (0, 0, h2), (0, 0, 1), (1, 0, 0), radius_top, 0.0, TAU)
        b.plane_face((0, 0, h2), (0, 0, 1), [[[ct, 1]]])
        rec["top"] = (ct, -1)
    dom = [0.0, TAU, -h2, h2]
    b.patch_face(surf, dom, rec, _radial_hint(surf, dom))
    return b


def cylinder(radius: float, height: float) -> Brep:
    _check_pos(radius=radius, height=height)
    return cone(radius, radius, height)


def sphere(radius: float) -> Brep:
    _check_pos(radius=radius)
    b = Brep()
    s, n = b.vertex((0, 0, -radius)), b.vertex((0, 0, radius))
    seam = b.arc(s, n, (0, 0, 0), (0, -1, 0), (1, 0, 0), radius, -math.pi / 2, math.pi / 2)
    surf = {"t": "sphere", "o": [0.0, 0.0, 0.0], "a": [0.0, 0.0, 1.0], "x": [1.0, 0.0, 0.0], "r": float(radius)}
    dom = [0.0, TAU, -math.pi / 2, math.pi / 2]
    b.patch_face(surf, dom, {"right": (seam, 1), "left": (seam, -1)}, _radial_hint(surf, dom))
    return b


def torus(major: float, minor: float) -> Brep:
    _check_pos(major=major, minor=minor)
    _need(minor < major, "the tube radius must be smaller than the ring radius")
    b = Brep()
    v = b.vertex((major + minor, 0, 0))
    cu = b.arc(v, v, (0, 0, 0), (0, 0, 1), (1, 0, 0), major + minor, 0.0, TAU)
    cv = b.arc(v, v, (major, 0, 0), (0, -1, 0), (1, 0, 0), minor, 0.0, TAU)
    surf = {"t": "torus", "o": [0.0, 0.0, 0.0], "a": [0.0, 0.0, 1.0], "x": [1.0, 0.0, 0.0], "R": float(major), "r": float(minor)}
    dom = [0.0, TAU, 0.0, TAU]
    b.patch_face(surf, dom, {"bottom": (cu, 1), "right": (cv, 1), "top": (cu, -1), "left": (cv, -1)}, _radial_hint(surf, dom))
    return b


# -------------------------------------------------------------------------------------------------------- profiles: extrude, revolve
Seg = tuple  # (p0, p1, arc | None); arc = {"c": (cx, cy), "ccw": bool}; a closed circle is one segment with p0 == p1


def _own_segments(a: dict) -> int | None:
    """How many chords a full circle of this arc is sampled with, when the arc says so itself (a recovered round keeps the count it was read with)."""
    s = a.get("segments")
    _need(s is None or (isinstance(s, int) and not isinstance(s, bool) and 3 <= s <= 720), "an arc's own segments are a whole number from 3 to 720")
    return s


def _ring(spec: dict, name: str) -> list[Seg]:
    _need(isinstance(spec, dict), "%s is {points: [[x, y], ...], arcs?: {segment: {center, ccw}}} or {circle: {center, radius}}" % name)
    if "circle" in spec:
        c = spec["circle"]
        cx, cy = (float(x) for x in c["center"])
        r = float(c["radius"])
        _check_pos(radius=r)
        a = float(c.get("phase", 0.0))                                                 # where the circle starts (radians): decides where its chords fall when it is sampled
        _need(math.isfinite(a), "the start angle of a circle must be finite")
        p = (cx + r * math.cos(a), cy + r * math.sin(a)) if a else (cx + r, cy)
        return [(p, p, {"c": (cx, cy), "ccw": True, "s": _own_segments(c)})]
    pts = spec.get("points")
    _need(isinstance(pts, list) and len(pts) >= 2 and all(isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in p) for p in pts),
          "%s needs at least two [x, y] points" % name)
    arcs = spec.get("arcs") or {}
    segs: list[Seg] = []
    scale = max(abs(x) for p in pts for x in p) or 1.0
    for i, p in enumerate(pts):
        q = pts[(i + 1) % len(pts)]
        a = arcs.get(str(i), arcs.get(i))
        arc = None
        if a is not None:
            c = (float(a["center"][0]), float(a["center"][1]))
            r0, r1 = math.hypot(p[0] - c[0], p[1] - c[1]), math.hypot(q[0] - c[0], q[1] - c[1])
            _need(abs(r0 - r1) <= 1e-6 * scale and r0 > 0, "%s: segment %d is not a circular arc: its end points are %.6g and %.6g from the centre" % (name, i, r0, r1))
            _need(math.hypot(p[0] - q[0], p[1] - q[1]) > 1e-9 * scale, "%s: an arc needs two different end points (a whole circle is {circle: ...})" % name)
            arc = {"c": c, "ccw": bool(a.get("ccw", True)), "s": _own_segments(a), "ph": float(a["phase"]) if a.get("phase") is not None and a.get("segments") else None}
        else:
            _need(math.hypot(p[0] - q[0], p[1] - q[1]) > 1e-9 * scale, "%s: segment %d has no length" % (name, i))
        segs.append(((float(p[0]), float(p[1])), (float(q[0]), float(q[1])), arc))
    _need(len(segs) >= 3 or any(s[2] for s in segs), "%s needs at least three corners (or an arc)" % name)
    return segs


def _arc_angles(seg: Seg) -> tuple[float, float, float, float]:
    """(a0, a1, travel_sense, radius) of an arc segment: the edge runs from angle a0 up to a1; ``travel_sense`` is +1 when the profile travels the same way."""
    (p0, p1, arc) = seg
    c = arc["c"]
    r = math.hypot(p0[0] - c[0], p0[1] - c[1])
    t0, t1 = math.atan2(p0[1] - c[1], p0[0] - c[0]), math.atan2(p1[1] - c[1], p1[0] - c[0])
    if p0 == p1:
        sweep = TAU
    else:
        sweep = (t1 - t0) % TAU if arc["ccw"] else (t0 - t1) % TAU
    if arc["ccw"]:
        return t0, t0 + sweep, 1.0, r
    return t1, t1 + sweep, -1.0, r


def _ring_area(segs: Sequence[Seg]) -> float:
    pts: list[tuple[float, float]] = []
    for s in segs:
        if s[2]:
            a0, a1, sense, r = _arc_angles(s)
            c = s[2]["c"]
            n = 48
            seq = [(c[0] + r * math.cos(a0 + (a1 - a0) * k / n), c[1] + r * math.sin(a0 + (a1 - a0) * k / n)) for k in range(n)]
            pts.extend(seq if sense > 0 else seq[::-1])
        else:
            pts.append(s[0])
    return 0.5 * sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(pts, pts[1:] + pts[:1]))


def _orient_ring(segs: list[Seg], ccw: bool) -> list[Seg]:
    if (_ring_area(segs) > 0) == ccw:
        return segs
    return [(p1, p0, ({**a, "ccw": not a["ccw"]} if a else None)) for (p0, p1, a) in reversed(segs)]


def extrude(outer: dict, holes: Sequence[dict] | None, height: float) -> Brep:
    """A prism: ``outer`` (and ``holes``) profiles in the x-y plane, from z = 0 up to ``height``."""
    _check_pos(height=height)
    rings = [_orient_ring(_ring(outer, "the outline"), True)] + [_orient_ring(_ring(h, "a hole"), False) for h in (holes or [])]
    b = Brep()
    bottom: list[list] = []
    top: list[list] = []
    for ring in rings:
        n = len(ring)
        vb = [b.vertex((s[0][0], s[0][1], 0.0)) for s in ring]
        vt = [b.vertex((s[0][0], s[0][1], height)) for s in ring]
        vert = [b.line(vb[k], vt[k]) for k in range(n)]
        eb, et, sense = [], [], []
        for k, s in enumerate(ring):
            nxt = (k + 1) % n
            if s[2]:
                a0, a1, sn, r = _arc_angles(s)
                c = s[2]["c"]
                first, last = (k, nxt) if sn > 0 else (nxt, k)
                eb.append(b.arc(vb[first], vb[last], (c[0], c[1], 0.0), (0, 0, 1), (1, 0, 0), r, a0, a1))
                et.append(b.arc(vt[first], vt[last], (c[0], c[1], height), (0, 0, 1), (1, 0, 0), r, a0, a1))
                sense.append(int(sn))
            else:
                eb.append(b.line(vb[k], vb[nxt])); et.append(b.line(vt[k], vt[nxt])); sense.append(1)
        bottom.append([[eb[k], sense[k]] for k in range(n)])
        top.append([[et[k], sense[k]] for k in range(n)])
        for k, s in enumerate(ring):
            nxt = (k + 1) % n
            p0, p1, arc = s
            if arc is None:
                dx, dy = p1[0] - p0[0], p1[1] - p0[1]
                b.plane_face((p0[0], p0[1], 0.0), (dy, -dx, 0.0), [[[eb[k], 1], [vert[nxt], 1], [et[k], -1], [vert[k], -1]]])
                continue
            a0, a1, sn, r = _arc_angles(s)
            c = arc["c"]
            left_v, right_v = (vert[k], vert[nxt]) if sn > 0 else (vert[nxt], vert[k])
            surf = {"t": "cylinder", "o": [c[0], c[1], 0.0], "a": [0.0, 0.0, 1.0], "x": [1.0, 0.0, 0.0], "r": r}
            mid = 0.5 * (a0 + a1)
            tx, ty = sn * -math.sin(mid), sn * math.cos(mid)
            fid = b.patch_face(surf, [a0, a1, 0.0, height], {"bottom": (eb[k], 1), "right": (right_v, 1), "top": (et[k], -1), "left": (left_v, -1)}, (ty, -tx, 0.0))
            if arc.get("s"):
                b.f[fid]["su"] = b.e[eb[k]]["curve"]["s"] = b.e[et[k]]["curve"]["s"] = arc["s"]
                if arc.get("ph") is not None:
                    b.f[fid]["pu"] = b.e[eb[k]]["curve"]["ph"] = b.e[et[k]]["curve"]["ph"] = arc["ph"]
    b.plane_face((0, 0, 0), (0, 0, -1), bottom)
    b.plane_face((0, 0, height), (0, 0, 1), top)
    return b


def revolve(profile: dict, angle_deg: float = 360.0) -> Brep:
    """Turn a profile about the z axis. The profile is in the (r, z) half plane (r is the distance from the axis, never negative); an edge on the axis is allowed."""
    _need(isinstance(angle_deg, (int, float)) and math.isfinite(angle_deg) and 0 < angle_deg <= 360, "the angle is more than 0 and at most 360 degrees")
    ring = _orient_ring(_ring(profile, "the profile"), True)
    _need(not any(s[0] == s[1] for s in ring), "a whole circle cannot be revolved; draw it as arcs or use a torus")
    scale = max(abs(x) for s in ring for p in s[:2] for x in p) or 1.0
    eps = 1e-9 * scale
    for s in ring:
        samples = [s[0], s[1]]
        if s[2]:
            a0, a1, sn, r = _arc_angles(s)
            samples = [(s[2]["c"][0] + r * math.cos(a0 + (a1 - a0) * k / 32), s[2]["c"][1] + r * math.sin(a0 + (a1 - a0) * k / 32)) for k in range(33)]
        _need(all(p[0] >= -eps for p in samples), "the profile crosses the axis: every point needs r >= 0")
    full = angle_deg >= 360 - 1e-9
    th = TAU if full else math.radians(angle_deg)
    b = Brep()
    n = len(ring)
    pts = [s[0] for s in ring]
    on_axis = [p[0] <= eps for p in pts]
    v0: list[str] = []
    v1: list[str] = []
    circ: list[str | None] = []
    for k, (r, z) in enumerate(pts):
        if on_axis[k]:
            v = b.vertex((0.0, 0.0, z)); v0.append(v); v1.append(v); circ.append(None)
        else:
            a = b.vertex((r, 0.0, z)); c = a if full else b.vertex((r * math.cos(th), r * math.sin(th), z))
            v0.append(a); v1.append(c)
            circ.append(b.arc(a, c, (0, 0, z), (0, 0, 1), (1, 0, 0), r, 0.0, th))
    S0: list[str | None] = [None] * n
    S1: list[str | None] = [None] * n
    info: list[dict] = [{} for _ in range(n)]
    rot = lambda p: (p[0] * math.cos(th), p[0] * math.sin(th), p[1])
    for i, s in enumerate(ring):
        j = (i + 1) % n
        p0, p1, arc = s
        if arc is None:
            if on_axis[i] and on_axis[j]:
                info[i] = {"kind": "axis"}
                if not full:
                    S0[i] = S1[i] = b.line(v0[i], v0[j])
                continue
            dr, dz = p1[0] - p0[0], p1[1] - p0[1]
            if abs(dz) <= eps:
                kind, lo, hi = "plane", i, j
            else:
                lo, hi = (i, j) if p0[1] < p1[1] else (j, i)
                kind = "cylinder" if abs(dr) <= eps else "cone"
            if not (kind == "plane" and full):                                   # a whole flat ring has no radial edge
                S0[i] = b.line(v0[lo], v0[hi])
                S1[i] = S0[i] if full else b.line(v1[lo], v1[hi])
            info[i] = {"kind": kind, "lo": lo, "hi": hi, "dr": dr, "dz": dz}
            continue
        a0, a1, sn, r = _arc_angles(s)
        c = arc["c"]
        lo, hi = (i, j) if sn > 0 else (j, i)
        S0[i] = b.arc(v0[lo], v0[hi], (c[0], 0.0, c[1]), (0, -1, 0), (1, 0, 0), r, a0, a1)
        S1[i] = S0[i] if full else b.arc(v1[lo], v1[hi], (c[0] * math.cos(th), c[0] * math.sin(th), c[1]), (math.sin(th), -math.cos(th), 0.0), (math.cos(th), math.sin(th), 0.0), r, a0, a1)
        info[i] = {"kind": "sphere" if abs(c[0]) <= eps else "torus", "lo": lo, "hi": hi, "a0": a0, "a1": a1, "sn": sn, "r": r, "c": c}
    for i, s in enumerate(ring):
        inf = info[i]
        kind = inf.get("kind")
        if kind in (None, "axis"):
            continue
        p0, p1, arc = s
        lo, hi = inf["lo"], inf["hi"]
        if kind == "plane":
            nz = -1.0 if inf["dr"] > 0 else 1.0
            z = p0[1]
            if full:
                loops = [[[circ[k], 1]] for k in (i, (i + 1) % n) if circ[k]]
            else:
                loops = [[e for e in (circ[i], S1[i], circ[(i + 1) % n], S0[i]) if e]]
            b.plane_face((0, 0, z), (0, 0, nz), loops)
            continue
        uc = th / 2
        if kind in ("cylinder", "cone"):
            zlo, zhi = pts[lo][1], pts[hi][1]
            if kind == "cylinder":
                surf = {"t": "cylinder", "o": [0.0, 0.0, 0.0], "a": [0.0, 0.0, 1.0], "x": [1.0, 0.0, 0.0], "r": pts[lo][0]}
            else:
                k = (pts[hi][0] - pts[lo][0]) / (zhi - zlo)
                surf = {"t": "cone", "o": [0.0, 0.0, 0.0], "a": [0.0, 0.0, 1.0], "x": [1.0, 0.0, 0.0], "r": pts[lo][0] - k * zlo, "k": k}
            dom = [0.0, th, zlo, zhi]
            tr, tz = inf["dr"], inf["dz"]
        else:
            surf = ({"t": "sphere", "o": [0.0, 0.0, inf["c"][1]], "a": [0.0, 0.0, 1.0], "x": [1.0, 0.0, 0.0], "r": inf["r"]} if kind == "sphere" else
                    {"t": "torus", "o": [0.0, 0.0, inf["c"][1]], "a": [0.0, 0.0, 1.0], "x": [1.0, 0.0, 0.0], "R": inf["c"][0], "r": inf["r"]})
            dom = [0.0, th, inf["a0"], inf["a1"]]
            mid = 0.5 * (inf["a0"] + inf["a1"])
            tr, tz = inf["sn"] * -math.sin(mid), inf["sn"] * math.cos(mid)
        nr, nzz = tz, -tr
        hint = (nr * math.cos(uc), nr * math.sin(uc), nzz)
        rec: dict[str, Any] = {"right": (S1[i], 1), "left": (S0[i], -1)}
        if circ[lo]:
            rec["bottom"] = (circ[lo], 1)
        if circ[hi]:
            rec["top"] = (circ[hi], -1)
        fid = b.patch_face(surf, dom, rec, hint)
        if arc and arc.get("s"):
            b.f[fid]["sv"] = b.e[S0[i]]["curve"]["s"] = b.e[S1[i]]["curve"]["s"] = arc["s"]                            # type: ignore[index]
            if arc.get("ph") is not None:
                b.f[fid]["pv"] = b.e[S0[i]]["curve"]["ph"] = b.e[S1[i]]["curve"]["ph"] = arc["ph"]                     # type: ignore[index]
    if not full:
        for tag, S, normal in (("0", S0, (0.0, -1.0, 0.0)), ("1", S1, (-math.sin(th), math.cos(th), 0.0))):
            es = [S[i] for i in range(n) if S[i]]
            b.plane_face((0, 0, 0), normal, [es])
    return b


# ------------------------------------------------------------------------------------------------- fillet and chamfer (exact)
def _find_in_loops(f: dict, eid: str) -> tuple[int, int]:
    for li, lp in enumerate(f["loops"]):
        for k, (e, _) in enumerate(lp):
            if e == eid:
                return li, k
    raise ModellerError("internal: edge %s is not on the face" % eid)


def round_edge(b0: Brep, eid: str, mode: str, size: float) -> tuple[Brep, dict]:
    """Replace one straight edge between two planar faces by a cylindrical face (``fillet``, ``size`` = radius) or a planar face (``chamfer``, ``size`` = distance along each face).
    Exact: the new faces, edges and arcs are computed, not sampled. It needs both ends of the edge to be corners of exactly three faces, with the third face at each end
    perpendicular to the edge (a prism-like corner); anything else is refused with the reason, because rounding it correctly needs a blend patch this kernel does not have."""
    _need(mode in ("fillet", "chamfer"), "the mode is fillet or chamfer")
    _need(isinstance(size, (int, float)) and math.isfinite(size) and size > 0, "the size must be greater than zero")
    _need(eid in b0.e, "there is no edge %s" % eid)
    b = b0.clone()
    e = b.e[eid]
    scale = max([abs(c) for p in b.v.values() for c in p] + [1.0])
    eps = 1e-9 * scale
    _need(e["curve"]["t"] == "line", "edge %s is curved: only straight edges can be rounded" % eid)
    uses = b.edge_faces()[eid]
    _need(len(uses) == 2 and uses[0][0] != uses[1][0], "edge %s does not lie between two different faces" % eid)
    (fa, sa), (fb, sb) = uses
    F1, F2 = b.f[fa], b.f[fb]
    _need(F1["surface"]["t"] == "plane" and F2["surface"]["t"] == "plane", "edge %s is not between two planar faces (only plane-to-plane edges can be rounded)" % eid)
    P, Q = e["v"]
    _need(P != Q, "edge %s is a closed curve" % eid)
    pP, pQ = tuple(b.v[P]), tuple(b.v[Q])
    t = G.unit(G.sub(pQ, pP))
    n1, n2 = G.unit(F1["surface"]["n"]), G.unit(F2["surface"]["n"])
    d1 = G.unit(G.cross(n1, G.mul(t, sa)))
    d2 = G.unit(G.cross(n2, G.mul(t, sb)))
    convex = G.dot(d1, n2) < 0
    alpha = math.acos(max(-1.0, min(1.0, G.dot(d1, d2))))
    _need(math.radians(1.0) < alpha < math.radians(179.0), "the faces at edge %s are nearly flat or nearly folded flat (%.2f degrees apart): nothing sensible to round" % (eid, math.degrees(alpha)))
    setback = size / math.tan(alpha / 2) if mode == "fillet" else float(size)
    ve = b.vertex_edges()
    ends: dict[str, dict] = {}
    for X, pos in ((P, pP), (Q, pQ)):
        around = ve[X]
        _need(len(around) == 3, "the corner at the end of edge %s has %d edges; only a corner of exactly three faces can be rounded" % (eid, len(around)))
        _need(all(b.e[x]["curve"]["t"] == "line" and b.e[x]["v"][0] != b.e[x]["v"][1] for x in around), "a curved edge (an earlier round, or a curved outline) meets edge %s at its end: rounds that share a corner need a corner blend this kernel does not make" % eid)
        nbr = {}
        for fid, fobj, ex in ((fa, F1, d1), (fb, F2, d2)):
            li, k = _find_in_loops(fobj, eid)
            lp = fobj["loops"][li]
            ee, ss = lp[k]
            start = b.e[ee]["v"][0] if ss > 0 else b.e[ee]["v"][1]
            other = lp[(k - 1) % len(lp)] if X == start else lp[(k + 1) % len(lp)]
            nbr[fid] = other[0]
        e1, e2 = nbr[fa], nbr[fb]
        _need(e1 != e2 and e1 in around and e2 in around, "the corner at the end of edge %s is not a plain three-face corner" % eid)
        users1 = [f for f, _ in b.edge_faces()[e1] if f != fa]
        users2 = [f for f, _ in b.edge_faces()[e2] if f != fb]
        _need(len(users1) == 1 and users1 == users2 and users1[0] not in (fa, fb), "the corner at the end of edge %s is not a plain three-face corner" % eid)
        gid = users1[0]
        g = b.f[gid]
        _need(g["surface"]["t"] == "plane", "the face at the end of edge %s is curved: its blend would not be a circle" % eid)
        _need(abs(G.dot(G.unit(g["surface"]["n"]), t)) > 1 - 1e-9, "the face at the end of edge %s is not perpendicular to it (it would cut the round into an ellipse, which this kernel does not make)" % eid)
        for ex, dd in ((e1, d1), (e2, d2)):
            far = [v for v in b.e[ex]["v"] if v != X][0]
            w = G.sub(b.v[far], pos)
            _need(G.dot(G.unit(w), dd) > 1 - 1e-6, "the edge next to edge %s does not run along the face (the corner is not square)" % eid)
            _need(G.length(w) > setback * (1 + 1e-9) + eps, "the %s is too wide: the face edge next to edge %s is only %.6g long and the round needs %.6g" % (mode, eid, G.length(w), setback))
        ends[X] = {"pos": pos, "e1": e1, "e2": e2, "g": gid, "p1": G.add(pos, G.mul(d1, setback)), "p2": G.add(pos, G.mul(d2, setback))}
    bis = G.unit(G.add(d1, d2))
    sweep = math.pi - alpha
    new_v: dict[str, tuple[str, str]] = {}
    for X, en in ends.items():
        new_v[X] = (b.vertex(en["p1"]), b.vertex(en["p2"]))
    e1n = b.line(new_v[P][0], new_v[Q][0])
    e2n = b.line(new_v[P][1], new_v[Q][1])
    end_edge: dict[str, str] = {}
    centre: dict[str, Vec] = {}
    axis_n: Vec = (0.0, 0.0, 1.0)
    for X, en in ends.items():
        if mode == "fillet":
            c = G.add(en["pos"], G.mul(bis, size / math.sin(alpha / 2)))
            centre[X] = c
            x = G.unit(G.sub(en["p1"], c))
            axis_n = G.unit(G.cross(G.sub(en["p1"], c), G.sub(en["p2"], c)))
            end_edge[X] = b.arc(new_v[X][0], new_v[X][1], c, axis_n, x, size, 0.0, sweep)
        else:
            end_edge[X] = b.line(new_v[X][0], new_v[X][1])
        for ex, nv in ((en["e1"], new_v[X][0]), (en["e2"], new_v[X][1])):
            b.e[ex]["v"] = [nv if v == X else v for v in b.e[ex]["v"]]
    F1["loops"][_find_in_loops(F1, eid)[0]][_find_in_loops(F1, eid)[1]] = [e1n, sa]
    F2["loops"][_find_in_loops(F2, eid)[0]][_find_in_loops(F2, eid)[1]] = [e2n, sb]
    for X, en in ends.items():
        g = b.f[en["g"]]
        li, k1 = _find_in_loops(g, en["e1"])
        _, k2 = _find_in_loops(g, en["e2"])
        lp = g["loops"][li]
        n = len(lp)
        if (k1 + 1) % n == k2:
            lp.insert(k2, [end_edge[X], 1])
        elif (k2 + 1) % n == k1:
            lp.insert(k1, [end_edge[X], -1])
        else:
            raise ModellerError("the end face at edge %s does not pass through the corner in one step" % eid)
    sgn = -1.0 if convex else 1.0
    if mode == "chamfer":
        nrm = G.unit(G.cross(G.sub(ends[P]["p2"], ends[P]["p1"]), G.sub(ends[Q]["p1"], ends[P]["p1"])))
        if G.dot(nrm, G.mul(G.add(d1, d2), sgn)) < 0:
            nrm = G.mul(nrm, -1.0)
        b.plane_face(ends[P]["p1"], nrm, [[e1n, end_edge[Q], e2n, end_edge[P]]])
    else:
        L = G.dot(G.sub(pQ, pP), axis_n)
        c0 = centre[P]
        surf = {"t": "cylinder", "o": list(c0), "a": list(axis_n), "x": list(G.unit(G.sub(ends[P]["p1"], c0))), "r": float(size)}
        dom = [0.0, sweep, min(0.0, L), max(0.0, L)]
        if L > 0:
            rec = {"bottom": (end_edge[P], 1), "right": (e2n, 1), "top": (end_edge[Q], -1), "left": (e1n, -1)}
        else:
            rec = {"bottom": (end_edge[Q], 1), "right": (e2n, -1), "top": (end_edge[P], -1), "left": (e1n, 1)}
        mid = surface_point(surf, sweep / 2, 0.5 * (dom[2] + dom[3]))
        away = G.sub(mid, G.add(c0, G.mul(axis_n, 0.5 * (dom[2] + dom[3]))))
        b.patch_face(surf, dom, rec, G.mul(away, -sgn))
    del b.e[eid]
    del b.v[P]
    del b.v[Q]
    res = validate(b)
    _need(res["ok"], "the rounded solid would be invalid: %s" % "; ".join(res["errors"][:2]))
    return b, {"edge": eid, "new_faces": [list(b.f)[-1]], "setback": setback, "convex": convex, "angle_degrees": math.degrees(alpha)}


def round_edges(b: Brep, edges: Sequence[str], mode: str, size: float) -> tuple[Brep, list[dict]]:
    """One after the other: an edge that shares a corner with an earlier one is refused (its corner is no longer a plain three-face corner)."""
    _need(edges, "choose at least one edge")
    out, rep = b, []
    for eid in edges:
        out, r = round_edge(out, eid, mode, size)
        rep.append(r)
    return out, rep


def edges_between(b: Brep, faces: Sequence[str]) -> list[str]:
    """Edges shared by two of the listed faces (mesh face ids ``F3:2:5`` count as face ``F3``)."""
    ids = {str(f).split(":")[0] for f in faces}
    unknown = sorted(i for i in ids if i not in b.f)
    _need(not unknown, "no such face: %s" % ", ".join(unknown))
    out = [eid for eid, uses in b.edge_faces().items() if len(uses) == 2 and uses[0][0] in ids and uses[1][0] in ids and uses[0][0] != uses[1][0]]
    _need(out, "no edge lies between two of the chosen faces; choose the two faces that meet at the edge")
    return sorted(out)
