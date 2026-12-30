"""Modeller's polygon-mesh geometry: the editable representation, the parametric primitives and the triangulation used for display and validation.

This is not a second geometry kernel. SGEO owns the stored geometry kinds (mesh, NURBS, B-rep) and its own modifier evaluator; this module is the *editable
polygonal surface* that Modeller's direct modelling and its deformers act on, with identities that survive an edit:

* ``PolyMesh.v``  vertex id -> (x, y, z), insertion ordered;
* ``PolyMesh.f``  face id -> ordered vertex ids (counter-clockwise seen from outside), any polygon with three or more corners;
* ``PolyMesh.h``  face id -> hole loops (clockwise relative to the face), only for faces that have holes;
* an edge is the pair of its two vertex ids (``edge_id``); it needs no storage of its own.

Primitives build their identities from lattice indices (``f+z:0:0``, ``side:2:5``), so changing a radius or a dimension keeps every id and a reference to "the
top face" keeps meaning the top face. Coordinates are in the model unit; ``z`` is up. A primitive that is curved is a *tessellated approximation*; the
validator reports it as such together with the analytic value it approximates.
"""
from __future__ import annotations

import math
from typing import Iterable, Iterator, Sequence

from .errors import ModellerError

Vec = tuple[float, float, float]
EPS = 1e-12


