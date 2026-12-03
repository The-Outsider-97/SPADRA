"""Deformers, repetition and symmetry: operations that move or copy vertices.

Deformers keep every vertex and face id (the topology is untouched), so a reference to a face survives them. Repetition and mirroring keep the originals'
ids and give each copy a suffix (``#2`` for the third array copy, ``#m`` for a mirrored copy), so every instance stays individually addressable.

All of them work on the mesh as given and return a new one; none changes the input. ``axis`` is ``x``, ``y`` or ``z``; positions are in the model unit.
"""
from __future__ import annotations

import math
from typing import Callable, Sequence

from . import geom as G
from .errors import ModellerError
from .geom import PolyMesh, Vec

AXES = {"x": 0, "y": 1, "z": 2}
MAX_COPIES = 20000


def _axis(a: str) -> int:
    if a not in AXES:
        raise ModellerError("an axis is x, y or z (got %r)" % (a,))
    return AXES[a]


def _extent(mesh: PolyMesh, ax: int, start: float | None, end: float | None) -> tuple[float, float]:
    b = mesh.bounds()
    if b is None:
        raise ModellerError("there is nothing to deform")
    lo = b[0][ax] if start is None else start
    hi = b[1][ax] if end is None else end
    if hi - lo < 1e-12:
        raise ModellerError("the deformation range along %s has no length" % "xyz"[ax])
    return lo, hi


def _centre(mesh: PolyMesh, centre: Sequence[float] | None) -> Vec:
    if centre is not None:
        return (float(centre[0]), float(centre[1]), float(centre[2]))
    b = mesh.bounds()
    return tuple((b[0][i] + b[1][i]) / 2 for i in range(3))                                       # type: ignore[return-value]


def _perm(ax: int) -> tuple[int, int, int]:
    """(along, first across, second across) for an axis, keeping a right-handed order."""
    return ax, (ax + 1) % 3, (ax + 2) % 3


def twist(mesh: PolyMesh, angle_deg: float, axis: str = "z", start=None, end=None, centre=None, bias: float = 1.0) -> PolyMesh:
    """Rotate every cross-section about the axis by an angle that grows from 0 at ``start`` to ``angle_deg`` at ``end`` (``bias`` bends the growth)."""
    ax = _axis(axis)
    a, b, c = _perm(ax)
    lo, hi = _extent(mesh, ax, start, end)
    cen = _centre(mesh, centre)
    ang = math.radians(angle_deg)

    def f(p):
        t = min(1.0, max(0.0, (p[a] - lo) / (hi - lo)))
        th = ang * (t ** bias if bias != 1.0 else t)
        if p[a] > hi:
            th = ang
        if p[a] < lo:
            th = 0.0
        cs, sn = math.cos(th), math.sin(th)
        db, dc = p[b] - cen[b], p[c] - cen[c]
        q = [0.0, 0.0, 0.0]
        q[a], q[b], q[c] = p[a], cen[b] + db * cs - dc * sn, cen[c] + db * sn + dc * cs
        return q
    return mesh.transformed(f)


def taper(mesh: PolyMesh, top_scale: float, axis: str = "z", bottom_scale: float = 1.0, start=None, end=None, centre=None, curve: float = 1.0) -> PolyMesh:
    ax = _axis(axis)
    a, b, c = _perm(ax)
    lo, hi = _extent(mesh, ax, start, end)
    cen = _centre(mesh, centre)
    if top_scale <= 0 or bottom_scale <= 0:
        raise ModellerError("a taper scale must be greater than zero")

    def f(p):
        t = min(1.0, max(0.0, (p[a] - lo) / (hi - lo)))
        s = bottom_scale + (top_scale - bottom_scale) * (t ** curve)
        q = [0.0, 0.0, 0.0]
        q[a], q[b], q[c] = p[a], cen[b] + (p[b] - cen[b]) * s, cen[c] + (p[c] - cen[c]) * s
        return q
    return mesh.transformed(f)


