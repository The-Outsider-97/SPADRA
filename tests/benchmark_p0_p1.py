"""Benchmark for the P0 (numeric, spatial, transactional) and P1 (feature recovery) work: 350 deterministic fixtures, measured on real SPADRA code, before and after.

    python -m applications.SPADRA.tests.benchmark_p0_p1 run --group numeric|recovery|bim [--start N --count M] --out DIR
    python -m applications.SPADRA.tests.benchmark_p0_p1 aggregate --new DIR [--base DIR] [--json FILE]
    python -m applications.SPADRA.tests.benchmark_p0_p1 manifest --json FILE

  numeric   200 fixtures: 160 invalid numeric inputs (non-finite, overflowing, boolean, null, text) injected into 12 real commands, and 40 valid extremes that must still be accepted
  recovery  100 fixtures: synthetic prismatic parts (exact meshes, rotated, noisy and unoriented point clouds, coaxial opposed holes, features below the resolution, shapes outside the model)
  bim        70 fixtures: opening placement beyond the host wall, protected elements, locked dimensions, stale revisions, rollback / undo / redo / save-reopen, strict mode

Fixtures are generated from fixed seeds (the manifest lists each id, seed and a digest of its input), so a run is reproducible. The oracle is independent of the code under test: truth for a
recovery fixture is what the generator cut (trimesh + manifold3d); the numeric and BIM fixtures are judged by whether the project's own state changed.

The same file runs against the *baseline* (a checkout of origin/main with this file added): anything the baseline does not have is reported ``absent`` and is not counted as a pass or a fail.
Numbers are never combined into a single score. Each result is one JSON line, so a long run can be split into steps and resumed.
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import math
import os
import platform
import random
import resource
import statistics
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np

SEED = 20261218
N_NUMERIC, N_RECOVERY, N_BIM = 200, 156, 70
ISSUE_KEYS = ("op", "parameter", "expected", "actual", "remediation")


# ----------------------------------------------------------------------------------------------------------------------------- numeric
def _project():
    from applications.SPADRA.project import Project
    p = Project.create("bench", unit="mm")
    lv = p.manifest["levels"][0]["id"]
    w = p.execute("model.add_wall", {"start": [0, 0], "end": [6000, 0], "level": lv, "height": 3.0, "thickness": 200})["result"]["id"]
    w2 = p.execute("model.add_wall", {"start": [6000, 0], "end": [6000, 5000], "level": lv, "height": 3.0, "thickness": 200})["result"]["id"]
    return p, lv, w, w2


def _commands(lv: str, w: str, w2: str) -> list[tuple[str, dict]]:
    sq = [[0, 0], [6000, 0], [6000, 5000], [0, 5000]]
    return [("model.add_wall", {"start": [0, 3000], "end": [4000, 3000], "level": lv, "height": 3.0, "thickness": 200}),
            ("model.add_door", {"wall": w, "offset": 2.0, "width": 900, "height": 2100}),
            ("model.add_window", {"wall": w, "offset": 4.0, "width": 1200, "height": 1200, "sill": 900}),
            ("model.add_floor", {"points": sq, "level": lv, "thickness": 200}),
            ("model.add_roof", {"points": sq, "level": lv, "thickness": 200}),
            ("model.add_beam", {"start": [0, 1000], "end": [4000, 1000], "level": lv, "top": 2.8, "width": 200, "depth": 300}),
            ("model.add_column", {"point": [1000, 1000], "level": lv, "base": 0, "top": 3.0, "width": 300}),
            ("model.add_extrusion", {"points": [[0, 0], [1000, 0], [1000, 1000], [0, 1000]], "level": lv, "base": 0, "depth": 1.0}),
            ("model.move", {"id": w2, "dx": 0.5, "dy": 0.0, "dz": 0.0}),
            ("model.rotate", {"ids": [w2], "centre": [0, 0], "angle": 15}),
            ("model.set_property", {"id": w, "key": "height", "value": 2.8}),
            ("model.set_property", {"id": w, "key": "thickness", "value": 250})]


def _paths(obj: Any, path: tuple = ()):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _paths(v, path + (k,))
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            yield from _paths(v, path + (i,))
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        yield path, obj


def _set(obj: Any, path: tuple, value: Any) -> Any:
    import copy
    o = copy.deepcopy(obj)
    cur = o
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = value
    return o


BAD = {"nan": float("nan"), "inf": float("inf"), "-inf": float("-inf"), "huge": 1e300, "bool": True, "none": None, "text": "12 m"}


def numeric_fixtures() -> list[dict]:
    p, lv, w, w2 = _project()
    base = _commands(lv, w, w2)
    pool = [(ci, path, bname) for ci, (op, params) in enumerate(base) for path, _ in _paths(params) if path[-1] != "level" for bname in BAD]
    rng = random.Random(SEED)
    chosen = sorted(rng.sample(pool, 160))
    out = [{"id": f"N{i + 1:03d}", "group": "numeric", "kind": "invalid", "command": base[ci][0], "command_index": ci, "path": list(path), "bad": bname} for i, (ci, path, bname) in enumerate(chosen)]
    valid = []
    for k in range(40):                                                                         # legitimate extremes that must not be refused
        r = random.Random(SEED + 1000 + k)
        ci = r.choice([0, 5, 6, 10, 11])
        op, params = base[ci]
        cand = [(path, val) for path, val in _paths(params) if path[-1] not in ("level", "top", "base") and isinstance(val, (int, float)) and val > 0]
        path, val = r.choice(cand)
        valid.append({"id": f"N{161 + k:03d}", "group": "numeric", "kind": "valid", "command": op, "command_index": ci, "path": list(path), "factor": r.choice([0.1, 0.5, 0.9, 1.1, 1.5, 3.0, 10.0])})
    return out + valid


def _digest(p) -> str:
    m = p.model
    body = m.content_digest() if hasattr(m, "content_digest") else str(m.as_dict() if hasattr(m, "as_dict") else m)
    return hashlib.sha256((str(body) + str(p.revision)).encode()).hexdigest()


def run_numeric(fx: dict) -> dict:
    p, lv, w, w2 = _project()
    op, params = _commands(lv, w, w2)[fx["command_index"]]
    path = tuple(fx["path"])
    if fx["kind"] == "invalid":
        params = _set(params, path, BAD[fx["bad"]])
    else:
        orig = dict(_paths(params))[path]
        params = _set(params, path, orig * fx["factor"])
    before = _digest(p)
    t0 = time.perf_counter()
    res: dict = {"id": fx["id"], "group": "numeric", "kind": fx["kind"], "command": op}
    try:
        p.execute(op, params)
        res.update(accepted=True, rejected=False)
    except Exception as exc:                                                                    # noqa: BLE001 - classifying every failure is the point
        details = getattr(exc, "details", None) or {}
        issues = details.get("issues") if isinstance(details, dict) else None
        res.update(accepted=False, rejected=True, error=type(exc).__name__, message=str(exc)[:200],
                   structured=bool(issues) and all(all(k in i for k in ISSUE_KEYS) for i in issues),
                   names_parameter=str(path[-1]) in (str(exc) + json.dumps(details, default=str)))
    res["state_unchanged"] = _digest(p) == before
    res["seconds"] = time.perf_counter() - t0
    if res["accepted"] and fx["kind"] == "invalid":                                              # did a non-finite value get stored?
        res["stored_non_finite"] = fx["bad"] in ("nan", "inf", "-inf") and not _state_finite(p)
    return res


def _state_finite(p) -> bool:
    try:
        return all(math.isfinite(v) for _, v in _paths(json.loads(json.dumps(p.model.as_dict() if hasattr(p.model, "as_dict") else {}, default=str))))
    except Exception:                                                                           # noqa: BLE001
        return True


# ----------------------------------------------------------------------------------------------------------------------------- BIM
def bim_fixtures() -> list[dict]:
    out = []
    for i in range(10):
        r = random.Random(SEED + 2000 + i)
        out.append({"id": f"B{i + 1:03d}", "group": "bim", "kind": "opening_outside", "length": r.choice([3000, 4000, 6000, 8000, 12000]), "opening": r.choice(["door", "window"]),
                    "offset": r.choice([100.0, 50.0, -2.0, 30.0, 25.0]), "width": r.choice([800, 900, 1000, 1200])})
    for i in range(10):
        r = random.Random(SEED + 3000 + i)
        out.append({"id": f"B{11 + i:03d}", "group": "bim", "kind": "protected", "new_height": r.choice([2.4, 2.6, 2.8, 3.4, 3.6]), "length": r.choice([4000, 6000, 9000])})
    for i in range(10):
        r = random.Random(SEED + 4000 + i)
        out.append({"id": f"B{21 + i:03d}", "group": "bim", "kind": "locked", "depth": r.choice([3000, 4000, 5000, 6500]), "move": r.choice([0.1, 0.25, 0.5, -0.3, 0.75]), "side": "north" if i % 2 else "south"})
    for i in range(10):
        r = random.Random(SEED + 5000 + i)
        out.append({"id": f"B{31 + i:03d}", "group": "bim", "kind": "stale", "behind": r.choice([1, 2, 3]), "value": r.choice([2.5, 2.7, 3.1])})
    for i in range(10):
        r = random.Random(SEED + 6000 + i)
        out.append({"id": f"B{41 + i:03d}", "group": "bim", "kind": "recovery", "height": r.choice([2.5, 2.8, 3.3]), "thickness": r.choice([150, 200, 300])})
    for i in range(10):                                                                          # strict mode: a direct opening command beyond its wall
        r = random.Random(SEED + 6500 + i)
        out.append({"id": f"B{51 + i:03d}", "group": "bim", "kind": "strict_opening", "length": r.choice([3000, 4000, 6000, 8000]), "opening": r.choice(["door", "window"]),
                    "offset": r.choice([100.0, 50.0, 12.0, 30.0, 25.0]), "width": r.choice([800, 900, 1000, 1200])})
    for i in range(10):                                                                          # strict mode: a parameter name the command does not have (a typo)
        r = random.Random(SEED + 6700 + i)
        good, typo = r.choice([("height", "heigth"), ("thickness", "thikness"), ("start", "strat"), ("end", "edn"), ("height", "hieght"), ("thickness", "thickess")])
        out.append({"id": f"B{61 + i:03d}", "group": "bim", "kind": "strict_unknown", "good": good, "typo": typo, "length": r.choice([4000, 6000, 9000])})
    return out


def _wall_project(length=6000.0):
    from applications.SPADRA.project import Project
    p = Project.create("bim", unit="mm")
    lv = p.manifest["levels"][0]["id"]
    w = p.execute("model.add_wall", {"start": [0, 0], "end": [length, 0], "level": lv, "height": 3.0, "thickness": 200})["result"]["id"]
    return p, lv, w


def _supports(name: str) -> bool:
    from applications.SPADRA import supervised as SV
    return name in inspect.signature(SV.run).parameters


def run_bim(fx: dict) -> dict:
    from applications.SPADRA import elements as E
    from applications.SPADRA import supervised as SV
    t0 = time.perf_counter()
    res: dict = {"id": fx["id"], "group": "bim", "kind": fx["kind"]}
    k = fx["kind"]
    if k == "opening_outside":
        p, lv, w = _wall_project(float(fx["length"]))
        cmd = "model.add_door" if fx["opening"] == "door" else "model.add_window"
        params = {"wall": w, "offset": fx["offset"], "width": fx["width"]}
        if fx["opening"] == "window":
            params.update(height=1200, sill=900)
        p2, _, w2_ = _wall_project(float(fx["length"]))                                          # the same opening, placed where it fits, through the same pipeline
        ok = SV.run(p2, cmd, {**params, "wall": w2_, "offset": fx["length"] / 2000.0})
        res["valid_status"] = ok["status"]
        res["valid_codes"] = [d.get("code") for d in ok.get("diagnostics", []) if d.get("severity") == "error"][:3]
        p3, _, w3_ = _wall_project(float(fx["length"]))                                          # the unguarded command (Project.execute): is the requested offset kept as typed?
        try:
            got = p3.execute(cmd, {**params, "wall": w3_})["result"]
            stored = E.meta_of(p3, got["id"]).get("spadra:offset")
            res["direct_accepted"], res["direct_clipped"] = True, stored is not None and abs(float(stored) - fx["offset"]) > 1e-9
        except Exception:                                                                       # noqa: BLE001
            res["direct_accepted"], res["direct_clipped"] = False, False
        out = SV.run(p, cmd, dict(params))
        res["first_status"] = out["status"]
        res["committed_first"] = out["status"] == "committed"
        if out["status"] == "committed":
            stored = E.meta_of(p, out["result"]["id"]).get("spadra:offset")
            res["silent_clip"] = stored is not None and abs(float(stored) - fx["offset"]) > 1e-9
            res["stored_offset"] = stored
        elif out["status"] == "needs_confirmation":
            rev = p.revision
            res["state_unchanged_before_confirm"] = (rev == 1)
            done = SV.run(p, cmd, dict(params), confirm_repair=out["proposal"]["id"])
            res["confirmed_status"] = done["status"]
            if done["status"] == "committed":
                off = float(E.meta_of(p, done["result"]["id"])["spadra:offset"])
                half = fx["width"] / 2000.0
                res["inside_after_confirm"] = half - 1e-9 <= off <= fx["length"] / 1000.0 - half + 1e-9
    elif k == "protected":
        p, lv, w = _wall_project(float(fx["length"]))
        if not _supports("protect"):
            res["absent"] = True
        else:
            out = SV.run(p, "model.set_property", {"id": w, "key": "height", "value": fx["new_height"]}, protect=[w])
            res["needs_approval"] = out["status"] == "needs_approval"
            res["unchanged_before_approval"] = float(E.meta_of(p, w)["spadra:height"]) == 3.0
            done = SV.run(p, "model.set_property", {"id": w, "key": "height", "value": fx["new_height"]}, protect=[w], approve_changes=[w])
            res["committed_after_approval"] = done["status"] == "committed" and abs(float(E.meta_of(p, w)["spadra:height"]) - fx["new_height"]) < 1e-9
    elif k == "locked":
        from applications.SPADRA import dimension_links as DL
        from applications.tools.errors import AppError
        p, lv, south = _wall_project(6000.0)
        run = lambda op, **kw: p.execute(op, kw)["result"]                                  # noqa: E731
        d = float(fx["depth"])
        north = run("model.add_wall", start=[0, d], end=[6000, d], level=lv, thickness=200, height=3.0)["id"]
        south_id = south
        plan = next(v["id"] for v in p.manifest["views"] if v.get("level_id") == lv)
        dim = run("draw.dimension", drawing=plan, p1=[3000, 100], p2=[3000, d - 100], dimline_point=[3500, d / 2], orientation="vertical")["id"]
        run("dimension.set", drawing=plan, id=dim, locked=True)
        v0 = DL.describe(p, plan, dim)["value"]
        mover = north if fx["side"] == "north" else south_id
        try:
            run("model.move", id=mover, dx=0, dy=fx["move"])
            res["outcome"] = "moved"
        except AppError as exc:
            res["outcome"] = type(exc).__name__
        v1 = DL.describe(p, plan, dim)["value"]
        res["locked_value_changed"] = abs(v1 - v0) > 1e-6
        res["delta"] = v1 - v0
    elif k == "stale":
        p, lv, w = _wall_project()
        for _ in range(fx["behind"]):
            p.execute("model.set_property", {"id": w, "key": "thickness", "value": 250})
            p.execute("model.set_property", {"id": w, "key": "thickness", "value": 200})
        stale = p.revision - fx["behind"] * 2
        before = _digest(p)
        try:
            if _supports("expected_revision"):
                out = SV.run(p, "model.set_property", {"id": w, "key": "height", "value": fx["value"]}, expected_revision=stale)
                res["rejected"] = out["status"] != "committed"
            else:
                p.execute("model.set_property", {"id": w, "key": "height", "value": fx["value"]}, expected_revision=stale)
                res["rejected"] = False
        except Exception as exc:                                                                # noqa: BLE001
            res["rejected"], res["error"] = True, type(exc).__name__
        res["state_unchanged"] = _digest(p) == before
        res["supervised_supports_revision"] = _supports("expected_revision")
    elif k == "strict_opening":
        p, lv, w = _wall_project(float(fx["length"]))
        cmd = "model.add_door" if fx["opening"] == "door" else "model.add_window"
        params = {"wall": w, "offset": fx["offset"], "width": fx["width"]}
        if fx["opening"] == "window":
            params.update(height=1200, sill=900)
        d0 = _digest(p)
        try:
            p.execute(cmd, dict(params), strict=True)
            res["strict_refused"] = False
        except TypeError:                                                                         # the baseline has no strict mode
            res["absent"] = True
        except Exception as exc:                                                                  # noqa: BLE001
            res["strict_refused"] = True
            res["structured"] = any(i.get("code") == "spatial.opening_outside_host" for i in (getattr(exc, "details", None) or {}).get("issues", []))
            res["state_unchanged"] = _digest(p) == d0
        if not res.get("absent"):
            q, _, wq = _wall_project(float(fx["length"]))
            ok = q.execute(cmd, {**params, "wall": wq, "offset": fx["length"] / 2000.0}, strict=True)         # the same opening placed where it fits is accepted in strict mode
            res["inside_accepted"] = bool(ok.get("result"))
            r2, _, w2 = _wall_project(float(fx["length"]))
            got = r2.execute(cmd, {**params, "wall": w2})["result"]                                         # without strict the old behaviour is unchanged: accepted and clipped
            res["default_unchanged"] = abs(float(E.meta_of(r2, got["id"]).get("spadra:offset")) - fx["offset"]) > 1e-9
    elif k == "strict_unknown":
        p, lv, w = _wall_project(float(fx["length"]))
        base = {"start": [0, 1000], "end": [fx["length"], 1000], "level": lv, "height": 3.0, "thickness": 200}
        params = {**base, fx["typo"]: 3.0}
        d0 = _digest(p)
        try:
            p.execute("model.add_wall", dict(params), strict=True)
            res["strict_refused"] = False
        except TypeError:
            res["absent"] = True
        except Exception as exc:                                                                  # noqa: BLE001
            issues = (getattr(exc, "details", None) or {}).get("issues", [])
            res["strict_refused"] = True
            res["structured"] = any(i.get("code") == "input.unknown_parameter" and i.get("parameter") == fx["typo"] for i in issues)
            res["suggested"] = any(fx["good"] in str(i.get("remediation", "")) for i in issues)
            res["state_unchanged"] = _digest(p) == d0
        q, lv2, _ = _wall_project(float(fx["length"]))
        before = len(E.element_ids(q))
        q.execute("model.add_wall", {**base, "level": lv2, fx["typo"]: 3.0})                       # without strict: the typo is silently ignored (the previous behaviour)
        res["default_silently_ignored"] = len(E.element_ids(q)) == before + 1
    elif k == "recovery":
        from applications.SPADRA.project import Project
        from applications.tools.errors import AppError
        p, lv, w = _wall_project()
        d0 = _digest(p)
        p.execute("model.set_property", {"id": w, "key": "height", "value": fx["height"]})
        d1 = _digest(p)
        try:
            p.execute("model.set_property", {"id": w, "key": "thickness", "value": float("nan")})
            res["nan_refused"] = False
        except AppError:
            res["nan_refused"] = True
        res["rollback_exact"] = _digest(p) == d1
        p.undo()
        h_undo = float(E.meta_of(p, w)["spadra:height"])
        p.redo()
        h_redo = float(E.meta_of(p, w)["spadra:height"])
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "b.spadra"
            p.save(folder)
            q = Project.open(folder)
            res["reopen_equal"] = abs(float(E.meta_of(q, w)["spadra:height"]) - fx["height"]) < 1e-9
        res["undo_redo_exact"] = h_undo == 3.0 and abs(h_redo - fx["height"]) < 1e-9
    res["seconds"] = time.perf_counter() - t0
    return res


# ----------------------------------------------------------------------------------------------------------------------------- recovery
def recovery_fixtures() -> list[dict]:
    out: list[dict] = []
    n = 0

    def add(**kw):
        nonlocal n
        n += 1
        out.append({"id": f"R{n:03d}", "group": "recovery", **kw})

    for i in range(30):                                                                          # exact meshes
        r = random.Random(SEED + 7000 + i)
        w, d, h = r.uniform(60, 200), r.uniform(40, 120), r.uniform(12, 60)
        add(family="exact_mesh", rotated=i % 2 == 1, seed=i, dims=[w, d, h], holes=_holes(r, w, d, h, r.randint(0, 4)), tol=None, form="mesh")
    for i in range(10):                                                                          # convex polygons
        r = random.Random(SEED + 8000 + i)
        h = r.uniform(15, 40)
        cx, cy, R = 50.0, 50.0, r.uniform(35, 60)
        k = r.choice([5, 6, 7, 8])
        poly = [[cx + R * math.cos(2 * math.pi * j / k + 0.3), cy + R * math.sin(2 * math.pi * j / k + 0.3)] for j in range(k)]
        add(family="polygon", rotated=i % 2 == 0, seed=i, polygon=poly, dims=[0, 0, h], holes=[[cx, cy, r.uniform(4, 9), "through"]] + ([[cx + R * 0.45, cy, 3.0, "top:%.2f" % (h * 0.4)]] if i % 2 else []), tol=None, form="mesh")
    for i in range(10):                                                                          # coaxial opposed holes: must not be merged
        r = random.Random(SEED + 9000 + i)
        h = r.uniform(24, 50)
        a, b = r.uniform(0.2, 0.4) * h, r.uniform(0.2, 0.4) * h
        add(family="coaxial_opposed", rotated=i % 2 == 0, seed=i, dims=[90, 60, h], holes=[[45, 30, r.uniform(4, 8), "top:%.2f" % a], [45, 30, 0, "bottom:%.2f" % b]], tol=None, form="mesh", same_radius=True)
    for i in range(20):                                                                          # oriented noisy clouds
        r = random.Random(SEED + 10000 + i)
        w, d, h = r.uniform(80, 150), r.uniform(50, 100), r.uniform(15, 40)
        add(family="oriented_cloud", rotated=i % 2 == 0, seed=i, dims=[w, d, h], holes=_holes(r, w, d, h, r.randint(1, 3)), noise=[0.0, 0.02, 0.05][i % 3], tol=0.3, form="points", oriented=True)
    for i in range(10):                                                                          # unoriented clouds
        r = random.Random(SEED + 11000 + i)
        w, d, h = r.uniform(80, 150), r.uniform(50, 100), r.uniform(15, 40)
        add(family="unoriented_cloud", rotated=i % 2 == 0, seed=i, dims=[w, d, h], holes=_holes(r, w, d, h, r.randint(1, 2)), noise=0.02, tol=0.3, form="points", oriented=False)
    for i in range(20):                                                                          # footprints that are not convex: L, T, U and Z (stair) outlines, exact meshes
        r = random.Random(SEED + 13000 + i)
        a, b = r.uniform(80, 140), r.uniform(60, 110)
        add(family="non_convex", outline="LTUZ"[i % 4], rotated=i % 2 == 1, seed=i, dims=[a, b, r.uniform(12, 35)], cut=[r.uniform(0.3, 0.55) * a, r.uniform(0.3, 0.5) * b], holes=[], tol=None, form="mesh")
    for i in range(10):                                                                          # the same outlines as noisy oriented clouds
        r = random.Random(SEED + 14000 + i)
        a, b = r.uniform(90, 140), r.uniform(70, 110)
        add(family="non_convex_cloud", outline="LTUZ"[i % 4], rotated=i % 2 == 0, seed=i, dims=[a, b, r.uniform(15, 35)], cut=[r.uniform(0.3, 0.55) * a, r.uniform(0.3, 0.5) * b], holes=[],
            noise=[0.0, 0.02, 0.05][i % 3], tol=0.3, form="points", oriented=True)
    for i in range(16):                                                                          # round bosses standing on a cap, top and bottom, with and without holes: exact meshes
        r = random.Random(SEED + 16000 + i)
        w, d, h = r.uniform(80, 150), r.uniform(60, 110), r.uniform(12, 30)
        bs, hs = _bosses_and_holes(r, w, d, h, r.randint(1, 2), r.randint(0, 2))
        add(family="boss", rotated=i % 2 == 1, seed=i, dims=[w, d, h], holes=hs, bosses=bs, tol=None, form="mesh")
    for i in range(8):                                                                           # the same as noisy oriented clouds
        r = random.Random(SEED + 17000 + i)
        w, d, h = r.uniform(90, 150), r.uniform(70, 110), r.uniform(15, 30)
        bs, hs = _bosses_and_holes(r, w, d, h, 1, r.randint(0, 1))
        add(family="boss_cloud", rotated=i % 2 == 0, seed=i, dims=[w, d, h], holes=hs, bosses=bs, noise=[0.0, 0.02, 0.05][i % 3], tol=0.3, form="points", oriented=True)
    kinds = ["disc", "sphere", "tapered", "cavity", "disc", "sphere", "rounded_rect", "cavity", "disc", "l_fillet", "domed_boss", "conical_boss"]
    for i, kd in enumerate(kinds):                                                               # outside the model: nothing may be invented
        add(family="out_of_scope", shape=kd, seed=i, rotated=False, dims=[80, 50, 30], holes=[], tol=None, form="mesh")
    for i in range(10):                                                                          # features at or below the resolution of the sampling
        r = random.Random(SEED + 12000 + i)
        add(family="small_feature", rotated=i % 2 == 0, seed=i, dims=[100, 60, 20], holes=[[r.uniform(25, 75), r.uniform(20, 40), r.uniform(0.6, 1.6), "through"]], tol=None, form="mesh")
    assert len(out) == N_RECOVERY
    return out


def _bosses_and_holes(r: random.Random, w: float, d: float, h: float, nb: int, nh: int) -> tuple[list[list], list[list]]:
    """Bosses (x, y, radius, "top:<height>" | "bottom:<height>") and holes that keep clear of each other and of the edges."""
    placed: list[list] = []
    bosses: list[list] = []
    holes: list[list] = []
    for want, kind in ([("boss", None)] * nb) + ([("hole", None)] * nh):
        for _ in range(200):
            rad = r.uniform(5, 10) if want == "boss" else r.uniform(3, 7)
            x, y = r.uniform(rad + 8, w - rad - 8), r.uniform(rad + 8, d - rad - 8)
            if all(math.hypot(x - o[0], y - o[1]) > rad + o[2] + 8 for o in placed):
                placed.append([x, y, rad])
                if want == "boss":
                    bosses.append([x, y, rad, "%s:%.2f" % (r.choice(["top", "bottom"]), r.uniform(6, 20))])
                else:
                    holes.append([x, y, rad, r.choice(["through", "top:%.2f" % (h * 0.4), "bottom:%.2f" % (h * 0.4)])])
                break
    return bosses, holes


def _holes(r: random.Random, w: float, d: float, h: float, count: int) -> list[list]:
    holes: list[list] = []
    for _ in range(count * 20):
        if len(holes) == count:
            break
        rad = r.uniform(3, min(10, 0.18 * min(w, d)))
        x, y = r.uniform(rad + 6, w - rad - 6), r.uniform(rad + 6, d - rad - 6)
        if all(math.hypot(x - o[0], y - o[1]) > rad + o[2] + 6 for o in holes):
            kind = r.choice(["through", "top:%.2f" % (h * r.uniform(0.25, 0.6)), "bottom:%.2f" % (h * r.uniform(0.25, 0.6))])
            holes.append([x, y, rad, kind])
    return holes


def _build(fx: dict) -> dict:
    import trimesh
    from applications.SPADRA.tests import recon_part_fixtures as FX
    if fx["family"] == "out_of_scope":
        s = fx["shape"]
        if s == "disc":
            m = trimesh.creation.cylinder(radius=25, height=12, sections=128)
        elif s == "sphere":
            m = trimesh.creation.icosphere(subdivisions=3, radius=20)
        elif s in ("rounded_rect", "l_fillet"):                                                  # outlines with rounded corners: not planar walls, so not a prism of straight walls
            from shapely.geometry import Polygon
            if s == "rounded_rect":
                m = trimesh.creation.extrude_polygon(Polygon([(0, 0), (80, 0), (80, 50), (0, 50)]).buffer(-8).buffer(8), 15)
            else:
                m = trimesh.creation.extrude_polygon(Polygon([(0, 0), (60, 0), (60, 20), (20, 20), (20, 50), (0, 50)]).buffer(5).buffer(-5), 15)
        elif s in ("domed_boss", "conical_boss"):                                                 # a boss whose end is not a flat plane: its height is not determined
            from applications.SPADRA.tests import recon_part_fixtures as FX2
            m = trimesh.boolean.union([FX2._box(0, 0, 80, 50, 15), FX2._cyl(8, 14, 20, 60, 25)], engine="manifold")
            if s == "domed_boss":
                cap = trimesh.creation.icosphere(subdivisions=3, radius=8)
                cap.apply_translation([60, 25, 20])
            else:
                cap = trimesh.creation.cone(radius=8, height=8, sections=96)
                cap.apply_translation([60, 25, 20])
            m = trimesh.boolean.union([m, cap], engine="manifold")
        elif s == "tapered":                                                                       # side walls with a draft angle: not parallel to the extrusion
            import numpy as np
            v = np.vstack([np.c_[np.array([[0, 0], [80, 0], [80, 50], [0, 50]]), np.zeros(4)], np.c_[np.array([[8, 6], [72, 6], [72, 44], [8, 44]]), np.full(4, 20.0)]])
            m = trimesh.convex.convex_hull(v)
        else:
            return {**FX.prism(80, 50, 30, [(40, 25, 6, "mid:10:20")]), "truth": []}
        return {"vertices": m.vertices.copy(), "faces": m.faces.copy(), "truth": [], "volume": float(m.volume)}
    if fx["family"] in ("non_convex", "non_convex_cloud"):
        w, d, h = fx["dims"]
        poly = FX.non_convex_outline(fx["outline"], w, d, fx["cut"][0], fx["cut"][1])
        r = random.Random(SEED + 15000 + fx["seed"] + (1000 if fx["family"] == "non_convex_cloud" else 0))
        holes: list = []
        for _ in range(80):
            if len(holes) == 2:
                break
            rad, x, y = r.uniform(3, 7), r.uniform(0, w), r.uniform(0, d)
            if FX.inside_polygon(poly, x, y, rad + 4) and all(math.hypot(x - o[0], y - o[1]) > rad + o[2] + 6 for o in holes):
                holes.append((x, y, rad, r.choice(["through", "top:%.2f" % (h * 0.4)])))
        base = FX.prism_outline(poly, h, holes)
        return FX.rotated(base, fx["seed"] + 100) if fx["rotated"] else base
    holes = [(x, y, rad if rad else fx["holes"][0][2], kind) for x, y, rad, kind in fx["holes"]]
    w, d, h = fx["dims"]
    if fx["family"] in ("boss", "boss_cloud"):
        base = FX.prism(w, d, h, holes, bosses=[tuple(b) for b in fx["bosses"]])
        return FX.rotated(base, fx["seed"] + 100) if fx["rotated"] else base
    base = FX.prism(w, d, h, holes, polygon=[tuple(p) for p in fx["polygon"]] if fx.get("polygon") else None)
    return FX.rotated(base, fx["seed"] + 100) if fx["rotated"] else base


def run_recovery(fx: dict, trace_memory: bool = False) -> dict:
    import tracemalloc
    from applications.SPADRA import recon_features as RF
    from applications.SPADRA.modeller import recon_apply as RA
    from applications.SPADRA.tests import recon_part_fixtures as FX
    res: dict = {"id": fx["id"], "group": "recovery", "family": fx["family"]}
    part = _build(fx)
    src = FX.to_source(part, noise=fx.get("noise", 0.0), seed=fx["seed"], points=fx["form"] == "points", oriented=fx.get("oriented", True)) if fx["form"] == "points" else FX.to_source(part)
    res["input_points"] = len(src["points"]) if fx["form"] == "points" else len(src["faces"])
    if trace_memory:
        tracemalloc.start()
    t0 = time.perf_counter()
    rep = RF.analyze(src, tolerance=fx.get("tol"), seed=fx["seed"])
    t1 = time.perf_counter()
    res["analyze_seconds"] = t1 - t0
    cand = rep["candidate"]
    res.update(planes=len(rep["planes"]), cylinders=len(rep["cylinders"]), has_candidate=cand is not None, unsupported=len(rep["unsupported"]), unexplained_fraction=rep["unexplained_fraction"],
               tolerance=rep["tolerance"], truth_holes=len(part["truth"]))
    if fx["family"] != "out_of_scope":
        res.update(RF.score_features(cand, part["truth"], rep["tolerance"]))
    else:
        res["invented_holes"] = len((cand or {}).get("holes") or [])
        res["invented_bosses"] = len((cand or {}).get("bosses") or [])
    if cand is not None:
        t2 = time.perf_counter()
        v = RA.validate(cand, src, unit="mm", model_unit="mm", tolerance=rep["tolerance"], seed=fx["seed"])
        res["validate_seconds"] = time.perf_counter() - t2
        res.update(validated=v["state"] == "validated", built=v["built"], checks=v.get("checks"))
        if v["built"]:
            m = v["metrics"]
            res.update(iou=m["iou"], chamfer=m["chamfer"], hausdorff=m["hausdorff"], chamfer_p95=m["chamfer_p95"], input_unexplained=m["input_unexplained"], rebuilt_class=v["rebuilt"]["class"])
    if fx["family"] in ("boss", "boss_cloud"):
        bs = RF.score_bosses(cand, part["truth_bosses"], rep["tolerance"])
        res.update(boss_truth=bs["truth_features"], boss_recovered=bs["recovered_features"], boss_recall=bs["recall"], boss_precision=bs["precision"], boss_false_merges=bs["false_merges"], boss_fragmentation=bs["fragmentation"])
    if fx["family"] in ("non_convex", "non_convex_cloud"):                                                 # the recovered outline against the known one: corner count, and area (frame-invariant)
        poly = FX.non_convex_outline(fx["outline"], fx["dims"][0], fx["dims"][1], fx["cut"][0], fx["cut"][1])
        res["truth_corners"] = len(poly)
        res["footprint_corners"] = len(cand["base"]["outline"]) if cand else 0
        if cand:
            o = cand["base"]["outline"]
            area = abs(0.5 * sum(o[k][0] * o[(k + 1) % len(o)][1] - o[(k + 1) % len(o)][0] * o[k][1] for k in range(len(o))))
            res["footprint_area_error"] = abs(area - FX._area(poly)) / FX._area(poly)
    res["seconds"] = time.perf_counter() - t0
    if trace_memory:
        res["peak_traced_mb"] = tracemalloc.get_traced_memory()[1] / 1e6
        tracemalloc.stop()
    return res


# ----------------------------------------------------------------------------------------------------------------------------- driver
def fixtures(group: str) -> list[dict]:
    return {"numeric": numeric_fixtures, "recovery": recovery_fixtures, "bim": bim_fixtures}[group]()


def cmd_run(a: argparse.Namespace) -> None:
    fx = fixtures(a.group)[a.start:a.start + a.count if a.count else None]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    done = set()
    f = out / f"{a.group}.jsonl"
    if f.exists():
        done = {json.loads(l)["id"] for l in f.read_text().splitlines() if l.strip()}
    deadline = time.monotonic() + a.budget
    n = 0
    with f.open("a") as fh:
        for i, x in enumerate(fx):
            if x["id"] in done:
                continue
            if time.monotonic() > deadline:
                print("budget reached; resume with the same command")
                break
            try:
                r = {"numeric": run_numeric, "bim": run_bim}.get(a.group, lambda z: run_recovery(z, trace_memory=(a.start + i) % 7 == 0))(x)
            except Exception as exc:                                                              # noqa: BLE001
                r = {"id": x["id"], "group": a.group, "crashed": True, "error": type(exc).__name__, "message": str(exc)[:300], "trace": traceback.format_exc()[-600:]}
            fh.write(json.dumps(r, default=float) + "\n")
            fh.flush()
            n += 1
    print(f"{a.group}: {n} fixtures run, {len(done)} already done; max RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MB")


def _load(d: str | None, group: str) -> list[dict]:
    if not d:
        return []
    f = Path(d) / f"{group}.jsonl"
    return [json.loads(l) for l in f.read_text().splitlines() if l.strip()] if f.exists() else []


def _pct(xs: list[float], q: float) -> float | None:
    return float(np.percentile(xs, q)) if xs else None


def _rate(xs: list[bool]) -> dict:
    return {"n": len(xs), "count": int(sum(xs)), "rate": (sum(xs) / len(xs)) if xs else None}


def aggregate(d: str | None) -> dict:
    out: dict[str, Any] = {}
    num = _load(d, "numeric")
    if num:
        inv, val = [r for r in num if r["kind"] == "invalid"], [r for r in num if r["kind"] == "valid"]
        rej = [r for r in inv if r.get("rejected")]
        out["numeric"] = {"fixtures": len(num), "crashed": sum(1 for r in num if r.get("crashed")),
                          "invalid_rejected": _rate([bool(r.get("rejected")) for r in inv]), "state_unchanged_after_rejection": _rate([bool(r["state_unchanged"]) for r in rej]),
                          "rejection_structured": _rate([bool(r.get("structured")) for r in rej]), "rejection_names_parameter": _rate([bool(r.get("names_parameter")) for r in rej]),
                          "invalid_silently_accepted": sum(1 for r in inv if r.get("accepted")), "valid_accepted": _rate([bool(r.get("accepted")) for r in val]),
                          "seconds_median": statistics.median(r["seconds"] for r in num if "seconds" in r), "seconds_p95": _pct([r["seconds"] for r in num if "seconds" in r], 95),
                          "accepted_invalid_by_input": sorted({f"{r['command']}:{r.get('id')}" for r in inv if r.get("accepted")})[:40]}
    bim = _load(d, "bim")
    if bim:
        by = lambda k: [r for r in bim if r["kind"] == k]                                       # noqa: E731
        oo, pr, lk, st, rc = by("opening_outside"), by("protected"), by("locked"), by("stale"), by("recovery")
        so, su = by("strict_opening"), by("strict_unknown")
        out["bim"] = {"fixtures": len(bim), "crashed": sum(1 for r in bim if r.get("crashed")),
                      "opening_outside": {"valid_placement_committed": _rate([r.get("valid_status") == "committed" for r in oo]), "valid_placement_statuses": {x: sum(1 for r in oo if r.get("valid_status") == x) for x in sorted({r.get("valid_status") for r in oo})}, "unguarded_command_clipped_silently": sum(1 for r in oo if r.get("direct_clipped")), "silently_committed_clipped": sum(1 for r in oo if r.get("silent_clip")), "committed_without_confirmation": sum(1 for r in oo if r.get("committed_first")),
                                          "held_for_confirmation": sum(1 for r in oo if r.get("first_status") == "needs_confirmation"), "refused_before_commit": sum(1 for r in oo if r.get("first_status") == "rejected"), "inside_wall_after_confirm": _rate([bool(r.get("inside_after_confirm")) for r in oo if "inside_after_confirm" in r]),
                                          "n": len(oo)},
                      "protected": ({"absent": True, "n": len(pr)} if all(r.get("absent") for r in pr) else {"held_for_approval": _rate([bool(r.get("needs_approval")) for r in pr]), "unchanged_before_approval": _rate([bool(r.get("unchanged_before_approval")) for r in pr]),
                                                                                                   "committed_after_approval": _rate([bool(r.get("committed_after_approval")) for r in pr])}),
                      "locked": {"locked_value_changed": sum(1 for r in lk if r.get("locked_value_changed")), "n": len(lk), "outcomes": {o: sum(1 for r in lk if r.get("outcome") == o) for o in sorted({r.get("outcome") for r in lk})}},
                      "stale": {"rejected": _rate([bool(r.get("rejected")) for r in st]), "state_unchanged": _rate([bool(r.get("state_unchanged")) for r in st]), "via_supervised": any(r.get("supervised_supports_revision") for r in st)},
                      "recovery": {"nan_refused": _rate([bool(r.get("nan_refused")) for r in rc]), "rollback_exact": _rate([bool(r.get("rollback_exact")) for r in rc]), "undo_redo_exact": _rate([bool(r.get("undo_redo_exact")) for r in rc]),
                                   "reopen_equal": _rate([bool(r.get("reopen_equal")) for r in rc])},
                      "strict_opening": ({"absent": True, "n": len(so)} if all(r.get("absent") for r in so) else {"n": len(so), "refused": _rate([bool(r.get("strict_refused")) for r in so]), "structured": _rate([bool(r.get("structured")) for r in so]),
                                          "state_unchanged": _rate([bool(r.get("state_unchanged")) for r in so]), "inside_accepted": _rate([bool(r.get("inside_accepted")) for r in so]), "default_behaviour_unchanged": _rate([bool(r.get("default_unchanged")) for r in so])}) if so else None,
                      "strict_unknown": ({"absent": True, "n": len(su)} if all(r.get("absent") for r in su) else {"n": len(su), "refused": _rate([bool(r.get("strict_refused")) for r in su]), "structured": _rate([bool(r.get("structured")) for r in su]),
                                          "suggests_the_right_name": _rate([bool(r.get("suggested")) for r in su]), "state_unchanged": _rate([bool(r.get("state_unchanged")) for r in su]),
                                          "default_silently_ignored": _rate([bool(r.get("default_silently_ignored")) for r in su])}) if su else None,
                      "seconds_median": statistics.median(r["seconds"] for r in bim if "seconds" in r), "seconds_p95": _pct([r["seconds"] for r in bim if "seconds" in r], 95)}
    rec = _load(d, "recovery")
    if rec and not all(r.get("crashed") for r in rec):
        ok = [r for r in rec if not r.get("crashed")]
        scope = [r for r in ok if r["family"] != "out_of_scope"]
        main = [r for r in scope if r["family"] != "small_feature"]
        small = [r for r in scope if r["family"] == "small_feature"]
        nc = [r for r in scope if r["family"] in ("non_convex", "non_convex_cloud")]
        bo = [r for r in scope if r["family"] in ("boss", "boss_cloud")]
        exact = [r for r in ok if r["family"] in ("exact_mesh", "polygon", "coaxial_opposed", "non_convex", "boss") and r.get("iou") is not None]
        sum_ = lambda rs, k: int(sum(r.get(k, 0) for r in rs))                                  # noqa: E731
        truth, got = sum_(main, "truth_features"), sum_(main, "recovered_features")
        out["recovery"] = {"fixtures": len(rec), "crashed": len(rec) - len(ok),
                           "in_scope": {"fixtures": len(main), "truth_holes": truth, "recovered_holes": got, "recall": float(np.mean([r["recall"] for r in main])) if main else None,
                                        "precision": float(np.mean([r["precision"] for r in main])) if main else None, "fragmentation_total": sum_(main, "fragmentation"), "false_merges_total": sum_(main, "false_merges"),
                                        "by_family": {f: {"n": len(rs), "recall": float(np.mean([r["recall"] for r in rs])), "precision": float(np.mean([r["precision"] for r in rs])), "false_merges": sum_(rs, "false_merges"), "fragmentation": sum_(rs, "fragmentation")}
                                                      for f in sorted({r["family"] for r in main}) for rs in [[r for r in main if r["family"] == f]]}},
                           "non_convex_footprints": ({"fixtures": len(nc), "candidates": sum(1 for r in nc if r.get("has_candidate")), "validated": sum(1 for r in nc if r.get("validated")),
                                                      "corners_exact": sum(1 for r in nc if r.get("has_candidate") and r.get("footprint_corners") == r.get("truth_corners")),
                                                      "area_error_median": statistics.median([r["footprint_area_error"] for r in nc if "footprint_area_error" in r] or [0.0]), "area_error_max": max([r["footprint_area_error"] for r in nc if "footprint_area_error" in r] or [0.0]),
                                                      "hole_recall": float(np.mean([r["recall"] for r in nc])), "false_merges": sum_(nc, "false_merges"), "fragmentation": sum_(nc, "fragmentation"),
                                                      "iou_min_exact": min([r["iou"] for r in nc if r["family"] == "non_convex" and r.get("iou") is not None], default=None)} if nc else None),
                           "bosses": ({"fixtures": len(bo), "truth_bosses": sum_(bo, "boss_truth"), "recovered_bosses": sum_(bo, "boss_recovered"), "recall": float(np.mean([r["boss_recall"] for r in bo])), "precision": float(np.mean([r["boss_precision"] for r in bo])),
                                       "false_merges": sum_(bo, "boss_false_merges"), "fragmentation": sum_(bo, "boss_fragmentation"), "candidates": sum(1 for r in bo if r.get("has_candidate")), "validated": sum(1 for r in bo if r.get("validated")),
                                       "iou_min_exact": min([r["iou"] for r in bo if r["family"] == "boss" and r.get("iou") is not None], default=None)} if bo else None),
                           "below_resolution_features": {"fixtures": len(small), "recall": float(np.mean([r["recall"] for r in small])) if small else None, "invented_holes": sum(max(0, r["recovered_features"] - r["truth_features"]) for r in small)},
                           "out_of_scope": {"fixtures": len([r for r in ok if r["family"] == "out_of_scope"]), "invented_holes": sum_([r for r in ok if r["family"] == "out_of_scope"], "invented_holes"), "invented_bosses": sum_([r for r in ok if r["family"] == "out_of_scope"], "invented_bosses"),
                                            "candidates_built": sum(1 for r in ok if r["family"] == "out_of_scope" and r.get("has_candidate")),
                                            "validated": sum(1 for r in ok if r["family"] == "out_of_scope" and r.get("validated"))},
                           "validation": {"candidates": sum(1 for r in ok if r.get("has_candidate")), "validated": sum(1 for r in ok if r.get("validated")),
                                          "validated_not_closed_solid": sum(1 for r in ok if r.get("validated") and r.get("rebuilt_class") != "closed_solid")},
                           "geometry_exact_meshes": {"n": len(exact), "iou_min": min((r["iou"] for r in exact), default=None), "iou_median": statistics.median([r["iou"] for r in exact]) if exact else None,
                                                     "iou_ge_0_99": _rate([r["iou"] >= 0.99 for r in exact])},
                           "distance": {k: {"median": statistics.median([r[k] for r in ok if r.get(k) is not None]), "p95": _pct([r[k] for r in ok if r.get(k) is not None], 95), "max": max(r[k] for r in ok if r.get(k) is not None)}
                                        for k in ("chamfer", "hausdorff", "chamfer_p95") if any(r.get(k) is not None for r in ok)},
                           "latency_seconds": {"analyze_median": statistics.median(r["analyze_seconds"] for r in ok), "analyze_p95": _pct([r["analyze_seconds"] for r in ok], 95),
                                               "total_median": statistics.median(r["seconds"] for r in ok), "total_p95": _pct([r["seconds"] for r in ok], 95)},
                           "peak_traced_mb": {"n": len([r for r in ok if "peak_traced_mb" in r]), "median": statistics.median([r["peak_traced_mb"] for r in ok if "peak_traced_mb" in r] or [0]), "max": max([r["peak_traced_mb"] for r in ok if "peak_traced_mb" in r] or [0])}}
    return out


def cmd_aggregate(a: argparse.Namespace) -> None:
    res = {"environment": {"python": sys.version.split()[0], "platform": platform.platform(), "numpy": np.__version__, "cpus": os.cpu_count()}, "new": aggregate(a.new), "baseline": aggregate(a.base) if a.base else None}
    res["baseline_notes"] = ("Baseline = origin/main with this file added. A section the baseline lacks (feature recovery, protected-element approval) is absent, not failed." if a.base else None)
    text = json.dumps(res, indent=2, default=float)
    if a.json:
        Path(a.json).write_text(text)
    print(text)


def cmd_manifest(a: argparse.Namespace) -> None:
    rows = []
    for g in ("numeric", "recovery", "bim"):
        for fx in fixtures(g):
            rows.append({**{k: fx[k] for k in ("id", "group")}, "digest": hashlib.sha256(json.dumps(fx, sort_keys=True, default=str).encode()).hexdigest()[:16], "spec": fx})
    res = {"seed": SEED, "counts": {"numeric": N_NUMERIC, "recovery": N_RECOVERY, "bim": N_BIM, "total": len(rows)}, "fixtures": rows}
    assert res["counts"]["total"] == N_NUMERIC + N_RECOVERY + N_BIM, res["counts"]
    Path(a.json).write_text(json.dumps(res, indent=1, default=str))
    print(res["counts"])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--group", required=True, choices=("numeric", "recovery", "bim"))
    r.add_argument("--start", type=int, default=0)
    r.add_argument("--count", type=int, default=0)
    r.add_argument("--out", required=True)
    r.add_argument("--budget", type=float, default=150.0, help="seconds before the run stops cleanly (resume with the same command)")
    g = sub.add_parser("aggregate")
    g.add_argument("--new", required=True)
    g.add_argument("--base")
    g.add_argument("--json")
    m = sub.add_parser("manifest")
    m.add_argument("--json", required=True)
    a = ap.parse_args()
    {"run": cmd_run, "aggregate": cmd_aggregate, "manifest": cmd_manifest}[a.cmd](a)


if __name__ == "__main__":
    main()