# ------------------------------------------------------------------------------------------------------------------ vectors
def sub(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def add(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def mul(a: Sequence[float], s: float) -> Vec:
    return (a[0] * s, a[1] * s, a[2] * s)


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Sequence[float], b: Sequence[float]) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def length(a: Sequence[float]) -> float:
    return math.sqrt(dot(a, a))


def unit(a: Sequence[float]) -> Vec:
    n = length(a)
    if n < EPS:
        raise ModellerError("a direction has zero length")
    return (a[0] / n, a[1] / n, a[2] / n)


def lerp(a: Sequence[float], b: Sequence[float], t: float) -> Vec:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def edge_id(a: str, b: str) -> str:
    """The identity of the edge between two vertices; the same whichever end is named first."""
    return "%s|%s" % ((a, b) if a <= b else (b, a))


def split_edge_id(e: str) -> tuple[str, str]:
    a, _, b = e.partition("|")
    return a, b


def newell(points: Sequence[Sequence[float]]) -> Vec:
    """Area-weighted normal of a polygon loop (twice the vector area): robust for non-convex and slightly non-planar loops."""
    nx = ny = nz = 0.0
    n = len(points)
    for i in range(n):
        x1, y1, z1 = points[i]
        x2, y2, z2 = points[(i + 1) % n]
        nx += (y1 - y2) * (z1 + z2)
        ny += (z1 - z2) * (x1 + x2)
        nz += (x1 - x2) * (y1 + y2)
    return (nx, ny, nz)


# ------------------------------------------------------------------------------------------------------------------ the mesh
class PolyMesh:
    """An editable polygon surface with persistent vertex and face identities (see the module doc)."""

    __slots__ = ("v", "f", "h", "_tri")

    def __init__(self) -> None:
        self.v: dict[str, Vec] = {}
        self.f: dict[str, list[str]] = {}
        self.h: dict[str, list[list[str]]] = {}
        self._tri: dict[str, tuple[list, list, list]] = {}                # triangulations a kernel already made, each with the loops it was made for

    # -- building
    def vertex(self, vid: str, p: Sequence[float]) -> str:
        self.v[vid] = (float(p[0]), float(p[1]), float(p[2]))
        return vid

    def face(self, fid: str, loop: Sequence[str], holes: Sequence[Sequence[str]] | None = None) -> str:
        loop = list(loop)
        if len(loop) < 3 or len(set(loop)) != len(loop):
            raise ModellerError("face %s needs at least three distinct corners" % fid)
        if any(c not in self.v for c in loop):
            raise ModellerError("face %s refers to a vertex that does not exist" % fid)
        self.f[fid] = loop
        if holes:
            self.h[fid] = [list(x) for x in holes]
        else:
            self.h.pop(fid, None)
        return fid

    def remember(self, fid: str, triangles: Sequence[Sequence[str]]) -> None:
        """Keep a known-good triangulation of a face. It is used only while the face's loops are exactly what they are now."""
        self._tri[fid] = (list(self.f[fid]), [list(x) for x in self.h.get(fid, [])], [tuple(t) for t in triangles])

    def remembered(self, fid: str) -> list | None:
        r = self._tri.get(fid)
        return r[2] if r is not None and r[0] == self.f[fid] and r[1] == self.h.get(fid, []) else None

    def clone(self) -> "PolyMesh":
        m = PolyMesh()
        m._tri = dict(self._tri)
        m.v = dict(self.v)
        m.f = {k: list(x) for k, x in self.f.items()}
        m.h = {k: [list(l) for l in x] for k, x in self.h.items()}
        return m

    def to_dict(self) -> dict:
        d = {"v": {k: list(p) for k, p in self.v.items()}, "f": {k: list(x) for k, x in self.f.items()}}
        if self.h:
            d["h"] = {k: [list(l) for l in x] for k, x in self.h.items()}
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "PolyMesh":
        m = cls()
        try:
            for k, p in d["v"].items():
                m.vertex(k, p)
            for k, loop in d["f"].items():
                m.face(k, loop, (d.get("h") or {}).get(k))
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise ModellerError("the stored mesh is damaged: %s" % exc)
        return m

    # -- queries
    def loops(self, fid: str) -> Iterator[list[str]]:
        yield self.f[fid]
        for hole in self.h.get(fid, ()):
            yield hole

    def edges(self) -> dict[str, list[str]]:
        """edge id -> ids of the faces that use it (outer and hole loops)."""
        out: dict[str, list[str]] = {}
        for fid in self.f:
            for loop in self.loops(fid):
                for i, a in enumerate(loop):
                    out.setdefault(edge_id(a, loop[(i + 1) % len(loop)]), []).append(fid)
        return out

    def directed_edges(self) -> dict[tuple[str, str], list[str]]:
        out: dict[tuple[str, str], list[str]] = {}
        for fid in self.f:
            for loop in self.loops(fid):
                for i, a in enumerate(loop):
                    out.setdefault((a, loop[(i + 1) % len(loop)]), []).append(fid)
        return out

    def points(self, loop: Iterable[str]) -> list[Vec]:
        return [self.v[i] for i in loop]

    def face_normal(self, fid: str) -> Vec:
        """Unit normal of the face (outer loop), or (0, 0, 0) for a face with no area."""
        n = newell(self.points(self.f[fid]))
        l = length(n)
        return (0.0, 0.0, 0.0) if l < EPS else (n[0] / l, n[1] / l, n[2] / l)

    def face_area(self, fid: str) -> float:
        a = length(newell(self.points(self.f[fid]))) / 2.0
        for hole in self.h.get(fid, ()):
            a -= length(newell(self.points(hole))) / 2.0
        return a

    def face_center(self, fid: str) -> Vec:
        pts = self.points(self.f[fid])
        k = float(len(pts))
        return (sum(p[0] for p in pts) / k, sum(p[1] for p in pts) / k, sum(p[2] for p in pts) / k)

    def bounds(self) -> tuple[Vec, Vec] | None:
        if not self.v:
            return None
        xs, ys, zs = zip(*self.v.values())
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))

    def used_vertices(self) -> set[str]:
        s: set[str] = set()
        for fid in self.f:
            for loop in self.loops(fid):
                s.update(loop)
        return s

    def prune(self) -> "PolyMesh":
        """Drop vertices no face uses (after deleting or merging faces)."""
        used = self.used_vertices()
        for k in [k for k in self.v if k not in used]:
            del self.v[k]
        return self

    def flip(self) -> "PolyMesh":
        for fid, loop in self.f.items():
            loop.reverse()
        for fid, holes in self.h.items():
            for hole in holes:
                hole.reverse()
        self._tri = {k: (r[0][::-1], [h[::-1] for h in r[1]], [t[::-1] for t in r[2]]) for k, r in self._tri.items()}
        return self

    def transformed(self, fn) -> "PolyMesh":
        """A copy with every vertex passed through ``fn((x, y, z)) -> (x, y, z)``; identities are untouched."""
        m = self.clone()
        m.v = {k: tuple(float(c) for c in fn(p)) for k, p in self.v.items()}
        return m

    def signed_volume(self) -> float:
        """Volume enclosed by the outward-facing faces (positive when the faces point out). Meaningful only for a closed mesh."""
        vol = 0.0
        for fid in self.f:
            for a, b, c in triangulate_face(self, fid):
                p, q, r = self.v[a], self.v[b], self.v[c]
                vol += dot(p, cross(q, r)) / 6.0
        return vol

    def surface_area(self) -> float:
        return sum(self.face_area(f) for f in self.f)


# ----------------------------------------------------------------------------------------------------------- triangulation
def _project(points: Sequence[Vec], normal: Vec) -> list[tuple[float, float]]:
    """Drop the dominant axis of the normal; keeps the winding when the normal points the positive way."""
    ax = max(range(3), key=lambda i: abs(normal[i]))
    flip = normal[ax] < 0
    idx = [(1, 2), (2, 0), (0, 1)][ax]
    out = [(p[idx[0]], p[idx[1]]) for p in points]
    return [(-x, y) for x, y in out] if flip else out


