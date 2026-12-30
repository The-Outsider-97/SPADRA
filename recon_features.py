"""Construction-feature recovery from a mesh or a point cloud: what an extruded, drilled part was built from, as an editable candidate, never as proof of design history.

What it does, in order (all deterministic for a given ``seed``; nothing is learned):

1. **Observe.** Points (sampled from a mesh by area, or taken as given) and normals (from the mesh faces, or estimated by PCA on the nearest neighbours) are split into planar and
   cylindrical *regions* by sequential RANSAC; every region is refit by least squares on its inliers and cut into connected components. These are *observed* facts with their
   residuals; the tolerance they were measured under is part of the report.
2. **Associate.** Disconnected regions are joined into one feature only on geometric evidence (the same plane within tolerance; the same fitted cylinder, and then only where their axial
   ranges overlap). Distance alone never merges anything. Every association lists the other readings that fit the same evidence, and regions that were deliberately kept apart say why.
3. **Hypothesise.** If the regions are consistent with a prism, a *candidate* is built: a footprint extruded between two parallel planes, with cylindrical holes parallel to the extrusion
   (through or blind) and cylindrical bosses standing on a cap (each with a flat end plane). The footprint is convex (the outermost side planes bound it) or, if the caps show it is not,
   read wall by wall: every wall patch is an edge, and the outline is accepted only if every end meets a neighbour at a corner and the walls close into one simple outline that the caps
   fill. Anything else (curved or rounded walls, domed bosses, internal cavities, oblique holes or bosses, outlines the side planes do not explain) is reported as ``unsupported`` with the
   measured reason, and no feature is invented for it.
4. **Refine.** Cylinder parameters are refined by bounded non-linear least squares (``scipy.optimize.least_squares``, a wall-clock cap, cancellable); planes are least-squares fits already.
5. **Validate** (in ``modeller/recon_apply``): the candidate is built as a real Modeller model on a scratch copy and compared with the input (Chamfer, Hausdorff, IoU where both are closed
   solids). A candidate becomes *validated* only if that comparison passes the stated gates, and *accepted* only when a person accepts it.

Provenance states: ``observed`` (measured regions), ``candidate`` (a hypothesis), ``validated`` (rebuilt and compared), ``accepted`` (a person said yes). Confidence is not claimed: the report
carries residuals, supports and tolerances, not a probability. Fragmentation and false merges are scored separately by :func:`score_features` against known truth.
"""
from __future__ import annotations

import math
import time
from typing import Any, Callable

import numpy as np

from .numerics import MAX_MAGNITUDE, issue
from ..tools.errors import BadRequest

SCHEMA = "spadra.recon_features/1"
MAX_VERTICES, MAX_FACES, MAX_POINTS_IN = 500_000, 1_000_000, 2_000_000
PLANE_ANGLE_DEG, CYL_ANGLE_DEG = 6.0, 12.0
PARALLEL_DEG = 3.0
FILL_GAP = 0.03                                      # at most this share of a footprint (away from its edge and from holes) may have no observed cap point

_METERS = {"mm": 0.001, "cm": 0.01, "m": 1.0, "in": 0.0254, "ft": 0.3048}


class Cancelled(Exception):
    """Raised inside the analysis when the caller's cancel event is set."""


# ------------------------------------------------------------------------------------------------------------------- input
def _fail(code: str, parameter: str, expected: str, actual: Any, fix: str) -> BadRequest:
    i = issue(code, "reconstruct.features", parameter, expected, actual, fix)
    return BadRequest(i["message"], hint=fix, details={"issues": [i], "operation": "reconstruct.features"})


def _array(value: Any, parameter: str, width: int, limit: int) -> np.ndarray:
    try:
        a = np.asarray(value, dtype=float)
    except OverflowError:                                                   # an integer that no float can hold
        raise _fail("numeric.overflow", parameter, f"|value| <= {MAX_MAGNITUDE:g}", "an integer too large for a number", "Check the unit") from None
    except (TypeError, ValueError):
        raise _fail("recon.input_type", parameter, f"a list of [{', '.join('xyz'[:width])}] numbers", type(value).__name__, "Send numbers only") from None
    if a.ndim != 2 or a.shape[1] != width or a.shape[0] == 0:
        raise _fail("recon.input_shape", parameter, f"N x {width} with N >= 1", list(a.shape), "Fix the array shape")
    if a.shape[0] > limit:
        raise _fail("recon.input_size", parameter, f"at most {limit} rows", a.shape[0], "Decimate the input first")
    bad = ~np.isfinite(a)
    if bad.any():
        r = int(np.argwhere(bad)[0][0])
        raise _fail("numeric.not_finite", f"{parameter}[{r}]", "finite numbers", a[r].tolist(), "Remove or repair the non-finite rows")
    if np.abs(a).max() > MAX_MAGNITUDE:
        raise _fail("numeric.overflow", parameter, f"|value| <= {MAX_MAGNITUDE:g}", float(np.abs(a).max()), "Check the unit")
    return a


class Cloud:
    """Points and normals in the model's unit, plus what is known about how trustworthy the normals' direction is."""

    def __init__(self, pts: np.ndarray, nrm: np.ndarray | None, oriented: bool, closed: bool, vertices: np.ndarray | None = None, faces: np.ndarray | None = None) -> None:
        self.pts, self.nrm, self.oriented, self.closed, self.vertices, self.faces = pts, nrm, oriented, closed, vertices, faces


def load(source: dict, scale: float, rng: np.random.Generator, max_points: int) -> Cloud:
    """``{"kind": "mesh", "vertices", "faces"}`` or ``{"kind": "points", "points", "normals"?, "normals_oriented"?}`` (``scale`` converts the caller's unit to the model's)."""
    if not isinstance(source, dict):
        raise _fail("recon.input_type", "source", "an object with a kind", type(source).__name__, "Send {kind: 'mesh'|'points', ...}")
    kind = source.get("kind")
    if kind == "mesh":
        v = _array(source.get("vertices"), "vertices", 3, MAX_VERTICES) * scale
        raw = source.get("faces")
        if not isinstance(raw, list) or not raw or len(raw) > MAX_FACES:
            raise _fail("recon.input_shape", "faces", f"1 to {MAX_FACES} faces", len(raw) if isinstance(raw, list) else raw, "Send faces as lists of vertex numbers")
        tri: list[tuple[int, int, int]] = []
        for k, f in enumerate(raw):
            if not isinstance(f, (list, tuple)) or len(f) < 3 or any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(v) for i in f):
                raise _fail("recon.face", f"faces[{k}]", "3 or more vertex numbers that exist", f, "Fix the face")
            for j in range(1, len(f) - 1):                                   # fan: exact for the convex faces CAD meshes use
                tri.append((f[0], f[j], f[j + 1]))
        t = np.asarray(tri, dtype=np.int64)
        a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
        cr = np.cross(b - a, c - a)
        area = np.linalg.norm(cr, axis=1) / 2.0
        if area.sum() <= 0:
            raise _fail("recon.degenerate", "faces", "faces with area", 0.0, "The mesh has no surface")
        edges: dict[tuple[int, int], int] = {}
        for tt in t.tolist():
            for i in range(3):
                e = (tt[i], tt[(i + 1) % 3])
                edges[e] = edges.get(e, 0) + 1
        closed = all(edges.get((j, i), 0) == n for (i, j), n in edges.items()) and all(n == 1 for n in edges.values())
        vol = float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)
        flip = closed and vol < 0
        if flip:
            t = t[:, [0, 2, 1]]
            a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
            cr = np.cross(b - a, c - a)
        n = int(max_points)
        w = area / area.sum()
        pick = rng.choice(len(t), size=n, p=w)
        r1, r2 = rng.random(n), rng.random(n)
        s = np.sqrt(r1)
        pts = (1 - s)[:, None] * a[pick] + (s * (1 - r2))[:, None] * b[pick] + (s * r2)[:, None] * c[pick]
        nn = cr[pick] / np.maximum(np.linalg.norm(cr[pick], axis=1), 1e-300)[:, None]
        return Cloud(pts, nn, closed, closed, v, t)
    if kind == "points":
        p = _array(source.get("points"), "points", 3, MAX_POINTS_IN) * scale
        nrm = None
        oriented = False
        if source.get("normals") is not None:
            nrm = _array(source["normals"], "normals", 3, MAX_POINTS_IN)
            if len(nrm) != len(p):
                raise _fail("recon.input_shape", "normals", f"{len(p)} rows", len(nrm), "One normal per point")
            ln = np.linalg.norm(nrm, axis=1)
            if (ln < 1e-12).any():
                raise _fail("recon.degenerate", "normals", "non-zero normals", int((ln < 1e-12).sum()), "Remove zero normals")
            nrm = nrm / ln[:, None]
            oriented = bool(source.get("normals_oriented", False))
        if len(p) > max_points:
            keep = np.sort(rng.choice(len(p), size=max_points, replace=False))
            p, nrm = p[keep], (nrm[keep] if nrm is not None else None)
        return Cloud(p, nrm, oriented, False)
    raise _fail("recon.input_type", "source.kind", "'mesh' or 'points'", kind, "SGEO and B-rep inputs are exported to a mesh first")


