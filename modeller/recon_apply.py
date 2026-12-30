"""Recovered features as real Modeller geometry: one atomic operation that builds an editable part from a ``recon_features`` candidate, and the comparison that decides whether the
rebuilt part may be called *validated*.

The operation ``apply_reconstruction`` creates, in a single transaction (``Session.run`` clones the model first and restores it if anything fails or the result is invalid):

* named parameters ``BaseHeight``, ``Overshoot``, ``Hole<k>Radius`` and ``Hole<k>Depth`` (so a recovered dimension is edited like any other, and a confirmed value can be locked);
  a second recovered part in the same model has its own set, named ``Part2BaseHeight`` and so on;
* a body for the base feature: the footprint's profile with an ``extrude`` modifier (a ``prism_with_holes``), or a sketch feature (a ``feature_tree``, see ``recon_solid``);
* for every further feature a hidden tool body in the same object and a ``boolean`` modifier (*subtract* for a cut, *union* for an addition) on the body it belongs to; a tool can have
  tools of its own. Tools pass ``Overshoot`` beyond the faces they open through, so no sliver face is left on a cap.

Nothing here guesses: a candidate that is not finite, right-handed and unit-consistent is refused with the reason, and the model is left as it was.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from src.utils.spatial_formats.sgeo import parameters as P

from . import geom as G
from . import xform as X
from .errors import ModellerError
from .model import Model
from .session import Session, op

STATES = ("candidate", "validated", "accepted")


@dataclass(frozen=True)
class Verdict:
    """What the server's own comparison (:func:`validate`) said about a candidate, for the record kept with the part. It is a Python object on purpose: the general operation route
    passes JSON, which cannot make one, so a caller cannot have a part recorded as validated or accepted by saying so. ``override`` names what the person chose to go past."""
    state: str
    validated: bool = False
    override: str | None = None
    evidence: dict | None = None

    def __post_init__(self) -> None:
        if self.state not in STATES or self.override not in (None, *OVERRIDES) or (self.validated and self.override):
            raise ValueError("inconsistent verdict")


MAX_HOLES = 200
MAX_BOSSES = 200
MAX_SEGMENTS = 256


def _shown(v: Any) -> Any:
    """A value as it may appear in an error: JSON cannot carry NaN or an infinity, so those are shown as text rather than crashing the reply. An integer beyond any
    model size is described, not echoed."""
    if isinstance(v, float) and not math.isfinite(v):
        return repr(v)
    if isinstance(v, int) and not isinstance(v, bool) and abs(v) > 10**18:
        return f"an integer of {v.bit_length()} bits"
    return v


def _is_number(v: Any) -> bool:
    """A finite int or float within the modelling range. The size is compared first: ``math.isfinite`` raises on an integer too large for a float."""
    return not isinstance(v, bool) and isinstance(v, (int, float)) and -1e12 <= v <= 1e12


def _vec(v: Any, what: str, n: int = 3) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) != n or not all(_is_number(x) for x in v):
        raise ModellerError(f"{what} must be {n} finite numbers", details={"parameter": what})
    return [float(x) for x in v]


def _mapping(v: Any, what: str) -> dict:
    if not isinstance(v, dict):
        raise ModellerError(f"{what} must be an object", details={"parameter": what, "expected": "an object", "actual": type(v).__name__})
    return v


def _items(v: Any, what: str, limit: int) -> list:
    """A list of at most ``limit`` entries; an absent list (None) is an empty one, anything else that is not a list is refused."""
    if v is None:
        return []
    if not isinstance(v, list):
        raise ModellerError(f"{what} must be a list", details={"parameter": what, "expected": "a list", "actual": type(v).__name__})
    if len(v) > limit:
        raise ModellerError(f"at most {limit} {what.rsplit('.', 1)[-1]}", details={"parameter": what, "expected": f"<= {limit}", "actual": len(v)})
    return v


def _touches(outline: list[list[float]], center: list[float], radius: float) -> bool:
    """Whether a circle reaches the footprint at all: its centre lies inside, or an edge passes within its radius."""
    x, y = center
    inside = False
    for (x1, y1), (x2, y2) in zip(outline, outline[1:] + outline[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
        dx, dy = x2 - x1, y2 - y1
        length2 = dx * dx + dy * dy
        t = 0.0 if length2 == 0.0 else min(1.0, max(0.0, ((x - x1) * dx + (y - y1) * dy) / length2))
        if math.hypot(x - x1 - t * dx, y - y1 - t * dy) < radius:
            return True
    return inside


def _number(v: Any, what: str, *, positive: bool = True) -> float:
    if not _is_number(v) or (positive and v <= 0):
        raise ModellerError(f"{what} must be a finite number" + (" greater than zero" if positive else ""), details={"parameter": what, "actual": _shown(v)})
    return float(v)


def _label(v: Any, default: str, what: str) -> str:
    """A feature's own name: a short text, or the default when none was given."""
    if v is None or v == "":
        return default
    if not isinstance(v, (str, int)) or isinstance(v, bool) or len(str(v)) > 80:
        raise ModellerError(f"{what}.id must be a short text", details={"parameter": what + ".id", "expected": "at most 80 characters", "actual": type(v).__name__})
    return str(v)


MAX_FEATURES, MAX_NESTING = 120, 8


def _unit(v: Any, what: str) -> list[float]:
    a = _vec(v, what)
    if abs(sum(x * x for x in a) - 1.0) > 1e-6:
        raise ModellerError(f"{what} is not a unit vector", details={"parameter": what})
    return a