def _area2(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _in_triangle(p, a, b, c, tol: float) -> bool:
    d1, d2, d3 = _area2(a, b, p), _area2(b, c, p), _area2(c, a, p)
    return d1 >= -tol and d2 >= -tol and d3 >= -tol


def _seg_cross(p1, p2, p3, p4) -> bool:
    d1, d2 = _area2(p3, p4, p1), _area2(p3, p4, p2)
    d3, d4 = _area2(p1, p2, p3), _area2(p1, p2, p4)
    return ((d1 > 0 > d2) or (d1 < 0 < d2)) and ((d3 > 0 > d4) or (d3 < 0 < d4))


def _bridge_holes(ids: list[str], pts: list[tuple[float, float]], holes: list[tuple[list[str], list[tuple[float, float]]]]) -> tuple[list[str], list[tuple[float, float]]]:
    """Join each hole to the outer loop by a double-walled bridge so a face with holes becomes one weakly simple polygon (used for triangulation only)."""
    ids, pts = list(ids), list(pts)
    pending = sorted(holes, key=lambda h: -max(p[0] for p in h[1]))
    for hid, hpts in pending:
        start = max(range(len(hpts)), key=lambda i: hpts[i][0])
        hp = hpts[start]
        order = sorted(range(len(pts)), key=lambda i: (pts[i][0] - hp[0]) ** 2 + (pts[i][1] - hp[1]) ** 2)
        chosen = None
        for oi in order:
            op = pts[oi]
            blocked = False
            for loop_pts in [pts] + [h[1] for h in pending]:                      # its own hole too: the bridge must not run through the hole to reach a nearer corner
                n = len(loop_pts)
                for k in range(n):
                    a, b = loop_pts[k], loop_pts[(k + 1) % n]
                    if a == op or b == op or a == hp or b == hp:
                        continue
                    if _seg_cross(hp, op, a, b):
                        blocked = True
                        break
                if blocked:
                    break
            if not blocked:
                chosen = oi
                break
        if chosen is None:
            raise ModellerError("a hole in a face cannot be connected to its outline (the holes overlap the outline or each other)")
        rot_ids = hid[start:] + hid[:start]
        rot_pts = hpts[start:] + hpts[:start]
        ids = ids[:chosen + 1] + rot_ids + [rot_ids[0], ids[chosen]] + ids[chosen + 1:]
        pts = pts[:chosen + 1] + rot_pts + [rot_pts[0], pts[chosen]] + pts[chosen + 1:]
    return ids, pts


def triangulate_face(mesh: PolyMesh, fid: str) -> list[tuple[str, str, str]]:
    """Triangles (vertex-id triples, same winding as the face) covering the face. Never emits a zero-area triangle; raises when the outline cannot be
    triangulated (self-intersecting or degenerate)."""
    loop = mesh.f[fid]
    holes = mesh.h.get(fid, [])
    if len(loop) == 3 and not holes:
        return [tuple(loop)]                                                                       # type: ignore[return-value]
    known = mesh.remembered(fid) if mesh._tri else None
    if known is not None:
        return list(known)
    pts3 = mesh.points(loop)
    normal = newell(pts3)
    if length(normal) < EPS:
        raise ModellerError("face %s has no area (its corners are collinear)" % fid, details={"face": fid})
    if len(loop) == 4 and not holes:
        q = [pts3[i] for i in range(4)]
        # the diagonal that gives two triangles facing the face normal, shorter one first
        cand = []
        for a, b in ((0, 2), (1, 3)):
            t1 = (loop[a], loop[(a + 1) % 4], loop[(a + 2) % 4]) if a == 0 else (loop[1], loop[2], loop[3])
            t2 = (loop[a], loop[(a + 2) % 4], loop[(a + 3) % 4]) if a == 0 else (loop[1], loop[3], loop[0])
            ok = all(dot(cross(sub(mesh.v[t[1]], mesh.v[t[0]]), sub(mesh.v[t[2]], mesh.v[t[0]])), normal) > 1e-18 for t in (t1, t2))
            if ok:
                cand.append((length(sub(q[a], q[(a + 2) % 4])) if a == 0 else length(sub(q[1], q[3])), [t1, t2]))
        if cand:
            return sorted(cand, key=lambda c: c[0])[0][1]
    ids = list(loop)
    pts = _project(pts3, normal)
    if holes:
        hl = []
        for h in holes:
            hl.append((list(h), _project(mesh.points(h), normal)))
        ids, pts = _bridge_holes(ids, pts, hl)
    n = len(ids)
    scale = max(abs(c) for p in pts for c in p) or 1.0
    tol = 1e-12 * scale * scale
    alive = list(range(n))
    tris: list[tuple[str, str, str]] = []
    guard = 0
    # What is known about a corner: its neighbours when it was measured, its quality as an ear (None: not one), and the corner found inside it. Cutting an ear only ever takes corners
    # away, so an ear stays an ear until a neighbour goes, and a corner with something inside it stays blocked until that something goes: only the rest is measured again.
    known_ears: dict[int, tuple[int, int, float | None, int]] = {}
    gone = [False] * n
    while len(alive) > 3 and guard < 4 * n * n:
        guard += 1
        best = None
        m = len(alive)
        for k in range(m):
            i0, i1, i2 = alive[k - 1], alive[k], alive[(k + 1) % m]
            seen = known_ears.get(i1)
            if seen is None or seen[0] != i0 or seen[1] != i2 or (seen[3] >= 0 and gone[seen[3]]):
                a, b, c = pts[i0], pts[i1], pts[i2]
                ar = _area2(a, b, c)
                q, inside = None, -1
                if ar > tol:
                    for j in alive:
                        if j in (i0, i1, i2):
                            continue
                        if pts[j] in (a, b, c):                                                # bridge duplicates share coordinates
                            continue
                        if _in_triangle(pts[j], a, b, c, tol):
                            inside = j
                            break
                    else:
                        q = ar / max((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (b[0] - c[0]) ** 2 + (b[1] - c[1]) ** 2 + (c[0] - a[0]) ** 2 + (c[1] - a[1]) ** 2, 1e-300)
                seen = known_ears[i1] = (i0, i2, q, inside)
            if seen[2] is not None and (best is None or seen[2] > best[0]):
                best = (seen[2], k)
        if best is None:
            # only collinear/degenerate corners are left: drop one collinear corner (no area is lost) and continue
            drop = None
            for k in range(m):
                i0, i1, i2 = alive[k - 1], alive[k], alive[(k + 1) % m]
                if abs(_area2(pts[i0], pts[i1], pts[i2])) <= tol:
                    drop = k
                    break
            if drop is None:
                raise ModellerError("face %s cannot be triangulated: its outline crosses itself" % fid, details={"face": fid})
            gone[alive.pop(drop)] = True
            continue
        k = best[1]
        i0, i1, i2 = alive[k - 1], alive[k], alive[(k + 1) % len(alive)]
        t = (ids[i0], ids[i1], ids[i2])
        if len(set(t)) == 3:
            tris.append(t)
        gone[alive.pop(k)] = True
    if len(alive) == 3:
        t = tuple(ids[i] for i in alive)
        if len(set(t)) == 3 and abs(_area2(*(pts[i] for i in alive))) > tol:
            tris.append(t)                                                                         # type: ignore[arg-type]
    if not tris:
        raise ModellerError("face %s cannot be triangulated" % fid, details={"face": fid})
    return tris


def triangulate(mesh: PolyMesh) -> dict:
    """Indexed triangles for display and for SGEO: ``vertices`` (insertion order), ``triangles`` (index triples), ``triangle_faces`` (the face id of each
    triangle) and ``vertex_ids``. Only vertices that a face uses are emitted."""
    used = mesh.used_vertices()
    order = [k for k in mesh.v if k in used]
    index = {k: i for i, k in enumerate(order)}
    tris: list[list[int]] = []
    owners: list[str] = []
    for fid in mesh.f:
        for a, b, c in triangulate_face(mesh, fid):
            tris.append([index[a], index[b], index[c]])
            owners.append(fid)
    return {"vertices": [list(mesh.v[k]) for k in order], "triangles": tris, "triangle_faces": owners, "vertex_ids": order}


# ------------------------------------------------------------------------------------------------------------- primitives
def _need(cond: bool, message: str) -> None:
    if not cond:
        raise ModellerError(message)


def _pos(args: dict, key: str) -> float:
    v = float(args[key])
    _need(math.isfinite(v) and v > 0, "'%s' must be greater than zero" % key)
    return v


def _count(args: dict, key: str, lo: int, hi: int) -> int:
    v = args[key]
    _need(isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v - round(v)) < 1e-9, "'%s' must be a whole number" % key)
    v = int(round(v))
    _need(lo <= v <= hi, "'%s' must be between %d and %d" % (key, lo, hi))
    return v


def box(width: float, depth: float, height: float, nx: int = 1, ny: int = 1, nz: int = 1) -> PolyMesh:
    """An axis-aligned box centred on x and y, standing on z = 0. ``nx``, ``ny``, ``nz`` subdivide each side."""
    m = PolyMesh()
    for i in range(nx + 1):
        for j in range(ny + 1):
            for k in range(nz + 1):
                if i in (0, nx) or j in (0, ny) or k in (0, nz):
                    m.vertex("v%d_%d_%d" % (i, j, k), (-width / 2 + width * i / nx, -depth / 2 + depth * j / ny, height * k / nz))
    v = lambda i, j, k: "v%d_%d_%d" % (i, j, k)
    for i in range(nx):
        for j in range(ny):
            m.face("f-z:%d:%d" % (i, j), [v(i, j, 0), v(i, j + 1, 0), v(i + 1, j + 1, 0), v(i + 1, j, 0)])
            m.face("f+z:%d:%d" % (i, j), [v(i, j, nz), v(i + 1, j, nz), v(i + 1, j + 1, nz), v(i, j + 1, nz)])
    for i in range(nx):
        for k in range(nz):
            m.face("f-y:%d:%d" % (i, k), [v(i, 0, k), v(i + 1, 0, k), v(i + 1, 0, k + 1), v(i, 0, k + 1)])
            m.face("f+y:%d:%d" % (i, k), [v(i + 1, ny, k), v(i, ny, k), v(i, ny, k + 1), v(i + 1, ny, k + 1)])
    for j in range(ny):
        for k in range(nz):
            m.face("f-x:%d:%d" % (j, k), [v(0, j, k), v(0, j, k + 1), v(0, j + 1, k + 1), v(0, j + 1, k)])
            m.face("f+x:%d:%d" % (j, k), [v(nx, j, k), v(nx, j + 1, k), v(nx, j + 1, k + 1), v(nx, j, k + 1)])
    return m


def plane(width: float, depth: float, nx: int = 1, ny: int = 1) -> PolyMesh:
    """An open rectangular surface in z = 0 facing +z."""
    m = PolyMesh()
    for i in range(nx + 1):
        for j in range(ny + 1):
            m.vertex("v%d_%d" % (i, j), (-width / 2 + width * i / nx, -depth / 2 + depth * j / ny, 0.0))
    for i in range(nx):
        for j in range(ny):
            m.face("f:%d:%d" % (i, j), ["v%d_%d" % (i, j), "v%d_%d" % (i + 1, j), "v%d_%d" % (i + 1, j + 1), "v%d_%d" % (i, j + 1)])
    return m


def cone(radius: float, radius_top: float, height: float, segments: int, height_segments: int = 1, caps: bool = True) -> PolyMesh:
    """A frustum (cylinder when the radii are equal, cone when ``radius_top`` is 0) standing on z = 0 with its axis along z."""
    m = PolyMesh()
    n, hs = segments, height_segments
    apex = radius_top <= 0.0
    for k in range(hs + 1):
        t = k / hs
        r = radius + (radius_top - radius) * t
        if apex and k == hs:
            m.vertex("apex", (0.0, 0.0, height))
            continue
        for i in range(n):
            a = 2 * math.pi * i / n
            m.vertex("r%d:%d" % (k, i), (r * math.cos(a), r * math.sin(a), height * t))
    for k in range(hs):
        for i in range(n):
            i2 = (i + 1) % n
            if apex and k == hs - 1:
                m.face("side:%d:%d" % (k, i), ["r%d:%d" % (k, i), "r%d:%d" % (k, i2), "apex"])
            else:
                m.face("side:%d:%d" % (k, i), ["r%d:%d" % (k, i), "r%d:%d" % (k, i2), "r%d:%d" % (k + 1, i2), "r%d:%d" % (k + 1, i)])
    if caps:
        m.face("cap:bot", ["r0:%d" % i for i in range(n - 1, -1, -1)])
        if not apex:
            m.face("cap:top", ["r%d:%d" % (hs, i) for i in range(n)])
    return m


def lathe(profile: Sequence[tuple[float, float]], segments: int, prefix: str = "l") -> PolyMesh:
    """A surface of revolution about the z axis. ``profile`` runs bottom to top as (radius, z); a point with radius 0 becomes a single pole vertex.
    Closed (a solid) when the profile starts and ends on the axis."""
    m = PolyMesh()
    n = segments
    pole = {}
    for k, (r, z) in enumerate(profile):
        if abs(r) < 1e-12:
            pole[k] = m.vertex("%sp%d" % (prefix, k), (0.0, 0.0, z))
        else:
            for i in range(n):
                a = 2 * math.pi * i / n
                m.vertex("%s%d:%d" % (prefix, k, i), (r * math.cos(a), r * math.sin(a), z))
    ring = lambda k, i: pole[k] if k in pole else "%s%d:%d" % (prefix, k, i % n)
    for k in range(len(profile) - 1):
        for i in range(n):
            quad = [ring(k, i), ring(k, i + 1), ring(k + 1, i + 1), ring(k + 1, i)]
            loop = [q for j, q in enumerate(quad) if q not in quad[:j]]
            m.face("%sf%d:%d" % (prefix, k, i), loop)
    return m


def sphere(radius: float, segments: int, rings: int) -> PolyMesh:
    prof = [(radius * math.sin(math.pi * k / rings), -radius * math.cos(math.pi * k / rings)) for k in range(rings + 1)]
    prof[0], prof[-1] = (0.0, -radius), (0.0, radius)
    return lathe(prof, segments, "s")


def capsule(radius: float, height: float, segments: int, rings: int) -> PolyMesh:
    """A cylinder of ``height`` between two hemispheres, standing on z = 0 (overall height ``height + 2 * radius``)."""
    prof: list[tuple[float, float]] = [(0.0, 0.0)]
    for k in range(1, rings + 1):
        a = math.pi / 2 * k / rings
        prof.append((radius * math.sin(a), radius - radius * math.cos(a)))
    top = [(radius * math.cos(math.pi / 2 * k / rings), radius + height + radius * math.sin(math.pi / 2 * k / rings)) for k in range(0, rings + 1)]
    prof.extend(top if height > 0 else top[1:])
    prof[-1] = (0.0, prof[-1][1])
    if height <= 0:
        prof = [p for i, p in enumerate(prof) if not (i > 0 and abs(p[1] - prof[i - 1][1]) < 1e-12 and abs(p[0] - prof[i - 1][0]) < 1e-12)]
    return lathe(prof, segments, "c")


def torus(major: float, minor: float, major_segments: int, minor_segments: int) -> PolyMesh:
    m = PolyMesh()
    for i in range(major_segments):
        u = 2 * math.pi * i / major_segments
        for j in range(minor_segments):
            w = 2 * math.pi * j / minor_segments
            rho = major + minor * math.cos(w)
            m.vertex("t%d:%d" % (i, j), (rho * math.cos(u), rho * math.sin(u), minor * math.sin(w)))
    for i in range(major_segments):
        for j in range(minor_segments):
            i2, j2 = (i + 1) % major_segments, (j + 1) % minor_segments
            m.face("q:%d:%d" % (i, j), ["t%d:%d" % (i, j), "t%d:%d" % (i2, j), "t%d:%d" % (i2, j2), "t%d:%d" % (i, j2)])
    return m


def tube(radius: float, inner_radius: float, height: float, segments: int) -> PolyMesh:
    """A hollow cylinder (a pipe or sleeve) with flat annular ends, standing on z = 0."""
    m = PolyMesh()
    n = segments
    for k in (0, 1):
        for i in range(n):
            a = 2 * math.pi * i / n
            m.vertex("o%d:%d" % (k, i), (radius * math.cos(a), radius * math.sin(a), height * k))
            m.vertex("n%d:%d" % (k, i), (inner_radius * math.cos(a), inner_radius * math.sin(a), height * k))
    for i in range(n):
        j = (i + 1) % n
        m.face("outer:%d" % i, ["o0:%d" % i, "o0:%d" % j, "o1:%d" % j, "o1:%d" % i])
        m.face("inner:%d" % i, ["n0:%d" % i, "n1:%d" % i, "n1:%d" % j, "n0:%d" % j])
        m.face("top:%d" % i, ["o1:%d" % i, "o1:%d" % j, "n1:%d" % j, "n1:%d" % i])
        m.face("bot:%d" % i, ["o0:%d" % j, "o0:%d" % i, "n0:%d" % i, "n0:%d" % j])
    return m


_PHI = (1 + math.sqrt(5)) / 2


def polyhedron(kind: str, radius: float) -> PolyMesh:
    """A regular polyhedron with the given circumradius: tetrahedron, octahedron, icosahedron or dodecahedron."""
    if kind == "tetrahedron":
        pts = [(1, 1, 1), (1, -1, -1), (-1, 1, -1), (-1, -1, 1)]
        faces = [[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]]
    elif kind == "octahedron":
        pts = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]
        faces = [[a, b, c] for a in (0, 1) for b in (2, 3) for c in (4, 5)]
    elif kind in ("icosahedron", "dodecahedron"):
        ico = [(0, s1, s2 * _PHI) for s1 in (1, -1) for s2 in (1, -1)] + [(s1, s2 * _PHI, 0) for s1 in (1, -1) for s2 in (1, -1)] + \
              [(s1 * _PHI, 0, s2) for s1 in (1, -1) for s2 in (1, -1)]
        if kind == "icosahedron":
            pts = ico
            faces = []
            for a in range(12):
                for b in range(a + 1, 12):
                    for c in range(b + 1, 12):
                        d = [length(sub(pts[x], pts[y])) for x, y in ((a, b), (b, c), (a, c))]
                        if all(abs(x - 2.0) < 1e-9 for x in d):
                            faces.append([a, b, c])
        else:
            pts = [(x, y, z) for x in (1, -1) for y in (1, -1) for z in (1, -1)] + \
                  [(0, s1 / _PHI, s2 * _PHI) for s1 in (1, -1) for s2 in (1, -1)] + \
                  [(s1 / _PHI, s2 * _PHI, 0) for s1 in (1, -1) for s2 in (1, -1)] + \
                  [(s1 * _PHI, 0, s2 / _PHI) for s1 in (1, -1) for s2 in (1, -1)]
            faces = []
            dual = [(0, s1 * _PHI, s2) for s1 in (1, -1) for s2 in (1, -1)] + [(s1 * _PHI, s2, 0) for s1 in (1, -1) for s2 in (1, -1)] + \
                   [(s1, 0, s2 * _PHI) for s1 in (1, -1) for s2 in (1, -1)]                       # the twelve face directions of a dodecahedron
            for nrm in dual:
                best = max(dot(p, nrm) for p in pts)
                ring = [i for i, p in enumerate(pts) if abs(dot(p, nrm) - best) < 1e-9]
                ref = (1.0, 0.0, 0.0) if abs(nrm[0]) < 0.9 * length(nrm) else (0.0, 1.0, 0.0)
                u = unit(cross(nrm, ref))
                w = unit(cross(nrm, u))
                c = tuple(sum(pts[i][k] for i in ring) / len(ring) for k in range(3))
                ring.sort(key=lambda i: math.atan2(dot(sub(pts[i], c), w), dot(sub(pts[i], c), u)))
                faces.append(ring)
    else:
        raise ModellerError("unknown polyhedron %r (use tetrahedron, octahedron, icosahedron or dodecahedron)" % kind)
    scale = radius / max(length(p) for p in pts)
    m = PolyMesh()
    for i, p in enumerate(pts):
        m.vertex("p%d" % i, mul(p, scale))
    for n, loop in enumerate(faces):
        ids = ["p%d" % i for i in loop]
        c = tuple(sum(m.v[i][k] for i in ids) / len(ids) for k in range(3))
        if dot(newell([m.v[i] for i in ids]), c) < 0:
            ids.reverse()
        m.face("f%d" % n, ids)
    return m


