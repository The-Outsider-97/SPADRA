"""Operations on NURBS surface bodies: create (from a control net, a surface of revolution or extrusion, interpolated points, skinned curves, or an exact
sphere/cylinder/cone/torus), move control points and weights, refine (insert knots), and evaluate (point, tangents, normal) at a parameter."""
from __future__ import annotations

from copy import deepcopy

from . import geom as G
from . import nurbs as NB
from .errors import ModellerError
from .model import Model, finite
from .ops import _args_for, _req, _vec, val
from .modifiers import BASES
from .session import Session, op


def _curve(spec) -> NB.Curve:
    """A curve given as a full {degree, knots, points, weights}, as points to pass through {through, degree}, or as an exact arc {arc: {...}}."""
    if not isinstance(spec, dict):
        raise ModellerError("a curve is {points, degree?, knots?, weights?}, {through: [points], degree?} or {arc: {center, x_axis, y_axis, radius, start, end}}")
    if "arc" in spec:
        a = spec["arc"]
        return NB.arc(a.get("center", [0, 0, 0]), a.get("x_axis", [1, 0, 0]), a.get("y_axis", [0, 1, 0]), finite(_req(a, "radius"), "radius"), finite(a.get("start", 0), "start"), finite(a.get("end", 360), "end"))
    if "through" in spec:
        return NB.interpolate_curve(spec["through"], int(spec.get("degree", 3)))
    return NB.Curve.from_dict(spec)


def _surface(m: Model, bid: str) -> tuple[dict, NB.Surface]:
    b = m.body(bid)
    if b["base"]["kind"] != "nurbs":
        raise ModellerError("this body is a %s, not a NURBS surface" % b["base"]["kind"], details={"body": bid})
    return b, NB.Surface.from_dict(b["base"]["surface"])


@op("create_nurbs", "Create NURBS surface")
def create_nurbs(m: Model, a: dict, S: Session):
    method = a.get("method", "primitive")
    if method == "primitive":
        size = a.get("size") or {}
        surf = NB.primitive(str(_req(a, "shape")), {k: finite(v, k) for k, v in size.items()})
    elif method == "control_net":
        surf = NB.Surface.from_dict(_req(a, "surface"))
    elif method == "revolve":
        surf = NB.revolve(_curve(_req(a, "curve")), _vec(a, "axis_point", [0, 0, 0]), _vec(a, "axis_dir", [0, 0, 1]), finite(a.get("angle", 360), "angle"))
    elif method == "extrude":
        surf = NB.extrude(_curve(_req(a, "curve")), _vec(a, "direction") or [0, 0, 1])
    elif method == "interpolate":
        surf = NB.interpolate_surface(_req(a, "grid"), int(a.get("degree_u", 3)), int(a.get("degree_v", 3)))
    elif method == "skin":
        curves = _req(a, "curves")
        if not isinstance(curves, list):
            raise ModellerError("'curves' is a list of curves")
        surf = NB.skin([_curve(c) for c in curves], int(a.get("degree_v", 3)))
    else:
        raise ModellerError("unknown method %r (use primitive, control_net, revolve, extrude, interpolate or skin)" % method)
    given = {k: a[k] for k in ("u_samples", "v_samples") if a.get(k) is not None}
    oid = a.get("object") or m.add_object(str(a.get("name") or "NURBS surface"), parent=a.get("parent"), transform=({"pos": _vec(a, "position")} if a.get("position") else None))
    bid = m.add_body(oid, {"kind": "nurbs", "surface": surf.to_dict(), "args": _args_for(BASES["nurbs"]["args"], given)}, name=str(a.get("body_name") or "NURBS surface"))
    NB.tessellate(surf, int(given.get("u_samples", 24)), int(given.get("v_samples", 24)))          # refuses a sampling that is too large before anything is stored
    out = {"object": oid, "body": bid, "control_points": [surf.nu, surf.nv], "degree": [surf.degree_u, surf.degree_v], "domain": [list(surf.domain_u), list(surf.domain_v)]}
    if method == "interpolate":
        tu, tv = NB.grid_parameters([[tuple(p) for p in r] for r in a["grid"]])
        out["passes_through_at"] = {"u": tu, "v": tv}                         # the parameters at which the surface meets the rows and columns of the grid
    return out


@op("nurbs_edit", "Move NURBS control points")
def nurbs_edit(m: Model, a: dict, S: Session):
    b, surf = _surface(m, _req(a, "body"))
    changes = _req(a, "points")
    if not isinstance(changes, list) or not changes:
        raise ModellerError("'points' is a list of {i, j, point?, weight?}")
    d = surf.to_dict()
    for c in changes:
        i, j = c.get("i"), c.get("j")
        if not (isinstance(i, int) and isinstance(j, int) and 0 <= i < surf.nu and 0 <= j < surf.nv):
            raise ModellerError("control point (%r, %r) does not exist: i is 0 to %d, j is 0 to %d" % (i, j, surf.nu - 1, surf.nv - 1))
        if c.get("point") is not None:
            d["points"][i][j] = [finite(x, "point") for x in c["point"]]
        if c.get("weight") is not None:
            d["weights"][i][j] = finite(c["weight"], "weight")
    NB.Surface.from_dict(d)                                                  # validates (weights above zero, three coordinates)
    b["base"]["surface"] = d
    return {"body": b["id"], "moved": len(changes)}


@op("nurbs_refine", "Refine NURBS surface")
def nurbs_refine(m: Model, a: dict, S: Session):
    b, surf = _surface(m, _req(a, "body"))
    knots = _req(a, "knots")
    if not isinstance(knots, list) or not knots:
        raise ModellerError("'knots' is a list of parameter values to insert")
    out = surf.refined(str(_req(a, "direction")), [finite(k, "knot") for k in knots])
    b["base"]["surface"] = out.to_dict()
    return {"body": b["id"], "control_points": [out.nu, out.nv]}


@op("nurbs_evaluate", "Evaluate NURBS surface", mutates=False)
def nurbs_evaluate(m: Model, a: dict, S: Session):
    b, surf = _surface(m, _req(a, "body"))
    (u0, u1), (v0, v1) = surf.domain_u, surf.domain_v
    u, v = finite(a.get("u", (u0 + u1) / 2), "u"), finite(a.get("v", (v0 + v1) / 2), "v")
    if not (u0 <= u <= u1 and v0 <= v <= v1):
        raise ModellerError("(u, v) is outside the surface: u is %g to %g, v is %g to %g" % (u0, u1, v0, v1))
    p, du, dv = surf.evaluate(u, v)
    return {"body": b["id"], "point": list(p), "du": list(du), "dv": list(dv), "normal": surf.normal(u, v), "domain": [[u0, u1], [v0, v1]], "space": "the body's own (object) space"}