def stretch(mesh: PolyMesh, factor: float, axis: str = "z", centre=None, preserve_volume: bool = False) -> PolyMesh:
    ax = _axis(axis)
    a, b, c = _perm(ax)
    if factor <= 0:
        raise ModellerError("a stretch factor must be greater than zero")
    cen = _centre(mesh, centre)
    side = 1.0 / math.sqrt(factor) if preserve_volume else 1.0

    def f(p):
        q = [0.0, 0.0, 0.0]
        q[a], q[b], q[c] = cen[a] + (p[a] - cen[a]) * factor, cen[b] + (p[b] - cen[b]) * side, cen[c] + (p[c] - cen[c]) * side
        return q
    return mesh.transformed(f)


def skew(mesh: PolyMesh, angle_deg: float, axis: str = "z", toward: str = "x", centre=None) -> PolyMesh:
    """Shear: move points along ``toward`` in proportion to their distance along ``axis`` from the centre (tan(angle) per unit)."""
    ax, tw = _axis(axis), _axis(toward)
    if ax == tw:
        raise ModellerError("a skew moves points across the axis, not along it")
    if abs(angle_deg) >= 89.0:
        raise ModellerError("a skew angle must be within +-89 degrees")
    cen = _centre(mesh, centre)
    k = math.tan(math.radians(angle_deg))

    def f(p):
        q = list(p)
        q[tw] = p[tw] + k * (p[ax] - cen[ax])
        return q
    return mesh.transformed(f)


def bend(mesh: PolyMesh, angle_deg: float, axis: str = "z", toward: str = "x", start=None, end=None, centre=None) -> PolyMesh:
    """Bend the part between ``start`` and ``end`` along ``axis`` into an arc of ``angle_deg`` curving towards ``toward``; the rest follows tangentially."""
    ax, tw = _axis(axis), _axis(toward)
    if ax == tw:
        raise ModellerError("a bend curves towards another axis than the one it bends along")
    if abs(angle_deg) < 1e-9:
        return mesh.clone()
    if abs(angle_deg) > 359.0:
        raise ModellerError("a bend angle is within +-359 degrees")
    lo, hi = _extent(mesh, ax, start, end)
    cen = _centre(mesh, centre)
    ang = math.radians(angle_deg)
    L = hi - lo
    R = L / ang

    def f(p):
        s = p[ax] - lo
        t = min(max(s, 0.0), L)
        th = ang * t / L
        r = R - (p[tw] - cen[tw])
        q = list(p)
        along = lo + r * math.sin(th)
        across = cen[tw] + R - r * math.cos(th)
        if s > L or s < 0:                                                                          # beyond the range: continue straight on the tangent
            ex = (s - t)
            along += ex * math.cos(th)
            across += ex * math.sin(th)
        q[ax], q[tw] = along, across
        return q
    return mesh.transformed(f)


def lattice(mesh: PolyMesh, divisions: Sequence[int], offsets: Sequence[dict]) -> PolyMesh:
    """Free-form deformation: a Bezier lattice over the bounding box; ``offsets`` is a list of ``{"index": [i, j, k], "delta": [dx, dy, dz]}``."""
    nx, ny, nz = (int(d) for d in divisions)
    if not all(1 <= d <= 8 for d in (nx, ny, nz)):
        raise ModellerError("a lattice has 1 to 8 divisions along each axis")
    b = mesh.bounds()
    if b is None:
        raise ModellerError("there is nothing to deform")
    lo, hi = b
    ext = [max(hi[i] - lo[i], 1e-12) for i in range(3)]
    delta: dict[tuple[int, int, int], Vec] = {}
    for o in offsets:
        try:
            ijk = tuple(int(x) for x in o["index"])
            d = tuple(float(x) for x in o["delta"])
        except (KeyError, TypeError, ValueError):
            raise ModellerError("a lattice offset is {index: [i, j, k], delta: [dx, dy, dz]}")
        if len(ijk) != 3 or len(d) != 3 or not (0 <= ijk[0] <= nx and 0 <= ijk[1] <= ny and 0 <= ijk[2] <= nz) or not all(math.isfinite(x) for x in d):
            raise ModellerError("lattice offset %s is outside the %dx%dx%d lattice" % (list(ijk), nx, ny, nz))
        delta[ijk] = d                                                                              # type: ignore[assignment]
    from math import comb

    def bern(n, i, t):
        return comb(n, i) * (t ** i) * ((1 - t) ** (n - i))

    def f(p):
        s = [(p[i] - lo[i]) / ext[i] for i in range(3)]
        out = list(p)
        for (i, j, k), d in delta.items():
            w = bern(nx, i, s[0]) * bern(ny, j, s[1]) * bern(nz, k, s[2])
            out[0] += w * d[0]
            out[1] += w * d[1]
            out[2] += w * d[2]
        return out
    return mesh.transformed(f)


