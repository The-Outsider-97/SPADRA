"""Modeller's parameters: typed, scoped, unit-aware, over SGEO's safe expression engine (``sgeo.parameters.ParameterGraph``).

Nothing here evaluates code. A formula is parsed and checked by SGEO's allow-listed AST evaluator (physical dimensions, cycle detection, bounds, resource
limits) - the same engine Profiler and SPADRA's families use. Internal values there are SI; this module converts at the boundary so a person sees the model
unit (length, area, volume) and degrees (angle).

Two kinds of parameter, deliberately separate:

* **numeric** (length, angle, number, integer, boolean, area, volume, vector): literals or formulas, evaluated by the graph;
* **typed references** (material, color, geometry_ref, element_ref): validated values that are never operands of arithmetic and never executable. SGEO's own
  reference types require UUIDs, which Modeller's short ids are not, so these live in Modeller's layer. A ``color`` may follow a *rule* (a condition or a
  gradient over a number the graph computes); the colour itself is chosen here, not by an expression.

**Scopes.** A parameter belongs to the document or to one owner (an object, a component, a modifier, a family/type/instance holder). The stored key is
``Name`` for the document and ``Name__<owner id>`` otherwise, which is also how a formula can name one explicitly (``Width__o3``). A bare name in a formula
resolves nearest first: the modifier, then its body's object, then that object's parents (nested components), then the document. An instance override
(``overrides``) changes the value for one evaluation only; the stored definition is untouched.

A **binding** is a numeric argument of a base shape or modifier given as ``{"expr": "FloorCount * FloorHeight"}``. Each binding becomes a hidden graph
parameter, so geometry follows the same dependency order, cycle detection and unit checks as any other formula.
"""
from __future__ import annotations

import io
import math
import re
import tokenize
from typing import Any, Mapping

from src.utils.spatial_formats.common import units as U
from src.utils.spatial_formats.common.errors import ValidationError
from src.utils.spatial_formats.sgeo import parameters as P

from . import geom as G
from .errors import ModellerConflict, ModellerError, ModellerNotFound
from .model import Model, is_expr, sanitize_name

NUMERIC = ("length", "angle", "number", "integer", "boolean", "area", "volume")
REFERENCE = ("material", "color", "geometry_ref", "element_ref")
TYPES = NUMERIC + ("vector",) + REFERENCE
SCOPES = ("document", "object", "component", "modifier", "family", "type", "instance", "shared")
OWNED = ("object", "component", "modifier", "family", "type", "instance")
MAX_PARAMS = 400
BIND_PREFIX = "_bind_"
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def factor(unit: str, ptype: str) -> float:
    if ptype in ("length", "vector"):
        return U.METERS_PER_UNIT[unit]
    if ptype == "area":
        return U.METERS_PER_UNIT[unit] ** 2
    if ptype == "volume":
        return U.METERS_PER_UNIT[unit] ** 3
    if ptype == "angle":
        return math.pi / 180.0
    return 1.0


def to_si(unit: str, ptype: str, value: float) -> float:
    return float(value) * factor(unit, ptype)


def from_si(unit: str, ptype: str, value: float) -> float:
    """Back to the model unit, rounded to 12 significant digits (a metre round trip would otherwise leave 79.99999999999999 where 80 was meant)."""
    return float("%.12g" % (float(value) / factor(unit, ptype)))


def key_of(name: str, scope: str, owner: str | None) -> str:
    return name if scope in ("document", "shared") or owner is None else "%s__%s" % (name, owner)


# ------------------------------------------------------------------------------------------------------ formula text helpers
def rewrite(expr: str, mapping: Mapping[str, str]) -> str:
    """Replace whole identifiers in a formula (``mapping``: old -> new) without touching function names, numbers or units that merely look alike."""
    if not mapping or "\n" in expr:
        return expr
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(expr).readline))
    except (tokenize.TokenError, IndentationError):
        return expr
    out, last = [], 0
    for i, t in enumerate(toks):
        if t.type == tokenize.NAME and t.string in mapping:
            nxt = toks[i + 1] if i + 1 < len(toks) else None
            if nxt is not None and nxt.type == tokenize.OP and nxt.string == "(":              # a function call, not a parameter
                continue
            out.append(expr[last:t.start[1]])
            out.append(mapping[t.string])
            last = t.end[1]
    out.append(expr[last:])
    return "".join(out)


