"""NURBS: curves and tensor-product surfaces, in pure Python, with exact rational circles and surfaces of revolution.

What is real here: Cox-de Boor basis functions and their first derivative, rational evaluation of points, tangents and surface normals, shape-preserving
knot insertion (Boehm), exact circular arcs (degree 2 rational), surfaces of revolution and extrusion built exactly from a curve, global interpolation of
points (curve and surface) and skinning of compatible curves. A surface becomes a mesh by sampling (``tessellate``); the mesh is an approximation, which the
body reports, and a closed surface (seam or poles that coincide) is welded into a watertight solid.

Limits, stated plainly: only *clamped* knot vectors (the curve starts and ends on its end control points); degree 1 to 7; at most 256 control points per
direction; no trimming curves; no periodic knot vectors (a closed shape is clamped with coincident end points, which is how arcs and revolutions are made);
no degree elevation or knot removal.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from . import geom as G
from .errors import ModellerError
from .geom import PolyMesh

MAX_DEGREE = 7
MAX_POINTS = 256
Pt = tuple[float, float, float]


def _need(cond: bool, message: str) -> None:
    if not cond:
        raise ModellerError(message)


def _num(v: Any, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ModellerError("%s must be a finite number" % what)
    return float(v)


def _pt(p: Any, what: str) -> Pt:
    if not isinstance(p, (list, tuple)) or len(p) != 3:
        raise ModellerError("%s must be [x, y, z]" % what)
    return (_num(p[0], what), _num(p[1], what), _num(p[2], what))


# ------------------------------------------------------------------------------------------------------------ basis functions
def check_knots(degree: int, count: int, knots: Sequence[float], what: str) -> list[float]:
    """A valid clamped knot vector: ``count + degree + 1`` non-decreasing values, the first and last repeated ``degree + 1`` times, interior ones at most ``degree`` times."""
    _need(isinstance(degree, int) and not isinstance(degree, bool) and 1 <= degree <= MAX_DEGREE, "%s: the degree is a whole number from 1 to %d" % (what, MAX_DEGREE))
    _need(isinstance(count, int) and degree + 1 <= count <= MAX_POINTS, "%s: %d control points is not allowed (a degree-%d direction needs %d to %d)" % (what, count, degree, degree + 1, MAX_POINTS))
    U = [_num(k, "%s knot" % what) for k in knots]
    _need(len(U) == count + degree + 1, "%s: %d control points of degree %d need %d knots, not %d" % (what, count, degree, count + degree + 1, len(U)))
    _need(all(a <= b for a, b in zip(U, U[1:])), "%s: the knots must not decrease" % what)
    _need(U[0] < U[-1], "%s: the knots must span a range" % what)
    _need(U[0] == U[degree] and U[-1] == U[-1 - degree], "%s: only clamped knot vectors are supported (repeat the first and the last knot %d times)" % (what, degree + 1))
    _need(U[degree] < U[degree + 1] and U[-1 - degree] > U[-2 - degree], "%s: a clamped end may repeat only %d times" % (what, degree + 1))
    run = 1
    for a, b in zip(U[degree + 1:-degree - 1], U[degree + 2:-degree]):
        run = run + 1 if a == b else 1
        _need(run <= degree, "%s: an interior knot repeats more than %d times" % (what, degree))
    return U


def uniform_knots(degree: int, count: int) -> list[float]:
    inner = count - degree - 1
    return [0.0] * (degree + 1) + [k / (inner + 1) for k in range(1, inner + 1)] + [1.0] * (degree + 1)


def find_span(count: int, degree: int, u: float, U: Sequence[float]) -> int:
    n = count - 1
    if u >= U[n + 1]:
        return n
    if u <= U[degree]:
        return degree
    lo, hi = degree, n + 1
    mid = (lo + hi) // 2
    while u < U[mid] or u >= U[mid + 1]:
        if u < U[mid]:
            hi = mid
        else:
            lo = mid
        mid = (lo + hi) // 2
    return mid


def basis(span: int, u: float, degree: int, U: Sequence[float]) -> list[float]:
    """The ``degree + 1`` non-zero basis functions N[span-degree .. span] at ``u`` (they sum to 1)."""
    N = [1.0] + [0.0] * degree
    left, right = [0.0] * (degree + 1), [0.0] * (degree + 1)
    for j in range(1, degree + 1):
        left[j], right[j] = u - U[span + 1 - j], U[span + j] - u
        saved = 0.0
        for r in range(j):
            d = right[r + 1] + left[j - r]
            t = N[r] / d if d else 0.0
            N[r] = saved + right[r + 1] * t
            saved = left[j - r] * t
        N[j] = saved
    return N


def basis_and_derivative(span: int, u: float, degree: int, U: Sequence[float]) -> tuple[list[float], list[float]]:
    N = basis(span, u, degree, U)
    if degree == 1:
        i0 = span - 1
        d0 = U[i0 + 2] - U[i0 + 1]
        return N, [-1.0 / d0 if d0 else 0.0, 1.0 / d0 if d0 else 0.0]
    low = basis(span, u, degree - 1, U)                                      # low[k] is N[span-degree+1+k, degree-1]
    D = []
    for k in range(degree + 1):
        i = span - degree + k
        a = (low[k - 1] / (U[i + degree] - U[i])) if 1 <= k and (U[i + degree] - U[i]) else 0.0
        b = (low[k] / (U[i + degree + 1] - U[i + 1])) if k <= degree - 1 and (U[i + degree + 1] - U[i + 1]) else 0.0
        D.append(degree * (a - b))
    return N, D


# ------------------------------------------------------------------------------------------------------------ linear algebra
def solve(A: list[list[float]], B: list[list[float]]) -> list[list[float]]:
    """Solve A X = B (several right-hand sides) by Gaussian elimination with partial pivoting; refuses a singular system."""
    n = len(A)
    M = [list(A[i]) + list(B[i]) for i in range(n)]
    scale = max((abs(x) for row in A for x in row), default=1.0) or 1.0
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-12 * scale:
            raise ModellerError("the points cannot be interpolated: two of them are too close together or in the wrong order")
        M[c], M[p] = M[p], M[c]
        piv = M[c][c]
        for r in range(c + 1, n):
            f = M[r][c] / piv
            if f:
                for k in range(c, len(M[r])):
                    M[r][k] -= f * M[c][k]
    X = [[0.0] * len(B[0]) for _ in range(n)]
    for r in range(n - 1, -1, -1):
        for k in range(len(B[0])):
            s = M[r][n + k] - sum(M[r][c] * X[c][k] for c in range(r + 1, n))
            X[r][k] = s / M[r][r]
    return X


# --------------------------------------------------------------------------------------------------------------------- curves
class Curve:
    """A clamped NURBS curve: ``points`` (3D), optional positive ``weights``, ``degree`` and ``knots``."""

    def __init__(self, degree: int, knots: Sequence[float], points: Sequence[Sequence[float]], weights: Sequence[float] | None = None) -> None:
        self.degree = degree
        self.points = [_pt(p, "a control point") for p in points]
        self.knots = check_knots(degree, len(self.points), knots, "curve")
        if weights is None:
            self.weights = [1.0] * len(self.points)
        else:
            _need(len(weights) == len(self.points), "a curve needs one weight per control point")
            self.weights = [_num(w, "a weight") for w in weights]
            _need(all(w > 0 for w in self.weights), "weights must be greater than zero")

    @property
    def domain(self) -> tuple[float, float]:
        return self.knots[self.degree], self.knots[-1 - self.degree]

    def homogeneous(self) -> list[tuple[float, float, float, float]]:
        return [(p[0] * w, p[1] * w, p[2] * w, w) for p, w in zip(self.points, self.weights)]

    def point(self, u: float) -> Pt:
        lo, hi = self.domain
        u = min(max(u, lo), hi)
        span = find_span(len(self.points), self.degree, u, self.knots)
        N = basis(span, u, self.degree, self.knots)
        x = y = z = w = 0.0
        for k, n in enumerate(N):
            i = span - self.degree + k
            pw = self.weights[i]
            x += n * pw * self.points[i][0]; y += n * pw * self.points[i][1]; z += n * pw * self.points[i][2]; w += n * pw
        return (x / w, y / w, z / w)

    def tangent(self, u: float) -> Pt:
        lo, hi = self.domain
        u = min(max(u, lo), hi)
        span = find_span(len(self.points), self.degree, u, self.knots)
        N, D = basis_and_derivative(span, u, self.degree, self.knots)
        A = [0.0, 0.0, 0.0]; Ad = [0.0, 0.0, 0.0]; w = wd = 0.0
        for k in range(self.degree + 1):
            i = span - self.degree + k
            pw = self.weights[i]
            for c in range(3):
                A[c] += N[k] * pw * self.points[i][c]; Ad[c] += D[k] * pw * self.points[i][c]
            w += N[k] * pw; wd += D[k] * pw
        P = [A[c] / w for c in range(3)]
        return tuple((Ad[c] - wd * P[c]) / w for c in range(3))              # type: ignore[return-value]

    def sample(self, per_span: int = 8) -> list[tuple[float, Pt]]:
        out = []
        spans = sorted(set(self.knots[self.degree:len(self.knots) - self.degree]))
        for a, b in zip(spans, spans[1:]):
            for k in range(per_span):
                u = a + (b - a) * k / per_span
                out.append((u, self.point(u)))
        out.append((spans[-1], self.point(spans[-1])))
        return out

    def length(self, per_span: int = 64) -> float:
        pts = [p for _, p in self.sample(per_span)]
        return sum(G.length(G.sub(b, a)) for a, b in zip(pts, pts[1:]))

    def inserted(self, u: float, times: int = 1) -> "Curve":
        U, P = list(self.knots), self.homogeneous()
        for _ in range(times):
            U, P = _insert(self.degree, U, P, u)
        return Curve(self.degree, U, [(h[0] / h[3], h[1] / h[3], h[2] / h[3]) for h in P], [h[3] for h in P])

    def to_dict(self) -> dict:
        return {"degree": self.degree, "knots": list(self.knots), "points": [list(p) for p in self.points], "weights": list(self.weights)}

    @classmethod
    def from_dict(cls, d: dict) -> "Curve":
        _need(isinstance(d, dict), "a curve is {degree, knots, points, weights?}")
        pts = d.get("points")
        _need(isinstance(pts, (list, tuple)) and len(pts) >= 2, "a curve needs control points")
        deg = d.get("degree", 3 if len(pts) > 3 else len(pts) - 1)
        knots = d.get("knots") or uniform_knots(deg, len(pts)) if isinstance(deg, int) and isinstance(len(pts), int) and deg + 1 <= len(pts) else d.get("knots")
        _need(knots is not None, "a curve needs a degree no larger than its control points allow")
        return cls(deg, knots, pts, d.get("weights"))


def _insert(degree: int, U: list[float], Pw: list[tuple], u: float) -> tuple[list[float], list[tuple]]:
    """Boehm: insert the knot ``u`` once into homogeneous control points; the curve does not change."""
    n = len(Pw)
    _need(U[degree] < u < U[-1 - degree], "a knot is inserted strictly inside the parameter range (%g to %g)" % (U[degree], U[-1 - degree]))
    k = find_span(n, degree, u, U)
    mult = sum(1 for x in U if x == u)
    _need(mult < degree, "the knot %g already repeats %d times (the most for degree %d)" % (u, mult, degree))
    dim = len(Pw[0])
    new = []
    for i in range(n + 1):
        if i <= k - degree:
            new.append(Pw[i])
        elif i >= k + 1 - mult:
            new.append(Pw[i - 1])
        else:
            a = (u - U[i]) / (U[i + degree] - U[i])
            new.append(tuple(a * Pw[i][c] + (1 - a) * Pw[i - 1][c] for c in range(dim)))
    return U[:k + 1] + [u] + U[k + 1:], new


def parametrize(points: Sequence[Sequence[float]]) -> list[float]:
    d = [G.length(G.sub(b, a)) for a, b in zip(points, points[1:])]
    total = sum(d)
    _need(total > 1e-12 and all(x > 1e-12 for x in d), "the points to interpolate must be distinct")
    t = [0.0]
    for x in d:
        t.append(t[-1] + x / total)
    t[-1] = 1.0
    return t


def averaged_knots(params: Sequence[float], degree: int) -> list[float]:
    n = len(params)
    U = [0.0] * (degree + 1)
    for j in range(1, n - degree):
        U.append(sum(params[j:j + degree]) / degree)
    return U + [1.0] * (degree + 1)


def _collocation(params: Sequence[float], degree: int, U: Sequence[float]) -> list[list[float]]:
    n = len(params)
    A = [[0.0] * n for _ in range(n)]
    for r, u in enumerate(params):
        span = find_span(n, degree, u, U)
        for k, v in enumerate(basis(span, u, degree, U)):
            A[r][span - degree + k] = v
    return A


def interpolate_curve(points: Sequence[Sequence[float]], degree: int = 3) -> Curve:
    """A non-rational curve of the given degree that passes through every point (chord-length parameters, averaged knots)."""
    pts = [_pt(p, "a point") for p in points]
    _need(len(pts) >= 2, "interpolation needs at least two points")
    degree = min(degree, len(pts) - 1)
    t = parametrize(pts)
    U = averaged_knots(t, degree)
    X = solve(_collocation(t, degree, U), [list(p) for p in pts])
    return Curve(degree, U, [tuple(r) for r in X])


def arc(center: Sequence[float], x_axis: Sequence[float], y_axis: Sequence[float], radius: float, start_deg: float = 0.0, end_deg: float = 360.0) -> Curve:
    """An exact circular arc as a rational degree-2 curve (``x_axis`` and ``y_axis`` are perpendicular directions in the plane of the circle)."""
    _need(radius > 0 and math.isfinite(radius), "a radius must be greater than zero")
    sweep = end_deg - start_deg
    _need(0 < sweep <= 360 + 1e-9, "an arc spans more than 0 and at most 360 degrees")
    X, Y, O = G.unit(x_axis), G.unit(y_axis), _pt(center, "the centre")
    _need(abs(G.dot(X, Y)) < 1e-9, "the two axes of a circle must be perpendicular")
    u2, w, knots = _circle(sweep)
    a0 = math.radians(start_deg)
    pts = []
    for (cx, cy) in u2:
        c, s = math.cos(a0), math.sin(a0)
        x, y = c * cx - s * cy, s * cx + c * cy
        pts.append(G.add(O, G.add(G.mul(X, radius * x), G.mul(Y, radius * y))))
    return Curve(2, knots, pts, w)


def _circle(sweep_deg: float) -> tuple[list[tuple[float, float]], list[float], list[float]]:
    """Control points (unit circle, starting at angle 0), weights and knots of an exact arc of ``sweep_deg`` degrees (Piegl and Tiller A7.1)."""
    n = 1 if sweep_deg <= 90 + 1e-9 else 2 if sweep_deg <= 180 + 1e-9 else 3 if sweep_deg <= 270 + 1e-9 else 4
    dt = math.radians(sweep_deg) / n
    w1 = math.cos(dt / 2)
    pts, wts = [(1.0, 0.0)], [1.0]
    for k in range(n):
        mid, end = dt * (k + 0.5), dt * (k + 1)
        r = 1.0 / w1
        pts.append((r * math.cos(mid), r * math.sin(mid))); wts.append(w1)
        pts.append((math.cos(end), math.sin(end))); wts.append(1.0)
    inner = {1: [], 2: [0.5, 0.5], 3: [1 / 3, 1 / 3, 2 / 3, 2 / 3], 4: [0.25, 0.25, 0.5, 0.5, 0.75, 0.75]}[n]
    return pts, wts, [0.0] * 3 + inner + [1.0] * 3


# ------------------------------------------------------------------------------------------------------------------ surfaces
class Surface:
    """A clamped tensor-product NURBS surface. ``points[i][j]`` has ``i`` along u and ``j`` along v."""

    def __init__(self, degree_u: int, degree_v: int, knots_u: Sequence[float], knots_v: Sequence[float], points: Sequence[Sequence[Sequence[float]]],
                 weights: Sequence[Sequence[float]] | None = None) -> None:
        _need(isinstance(points, (list, tuple)) and len(points) >= 2 and all(isinstance(r, (list, tuple)) for r in points), "a surface needs a grid of control points (rows of [x, y, z])")
        nv = len(points[0])
        _need(all(len(r) == nv for r in points), "every row of the control grid must have the same number of points")
        self.degree_u, self.degree_v = degree_u, degree_v
        self.points = [[_pt(p, "a control point") for p in row] for row in points]
        self.knots_u = check_knots(degree_u, len(self.points), knots_u, "surface u direction")
        self.knots_v = check_knots(degree_v, nv, knots_v, "surface v direction")
        if weights is None:
            self.weights = [[1.0] * nv for _ in self.points]
        else:
            _need(len(weights) == len(self.points) and all(len(r) == nv for r in weights), "weights must form the same grid as the control points")
            self.weights = [[_num(w, "a weight") for w in r] for r in weights]
            _need(all(w > 0 for r in self.weights for w in r), "weights must be greater than zero")

    nu = property(lambda self: len(self.points))
    nv = property(lambda self: len(self.points[0]))
    domain_u = property(lambda self: (self.knots_u[self.degree_u], self.knots_u[-1 - self.degree_u]))
    domain_v = property(lambda self: (self.knots_v[self.degree_v], self.knots_v[-1 - self.degree_v]))

    def evaluate(self, u: float, v: float) -> tuple[Pt, Pt, Pt]:
        """(point, du, dv): the point and the two partial derivatives (exact for rational surfaces)."""
        u = min(max(u, self.domain_u[0]), self.domain_u[1]); v = min(max(v, self.domain_v[0]), self.domain_v[1])
        su = find_span(self.nu, self.degree_u, u, self.knots_u); sv = find_span(self.nv, self.degree_v, v, self.knots_v)
        Nu, Du = basis_and_derivative(su, u, self.degree_u, self.knots_u)
        Nv, Dv = basis_and_derivative(sv, v, self.degree_v, self.knots_v)
        A = [0.0] * 3; Au = [0.0] * 3; Av = [0.0] * 3; w = wu = wv = 0.0
        for a in range(self.degree_u + 1):
            i = su - self.degree_u + a
            for b in range(self.degree_v + 1):
                j = sv - self.degree_v + b
                pw = self.weights[i][j]; p = self.points[i][j]
                n, nu_, nv_ = Nu[a] * Nv[b] * pw, Du[a] * Nv[b] * pw, Nu[a] * Dv[b] * pw
                for c in range(3):
                    A[c] += n * p[c]; Au[c] += nu_ * p[c]; Av[c] += nv_ * p[c]
                w += n; wu += nu_; wv += nv_
        P = [A[c] / w for c in range(3)]
        return (tuple(P), tuple((Au[c] - wu * P[c]) / w for c in range(3)), tuple((Av[c] - wv * P[c]) / w for c in range(3)))   # type: ignore[return-value]

    def point(self, u: float, v: float) -> Pt:
        return self.evaluate(u, v)[0]

    def normal(self, u: float, v: float) -> Pt | None:
        """The unit normal du x dv; ``None`` where the surface is singular (a pole)."""
        _, du, dv = self.evaluate(u, v)
        c = G.cross(du, dv)
        if G.length(c) < 1e-9 * (G.length(du) + G.length(dv)) ** 2:
            return None
        return G.unit(c)

    def refined(self, direction: str, values: Sequence[float]) -> "Surface":
        """Insert knots in ``direction`` ('u' or 'v'); the shape does not change, there are just more control points to move."""
        _need(direction in ("u", "v"), "the direction is 'u' or 'v'")
        H = [[(p[0] * w, p[1] * w, p[2] * w, w) for p, w in zip(pr, wr)] for pr, wr in zip(self.points, self.weights)]
        if direction == "u":
            deg, U = self.degree_u, list(self.knots_u)
            cols = [[H[i][j] for i in range(self.nu)] for j in range(self.nv)]
            for u in values:
                newU = None
                for k, col in enumerate(cols):
                    newU, cols[k] = _insert(deg, U, col, _num(u, "a knot"))
                U = newU or U
            net = [[cols[j][i] for j in range(len(cols))] for i in range(len(cols[0]))]
            kv, ku = self.knots_v, U
        else:
            deg, V = self.degree_v, list(self.knots_v)
            rows = [list(r) for r in H]
            for v in values:
                newV = None
                for k, row in enumerate(rows):
                    newV, rows[k] = _insert(deg, V, row, _num(v, "a knot"))
                V = newV or V
            net, ku, kv = rows, self.knots_u, V
        _need(len(net) <= MAX_POINTS and len(net[0]) <= MAX_POINTS, "the refined surface would have more than %d control points in a direction" % MAX_POINTS)
        return Surface(self.degree_u, self.degree_v, ku, kv, [[(h[0] / h[3], h[1] / h[3], h[2] / h[3]) for h in r] for r in net], [[h[3] for h in r] for r in net])

    def to_dict(self) -> dict:
        return {"degree_u": self.degree_u, "degree_v": self.degree_v, "knots_u": list(self.knots_u), "knots_v": list(self.knots_v),
                "points": [[list(p) for p in r] for r in self.points], "weights": [list(r) for r in self.weights]}

    @classmethod
    def from_dict(cls, d: dict) -> "Surface":
        _need(isinstance(d, dict), "a surface is {degree_u, degree_v, knots_u, knots_v, points, weights?}")
        pts = d.get("points")
        _need(isinstance(pts, (list, tuple)) and len(pts) >= 2 and isinstance(pts[0], (list, tuple)) and len(pts[0]) >= 2, "a surface needs a grid of control points, at least 2 x 2")
        du, dv = d.get("degree_u", min(3, len(pts) - 1)), d.get("degree_v", min(3, len(pts[0]) - 1))
        ku = d.get("knots_u") or (uniform_knots(du, len(pts)) if isinstance(du, int) and 1 <= du < len(pts) else None)
        kv = d.get("knots_v") or (uniform_knots(dv, len(pts[0])) if isinstance(dv, int) and 1 <= dv < len(pts[0]) else None)
        _need(ku is not None and kv is not None, "the degree needs at least degree + 1 control points in each direction")
        return cls(du, dv, ku, kv, pts, d.get("weights"))


def revolve(curve: Curve, axis_point: Sequence[float], axis_dir: Sequence[float], angle_deg: float = 360.0) -> Surface:
    """The exact surface made by turning ``curve`` about an axis: u runs round the axis (degree 2, rational), v along the curve."""
    T = G.unit(axis_dir)
    _need(G.length(T) > 0.5, "the axis needs a direction")
    S = _pt(axis_point, "the axis point")
    ring, rw, ku = _circle(angle_deg)
    net: list[list[Pt]] = [[] for _ in ring]
    wts: list[list[float]] = [[] for _ in ring]
    for p, wp in zip(curve.points, curve.weights):
        rel = G.sub(p, S)
        along = G.dot(rel, T)
        O = G.add(S, G.mul(T, along))
        X = G.sub(p, O)
        r = G.length(X)
        if r < 1e-12 * max(1.0, G.length(rel)):
            for k, (_, w) in enumerate(zip(ring, rw)):
                net[k].append(p); wts[k].append(wp * w)
            continue
        X = G.mul(X, 1.0 / r)
        Y = G.cross(T, X)
        for k, ((cx, cy), w) in enumerate(zip(ring, rw)):
            net[k].append(G.add(O, G.add(G.mul(X, r * cx), G.mul(Y, r * cy)))); wts[k].append(wp * w)
    return Surface(2, curve.degree, ku, curve.knots, net, wts)


def extrude(curve: Curve, direction: Sequence[float]) -> Surface:
    d = _pt(direction, "the direction")
    _need(G.length(d) > 1e-12, "the extrusion direction cannot be zero")
    return Surface(1, curve.degree, [0.0, 0.0, 1.0, 1.0], curve.knots, [list(curve.points), [G.add(p, d) for p in curve.points]], [list(curve.weights), list(curve.weights)])


def grid_parameters(pts: Sequence[Sequence[Pt]]) -> tuple[list[float], list[float]]:
    """The (u, v) parameters at which an interpolated surface passes through the rows and columns of a grid (averaged chord lengths)."""
    def avg(lines: list[list[Pt]]) -> list[float]:
        acc, used = None, 0
        for ln in lines:
            d = [G.length(G.sub(b, a)) for a, b in zip(ln, ln[1:])]
            tot = sum(d)
            if tot < 1e-12:
                continue
            t = [0.0]
            for x in d:
                t.append(t[-1] + x / tot)
            acc = t if acc is None else [a + b for a, b in zip(acc, t)]
            used += 1
        _need(acc is not None, "the grid points must not all coincide")
        t = [x / used for x in acc]                                           # type: ignore[union-attr]
        t[-1] = 1.0
        _need(all(b - a > 1e-9 for a, b in zip(t, t[1:])), "two neighbouring rows or columns of the grid coincide")
        return t
    nu, nv = len(pts), len(pts[0])
    return avg([[pts[i][j] for i in range(nu)] for j in range(nv)]), avg([list(r) for r in pts])


def interpolate_surface(grid: Sequence[Sequence[Sequence[float]]], degree_u: int = 3, degree_v: int = 3) -> Surface:
    """A non-rational surface through a grid of points (``grid[i][j]``, i along u): interpolate along v for every row, then along u for every column of control points.
    ``grid_parameters`` gives the parameters at which it passes through them."""
    _need(isinstance(grid, (list, tuple)) and len(grid) >= 2 and all(isinstance(r, (list, tuple)) for r in grid), "a grid of points is a list of rows of [x, y, z]")
    pts = [[_pt(p, "a grid point") for p in r] for r in grid]
    nv = len(pts[0])
    _need(nv >= 2 and all(len(r) == nv for r in pts), "every row of the grid needs the same number of points (at least 2)")
    nu = len(pts)
    degree_u, degree_v = min(degree_u, nu - 1), min(degree_v, nv - 1)
    tu, tv = grid_parameters(pts)
    kv, ku = averaged_knots(tv, degree_v), averaged_knots(tu, degree_u)
    Av, Au = _collocation(tv, degree_v, kv), _collocation(tu, degree_u, ku)
    rows = [solve(Av, [list(p) for p in r]) for r in pts]                    # rows[i][j] = intermediate control point
    net: list[list[Pt]] = [[(0.0, 0.0, 0.0)] * nv for _ in range(nu)]
    for j in range(nv):
        col = solve(Au, [rows[i][j] for i in range(nu)])
        for i in range(nu):
            net[i][j] = (col[i][0], col[i][1], col[i][2])
    return Surface(degree_u, degree_v, ku, kv, net)


def skin(curves: Sequence[Curve], degree_v: int = 3) -> Surface:
    """A surface through compatible curves (same degree, knots and number of control points); u runs along each curve, v from one curve to the next."""
    _need(len(curves) >= 2, "skinning needs at least two curves")
    c0 = curves[0]
    for k, c in enumerate(curves[1:], 1):
        _need(c.degree == c0.degree and c.knots == c0.knots and len(c.points) == len(c0.points),
              "curve %d does not match curve 0: skinning needs the same degree, knots and number of control points (insert knots to make them match)" % k)
    nv = len(curves)
    degree_v = min(degree_v, nv - 1)
    centres = [tuple(sum(c.points[i][d] for i in range(len(c.points))) / len(c.points) for d in range(3)) for c in curves]
    t = parametrize(centres)
    kv = averaged_knots(t, degree_v)
    A = _collocation(t, degree_v, kv)
    net, wts = [], []
    for i in range(len(c0.points)):
        col = solve(A, [[c.points[i][0] * c.weights[i], c.points[i][1] * c.weights[i], c.points[i][2] * c.weights[i], c.weights[i]] for c in curves])
        _need(all(h[3] > 0 for h in col), "these curves cannot be skinned: the blend would need a weight below zero (make the weights similar)")
        net.append([(h[0] / h[3], h[1] / h[3], h[2] / h[3]) for h in col]); wts.append([h[3] for h in col])
    return Surface(c0.degree, degree_v, c0.knots, kv, net, wts)


# --------------------------------------------------------------------------------------------------------------- tessellation
def _params(U: Sequence[float], degree: int, target: int) -> list[float]:
    spans = sorted(set(U[degree:len(U) - degree]))
    parts = max(1, len(spans) - 1)
    per = max(1, round(target / parts))
    out = []
    for a, b in zip(spans, spans[1:]):
        out += [a + (b - a) * k / per for k in range(per)]
    out.append(spans[-1])
    return out


def tessellate(s: Surface, u_samples: int = 24, v_samples: int = 24) -> PolyMesh:
    """Sample the surface into a quad mesh. A seam where the two ends meet, and a pole where a whole edge collapses to a point, are welded, so a sphere or a torus
    comes out closed. Face ids are ``n:i:j``, vertex ids ``n<i>:<j>``; the mesh is oriented along du x dv (flipped to point outward when it is closed)."""
    _need(2 <= u_samples <= 400 and 2 <= v_samples <= 400, "the sampling is 2 to 400 divisions in each direction")
    us, vs = _params(s.knots_u, s.degree_u, u_samples), _params(s.knots_v, s.degree_v, v_samples)
    nu, nv = len(us) - 1, len(vs) - 1
    _need(nu * nv <= 250_000, "that sampling would make %d faces; the limit is 250,000" % (nu * nv))
    P = [[s.point(u, v) for v in vs] for u in us]
    tol = 1e-9 * max(1.0, max(abs(c) for r in P for p in r for c in p))
    same = lambda a, b: G.length(G.sub(a, b)) <= tol
    seam_u = all(same(P[0][j], P[nu][j]) for j in range(nv + 1)) and not all(same(P[0][j], P[0][0]) for j in range(nv + 1))
    seam_v = all(same(P[i][0], P[i][nv]) for i in range(nu + 1)) and not all(same(P[i][0], P[0][0]) for i in range(nu + 1))
    def canon(i: int, j: int) -> tuple[int, int]:
        if seam_u and i == nu:
            i = 0
        if seam_v and j == nv:
            j = 0
        for ii in (0, nu):                                                    # a pole: the whole row i = const is one point
            if i == ii and all(same(P[ii][k], P[ii][0]) for k in range(nv + 1)):
                return ii if not (seam_u and ii == nu) else 0, 0
        for jj in (0, nv):
            if j == jj and all(same(P[k][jj], P[0][jj]) for k in range(nu + 1)):
                return 0, jj if not (seam_v and jj == nv) else 0
        return i, j
    m = PolyMesh()
    for i in range(nu + 1):
        for j in range(nv + 1):
            ci, cj = canon(i, j)
            vid = "n%d:%d" % (ci, cj)
            if vid not in m.v:
                m.vertex(vid, P[ci][cj])
    for i in range(nu):
        for j in range(nv):
            loop: list[str] = []
            for (a, b) in ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)):
                vid = "n%d:%d" % canon(a, b)
                if not loop or loop[-1] != vid:
                    loop.append(vid)
            if len(loop) > 1 and loop[0] == loop[-1]:
                loop.pop()
            if len(set(loop)) >= 3 and len(set(loop)) == len(loop):
                m.face("n:%d:%d" % (i, j), loop)
    closed = (seam_u or all(same(P[0][k], P[0][0]) for k in range(nv + 1)) and all(same(P[nu][k], P[nu][0]) for k in range(nv + 1))) and (seam_v or all(same(P[k][0], P[0][0]) for k in range(nu + 1)) and all(same(P[k][nv], P[0][nv]) for k in range(nu + 1)))
    if closed and m.f and m.signed_volume() < 0:
        for fid in m.f:
            m.f[fid].reverse()
    return m


def max_deviation_from_sphere(mesh: PolyMesh, centre: Sequence[float], radius: float) -> float:
    return max(abs(G.length(G.sub(p, centre)) - radius) for p in mesh.v.values())


# ------------------------------------------------------------------------------------------------------------------ shapes
def primitive(kind: str, size: dict) -> Surface:
    """Exact rational surfaces: sphere (radius), cylinder (radius, height), cone (radius, radius_top, height), torus (major, minor). Axis z, centred on the origin."""
    def pos(k: str) -> float:
        v = _num(size.get(k), k)
        _need(v > 0, "%s must be greater than zero" % k)
        return v
    if kind == "sphere":
        r = pos("radius")
        return revolve(arc((0, 0, 0), (0, 0, -1), (1, 0, 0), r, 0, 180), (0, 0, 0), (0, 0, 1))
    if kind in ("cylinder", "cone"):
        r, h = pos("radius"), pos("height")
        rt = r if kind == "cylinder" else _num(size.get("radius_top", 0.0), "radius_top")
        _need(rt >= 0, "radius_top cannot be negative")
        line = Curve(1, [0, 0, 1, 1], [(r, 0, -h / 2), (rt, 0, h / 2)])
        return revolve(line, (0, 0, 0), (0, 0, 1))
    if kind == "torus":
        R, r = pos("major"), pos("minor")
        _need(r < R, "the tube radius must be smaller than the ring radius")
        return revolve(arc((R, 0, 0), (1, 0, 0), (0, 0, 1), r, 0, 360), (0, 0, 0), (0, 0, 1))
    raise ModellerError("unknown NURBS shape %r (use sphere, cylinder, cone or torus)" % kind)