# Dimension names, their kind (length/angle/number/integer/boolean) and bounds, per primitive: what the Properties panel and the binder need.
PRIMITIVES: dict[str, dict] = {
    "box": {"label": "Box", "args": {"width": ("length", 1000.0), "depth": ("length", 1000.0), "height": ("length", 1000.0),
                                       "nx": ("integer", 1), "ny": ("integer", 1), "nz": ("integer", 1)}},
    "sphere": {"label": "Sphere", "args": {"radius": ("length", 500.0), "segments": ("integer", 24), "rings": ("integer", 12)}},
    "cylinder": {"label": "Cylinder", "args": {"radius": ("length", 500.0), "height": ("length", 1000.0), "segments": ("integer", 32), "height_segments": ("integer", 1)}},
    "cone": {"label": "Cone", "args": {"radius": ("length", 500.0), "radius_top": ("length", 0.0), "height": ("length", 1000.0), "segments": ("integer", 32), "height_segments": ("integer", 1)}},
    "torus": {"label": "Torus", "args": {"major_radius": ("length", 600.0), "minor_radius": ("length", 150.0), "major_segments": ("integer", 32), "minor_segments": ("integer", 16)}},
    "plane": {"label": "Plane", "args": {"width": ("length", 1000.0), "depth": ("length", 1000.0), "nx": ("integer", 1), "ny": ("integer", 1)}},
    "tube": {"label": "Tube", "args": {"radius": ("length", 500.0), "inner_radius": ("length", 400.0), "height": ("length", 1000.0), "segments": ("integer", 32)}},
    "capsule": {"label": "Capsule", "args": {"radius": ("length", 300.0), "height": ("length", 800.0), "segments": ("integer", 24), "rings": ("integer", 8)}},
    "polyhedron": {"label": "Polyhedron", "args": {"kind": ("choice", "icosahedron"), "radius": ("length", 500.0)}},
}
POLYHEDRA = ("tetrahedron", "octahedron", "icosahedron", "dodecahedron")
MAX_SEGMENTS = 512