def _frame(f: Any, what: str) -> dict[str, list[float]]:
    f = _mapping(f, what)
    o, u, v, n = _vec(f.get("origin"), what + ".origin"), *(_unit(f.get(k), f"{what}.{k}") for k in ("u", "v", "n"))
    dot = lambda a, b: sum(x * y for x, y in zip(a, b))                                       # noqa: E731
    if max(abs(dot(u, v)), abs(dot(u, n)), abs(dot(v, n))) > 1e-6:
        raise ModellerError(f"the axes of {what} are not perpendicular", details={"parameter": what})
    if dot([u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]], n) < 0.999999:
        raise ModellerError(f"{what} is not right-handed (u x v must equal n)", details={"parameter": what})
    return {"origin": o, "u": u, "v": v, "n": n}


def _chords(v: Any, what: str) -> int | None:
    if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not 3 <= v <= 720):
        raise ModellerError(f"{what} must be a whole number from 3 to 720", details={"parameter": what, "actual": _shown(v) if isinstance(v, (int, float)) else type(v).__name__})
    return v


def _ring(r: Any, what: str) -> dict:
    r = _mapping(r, what)
    pts = r.get("points")
    if not isinstance(pts, list) or not 2 <= len(pts) <= 720:
        raise ModellerError(f"{what} needs 2 to 720 corners", details={"parameter": what + ".points"})
    pts = [_vec(p, f"{what}.points[{i}]", 2) for i, p in enumerate(pts)]
    arcs = {}
    for k, a in _mapping(r.get("arcs") or {}, what + ".arcs").items():
        if not str(k).isdigit() or int(k) >= len(pts):
            raise ModellerError(f"{what} has an arc on segment {k!r}, which does not exist", details={"parameter": what + ".arcs"})
        a = _mapping(a, f"{what}.arcs.{k}")
        if not isinstance(a.get("ccw", True), bool):
            raise ModellerError(f"{what}.arcs.{k}.ccw must be true or false", details={"parameter": f"{what}.arcs.{k}.ccw"})
        arcs[str(k)] = {"center": _vec(a.get("center"), f"{what}.arcs.{k}.center", 2), "ccw": a.get("ccw", True)}
        if a.get("segments") is not None:
            arcs[str(k)]["segments"] = _chords(a["segments"], f"{what}.arcs.{k}.segments")
            if a.get("phase") is not None:
                arcs[str(k)]["phase"] = _number(a["phase"], f"{what}.arcs.{k}.phase", positive=False)
    return {"points": pts, "arcs": arcs}


DIMS = {("extrude", "circle"): ("radius", "height"), ("extrude", "rectangle"): ("width", "depth", "height"), ("extrude", "path"): ("height",), ("revolve", "path"): ("angle",)}


def _check_node(n: Any, what: str, depth: int, seen: dict[str, str]) -> dict:
    n = _mapping(n, what)
    if depth > MAX_NESTING:
        raise ModellerError(f"features are nested more than {MAX_NESTING} deep", details={"parameter": what})
    if len(seen) >= MAX_FEATURES:
        raise ModellerError(f"at most {MAX_FEATURES} features", details={"parameter": what, "expected": f"<= {MAX_FEATURES}"})
    role, how = n.get("role"), n.get("op")
    if role not in (("base",) if depth == 0 else ("add", "cut")):
        raise ModellerError(f"{what}.role must be {'base' if depth == 0 else 'add or cut'}", details={"parameter": what + ".role", "actual": _shown(role) if isinstance(role, (str, int, float)) else type(role).__name__})
    if how not in ("extrude", "revolve"):
        raise ModellerError(f"{what}.op must be extrude or revolve", details={"parameter": what + ".op"})
    ident = _label(n.get("id"), role if depth == 0 else f"{role}{len(seen)}", what)
    if not ident.isalnum() or not ident[0].isalpha() or ident.lower() in seen:
        raise ModellerError(f"{what}.id must be letters and digits, and different for every feature", details={"parameter": what + ".id", "actual": ident})
    seen[ident.lower()] = what
    sk = _mapping(n.get("sketch"), what + ".sketch")
    shape = sk.get("shape")
    names = DIMS.get((how, shape)) if isinstance(shape, str) else None
    if names is None:
        raise ModellerError(f"{what}: a {how} cannot be made from this kind of sketch", details={"parameter": what + ".sketch.shape"})
    if shape == "path":
        sketch: dict[str, Any] = {"shape": "path", "outer": _ring(sk.get("outer"), what + ".sketch.outer")}
    else:
        sketch = {"shape": shape, "center": _vec(sk.get("center"), what + ".sketch.center", 2)}
        if shape == "circle":
            sketch["phase"] = _number(sk.get("phase", 0.0), what + ".sketch.phase", positive=False)
    if sk.get("grid") is not None:
        sketch["grid"] = _number(sk["grid"], what + ".sketch.grid")
        if sketch["grid"] > 1e-3:
            raise ModellerError(f"{what}.sketch.grid is at most 0.001", details={"parameter": what + ".sketch.grid"})
    raw = _mapping(n.get("dims"), what + ".dims")
    dims = {k: _number(raw.get(k), f"{what}.dims.{k}") for k in names}
    if dims.get("angle", 1.0) > 360.0:
        raise ModellerError(f"{what}.dims.angle is at most 360 degrees", details={"parameter": what + ".dims.angle"})
    tied = n.get("tied", False)
    passes = n.get("passes") or [False, False]
    if not isinstance(tied, bool) or not isinstance(passes, list) or len(passes) != 2 or not all(isinstance(x, bool) for x in passes):
        raise ModellerError(f"{what}: tied is true or false and passes is two of them", details={"parameter": what + ".passes"})
    seg, turn = _chords(n.get("segments"), what + ".segments"), _chords(n.get("turn_segments"), what + ".turn_segments")
    sides = n.get("open") or []
    corners = 4 if shape == "rectangle" else len(sketch["outer"]["points"]) if shape == "path" and how == "extrude" else 0
    if not isinstance(sides, list) or not all(isinstance(i, int) and not isinstance(i, bool) and 0 <= i < corners for i in sides):
        raise ModellerError(f"{what}.open lists sides of the outline", details={"parameter": what + ".open"})
    enabled = n.get("enabled", True)
    if not isinstance(enabled, bool) or (depth == 0 and not enabled):
        raise ModellerError(f"{what}.enabled is true or false, and the base is always enabled", details={"parameter": what + ".enabled"})
    faces = n.get("source_faces") or {}
    if not isinstance(faces, dict) or not all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in faces.values()):
        raise ModellerError(f"{what}.source_faces maps a face name to a list of face ids", details={"parameter": what + ".source_faces"})
    alts = n.get("alternatives") or []
    out = {"id": ident, "role": role, "op": how, "frame": _frame(n.get("frame"), what + ".frame"), "sketch": sketch, "dims": dims, "start": _number(n.get("start", 0.0), what + ".start", positive=False),
           "turn_segments": turn, "open": sorted(set(sides)), "tied": tied and depth > 0, "passes": passes, "segments": seg, "enabled": enabled, "source_faces": {str(k)[:80]: list(v)[:400] for k, v in faces.items()},
           "alternatives": [str(a.get("text", ""))[:200] for a in alts[:12] if isinstance(a, dict)] if isinstance(alts, list) else []}
    out["children"] = [_check_node(c, f"{what}.children[{i}]", depth + 1, seen) for i, c in enumerate(_items(n.get("children"), what + ".children", MAX_FEATURES))]
    return out


