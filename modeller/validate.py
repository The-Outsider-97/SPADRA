"""Geometry diagnostics: what a mesh really is, measured, never assumed.

``check`` classifies a polygon mesh as a **closed solid** (every edge shared by exactly two consistently oriented faces, positive enclosed volume), an
**open surface**, **non-manifold** or **invalid**, and reports the numbers behind the verdict: finite coordinates, degenerate faces, zero-length edges,
open and non-manifold edges, orientation, connected pieces, volume, area, and self-intersections (triangle against triangle, with a broad phase; skipped and
*said so* above a size limit). An open mesh is never reported as a solid and a tessellation is never reported as exact: ``representation`` says which.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Iterable, Iterator

from . import geom as G
from .geom import PolyMesh

SELF_INTERSECTION_LIMIT = 40000         # triangles; above this the check is reported as skipped, not silently passed (about 0.5 s per 10,000 triangles)


def _span(t: tuple, d: list, along, eps: float) -> tuple[float, float]:
    """The part of the line between two planes that lies in triangle ``t`` (its corners at distances ``d`` from the other plane), as positions in the direction ``along``."""
    at = [G.dot(along, x) for x in t]
    on = [at[i] for i in range(3) if abs(d[i]) <= eps]
    for i in range(3):
        j = (i + 1) % 3
        if (d[i] > eps and d[j] < -eps) or (d[i] < -eps and d[j] > eps):
            on.append(at[i] + (at[j] - at[i]) * d[i] / (d[i] - d[j]))
    return min(on), max(on)


def _tri_tri(p: tuple, q: tuple, eps: float) -> bool:
    """True when two triangles (not sharing any vertex) intersect: they have a stretch in common, or a corner of one ends inside the other. Meeting in one point on the
    outline is touching: a triangle edge of the floor round a hole may run through a corner of the hole's rim, where the wall of the hole begins. The old test took that for an intersection and
    called a perfectly good counterbore (a 20 mm bore round a 10 mm one) self-intersecting. Two triangles in one plane are not compared. All distances are lengths, like eps, so
    the answer does not depend on the model's unit."""
    normal, dist = [], []
    for (a0, a1, a2), b in ((p, q), (q, p)):                      # written out: this runs for every pair of triangles whose boxes meet, and most pairs end here
        ox, oy, oz = a0
        ux, uy, uz, wx, wy, wz = a1[0] - ox, a1[1] - oy, a1[2] - oz, a2[0] - ox, a2[1] - oy, a2[2] - oz
        nx, ny, nz = uy * wz - uz * wy, uz * wx - ux * wz, ux * wy - uy * wx
        nl = math.sqrt(nx * nx + ny * ny + nz * nz)
        if nl < 1e-300:
            return False
        nx, ny, nz = nx / nl, ny / nl, nz / nl
        d = [nx * (x[0] - ox) + ny * (x[1] - oy) + nz * (x[2] - oz) for x in b]                     # the corners of ``b`` from the plane of ``a``
        lo, hi = min(d), max(d)
        if lo > eps or hi < -eps or (lo >= -eps and hi <= eps):
            return False
        normal.append((nx, ny, nz))
        dist.append(d)
    line = G.cross(normal[0], normal[1])
    ll = G.length(line)
    if ll < 1e-12:
        return False
    line = tuple(c / ll for c in line)
    (l0, h0), (l1, h1) = _span(q, dist[0], line, eps), _span(p, dist[1], line, eps)
    cuts = [min(d) < -eps and max(d) > eps for d in dist]         # does this triangle go through the other's plane, or only reach it?
    if min(h0, h1) - max(l0, l1) > eps:
        return True
    for a, b, n, d, through in ((p, q, normal[0], dist[0], cuts[0]), (q, p, normal[1], dist[1], cuts[1])):
        if through:
            continue
        for x, dx in zip(b, d):                                   # a corner that ends on the other triangle, clearly inside its outline
            if abs(dx) <= eps:
                inside = True
                for k in range(3):
                    edge = G.sub(a[(k + 1) % 3], a[k])
                    el = G.length(edge)
                    if el > 1e-300 and G.dot(G.cross(n, edge), G.sub(x, a[k])) / el < eps:
                        inside = False
                        break
                if inside:
                    return True
    return False


BATCH = 200_000                         # triangle pairs handled at a time, so memory stays bounded


