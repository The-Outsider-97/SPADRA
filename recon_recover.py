"""One recovery request from start to finish: what the source is, which reader suits it, the rebuild and comparison, and which face of the source each recovered feature explains.

Sources:

* ``{"kind": "mesh"}`` and ``{"kind": "points"}`` as before (``recon_features``);
* ``{"kind": "brep", "brep": {...}}``: an SGEO B-rep geometry record, or a Modeller B-rep. Its faces are true surfaces; it is sampled by the kernel that owns it and every triangle keeps the id
  of its face;
* ``{"kind": "body", "session": id, "body": id}``: a body of an open Modeller model, exactly as it is evaluated now, with its own face names.

Points are read by ``recon_features`` alone. A solid is first read by it too when it is a plain mesh (a drilled plate gets the plate's own vocabulary: holes and bosses), and by the recursive
``recon_solid`` when that does not explain it completely; a B-rep or a body goes straight to ``recon_solid``. A triangle mesh stays what it is: its surfaces are *fitted*, and the report says so.
"""
from __future__ import annotations

import math
import time
from typing import Any, Callable

import numpy as np

from . import recon_features as RF
from . import recon_solid as RS
from .modeller import recon_apply as RA
from ..tools.errors import BadRequest

METHODS = ("auto", "plate", "tree")


def _true_surfaces(record: dict) -> list[dict[str, Any]]:
    """The analytic surfaces of an SGEO B-rep's faces (planes, cylinders, cones, spheres, tori); a NURBS face has none and is read from its triangles."""
    out = []
    for f in record["faces"]:
        s = record["surfaces"][f["surface"]]
        g: dict[str, Any] = {"t": s["type"], "o": s.get("origin"), "a": s.get("axis")}
        if s["type"] == "nurbs":
            continue
        if s["type"] in ("cylinder", "sphere", "cone"):
            g["r"] = float(s["radius"])
        if s["type"] == "cone":
            g["k"] = math.tan(s["half_angle"])
        if s["type"] == "torus":
            g["R"], g["r"] = float(s["major_radius"]), float(s["minor_radius"])
        if g not in out:
            out.append(g)
    return out


def _brep_mesh(record: Any, segments: int) -> tuple[Any, str]:
    from .modeller import brep as BR
    from .modeller import feature as FT
    if not isinstance(record, dict):
        raise RF._fail("recon.input_type", "source.brep", "a B-rep record", type(record).__name__, "Send the SGEO geometry of kind brep, or a Modeller B-rep")
    if isinstance(record.get("edges"), dict) and isinstance(record.get("faces"), dict):
        try:
            b = BR.Brep(record)
            rep = BR.validate(b)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise RF._fail("recon.brep", "source.brep", "a complete B-rep", f"{type(exc).__name__}: {exc}"[:200], "Export the B-rep again") from exc
        if not rep["ok"]:
            raise RF._fail("recon.brep", "source.brep", "a valid closed solid", "; ".join(rep["errors"][:3]), "Repair the B-rep first")
        return BR.to_mesh(b, segments), "Modeller B-rep"
    return FT.imported_mesh({**record, "kind": "brep"}, segments), "SGEO B-rep"


def resolve(source: Any, sessions: Any = None) -> dict[str, Any]:
    """The source as points, a mesh, or a labelled mesh; reading a body or a B-rep changes nothing."""
    from .modeller import geom as G
    from .modeller import xform as X
    from .modeller.errors import ModellerError
    if not isinstance(source, dict):
        raise RF._fail("recon.input_type", "source", "an object with a kind", type(source).__name__, "Send {kind: 'mesh'|'points'|'brep'|'body', ...}")
    kind = source.get("kind")
    if kind not in ("brep", "body"):
        return source
    true: dict[str, Any] = {}
    try:
        if kind == "body":
            if sessions is None or not isinstance(source.get("session"), str) or not isinstance(source.get("body"), str):
                raise RF._fail("recon.input_type", "source", "the ids of an open model and one of its bodies", {k: type(source.get(k)).__name__ for k in ("session", "body")}, "Choose a body in Modeller")
            S = sessions.get(source["session"])
            with S.lock:
                b = S.model.body(source["body"])
                res = S.state.bodies[source["body"]]
                mat = X.world(S.model.d["objects"], b["object"])
                mesh = res.mesh.transformed(lambda p: X.apply(mat, p))
                if X.det3(mat) < 0:
                    mesh.flip()
                what, extra = f"body {b['name']}", {"revision": S.model.d["revision"], "unit": S.model.unit, "object": b["object"], "name": b["name"]}
        else:
            seg = source.get("segments", 64)
            if isinstance(seg, bool) or not isinstance(seg, int) or not 8 <= seg <= 128:
                raise RF._fail("recon.segments", "source.segments", "a whole number from 8 to 128", seg, "Leave it out for 64 chords per full circle")
            mesh, what = _brep_mesh(source.get("brep"), seg)
            extra = {}
            if what == "SGEO B-rep":
                lo, hi = mesh.bounds()                                                 # type: ignore[misc]
                true = {"surfaces": _true_surfaces(source["brep"]), "deviation": math.dist(lo, hi) * (1 - math.cos(math.pi / seg))}
        t = G.triangulate(mesh)
    except ModellerError as exc:
        raise BadRequest(str(exc), details=getattr(exc, "details", None)) from exc
    return {"kind": "mesh", "vertices": t["vertices"], "faces": t["triangles"], "labels": t["triangle_faces"], "origin": what, "read_from": extra, **true}


