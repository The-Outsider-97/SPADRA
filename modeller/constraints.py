"""Operations for 3D constraints, dimensions and pinning. The maths is in ``solver``; the model only stores what was asked for."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from . import solver as SV
from .errors import ModellerError, ModellerNotFound
from .model import Model, finite, is_expr
from .ops import _req, val
from .session import Session, op

FIELDS = ("a", "b", "u", "v", "axis", "object", "move")


def _build(m: Model, a: dict, *, dimension: bool) -> dict:
    kind = _req(a, "kind")
    rec: dict[str, Any] = {"kind": kind, "enabled": bool(a.get("enabled", True)), "name": str(a.get("name") or SV.KINDS.get(kind, {}).get("label", kind))}
    for k in FIELDS:
        if a.get(k) is not None:
            rec[k] = deepcopy(a[k])
    spec = SV.KINDS.get(kind)
    if spec and spec["value"]:
        v = a.get("value")
        driving = bool(a.get("driving", True)) if dimension else True
        if v is None and driving and not spec.get("optional_value") and not spec.get("measure_only") and (dimension or kind in ("distance", "angle", "axis_distance")):
            raise ModellerError("%s needs a value (a number or a formula)" % spec["label"])
        if v is not None:
            rec["args"] = {"value": val(v) if not isinstance(v, (int, float)) or isinstance(v, bool) else finite(v, "value")}
    elif a.get("value") is not None:
        raise ModellerError("%s has no number" % (spec["label"] if spec else kind))
    if dimension:
        rec["driving"] = bool(a.get("driving", True)) and not (spec or {}).get("measure_only")
        if a.get("expect") is not None:
            rec["expect"] = finite(a["expect"], "expect")
            rec["tolerance"] = finite(a.get("tolerance", 1e-6), "tolerance")
    SV.check_spec(m, rec, dimension=dimension)
    return rec


def _put(m: Model, table: str, rec: dict, prefix: str) -> str:
    cid = m.next_id(prefix)
    rec["id"] = cid
    m.d[table][cid] = rec
    return cid


@op("add_constraint", "Add constraint")
def add_constraint(m: Model, a: dict, S: Session):
    rec = _build(m, a, dimension=False)
    if SV.KINDS[rec["kind"]].get("measure_only"):
        raise ModellerError("%s is a measurement: add it as a dimension" % SV.KINDS[rec["kind"]]["label"])
    return {"constraint": _put(m, "constraints", rec, "c")}


@op("add_dimension", "Add dimension")
def add_dimension(m: Model, a: dict, S: Session):
    return {"dimension": _put(m, "dimensions", _build(m, a, dimension=True), "d")}


def _find(m: Model, cid: str) -> tuple[str, dict]:
    for table in ("constraints", "dimensions"):
        if cid in m.d[table]:
            return table, m.d[table][cid]
    raise ModellerNotFound("there is no constraint or dimension %s" % cid)


@op("edit_constraint", "Edit constraint")
def edit_constraint(m: Model, a: dict, S: Session):
    """Change a constraint or dimension: its value (number or formula), driving/reference, enabled, name, expected value, or the object it may move."""
    table, rec = _find(m, _req(a, "id"))
    trial = deepcopy(rec)
    if "value" in a:
        if not SV.value_type(rec["kind"]):
            raise ModellerError("this has no number to change")
        v = a["value"]
        trial.setdefault("args", {})["value"] = finite(v, "value") if isinstance(v, (int, float)) and not isinstance(v, bool) else val(v)
    for k in ("name", "enabled", "driving", "expect", "tolerance", "move", "axis"):
        if k in a:
            trial[k] = a[k]
    if table == "dimensions" and trial.get("driving") and SV.KINDS[trial["kind"]].get("measure_only"):
        raise ModellerError("a size is a measurement and cannot drive")
    SV.check_spec(m, trial, dimension=(table == "dimensions"))
    m.d[table][rec["id"]] = trial
    return {"id": rec["id"]}


@op("remove_constraint", "Remove constraint")
def remove_constraint(m: Model, a: dict, S: Session):
    table, rec = _find(m, _req(a, "id"))
    del m.d[table][rec["id"]]
    return {"removed": rec["id"]}


@op("pin_object", "Pin object")
def pin_object(m: Model, a: dict, S: Session):
    """A pinned object is never moved by the solver (it is an anchor the rest is solved around)."""
    o = m.object(_req(a, "object"))
    o["meta"]["fixed"] = bool(a.get("pinned", True))
    if not o["meta"]["fixed"]:
        del o["meta"]["fixed"]
    return {"object": o["id"], "pinned": bool(a.get("pinned", True))}


@op("constraints", "Constraints", mutates=False)
def q_constraints(m: Model, a: dict, S: Session):
    ev = S.state.ev
    F = SV.Frame(m, S.state)
    out = []
    for table in ("constraints", "dimensions"):
        for cid, rec in m.d[table].items():
            row: dict[str, Any] = {"id": cid, "table": table, "kind": rec["kind"], "label": SV.KINDS[rec["kind"]]["label"], "name": rec.get("name"), "enabled": rec.get("enabled", True),
                                   "move": rec.get("move"), "driving": rec.get("driving"), "value": None, "measured": None, "status": "ok"}
            if SV.value_type(rec["kind"]) and (rec.get("args") or {}).get("value") is not None:
                row["value"] = SV._target(rec, ev)
                row["expression"] = rec["args"]["value"]["expr"] if is_expr(rec["args"]["value"]) else None
            try:
                row["measured"] = SV.measure(rec, F)
            except (ModellerError, KeyError) as exc:
                row["status"] = "broken"
                row["problem"] = str(exc)
            if table == "dimensions" and rec.get("expect") is not None and row["measured"] is not None and abs(row["measured"] - rec["expect"]) > rec.get("tolerance", 1e-6):
                row["status"] = "violated"
                row["problem"] = "measures %.6g, expected %.6g" % (row["measured"], rec["expect"])
            out.append(row)
    pinned = [oid for oid, o in m.d["objects"].items() if (o.get("meta") or {}).get("fixed")]
    return {"items": out, "pinned": pinned, "freedom": SV.degrees_of_freedom(m, S.state, ev), "solve": S.state.solve, "kinds": {k: {kk: vv for kk, vv in v.items()} for k, v in SV.KINDS.items()}}