def build_primitive(kind: str, a: dict) -> PolyMesh:
    """Build a primitive from resolved (literal, model-unit) arguments, checking every one."""
    if kind not in PRIMITIVES:
        raise ModellerError("unknown primitive %r" % kind, details={"known": sorted(PRIMITIVES)})
    if kind == "box":
        return box(_pos(a, "width"), _pos(a, "depth"), _pos(a, "height"), _count(a, "nx", 1, 256), _count(a, "ny", 1, 256), _count(a, "nz", 1, 256))
    if kind == "plane":
        return plane(_pos(a, "width"), _pos(a, "depth"), _count(a, "nx", 1, 512), _count(a, "ny", 1, 512))
    if kind == "sphere":
        return sphere(_pos(a, "radius"), _count(a, "segments", 3, MAX_SEGMENTS), _count(a, "rings", 2, MAX_SEGMENTS))
    if kind == "cylinder":
        return cone(_pos(a, "radius"), _pos(a, "radius"), _pos(a, "height"), _count(a, "segments", 3, MAX_SEGMENTS), _count(a, "height_segments", 1, 256))
    if kind == "cone":
        rt = float(a["radius_top"])
        _need(math.isfinite(rt) and rt >= 0, "'radius_top' cannot be negative")
        return cone(_pos(a, "radius"), rt, _pos(a, "height"), _count(a, "segments", 3, MAX_SEGMENTS), _count(a, "height_segments", 1, 256))
    if kind == "torus":
        R, r = _pos(a, "major_radius"), _pos(a, "minor_radius")
        _need(r < R, "the tube radius of a torus must be smaller than its ring radius (otherwise the surface crosses itself)")
        return torus(R, r, _count(a, "major_segments", 3, MAX_SEGMENTS), _count(a, "minor_segments", 3, MAX_SEGMENTS))
    if kind == "tube":
        R, r = _pos(a, "radius"), _pos(a, "inner_radius")
        _need(r < R, "the inner radius of a tube must be smaller than its outer radius")
        return tube(R, r, _pos(a, "height"), _count(a, "segments", 3, MAX_SEGMENTS))
    if kind == "capsule":
        return capsule(_pos(a, "radius"), _pos(a, "height"), _count(a, "segments", 3, MAX_SEGMENTS), _count(a, "rings", 1, 256))
    return polyhedron(str(a.get("kind")), _pos(a, "radius"))