def check_tree(c: dict, unit: str) -> dict:
    """A ``feature_tree`` candidate, validated and normalised: sketches, frames, sizes, roles and names, or a ModellerError that names what is wrong."""
    if c.get("unit") != unit:
        raise ModellerError(f"the candidate is in {c.get('unit')!r} but the model is in {unit!r}; nothing is converted silently", details={"parameter": "candidate.unit", "expected": unit})
    return {"kind": "feature_tree", "root": _check_node(c.get("root"), "candidate.root", 0, {})}


def is_ambiguous(c: Any) -> bool:
    """Whether some feature of a candidate could equally well have been another one."""
    def walk(n: Any) -> bool:
        return isinstance(n, dict) and (bool(n.get("alternatives")) or any(walk(x) for x in n.get("children") or []))
    return isinstance(c, dict) and c.get("kind") == "feature_tree" and walk(c.get("root"))


def check_candidate(c: Any, unit: str) -> dict:
    """The candidate, validated and normalised, or a ModellerError that names what is wrong."""
    if isinstance(c, dict) and c.get("kind") == "feature_tree":
        return check_tree(c, unit)
    if not isinstance(c, dict) or c.get("kind") != "prism_with_holes":
        raise ModellerError("a reconstruction candidate is a prism_with_holes or a feature_tree", details={"parameter": "candidate.kind", "actual": _shown((c or {}).get("kind")) if isinstance(c, dict) else type(c).__name__})
    if c.get("unit") != unit:
        raise ModellerError(f"the candidate is in {c.get('unit')!r} but the model is in {unit!r}; nothing is converted silently", details={"parameter": "candidate.unit", "expected": unit})
    f = _mapping(c.get("frame"), "candidate.frame")
    o, u, v, n = (_vec(f.get(k), "candidate.frame." + k) for k in ("origin", "u", "v", "n"))
    dot = lambda a, b: sum(x * y for x, y in zip(a, b))                                       # noqa: E731
    for name, a in (("u", u), ("v", v), ("n", n)):
        if abs(dot(a, a) - 1.0) > 1e-6:
            raise ModellerError(f"candidate.frame.{name} is not a unit vector", details={"parameter": "candidate.frame." + name})
    if max(abs(dot(u, v)), abs(dot(u, n)), abs(dot(v, n))) > 1e-6:
        raise ModellerError("the candidate frame axes are not perpendicular", details={"parameter": "candidate.frame"})
    cr = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
    if dot(cr, n) < 0.999999:
        raise ModellerError("the candidate frame is not right-handed (u x v must equal n)", details={"parameter": "candidate.frame"})
    base = _mapping(c.get("base"), "candidate.base")
    outline = base.get("outline")
    if not isinstance(outline, list) or not 3 <= len(outline) <= 256:
        raise ModellerError("the footprint needs 3 to 256 corners", details={"parameter": "candidate.base.outline"})
    outline = [_vec(p, f"candidate.base.outline[{i}]", 2) for i, p in enumerate(outline)]
    height = _number(base.get("height"), "candidate.base.height")
    holes = _items(c.get("holes"), "candidate.holes", MAX_HOLES)
    out = []
    for k, h in enumerate(holes):
        p = f"candidate.holes[{k}]"
        if not isinstance(h, dict) or h.get("kind") not in ("through", "blind") or h.get("from") not in ("top", "bottom"):
            raise ModellerError(f"{p} needs kind through|blind and from top|bottom", details={"parameter": p})
        r, d = _number(h.get("radius"), p + ".radius"), _number(h.get("depth"), p + ".depth")
        if d > height * (1 + 1e-9):
            raise ModellerError(f"{p} is deeper ({d:g}) than the part is high ({height:g})", details={"parameter": p + ".depth", "expected": f"<= {height:g}", "actual": _shown(d)})
        center = _vec(h.get("center"), p + ".center", 2)
        if not _touches(outline, center, r):
            raise ModellerError(f"{p} lies outside the footprint: it would cut nothing", details={"parameter": p + ".center", "expected": "a circle that reaches the footprint", "actual": center})
        out.append({"id": _label(h.get("id"), f"hole{k + 1}", p), "kind": h["kind"], "from": h["from"], "center": center, "radius": r, "depth": d})
    bosses = _items(c.get("bosses"), "candidate.bosses", MAX_BOSSES)
    bout = []
    for k, b in enumerate(bosses):
        p = f"candidate.bosses[{k}]"
        if not isinstance(b, dict) or b.get("from") not in ("top", "bottom"):
            raise ModellerError(f"{p} needs from top|bottom", details={"parameter": p})
        center, r = _vec(b.get("center"), p + ".center", 2), _number(b.get("radius"), p + ".radius")
        if not _touches(outline, center, r):
            raise ModellerError(f"{p} lies outside the footprint: it would stand on nothing", details={"parameter": p + ".center", "expected": "a circle that reaches the footprint", "actual": center})
        bout.append({"id": _label(b.get("id"), f"boss{k + 1}", p), "from": b["from"], "center": center, "radius": r, "height": _number(b.get("height"), p + ".height")})
    return {"origin": o, "u": u, "v": v, "n": n, "outline": outline, "height": height, "holes": out, "bosses": bout}