def names_in(expr: str) -> set[str]:
    try:
        return set(P.expression_dependencies(expr))
    except ValidationError:
        return set()


# ------------------------------------------------------------------------------------------------------------------ owners
def owner_chain(model: Model, owner: str | None) -> list[str]:
    """Owners from nearest to farthest for name resolution: modifier, its body's object, that object's parents."""
    d = model.d
    chain: list[str] = []
    oid = None
    if owner in d["modifiers"]:
        chain.append(owner)
        oid = d["bodies"][d["modifiers"][owner]["body"]]["object"]
    elif owner in d["bodies"]:
        oid = d["bodies"][owner]["object"]
    elif owner in d["objects"]:
        oid = owner
    elif owner is not None:
        chain.append(owner)
    while oid is not None and oid in d["objects"]:
        chain.append(oid)
        oid = d["objects"][oid]["parent"]
    return chain


def _scope_map(model: Model, owner: str | None) -> dict[str, str]:
    """bare name -> full key, for the parameters visible from ``owner`` (nearest wins)."""
    visible: dict[str, str] = {}
    by_owner: dict[str, dict[str, str]] = {}
    for key, p in model.d["params"].items():
        if p["scope"] in OWNED and p.get("owner"):
            by_owner.setdefault(p["owner"], {})[p["name"]] = key
    for o in reversed(owner_chain(model, owner)):                       # farthest first, nearer owners override
        visible.update(by_owner.get(o, {}))
    return {bare: key for bare, key in visible.items() if bare != key}


# ----------------------------------------------------------------------------------------------------------- argument types
def arg_spec(kind_args: Mapping[str, Any], arg: str) -> str:
    """The declared type of one argument of a base shape or modifier (a ``(type, default)`` pair or a dict with ``type``)."""
    s = kind_args.get(arg)
    if s is None:
        return "number"
    return s[0] if isinstance(s, tuple) else s["type"]


def _owner_args(model: Model):
    """Yield (owner id, owner record, args registry, args dict) for every base shape and modifier."""
    from . import modifiers as M
    for bid, b in model.d["bodies"].items():
        base = b["base"]
        reg = G.PRIMITIVES.get(base["kind"], {}).get("args") or M.BASES.get(base["kind"], {}).get("args") or {}
        yield bid, b, reg, base.get("args") or {}
    for mid, m in model.d["modifiers"].items():
        yield mid, m, (M.MODIFIERS.get(m["kind"]) or {}).get("args") or {}, m["args"]
    from . import solver as SV
    for table in ("constraints", "dimensions"):
        for cid, rec in model.d[table].items():
            t = SV.value_type(rec["kind"])
            if t:
                yield cid, rec, {"value": (t, None)}, rec.setdefault("args", {})


def bind_name(owner: str, arg: str, index: int | None = None) -> str:
    return "%s%s__%s%s" % (BIND_PREFIX, owner, arg, "" if index is None else "_%d" % index)


def bindings(model: Model) -> list[dict[str, Any]]:
    out = []
    for owner, rec, reg, args in _owner_args(model):
        for arg, val in args.items():
            t = arg_spec(reg, arg)
            if is_expr(val):
                out.append({"owner": owner, "arg": arg, "index": None, "expr": val["expr"], "type": t})
            elif isinstance(val, list):
                comp = "position" if t == "vec3l" else "number"
                for i, c in enumerate(val):
                    if is_expr(c):
                        out.append({"owner": owner, "arg": arg, "index": i, "expr": c["expr"], "type": comp})
    return out