# ------------------------------------------------------------------------------------------------------------------- geometry helpers
def _unit(v: np.ndarray) -> np.ndarray:
    return v / max(float(np.linalg.norm(v)), 1e-300)


def _basis(a: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    h = np.array([1.0, 0.0, 0.0]) if abs(a[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = _unit(np.cross(a, h))
    return e1, np.cross(a, e1)


def _estimate_normals(pts: np.ndarray, tree: Any, k: int = 16) -> np.ndarray:
    _, idx = tree.query(pts, k=min(k, len(pts)))
    nb = pts[idx] - pts[idx].mean(axis=1, keepdims=True)
    cov = np.einsum("nki,nkj->nij", nb, nb)
    _, vec = np.linalg.eigh(cov)
    return vec[:, :, 0]


def _fit_plane(p: np.ndarray) -> tuple[np.ndarray, float]:
    c = p.mean(axis=0)
    _, _, vt = np.linalg.svd(p - c, full_matrices=False)
    n = vt[2]
    return n, float(n @ c)


def _components(pts: np.ndarray, radius: float) -> np.ndarray:
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    t = cKDTree(pts)
    g = t.sparse_distance_matrix(t, radius, output_type="coo_matrix")
    return connected_components(g, directed=False)[1]


# ------------------------------------------------------------------------------------------------------------------- RANSAC
def _ransac_plane(P: np.ndarray, N: np.ndarray, nbr: np.ndarray, live: np.ndarray, tol: float, rng: np.random.Generator, iters: int) -> tuple[np.ndarray, int] | None:
    ids = np.flatnonzero(live)
    if len(ids) < 3:
        return None
    Q, M = P[ids], N[ids]
    cosa = math.cos(math.radians(PLANE_ANGLE_DEG))
    best, best_n = None, 0
    for _ in range(iters):
        i = int(ids[rng.integers(len(ids))])
        cand = nbr[i][live[nbr[i]]]
        if len(cand) < 2:
            continue
        j, k = rng.choice(cand, size=2, replace=False)
        n = np.cross(P[j] - P[i], P[k] - P[i])
        ln = np.linalg.norm(n)
        if ln < 1e-12:
            continue
        n /= ln
        ok = (np.abs((Q - P[i]) @ n) < tol) & (np.abs(M @ n) > cosa)
        c = int(ok.sum())
        if c > best_n:
            best, best_n = ids[ok], c
    return (best, best_n) if best is not None else None


def _cyl_from_pair(p1: np.ndarray, n1: np.ndarray, p2: np.ndarray, n2: np.ndarray) -> tuple[np.ndarray, np.ndarray, float] | None:
    a = np.cross(n1, n2)
    la = np.linalg.norm(a)
    if la < math.sin(math.radians(10.0)):
        return None
    a /= la
    e1 = _unit(n1 - (n1 @ a) * a)
    e2 = np.cross(a, e1)
    q1, q2 = np.array([p1 @ e1, p1 @ e2]), np.array([p2 @ e1, p2 @ e2])
    d1, d2 = np.array([n1 @ e1, n1 @ e2]), np.array([n2 @ e1, n2 @ e2])
    m = np.array([[d1[0], -d2[0]], [d1[1], -d2[1]]])
    if abs(np.linalg.det(m)) < 1e-9:
        return None
    t = np.linalg.solve(m, q2 - q1)[0]
    c2 = q1 + t * d1
    r = float(np.linalg.norm(q1 - c2))
    return a, c2[0] * e1 + c2[1] * e2, r


def _cyl_inliers(P: np.ndarray, N: np.ndarray, a: np.ndarray, c: np.ndarray, r: float, tol: float) -> np.ndarray:
    d = P - c
    dp = d - np.outer(d @ a, a)
    rad = np.linalg.norm(dp, axis=1)
    sin_a = math.sin(math.radians(CYL_ANGLE_DEG))
    radial = np.abs(np.einsum("ij,ij->i", N, dp)) / np.maximum(rad, 1e-300)
    return (np.abs(rad - r) < tol) & (np.abs(N @ a) < sin_a) & (radial > math.cos(math.radians(CYL_ANGLE_DEG)))


def _ransac_cyl(P: np.ndarray, N: np.ndarray, tree: Any, live: np.ndarray, tol: float, diag: float, rng: np.random.Generator, iters: int) -> tuple[np.ndarray, int] | None:
    ids = np.flatnonzero(live)
    if len(ids) < 10:
        return None
    Q, M = P[ids], N[ids]
    best, best_n = None, 0
    for it in range(iters):
        i = int(ids[rng.integers(len(ids))])
        k = (60, 250, 1000)[it % 3]
        _, nb = tree.query(P[i], k=min(k, len(P)))
        nb = nb[live[nb]]
        if len(nb) < 3:
            continue
        ang = np.abs(N[nb] @ N[i])
        j = int(nb[int(np.argmin(ang))])
        if ang.min() > math.cos(math.radians(15.0)):
            continue
        fit = _cyl_from_pair(P[i], N[i], P[j], N[j])
        if fit is None:
            continue
        a, c, r = fit
        if not (3 * tol < r < 10 * diag):
            continue
        ok = _cyl_inliers(Q, M, a, c, r, tol)
        cnt = int(ok.sum())
        if cnt > best_n:
            best, best_n = ids[ok], cnt
    return (best, best_n) if best is not None else None


def _refine_cylinder(P: np.ndarray, N: np.ndarray, tol: float, deadline: float, cancel: Callable[[], bool] | None) -> dict[str, Any]:
    """Axis from the principal direction of the normals, a Kåsa circle in the plane across it, then a bounded geometric least-squares fit of centre, radius and axis tilt."""
    from scipy.optimize import least_squares
    w, v = np.linalg.eigh(N.T @ N)
    a0 = v[:, 0]
    e1, e2 = _basis(a0)
    base = P.mean(axis=0)
    xy = np.stack([(P - base) @ e1, (P - base) @ e2], axis=1)
    A = np.c_[2 * xy, np.ones(len(xy))]
    sol = np.linalg.lstsq(A, (xy ** 2).sum(axis=1), rcond=None)[0]
    c0, r0 = sol[:2], float(math.sqrt(max(sol[2] + sol[0] ** 2 + sol[1] ** 2, 1e-18)))

    def radial(params: np.ndarray, pts: np.ndarray) -> np.ndarray:
        a = _unit(a0 + params[3] * e1 + params[4] * e2)
        o = base + params[0] * e1 + params[1] * e2
        d = pts - o
        return np.linalg.norm(d - np.outer(d @ a, a), axis=1) - params[2]

    x0 = np.array([c0[0], c0[1], r0, 0.0, 0.0])
    before = float(np.sqrt(np.mean(radial(x0, P) ** 2)))
    lo = np.array([c0[0] - 5 * tol, c0[1] - 5 * tol, max(r0 - 5 * tol, 1e-9), -0.05, -0.05])
    hi = np.array([c0[0] + 5 * tol, c0[1] + 5 * tol, r0 + 5 * tol, 0.05, 0.05])
    stopped = ""

    def f(params: np.ndarray) -> np.ndarray:
        nonlocal stopped
        if cancel is not None and cancel():
            raise Cancelled()
        if time.monotonic() > deadline:
            stopped = "time_budget"
            raise TimeoutError()
        return radial(params, P)

    try:
        res = least_squares(f, np.clip(x0, lo, hi), bounds=(lo, hi), max_nfev=60, x_scale=[tol, tol, tol, 0.01, 0.01])
        x, nfev, status = res.x, int(res.nfev), int(res.status)
    except TimeoutError:
        x, nfev, status = x0, 0, -1
    after = float(np.sqrt(np.mean(radial(x, P) ** 2)))
    if after > before:                                                          # never accept a worse fit
        x, after = x0, before
    a = _unit(a0 + x[3] * e1 + x[4] * e2)
    o = base + x[0] * e1 + x[1] * e2
    o = o - (o @ a) * a                                                          # the axis point nearest the origin
    return {"axis": a, "point": o, "radius": float(x[2]), "rms_before": before, "rms_after": after, "nfev": nfev, "status": status, "stopped": stopped}


# ------------------------------------------------------------------------------------------------------------------- analysis
def analyze(source: dict, *, unit: str = "mm", model_unit: str = "mm", tolerance: float | None = None, seed: int = 0, max_points: int = 40_000, time_budget: float = 30.0,
            cancel: Callable[[], bool] | None = None) -> dict[str, Any]:
    """The report described in the module docstring. ``tolerance`` is in the model's unit (default 0.2 % of the bounding diagonal)."""
    if unit not in _METERS or model_unit not in _METERS:
        raise _fail("recon.unit", "unit", "one of " + ", ".join(_METERS), [unit, model_unit], "Use mm, cm, m, in or ft")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise _fail("recon.seed", "seed", "an integer", seed, "Use a whole number")
    if tolerance is not None and (isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not math.isfinite(tolerance) or tolerance <= 0):
        raise _fail("recon.tolerance", "tolerance", "a positive finite number", tolerance, "Give the measurement tolerance in the model unit")
    t0 = time.monotonic()
    deadline = t0 + float(time_budget)
    stopped = lambda: cancel is not None and cancel()                                      # noqa: E731
    rng = np.random.default_rng(seed)
    cloud = load(source, _METERS[unit] / _METERS[model_unit], rng, int(max_points))
    P = cloud.pts
    lo, hi = P.min(axis=0), P.max(axis=0)
    diag = float(np.linalg.norm(hi - lo))
    if diag <= 0:
        raise _fail("recon.degenerate", "source", "points that are not all the same", 0.0, "The input has no extent")
    tol = float(tolerance) if tolerance is not None else 0.002 * diag
    from scipy.spatial import cKDTree
    tree = cKDTree(P)
    dd, nbr = tree.query(P, k=min(30, len(P)))
    spacing = float(np.median(dd[:, min(8, dd.shape[1] - 1)]))
    nn1 = float(np.median(dd[:, 1])) if dd.shape[1] > 1 else spacing
    N = cloud.nrm if cloud.nrm is not None else _estimate_normals(P, tree)
    min_support = max(30, int(0.002 * len(P)))
    link = max(4.0 * spacing, 2.0 * tol)
    live = np.ones(len(P), dtype=bool)
    planes: list[dict[str, Any]] = []
    cylinders: list[dict[str, Any]] = []
    diags: list[dict[str, Any]] = []
    limits_hit: list[str] = []
    cap = 60
    while live.sum() >= min_support and len(planes) + len(cylinders) < cap:
        if stopped():
            raise Cancelled()
        if time.monotonic() > deadline:
            limits_hit.append("time_budget")
            diags.append(issue("recon.time_budget", "reconstruct.features", "time_budget", f"finish within {time_budget:g} s", "stopped", "Raise the budget or decimate", severity="warning"))
            break
        pl = _ransac_plane(P, N, nbr, live, tol, rng, 250)
        cy = _ransac_cyl(P, N, tree, live, tol, diag, rng, 120)
        pn, cn = (pl[1] if pl else 0), (cy[1] if cy else 0)
        if max(pn, cn) < min_support:
            break
        if pn >= cn:
            ids = pl[0]
            n, d = _fit_plane(P[ids])
            for _ in range(2):
                inl = live & (np.abs(P @ n - d) < tol) & (np.abs(N @ n) > math.cos(math.radians(PLANE_ANGLE_DEG)))
                if inl.sum() < min_support:
                    break
                n, d = _fit_plane(P[inl])
            inl = live & (np.abs(P @ n - d) < tol) & (np.abs(N @ n) > math.cos(math.radians(PLANE_ANGLE_DEG)))
            ids = np.flatnonzero(inl)
            live[ids] = False
            if len(ids) < min_support:
                continue
            comp = _components(P[ids], link)
            regs = []
            for cidx in np.unique(comp):
                m = ids[comp == cidx]
                if len(m) >= max(10, min_support // 4):
                    regs.append({"points": int(len(m)), "min": P[m].min(axis=0).tolist(), "max": P[m].max(axis=0).tolist(), "idx": m})
            if not regs:
                continue
            allp = np.concatenate([r["idx"] for r in regs])
            res = P[allp] @ n - d
            planes.append({"normal": n, "offset": float(d), "support": int(len(allp)), "rms": float(np.sqrt(np.mean(res ** 2))), "max": float(np.abs(res).max()), "regions": regs})
        else:
            ids = cy[0]
            fit = _refine_cylinder(P[ids], N[ids], tol, deadline, cancel)
            inl = live & _cyl_inliers(P, N, fit["axis"], fit["point"], fit["radius"], tol)
            ids = np.flatnonzero(inl)
            live[ids] = False
            if len(ids) < min_support:
                continue
            comp = _components(P[ids], link)
            regs = []
            for cidx in np.unique(comp):
                m = ids[comp == cidx]
                if len(m) >= max(10, min_support // 4):
                    t = (P[m] - fit["point"]) @ fit["axis"]
                    regs.append({"points": int(len(m)), "t0": float(t.min()), "t1": float(t.max()), "idx": m})
            if not regs:
                continue
            allp = np.concatenate([r["idx"] for r in regs])
            cylinders.append({**fit, "support": int(len(allp)), "regions": regs, "all": allp})
    for c in cylinders:                                                                        # a thin plane that is tangent to a fitted cylinder is that cylinder's own wall, not a face
        for p in list(planes):
            idx = np.concatenate([r["idx"] for r in p["regions"]])
            if p["support"] > 0.25 * c["support"]:
                continue
            d = P[idx] - c["point"]
            rad = np.linalg.norm(d - np.outer(d @ c["axis"], c["axis"]), axis=1)
            if float((np.abs(rad - c["radius"]) < tol).mean()) >= 0.9:
                t = (P[idx] - c["point"]) @ c["axis"]
                c["regions"].append({"points": int(len(idx)), "t0": float(t.min()), "t1": float(t.max()), "idx": idx})
                c["all"] = np.concatenate([c["all"], idx])
                c["support"] += int(len(idx))
                planes = [q for q in planes if q is not p]                             # by identity: a plane holds arrays, and comparing those has no yes or no
                diags.append(issue("recon.tangent_strip", "reconstruct.features", "plane", "a face of the part", f"{len(idx)} points on a plane tangent to a cylinder of radius {c['radius']:.4g}",
                                   "Merged into the cylinder: its points lie on the cylinder surface within the tolerance", severity="info"))
    for i, p in enumerate(planes):
        p["id"] = "plane%d" % (i + 1)
    small = [c for c in cylinders if c["radius"] < 4.0 * nn1]
    small_ids = {id(c) for c in small}
    for c in small:
        diags.append(issue("recon.small_cylinder", "reconstruct.features", "cylinder radius", f">= 4 x nearest-point distance ({4 * nn1:.3g})", round(c["radius"], 6),
                           "Sample the input more densely; a curve this small is indistinguishable from an edge band", severity="info"))
    cylinders = [c for c in cylinders if id(c) not in small_ids]
    for i, c in enumerate(cylinders):
        c["id"] = "cyl%d" % (i + 1)
    _polarity(cylinders, P, N, cloud)
    associations, not_merged = _associate(planes, cylinders, tol)
    candidate, unsupported = _hypothesise(planes, cylinders, P, tol, model_unit, cloud, spacing)
    unexplained = int(live.sum())
    report = {
        "schema": SCHEMA, "unit": model_unit, "seed": seed, "tolerance": tol, "tolerance_source": "caller" if tolerance is not None else "0.2% of the bounding diagonal",
        "input": {"points": int(len(P)), "normals": "given" if cloud.nrm is not None else "estimated (PCA, 16 neighbours)", "normals_oriented": bool(cloud.oriented),
                  "closed_mesh": bool(cloud.closed), "bbox_min": lo.tolist(), "bbox_max": hi.tolist(), "diagonal": diag, "spacing": spacing},
        "state": "observed",
        "planes": [_plane_out(p) for p in planes], "cylinders": [_cyl_out(c) for c in cylinders],
        "unexplained_points": unexplained, "unexplained_fraction": unexplained / len(P),
        "associations": associations, "not_merged": not_merged,
        "candidate": candidate, "unsupported": unsupported, "diagnostics": diags, "limits_hit": limits_hit,
        "seconds": round(time.monotonic() - t0, 4),
        "scope": "Prismatic parts: one footprint (convex, or non-convex with planar walls that meet at corners) extruded between two parallel planes, with cylindrical holes parallel to the extrusion "
                 "and cylindrical bosses standing on a cap with a flat end. Anything else is "
                 "reported as unsupported; equivalent shape is not evidence of the original design history.",
    }
    return report


def _polarity(cylinders: list[dict], P: np.ndarray, N: np.ndarray, cloud: Cloud) -> None:
    for c in cylinders:
        c["covered"] = _coverage(P[c["all"]], c)
        if not cloud.oriented:
            c["polarity"] = "unknown"
            continue
        d = P[c["all"]] - c["point"]
        dp = d - np.outer(d @ c["axis"], c["axis"])
        s = np.einsum("ij,ij->i", N[c["all"]], dp) / np.maximum(np.linalg.norm(dp, axis=1), 1e-300)
        m = float(np.median(s))
        c["polarity"] = "hole" if m < -0.5 else "boss" if m > 0.5 else "unknown"


def _coverage(pts: np.ndarray, c: dict) -> float:
    e1, e2 = _basis(c["axis"])
    d = pts - c["point"]
    ang = np.arctan2(d @ e2, d @ e1)
    bins = np.floor((ang + math.pi) / (2 * math.pi) * 36).astype(int) % 36
    return float(len(np.unique(bins)) / 36.0)


def _plane_out(p: dict) -> dict:
    return {"id": p["id"], "state": "observed", "normal": p["normal"].tolist(), "offset": p["offset"], "support": p["support"], "rms": p["rms"], "max_residual": p["max"],
            "regions": [{k: v for k, v in r.items() if k != "idx"} for r in p["regions"]]}


def _cyl_out(c: dict) -> dict:
    return {"id": c["id"], "state": "observed", "axis": c["axis"].tolist(), "point": c["point"].tolist(), "radius": c["radius"], "support": c["support"], "polarity": c["polarity"],
            "angular_coverage": c["covered"], "rms": c["rms_after"], "rms_unrefined": c["rms_before"], "refinement": {"method": "scipy.optimize.least_squares (bounded)", "nfev": c["nfev"],
            "status": c["status"], "stopped": c["stopped"]}, "regions": [{k: v for k, v in r.items() if k != "idx"} for r in c["regions"]]}


# ------------------------------------------------------------------------------------------------------------------- association
def _associate(planes: list[dict], cylinders: list[dict], tol: float) -> tuple[list[dict], list[dict]]:
    assoc, apart = [], []
    for p in planes:
        if len(p["regions"]) > 1:
            assoc.append({"kind": "coplanar_regions", "of": p["id"], "regions": len(p["regions"]), "basis": f"every region lies within {tol:.4g} of one fitted plane (max residual {p['max']:.3g})",
                          "alternatives": ["separate faces of different features that happen to share a height or datum"],
                          "decision": "grouped as one plane; the candidate only uses it as a datum, never to join features"})
    for c in cylinders:
        regs = sorted(c["regions"], key=lambda r: r["t0"])
        raw: list[list[dict]] = []
        for r in regs:
            if raw and r["t0"] <= max(g["t1"] for g in raw[-1]) + tol:
                raw[-1].append(r)
            else:
                raw.append([r])
        c["groups"] = groups = [{"t0": min(r["t0"] for r in g), "t1": max(r["t1"] for r in g), "regions": len(g), "points": sum(r["points"] for r in g)} for g in raw]
        if len(regs) > len(groups) or any(len(g) > 1 for g in raw):
            assoc.append({"kind": "cylinder_arcs", "of": c["id"], "regions": len(regs), "groups": len(groups), "basis": "same fitted axis and radius, and overlapping axial range",
                          "alternatives": ["two separate bores of equal size cut from the same side"], "decision": "arcs with overlapping axial range are one hole"})
        if len(groups) > 1:
            apart.append({"of": c["id"], "kept_apart": len(groups), "reason": "the same cylinder surface appears in axial ranges that do not overlap (gaps "
                          + ", ".join(f"{groups[i + 1]['t0'] - groups[i]['t1']:.3g}" for i in range(len(groups) - 1)) + "); joining them would assert a bore that was not observed",
                          "alternatives": ["one bore interrupted by a cavity", "separate coaxial blind holes"]})
    return assoc, apart


# ------------------------------------------------------------------------------------------------------------------- hypothesis
def _convex_outline(lines: list, P: np.ndarray, u: np.ndarray, v: np.ndarray, cx: float, cy: float, tol: float) -> tuple[list | None, str | None]:
    """The convex footprint bounded by the outermost side planes, or the reason there is none."""
    if len(lines) < 3:
        return None, f"only {len(lines)} planar side walls found; at least 3 are needed to bound a footprint"
    big = 4.0 * float(np.linalg.norm(P.max(axis=0) - P.min(axis=0))) + 1.0
    poly = [(cx - big, cy - big), (cx + big, cy - big), (cx + big, cy + big), (cx - big, cy + big)]
    for a, b, c, pid in lines:
        out, k = [], len(poly)
        side = [a * x + b * y - c for x, y in poly]
        for m in range(k):
            p, q, sp, sq = poly[m], poly[(m + 1) % k], side[m], side[(m + 1) % k]
            if sp <= 0:
                out.append(p)
            if (sp < 0 < sq) or (sq < 0 < sp):
                t = sp / (sp - sq)
                out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
        poly = out
        if len(poly) < 3:
            return None, "the side planes do not enclose a region together with the centroid (the part is not convex in plan)"
    edges = [math.hypot(poly[(m + 1) % len(poly)][0] - poly[m][0], poly[(m + 1) % len(poly)][1] - poly[m][1]) for m in range(len(poly))]
    if any(abs(x) > big * 0.5 for pt in poly for x in (pt[0] - cx, pt[1] - cy)):
        return None, "the side planes leave the footprint open (not bounded on all sides)"
    if min(edges) < 2 * tol:
        return None, f"a footprint edge is shorter than twice the tolerance ({min(edges):.3g}); a side plane does not contribute an edge"
    ex = 0.0
    for a, b, c, _ in lines:                                                            # every observed point must lie inside the footprint (+ tolerance): otherwise material exists that it would not explain
        ex = max(ex, float(np.max(P @ (a * u + b * v) - c)))
    if ex > 3 * tol:
        return None, f"points lie {ex:.3g} outside the planar side walls (curved or non-convex outline); the footprint would not explain the part"
    return poly, None


def _segments_cross(p1, p2, p3, p4) -> bool:
    def orient(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    d1, d2, d3, d4 = orient(p3, p4, p1), orient(p3, p4, p2), orient(p1, p2, p3), orient(p1, p2, p4)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and all(abs(d) > 0 for d in (d1, d2, d3, d4))


def _wall_outline(sides: list[dict], u: np.ndarray, v: np.ndarray, P: np.ndarray, tol: float, spacing: float) -> tuple[list | None, list[str], str | None]:
    """A footprint that need not be convex, read wall by wall. Every connected patch of a planar side wall is one segment of the outline, with the extent of the points it holds. Two segments
    are neighbours only where their lines cross within the sampling resolution of BOTH segments' ends; the outline is accepted only if every end has exactly one neighbour and the links
    close into one cycle through every wall. A wall that is missing, rounded or doubtful leaves an end without a neighbour and the part is refused - no corner is invented."""
    segs = []
    for p in sides:
        a, b = float(p["normal"] @ u), float(p["normal"] @ v)
        l = math.hypot(a, b)
        a, b, c = a / l, b / l, p["offset"] / l
        for r in p["regions"]:
            q = P[r["idx"]]
            t = -b * (q @ u) + a * (q @ v)
            if float(t.max() - t.min()) < max(2 * tol, 5 * spacing):                         # shorter than a few sample spacings: indistinguishable from a stray patch of noise
                continue
            segs.append({"id": p["id"], "a": a, "b": b, "c": c, "t": (float(t.min()), float(t.max()))})
    if len(segs) < 3:
        return None, [], f"only {len(segs)} wall patches are long enough (5 sample spacings) to be outline edges"
    if len(segs) > 64:
        return None, [], f"{len(segs)} wall patches: more than the 64 an outline is read from"
    ctol = max(4 * tol, 3 * spacing)
    sinp = math.sin(math.radians(PARALLEL_DEG))
    end = lambda s, e: (s["c"] * s["a"] - s["t"][e] * s["b"], s["c"] * s["b"] + s["t"][e] * s["a"])      # noqa: E731
    link: dict[tuple[int, int], tuple[int, int, tuple[float, float]]] = {}
    for i, si in enumerate(segs):
        for e in (0, 1):
            cands = []
            for j, sj in enumerate(segs):
                if j == i:
                    continue
                det = si["a"] * sj["b"] - sj["a"] * si["b"]
                if abs(det) < sinp:
                    continue
                X = ((si["c"] * sj["b"] - sj["c"] * si["b"]) / det, (si["a"] * sj["c"] - sj["a"] * si["c"]) / det)
                di = math.dist(end(si, e), X)
                if di > ctol:
                    continue
                for f in (0, 1):
                    dj = math.dist(end(sj, f), X)
                    if dj <= ctol:
                        cands.append((di + dj, j, f, X))
            if not cands:
                return None, [], f"the end of wall {si['id']} has no neighbouring wall at a corner (a missing, rounded or chamfered corner)"
            cands.sort()
            if len(cands) > 1 and cands[1][0] < 2.0 * cands[0][0] + ctol:
                return None, [], f"the end of wall {si['id']} could meet more than one wall; the corner is ambiguous"
            link[(i, e)] = (cands[0][1], cands[0][2], cands[0][3])
    for (i, e), (j, f, X) in link.items():
        if link.get((j, f), (None,))[0] != i or link[(j, f)][1] != e:
            return None, [], f"the walls {segs[i]['id']} and {segs[j]['id']} do not agree that they meet"
    order, pts, seen = [0], [], {0}
    i, e = 0, 1
    while True:
        j, f, X = link[(i, e)]
        pts.append(X)
        if j == 0:
            break
        if j in seen:
            return None, [], "the walls do not close into one outline"
        seen.add(j)
        order.append(j)
        i, e = j, 1 - f
    if len(seen) != len(segs):
        return None, [], f"the walls form separate outlines ({len(seen)} of {len(segs)} walls in the first)"
    area = 0.5 * sum(pts[k][0] * pts[(k + 1) % len(pts)][1] - pts[(k + 1) % len(pts)][0] * pts[k][1] for k in range(len(pts)))
    if abs(area) < 4 * tol * tol:
        return None, [], "the outline encloses no area"
    if area < 0:
        pts = pts[::-1]
    m = len(pts)
    for i1 in range(m):
        for i2 in range(i1 + 1, m):
            if i2 == i1 + 1 or (i1 == 0 and i2 == m - 1):
                continue
            if _segments_cross(pts[i1], pts[(i1 + 1) % m], pts[i2], pts[(i2 + 1) % m]):
                return None, [], "the outline crosses itself"
    edges = [math.dist(pts[k], pts[(k + 1) % m]) for k in range(m)]
    if min(edges) < 2 * tol:
        return None, [], f"an outline edge is shorter than twice the tolerance ({min(edges):.3g})"
    xy = np.c_[P @ u, P @ v]
    inside = np.zeros(len(xy), bool)
    dmin = np.full(len(xy), np.inf)
    for k in range(m):
        (x1, y1), (x2, y2) = pts[k], pts[(k + 1) % m]
        d = np.array([x2 - x1, y2 - y1])
        tt = np.clip(((xy - [x1, y1]) @ d) / max(d @ d, 1e-30), 0.0, 1.0)
        dmin = np.minimum(dmin, np.linalg.norm(xy - ([x1, y1] + np.outer(tt, d)), axis=1))
        cross = ((y1 > xy[:, 1]) != (y2 > xy[:, 1])) & (xy[:, 0] < (x2 - x1) * (xy[:, 1] - y1) / (y2 - y1 if y2 != y1 else 1e-30) + x1)
        inside ^= cross
    outside = (~inside) & (dmin > 3 * tol)
    if float(outside.mean()) > 0.001:
        return None, [], f"{int(outside.sum())} observed points lie outside this outline by more than 3 tolerances; it would not explain the part"
    return [(float(x), float(y)) for x, y in pts], [segs[k]["id"] for k in order], None


def _unfilled(poly: list, u: np.ndarray, v: np.ndarray, P: np.ndarray, caps: list[dict], cylinders: list[dict], n: np.ndarray, spacing: float, tol: float) -> float:
    """The fraction of the footprint (away from its edge and from holes) where neither cap holds a single observed point: material the footprint claims and the caps do not show. A footprint
    that is only the bounding hull of an L or a U would leave a large share empty; a drilled part leaves only the holes, which are left out."""
    cell = max(4.0 * spacing, 4.0 * tol)
    idx = np.concatenate([r["idx"] for cp in caps for r in cp["regions"]])
    cx, cy = P[idx] @ u, P[idx] @ v
    arr = np.asarray(poly, float)
    lo, hi = arr.min(axis=0), arr.max(axis=0)
    nx, ny = max(1, int(math.ceil((hi[0] - lo[0]) / cell))), max(1, int(math.ceil((hi[1] - lo[1]) / cell)))
    if nx * ny > 4_000_000:
        return 0.0
    occ = np.zeros((nx, ny), bool)
    ix, iy = np.clip(((cx - lo[0]) / cell).astype(int), 0, nx - 1), np.clip(((cy - lo[1]) / cell).astype(int), 0, ny - 1)
    occ[ix, iy] = True
    gx, gy = np.meshgrid(lo[0] + (np.arange(nx) + 0.5) * cell, lo[1] + (np.arange(ny) + 0.5) * cell, indexing="ij")
    xy = np.c_[gx.ravel(), gy.ravel()]
    inside = np.zeros(len(xy), bool)
    dmin = np.full(len(xy), np.inf)
    m = len(arr)
    for k in range(m):
        (x1, y1), (x2, y2) = arr[k], arr[(k + 1) % m]
        d = np.array([x2 - x1, y2 - y1])
        tt = np.clip(((xy - [x1, y1]) @ d) / max(d @ d, 1e-30), 0.0, 1.0)
        dmin = np.minimum(dmin, np.linalg.norm(xy - ([x1, y1] + np.outer(tt, d)), axis=1))
        inside ^= ((y1 > xy[:, 1]) != (y2 > xy[:, 1])) & (xy[:, 0] < (x2 - x1) * (xy[:, 1] - y1) / (y2 - y1 if y2 != y1 else 1e-30) + x1)
    eligible = inside & (dmin > 1.5 * cell)
    for c in cylinders:                                                               # a hole, boss or pocket parallel to the extrusion leaves its circle empty on a cap
        if abs(c["axis"] @ n) >= 0.9:
            q = np.array([float(c["point"] @ u), float(c["point"] @ v)])
            eligible &= np.linalg.norm(xy - q, axis=1) > c["radius"] + 1.5 * cell
    total = int(eligible.sum())
    if total == 0:
        return 0.0
    return float((~occ.ravel()[eligible]).sum()) / total


def _boss(c: dict, par: float, cosp: float, zall: np.ndarray, planes: list[dict], caps: tuple[int, int], P: np.ndarray, n: np.ndarray, u: np.ndarray, v: np.ndarray,
          origin: np.ndarray, h0: float, h1: float, tol: float, reach: float, ident: str) -> tuple[dict | None, str]:
    """A cylindrical boss: material that stands on a cap, parallel to the extrusion, ending in a flat plane parallel to the caps. All three must be observed - the round wall, the cap it
    stands on (its foot is where the wall starts) and the flat end - or the boss is not read, and the reason says which is missing."""
    if par < cosp:
        return None, f"an outward cylinder {math.degrees(math.acos(min(1.0, par))):.2f} degrees off the extrusion axis (an oblique boss); not modelled"
    if c["covered"] < 0.25:
        return None, f"only {c['covered'] * 100:.0f}% of the circumference was observed; the radius is not determined well enough to create a boss"
    z0, z1 = float(zall.min()), float(zall.max())
    if z0 >= h1 - reach and z1 > h1 + reach:
        side, foot, far = "top", h1, z1
    elif z1 <= h0 + reach and z0 < h0 - reach:
        side, foot, far = "bottom", h0, z0
    else:
        return None, "an outward cylinder that does not stand on a cap (a round outer wall, a pillar inside the part's height); outside the prism-with-holes model"
    ax = c["axis"] if c["axis"] @ n > 0 else -c["axis"]
    cc = c["point"] + ((h0 - c["point"] @ n) / (ax @ n)) * ax
    best = None
    for k, p in enumerate(planes):                                                      # bosses of (nearly) equal height share one end plane: each connected region of it is tried on its own
        if k in caps or abs(p["normal"] @ n) < cosp:
            continue
        for r in p["regions"]:
            q = P[r["idx"]]
            zp = float((q @ n).mean())
            if abs(zp - far) > reach or len(q) < 5:
                continue
            dq = q - cc
            inside = float((np.linalg.norm(dq - np.outer(dq @ ax, ax), axis=1) <= c["radius"] + 2 * tol + reach).mean())
            if inside >= 0.9 and (best is None or len(q) > best[2]):
                best = (p["id"], zp, len(q))
    if best is None:
        return None, "the boss has no flat end plane parallel to the caps and inside its circle (a domed, chamfered or unobserved end); its height is not determined"
    height = best[1] - foot if side == "top" else foot - best[1]
    if height <= 2 * tol:
        return None, f"the boss would stand only {height:.3g} above the cap, within twice the tolerance"
    x, y = float((cc - origin) @ u), float((cc - origin) @ v)
    H = h1 - h0
    return {"id": ident, "from_cylinder": c["id"], "kind": "boss", "from": side, "center": [x, y], "radius": c["radius"], "height": float(height),
            "axial_range": [H, H + float(height)] if side == "top" else [-float(height), 0.0],
            "evidence": {"support": int(c["support"]), "rms": c["rms_after"], "coverage": c["covered"], "end_plane": best[0], "end_plane_points": int(best[2]), "polarity": c["polarity"],
                         "foot_tolerance": reach}}, ""


def _hypothesise(planes: list[dict], cylinders: list[dict], P: np.ndarray, tol: float, unit: str, cloud: Cloud, spacing: float) -> tuple[dict | None, list[dict]]:
    unsupported: list[dict] = []
    cosp = math.cos(math.radians(PARALLEL_DEG))
    best = None
    for i in range(len(planes)):
        for j in range(i + 1, len(planes)):
            ni, nj = planes[i]["normal"], planes[j]["normal"]
            if abs(ni @ nj) < cosp:
                continue
            nj_al = nj if ni @ nj > 0 else -nj
            dj = planes[j]["offset"] if ni @ nj > 0 else -planes[j]["offset"]
            gap = abs(dj - planes[i]["offset"])
            if gap < 5 * tol:
                continue
            along = sum(c["support"] for c in cylinders if abs(c["axis"] @ ni) >= cosp)         # a prism can be read as extruded along any of its axes: prefer the one the holes run along
            score = (along, min(planes[i]["support"], planes[j]["support"]))
            if best is None or score > best[0]:
                best = (score, i, j)
    if best is None:
        unsupported.append({"what": "extrusion", "reason": "no two parallel, separated planes were found, so there is no extrusion axis to hypothesise"})
        return None, unsupported
    _, i, j = best
    n = planes[i]["normal"]
    lo_i, hi_i = sorted((i, j), key=lambda k: (P[planes[k]["regions"][0]["idx"]] @ n).mean())
    h0, h1 = float((P[np.concatenate([r["idx"] for r in planes[lo_i]["regions"]])] @ n).mean()), float((P[np.concatenate([r["idx"] for r in planes[hi_i]["regions"]])] @ n).mean())
    H = h1 - h0
    u, v = _basis(n)
    if np.cross(u, v) @ n < 0:
        v = -v
    centroid = P.mean(axis=0)
    cx, cy = float(centroid @ u), float(centroid @ v)
    sides = [p for k, p in enumerate(planes) if k not in (i, j) and abs(p["normal"] @ n) < math.sin(math.radians(PARALLEL_DEG))]
    lines = []
    for p in sides:
        a, b = float(p["normal"] @ u), float(p["normal"] @ v)
        l = math.hypot(a, b)
        a, b, c = a / l, b / l, p["offset"] / l                                    # a x + b y = c on the cap plane (n . origin terms vanish: side normals are perpendicular to n)
        if a * cx + b * cy > c:                                                     # the centroid is inside a convex footprint: orient every line so that it is
            a, b, c = -a, -b, -c
        lines.append((a, b, c, p["id"]))
    outer: list[tuple[float, float, float, str]] = []                                  # of parallel side planes only the outermost bounds the part; the others are interior (a slot wall, a tangent strip)
    for ln in sorted(lines, key=lambda q: -q[2]):
        if not any(a * ln[0] + b * ln[1] > math.cos(math.radians(PARALLEL_DEG)) for a, b, _, _ in outer):
            outer.append(ln)
    lines = outer
    outline_method = "convex: the outermost side planes bound it"
    caps = [planes[lo_i], planes[hi_i]]
    reasons: list[str] = []
    poly, reason = _convex_outline(lines, P, u, v, cx, cy, tol)
    if poly is not None:
        gap = _unfilled(poly, u, v, P, caps, cylinders, n, spacing, tol)
        if gap > FILL_GAP:                                                              # the convex hull of an L or U: its walls are all there, the material is not
            reasons.append(f"the convex footprint is {gap * 100:.0f}% empty on both caps (away from holes), so the part is not convex in plan")
            poly = None
    elif reason:
        reasons.append(reason)
    if poly is None:                                                                    # not a convex footprint: read the outline wall by wall (L, T, U shapes, notches)
        poly2, used, reason2 = _wall_outline(sides, u, v, P, tol, spacing)
        if poly2 is not None:
            gap = _unfilled(poly2, u, v, P, caps, cylinders, n, spacing, tol)
            if gap > FILL_GAP:
                reason2, poly2 = f"the outline read from the walls is {gap * 100:.0f}% empty on both caps (away from holes)", None
        if poly2 is None:
            reasons.append(f"reading the walls one by one failed too: {reason2}")
            unsupported.append({"what": "footprint", "reason": "; ".join(reasons)})
            return None, unsupported
        poly, lines = poly2, [(0.0, 0.0, 0.0, pid) for pid in used]
        outline_method = "walls: every wall patch is an edge, joined to its neighbours at corners"
    # origin on the lower cap plane at the footprint centroid
    cu = sum(p[0] for p in poly) / len(poly)
    cv = sum(p[1] for p in poly) / len(poly)
    origin = u * cu + v * cv + n * h0
    outline = [[float((p[0] - cu)), float((p[1] - cv))] for p in poly]
    holes = []
    bosses: list[dict] = []
    reach = max(2 * tol, 3 * spacing)                                                  # how far a feature may stray from a cap plane and still be said to start or end on it
    for c in cylinders:
        par = abs(c["axis"] @ n)
        zall = P[np.concatenate([r["idx"] for r in c["regions"]])] @ n
        beyond = float(zall.max()) > h1 + reach or float(zall.min()) < h0 - reach
        if c["polarity"] == "boss" or (c["polarity"] == "unknown" and beyond):         # outward: material stands on a cap (a hole cannot leave the part)
            boss, why = _boss(c, par, cosp, zall, planes, (lo_i, hi_i), P, n, u, v, origin, h0, h1, tol, reach, f"boss{len(bosses) + 1}")
            if boss is None:
                unsupported.append({"what": c["id"], "reason": why})
            else:
                bosses.append(boss)
            continue
        if beyond:
            unsupported.append({"what": c["id"], "reason": "a bore whose wall continues beyond the cap planes cannot be a drilled hole of this prism"})
            continue
        if par < cosp:
            unsupported.append({"what": c["id"], "reason": f"a hole axis {math.degrees(math.acos(min(1.0, par))):.2f} degrees off the extrusion axis (oblique hole); not modelled"})
            continue
        if c["covered"] < 0.25:
            unsupported.append({"what": c["id"], "reason": f"only {c['covered'] * 100:.0f}% of the circumference was observed; the radius is not determined well enough to create a hole"})
            continue
        ax = c["axis"] if c["axis"] @ n > 0 else -c["axis"]
        for gi, g in enumerate(c.get("groups") or []):
            pts_idx = np.concatenate([r["idx"] for r in c["regions"] if r["t0"] >= g["t0"] - 1e-9 and r["t1"] <= g["t1"] + 1e-9])
            z = P[pts_idx] @ n
            z0, z1 = float(z.min()), float(z.max())
            cc = c["point"] + ((h0 - c["point"] @ n) / (ax @ n)) * ax                 # the axis at the lower cap plane
            x, y = float((cc - origin) @ u), float((cc - origin) @ v)
            endtol = max(2 * tol, 3 * spacing)                                          # the wall's ends are only known to the sampling resolution (and normals near an edge are poor)
            top, bot = z1 >= h1 - endtol, z0 <= h0 + endtol
            floor = None
            if not (top and bot):                                                     # a blind hole's end: everything observed inside its circle can only be its floor
                want = z0 if top else z1
                dq = P - cc
                inside = np.linalg.norm(dq - np.outer(dq @ ax, ax), axis=1) < 0.9 * c["radius"]
                zz = P @ n
                sel = inside & (zz > h0 + tol) & (zz < h1 - tol) & (np.abs(zz - want) < max(3 * endtol, 0.2 * H))
                if int(sel.sum()) >= 5 and float(np.ptp(zz[sel])) <= 2 * tol + 2 * endtol:
                    floor = ("floor points", float(np.median(zz[sel])), int(sel.sum()))
            basis = "oriented normals" if c["polarity"] == "hole" else None
            if c["polarity"] == "unknown":                                                  # unoriented normals: decide by the prism hypothesis, and only if the evidence is clear
                capnames = ([planes[hi_i]] if top else []) + ([planes[lo_i]] if bot else [])
                expected = math.pi * (0.8 * c["radius"]) ** 2 / max(spacing, 1e-12) ** 2
                if not capnames or expected < 20:
                    unsupported.append({"what": c["id"], "reason": "the normals are not oriented and the cap is too sparsely sampled to tell a hole from a boss; supply oriented normals or a closed mesh"})
                    continue
                inside = 0
                for cp in capnames:
                    q = P[np.concatenate([r["idx"] for r in cp["regions"]])]
                    dq = q - cc
                    inside += int((np.linalg.norm(dq - np.outer(dq @ ax, ax), axis=1) < 0.8 * c["radius"]).sum())
                if inside > 1:
                    unsupported.append({"what": c["id"], "reason": f"the normals are not oriented and {inside} cap points lie inside its circle, so it is not shown to be a hole"})
                    continue
                basis = "prism hypothesis: the cap it opens through has no material inside its circle (unoriented normals)"
            if top and bot:
                kind, frm, depth = "through", "top", H
                z0, z1 = h0, h1
            elif top:
                z0 = floor[1] if floor else z0
                kind, frm, depth, z1 = "blind", "top", h1 - z0, h1
            elif bot:
                z1 = floor[1] if floor else z1
                kind, frm, depth, z0 = "blind", "bottom", z1 - h0, h0
            else:
                unsupported.append({"what": c["id"], "reason": "the bore starts and ends inside the material (an internal cavity), which a drilled hole cannot make"})
                continue
            holes.append({"id": f"hole{len(holes) + 1}", "from_cylinder": c["id"], "kind": kind, "from": frm, "center": [x, y], "radius": c["radius"], "depth": float(depth),
                          "axial_range": [z0 - h0, z1 - h0], "evidence": {"support": g["points"], "regions": g["regions"], "rms": c["rms_after"], "coverage": c["covered"],
                                                                                         "floor_observed": ({"points": floor[2], "at": floor[1]} if floor else None), "polarity_basis": basis, "end_tolerance": endtol}})
    cand = {"state": "candidate", "unit": unit, "kind": "prism_with_holes",
            "frame": {"origin": origin.tolist(), "u": u.tolist(), "v": v.tolist(), "n": n.tolist()},
            "base": {"outline": outline, "height": float(H), "outline_method": outline_method, "side_planes": [x[3] for x in lines], "cap_planes": [planes[lo_i]["id"], planes[hi_i]["id"]]},
            "holes": holes, "bosses": bosses, "closed_input": bool(cloud.closed)}
    return cand, unsupported


# ------------------------------------------------------------------------------------------------------------------- metrics
def sample_surface(vertices: np.ndarray, triangles: np.ndarray, count: int, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    a, b, c = vertices[triangles[:, 0]], vertices[triangles[:, 1]], vertices[triangles[:, 2]]
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2.0
    pick = rng.choice(len(triangles), size=count, p=area / area.sum())
    r1, r2 = np.sqrt(rng.random(count)), rng.random(count)
    return (1 - r1)[:, None] * a[pick] + (r1 * (1 - r2))[:, None] * b[pick] + (r1 * r2)[:, None] * c[pick]


def distances(a: np.ndarray, b: np.ndarray) -> dict[str, float]:
    """Mean symmetric Chamfer distance, its 95th percentile and the sampled Hausdorff distance between two point sets (same unit)."""
    from scipy.spatial import cKDTree
    d_ab, d_ba = cKDTree(b).query(a)[0], cKDTree(a).query(b)[0]
    return {"chamfer": float((d_ab.mean() + d_ba.mean()) / 2.0), "hausdorff": float(max(d_ab.max(), d_ba.max())), "chamfer_p95": float(max(np.percentile(d_ab, 95), np.percentile(d_ba, 95)))}


def compare(vertices: np.ndarray, triangles: np.ndarray, ref: "Cloud", *, tolerance: float, dense: int = 400_000, probe: int = 60_000, seed: int = 1) -> dict[str, float]:
    """Distances between a rebuilt surface and the input. Each direction is measured against a *dense* sampling of the other surface (400,000 points), so the sampling error stays far below the
    tolerance; where the input is only a point cloud its own sampling is the floor, reported as ``resolution_floor`` (mean nearest-neighbour distance of the input)."""
    from scipy.spatial import cKDTree
    cand_dense = sample_surface(vertices, triangles, dense, seed)
    cand_probe = cand_dense[:probe]
    if ref.vertices is not None and ref.faces is not None:
        ref_dense = sample_surface(ref.vertices, ref.faces, dense, seed + 1)
        ref_probe, ref_tree = ref_dense[:probe], cKDTree(ref_dense)
    else:
        ref_probe, ref_tree = ref.pts, cKDTree(ref.pts)
    d_ab = ref_tree.query(cand_probe)[0]
    d_ba = cKDTree(cand_dense).query(ref_probe)[0]
    floor = float(np.mean(cKDTree(ref.pts).query(ref.pts, k=2)[0][:, 1]) / 2.0) if ref.vertices is None else float(np.mean(ref_tree.query(ref_probe[:5000], k=2)[0][:, 1]) / 2.0)
    allowance = 2.0 * floor if ref.vertices is None else 0.0                    # a point cloud cannot resolve distances below its own spacing; a dense mesh sampling can
    reach = max(3 * tolerance, 4.0 * allowance)
    return {"chamfer": float((d_ab.mean() + d_ba.mean()) / 2.0), "hausdorff": float(max(d_ab.max(), d_ba.max())), "chamfer_p95": float(max(np.percentile(d_ab, 95), np.percentile(d_ba, 95))),
            "resolution_floor": floor, "sampling_allowance": allowance, "reach": reach, "input_unexplained": float((d_ba > 3 * tolerance).mean()), "rebuilt_unsupported": float((d_ab > reach).mean()),
            "directional_hausdorff_input": float(d_ba.max()), "directional_hausdorff_rebuilt": float(d_ab.max())}


def iou(v1: np.ndarray, t1: np.ndarray, v2: np.ndarray, t2: np.ndarray) -> float | None:
    """Volume IoU of two closed triangle meshes, by exact Boolean (trimesh + manifold3d). None when either is not a closed solid or the backend is missing."""
    try:
        import trimesh
        def solid(v, t):                                                          # corners are only welded when the mesh needs it: welding a good solid can fold its smallest triangles
            m = trimesh.Trimesh(v, t, process=False)
            return m if m.is_watertight else trimesh.Trimesh(v, t, process=True)
        a, b = solid(v1, t1), solid(v2, t2)
        if not (a.is_watertight and b.is_watertight):
            return None
        inter = trimesh.boolean.intersection([a, b], engine="manifold")
        vi = abs(float(inter.volume)) if len(inter.faces) else 0.0
        va, vb = abs(float(a.volume)), abs(float(b.volume))
        return vi / (va + vb - vi) if va + vb - vi > 0 else None
    except Exception:
        return None


def hole_world(candidate: dict, hole: dict) -> dict[str, Any]:
    """A candidate hole in the input's own coordinates: a point on its axis at the lower cap, the axis direction, and its axial range measured along that direction."""
    f = candidate["frame"]
    o, u, v, n = (np.asarray(f[k], dtype=float) for k in ("origin", "u", "v", "n"))
    p = o + hole["center"][0] * u + hole["center"][1] * v
    h0 = float(o @ n)
    return {"point": p, "axis": n, "radius": hole["radius"], "range": [h0 + hole["axial_range"][0], h0 + hole["axial_range"][1]], "kind": hole["kind"]}


def score_bosses(candidate: dict | None, truth: list[dict], tol: float) -> dict[str, Any]:
    """The same scoring as :func:`score_features`, for bosses: a candidate boss matches a truth boss when the radii, axes and axial ranges (so the height above the cap) agree."""
    return score_features({**(candidate or {}), "holes": (candidate or {}).get("bosses") or []} if candidate else None, truth, tol)


def score_features(candidate: dict | None, truth: list[dict], tol: float) -> dict[str, Any]:
    """Feature-level scoring against known truth, each number reported on its own. ``truth`` is a list of holes in the input's coordinates:
    ``{"point": [x, y, z] on the axis, "axis": [..], "radius", "range": [a, b]}`` (the hole's extent along the axis, measured from ``point``).

    A candidate hole *matches* a truth hole when the radii agree within ``tol``, the axes coincide within ``2 tol`` and the axial ranges agree within ``2 tol``. Recall is the share of truth
    holes matched; precision the share of candidate holes that match. Fragmentation counts the extra candidate holes that overlap one truth hole; a false merge is a candidate hole that
    overlaps two or more truth holes (it asserts one bore where the truth has several)."""
    got = [hole_world(candidate, h) for h in (candidate or {}).get("holes") or []]
    want = []
    for t in truth:
        pt, ax = np.asarray(t["point"], float), _unit(np.asarray(t["axis"], float))
        want.append({"point": pt, "axis": ax, "radius": float(t["radius"]), "range": [float(pt @ ax) + float(t["range"][0]), float(pt @ ax) + float(t["range"][1])]})

    def same_axis(g: dict, w: dict) -> bool:
        if abs(abs(g["axis"] @ w["axis"]) - 1.0) > 1e-3:
            return False
        d = w["point"] - g["point"]
        return float(np.linalg.norm(d - (d @ g["axis"]) * g["axis"])) <= 2 * tol and abs(g["radius"] - w["radius"]) <= tol

    def rng(w: dict, g: dict) -> tuple[float, float]:
        a, b = w["range"]
        return (a, b) if w["axis"] @ g["axis"] > 0 else (-b, -a)

    def overlap(g: dict, w: dict) -> bool:
        a, b = rng(w, g)
        return min(g["range"][1], b) - max(g["range"][0], a) > tol

    def exact(g: dict, w: dict) -> bool:
        a, b = rng(w, g)
        return abs(g["range"][0] - a) <= 2 * tol and abs(g["range"][1] - b) <= 2 * tol

    hit = [[wi for wi, w in enumerate(want) if same_axis(g, w) and overlap(g, w)] for g in got]
    ex = [[wi for wi in hits if exact(got[gi], want[wi])] for gi, hits in enumerate(hit)]
    matched_truth = {wi for e in ex for wi in e}
    frag = sum(max(0, sum(1 for hits in hit if wi in hits) - 1) for wi in range(len(want)))
    return {"truth_features": len(want), "recovered_features": len(got), "recall": len(matched_truth) / len(want) if want else 1.0,
            "precision": sum(1 for e in ex if e) / len(got) if got else (1.0 if not want else 0.0),
            "fragmentation": frag, "false_merges": sum(1 for hits in hit if len(hits) > 1)}
