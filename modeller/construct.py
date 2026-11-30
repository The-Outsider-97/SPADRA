"""Construction: shapes made from profiles and paths (profile, loft, sweep) and the extrude and revolve operations.

All of them yield :class:`geom.PolyMesh` with ids derived from the inputs (a loop vertex ``p3`` extruded gives ``p3`` and ``p3~up``), so a reference to a
wall of an extrusion keeps meaning that wall when the distance, a profile dimension or the path changes.

A **profile** is planar: an outer ring and optional hole rings in the 2D coordinates of a plane (``origin`` plus orthonormal ``u``, ``v``). Profiler profiles
arrive in exactly this form (``transfer``), with their units already converted to the model unit.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from . import geom as G
from .errors import ModellerError
from .geom import PolyMesh, Vec

PLANES = {"xy": ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)), "xz": ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
          "yz": ((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))}
MAX_RING = 4096


def frame_of(plane: Any) -> tuple[Vec, Vec, Vec]:
    """(origin, u, v) of a named plane ('xy', 'xz', 'yz') or an explicit {'origin','u','v'}; u and v are made orthonormal."""
    if isinstance(plane, str):
        if plane not in PLANES:
            raise ModellerError("unknown plane %r (use xy, xz or yz)" % plane)
        return PLANES[plane]
    try:
        o = tuple(float(x) for x in plane["origin"])
        u = G.unit(tuple(float(x) for x in plane["u"]))
        v = tuple(float(x) for x in plane["v"])
    except (KeyError, TypeError, ValueError):
        raise ModellerError("a plane is a name (xy, xz, yz) or {origin, u, v}")
    v = G.sub(v, G.mul(u, G.dot(v, u)))
    return o, u, G.unit(v)


def _ring_area(r: Sequence[Sequence[float]]) -> float:
    return sum(r[i][0] * r[(i + 1) % len(r)][1] - r[(i + 1) % len(r)][0] * r[i][1] for i in range(len(r))) / 2.0


def _check_ring(r: Any, what: str) -> list[tuple[float, float]]:
    if not isinstance(r, (list, tuple)) or not 3 <= len(r) <= MAX_RING:
        raise ModellerError("%s needs 3 to %d corners" % (what, MAX_RING))
    out = []
    for p in r:
        try:
            x, y = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            raise ModellerError("%s: every corner is [x, y]" % what)
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ModellerError("%s: corners must be finite" % what)
        out.append((x, y))
    if abs(_ring_area(out)) < 1e-18:
        raise ModellerError("%s has no area" % what)
    for i in range(len(out)):
        if math.hypot(out[i][0] - out[(i + 1) % len(out)][0], out[i][1] - out[(i + 1) % len(out)][1]) < 1e-12:
            raise ModellerError("%s has a repeated corner" % what)
    return out


def profile_mesh(profile: dict) -> PolyMesh:
    """The planar face (with its holes) of a profile description, facing along u x v."""
    o, u, v = frame_of(profile.get("plane", "xy"))
    outer = _check_ring(profile.get("outer"), "the profile outline")
    holes = [_check_ring(h, "a hole") for h in profile.get("holes") or []]
    if _ring_area(outer) < 0:
        outer.reverse()
    holes = [h[::-1] if _ring_area(h) > 0 else h for h in holes]
    place = lambda p: G.add(o, G.add(G.mul(u, p[0]), G.mul(v, p[1])))
    ids = (profile.get("ids") or {})
    m = PolyMesh()
    loop = [m.vertex("p%d" % i, place(p)) for i, p in enumerate(outer)]
    hl = [[m.vertex("h%d_%d" % (k, i), place(p)) for i, p in enumerate(h)] for k, h in enumerate(holes)]
    m.face("profile", loop, hl)
    return m


def _fix_orientation(m: PolyMesh) -> PolyMesh:
    if m.signed_volume() < 0:
        m.flip()
    return m


def _frames(path: Sequence[Vec], closed: bool) -> list[tuple[Vec, Vec, Vec]]:
    """Parallel-transport frames (tangent, normal, binormal) along a polyline path."""
    n = len(path)
    tans: list[Vec] = []
    for i in range(n):
        if closed:
            a, b = path[(i - 1) % n], path[(i + 1) % n]
        else:
            a, b = path[max(i - 1, 0)], path[min(i + 1, n - 1)]
        tans.append(G.unit(G.sub(b, a)))
    ref = (0.0, 0.0, 1.0) if abs(tans[0][2]) < 0.9 else (1.0, 0.0, 0.0)
    nrm = G.unit(G.cross(G.cross(tans[0], ref), tans[0]))
    out = []
    for i in range(n):
        t = tans[i]
        if i:
            nrm = G.sub(nrm, G.mul(t, G.dot(nrm, t)))
            if G.length(nrm) < 1e-9:
                raise ModellerError("the sweep path turns back on itself at point %d" % i)
            nrm = G.unit(nrm)
        out.append((t, nrm, G.cross(t, nrm)))
    return out


def _tube(rings: list[list[str]], m: PolyMesh, closed_ring: bool = True, prefix: str = "w") -> None:
    for k in range(len(rings) - 1):
        a, b = rings[k], rings[k + 1]
        for i in range(len(a)):
            j = (i + 1) % len(a)
            m.face("%s%d:%d" % (prefix, k, i), [a[i], a[j], b[j], b[i]])


def sweep(profile: dict, path: Sequence[Sequence[float]], *, twist_deg: float = 0.0, scale_end: float = 1.0, closed_path: bool = False, caps: bool = True) -> PolyMesh:
    """Sweep a planar profile (placed so its plane origin sits on the first path point) along a 3D polyline path with parallel-transport frames.
    ``twist_deg`` is spread evenly along the path; ``scale_end`` scales the profile linearly towards the end."""
    pts = [tuple(float(c) for c in p) for p in path]
    if not 2 <= len(pts) <= MAX_RING or any(len(p) != 3 or not all(math.isfinite(c) for c in p) for p in pts):
        raise ModellerError("a sweep path is a polyline of 2 to %d finite 3D points" % MAX_RING)
    for a, b in zip(pts, pts[1:]):
        if G.length(G.sub(a, b)) < 1e-9:
            raise ModellerError("the sweep path repeats a point")
    if holes := profile.get("holes"):
        raise ModellerError("sweeping a profile with holes is not supported yet; sweep the outline and subtract the hole")
    outer = _check_ring(profile.get("outer"), "the profile outline")
    if _ring_area(outer) < 0:
        outer.reverse()
    fr = _frames(pts, closed_path)
    n = len(pts)
    lens = [0.0]
    for a, b in zip(pts, pts[1:]):
        lens.append(lens[-1] + G.length(G.sub(b, a)))
    total = lens[-1] or 1.0
    m = PolyMesh()
    rings: list[list[str]] = []
    count = n + 1 if closed_path else n
    for k in range(n):
        t, nrm, bn = fr[k]
        f = lens[k] / total
        ang = math.radians(twist_deg) * f
        s = 1.0 + (scale_end - 1.0) * f
        c, sn = math.cos(ang), math.sin(ang)
        ring = []
        for i, (x, y) in enumerate(outer):
            x, y = s * (x * c - y * sn), s * (x * sn + y * c)
            ring.append(m.vertex("s%d:%d" % (k, i), G.add(pts[k], G.add(G.mul(nrm, x), G.mul(bn, y)))))
        rings.append(ring)
    _tube(rings, m)
    if closed_path:
        for i in range(len(outer)):
            j = (i + 1) % len(outer)
            m.face("w%d:%d" % (n - 1, i), [rings[-1][i], rings[-1][j], rings[0][j], rings[0][i]])
    elif caps:
        m.face("cap:start", rings[0][::-1])
        m.face("cap:end", rings[-1])
    return _fix_orientation(m) if (caps or closed_path) else m


def loft(sections: Sequence[Sequence[Sequence[float]]], *, caps: bool = True, closed: bool = True) -> PolyMesh:
    """Skin through two or more 3D rings that have the same number of corners (corner ``i`` of each ring is joined to corner ``i`` of the next)."""
    if not isinstance(sections, (list, tuple)) or len(sections) < 2:
        raise ModellerError("a loft needs at least two sections")
    n = len(sections[0])
    if not 3 <= n <= MAX_RING:
        raise ModellerError("a loft section needs 3 to %d corners" % MAX_RING)
    m = PolyMesh()
    rings = []
    for k, sec in enumerate(sections):
        if len(sec) != n:
            raise ModellerError("loft section %d has %d corners but section 0 has %d: a loft joins matching corners" % (k, len(sec), n),
                                details={"section": k, "corners": len(sec), "expected": n})
        ring = []
        for i, p in enumerate(sec):
            try:
                q = (float(p[0]), float(p[1]), float(p[2]))
            except (TypeError, ValueError, IndexError):
                raise ModellerError("loft section %d: every corner is [x, y, z]" % k)
            if not all(math.isfinite(c) for c in q):
                raise ModellerError("loft section %d has a non-finite corner" % k)
            ring.append(m.vertex("s%d:%d" % (k, i), q))
        rings.append(ring)
    for k in range(len(rings) - 1):
        a, b = rings[k], rings[k + 1]
        last = n if closed else n - 1
        for i in range(last):
            j = (i + 1) % n
            m.face("w%d:%d" % (k, i), [a[i], a[j], b[j], b[i]])
    if caps and closed:
        m.face("cap:start", rings[0][::-1])
        m.face("cap:end", rings[-1])
        return _fix_orientation(m)
    return m


def extrude(mesh: PolyMesh, faces: Sequence[str] | None, distance: float, direction: Sequence[float] | None = None, *, cap: bool = True,
            scale_top: float = 1.0) -> tuple[PolyMesh, dict]:
    """Extrude faces (all faces when ``faces`` is None) by ``distance`` along their own normal or along ``direction``.

    A face that stands alone (a profile) keeps its original as the base, so the result is a closed solid. A face that is part of a solid is replaced by its
    moved copy and a ring of walls. The moved face keeps its id; walls are ``<face>~w<n>``; the base is ``<face>~base``; moved corners are ``<vertex>~up``."""
    if not math.isfinite(distance) or abs(distance) < 1e-12:
        raise ModellerError("an extrusion distance cannot be zero")
    m = mesh.clone()
    targets = list(faces) if faces is not None else list(m.f)
    for fid in targets:
        if fid not in m.f:
            raise ModellerError("face %s does not exist" % fid, details={"face": fid})
    if not targets:
        raise ModellerError("there is no face to extrude")
    edge_use = m.edges()
    remap: dict[str, list[str]] = {}
    moved: dict[str, str] = {}
    for fid in targets:
        n = m.face_normal(fid)
        d = G.unit(direction) if direction is not None else n
        if G.length(d) < 1e-12:
            raise ModellerError("face %s has no direction to extrude along" % fid)
        step = G.mul(d, distance)
        sign = 1.0 if G.dot(d, n) * (1 if distance > 0 else -1) >= 0 else -1.0
        if direction is None:
            sign = 1.0 if distance > 0 else -1.0
        loops = [list(m.f[fid])] + [list(h) for h in m.h.get(fid, [])]
        center = m.face_center(fid)
        top: list[list[str]] = []
        for loop in loops:
            ring = []
            for vid in loop:
                nid = vid + "~up"
                while nid in m.v and nid not in moved.values():
                    nid += "'"
                p = m.v[vid]
                if scale_top != 1.0:
                    p = G.add(center, G.mul(G.sub(p, center), scale_top))
                m.vertex(nid, G.add(p, step))
                moved[vid] = nid
                ring.append(nid)
            top.append(ring)
        isolated = all(len(edge_use[G.edge_id(loop[i], loop[(i + 1) % len(loop)])]) == 1 for loop in loops for i in range(len(loop)))
        k = 0
        for li, (loop, ring) in enumerate(zip(loops, top)):
            for i in range(len(loop)):
                j = (i + 1) % len(loop)
                quad = [loop[i], loop[j], ring[j], ring[i]]
                m.face("%s~w%d" % (fid, k), quad if sign > 0 else quad[::-1])
                k += 1
        outer_top, hole_tops = top[0], top[1:]
        orig_loop, orig_holes = loops[0], loops[1:]
        if sign > 0:
            if isolated and cap:
                m.face(fid + "~base", orig_loop[::-1], [h[::-1] for h in orig_holes] or None)
            m.face(fid, outer_top, hole_tops or None)
        else:
            if isolated and cap:
                m.face(fid + "~base", outer_top[::-1], [h[::-1] for h in hole_tops] or None)
            m.face(fid, orig_loop, orig_holes or None)
        if not (isolated and cap) and sign > 0:
            pass
        remap[fid] = [fid]
    return m.prune(), {"faces": remap}


def revolve(mesh: PolyMesh, faces: Sequence[str] | None, axis_point: Sequence[float], axis_dir: Sequence[float], angle_deg: float, segments: int, *,
            cap: bool = True) -> tuple[PolyMesh, dict]:
    """Revolve profile faces about an axis line. 360 degrees closes the ring; less leaves the two end faces as caps (``<face>~start``, ``<face>~end``).
    Corners that lie on the axis stay single vertices (the surface closes at them)."""
    if not 1 <= segments <= 1024:
        raise ModellerError("revolve segments must be between 1 and 1024")
    ang = math.radians(float(angle_deg))
    if not math.isfinite(ang) or abs(ang) < 1e-9 or abs(ang) > 2 * math.pi + 1e-9:
        raise ModellerError("a revolve angle is between -360 and 360 degrees and not zero")
    full = abs(abs(ang) - 2 * math.pi) < 1e-9
    ax = G.unit(axis_dir)
    p0 = tuple(float(x) for x in axis_point)
    targets = list(faces) if faces is not None else list(mesh.f)
    out = PolyMesh()
    steps = segments if full else segments + 1
    tol = 1e-9 * (1 + max((G.length(p) for p in mesh.v.values()), default=1.0))

    def rot(p: Vec, a: float) -> Vec:
        r = G.sub(p, p0)
        c, s = math.cos(a), math.sin(a)
        rr = G.add(G.add(G.mul(r, c), G.mul(G.cross(ax, r), s)), G.mul(ax, G.dot(ax, r) * (1 - c)))
        return G.add(p0, rr)

    def on_axis(p: Vec) -> bool:
        return G.length(G.cross(G.sub(p, p0), ax)) < tol

    for fid in targets:
        if fid not in mesh.f:
            raise ModellerError("face %s does not exist" % fid, details={"face": fid})
        loops = [mesh.f[fid]] + mesh.h.get(fid, [])
        names: dict[tuple[str, int], str] = {}
        for vid in {v for l in loops for v in l}:
            p = mesh.v[vid]
            if on_axis(p):
                out.vertex(vid, p)
                for s in range(steps):
                    names[(vid, s)] = vid
            else:
                for s in range(steps):
                    a = ang * (s / segments)
                    nid = "%s@%d" % (vid, s % segments) if full else "%s@%d" % (vid, s)
                    names[(vid, s)] = nid
                    if nid not in out.v:
                        out.vertex(nid, rot(p, a))
        k = 0
        for loop in loops:
            for i in range(len(loop)):
                a, b = loop[i], loop[(i + 1) % len(loop)]
                if on_axis(mesh.v[a]) and on_axis(mesh.v[b]):
                    continue
                for s in range(segments):
                    s2 = (s + 1) % segments if full else s + 1
                    quad = [names[(a, s)], names[(b, s)], names[(b, s2)], names[(a, s2)]]
                    loopq = [q for j, q in enumerate(quad) if q not in quad[:j]]
                    if len(loopq) >= 3:
                        out.face("%s~r%d:%d" % (fid, k, s), loopq)
                k += 1
        if not full and cap:
            out.face(fid + "~start", [names[(v, 0)] for v in loops[0]][::-1] if True else [], [[names[(v, 0)] for v in h][::-1] for h in loops[1:]] or None)
            out.face(fid + "~end", [names[(v, steps - 1)] for v in loops[0]], [[names[(v, steps - 1)] for v in h] for h in loops[1:]] or None)
    if out.signed_volume() < 0:
        out.flip()
    return out.prune(), {"faces": {fid: [] for fid in targets}}