def _tri_tri_many(P, Q, eps: float, np):
    """:func:`_tri_tri` for many pairs at once (arrays of shape (n, 3, 3)); the same steps in the same order."""
    out = np.zeros(len(P), dtype=bool)
    rows = np.arange(len(P))

    def plane(a):
        n = np.cross(a[:, 1] - a[:, 0], a[:, 2] - a[:, 0])
        ln = np.sqrt(np.einsum("ij,ij->i", n, n))
        return n / np.maximum(ln, 1e-300)[:, None], ln >= 1e-300

    def apart(n, a, b):
        d = np.einsum("ij,ikj->ik", n, b - a[:, None, 0])
        lo, hi = d.min(axis=1), d.max(axis=1)
        return d, ~((lo > eps) | (hi < -eps) | ((lo >= -eps) & (hi <= eps)))
    np_, okp = plane(P)
    d0, k = apart(np_, P, Q)
    k &= okp
    rows, P, Q, n0, d0 = rows[k], P[k], Q[k], np_[k], d0[k]
    n1, okq = plane(Q)
    d1, k = apart(n1, Q, P)
    line = np.cross(n0, n1)
    ll = np.sqrt(np.einsum("ij,ij->i", line, line))
    k &= okq & (ll >= 1e-12)
    rows, P, Q, n0, n1, d0, d1, line = rows[k], P[k], Q[k], n0[k], n1[k], d0[k], d1[k], line[k] / ll[k][:, None]
    if not len(rows):
        return out

    def span(t, d):
        at = np.einsum("ij,ikj->ik", line, t)
        lo, hi = np.full(len(t), np.inf), np.full(len(t), -np.inf)
        for a in range(3):
            b = (a + 1) % 3
            on = np.abs(d[:, a]) <= eps
            through = ((d[:, a] > eps) & (d[:, b] < -eps)) | ((d[:, a] < -eps) & (d[:, b] > eps))
            x = at[:, a] + (at[:, b] - at[:, a]) * d[:, a] / np.where(through, d[:, a] - d[:, b], 1.0)
            for use, v in ((on, at[:, a]), (through, x)):
                lo, hi = np.where(use, np.minimum(lo, v), lo), np.where(use, np.maximum(hi, v), hi)
        return lo, hi
    (l0, h0), (l1, h1) = span(Q, d0), span(P, d1)
    hit = np.minimum(h0, h1) - np.maximum(l0, l1) > eps
    for a, b, n, d in ((P, Q, n0, d0), (Q, P, n1, d1)):
        ends = ~((d.min(axis=1) < -eps) & (d.max(axis=1) > eps)) & ~hit
        for c in range(3):
            inside = ends & (np.abs(d[:, c]) <= eps)
            if not inside.any():
                continue
            for e in range(3):
                edge = a[:, (e + 1) % 3] - a[:, e]
                el = np.sqrt(np.einsum("ij,ij->i", edge, edge))
                inside &= (el <= 1e-300) | (np.einsum("ij,ij->i", np.cross(n, edge), b[:, c] - a[:, e]) >= eps * el)
            hit |= inside
    out[rows[hit]] = True
    return out


def _pairs(lo, hi, np):
    """Index pairs of the boxes that meet, in batches: sorted along x, each box is compared with those that start before it ends."""
    order = np.argsort(lo[:, 0], kind="stable")
    lo, hi = lo[order], hi[order]
    count = np.searchsorted(lo[:, 0], hi[:, 0], side="right") - np.arange(1, len(lo) + 1)
    total = np.cumsum(count)
    start = 0
    while start < len(lo):
        done = total[start - 1] if start else 0
        stop = max(start + 1, int(np.searchsorted(total, done + BATCH, side="right")))
        c = count[start:stop]
        i = np.repeat(np.arange(start, stop), c)
        j = i + 1 + np.arange(len(i)) - np.repeat(np.cumsum(c) - c, c)
        k = np.all((lo[i, 1:] <= hi[j, 1:]) & (lo[j, 1:] <= hi[i, 1:]), axis=1)
        yield order[i[k]], order[j[k]]
        start = stop