def _edits(raw: Any, spec: dict) -> dict[str, dict]:
    """What the person changed before accepting: ``{feature: {"enabled": bool, "sizes": {name: value}}}``. The recovered candidate itself stays as it was read, so the record shows both."""
    if raw is None:
        return {}
    ids = {}

    def walk(n: dict) -> None:
        ids[n["id"]] = n
        for x in n["children"]:
            walk(x)
    walk(spec)
    out = {}
    for name, e in _mapping(raw, "candidate.edits").items():
        what = f"candidate.edits.{str(name)[:80]}"
        if name not in ids:
            raise ModellerError(f"there is no feature {str(name)[:80]!r} to change", details={"parameter": what})
        e = _mapping(e, what)
        if set(e) - {"enabled", "sizes"} or not isinstance(e.get("enabled", True), bool):
            raise ModellerError(f"{what} holds enabled (true or false) and sizes", details={"parameter": what})
        if name == spec["id"] and not e.get("enabled", True):
            raise ModellerError("the base cannot be switched off: everything else is added to it or cut from it", details={"parameter": what + ".enabled"})
        out[name] = {"enabled": e.get("enabled", True), "sizes": {str(k): _number(v, f"{what}.sizes.{str(k)[:40]}") for k, v in _mapping(e.get("sizes") or {}, what + ".sizes").items()}}
    return out


def _namespace(m: Model, names: list[str]) -> tuple[str, str]:
    """``(prefix, group)`` for this part's parameters. The first recovered part of a model keeps the plain names (``BaseHeight``, ``Hole1Radius``); a later one gets ``Part2``,
    ``Part3`` ... in front, so each part keeps its own editable numbers. A prefix is free only if none of the names it would make exists, whoever defined them."""
    taken = {str(p["name"]).lower() for p in m.d["params"].values()}
    n = 1
    while any((("" if n == 1 else f"Part{n}") + name).lower() in taken for name in names):
        n += 1
    return ("", "Recovered") if n == 1 else (f"Part{n}", f"Recovered {n}")


OVERRIDES = ("unvalidated", "failed_validation")


