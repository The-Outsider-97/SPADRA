"""Recovered features as real Modeller geometry: one atomic operation that builds an editable part from a ``recon_features`` candidate, and the comparison that decides whether the
rebuilt part may be called *validated*.

The operation ``apply_reconstruction`` creates, in a single transaction (``Session.run`` clones the model first and restores it if anything fails or the result is invalid):

* named parameters ``BaseHeight``, ``Overshoot``, ``Hole<k>Radius`` and ``Hole<k>Depth`` (so a recovered dimension is edited like any other, and a confirmed value can be locked);
* a profile body for the footprint with an ``extrude`` modifier bound to ``BaseHeight``;
* for each hole a hidden cylinder tool body placed on the hole's axis and a ``boolean`` *subtract* modifier on the base body, bound to the hole's parameters. A through hole's tool
  overshoots both faces by ``Overshoot`` and a blind hole's tool overshoots its open face, so no sliver face is left on a cap.

Nothing here guesses: a candidate that is not a finite, right-handed, unit-consistent prism-with-holes is refused with the reason, and the model is left as it was.
"""
from __future__ import annotations

import math
from typing import Any

from . import geom as G
from . import xform as X
from .errors import ModellerError
from .model import Model
from .session import Session, op

STATES = ("candidate", "validated", "accepted")
MAX_HOLES = 200
MAX_BOSSES = 200
MAX_SEGMENTS = 256


def _shown(v: Any) -> Any:
    """A value as it may appear in an error: JSON cannot carry NaN or an infinity, so those are shown as text rather than crashing the reply."""
    if isinstance(v, float) and not math.isfinite(v):
        return repr(v)
    return v


def _vec(v: Any, what: str, n: int = 3) -> list[float]:
    if not isinstance(v, (list, tuple)) or len(v) != n or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or abs(x) > 1e12 for x in v):
        raise ModellerError(f"{what} must be {n} finite numbers", details={"parameter": what})
    return [float(x) for x in v]


def _number(v: Any, what: str, *, positive: bool = True) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 1e12 or (positive and v <= 0):
        raise ModellerError(f"{what} must be a finite number" + (" greater than zero" if positive else ""), details={"parameter": what, "actual": _shown(v)})
    return float(v)


def check_candidate(c: Any, unit: str) -> dict:
    """The candidate, validated and normalised, or a ModellerError that names what is wrong."""
    if not isinstance(c, dict) or c.get("kind") != "prism_with_holes":
        raise ModellerError("a reconstruction candidate is a prism_with_holes", details={"parameter": "candidate.kind", "actual": _shown((c or {}).get("kind")) if isinstance(c, dict) else type(c).__name__})
    if c.get("unit") != unit:
        raise ModellerError(f"the candidate is in {c.get('unit')!r} but the model is in {unit!r}; nothing is converted silently", details={"parameter": "candidate.unit", "expected": unit})
    f = c.get("frame") or {}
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
    base = c.get("base") or {}
    outline = base.get("outline")
    if not isinstance(outline, list) or not 3 <= len(outline) <= 256:
        raise ModellerError("the footprint needs 3 to 256 corners", details={"parameter": "candidate.base.outline"})
    outline = [_vec(p, f"candidate.base.outline[{i}]", 2) for i, p in enumerate(outline)]
    height = _number(base.get("height"), "candidate.base.height")
    holes = c.get("holes") or []
    if not isinstance(holes, list) or len(holes) > MAX_HOLES:
        raise ModellerError(f"at most {MAX_HOLES} holes", details={"parameter": "candidate.holes"})
    out = []
    for k, h in enumerate(holes):
        p = f"candidate.holes[{k}]"
        if not isinstance(h, dict) or h.get("kind") not in ("through", "blind") or h.get("from") not in ("top", "bottom"):
            raise ModellerError(f"{p} needs kind through|blind and from top|bottom", details={"parameter": p})
        r, d = _number(h.get("radius"), p + ".radius"), _number(h.get("depth"), p + ".depth")
        if d > height * (1 + 1e-9):
            raise ModellerError(f"{p} is deeper ({d:g}) than the part is high ({height:g})", details={"parameter": p + ".depth", "expected": f"<= {height:g}", "actual": _shown(d)})
        out.append({"id": str(h.get("id") or f"hole{k + 1}"), "kind": h["kind"], "from": h["from"], "center": _vec(h.get("center"), p + ".center", 2), "radius": r, "depth": d})
    bosses = c.get("bosses") or []
    if not isinstance(bosses, list) or len(bosses) > MAX_BOSSES:
        raise ModellerError(f"at most {MAX_BOSSES} bosses", details={"parameter": "candidate.bosses"})
    bout = []
    for k, b in enumerate(bosses):
        p = f"candidate.bosses[{k}]"
        if not isinstance(b, dict) or b.get("from") not in ("top", "bottom"):
            raise ModellerError(f"{p} needs from top|bottom", details={"parameter": p})
        bout.append({"id": str(b.get("id") or f"boss{k + 1}"), "from": b["from"], "center": _vec(b.get("center"), p + ".center", 2), "radius": _number(b.get("radius"), p + ".radius"),
                     "height": _number(b.get("height"), p + ".height")})
    return {"origin": o, "u": u, "v": v, "n": n, "outline": outline, "height": height, "holes": out, "bosses": bout}