def self_intersections(mesh: PolyMesh, tolerance: float = 1e-9) -> list[tuple[str, str]] | None:
    """Pairs of faces whose triangles cross (neighbours that merely share a vertex or an edge are not counted). ``None`` when the mesh is too large to check."""
    tris: list[tuple[tuple[str, str, str], str]] = []
    for fid in mesh.f:
        try:
            for t in G.triangulate_face(mesh, fid):
                tris.append((t, fid))
        except Exception:
            continue
    if len(tris) > SELF_INTERSECTION_LIMIT:
        return None
    hits: set[tuple[str, str]] = set()
    if len(tris) < 2:
        return []
    try:
        if len(tris) < 32:                                                             # a handful of triangles is done before numpy has set up its arrays
            raise ImportError
        import numpy as np
    except ImportError:                                                                # numpy is optional in SPADRA: the same answer, slower
        np = None
    if np is None:
        found: Iterable[tuple[int, int]] = _crossing_slowly(mesh, tris, tolerance)
    else:
        number = {v: i for i, v in enumerate(mesh.v)}
        T = np.array([[number[x] for x in t] for t, _ in tris], dtype=np.int64)
        P = np.array(list(mesh.v.values()), dtype=float)[T]
        found = []
        for i, j in _pairs(P.min(axis=1) - tolerance, P.max(axis=1) + tolerance, np):
            free = ~(T[i][:, :, None] == T[j][:, None, :]).any(axis=(1, 2))
            i, j = i[free], j[free]
            k = _tri_tri_many(P[i], P[j], tolerance, np)
            found += zip(i[k].tolist(), j[k].tolist())
    for i, j in found:
        a, b = tris[i][1], tris[j][1]
        hits.add((a, b) if a <= b else (b, a))
    return sorted(hits)


def _crossing_slowly(mesh: PolyMesh, tris: list, tolerance: float) -> Iterator[tuple[int, int]]:
    boxes = []
    for (a, b, c), fid in tris:
        pts = (mesh.v[a], mesh.v[b], mesh.v[c])
        boxes.append([(min(p[k] for p in pts) - tolerance, max(p[k] for p in pts) + tolerance) for k in range(3)])
    active: list[int] = []
    for i in sorted(range(len(tris)), key=lambda i: boxes[i][0][0]):
        active = [j for j in active if boxes[j][0][1] >= boxes[i][0][0]]
        for j in active:
            if any(boxes[i][k][1] < boxes[j][k][0] or boxes[j][k][1] < boxes[i][k][0] for k in (1, 2)) or set(tris[i][0]) & set(tris[j][0]):
                continue
            if _tri_tri(tuple(mesh.v[x] for x in tris[i][0]), tuple(mesh.v[x] for x in tris[j][0]), tolerance):
                yield i, j
        active.append(i)


def _components(mesh: PolyMesh) -> int:
    parent = {f: f for f in mesh.f}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    owner: dict[str, str] = {}
    for fid, loop in mesh.f.items():
        for v in [*loop, *(x for hole in mesh.h.get(fid, ()) for x in hole)]:          # a face is joined to what stands in its holes: the wall of a through hole is no separate piece
            if v in owner:
                a, b = find(fid), find(owner[v])
                if a != b:
                    parent[a] = b
            else:
                owner[v] = fid
    return len({find(f) for f in mesh.f})


def _pinched_vertices(mesh: PolyMesh) -> list[str]:
    """Vertices whose surrounding faces do not form one fan (two cones touching at a point)."""
    by_v: dict[str, list[str]] = defaultdict(list)
    for fid, loop in mesh.f.items():
        for v in loop:
            by_v[v].append(fid)
    bad = []
    edge_faces = mesh.edges()
    for v, fs in by_v.items():
        if len(fs) < 2:
            continue
        parent = {f: f for f in fs}

        def find(x, parent=parent):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for fid in fs:
            loop = mesh.f[fid]
            i = loop.index(v)
            for nb in (loop[i - 1], loop[(i + 1) % len(loop)]):
                for other in edge_faces.get(G.edge_id(v, nb), []):
                    if other in parent and other != fid:
                        a, b = find(fid), find(other)
                        if a != b:
                            parent[a] = b
        if len({find(f) for f in fs}) > 1:
            bad.append(v)
    return bad