@op("apply_reconstruction", "Apply recovered features")
def apply_reconstruction(m: Model, a: dict, S: Session):
    c = check_candidate(a.get("candidate"), m.unit)
    verdict = a.get("verdict")                     # only the server's own code can hold a Verdict: nothing that arrives as JSON is one
    if verdict is not None and not isinstance(verdict, Verdict):
        raise ModellerError("a verdict is made by SPADRA's own validation and cannot be supplied", details={"parameter": "verdict", "actual": type(verdict).__name__})
    for key in ("state", "evidence"):
        if a.get(key) not in (None, "candidate"):
            raise ModellerError(f"{key} is recorded by SPADRA's own validation and cannot be supplied; accept the candidate through the recovery dialog (/api/reconstruct/features/accept)",
                                details={"parameter": key, "actual": _shown(a[key]) if isinstance(a[key], (str, int, float)) else type(a[key]).__name__})
    state = verdict.state if verdict else "candidate"
    segments = a.get("segments", 96)
    if isinstance(segments, bool) or not isinstance(segments, int) or not 8 <= segments <= MAX_SEGMENTS:
        raise ModellerError(f"segments must be a whole number from 8 to {MAX_SEGMENTS}", details={"parameter": "segments", "actual": _shown(segments)})
    label = str(a.get("name") or "Recovered part")[:60]
    if c.get("kind") == "feature_tree":
        spec, over = c["root"], a.get("overshoot", c_overshoot(a["candidate"]))
    else:
        spec, over = _prism_spec(c), a.get("overshoot", max(0.05 * c["height"], 1e-6))
    over = _number(over, "overshoot")
    B = _Builder(m, segments, over, _edits(a["candidate"].get("edits"), spec))
    out = B.part(label, spec, c if c.get("kind") != "feature_tree" else None)
    record = {"schema": "spadra.recon_features/1", "state": state, "kind": c.get("kind", "prism_with_holes"), "validated": bool(verdict and verdict.validated), "override": verdict.override if verdict else None,
              "parameters": {"prefix": B.pre, "group": B.group}, "features": B.made, "edits": B.edits, "evidence": verdict.evidence if verdict else None}
    if c.get("kind") == "feature_tree":
        record["fixed"] = B.fixed
        extra = {"features": B.made, "fixed": B.fixed}
    else:
        made = [{"hole": f["feature"], "tool_body": f["body"], "modifier": f["modifier"], "radius_param": f["params"].get("radius"), "depth_param": f["params"].get("height")} for f in B.made if f["role"] == "cut"]
        bosses = [{"boss": f["feature"], "tool_body": f["body"], "modifier": f["modifier"], "radius_param": f["params"].get("radius"), "height_param": f["params"].get("height")} for f in B.made if f["role"] == "add"]
        record.update({"holes": [h["id"] for h in c["holes"]], "bosses": [b["id"] for b in c["bosses"]]})
        extra = {"holes": made, "bosses": bosses, "features": B.made, "fixed": B.fixed}
    m.object(out["object"])["meta"]["reconstruction"] = record
    if a.get("hide_object") is not None:                                                # recovered from a body of this very model: the new part stands exactly where the old one is
        m.object(a["hide_object"])["visible"] = False
        record["source_object"] = a["hide_object"]
    return {**out, **extra, "state": state, "validated": bool(verdict and verdict.validated), "override": verdict.override if verdict else None, "parameter_prefix": B.pre}


def c_overshoot(candidate: dict) -> float:
    """How far this candidate's tools pass the faces they open through: what the analysis found free, or 2 % of the base's size for a hand-made tree."""
    def walk(n: dict):
        yield n
        for x in n.get("children") or []:
            yield from walk(x)
    known = [x["overshoot"] for x in walk(candidate["root"]) if _is_number(x.get("overshoot")) and x["overshoot"] > 0]
    return min(known) if known else max(0.02 * max(candidate["root"]["dims"].get(k, 0.0) for k in ("height", "radius", "width", "depth")), 1e-6)


def _prism_spec(c: dict) -> dict:
    """A prism with holes and bosses as the same kind of tree: its tools drawn in the footprint's own plane and tied to its two caps."""
    f = {"origin": c["origin"], "u": c["u"], "v": c["v"], "n": c["n"]}
    H = c["height"]
    kids = []
    for k, h in enumerate(c["holes"], start=1):
        lo, hi = (0.0, H) if h["kind"] == "through" else (H - h["depth"], H) if h["from"] == "top" else (0.0, h["depth"])
        kids.append({"id": h["id"], "name": f"Hole{k}", "what": h["id"], "role": "cut", "op": "extrude", "frame": f, "sketch": {"shape": "circle", "center": h["center"], "phase": 0.0},
                     "dims": {"radius": h["radius"], "height": hi - lo}, "start": lo, "tied": True,
                     "passes": [h["kind"] == "through" or h["from"] == "bottom", h["kind"] == "through" or h["from"] == "top"], "segments": None, "turn_segments": None, "open": [], "enabled": True, "source_faces": {}, "alternatives": [], "children": []})
    for k, b in enumerate(c["bosses"], start=1):
        top = b["from"] == "top"
        kids.append({"id": b["id"], "name": f"Boss{k}", "what": b["id"], "role": "add", "op": "extrude", "frame": f, "sketch": {"shape": "circle", "center": b["center"], "phase": 0.0},
                     "dims": {"radius": b["radius"], "height": b["height"]}, "start": H if top else -b["height"], "tied": True, "passes": [top, not top], "segments": None, "turn_segments": None, "open": [], "enabled": True, "source_faces": {},
                     "alternatives": [], "children": []})
    return {"id": "base", "role": "base", "op": "extrude", "frame": f, "sketch": {"shape": "path", "outer": {"points": c["outline"], "arcs": {}}}, "dims": {"height": H}, "start": 0.0, "tied": False,
            "passes": [False, False], "segments": None, "turn_segments": None, "open": [], "enabled": True, "source_faces": {}, "alternatives": [], "children": kids}


