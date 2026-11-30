"""3D constraints and dimensions between objects.

A *constraint* relates anchors (points) and axes of objects; a *dimension* is a constraint that carries a number (a distance or an angle, a literal or a
formula) and may be **driving** (the solver moves objects to meet it) or **reference** (it only reports the measured value, optionally checked against an
``expect`` value). Each constraint names the object it may move (``move``); everything else stays where it is. The solver is a damped least-squares
(minimum-motion) Gauss-Newton on the movable objects' position and rotation, so under-constrained objects move as little as possible, and a set of
constraints that cannot all be met is *reported with the constraints that fail*, never silently approximated: the edit that caused it is refused.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Sequence

from . import xform as X
from .errors import ModellerError, ModellerNotFound
from .model import Model, finite

AXES = {"x": 0, "y": 1, "z": 2}
TOL = 1e-7                                        # of one metre, after the residuals are scaled to metres
MAX_ITER = 60
MAX_MOVABLE = 200

# kind -> what it takes. "value": the type of its number (None: no number). "anchors": anchor slots; "axes": axis slots.
KINDS: dict[str, dict[str, Any]] = {
    "coincident":    {"label": "Coincident points", "anchors": ("a", "b"), "axes": (), "value": None, "equations": 3},
    "distance":      {"label": "Distance between points", "anchors": ("a", "b"), "axes": (), "value": "length", "equations": 1, "dimension": True},
    "axis_distance": {"label": "Distance along an axis", "anchors": ("a", "b"), "axes": (), "value": "length", "equations": 1, "dimension": True, "needs_axis": True},
    "align":         {"label": "Align along an axis", "anchors": ("a", "b"), "axes": (), "value": "length", "equations": 1, "needs_axis": True, "optional_value": True},
    "symmetric":     {"label": "Symmetric about a plane", "anchors": ("a", "b"), "axes": (), "value": "length", "equations": 3, "needs_axis": True, "optional_value": True},
    "on_plane":      {"label": "Point on a plane", "anchors": ("a",), "axes": ("u",), "value": "length", "equations": 1, "optional_value": True},
    "parallel":      {"label": "Parallel axes", "anchors": (), "axes": ("u", "v"), "value": None, "equations": 3},
    "perpendicular": {"label": "Perpendicular axes", "anchors": (), "axes": ("u", "v"), "value": None, "equations": 1},
    "angle":         {"label": "Angle between axes", "anchors": (), "axes": ("u", "v"), "value": "angle", "equations": 1, "dimension": True},   # signed, about a world axis (default z)
    "size":          {"label": "Size of an object along an axis", "anchors": (), "axes": (), "value": "length", "equations": 0, "dimension": True, "measure_only": True, "needs_axis": True},
}
DIM_KINDS = tuple(k for k, v in KINDS.items() if v.get("dimension"))
UNIT_PER_METRE = {"mm": 1000.0, "cm": 100.0, "m": 1.0, "in": 39.37007874015748, "ft": 3.280839895013123}


def value_type(kind: str) -> str | None:
    return KINDS[kind]["value"] if kind in KINDS else None


# ------------------------------------------------------------------------------------------------------------------ geometry
class Frame:
    """What anchors and axes are read from: the model's objects (with trial transforms) and the evaluated bodies."""

    def __init__(self, model: Model, state: Any, trial: dict[str, dict] | None = None) -> None:
        self.model, self.state = model, state
        self.objs = model.d["objects"]
        self.trial = trial or {}
        self._world: dict[str, Any] = {}
        self._bbox: dict[str, tuple | None] = {}

    def world(self, oid: str):
        if oid not in self._world:
            chain, cur = [], oid
            while cur is not None:
                chain.append(cur)
                cur = self.objs[cur]["parent"]
            M = X.identity()
            for o in reversed(chain):
                t = self.trial.get(o) or self.objs[o]["transform"]
                M = X.matmul(M, X.from_trs(t["pos"], t["rot"], t["scale"]))
            self._world[oid] = M
        return self._world[oid]

    def bbox(self, oid: str):
        if oid not in self._bbox:
            lo = [math.inf] * 3
            hi = [-math.inf] * 3
            for bid in self.objs[oid]["bodies"]:
                res = self.state.bodies.get(bid)
                b = res.mesh.bounds() if res is not None and res.mesh is not None else None
                if b:
                    lo = [min(lo[i], b[0][i]) for i in range(3)]
                    hi = [max(hi[i], b[1][i]) for i in range(3)]
            self._bbox[oid] = (lo, hi) if lo[0] != math.inf else None
        return self._bbox[oid]

    def local_point(self, spec: dict) -> tuple[float, float, float]:
        oid = spec["object"]
        pt = spec.get("point", "origin")
        if pt == "origin":
            p = (0.0, 0.0, 0.0)
        elif pt in ("min", "max", "center"):
            bb = self.bbox(oid)
            if bb is None:
                raise ModellerError("%s has no geometry, so it has no %s corner to anchor to" % (self.objs[oid]["name"], pt), details={"object": oid})
            p = tuple(bb[0][i] if pt == "min" else bb[1][i] if pt == "max" else (bb[0][i] + bb[1][i]) / 2 for i in range(3))
        elif isinstance(pt, dict) and "ref" in pt:
            from . import topo
            ref = self.model.d["references"].get(pt["ref"])
            if ref is None or ref["body"] not in self.objs[oid]["bodies"]:
                raise ModellerError("the reference %s is not on %s" % (pt["ref"], self.objs[oid]["name"]), details={"reference": pt["ref"]})
            p = topo.position(self.model, self.state, pt["ref"])
        elif isinstance(pt, dict) and "vertex" in pt:
            bid, vid = pt["vertex"]
            if bid not in self.objs[oid]["bodies"]:
                raise ModellerError("body %s is not part of %s" % (bid, self.objs[oid]["name"]), details={"body": bid})
            res = self.state.bodies.get(bid)
            if res is None or vid not in res.mesh.v:
                raise ModellerError("vertex %s of body %s no longer exists" % (vid, bid), details={"body": bid, "vertex": vid})
            p = tuple(res.mesh.v[vid])
        else:
            raise ModellerError("an anchor point is 'origin', 'min', 'max', 'center' or {\"vertex\": [body, vertex]}")
        off = spec.get("offset")
        return tuple(p[i] + (off[i] if off else 0.0) for i in range(3))                    # type: ignore[return-value]

    def point(self, spec: dict) -> tuple[float, float, float]:
        return X.apply(self.world(spec["object"]), self.local_point(spec))

    def axis(self, spec: dict) -> tuple[float, float, float]:
        M = self.world(spec["object"])
        i = AXES[spec["axis"]]
        v = (M[0][i], M[1][i], M[2][i])
        n = math.sqrt(sum(c * c for c in v))
        return (v[0] / n, v[1] / n, v[2] / n)