def check(mesh: PolyMesh, *, tolerance: float = 1e-6, exact: bool | None = None, analytic: dict | None = None, self_check: bool = True) -> dict[str, Any]:
    """Measure and classify. ``analytic`` is the exact value of the ideal shape a tessellation stands for (``{"volume": .., "area": ..}``); the report gives the
    deviation. ``exact`` is the evaluator's statement about the representation."""
    issues: list[dict] = []

    def issue(kind: str, severity: str, message: str, refs=()):
        issues.append({"id": kind, "severity": severity, "message": message, "refs": list(refs)[:20]})
    rep: dict[str, Any] = {"vertices": len(mesh.v), "faces": len(mesh.f), "issues": issues}
    if not mesh.f:
        issue("empty", "error", "the body has no faces")
        rep.update({"class": "empty", "ok": False, "representation": "none", "edges": 0})
        return rep
    nonfinite = [k for k, p in mesh.v.items() if not all(math.isfinite(c) for c in p)]
    if nonfinite:
        issue("non_finite", "error", "%d vertices have non-finite coordinates" % len(nonfinite), nonfinite)
        rep.update({"class": "invalid", "ok": False, "representation": "invalid", "edges": 0, "finite": False})
        return rep
    rep["finite"] = True
    big = max((abs(c) for p in mesh.v.values() for c in p), default=0.0)
    rep["extent"] = big
    if big > 1e9:
        issue("huge", "warning", "coordinates reach %.3g: precision of small features is lost" % big)
    edges = mesh.edges()
    rep["edges"] = len(edges)
    zero = [e for e in edges if G.length(G.sub(mesh.v[G.split_edge_id(e)[0]], mesh.v[G.split_edge_id(e)[1]])) <= tolerance]
    if zero:
        issue("zero_length_edge", "error", "%d edges are shorter than the tolerance %g" % (len(zero), tolerance), zero)
    degenerate = [f for f in mesh.f if mesh.face_area(f) <= tolerance * tolerance + 1e-18]
    if degenerate:
        issue("degenerate_face", "error", "%d faces have no area" % len(degenerate), degenerate)
    open_e = [e for e, fs in edges.items() if len(fs) == 1]
    nonman = [e for e, fs in edges.items() if len(fs) > 2]
    de = mesh.directed_edges()
    inconsistent = [e for e, fs in de.items() if len(fs) > 1 or ((e[1], e[0]) in de and len(de[(e[1], e[0])]) > 1)]
    repeated = [e for e, fs in de.items() if len(fs) > 1]
    rep.update({"open_edges": len(open_e), "non_manifold_edges": len(nonman), "inconsistent_edges": len(repeated), "components": _components(mesh)})
    if nonman:
        issue("non_manifold_edge", "error", "%d edges are shared by more than two faces" % len(nonman), nonman)
    if repeated:
        issue("orientation", "error", "%d edges are traversed twice in the same direction: neighbouring faces disagree about which side is out" % len(repeated), ["%s>%s" % e for e in repeated])
    pinch = _pinched_vertices(mesh) if not nonman else []
    if pinch:
        issue("pinched_vertex", "error", "%d vertices join surfaces that only touch at a point" % len(pinch), pinch)
    rep["pinched_vertices"] = len(pinch)
    closed = not open_e and not nonman and not repeated and not pinch
    if closed:
        vol = mesh.signed_volume()
        rep["volume"] = vol
        if vol <= 0:
            issue("inside_out", "error", "the faces point inward (enclosed volume %g): the solid is inside out" % vol)
        klass = "closed_solid" if vol > 0 and not degenerate else "invalid"
    elif nonman or repeated or pinch:
        klass = "non_manifold"
    else:
        klass = "open_surface"
        issue("open_surface", "info", "%d open edges: this is a surface, not a solid (no volume)" % len(open_e), open_e)
    rep["area"] = mesh.surface_area()
    rep["bounds"] = mesh.bounds()
    if self_check and klass in ("closed_solid", "open_surface", "non_manifold") and not degenerate:
        hits = self_intersections(mesh, tolerance)
        if hits is None:
            rep["self_intersections"] = None
            issue("self_intersection_skipped", "info", "self-intersection was not checked: more than %d triangles" % SELF_INTERSECTION_LIMIT)
        else:
            rep["self_intersections"] = len(hits)
            if hits:
                issue("self_intersection", "error", "%d pairs of faces cross each other" % len(hits), ["%s x %s" % h for h in hits])
                if klass == "closed_solid":
                    klass = "invalid"
    else:
        rep["self_intersections"] = None
    rep["class"] = klass
    rep["representation"] = "polyhedral" if exact else ("tessellated_approximation" if exact is False else "unspecified")
    if analytic and klass == "closed_solid" and analytic.get("volume"):
        rep["analytic"] = dict(analytic)
        rep["volume_deviation"] = (rep["volume"] - analytic["volume"]) / analytic["volume"]
        if analytic.get("area"):
            rep["area_deviation"] = (rep["area"] - analytic["area"]) / analytic["area"]
    rep["tolerance"] = tolerance
    rep["ok"] = not any(i["severity"] == "error" for i in issues)
    return rep