def analytic_reference(kind: str, a: dict) -> dict:
    """The exact volume/area of the ideal shape a primitive stands for, so a validator can say how far a tessellation is from it."""
    pi = math.pi
    if kind == "box":
        w, d, h = a["width"], a["depth"], a["height"]
        return {"volume": w * d * h, "area": 2 * (w * d + w * h + d * h)}
    if kind == "sphere":
        r = a["radius"]
        return {"volume": 4 / 3 * pi * r ** 3, "area": 4 * pi * r * r}
    if kind == "cylinder":
        r, h = a["radius"], a["height"]
        return {"volume": pi * r * r * h, "area": 2 * pi * r * (r + h)}
    if kind == "cone":
        r1, r2, h = a["radius"], a["radius_top"], a["height"]
        s = math.hypot(r1 - r2, h)
        return {"volume": pi * h / 3 * (r1 * r1 + r1 * r2 + r2 * r2), "area": pi * (r1 * r1 + r2 * r2) + pi * (r1 + r2) * s}
    if kind == "torus":
        R, r = a["major_radius"], a["minor_radius"]
        return {"volume": 2 * pi * pi * R * r * r, "area": 4 * pi * pi * R * r}
    if kind == "tube":
        R, r, h = a["radius"], a["inner_radius"], a["height"]
        return {"volume": pi * (R * R - r * r) * h, "area": 2 * pi * (R + r) * h + 2 * pi * (R * R - r * r)}
    if kind == "capsule":
        r, h = a["radius"], a["height"]
        return {"volume": pi * r * r * h + 4 / 3 * pi * r ** 3, "area": 2 * pi * r * h + 4 * pi * r * r}
    if kind == "plane":
        return {"volume": 0.0, "area": a["width"] * a["depth"]}
    if kind == "polyhedron":
        return {}
    return {}