# -------------------------------------------------------------------------------------------------------------- the graph
class Evaluation:
    """What a model's parameters evaluate to: ``values`` (user parameters, in model units / degrees), ``args`` (every bound argument, keyed
    ``(owner, arg)`` or ``(owner, arg, index)``), ``colors`` and ``graph`` (for impact queries)."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.args: dict[tuple, Any] = {}
        self.colors: dict[str, str] = {}
        self.graph: P.ParameterGraph | None = None
        self.si: dict[str, Any] = {}


def _localizer(model: Model):
    """Profiler's rule, reused: a bare number added to / subtracted from a length means the model unit (``w - 40`` is ``w - 40 mm`` in a millimetre model)."""
    from ..profiler import params as PP

    class _View:                                                       # the two attributes ``localize`` reads from a sketch
        def __init__(self, m: Model):
            self.unit = m.unit
            self.d = {"params": {k: {"type": p["type"]} for k, p in m.d["params"].items() if p["type"] in NUMERIC}}

    view = _View(model)
    return lambda expr: PP.localize(view, expr)


def specs_for(model: Model, overrides: Mapping[str, Any] | None = None) -> tuple[dict[str, dict], list[dict]]:
    """The SGEO specification table for the whole model: user parameters plus one hidden parameter per *different* formula. SGEO evaluates a bounded number of entries, and a part with forty holes
    through one plate says the same thing forty times: arguments with the same formula share an entry, and one that only names a parameter reads that parameter. ``binding["node"]`` is the entry
    each argument reads."""
    unit = model.unit
    loc = _localizer(model)
    table: dict[str, dict] = {}
    for key, p in model.d["params"].items():
        t = p["type"]
        if t in REFERENCE:
            continue
        if t == "vector":
            spec: dict[str, Any] = {"type": "vector", "size": 3, "dimension": "length", "default": [to_si(unit, "length", x) for x in p["value"]]}
        else:
            spec = {"type": t}
            if p.get("expression"):
                spec["expression"] = loc(rewrite(p["expression"], _scope_map(model, p.get("owner"))))
            else:
                v = p["value"]
                spec["default"] = bool(v) if t == "boolean" else (int(v) if t == "integer" else to_si(unit, t, v))
            if p.get("min") is not None and t != "boolean":
                spec["min"] = to_si(unit, t, p["min"])
            if p.get("max") is not None and t != "boolean":
                spec["max"] = to_si(unit, t, p["max"])
        if p.get("description"):
            spec["description"] = p["description"][:4096]
        table[key] = spec
    binds = bindings(model)
    shared: dict[tuple[str, str], str] = {}
    for b in binds:
        owner_chain_scope = _scope_map(model, b["owner"])
        spec = {"type": b["type"], "expression": loc(rewrite(b["expr"], owner_chain_scope))}
        if b["type"] == "position":                                   # a length that may point either way (where something starts, a component of an offset): SGEO lengths are sizes and
            spec = {"type": "number", "expression": "(%s) / (1 m)" % spec["expression"]}          # cannot be negative, so it is evaluated as its number of metres; the units are still checked
        named = model.d["params"].get(spec["expression"])
        if named is not None and named["type"] == spec["type"] and spec["expression"] in table:
            b["node"] = spec["expression"]
            continue
        b["node"] = shared.setdefault((spec["type"], spec["expression"]), bind_name(b["owner"], b["arg"], b["index"]))
        table.setdefault(b["node"], spec)
    for key, p in model.d["params"].items():                         # a colour rule reads one computed number
        rule = p.get("rule") if p["type"] == "color" else None
        if rule:
            table["_rule_%s" % key] = {"type": "number" if rule["kind"] == "gradient" else "boolean",
                                       "expression": loc(rewrite(rule["expr"], _scope_map(model, p.get("owner"))))}
    return table, binds