# ---------------------------------------------------------------------------------------------------------------- copies
def _free_suffix(dst: PolyMesh, src: PolyMesh, suffix: str) -> str:
    """The suffix for a copy's ids, widened until none of them is already taken. Without this, an array of an array reuses ids ("v#1" is both the radial copy
    of "v" and the linear copy of "v"), and the second array silently overwrites the first array's copies."""
    while any(k + suffix in dst.v for k in src.v) or any(f + suffix in dst.f for f in src.f):
        suffix = "~" + suffix
    return suffix


def _copy_into(dst: PolyMesh, src: PolyMesh, suffix: str, fn: Callable[[Vec], Vec], flip: bool = False) -> None:
    suffix = _free_suffix(dst, src, suffix)
    for k, p in src.v.items():
        dst.vertex(k + suffix, fn(p))
    for fid, loop in src.f.items():
        l = [v + suffix for v in loop]
        hs = [[v + suffix for v in h] for h in src.h.get(fid, [])]
        if flip:
            l.reverse()
            hs = [h[::-1] for h in hs]
        dst.face(fid + suffix, l, hs or None)


def _check_count(n: int, src: PolyMesh) -> None:
    if n < 1:
        raise ModellerError("an array needs at least one copy")
    if n * max(len(src.f), 1) > MAX_COPIES * 5:
        raise ModellerError("this array would create %d faces; the limit is %d" % (n * len(src.f), MAX_COPIES * 5), details={"limit": MAX_COPIES * 5})


def array_linear(mesh: PolyMesh, count: int, offset: Sequence[float]) -> PolyMesh:
    _check_count(count, mesh)
    out = mesh.clone()
    off = tuple(float(x) for x in offset)
    for k in range(1, count):
        _copy_into(out, mesh, "#%d" % k, lambda p, k=k: G.add(p, G.mul(off, k)))
    return out


def array_grid(mesh: PolyMesh, counts: Sequence[int], spacing: Sequence[float]) -> PolyMesh:
    nx, ny, nz = (int(c) for c in counts)
    _check_count(nx * ny * nz, mesh)
    out = PolyMesh()
    for i in range(nx):
        for j in range(ny):
            for k in range(nz):
                suffix = "" if (i, j, k) == (0, 0, 0) else "#%d_%d_%d" % (i, j, k)
                d = (spacing[0] * i, spacing[1] * j, spacing[2] * k)
                _copy_into(out, mesh, suffix, lambda p, d=d: G.add(p, d))
    return out


def array_radial(mesh: PolyMesh, count: int, total_angle_deg: float = 360.0, axis: str = "z", centre: Sequence[float] = (0, 0, 0), rotate_copies: bool = True) -> PolyMesh:
    _check_count(count, mesh)
    ax = _axis(axis)
    a, b, c = _perm(ax)
    full = abs(abs(total_angle_deg) - 360.0) < 1e-9
    step = math.radians(total_angle_deg) / (count if full else max(count - 1, 1))
    out = mesh.clone()
    for k in range(1, count):
        th = step * k
        cs, sn = math.cos(th), math.sin(th)

        def f(p, cs=cs, sn=sn, th=th):
            db, dc = p[b] - centre[b], p[c] - centre[c]
            q = list(p)
            if rotate_copies:
                q[b], q[c] = centre[b] + db * cs - dc * sn, centre[c] + db * sn + dc * cs
            return q
        _copy_into(out, mesh, "#%d" % k, f)
    return out