class _Builder:
    """Turns a checked feature tree into bodies, parameters and Boolean modifiers of *one* object, so that moving, copying or sending the part always takes its tools along.

    The ends of a tool are formulas over the part's own parameters wherever they lie on an end of the feature it belongs to (or of an earlier one): a hole through a plate has no depth of its
    own and stays a hole through the plate when the plate is made thicker; a blind hole keeps its depth from the face it was drilled in."""

    WORDS = {"radius": "Radius", "width": "Width", "depth": "Length", "angle": "Angle"}

    def __init__(self, m: Model, segments: int, over: float, edits: dict[str, dict] | None = None) -> None:
        self.m, self.segments, self.over = m, segments, over
        self.edits = edits or {}
        self.made: list[dict] = []
        self.pre = self.group = ""
        self.fixed: list[str] = []                                                     # features whose sizes had to be written as plain numbers
        self.room = 0
        self.formulas: set[str] = set()                                                # the different formulas used so far: the same one again costs no room

    # -- linear formulas over parameters: {name: factor}
    @staticmethod
    def _plus(a: dict, b: dict, k: float = 1.0) -> dict:
        out = dict(a)
        for name, f in b.items():
            out[name] = out.get(name, 0.0) + k * f
        return {n: f for n, f in out.items() if f}

    @staticmethod
    def _text(e: dict) -> Any:
        if not e:
            return 0.0
        parts = []
        for name, f in sorted(e.items(), key=lambda kv: (kv[1] < 0, kv[0])):
            term = name if abs(f) == 1 else f"{abs(f):g} * {name}"
            parts.append(("-" if f < 0 else "") + term if not parts else (" - " if f < 0 else " + ") + term)
        return {"expr": "".join(parts)}

    def _place(self, f: dict) -> dict[str, list[float]]:
        """A frame in the part's own axes; directions along those axes are made exactly so."""
        b = self.local
        dot = lambda a, c: sum(x * y for x, y in zip(a, c))                            # noqa: E731
        rel = [f["origin"][i] - b["origin"][i] for i in range(3)]
        out = {"origin": [dot(rel, b[k]) for k in ("u", "v", "n")]}
        for name in ("u", "n"):
            d = [dot(f[name], b[k]) for k in ("u", "v", "n")]
            snap = [float(round(x)) for x in d]
            out[name] = snap if max(abs(x - y) for x, y in zip(d, snap)) < 1e-9 and any(snap) else d
        return out

    def _name(self, node: dict, word: str) -> str:
        return (node.get("name") or node["id"][0].upper() + node["id"][1:]) + word

    def _length_word(self, node: dict) -> str:
        return "Depth" if node["role"] == "cut" else "Height"

    def _names(self, node: dict) -> list[str]:
        out = [self._name(node, w) for w in ("Radius", "Width", "Length", "Angle", "Height", "Depth", "Offset")]
        for c in node["children"]:
            out += self._names(c)
        return out

    def _size(self, node: dict, key: str, value: float) -> float:
        """The size the person typed for this feature, or the one that was read."""
        return self.edits.get(node["id"], {}).get("sizes", {}).get(key, value)

    def _applied(self, node: dict, sizes: Any) -> None:
        extra = sorted(set(self.edits.get(node["id"], {}).get("sizes", {})) - set(sizes))
        if extra:
            raise ModellerError(f"{node.get('what') or node['id']} has no {extra[0]} of its own to change" + (f" (it has {', '.join(sorted(sizes))})" if sizes else "; it follows the part it belongs to"),
                                details={"parameter": f"candidate.edits.{node['id']}.sizes.{extra[0]}"})

    def _define(self, node: dict, word: str, value: float, kind: str, text: str) -> str:
        from . import params as PM
        value = self._size(node, {"Length": "depth", "Depth": "height"}.get(word, word.lower()), value)
        name = self.pre + self._name(node, word)
        PM.define(self.m, name, kind, value=value, description=text, group=self.group)
        return name

    def part(self, label: str, spec: dict, prism: dict | None) -> dict:
        from . import params as PM
        self.pre, self.group = _namespace(self.m, ["Overshoot", *self._names(spec)])
        self.overshoot = self.pre + "Overshoot"
        self.room = P.MAX_PARAMETERS - 2 - len(PM.specs_for(self.m)[0])
        PM.define(self.m, self.overshoot, "length", value=self.over, description="How far a tool passes beyond a face it cuts through; changes no geometry", group=self.group)
        # the object carries the part's place and direction; every sketch is then drawn in the part's own axes, where faces that belong together have the very same coordinates
        base = spec["frame"]
        self.local = base
        oid = self.m.add_object(label, category="reconstruction", transform={"pos": base["origin"], "rot": X.euler_from_axes(base["u"], base["n"])})
        if prism is not None:                                                          # a straight-sided footprint stays a profile with an extrude step, as it was: Profiler can refresh it
            H = self._define(spec, "Height", spec["dims"]["height"], "length", "Recovered extrusion height")
            bid = self.m.add_body(oid, {"kind": "profile", "profile": {"plane": "xy", "outer": prism["outline"]}}, name="Recovered extrusion")
            self.m.add_modifier(bid, "extrude", {"distance": {"expr": H}}, name="Extrude (recovered)")
            self._applied(spec, {"height"})
            ends = [({}, 0.0), ({H: 1.0}, spec["dims"]["height"])]
            self.made.append({"feature": spec["id"], "role": "base", "op": "extrude", "body": bid, "modifier": None, "params": {"height": H}, "source_faces": [], "alternatives": []})
        else:
            bid, ends, params = self._body(oid, spec, None, 0)
            self.made.append({"feature": spec["id"], "role": "base", "op": spec["op"], "body": bid, "modifier": None, "params": params, "source_faces": spec["source_faces"], "alternatives": spec["alternatives"]})
        self._children(oid, bid, spec, ends, 1)
        return {"object": oid, "body": bid}

    def _children(self, oid: str, bid: str, node: dict, ends: list, depth: int) -> None:
        known = list(ends)
        for c in node["children"]:
            if not c["enabled"] or not self.edits.get(c["id"], {}).get("enabled", True):
                continue
            tool, mine, params = self._body(oid, c, known if c["tied"] else None, depth)
            self.m.body(tool)["visible"] = False
            word = c.get("what") or c["id"]
            mid = self.m.add_modifier(bid, "boolean", {"operation": "union" if c["role"] == "add" else "subtract", "operand": tool}, name=("Add " if c["role"] == "add" else "Subtract ") + word)
            self.made.append({"feature": c["id"], "role": c["role"], "op": c["op"], "body": tool, "modifier": mid, "params": params, "source_faces": c["source_faces"], "alternatives": c["alternatives"]})
            if c["tied"] and c["op"] == "extrude":
                known += mine
            self._children(oid, tool, c, mine if c["op"] == "extrude" else [], depth + 1)

    def _plain(self, oid: str, node: dict, args: dict, depth: int) -> tuple[str, list, dict]:
        """A feature with its sizes as numbers: still editable one by one, but not tied to the rest of the part."""
        self.fixed.append(node.get("what") or node["id"])
        self._applied(node, node["dims"])
        node = {**node, "dims": {k: self._size(node, k, v) for k, v in node["dims"].items()}}
        sketch = {"frame": self._place(node["frame"]), **node["sketch"], **({"open": node["open"]} if node.get("open") else {})}
        title = f"Recovered {node.get('what') or node['id']}" + ("" if node["role"] == "base" else " (tool)")
        if node["op"] == "revolve":
            args["angle"] = node["dims"]["angle"]
            if node.get("turn_segments"):
                args["turn_segments"] = node["turn_segments"]
            return self.m.add_body(oid, {"kind": "sketch_revolve", "sketch": sketch, "args": args}, name=title), [], {}
        args.update({k: v for k, v in node["dims"].items() if k != "height"})
        lo, hi = node["start"], node["start"] + node["dims"]["height"]
        k = self.over * max(1, depth)
        if node.get("open"):
            args["margin"] = k
        args["start"] = lo - (k if node["passes"][0] else 0.0)
        args["height"] = hi + (k if node["passes"][1] else 0.0) - args["start"]
        return self.m.add_body(oid, {"kind": "sketch_extrude", "sketch": sketch, "args": args}, name=title), [], {}

    def _used(self, params: dict[str, str], args: dict[str, Any]) -> None:
        """SGEO evaluates at most 128 parameters and different formulas per model: count what a feature really added (see ``params.specs_for``)."""
        new = {f"{k == 'start'}:{v['expr']}" for k, v in args.items() if isinstance(v, dict) and v["expr"] not in params.values()} - self.formulas
        self.formulas |= new
        self.room -= len(params) + len(new)

    def _body(self, oid: str, node: dict, known: list | None, depth: int) -> tuple[str, list, dict]:
        """One feature as a body; returns its id, its two ends as formulas with their values, and its parameters."""
        params: dict[str, str] = {}
        args: dict[str, Any] = {} if node["segments"] or node["turn_segments"] or node["sketch"]["shape"] == "path" and node["sketch"]["outer"]["arcs"] else {"segments": self.segments}
        if node["segments"] and node["op"] == "extrude" and node["sketch"]["shape"] == "circle":
            args["round_segments"] = node["segments"]
        if self.room < len(node["dims"]) + 4:                                          # at most: its sizes, an offset, and three formulas for its two ends and its margin
            return self._plain(oid, node, args, depth)                                 # SGEO's bound is reached: this feature gets plain numbers, and is named in ``fixed``
        what = node.get("what") or node["id"]
        sketch = {"frame": self._place(node["frame"]), **node["sketch"], **({"open": node["open"]} if node.get("open") else {})}
        title = f"Recovered {what}" + ("" if node["role"] == "base" else " (tool)")
        if node["op"] == "revolve":
            params["angle"] = self._define(node, "Angle", node["dims"]["angle"], "angle", f"Recovered sweep of {what}")
            args["angle"] = {"expr": params["angle"]}
            if node.get("turn_segments"):
                args["turn_segments"] = node["turn_segments"]
            self._applied(node, params)
            self._used(params, args)
            return self.m.add_body(oid, {"kind": "sketch_revolve", "sketch": sketch, "args": args}, name=title), [], params
        for key in ("radius", "width", "depth"):
            if key in node["dims"]:
                params[key] = self._define(node, self.WORDS[key], node["dims"][key], "length", f"Recovered {self.WORDS[key].lower()} of {what}")
                args[key] = {"expr": params[key]}
        lo, hi = node["start"], node["start"] + node["dims"]["height"]
        tol = 1e-6 * max(abs(lo), abs(hi), node["dims"]["height"])
        find = lambda z: next((e for e, v in known if abs(v - z) <= tol), None) if known else None          # noqa: E731
        a, b = find(lo), find(hi)
        if a is None and b is None:
            if known:
                e0, v0 = known[0]
                if abs(lo - v0) > tol:
                    params["offset"] = self._define(node, "Offset", abs(lo - v0), "length", f"Recovered distance of {what} from the start of the feature it belongs to")
                    a = self._plus(e0, {params["offset"]: 1.0 if lo > v0 else -1.0})      # a length is never negative: the side it lies on is in the formula
                else:
                    a = e0
            else:
                a = {}
        if a is None or b is None:
            params["height"] = self._define(node, self._length_word(node), node["dims"]["height"], "length", f"Recovered {self._length_word(node).lower()} of {what}")
            own = {params["height"]: 1.0}
            if b is None:
                b = self._plus(a, own)                                                 # type: ignore[arg-type]
            else:
                a = self._plus(b, own, -1.0)
        self._applied(node, params)
        extra = {self.overshoot: float(max(1, depth))}
        if node.get("open"):
            args["margin"] = self._text(extra)
        start = self._plus(a, extra, -1.0) if node["passes"][0] else a
        stop = self._plus(b, extra) if node["passes"][1] else b
        args["start"], args["height"] = self._text(start), self._text(self._plus(stop, start, -1.0))
        if not known and node["start"] and not node["tied"]:                            # its own frame, but not starting at the frame's origin
            o, n = sketch["frame"]["origin"], sketch["frame"]["n"]
            sketch["frame"]["origin"] = [o[i] + n[i] * node["start"] for i in range(3)]
        self._used(params, args)
        return self.m.add_body(oid, {"kind": "sketch_extrude", "sketch": sketch, "args": args}, name=title), [(a, lo), (b, hi)], params