def _face(name: str) -> str:
    """A source face without the grid position of its tessellation (``side:2:5`` -> ``side``)."""
    from .modeller.lineage import _coarse
    return _coarse(name)


def feature_of_faces(S: Any, made: dict) -> dict[str, tuple[str, str]]:
    """Every face of the rebuilt body: which feature made it and which side of that feature it is."""
    from .modeller import lineage as LN
    owner = {f["body"]: f["feature"] for f in made.get("features") or []}
    base = next(iter(owner.values()), "base")
    out = {}
    for fid in S.state.bodies[made["body"]].mesh.f:
        name, feature = LN.origin_of(fid), base
        while LN.operand_of(name) is not None:
            body = LN.operand_of(name)
            feature = owner.get(body, feature)                                         # type: ignore[arg-type]
            name = name.partition(":")[2]
        out[fid] = (feature, _face(name))
    return out


def trace(source: dict, S: Any, made: dict, tolerance: float, seed: int = 1) -> dict[str, Any]:
    """Which source faces each side of each feature lies on, by measuring: points on every source face are looked up on the rebuilt surface (within three tolerances, facing the same way)."""
    from scipy.spatial import cKDTree

    from .modeller import geom as G
    labels = source.get("labels")
    if not labels:
        return {"available": False, "reason": "the input has no named faces (a plain mesh)"}
    names = feature_of_faces(S, made)
    t = G.triangulate(S.state.bodies[made["body"]].mesh)
    v, tri = RA.body_triangles(S, made["body"])
    rng = np.random.default_rng(seed)

    def scatter(V: np.ndarray, T: np.ndarray, count: int):
        a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
        n = np.cross(b - a, c - a)
        ar = np.linalg.norm(n, axis=1)
        pick = np.concatenate([np.arange(len(T)), rng.choice(len(T), size=count, p=ar / ar.sum())])
        r1, r2 = np.sqrt(rng.random(len(pick))), rng.random(len(pick))
        r1[:len(T)], r2[:len(T)] = 2 / 3, 0.5
        return (1 - r1)[:, None] * a[pick] + (r1 * (1 - r2))[:, None] * b[pick] + (r1 * r2)[:, None] * c[pick], (n / np.maximum(ar, 1e-300)[:, None])[pick], pick
    q, qn, qi = scatter(v, tri, 120_000)
    p, pn, pi = scatter(np.asarray(source["vertices"], float), np.asarray(source["faces"], np.int64), 20_000)
    tree = cKDTree(q)
    d, i = tree.query(p, k=6)
    good = (d <= 3 * tolerance) & (np.einsum("ij,ikj->ik", pn, qn[i]) > 0.7)
    votes: dict[str, dict[tuple[str, str], int]] = {}
    seen: dict[str, int] = {}
    owner = [names[f] for f in t["triangle_faces"]]
    for k in range(len(p)):
        f = _face(labels[pi[k]])
        seen[f] = seen.get(f, 0) + 1
        hit = np.flatnonzero(good[k])
        if len(hit):
            key = owner[qi[i[k, hit[0]]]]
            votes.setdefault(f, {})[key] = votes.setdefault(f, {}).get(key, 0) + 1
    features: dict[str, dict[str, list[str]]] = {}
    lost, split = [], []
    for f, n in seen.items():
        got = {k: c for k, c in (votes.get(f) or {}).items() if c >= 0.02 * n}
        if not got or sum(got.values()) < 0.5 * n:
            lost.append(f)
            continue
        if len(got) > 1:
            split.append(f)
        for feature, side in got:
            features.setdefault(feature, {}).setdefault(side, []).append(f)
    return {"available": True, "features": {k: {s: sorted(x) for s, x in v.items()} for k, v in features.items()}, "unexplained_faces": sorted(lost), "shared_faces": sorted(split), "source_faces": len(seen)}


def _attach(node: dict, sides: dict[str, dict[str, list[str]]]) -> None:
    node["source_faces"] = sides.get(node["id"], {})
    for c in node["children"]:
        _attach(c, sides)


def triangles(mesh: dict) -> list[tuple[int, int, int]]:
    """The faces of a mesh source as triangles, each corner checked."""
    count = len(mesh.get("vertices") or [])
    raw = mesh.get("faces")
    if not isinstance(raw, list) or not raw or len(raw) > RF.MAX_FACES:
        raise RF._fail("recon.input_shape", "faces", f"1 to {RF.MAX_FACES} faces", len(raw) if isinstance(raw, list) else raw, "Send faces as lists of vertex numbers")
    tri = []
    for i, f in enumerate(raw):
        if not isinstance(f, (list, tuple)) or len(f) < 3 or any(isinstance(x, bool) or not isinstance(x, int) or not 0 <= x < count for x in f):
            raise RF._fail("recon.face", f"faces[{i}]", "3 or more vertex numbers that exist", f, "Fix the face")
        tri += [(f[0], f[j], f[j + 1]) for j in range(1, len(f) - 1)]
    return tri


