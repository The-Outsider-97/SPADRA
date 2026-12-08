"""Helpers that build a parametric Profiler profile from a rectilinear/straight-edged outline.

Every profile is made with Profiler's own operations (param_add, polyline, constrain, dimension, param_link, pin), exactly what a person does by hand:
named parameters drive driving dimensions, so changing a parameter in Profiler re-solves the sketch.
"""
from __future__ import annotations

import ast
import math
from typing import Any

from applications.SPADRA.profiler.model import Sketch
from applications.SPADRA.profiler.session import Session


def _eval(expr: str, env: dict[str, float]) -> float:
    return float(eval(compile(ast.parse(expr, mode="eval"), "<expr>", "eval"), {"__builtins__": {}}, {"min": min, "max": max, "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "pi": math.pi, **env}))


def build_profile(name: str, params: dict[str, tuple[Any, ...]], steps: list[tuple[str, str]], *, unit: str = "mm", description: str = "") -> Session:
    """``params``: name -> (value | formula-string, minimum, maximum, description). A formula string makes a derived parameter.
    ``steps``: the outline as relative moves ``(dx_expr, dy_expr)`` from the pinned start (0,0); the last move closes the outline and is not dimensioned.
    Expressions use the parameter names. A step with one zero component is an axis-aligned edge (horizontal/vertical constraint); otherwise it is a
    slanted edge whose dx and dy are both driven."""
    S = Session(Sketch(name, unit=unit))
    env: dict[str, float] = {}
    for pname, spec in params.items():
        val, lo, hi, desc = (list(spec) + [None, None, ""])[:4]
        kw: dict[str, Any] = {"name": pname, "type": "length", "description": desc or ""}
        if lo is not None:
            kw["min"] = lo
        if hi is not None:
            kw["max"] = hi
        if isinstance(val, str):
            kw["expression"] = val
            env[pname] = _eval(val, env)
        else:
            kw["value"] = float(val)
            env[pname] = float(val)
        S.run("param_add", kw)
    pts = [(0.0, 0.0)]
    for dx, dy in steps:
        pts.append((pts[-1][0] + _eval(dx, env), pts[-1][1] + _eval(dy, env)))
    if math.dist(pts[-1], pts[0]) > 1e-6:
        raise ValueError("%s: outline does not close (ends at %s)" % (name, pts[-1]))
    pts.pop()
    edges = S.run("polyline", {"points": [list(p) for p in pts], "closed": True})["result"]["edges"]
    verts = [S.sk.d["edges"][e]["v"][0] for e in edges]
    last_x = max(i for i, (dx, _) in enumerate(steps) if _eval(dx, env) != 0)
    last_y = max(i for i, (_, dy) in enumerate(steps) if _eval(dy, env) != 0)
    for i, (dx, dy) in enumerate(steps):
        ax, ay = _eval(dx, env), _eval(dy, env)
        if ay == 0:
            S.run("constrain", {"kind": "horizontal", "refs": [edges[i]]})
        elif ax == 0:
            S.run("constrain", {"kind": "vertical", "refs": [edges[i]]})
    S.run("pin", {"vertex": verts[0]})
    for i, (dx, dy) in enumerate(steps):
        a, b = verts[i], verts[(i + 1) % len(verts)]
        for kind, expr, last in (("horizontal", dx, last_x), ("vertical", dy, last_y)):
            if _eval(expr, env) == 0 or i == last:
                continue
            e = expr.strip().lstrip("-").strip()
            pname = e if e.isidentifier() and e in params else None
            if pname is None:
                pname = "Edge%d_%s" % (i + 1, "H" if kind == "horizontal" else "V")
                S.run("param_add", {"name": pname, "type": "length", "expression": e, "description": "Length of edge %d (formula of the named parameters)" % (i + 1)})
            did = S.run("dimension", {"type": kind, "refs": [a, b], "mode": "driving", "value": abs(_eval(expr, env))})["result"]["dimension"]
            S.run("param_link", {"dimension": did, "name": pname})
    S.undo.clear(); S.redo.clear(); S.last = None
    return S