def array_path(mesh: PolyMesh, count: int, path: Sequence[Sequence[float]], align: bool = False) -> PolyMesh:
    """Copies placed at equal arc-length spacing along a polyline; the first copy sits at the original position (the path start). ``align`` turns each copy
    about z to follow the path direction."""
    _check_count(count, mesh)
    pts = [tuple(float(x) for x in p) for p in path]
    if len(pts) < 2:
        raise ModellerError("a path array needs a path of at least two points")
    lens = [0.0]
    for p, q in zip(pts, pts[1:]):
        lens.append(lens[-1] + G.length(G.sub(q, p)))
    if lens[-1] < 1e-12:
        raise ModellerError("the path has no length")

    def at(s: float):
        for i in range(len(pts) - 1):
            if s <= lens[i + 1] + 1e-12:
                t = (s - lens[i]) / max(lens[i + 1] - lens[i], 1e-300)
                return G.lerp(pts[i], pts[i + 1], min(max(t, 0.0), 1.0)), G.unit(G.sub(pts[i + 1], pts[i]))
        return pts[-1], G.unit(G.sub(pts[-1], pts[-2]))
    out = PolyMesh()
    base = at(0.0)[0]
    for k in range(count):
        s = lens[-1] * (k / (count - 1) if count > 1 else 0.0)
        pos, tan = at(s)
        yaw = math.atan2(tan[1], tan[0]) if align else 0.0
        cs, sn = math.cos(yaw), math.sin(yaw)
        d = G.sub(pos, base)

        def f(p, d=d, cs=cs, sn=sn):
            return G.add((p[0] * cs - p[1] * sn, p[0] * sn + p[1] * cs, p[2]), d)
        _copy_into(out, mesh, "" if k == 0 else "#%d" % k, f)
    return out


def mirror(mesh: PolyMesh, axis: str = "x", offset: float = 0.0, keep_original: bool = True, weld: bool = True, tol: float = 1e-9) -> PolyMesh:
    """Reflect across the plane ``axis = offset``. With ``keep_original`` the result holds both halves (the mirrored copy ids end in ``#m``); with ``weld`` the
    vertices that sit on the plane are shared so a closed half becomes one closed solid."""
    ax = _axis(axis)

    def refl(p):
        q = list(p)
        q[ax] = 2 * offset - p[ax]
        return q
    if not keep_original:
        r = mesh.transformed(refl)
        r.flip()
        return r
    out = mesh.clone()
    _copy_into(out, mesh, "#m", refl, flip=True)
    if weld:
        on_plane = {k for k, p in mesh.v.items() if abs(p[ax] - offset) <= tol}
        remap = {k + "#m": k for k in on_plane}
        for fid in list(out.f):
            out.f[fid] = _dedupe([remap.get(v, v) for v in out.f[fid]])
            if fid in out.h:
                out.h[fid] = [_dedupe([remap.get(v, v) for v in h]) for h in out.h[fid]]
        for fid in [f for f, l in out.f.items() if len(l) < 3]:
            del out.f[fid]
            out.h.pop(fid, None)
        seen: dict[frozenset, str] = {}
        for fid in list(out.f):                                           # two halves that meet on the plane leave a pair of coincident faces inside: drop both
            key = frozenset(out.f[fid])
            if key in seen and not out.h.get(fid) and not out.h.get(seen[key]):
                del out.f[fid]
                del out.f[seen.pop(key)]
            else:
                seen[key] = fid
        out.prune()
    return out


def _dedupe(loop: list[str]) -> list[str]:
    out: list[str] = []
    for v in loop:
        if not out or out[-1] != v:
            out.append(v)
    if len(out) > 1 and out[0] == out[-1]:
        out.pop()
    return out