def evaluate(model: Model, overrides: Mapping[str, Any] | None = None) -> Evaluation:
    """Evaluate every parameter and bound argument. Raises ``ModellerError`` naming the parameter on a cycle, a unit mismatch, a bound violation, a
    non-finite result, division by zero or an unsafe/unknown expression."""
    unit = model.unit
    table, binds = specs_for(model)
    ev = Evaluation()
    if not table:
        return ev
    si_over: dict[str, Any] = {}
    for k, v in (overrides or {}).items():
        p = model.d["params"].get(k)
        if p is None or p["type"] in REFERENCE:
            raise ModellerNotFound("there is no numeric parameter %s to override" % k)
        si_over[k] = bool(v) if p["type"] == "boolean" else (v if p["type"] == "vector" else to_si(unit, p["type"], v))
        if p["type"] == "vector":
            si_over[k] = [to_si(unit, "length", x) for x in v]
    try:
        graph = P.ParameterGraph(table)
        si = graph.evaluate(si_over or None)
    except ValidationError as exc:
        raise _located(exc)
    ev.graph, ev.si = graph, si
    for key, p in model.d["params"].items():
        if p["type"] in REFERENCE:
            continue
        v = si[key]
        ev.values[key] = list(map(lambda x: from_si(unit, "length", x), v)) if p["type"] == "vector" else (v if p["type"] == "boolean" else (int(v) if p["type"] == "integer" else from_si(unit, p["type"], v)))
    for b in binds:
        v = si[b["node"]]
        t = "length" if b["type"] == "position" else b["type"]
        out = v if t == "boolean" else (int(round(v)) if t == "integer" else from_si(unit, t, v))
        ev.args[(b["owner"], b["arg"]) if b["index"] is None else (b["owner"], b["arg"], b["index"])] = out
    for key, p in model.d["params"].items():
        if p["type"] == "color":
            ev.colors[key] = _color_of(p, si.get("_rule_%s" % key))
    return ev


def _located(exc: ValidationError) -> ModellerError:
    ctx = getattr(exc, "context", None) or {}
    msg = str(exc)
    which = ctx.get("parameter")
    if isinstance(which, str) and which.startswith(BIND_PREFIX):
        owner, _, arg = which[len(BIND_PREFIX):].partition("__")
        msg = "%s (formula of %s.%s)" % (msg, owner, arg)
    return ModellerError(msg, details={"parameter": which, **{k: v for k, v in ctx.items() if k != "parameter"}})


def _color_of(p: dict, rule_value: Any) -> str:
    rule = p.get("rule")
    if not rule:
        return p["value"]
    if rule["kind"] == "condition":
        return rule["then"] if rule_value else rule["else"]
    stops = sorted(rule["stops"], key=lambda s: s[0])
    t = float(rule_value)
    if t <= stops[0][0]:
        return stops[0][1]
    if t >= stops[-1][0]:
        return stops[-1][1]
    for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
        if t0 <= t <= t1:
            f = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
            a, b = [int(c0[i:i + 2], 16) for i in (1, 3, 5)], [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
            return "#" + "".join("%02x" % int(round(a[i] + (b[i] - a[i]) * f)) for i in range(3))
    return stops[-1][1]


# ------------------------------------------------------------------------------------------------- definitions and edits
def _check_literal(p: dict) -> None:
    t, v = p["type"], p.get("value")
    if t == "boolean":
        if not isinstance(v, bool):
            raise ModellerError("'%s' is true or false" % p["name"])
    elif t in NUMERIC:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ModellerError("'%s' needs a finite number" % p["name"])
        if t == "integer" and abs(v - round(v)) > 1e-9:
            raise ModellerError("'%s' is a whole number" % p["name"])
    elif t == "vector":
        if not isinstance(v, (list, tuple)) or len(v) != 3 or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in v):
            raise ModellerError("'%s' needs three finite numbers" % p["name"])
    elif t == "color":
        if p.get("rule") is None and (not isinstance(v, str) or not HEX.match(v)):
            raise ModellerError("a colour is written #RRGGBB")
    elif t in ("material", "geometry_ref", "element_ref"):
        if v is not None and not (isinstance(v, (str, dict)) and len(str(v)) <= 256):
            raise ModellerError("'%s' is a reference: give an id (or a topology reference)" % p["name"])