@op("apply_reconstruction", "Apply recovered features")
def apply_reconstruction(m: Model, a: dict, S: Session):
    c = check_candidate(a.get("candidate"), m.unit)
    state = a.get("state", "candidate")
    if state not in STATES:
        raise ModellerError(f"state must be one of {', '.join(STATES)}", details={"parameter": "state", "actual": _shown(state)})
    segments = a.get("segments", 96)
    if isinstance(segments, bool) or not isinstance(segments, int) or not 8 <= segments <= MAX_SEGMENTS:
        raise ModellerError(f"segments must be a whole number from 8 to {MAX_SEGMENTS}", details={"parameter": "segments", "actual": _shown(segments)})
    prefix = str(a.get("name") or "Recovered part")[:60]
    H = c["height"]
    over = _number(a.get("overshoot", max(0.05 * H, 1e-6)), "overshoot")
    from . import params as PM
    PM.define(m, "BaseHeight", "length", value=H, description="Recovered extrusion height", group="Recovered")
    PM.define(m, "Overshoot", "length", value=over, description="How far a tool passes beyond a face it cuts through; changes no geometry", group="Recovered")
    oid = m.add_object(prefix, category="reconstruction")
    bid = m.add_body(oid, {"kind": "profile", "profile": {"plane": {"origin": c["origin"], "u": c["u"], "v": c["v"]}, "outer": c["outline"]}}, name="Recovered extrusion")
    m.add_modifier(bid, "extrude", {"distance": {"expr": "BaseHeight"}}, name="Extrude (recovered)")
    n = c["n"]
    made = []
    made_bosses: list[dict] = []
    for k, h in enumerate(c["holes"], start=1):
        rk, dk = f"Hole{k}Radius", f"Hole{k}Depth"
        PM.define(m, rk, "length", value=h["radius"], description=f"Recovered radius of {h['id']}", group="Recovered")
        if h["kind"] == "blind":
            PM.define(m, dk, "length", value=h["depth"], description=f"Recovered depth of {h['id']}", group="Recovered")
        cw = [c["origin"][i] + h["center"][0] * c["u"][i] + h["center"][1] * c["v"][i] for i in range(3)]            # the axis at the lower cap
        if h["from"] == "top":
            start = [cw[i] + n[i] * (H + over) for i in range(3)]
            direction = [-x for x in n]
        else:
            start = [cw[i] - n[i] * over for i in range(3)]
            direction = list(n)
        height_expr = "BaseHeight + 2 * Overshoot" if h["kind"] == "through" else f"{dk} + Overshoot"
        tr = {"pos": start, "rot": X.euler_from_axes(c["u"], direction)}
        tool_o = m.add_object(f"{prefix} - {h['id']} tool", parent=None, transform=tr, category="reconstruction")
        tool_b = m.add_body(tool_o, {"kind": "cylinder", "args": {"radius": {"expr": rk}, "height": {"expr": height_expr}, "segments": segments, "height_segments": 1}}, name=f"Recovered {h['id']} (tool)")
        m.body(tool_b)["visible"] = False
        mid = m.add_modifier(bid, "boolean", {"operation": "subtract", "operand": tool_b}, name=f"Subtract {h['id']}")
        made.append({"hole": h["id"], "tool_body": tool_b, "modifier": mid, "radius_param": rk, "depth_param": dk if h["kind"] == "blind" else None})
    for k, bs in enumerate(c["bosses"], start=1):
        rk, hk = f"Boss{k}Radius", f"Boss{k}Height"
        PM.define(m, rk, "length", value=bs["radius"], description=f"Recovered radius of {bs['id']}", group="Recovered")
        PM.define(m, hk, "length", value=bs["height"], description=f"Recovered height of {bs['id']} above the cap it stands on", group="Recovered")
        cw = [c["origin"][i] + bs["center"][0] * c["u"][i] + bs["center"][1] * c["v"][i] for i in range(3)]
        if bs["from"] == "top":                                                                  # the tool starts Overshoot inside the part so no sliver face is left at the foot
            start = [cw[i] + n[i] * (H - over) for i in range(3)]
            direction = list(n)
        else:
            start = [cw[i] + n[i] * over for i in range(3)]
            direction = [-x for x in n]
        tr = {"pos": start, "rot": X.euler_from_axes(c["u"], direction)}
        tool_o = m.add_object(f"{prefix} - {bs['id']} tool", parent=None, transform=tr, category="reconstruction")
        tool_b = m.add_body(tool_o, {"kind": "cylinder", "args": {"radius": {"expr": rk}, "height": {"expr": f"{hk} + Overshoot"}, "segments": segments, "height_segments": 1}}, name=f"Recovered {bs['id']} (tool)")
        m.body(tool_b)["visible"] = False
        mid = m.add_modifier(bid, "boolean", {"operation": "union", "operand": tool_b}, name=f"Add {bs['id']}")
        made_bosses.append({"boss": bs["id"], "tool_body": tool_b, "modifier": mid, "radius_param": rk, "height_param": hk})
    m.object(oid)["meta"]["reconstruction"] = {"schema": "spadra.recon_features/1", "state": state, "kind": "prism_with_holes", "holes": [h["id"] for h in c["holes"]], "bosses": [b["id"] for b in c["bosses"]],
                                               "evidence": a.get("evidence") if isinstance(a.get("evidence"), dict) else None}
    return {"object": oid, "body": bid, "holes": made, "bosses": made_bosses, "state": state}


