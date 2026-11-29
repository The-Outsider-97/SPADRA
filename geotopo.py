"""Planar-face topology of a triangle mesh, and a deterministic old-to-new mapping of faces after an edit.

This is the *pure* half of SPADRA's persistent geometry references (``georef.py`` is the project-bound half). It knows nothing about a project: it takes the evaluated
world mesh SGEO produces and answers three questions with plain data.

  1. what are the faces, feature edges and corners?   :func:`build_topology` welds the mesh, grows faces over adjacent coplanar triangles (a triangulated wall side is
                                                       one face, two coplanar patches that only touch at a corner are two) and chains feature edges between face pairs
  2. where did an old face go?                         :func:`map_faces` compares stored face snapshots with the faces of the edited mesh by *projected overlap* and says
                                                       ``resolved`` (moved/resized allowed), ``split``, ``merged``, ``deleted`` or ``ambiguous``. It never picks a winner
                                                       among several equally good candidates: an ambiguous answer is the answer
  3. where is the point / line a face pair defines?    :func:`plane_intersection_line`, :func:`three_plane_point`

Nothing here is a heuristic guess dressed as an identity: every decision is a measurable overlap or distance against a stated tolerance, and the tolerances are
arguments (``Tol``), not hidden constants. Indices into the mesh are *never* identities; they are only used inside one call.

Honest limits: faces are planar patches. A curved surface tessellated into triangles becomes many small planar faces and is reported as such (``Topology.curved_hint``);
this module does not claim a persistent identity for a patch of a smooth surface."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

Pt = tuple[float, float, float]


class TopologyError(ValueError):
    """The mesh cannot be analysed (not finite, too large for the bounded matcher...). The message says why; callers report it, they do not retry silently."""


@dataclass(frozen=True)
class Tol:
    """Every tolerance the module uses, explicit. ``lin`` is metres (vertex welding, coplanarity); ``ang`` is the allowed ``1 - cos`` between two normals;
    ``min_overlap`` is the smallest overlap, as a fraction of the smaller face, that counts as 'the same place'; ``max_pairs`` bounds the work of one overlap test."""
    lin: float = 1e-6
    ang: float = 1e-9
    min_overlap: float = 1e-3
    max_pairs: int = 4_000_000


DEFAULT_TOL = Tol()


# ----------------------------------------------------------------------------------------------------------------------- vector helpers
def _sub(a: Sequence[float], b: Sequence[float]) -> Pt:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Sequence[float], b: Sequence[float]) -> Pt:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a: Sequence[float], k: float) -> Pt:
    return (a[0] * k, a[1] * k, a[2] * k)


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Sequence[float], b: Sequence[float]) -> Pt:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a: Sequence[float]) -> float:
    return math.sqrt(_dot(a, a))


def _unit(a: Sequence[float]) -> Pt:
    n = _norm(a)
    if n == 0.0:
        raise TopologyError("a zero-length vector has no direction")
    return (a[0] / n, a[1] / n, a[2] / n)


def _basis(normal: Sequence[float]) -> tuple[Pt, Pt]:
    """Two unit vectors spanning the plane with this normal. Deterministic: the same normal always gives the same basis (so stored 2D data stays comparable)."""
    n = _unit(normal)
    helper = (1.0, 0.0, 0.0) if abs(n[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = _unit(_cross(helper, n))
    return u, _cross(n, u)


# ----------------------------------------------------------------------------------------------------------------------- face snapshots
@dataclass(frozen=True)
class FaceSnap:
    """A planar face as it was at one moment: enough to find it again, small enough to store in the element. ``tris`` are world-space triangles (the face's own, after
    welding). It is a *snapshot*, not an identity: the identity is the reference id the registry assigns."""
    normal: Pt
    offset: float
    area: float
    centroid: Pt
    tris: tuple[tuple[Pt, Pt, Pt], ...]

    def to_dict(self) -> dict[str, Any]:
        return {"normal": [round(c, 12) for c in self.normal], "offset": round(self.offset, 9), "area": round(self.area, 12),
                "centroid": [round(c, 9) for c in self.centroid], "tris": [[[round(c, 9) for c in p] for p in t] for t in self.tris]}

    @staticmethod
    def from_dict(data: Mapping[str, Any]) -> "FaceSnap":
        try:
            return FaceSnap(tuple(float(c) for c in data["normal"]), float(data["offset"]), float(data["area"]),            # type: ignore[arg-type]
                            tuple(float(c) for c in data["centroid"]),                                                    # type: ignore[arg-type]
                            tuple(tuple(tuple(float(c) for c in p) for p in t) for t in data["tris"]))                    # type: ignore[arg-type]
        except (KeyError, TypeError, ValueError) as exc:
            raise TopologyError(f"a stored face snapshot is damaged: {exc}") from exc


def snap_from_tris(tris: Sequence[Sequence[Sequence[float]]]) -> FaceSnap:
    """A snapshot of a planar patch given as triangles (area-weighted normal, plane offset and centroid)."""
    area = 0.0
    nx = [0.0, 0.0, 0.0]
    cx = [0.0, 0.0, 0.0]
    for a, b, c in tris:
        cr = _cross(_sub(b, a), _sub(c, a))
        ar = _norm(cr) / 2.0
        for i in range(3):
            nx[i] += cr[i] / 2.0
            cx[i] += (a[i] + b[i] + c[i]) / 3.0 * ar
        area += ar
    if area <= 0.0:
        raise TopologyError("a face with no area has no plane")
    n = _unit(nx)
    centroid = (cx[0] / area, cx[1] / area, cx[2] / area)
    return FaceSnap(n, _dot(n, centroid), area, centroid, tuple(tuple(tuple(float(x) for x in p) for p in t) for t in tris))


@dataclass
class Face:
    index: int
    normal: Pt
    offset: float
    area: float
    centroid: Pt
    tris: list[tuple[Pt, Pt, Pt]]
    vertices: set[int]

    def snap(self) -> FaceSnap:
        return FaceSnap(self.normal, self.offset, self.area, self.centroid, tuple(self.tris))


@dataclass
class Edge:
    """A maximal straight feature edge between two faces (the line where they meet), from ``a`` to ``b``."""
    faces: tuple[int, int]
    a: Pt
    b: Pt

    @property
    def length(self) -> float:
        return _norm(_sub(self.b, self.a))


@dataclass
class Topology:
    faces: list[Face]
    edges: list[Edge]
    corners: list[Pt]
    degenerate_triangles: int = 0
    open_edges: int = 0
    nonmanifold_edges: int = 0
    curved_hint: bool = False

    def face_at(self, p: Sequence[float], tol: Tol = DEFAULT_TOL) -> list[int]:
        """Faces whose plane contains ``p`` and whose triangles contain the projected point (usually one; several at a shared edge or corner)."""
        out = []
        for f in self.faces:
            if abs(_dot(f.normal, p) - f.offset) > tol.lin * 10:
                continue
            u, v = _basis(f.normal)
            q = (_dot(p, u), _dot(p, v))
            if any(_point_in_tri(q, _proj(t, u, v), tol.lin * 10) for t in f.tris):
                out.append(f.index)
        return out


# ----------------------------------------------------------------------------------------------------------------------- building
def _check_mesh(vertices: Sequence[Sequence[float]], faces: Sequence[Sequence[int]]) -> None:
    if not faces:
        raise TopologyError("the mesh has no triangles")
    n = len(vertices)
    for p in vertices:
        if len(p) != 3 or not all(math.isfinite(c) for c in p):
            raise TopologyError("the mesh has non-finite coordinates")
    for t in faces:
        if len(t) != 3 or any((not isinstance(i, int)) or i < 0 or i >= n for i in t):
            raise TopologyError("a triangle refers to a vertex that does not exist")


class _UF:
    def __init__(self, n: int) -> None:
        self.p = list(range(n))

    def find(self, x: int) -> int:
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)                           # the lowest triangle index is the root: grouping is independent of traversal order


def build_topology(vertices: Sequence[Sequence[float]], faces: Sequence[Sequence[int]], tol: Tol = DEFAULT_TOL) -> Topology:
    """Faces (connected coplanar triangle patches), feature edges and corners of a triangle mesh in world space. Deterministic: the same mesh gives the same lists in the same order."""
    _check_mesh(vertices, faces)
    weld: dict[tuple[int, int, int], int] = {}
    pts: list[Pt] = []
    remap: list[int] = []
    for v in vertices:
        key = (round(v[0] / tol.lin), round(v[1] / tol.lin), round(v[2] / tol.lin))
        if key not in weld:
            weld[key] = len(pts)
            pts.append((float(v[0]), float(v[1]), float(v[2])))
        remap.append(weld[key])
    tris: list[tuple[int, int, int]] = []
    normals: list[Pt] = []
    areas: list[float] = []
    degenerate = 0
    for t in faces:
        a, b, c = (remap[i] for i in t)
        if a == b or b == c or a == c:
            degenerate += 1
            continue
        cr = _cross(_sub(pts[b], pts[a]), _sub(pts[c], pts[a]))
        ar = _norm(cr)
        if ar <= tol.lin * tol.lin:                                     # a sliver with (numerically) no area has no plane; counted, never given an arbitrary one
            degenerate += 1
            continue
        tris.append((a, b, c))
        normals.append((cr[0] / ar, cr[1] / ar, cr[2] / ar))
        areas.append(ar / 2.0)
    if not tris:
        raise TopologyError("every triangle of the mesh is degenerate")
    edge_tris: dict[tuple[int, int], list[int]] = {}
    for k, (a, b, c) in enumerate(tris):
        for u, w in ((a, b), (b, c), (c, a)):
            edge_tris.setdefault((min(u, w), max(u, w)), []).append(k)
    uf = _UF(len(tris))
    open_edges = nonmanifold = 0
    offs = [_dot(normals[k], pts[tris[k][0]]) for k in range(len(tris))]
    for (u, w), ks in edge_tris.items():
        if len(ks) == 1:
            open_edges += 1
        elif len(ks) > 2:
            nonmanifold += 1
        for i in range(len(ks)):
            for j in range(i + 1, len(ks)):
                a, b = ks[i], ks[j]
                if 1.0 - _dot(normals[a], normals[b]) <= tol.ang and abs(offs[a] - offs[b]) <= tol.lin:
                    uf.union(a, b)
    groups: dict[int, list[int]] = {}
    for k in range(len(tris)):
        groups.setdefault(uf.find(k), []).append(k)
    face_of = [0] * len(tris)
    out_faces: list[Face] = []
    for root in sorted(groups):
        ks = groups[root]
        area = sum(areas[k] for k in ks)
        n = _unit(tuple(sum(normals[k][i] * areas[k] for k in ks) for i in range(3)))              # type: ignore[arg-type]
        cx = [0.0, 0.0, 0.0]
        for k in ks:
            tri_c = _scale(_add(_add(pts[tris[k][0]], pts[tris[k][1]]), pts[tris[k][2]]), 1.0 / 3.0)
            for i in range(3):
                cx[i] += tri_c[i] * areas[k]
        centroid = (cx[0] / area, cx[1] / area, cx[2] / area)
        index = len(out_faces)
        for k in ks:
            face_of[k] = index
        out_faces.append(Face(index, n, _dot(n, centroid), area, centroid,
                              [(pts[tris[k][0]], pts[tris[k][1]], pts[tris[k][2]]) for k in ks], {i for k in ks for i in tris[k]}))
    # feature edges: an edge shared by two triangles of different faces, chained into maximal straight segments per face pair
    segs: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for (u, w), ks in edge_tris.items():
        if len(ks) != 2:
            continue
        fa, fb = face_of[ks[0]], face_of[ks[1]]
        if fa != fb:
            segs.setdefault((min(fa, fb), max(fa, fb)), []).append((u, w))
    edges: list[Edge] = []
    for pair in sorted(segs):
        edges.extend(_chain(pair, segs[pair], pts, tol))
    corner_keys: dict[tuple[int, int, int], Pt] = {}
    for e in edges:
        for p in (e.a, e.b):
            corner_keys.setdefault((round(p[0] / tol.lin), round(p[1] / tol.lin), round(p[2] / tol.lin)), p)
    corners = [corner_keys[k] for k in sorted(corner_keys)]
    curved = len(out_faces) >= 12 and sum(1 for f in out_faces if f.area < 0.02 * (sum(g.area for g in out_faces) / len(out_faces))) > len(out_faces) // 2
    return Topology(out_faces, edges, corners, degenerate, open_edges, nonmanifold, curved)


def _chain(pair: tuple[int, int], segs: list[tuple[int, int]], pts: Sequence[Pt], tol: Tol) -> list[Edge]:
    """Join the unit segments between one face pair into maximal collinear runs."""
    adj: dict[int, list[int]] = {}
    for u, w in segs:
        adj.setdefault(u, []).append(w)
        adj.setdefault(w, []).append(u)
    seen: set[tuple[int, int]] = set()
    out: list[Edge] = []

    def key(a: int, b: int) -> tuple[int, int]:
        return (min(a, b), max(a, b))

    for u, w in sorted(segs):
        if key(u, w) in seen:
            continue
        seen.add(key(u, w))
        direction = _unit(_sub(pts[w], pts[u]))
        ends = [u, w]
        for side in (0, 1):                                              # extend both ends while a collinear continuation exists
            while True:
                tip, prev = (ends[0], ends[1]) if side == 0 else (ends[-1], ends[-2])
                nxt = None
                for c in sorted(adj.get(tip, [])):
                    if c == prev or key(tip, c) in seen:
                        continue
                    d = _unit(_sub(pts[c], pts[tip]))
                    if abs(abs(_dot(d, direction)) - 1.0) <= 1e-9:
                        nxt = c
                        break
                if nxt is None:
                    break
                seen.add(key(tip, nxt))
                if side == 0:
                    ends.insert(0, nxt)
                else:
                    ends.append(nxt)
        out.append(Edge(pair, pts[ends[0]], pts[ends[-1]]))
    return out


# ----------------------------------------------------------------------------------------------------------------------- planar overlap
def _proj(t: Sequence[Sequence[float]], u: Pt, v: Pt) -> list[tuple[float, float]]:
    return [(_dot(p, u), _dot(p, v)) for p in t]


def _area2(poly: Sequence[tuple[float, float]]) -> float:
    return sum(poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1] for i in range(len(poly))) / 2.0


def _ccw(poly: list[tuple[float, float]]) -> list[tuple[float, float]]:
    return poly if _area2(poly) >= 0 else poly[::-1]


def _clip(subject: list[tuple[float, float]], a: tuple[float, float], b: tuple[float, float]) -> list[tuple[float, float]]:
    """Keep the part of ``subject`` to the left of the directed line a->b (Sutherland-Hodgman; ``subject`` and the clip polygon are convex)."""
    out: list[tuple[float, float]] = []
    d = [(b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) for p in subject]
    for i in range(len(subject)):
        j = (i + 1) % len(subject)
        if d[i] >= 0:
            out.append(subject[i])
        if (d[i] > 0 and d[j] < 0) or (d[i] < 0 and d[j] > 0):
            t = d[i] / (d[i] - d[j])
            out.append((subject[i][0] + (subject[j][0] - subject[i][0]) * t, subject[i][1] + (subject[j][1] - subject[i][1]) * t))
    return out


def _tri_overlap(t1: list[tuple[float, float]], t2: list[tuple[float, float]]) -> float:
    s = _ccw(list(t1))
    c = _ccw(list(t2))
    for i in range(3):
        if not s:
            return 0.0
        s = _clip(s, c[i], c[(i + 1) % 3])
    return abs(_area2(s)) if len(s) >= 3 else 0.0


def _point_in_tri(q: tuple[float, float], t: Sequence[tuple[float, float]], eps: float) -> bool:
    t = _ccw(list(t))
    for i in range(3):
        a, b = t[i], t[(i + 1) % 3]
        edge = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
        if ((b[0] - a[0]) * (q[1] - a[1]) - (b[1] - a[1]) * (q[0] - a[0])) / edge < -eps:
            return False
    return True


def overlap_area(a: FaceSnap, b: FaceSnap, tol: Tol = DEFAULT_TOL) -> float:
    """Area of the common region of two parallel planar faces when both are projected on the plane of ``a``. Bounded work: raises ``TopologyError`` past ``tol.max_pairs``."""
    u, v = _basis(a.normal)
    pa = [_proj(t, u, v) for t in a.tris]
    pb = [_proj(t, u, v) for t in b.tris]
    if len(pa) * len(pb) > tol.max_pairs:
        raise TopologyError(f"the faces are too complex to compare exactly ({len(pa)} x {len(pb)} triangles); simplify the model or raise the limit")
    boxb = [(min(p[0] for p in t), max(p[0] for p in t), min(p[1] for p in t), max(p[1] for p in t)) for t in pb]
    total = 0.0
    for t in pa:
        x0, x1, y0, y1 = min(p[0] for p in t), max(p[0] for p in t), min(p[1] for p in t), max(p[1] for p in t)
        for s, (bx0, bx1, by0, by1) in zip(pb, boxb):
            if bx1 < x0 or bx0 > x1 or by1 < y0 or by0 > y1:
                continue
            total += _tri_overlap(t, s)
    return total


# ----------------------------------------------------------------------------------------------------------------------- mapping old faces to new faces
STATES = ("resolved", "split", "merged", "deleted", "ambiguous")


def map_faces(old: Sequence[FaceSnap], new: Sequence[FaceSnap], tol: Tol = DEFAULT_TOL) -> list[dict[str, Any]]:
    """For every old face, where it is now. Each answer is a dict with ``state`` (see ``STATES``), ``targets`` (indices into ``new``), and the evidence: ``overlap`` per target
    as a fraction of the old face's area, ``coplanar`` (the face did not move) and ``moved``/``resized`` flags.

    Rules (all decided by measured overlap, none by index or order):
      * candidates are new faces with the same orientation that overlap the old face by at least ``tol.min_overlap`` of the smaller of the two
      * coplanar candidates (the face stayed in its plane) are preferred; parallel faces elsewhere only count when there is no coplanar candidate (the face *moved*)
      * one candidate that no other old face also claims            -> ``resolved``
      * one candidate that other old faces also claim              -> ``merged`` (the old face is now a part of a larger face)
      * several coplanar candidates, each claimed by this face only -> ``split`` (the face was divided; the pieces are the targets)
      * several candidates that cannot be told apart (e.g. the face moved onto a spot where two parallel faces lie) -> ``ambiguous``: never resolved by picking one
      * no candidate                                                 -> ``deleted``"""
    claims: dict[int, set[int]] = {}
    per_old: list[dict[str, Any]] = []
    raw: list[list[tuple[int, float, bool]]] = []
    for i, o in enumerate(old):
        cands: list[tuple[int, float, bool]] = []
        for j, n in enumerate(new):
            if 1.0 - _dot(o.normal, n.normal) > tol.ang:
                continue
            ov = overlap_area(o, n, tol)
            if ov <= 0.0 or ov < tol.min_overlap * min(o.area, n.area):
                continue
            cands.append((j, ov, abs(o.offset - n.offset) <= tol.lin))
        raw.append(cands)
    occupied = {c[0] for cands in raw for c in cands if c[2]}          # new faces that some old face still lies in (coplanar): nobody else may 'move' onto them
    for cands in raw:
        coplanar = [c for c in cands if c[2]]
        chosen = coplanar if coplanar else [c for c in cands if c[0] not in occupied]
        per_old.append({"coplanar": bool(coplanar), "cands": chosen})
        for j, _, _ in chosen:
            claims.setdefault(j, set()).add(len(per_old) - 1)
    out: list[dict[str, Any]] = []
    for i, o in enumerate(old):
        cands = per_old[i]["cands"]
        copl = per_old[i]["coplanar"]
        base: dict[str, Any] = {"targets": [c[0] for c in cands], "overlap": [round(c[1] / o.area, 9) if o.area > 0 else 0.0 for c in cands], "coplanar": copl}
        if not cands:
            out.append({**base, "state": "deleted", "reason": "no face of the edited geometry lies where this face was"})
        elif len(cands) == 1:
            j = cands[0][0]
            n = new[j]
            flags = {"moved": not copl, "resized": abs(n.area - o.area) > max(tol.lin, 1e-9) * max(1.0, o.area)}
            if len(claims[j]) > 1:
                out.append({**base, **flags, "state": "merged", "reason": "this face is now part of a larger face that also covers other former faces"})
            else:
                out.append({**base, **flags, "state": "resolved"})
        elif copl and all(len(claims[c[0]]) == 1 for c in cands):
            out.append({**base, "state": "split", "reason": f"this face was divided into {len(cands)} faces"})
        else:
            out.append({**base, "state": "ambiguous", "reason": f"{len(cands)} faces of the edited geometry match this face equally well; none is chosen automatically"})
    return out


# ----------------------------------------------------------------------------------------------------------------------- plane algebra
def plane_intersection_line(n1: Sequence[float], d1: float, n2: Sequence[float], d2: float, tol: Tol = DEFAULT_TOL) -> tuple[Pt, Pt]:
    """The line where two planes ``n.p = d`` meet: ``(point, unit direction)``. Parallel planes have no line: ``TopologyError``."""
    direction = _cross(n1, n2)
    m = _norm(direction)
    if m < 1e-9:
        raise TopologyError("the two faces are parallel; they do not meet in an edge")
    p = _scale(_add(_scale(_cross(n2, direction), d1), _scale(_cross(direction, n1), d2)), 1.0 / (m * m))
    return p, (direction[0] / m, direction[1] / m, direction[2] / m)


def three_plane_point(planes: Sequence[tuple[Sequence[float], float]]) -> Pt:
    """The single point common to three planes (Cramer's rule). Planes that are not independent have no single point: ``TopologyError``."""
    (n1, d1), (n2, d2), (n3, d3) = planes
    det = _dot(n1, _cross(n2, n3))
    if abs(det) < 1e-9:
        raise TopologyError("the three faces do not meet in a single point")
    c = _add(_add(_scale(_cross(n2, n3), d1), _scale(_cross(n3, n1), d2)), _scale(_cross(n1, n2), d3))
    return (c[0] / det, c[1] / det, c[2] / det)


def point_segment_distance(p: Sequence[float], a: Sequence[float], b: Sequence[float]) -> float:
    ab = _sub(b, a)
    L2 = _dot(ab, ab)
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, _dot(_sub(p, a), ab) / L2))
    q = _add(a, _scale(ab, t))
    return _norm(_sub(p, q))


def ray_triangle(origin: Sequence[float], direction: Sequence[float], tri: Sequence[Sequence[float]], eps: float = 1e-12) -> float | None:
    """Moeller-Trumbore. Distance along the ray to the triangle, or ``None``. Back faces count (the caller decides what to do with them)."""
    e1, e2 = _sub(tri[1], tri[0]), _sub(tri[2], tri[0])
    h = _cross(direction, e2)
    a = _dot(e1, h)
    if abs(a) < eps:
        return None
    f = 1.0 / a
    s = _sub(origin, tri[0])
    u = f * _dot(s, h)
    if u < -1e-12 or u > 1 + 1e-12:
        return None
    q = _cross(s, e1)
    v = f * _dot(direction, q)
    if v < -1e-12 or u + v > 1 + 1e-12:
        return None
    t = f * _dot(e2, q)
    return t if t > eps else None


def iter_pairs(items: Iterable[Any]) -> Iterable[tuple[Any, Any]]:
    items = list(items)
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            yield items[i], items[j]