def _check_rule(rule: dict) -> dict:
    if not isinstance(rule, dict) or rule.get("kind") not in ("condition", "gradient") or not isinstance(rule.get("expr"), str):
        raise ModellerError("a colour rule is a condition (expr, then, else) or a gradient (expr, stops)")
    if rule["kind"] == "condition":
        if not all(isinstance(rule.get(k), str) and HEX.match(rule[k]) for k in ("then", "else")):
            raise ModellerError("a conditional colour needs 'then' and 'else' colours written #RRGGBB")
    else:
        st = rule.get("stops")
        if not isinstance(st, list) or len(st) < 2 or not all(isinstance(s, (list, tuple)) and len(s) == 2 and isinstance(s[0], (int, float)) and isinstance(s[1], str) and HEX.match(s[1]) for s in st):
            raise ModellerError("a gradient needs at least two stops [position, #RRGGBB]")
    return rule


def define(model: Model, name: str, ptype: str, *, value: Any = None, expression: str | None = None, scope: str = "document", owner: str | None = None,
           min: float | None = None, max: float | None = None, description: str = "", group: str = "", read_only: bool = False, rule: dict | None = None) -> str:
    sanitize_name(name)
    if ptype not in TYPES:
        raise ModellerError("unknown parameter type %r" % ptype, details={"types": list(TYPES)})
    if scope not in SCOPES:
        raise ModellerError("unknown scope %r" % scope, details={"scopes": list(SCOPES)})
    if scope in OWNED:
        if owner is None:
            raise ModellerError("a %s parameter needs the id of its owner" % scope)
        if owner not in model.d["objects"] and owner not in model.d["modifiers"] and owner not in model.d["bodies"]:
            raise ModellerNotFound("there is no owner %s" % owner)
    else:
        owner = None
    key = key_of(name, scope, owner)
    if key in model.d["params"]:
        raise ModellerConflict("a parameter named %s already exists in this scope" % name)
    if len(model.d["params"]) >= MAX_PARAMS:
        raise ModellerError("a model holds at most %d parameters" % MAX_PARAMS)
    if expression is not None and ptype not in NUMERIC:
        raise ModellerError("only numeric parameters can have a formula")
    p: dict[str, Any] = {"name": name, "scope": scope, "owner": owner, "type": ptype, "description": description, "group": group, "read_only": bool(read_only)}
    if expression is not None:
        if not isinstance(expression, str) or "\n" in expression or not expression.strip():
            raise ModellerError("a formula is one line of text")
        p["expression"], p["value"] = expression.strip(), None
    else:
        p["expression"], p["value"] = None, value if value is not None else (False if ptype == "boolean" else ([0.0, 0.0, 0.0] if ptype == "vector" else (None if ptype in REFERENCE else 0.0)))
        if ptype == "color" and rule is None and value is None:
            p["value"] = "#808080"
    if ptype == "color" and rule is not None:
        p["rule"] = _check_rule(rule)
        p["value"] = p["value"] if isinstance(p["value"], str) else "#808080"
    if min is not None:
        p["min"] = float(min)
    if max is not None:
        p["max"] = float(max)
    if expression is None:
        _check_literal(p)
    model.d["params"][key] = p
    return key


def users_of(model: Model, key: str) -> list[str]:
    """Everything whose formula names this parameter: other parameters (by key) and bound arguments (``owner.arg``)."""
    p = model.d["params"].get(key)
    if p is None:
        return []
    out: list[str] = []
    for k, q in model.d["params"].items():
        if k == key:
            continue
        exprs = [q.get("expression")] + ([q["rule"]["expr"]] if q.get("rule") else [])
        for e in exprs:
            if e and _mentions(model, q.get("owner"), e, key):
                out.append(k)
                break
    for b in bindings(model):
        if _mentions(model, b["owner"], b["expr"], key):
            out.append("%s.%s" % (b["owner"], b["arg"]))
    return out


def _mentions(model: Model, owner: str | None, expr: str, key: str) -> bool:
    scoped = _scope_map(model, owner)
    return any(scoped.get(n, n) == key for n in names_in(expr))


def set_value(model: Model, key: str, value: Any) -> None:
    p = _param(model, key)
    if p.get("read_only"):
        raise ModellerError("%s is read-only" % p["name"])
    p["expression"] = None
    p["value"] = value
    _check_literal(p)
    if p["type"] in NUMERIC and p["type"] != "boolean":
        for bound, name in (("min", "below its minimum"), ("max", "above its maximum")):
            if p.get(bound) is not None and ((value < p[bound]) if bound == "min" else (value > p[bound])):
                raise ModellerError("%s = %s is %s (%s)" % (p["name"], value, name, p[bound]))