def _signed_angle(u, v, about: str) -> float:
    """The angle from ``u`` to ``v`` turning about the world axis ``about`` (positive anticlockwise seen from above it), in radians."""
    n = [0.0, 0.0, 0.0]
    n[AXES[about]] = 1.0
    c = _cross(u, v)
    return math.atan2(_dot(c, n), _dot(u, v))


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


# --------------------------------------------------------------------------------------------------------------- validation
def check_spec(model: Model, rec: dict, *, dimension: bool) -> None:
    kind = rec.get("kind")
    spec = KINDS.get(kind)
    if spec is None:
        raise ModellerError("unknown constraint %r" % kind, details={"known": sorted(KINDS)})
    if dimension and not spec.get("dimension"):
        raise ModellerError("%s cannot be a dimension (dimensions are: %s)" % (spec["label"], ", ".join(DIM_KINDS)))
    objs = model.d["objects"]
    for slot in spec["anchors"]:
        a = rec.get(slot)
        if not isinstance(a, dict) or a.get("object") not in objs:
            raise ModellerError("%s needs an anchor '%s' on an existing object ({\"object\": id, \"point\": ...})" % (spec["label"], slot))
        pt = a.get("point", "origin")
        if pt not in ("origin", "min", "max", "center") and not (isinstance(pt, dict) and ("vertex" in pt or "ref" in pt)):
            raise ModellerError("anchor '%s': point must be origin, min, max, center, {\"vertex\": [body, vertex]} or {\"ref\": reference}" % slot)
    for slot in spec["axes"]:
        a = rec.get(slot)
        if kind == "on_plane" and slot == "u":
            if not isinstance(a, dict) or a.get("axis") not in AXES:
                raise ModellerError("on_plane needs the plane's normal 'u' as an object axis ({\"object\": id, \"axis\": x|y|z}) ")
            if a.get("object") not in objs:
                raise ModellerError("the plane's object %s does not exist" % a.get("object"))
            continue
        if not isinstance(a, dict) or a.get("object") not in objs or a.get("axis") not in AXES:
            raise ModellerError("%s needs an axis '%s' ({\"object\": id, \"axis\": x|y|z})" % (spec["label"], slot))
    if spec.get("needs_axis") and rec.get("axis") not in AXES:
        raise ModellerError("%s needs an axis (x, y or z)" % spec["label"])
    if kind == "angle" and rec.get("axis", "z") not in AXES:
        raise ModellerError("an angle is measured about the world axis x, y or z")
    if kind == "size" and rec.get("object") not in objs:
        raise ModellerError("size needs an object")
    if kind == "size":
        return
    if not spec.get("measure_only"):
        mv = rec.get("move")
        if mv is not None and mv not in objs:
            raise ModellerError("the object to move, %s, does not exist" % mv)