def _tree(mesh: dict, k: float, unit: str, tolerance: float | None, budget: float, cancel: Callable[[], bool] | None, choose: dict[str, int] | None) -> dict[str, Any]:
    v = RF._array(mesh.get("vertices"), "vertices", 3, RF.MAX_VERTICES) * k
    true = [{**f, "o": [c * k for c in f["o"]], **{x: f[x] * k for x in ("r", "R") if x in f}} for f in mesh.get("surfaces") or []]
    return RS.analyze_solid(v, triangles(mesh), surfaces=true, deviation=mesh.get("deviation", 0.0) * k, unit=unit, tolerance=tolerance, time_budget=budget, cancel=cancel, choose=choose, origin=mesh.get("origin", "closed mesh"))


def recover(source: Any, *, unit: str = "mm", model_unit: str = "mm", tolerance: float | None = None, seed: int = 0, time_budget: float = 30.0, method: str = "auto",
            choose: dict[str, int] | None = None, validate: bool = True, cancel: Callable[[], bool] | None = None, sessions: Any = None) -> dict[str, Any]:
    """The report of the reader that explains the source best, with its candidate rebuilt and compared (``validation``). Read-only."""
    if method not in METHODS:
        raise RF._fail("recon.method", "method", "one of " + ", ".join(METHODS), method, "Leave it out to let SPADRA choose")
    if choose is not None and (not isinstance(choose, dict) or not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in choose.items())):
        raise RF._fail("recon.choice", "choose", "an object of feature path: number", type(choose).__name__, "Send the choices listed under options")
    src = resolve(source, sessions)
    if src.get("read_from", {}).get("unit"):
        unit = src["read_from"]["unit"]                                                # a body is in its own model's unit, whatever the request says
    k = RF._METERS[unit] / RF._METERS[model_unit]
    solid = src.get("kind") == "mesh"
    named = bool(src.get("labels"))
    started = time.monotonic()
    check = lambda r: RA.validate(r["candidate"], src, unit=unit, model_unit=model_unit, tolerance=r["tolerance"], seed=seed)          # noqa: E731
    plate = tree = None
    if method == "plate" or not solid or (method == "auto" and not named):
        plate = RF.analyze(src, unit=unit, model_unit=model_unit, tolerance=tolerance, seed=seed, time_budget=time_budget, cancel=cancel)
        plate["reader"] = "plate"
        if plate["candidate"] is not None and validate:
            plate["validation"] = check(plate)
            plate["candidate"]["state"] = plate["validation"]["state"]
        done = plate["candidate"] is not None and (not validate or plate["validation"]["passed"])
        if method == "plate" or not solid or done or not plate["input"]["closed_mesh"]:
            return plate
    left = max(1.0, time_budget - (time.monotonic() - started)) if plate is None else time_budget
    tree = _tree(src, k, model_unit, tolerance, left, cancel, choose)
    tree["reader"] = "tree"
    tree["seed"] = seed
    if tree["candidate"] is not None and validate:
        tree["validation"] = check(tree)
        first = tree
        tries = [o["index"] for o in tree["candidate"]["root"]["options"] if o["index"] != tree["candidate"]["root"]["chosen"]][:3] if not choose else []
        while not tree["validation"]["passed"] and tries and time.monotonic() - started < 0.5 * time_budget:       # the plainest tree does not hold up: follow the other first features
            other = _tree(src, k, model_unit, tolerance, left / 2, cancel, {"b": tries.pop(0)})
            if other["candidate"] is None:
                continue
            other["reader"], other["seed"] = "tree", seed
            other["validation"] = check(other)
            if other["validation"]["passed"]:
                tree = other
        if not tree["validation"]["passed"]:
            tree = first
        tree["candidate"]["state"] = tree["validation"]["state"]
    if tree["candidate"] is None and plate is not None and plate["candidate"] is not None:
        return plate
    if tree["candidate"] is not None and named:
        try:
            S, made = RA.build(tree["candidate"], model_unit)
            tree["trace"] = trace({**src, "vertices": (np.asarray(src["vertices"]) * k).tolist()}, S, made, tree["tolerance"])
            if tree["trace"]["available"]:
                _attach(tree["candidate"]["root"], tree["trace"]["features"])
        except RA.ModellerError as exc:
            tree["trace"] = {"available": False, "reason": f"the candidate could not be built: {exc}"}
    if plate is not None:
        tree["also"] = {"reader": "plate", "why_not": ([u["reason"] for u in plate["unsupported"]] or ["its rebuilt part did not match the input"])[:3]}
    if src.get("read_from"):
        tree["read_from"] = src["read_from"]
    tree["surfaces"] = "from the source's own faces" if named else "fitted: a triangle mesh carries no analytic surfaces, so flat and round faces are inferred from its facets"
    return tree