# ------------------------------------------------------------------------------------------------------------------- preview and validation
def build(candidate: dict, unit: str, *, segments: int = 96) -> tuple[Session, dict]:
    """The candidate as a real model in a scratch session (nothing of the user's is touched). Raises ModellerError if it cannot be built or is not a valid solid."""
    S = Session(Model("Recovered", unit))
    res = S.run("apply_reconstruction", {"candidate": candidate, "segments": segments}, source="reconstruction")
    return S, res["result"]


def body_triangles(S: Session, bid: str):
    import numpy as np
    t = G.triangulate(S.state.bodies[bid].mesh)
    index = {k: i for i, k in enumerate(t["vertex_ids"])} if "vertex_ids" in t else None
    v = np.asarray(t["vertices"], dtype=float)
    tri = np.asarray(t["triangles"], dtype=np.int64)
    if index is not None and tri.dtype.kind not in "iu":
        tri = np.vectorize(index.get)(tri)
    return v, tri


GATES = {"chamfer": "mean symmetric Chamfer <= 1 tolerance (+ the input's sampling allowance, 2 x half the mean point spacing, when the input is only a point cloud)",
         "chamfer_p95": "95th-percentile symmetric distance <= 3 tolerances (+ 2 x the sampling allowance for a point cloud)",
         "explained": "at most 0.1% of the input lies farther than 3 tolerances from the rebuilt surface (nothing observed is left out)",
         "not_invented": "at most 0.1% of the rebuilt surface lies farther than 3 tolerances (a point cloud: or 4 x its allowance, if larger) from the input (nothing is added that was not observed)",
         "iou": "volume IoU >= 0.99 (only when both are closed solids)", "valid": "the rebuilt body is a valid closed solid"}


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
    checks = {"valid": bool(rep.get("ok")), "chamfer": d["chamfer"] <= tolerance + d["sampling_allowance"], "chamfer_p95": d["chamfer_p95"] <= 3 * tolerance + 2 * d["sampling_allowance"],
              "explained": d["input_unexplained"] <= 0.001, "not_invented": d["rebuilt_unsupported"] <= 0.001, "iou": (vi >= 0.99) if vi is not None else None}
    measurable = [k for k, ok in checks.items() if ok is not None]
    passed = all(checks[k] for k in measurable)
    return {"state": "validated" if passed else "candidate", "built": True, "passed": passed, "gates": GATES, "checks": checks,
            "metrics": {"chamfer": d["chamfer"], "chamfer_p95": d["chamfer_p95"], "hausdorff": d["hausdorff"], "resolution_floor": d["resolution_floor"], "sampling_allowance": d["sampling_allowance"], "reach": d["reach"], "input_unexplained": d["input_unexplained"], "rebuilt_unsupported": d["rebuilt_unsupported"],
                                                        "directional_hausdorff_input": d["directional_hausdorff_input"], "directional_hausdorff_rebuilt": d["directional_hausdorff_rebuilt"], "iou": vi, "iou_note": None if vi is not None else "unavailable: the input is not a closed mesh"},
            "tolerance": tolerance, "rebuilt": {"faces": int(len(tri)), "class": rep.get("class"), "volume": rep.get("volume")}, "unit": model_unit}