def refs(rec: dict) -> set[str]:
    out = set()
    for k in ("a", "b", "u", "v"):
        if isinstance(rec.get(k), dict) and rec[k].get("object"):
            out.add(rec[k]["object"])
    if rec.get("object"):
        out.add(rec["object"])
    if rec.get("move"):
        out.add(rec["move"])
    return out


# ----------------------------------------------------------------------------------------------------------------- equations
def _target(rec: dict, ev) -> float | None:
    a = rec.get("args") or {}
    v = a.get("value")
    if v is None:
        return None
    if isinstance(v, dict):
        return float(ev.args[(rec["id"], "value")])
    return float(v)


def residuals(rec: dict, F: Frame, value: float | None, unit_scale: float) -> list[float]:
    """Residuals of one constraint in metres (angles are scaled by one metre per radian), so every equation is comparable."""
    k = rec["kind"]
    to_m = 1.0 / unit_scale
    if k in ("coincident", "distance", "axis_distance", "align", "symmetric"):
        A, B = F.point(rec["a"]), F.point(rec["b"])
        if k == "coincident":
            return [(A[i] - B[i]) * to_m for i in range(3)]
        if k == "distance":
            return [(math.dist(A, B) - (value or 0.0)) * to_m]
        i = AXES[rec["axis"]]
        if k == "axis_distance":
            return [((B[i] - A[i]) - (value or 0.0)) * to_m]
        if k == "align":
            return [((A[i] - B[i]) - (value or 0.0)) * to_m]
        out = [((A[i] + B[i]) / 2 - (value or 0.0)) * to_m]
        out += [(A[j] - B[j]) * to_m for j in range(3) if j != i]
        return out
    if k == "on_plane":
        n = F.axis(rec["u"])
        origin = X.apply(F.world(rec["u"]["object"]), (0.0, 0.0, 0.0))
        return [(_dot(tuple(F.point(rec["a"])[i] - origin[i] for i in range(3)), n) - (value or 0.0)) * to_m]
    if k in ("parallel", "perpendicular", "angle"):
        u, v = F.axis(rec["u"]), F.axis(rec["v"])
        if k == "parallel":
            c = _cross(u, v)
            return [c[0], c[1], c[2]]
        if k == "perpendicular":
            return [_dot(u, v)]
        d = _signed_angle(u, v, rec.get("axis", "z")) - math.radians(value or 0.0)
        return [math.atan2(math.sin(d), math.cos(d))]                       # the shortest way round, and smooth through zero
    return []


