"""Object transforms: position, rotation (degrees, applied about x, then y, then z) and scale, as 4x4 row-major matrices (the layout SGEO stores).

Nothing here is Modeller-specific beyond the (pos, rot, scale) record an object carries. World matrices walk the parent chain."""
from __future__ import annotations

import math
from typing import Sequence

Matrix = list[list[float]]


def identity() -> Matrix:
    return [[1.0 if i == j else 0.0 for j in range(4)] for i in range(4)]


def matmul(a: Matrix, b: Matrix) -> Matrix:
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def from_trs(pos: Sequence[float], rot_deg: Sequence[float], scale: Sequence[float]) -> Matrix:
    rx, ry, rz = (math.radians(a) for a in rot_deg)
    cx, sx, cy, sy, cz, sz = math.cos(rx), math.sin(rx), math.cos(ry), math.sin(ry), math.cos(rz), math.sin(rz)
    R = matmul(matmul([[cz, -sz, 0, 0], [sz, cz, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], [[cy, 0, sy, 0], [0, 1, 0, 0], [-sy, 0, cy, 0], [0, 0, 0, 1]]),
               [[1, 0, 0, 0], [0, cx, -sx, 0], [0, sx, cx, 0], [0, 0, 0, 1]])
    S = [[scale[0], 0, 0, 0], [0, scale[1], 0, 0], [0, 0, scale[2], 0], [0, 0, 0, 1]]
    M = matmul(R, S)
    M[0][3], M[1][3], M[2][3] = pos
    return M


def euler_from_axes(u: Sequence[float], n: Sequence[float]) -> list[float]:
    """The rotation (degrees about x, then y, then z, as ``from_trs`` applies it) that carries the local x axis onto ``u`` and the local z axis onto ``n``.

    This is how a shape drawn on a construction plane is oriented: ``u`` runs along the plane's first axis and ``n`` is its normal. Both are normalised and must be
    perpendicular (a ``ValueError`` says so otherwise)."""
    def unit(v: Sequence[float], what: str) -> list[float]:
        if len(v) != 3 or not all(isinstance(c, (int, float)) and math.isfinite(c) for c in v):
            raise ValueError("%s must be three finite numbers" % what)
        l = math.sqrt(sum(c * c for c in v))
        if l < 1e-12:
            raise ValueError("%s cannot be zero" % what)
        return [c / l for c in v]
    uu, nn = unit(u, "the plane's first axis"), unit(n, "the plane's normal")
    if abs(sum(uu[i] * nn[i] for i in range(3))) > 1e-6:
        raise ValueError("the plane's axis and normal must be perpendicular")
    vv = [nn[1] * uu[2] - nn[2] * uu[1], nn[2] * uu[0] - nn[0] * uu[2], nn[0] * uu[1] - nn[1] * uu[0]]          # n x u
    r = [[uu[0], vv[0], nn[0]], [uu[1], vv[1], nn[1]], [uu[2], vv[2], nn[2]]]                                     # columns are the images of x, y, z
    sy = -r[2][0]
    ry = math.asin(max(-1.0, min(1.0, sy)))
    if abs(math.cos(ry)) > 1e-9:
        rx, rz = math.atan2(r[2][1], r[2][2]), math.atan2(r[1][0], r[0][0])
    else:                                                                                                          # looking straight along y: fold the twist into x
        rx, rz = math.atan2(-r[1][2], r[1][1]), 0.0
    return [round(math.degrees(a), 9) + 0.0 for a in (rx, ry, rz)]


def of_object(obj: dict) -> Matrix:
    t = obj["transform"]
    return from_trs(t["pos"], t["rot"], t["scale"])


def world(objects: dict, oid: str) -> Matrix:
    chain, cur = [], oid
    while cur is not None:
        chain.append(cur)
        cur = objects[cur]["parent"]
    M = identity()
    for o in reversed(chain):
        M = matmul(M, of_object(objects[o]))
    return M


def invert_affine(m: Matrix) -> Matrix:
    a = [[m[i][j] for j in range(3)] for i in range(3)]
    det = (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0]) + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))
    if abs(det) < 1e-18:
        raise ValueError("the transform cannot be inverted (a scale is zero)")
    inv = [[(a[(j + 1) % 3][(i + 1) % 3] * a[(j + 2) % 3][(i + 2) % 3] - a[(j + 1) % 3][(i + 2) % 3] * a[(j + 2) % 3][(i + 1) % 3]) / det for j in range(3)] for i in range(3)]
    t = [m[0][3], m[1][3], m[2][3]]
    out = identity()
    for i in range(3):
        for j in range(3):
            out[i][j] = inv[i][j]
        out[i][3] = -sum(inv[i][j] * t[j] for j in range(3))
    return out


def apply(m: Matrix, p: Sequence[float]) -> tuple[float, float, float]:
    return (m[0][0] * p[0] + m[0][1] * p[1] + m[0][2] * p[2] + m[0][3], m[1][0] * p[0] + m[1][1] * p[1] + m[1][2] * p[2] + m[1][3],
            m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2] + m[2][3])


def flat(m: Matrix) -> list[float]:
    return [m[i][j] for i in range(4) for j in range(4)]


def det3(m: Matrix) -> float:
    a = m
    return (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0]) + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))


def decompose(flat16: Sequence[float]) -> tuple[list[float], list[float], list[float], bool]:
    """Position, rotation (degrees, x then y then z), scale from a row-major 4x4, and whether the matrix was a pure translate-rotate-scale (no shear)."""
    m = [[flat16[i * 4 + j] for j in range(4)] for i in range(4)]
    sx = math.sqrt(sum(m[i][0] ** 2 for i in range(3)))
    sy = math.sqrt(sum(m[i][1] ** 2 for i in range(3)))
    sz = math.sqrt(sum(m[i][2] ** 2 for i in range(3)))
    if det3(m) < 0:
        sx = -sx
    r = [[m[i][0] / sx if sx else 0.0, m[i][1] / sy if sy else 0.0, m[i][2] / sz if sz else 0.0] for i in range(3)]
    ry = math.asin(max(-1.0, min(1.0, r[0][2])))
    if abs(r[0][2]) < 0.999999:
        rx, rz = math.atan2(-r[1][2], r[2][2]), math.atan2(-r[0][1], r[0][0])
    else:
        rx, rz = math.atan2(r[2][1], r[1][1]), 0.0
    rot = [math.degrees(rx), math.degrees(ry), math.degrees(rz)]
    back = from_trs([m[0][3], m[1][3], m[2][3]], rot, [sx, sy, sz])
    ok = all(abs(back[i][j] - m[i][j]) < 1e-6 * (1 + abs(m[i][j])) for i in range(3) for j in range(4))
    return [m[0][3], m[1][3], m[2][3]], rot, [sx, sy, sz], ok