def set_expression(model: Model, key: str, expression: str) -> None:
    p = _param(model, key)
    if p["type"] not in NUMERIC:
        raise ModellerError("only numeric parameters can have a formula")
    if not isinstance(expression, str) or "\n" in expression or not expression.strip():
        raise ModellerError("a formula is one line of text")
    p["expression"], p["value"] = expression.strip(), None


def rename(model: Model, key: str, new_name: str) -> str:
    """Rename a parameter and every formula that names it. Returns the new key."""
    p = _param(model, key)
    sanitize_name(new_name)
    new_key = key_of(new_name, p["scope"], p.get("owner"))
    if new_key != key and new_key in model.d["params"]:
        raise ModellerConflict("a parameter named %s already exists in this scope" % new_name)
    old_name = p["name"]
    # formulas that reach this parameter by its bare name or by its full key
    for k, q in model.d["params"].items():
        for fld in ("expression",):
            if q.get(fld) and _mentions(model, q.get("owner"), q[fld], key):
                q[fld] = rewrite(q[fld], {n: (new_name if n == old_name else new_key) for n in names_in(q[fld]) if _scope_map(model, q.get("owner")).get(n, n) == key})
        if q.get("rule") and _mentions(model, q.get("owner"), q["rule"]["expr"], key):
            q["rule"]["expr"] = rewrite(q["rule"]["expr"], {n: (new_name if n == old_name else new_key) for n in names_in(q["rule"]["expr"])
                                                           if _scope_map(model, q.get("owner")).get(n, n) == key})
    for owner, rec, reg, args in _owner_args(model):
        for arg, val in list(args.items()):
            items = [(None, val)] + ([(i, c) for i, c in enumerate(val)] if isinstance(val, list) else [])
            for idx, v in items:
                if is_expr(v) and _mentions(model, owner, v["expr"], key):
                    mp = {n: (new_name if n == old_name else new_key) for n in names_in(v["expr"]) if _scope_map(model, owner).get(n, n) == key}
                    v["expr"] = rewrite(v["expr"], mp)
    p["name"] = new_name
    if new_key != key:
        model.d["params"] = {(new_key if k == key else k): q for k, q in model.d["params"].items()}
    return new_key


def delete(model: Model, key: str) -> None:
    _param(model, key)
    users = users_of(model, key)
    if users:
        raise ModellerConflict("%s is still used by %s: change those first" % (model.d["params"][key]["name"], ", ".join(users)), details={"used_by": users})
    del model.d["params"][key]


def _param(model: Model, key: str) -> dict:
    p = model.d["params"].get(key)
    if p is None:
        raise ModellerNotFound("there is no parameter %s" % key)
    return p


def table(model: Model, ev: Evaluation | None = None, error: str | None = None) -> list[dict]:
    """The Parameter Manager rows: definition, evaluated value, dependencies and dependents, validity."""
    rows = []
    for key, p in model.d["params"].items():
        row = {"key": key, "name": p["name"], "type": p["type"], "scope": p["scope"], "owner": p.get("owner"), "group": p.get("group", ""),
               "description": p.get("description", ""), "expression": p.get("expression"), "min": p.get("min"), "max": p.get("max"),
               "read_only": bool(p.get("read_only")), "used_by": users_of(model, key)}
        row["value"] = (ev.values.get(key) if ev is not None and key in ev.values else (ev.colors.get(key) if ev is not None and key in ev.colors else p.get("value")))
        if p.get("rule"):
            row["rule"] = p["rule"]
        if p.get("expression"):
            row["depends_on"] = sorted(_scope_map(model, p.get("owner")).get(n, n) for n in names_in(p["expression"]) if _scope_map(model, p.get("owner")).get(n, n) in model.d["params"])
        else:
            row["depends_on"] = []
        row["valid"] = error is None
        row["error"] = error if (error and key in error) else None
        rows.append(row)
    return rows