# ------------------------------------------------------------------------------------------------------------------- preview and validation
def build(candidate: dict, unit: str, *, segments: int = 96) -> tuple[Session, dict]:
    """The candidate as a real model in a scratch session (nothing of the user's is touched). Raises ModellerError if it cannot be built or is not a valid solid."""
    S = Session(Model("Recovered", unit))
    res = S.run("apply_reconstruction", {"candidate": candidate, "segments": segments}, source="reconstruction")
    return S, res["result"]


def body_triangles(S: Session, bid: str):
    """The body's triangles where they stand in the model (its object's place included)."""
    import numpy as np
    mat = X.world(S.model.d["objects"], S.model.body(bid)["object"])
    t = G.triangulate(S.state.bodies[bid].mesh)
    index = {k: i for i, k in enumerate(t["vertex_ids"])} if "vertex_ids" in t else None
    v = np.asarray(t["vertices"], dtype=float) @ np.asarray(mat)[:3, :3].T + np.asarray(mat)[:3, 3]
    tri = np.asarray(t["triangles"], dtype=np.int64)
    if index is not None and tri.dtype.kind not in "iu":
        tri = np.vectorize(index.get)(tri)
    return v, tri


GATES = {"chamfer": "mean symmetric Chamfer <= 1 tolerance (+ the input's sampling allowance, 2 x half the mean point spacing, when the input is only a point cloud)",
         "chamfer_p95": "95th-percentile symmetric distance <= 3 tolerances (+ 2 x the sampling allowance for a point cloud)",
         "explained": "at most 0.1% of the input lies farther than 3 tolerances from the rebuilt surface (nothing observed is left out)",
         "not_invented": "at most 0.1% of the rebuilt surface lies farther than 3 tolerances (a point cloud: or 4 x its allowance, if larger) from the input (nothing is added that was not observed)",
         "iou": "volume IoU >= 0.99 (only when both are closed solids)", "size": "each side of the bounding box within 1 tolerance (only when both are closed solids)", "valid": "the rebuilt body is a valid closed solid"}


