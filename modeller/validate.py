"""Geometry diagnostics: what a mesh really is, measured, never assumed.

``check`` classifies a polygon mesh as a **closed solid** (every edge shared by exactly two consistently oriented faces, positive enclosed volume), an
**open surface**, **non-manifold** or **invalid**, and reports the numbers behind the verdict: finite coordinates, degenerate faces, zero-length edges,
open and non-manifold edges, orientation, connected pieces, volume, area, and self-intersections (triangle against triangle, with a broad phase; skipped and
*said so* above a size limit). An open mesh is never reported as a solid and a tessellation is never reported as exact: ``representation`` says which.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from . import geom as G
from .geom import PolyMesh

SELF_INTERSECTION_LIMIT = 40000         # triangles; above this the check is reported as skipped, not silently passed (about 0.5 s per 10,000 triangles)


def _tri_tri(p: tuple, q: tuple, eps: float) -> bool:
    """True when two triangles (not sharing any vertex) intersect: an edge of one passes through the other."""
    for a, b in ((p, q), (q, p)):
        n = G.cross(G.sub(a[1], a[0]), G.sub(a[2], a[0]))
        nl = G.length(n)
        if nl < 1e-300:
            continue
        for i in range(3):
            s, e = b[i], b[(i + 1) % 3]
            ds, de = G.dot(n, G.sub(s, a[0])) / nl, G.dot(n, G.sub(e, a[0])) / nl
            if (ds > eps and de > eps) or (ds < -eps and de < -eps):
                continue
            if abs(ds - de) < 1e-300:
                continue
            t = ds / (ds - de)
            if t < -1e-12 or t > 1 + 1e-12:
                continue
            x = G.lerp(s, e, t)
            # inside the triangle? (barycentric via the three edge normals)
            inside = True
            for k in range(3):
                edge = G.sub(a[(k + 1) % 3], a[k])
                el = G.length(edge)
                # signed distance of x from this edge line, in the plane of the triangle: a length, like eps (the old test compared an area with eps, so the
                # same geometry read as "touching" more easily the larger the model unit was, and metre models reported crossings that millimetre ones did not)
                if el > 1e-300 and G.dot(G.cross(edge, G.sub(x, a[k])), n) / (nl * el) < -eps:
                    inside = False
                    break
            if inside:
                return True
    return False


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
    boxes = []
    for (a, b, c), fid in tris:
        pts = (mesh.v[a], mesh.v[b], mesh.v[c])
        boxes.append((min(p[0] for p in pts) - tolerance, max(p[0] for p in pts) + tolerance, min(p[1] for p in pts) - tolerance, max(p[1] for p in pts) + tolerance,
                      min(p[2] for p in pts) - tolerance, max(p[2] for p in pts) + tolerance))
    order = sorted(range(len(tris)), key=lambda i: boxes[i][0])
    hits: set[tuple[str, str]] = set()
    active: list[int] = []
    for i in order:
        bi = boxes[i]
        active = [j for j in active if boxes[j][1] >= bi[0]]
        for j in active:
            bj = boxes[j]
            if bi[3] < bj[2] or bj[3] < bi[2] or bi[5] < bj[4] or bj[5] < bi[4]:
                continue
            ti, tj = tris[i][0], tris[j][0]
            if set(ti) & set(tj):
                continue
            if _tri_tri(tuple(mesh.v[x] for x in ti), tuple(mesh.v[x] for x in tj), tolerance):
                a, b = tris[i][1], tris[j][1]
                hits.add((a, b) if a <= b else (b, a))
        active.append(i)
    return sorted(hits)


def _components(mesh: PolyMesh) -> int:
    parent = {f: f for f in mesh.f}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    owner: dict[str, str] = {}
    for fid, loop in mesh.f.items():
        for v in loop:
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