def measure(rec: dict, F: Frame) -> float | None:
    """The current value of a dimension, in model units (degrees for an angle)."""
    k = rec["kind"]
    if k == "distance":
        return math.dist(F.point(rec["a"]), F.point(rec["b"]))
    if k == "axis_distance":
        i = AXES[rec["axis"]]
        return F.point(rec["b"])[i] - F.point(rec["a"])[i]
    if k == "angle":
        return math.degrees(_signed_angle(F.axis(rec["u"]), F.axis(rec["v"]), rec.get("axis", "z")))
    if k == "size":
        bb = F.bbox(rec["object"])
        if bb is None:
            return None
        i = AXES[rec["axis"]]
        return (bb[1][i] - bb[0][i]) * math.sqrt(sum(F.world(rec["object"])[r][i] ** 2 for r in range(3)))
    if k == "align":
        i = AXES[rec["axis"]]
        return F.point(rec["a"])[i] - F.point(rec["b"])[i]
    return None


# --------------------------------------------------------------------------------------------------------------- linear algebra
def _solve_spd(A: list[list[float]], b: list[float]) -> list[float]:
    """Solve A x = b for a symmetric positive-definite A by Gaussian elimination with partial pivoting (sizes here are small)."""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-300:
            raise ModellerError("the constraint system is singular")
        M[c], M[p] = M[p], M[c]
        for r in range(c + 1, n):
            f = M[r][c] / M[c][c]
            if f:
                for k in range(c, n + 1):
                    M[r][k] -= f * M[c][k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (M[r][n] - sum(M[r][k] * x[k] for k in range(r + 1, n))) / M[r][r]
    return x


def rank(J: list[list[float]], tol: float = 1e-6) -> int:
    M = [row[:] for row in J]
    r = 0
    cols = len(M[0]) if M else 0
    for c in range(cols):
        p = max(range(r, len(M)), key=lambda i: abs(M[i][c]), default=None)
        if p is None or abs(M[p][c]) < tol:
            continue
        M[r], M[p] = M[p], M[r]
        for i in range(r + 1, len(M)):
            f = M[i][c] / M[r][c]
            for k in range(c, cols):
                M[i][k] -= f * M[r][k]
        r += 1
        if r == len(M):
            break
    return r


# --------------------------------------------------------------------------------------------------------------------- solver
def _active(model: Model, ev) -> list[dict]:
    """Enabled constraints and driving dimensions, as equation records with their numeric target resolved."""
    out = []
    for rec in list(model.d["constraints"].values()) + [d for d in model.d["dimensions"].values() if d.get("driving")]:
        if not rec.get("enabled", True) or KINDS[rec["kind"]].get("measure_only"):
            continue
        out.append(rec)
    return out


ROTATING = ("parallel", "perpendicular", "angle")


def _dofs(active: list[dict], movable: list[str]) -> list[tuple[str, int]]:
    """The unknowns: every movable object may translate (3); it may also rotate (3) only if a constraint that moves it is about direction, or asks for it
    (``"rotate": true``). A distance never turns an object."""
    turn = {rec["_move"] for rec in active if rec["kind"] in ROTATING or rec.get("rotate")}
    return [(oid, k) for oid in movable for k in range(6 if oid in turn else 3)]


def _trial(x: Sequence[float], dofs: list[tuple[str, int]], base: dict, scale: float) -> dict[str, dict]:
    """Transforms for the trial vector ``x``: position steps in metres, rotation steps in radians (so every unknown is of order one)."""
    trial = {oid: {k: list(v) for k, v in t.items()} for oid, t in base.items()}
    for step, (oid, k) in zip(x, dofs):
        if k < 3:
            trial[oid]["pos"][k] += step * scale
        else:
            trial[oid]["rot"][k - 3] += math.degrees(step)
    for oid, t in trial.items():
        t["rot"] = [((v + 180.0) % 360.0) - 180.0 if abs(v) > 180.0 else v for v in t["rot"]]        # whole turns are not meaningful: keep angles in (-180, 180]
    return trial


def solve(model: Model, state: Any, ev, *, dry: bool = False) -> dict[str, Any]:
    """Move objects so every enabled constraint and driving dimension is met. Mutates the transforms in ``model`` unless ``dry``. Raises ``ModellerError`` naming the
    constraints that cannot be met. Returns what moved."""
    active = _active(model, ev)
    d = model.d
    if not active:
        return {"moved": {}, "iterations": 0, "residual": 0.0, "dof": None}
    scale = UNIT_PER_METRE[model.unit]
    fixed = {oid for oid, o in d["objects"].items() if (o.get("meta") or {}).get("fixed")}
    movable: list[str] = []
    for rec in active:
        mv = rec.get("move")
        if mv is None:
            slots = [rec[s]["object"] for s in ("b", "v", "a", "u") if isinstance(rec.get(s), dict)]
            mv = slots[0] if slots else None
        rec["_move"] = mv
        if mv is not None and mv not in fixed and mv not in movable:
            movable.append(mv)
    if len(movable) > MAX_MOVABLE:
        raise ModellerError("constraints move %d objects; the limit is %d" % (len(movable), MAX_MOVABLE))
    targets = {rec["id"]: _target(rec, ev) for rec in active}
    base = {oid: {k: list(v) for k, v in d["objects"][oid]["transform"].items()} for oid in movable}

    def res_vec(x: Sequence[float]):
        trial = _trial(x, dofs, base, scale)
        F = Frame(model, state, trial)
        out: list[float] = []
        owner: list[str] = []
        for rec in active:
            r = residuals(rec, F, targets[rec["id"]], scale)
            out += r
            owner += [rec["id"]] * len(r)
        return out, owner

    dofs = _dofs(active, movable)
    n = len(dofs)

    def iterate(x: list[float]):
        r, owner = res_vec(x)
        lam = 1e-6
        it = 0
        while it < MAX_ITER and max((abs(v) for v in r), default=0.0) > 1e-9 and n:
            it += 1
            J = []
            for k in range(n):
                h = 1e-6
                xp, xm = x[:], x[:]
                xp[k] += h
                xm[k] -= h
                rp, _ = res_vec(xp)
                rm, _ = res_vec(xm)
                J.append([(rp[i] - rm[i]) / (2 * h) for i in range(len(r))])        # J[k][i] = d r_i / d x_k
            m = len(r)
            JJt = [[sum(J[k][i] * J[k][j] for k in range(n)) for j in range(m)] for i in range(m)]
            norm = sum(v * v for v in r)
            while True:
                A = [[JJt[i][j] + (lam if i == j else 0.0) for j in range(m)] for i in range(m)]
                y = _solve_spd(A, [-v for v in r])
                dx = [sum(J[k][i] * y[i] for i in range(m)) for k in range(n)]
                xn = [x[k] + dx[k] for k in range(n)]
                rn, _ = res_vec(xn)
                if sum(v * v for v in rn) < norm or lam > 1e6:
                    x, r = xn, rn
                    lam = max(lam / 10.0, 1e-12)
                    break
                lam *= 10.0
            if max(abs(v) for v in dx) < 1e-14:
                break
        return x, r, owner, it

    x, r, owner, it = iterate([0.0] * n)
    if max((abs(v) for v in r), default=0.0) > 1e-6 and any(k >= 3 for _, k in dofs):
        # A direction constraint met from exactly parallel / exactly perpendicular has no slope to follow (the cosine is flat there). Start again from a
        # small fixed turn so the solution is found, and keep whichever attempt is closer.
        kick = [(0.01 if k >= 3 else 0.0) * (1 if (i % 2 == 0) else -1) for i, (_, k) in enumerate(dofs)]
        x2, r2, owner2, it2 = iterate(kick)
        if max(abs(v) for v in r2) < max(abs(v) for v in r):
            x, r, owner, it = x2, r2, owner2, it + it2
    worst: dict[str, float] = {}
    for v, o in zip(r, owner):
        worst[o] = max(worst.get(o, 0.0), abs(v))
    failing = {k: v for k, v in worst.items() if v > 1e-6}
    if failing:
        names = ", ".join("%s (off by %.4g %s)" % (_name(model, k), v * scale, model.unit if not _is_angle(model, k) else "") for k, v in sorted(failing.items(), key=lambda kv: -kv[1]))
        nothing = [k for k in failing if _movable_of(active, k) is None or _movable_of(active, k) in fixed]
        why = "At least one has nothing it is allowed to move (it is pinned, or no object to move is named)." if nothing else "They conflict with each other or with a pinned object."
        raise ModellerError("these constraints cannot all be satisfied: %s. %s" % (names, why),
                            details={"constraints": sorted(failing), "residual": {k: v * scale for k, v in failing.items()}})
    moved = {}
    final = _trial(x, dofs, base, scale)
    for oid in movable:
        if any(abs(v) > 1e-12 for step, (o, _) in zip(x, dofs) if o == oid for v in (step,)):
            moved[oid] = {"pos": [round(v, 8) + 0.0 for v in final[oid]["pos"]], "rot": [round(v, 8) + 0.0 for v in final[oid]["rot"]], "scale": list(final[oid]["scale"])}
    if not dry:
        for oid, t in moved.items():
            d["objects"][oid]["transform"] = t
    return {"moved": {k: v for k, v in moved.items()}, "iterations": it, "residual": max(worst.values(), default=0.0) * scale}


def _movable_of(active: list[dict], cid: str):
    for rec in active:
        if rec["id"] == cid:
            return rec.get("_move")
    return None


def _name(model: Model, cid: str) -> str:
    rec = model.d["constraints"].get(cid) or model.d["dimensions"].get(cid) or {}
    return "%s %s" % (KINDS.get(rec.get("kind"), {}).get("label", "constraint"), cid)


def _is_angle(model: Model, cid: str) -> bool:
    rec = model.d["constraints"].get(cid) or model.d["dimensions"].get(cid) or {}
    return rec.get("kind") in ("angle", "parallel", "perpendicular")


def degrees_of_freedom(model: Model, state: Any, ev) -> dict[str, Any]:
    """How constrained each movable object is: the number of its six motions the constraints leave free. Computed from the constraint Jacobian at the current pose."""
    active = _active(model, ev)
    movable = []
    for rec in active:
        mv = rec.get("move") or next((rec[s]["object"] for s in ("b", "v", "a", "u") if isinstance(rec.get(s), dict)), None)
        if mv is not None and mv not in movable and not (model.d["objects"][mv].get("meta") or {}).get("fixed"):
            movable.append(mv)
    if not movable:
        return {"objects": {}, "free": 0}
    scale = UNIT_PER_METRE[model.unit]
    targets = {rec["id"]: _target(rec, ev) for rec in active}
    base = {oid: {k: list(v) for k, v in model.d["objects"][oid]["transform"].items()} for oid in movable}

    def res_vec(x):
        trial = _trial(x, dofs, base, scale)
        F = Frame(model, state, trial)
        return [v for rec in active for v in residuals(rec, F, targets[rec["id"]], scale)]
    for rec in active:
        rec["_move"] = rec.get("move") or next((rec[s_]["object"] for s_ in ("b", "v", "a", "u") if isinstance(rec.get(s_), dict)), None)
    dofs = _dofs(active, movable)
    n = len(dofs)
    cols = []
    for k in range(n):
        h = 1e-6
        xp, xm = [0.0] * n, [0.0] * n
        xp[k], xm[k] = h, -h
        rp, rm = res_vec(xp), res_vec(xm)
        cols.append([(rp[i] - rm[i]) / (2 * h) for i in range(len(rp))])
    per: dict[str, int] = {}
    for oid in movable:
        idx = [k for k, (o, _) in enumerate(dofs) if o == oid]
        sub = [cols[k] for k in idx]
        per[oid] = len(idx) - rank(sub, 1e-7) if sub and sub[0] else len(idx)
    total = n - rank(cols, 1e-7) if cols and cols[0] else n
    return {"objects": per, "free": total}