def validate(candidate: dict, source: dict, *, unit: str, model_unit: str, tolerance: float, seed: int = 0, max_points: int = 40_000) -> dict:
    """Rebuild ``candidate`` on a scratch model and compare it with the input. The candidate is *validated* only if every gate that can be measured passes; the numbers are reported
    separately and never combined into a score. Raises nothing for a failed comparison: the failure is the result."""
    import numpy as np
    from .. import recon_features as RF
    try:
        S, made = build(candidate, model_unit)
    except ModellerError as exc:
        return {"state": "candidate", "built": False, "reason": str(exc), "details": exc.details if hasattr(exc, "details") else None, "gates": GATES, "passed": False}
    bid = made["body"]
    rep = S.state.reports.get(bid) or {}
    v, tri = body_triangles(S, bid)
    cloud = RF.load(source, RF._METERS[unit] / RF._METERS[model_unit], np.random.default_rng(seed), max_points)
    d = RF.compare(v, tri, cloud, tolerance=tolerance)
    vi = None
    if cloud.closed and cloud.vertices is not None:
        vi = RF.iou(v, tri, cloud.vertices, cloud.faces)
    size = None
    if vi is not None:
        size = float(np.abs(np.r_[v.min(axis=0) - cloud.vertices.min(axis=0), v.max(axis=0) - cloud.vertices.max(axis=0)]).max())
    checks = {"valid": bool(rep.get("ok")), "chamfer": d["chamfer"] <= tolerance + d["sampling_allowance"], "chamfer_p95": d["chamfer_p95"] <= 3 * tolerance + 2 * d["sampling_allowance"],
              "explained": d["input_unexplained"] <= 0.001, "not_invented": d["rebuilt_unsupported"] <= 0.001, "iou": (vi >= 0.99) if vi is not None else None,
              "size": (size <= tolerance) if size is not None else None}
    measurable = [k for k, ok in checks.items() if ok is not None]
    passed = all(checks[k] for k in measurable)
    return {"state": "validated" if passed else "candidate", "built": True, "passed": passed, "gates": GATES, "checks": checks,
            "metrics": {"chamfer": d["chamfer"], "chamfer_p95": d["chamfer_p95"], "hausdorff": d["hausdorff"], "resolution_floor": d["resolution_floor"], "sampling_allowance": d["sampling_allowance"], "reach": d["reach"], "input_unexplained": d["input_unexplained"], "rebuilt_unsupported": d["rebuilt_unsupported"],
                                                        "directional_hausdorff_input": d["directional_hausdorff_input"], "directional_hausdorff_rebuilt": d["directional_hausdorff_rebuilt"], "iou": vi, "largest_size_error": size, "iou_note": None if vi is not None else "unavailable: the input is not a closed mesh"},
            "tolerance": tolerance, "rebuilt": {"faces": int(len(tri)), "class": rep.get("class"), "volume": rep.get("volume")}, "unit": model_unit}
