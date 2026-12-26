"""Benchmark for feature recovery, face identity, all-or-nothing edits and simulation readiness: 240 deterministic cases on real SPADRA code, and the same file runs on an older checkout.

    python -m applications.SPADRA.tests.benchmark_features --out DIR [--group reconstruction|transactions|readiness|persistence|timing] [--start N --count M]
    python -m applications.SPADRA.tests.benchmark_features --aggregate DIR [--base DIR] [--json FILE]

  reconstruction  100 solids made outside SPADRA (manifold3d, SGEO B-reps): named shapes plain and turned, seeded random parts, B-reps; judged by a volume and an IoU computed with manifold3d
  transactions     60 requests on a drilled plate: 40 that must be refused without a trace, 20 that must work and leave a valid solid
  readiness        40 parts and specifications with the verdict each step has to give
  persistence      40 face references through edits, Booleans, undo/redo, save/reload and another document: after each the reference must be on the same face, or say that it is not
  timing           Boolean, save, load and recovery times and the memory peak

One JSON line per case. ``wrong`` counts answers that claim something untrue (a part marked validated that is not the input, a reference that says ok on another face); it is kept apart from ``failed``,
which only means that nothing usable came out. Whatever an older checkout does not have is ``absent``, neither passed nor failed. No figures are combined into a score.
"""
from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Callable

import numpy as np

from applications.SPADRA.modeller import sgeo_io as IO
from applications.SPADRA.modeller.errors import ModellerConflict, ModellerError, ModellerNotFound
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import OPERATIONS, Session
from applications.SPADRA.tests import solid_fixtures as SF

REFUSED = (ModellerError, ModellerConflict, ModellerNotFound)
ROUND = {"cylinder": [20], "plate_two_holes": [6, 5], "bracket": [6], "stepped_shaft": [20, 12, 8], "shaft_with_key": [20, 12], "boss_plate": [15, 7], "counterbore": [5, 10], "cross_holes": [8, 6], "slot_and_hole": [5], "tube": [30, 20],
         "pocket_with_island": [10], "box": [], "wedge": [], "stadium": [], "half_turn": [], "ring": []}


def undo(S: Session) -> None:
    S.undo_one()


# ---------------------------------------------------------------------------------------------------------------- reconstruction
def reconstruction() -> list[tuple[str, Callable[[], dict]]]:
    from src.utils.spatial_formats.sgeo import brep_build as BB
    from src.utils.spatial_formats.sgeo.brep_mesh import tessellate_brep
    out: list[tuple[str, Callable[[], dict]]] = []
    for name in SF.SHAPES:
        for turn in (None, 3):
            out.append((f"{name}{'-turned' if turn else ''}", lambda name=name, turn=turn: _recover(SF.moved(SF.SHAPES[name](), turn) if turn else SF.SHAPES[name](), radii=ROUND[name])))
    out += [(f"random-{seed}", lambda seed=seed: _recover(SF.random_part(seed))) for seed in range(40, 84)]
    rng = np.random.default_rng(5)
    for i in range(24):
        a, b, c = (float(x) for x in rng.uniform(8, 60, 3))
        make = [lambda: BB.brep_box((a, b, c)), lambda: BB.brep_cylinder(a / 2, c), lambda: BB.brep_cylinder(a / 2, c, radius_top=a / 5), lambda: BB.brep_extrusion([[0, 0], [a, 0], [a, b], [0, b]], c, [[[a * .3, b * .3], [a * .6, b * .3], [a * .6, b * .7], [a * .3, b * .7]]]),
                lambda: BB.brep_torus(a, a / 5), lambda: BB.brep_extrusion([[0, 0], [a, 0], [a, b / 2], [a / 2, b / 2], [a / 2, b], [0, b]], c)][i % 6]
        rec = make()

        def run(rec=rec):
            t = tessellate_brep(rec, radial_segments=64)
            m = SF.M.Manifold(SF.M.Mesh64(vert_properties=np.asarray(t["vertices"], float), tri_verts=np.asarray(t["faces"], np.uint64)))
            return _recover(m, source={"kind": "brep", "brep": rec})
        out.append((f"brep-{i}", run))
    return out


def _recover(m: Any, radii: list[float] | None = None, source: dict | None = None) -> dict:
    from applications.SPADRA.modeller import recon_apply as RA
    src = source or SF.source(m)
    t0 = time.perf_counter()
    try:
        from applications.SPADRA import recon_recover as RR
        r = RR.recover(src)
    except ImportError:                                                                # the checkout before this work: the plate reader is all there was
        from applications.SPADRA import recon_features as RF
        if src["kind"] != "mesh":
            return {"result": "absent", "why": "B-reps could not be read"}
        r = RF.analyze(src)
        if r["candidate"] is not None:
            r["validation"] = RA.validate(r["candidate"], src, unit="mm", model_unit="mm", tolerance=r["tolerance"])
            r["candidate"]["state"] = r["validation"]["state"]
    row: dict[str, Any] = {"seconds": time.perf_counter() - t0, "triangles": m.num_tri(), "reader": r.get("reader", "plate")}
    c = r["candidate"]
    if c is None:
        return {**row, "result": "refused", "why": (r["unsupported"] or [{"reason": "no candidate"}])[0]["reason"][:160]}
    row["state"], row["tolerance"] = c["state"], r["tolerance"]
    met = (r.get("validation") or {}).get("metrics") or {}
    row.update({k: met.get(k) for k in ("chamfer", "hausdorff")})
    try:
        S, made = RA.build(c, "mm")
    except ModellerError as exc:
        return {**row, "result": "wrong" if c["state"] == "validated" else "failed", "why": str(exc)[:160]}
    v, t = RA.body_triangles(S, made["body"])
    other = SF.M.Manifold(SF.M.Mesh64(vert_properties=np.ascontiguousarray(v, dtype=np.float64), tri_verts=np.ascontiguousarray(t, dtype=np.uint64)))
    both = (m ^ other).volume()
    row["iou"] = both / (m.volume() + other.volume() - both) if other.num_tri() else 0.0
    row["volume_error"] = abs(other.volume() / m.volume() - 1)
    bodies = S.model.d["bodies"]
    row["features"] = len(bodies)
    if radii is not None:
        got = sorted(float(p["value"]) for p in S.model.d["params"].values() if "radius" in p["name"].lower() and isinstance(p["value"], (int, float)))
        hit, left = 0, list(got)
        for x in radii:
            k = next((g for g in left if abs(g - x) <= max(row["tolerance"], 5e-3 * x)), None)
            if k is not None:
                left.remove(k)
                hit += 1
        row["rounds"] = {"true": len(radii), "found": len(got), "right": hit}
    height = next((p["name"] for p in S.model.d["params"].values() if p["name"] == "BaseHeight"), None)
    if height:                                                                         # does the rebuilt part follow a change of its main size, and stay a valid solid?
        try:
            S.run("set_param", {"key": height, "value": float(S.model.d["params"][height]["value"]) * 1.25})
            row["edit"] = bool(S.state.reports[made["body"]]["ok"])
        except ModellerError as exc:
            row["edit"], row["edit_why"] = False, str(exc)[:120]
    good = row["iou"] >= 0.99 and row["volume_error"] <= 0.01
    return {**row, "result": "wrong" if c["state"] == "validated" and not good else "passed" if c["state"] == "validated" else "failed"}


# ------------------------------------------------------------------------------------------------------------------ transactions
def _plate(unit: str = "mm") -> tuple[Session, str, str, str]:
    S = Session(Model("t", unit))
    a = S.run("create_primitive", {"kind": "box", "args": {"width": 100, "depth": 60, "height": 20}})["result"]["body"]
    b = S.run("create_primitive", {"kind": "cylinder", "args": {"radius": 5, "height": 40, "segments": 16}, "position": [20, 0, -5]})["result"]["body"]
    m = S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": b}})["result"]["modifier"]
    return S, a, b, m


def transactions() -> list[tuple[str, Callable[[], dict]]]:
    out: list[tuple[str, Callable[[], dict]]] = []
    inf = float("inf")

    def refuse(name: str, op: str, args: Callable[[str, str, str], dict], **kw: Any) -> None:
        def run() -> dict:
            S, a, b, m = _plate()
            if op not in OPERATIONS:
                return {"result": "absent"}
            before = (S.model.digest(), S.model.d["revision"], len(S.undo))
            try:
                S.run(op, args(a, b, m), **kw)
            except REFUSED as exc:
                clean = (S.model.digest(), S.model.d["revision"], len(S.undo)) == before
                return {"result": "passed" if clean else "wrong", "why": str(exc)[:120]}
            except Exception as exc:                                                   # noqa: BLE001 - an error that is not the model's own is a failure, whatever it is
                return {"result": "failed", "why": f"{type(exc).__name__}: {exc}"[:160]}
            return {"result": "wrong", "why": "accepted"}
        out.append(("refuse-" + name, run))

    def works(name: str, op: str, args: Callable[[str, str, str], dict]) -> None:
        def run() -> dict:
            S, a, b, m = _plate()
            if op not in OPERATIONS:
                return {"result": "absent"}
            S.run(op, args(a, b, m))
            ok = all(r["ok"] for r in S.state.reports.values())
            d = S.model.digest()
            undo(S)
            S.redo_one()
            return {"result": "passed" if ok and S.model.digest() == d else "failed"}
        out.append(("work-" + name, run))
    for i, v in enumerate((0, -1, float("nan"), inf, True, [1], {"expr": "1/0"}, {"expr": "Nope"}, {"expr": "__import__('os')"}, 1e300)):
        refuse(f"width-{i}", "set_dimension", lambda a, b, m, v=v: {"body": a, "name": "width", "value": v})
        refuse(f"radius-{i}", "set_dimension", lambda a, b, m, v=v: {"body": b, "name": "radius", "value": v})
    refuse("self", "add_modifier", lambda a, b, m: {"body": a, "kind": "boolean", "args": {"operation": "union", "operand": a}})
    refuse("loop", "add_modifier", lambda a, b, m: {"body": b, "kind": "boolean", "args": {"operation": "union", "operand": a}})
    refuse("operation", "add_modifier", lambda a, b, m: {"body": a, "kind": "boolean", "args": {"operation": "divide", "operand": b}})
    refuse("operand", "add_modifier", lambda a, b, m: {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": "b99"}})
    refuse("modifier", "add_modifier", lambda a, b, m: {"body": a, "kind": "melt", "args": {}})
    refuse("argument", "add_modifier", lambda a, b, m: {"body": a, "kind": "boolean", "args": {"operand": b, "speed": 3}})
    refuse("delete-operand", "delete_body", lambda a, b, m: {"body": b})
    refuse("missing-body", "set_dimension", lambda a, b, m: {"body": "b99", "name": "width", "value": 3})
    refuse("missing-face", "make_reference", lambda a, b, m: {"body": a, "kind": "face", "element": "nope"})
    refuse("missing-parameter", "set_param", lambda a, b, m: {"key": "nope", "value": 1})
    refuse("stale", "set_dimension", lambda a, b, m: {"body": a, "name": "width", "value": 90}, expected_revision=1)
    refuse("future", "set_dimension", lambda a, b, m: {"body": a, "name": "width", "value": 90}, expected_revision=99)
    refuse("flat-tool", "set_dimension", lambda a, b, m: {"body": b, "name": "height", "value": 0})
    refuse("open-mesh", "create_mesh", lambda a, b, m: {"vertices": [[0, 0, 0], [1, 0, 0]], "faces": [[0, 1, 2]]})
    refuse("nan-mesh", "create_mesh", lambda a, b, m: {"vertices": [[0, 0, 0], [1, 0, 0], [float("nan"), 1, 0]], "faces": [[0, 1, 2]]})
    refuse("candidate-empty", "apply_reconstruction", lambda a, b, m: {"candidate": {}})
    refuse("candidate-forged", "apply_reconstruction", lambda a, b, m: {"candidate": {"kind": "feature_tree", "unit": "mm", "root": {}}, "state": "validated"})
    refuse("sketch-missing", "set_sketch", lambda a, b, m: {"body": a, "rings": [{"circle": {"center": [0, 0], "radius": 3}}]})
    refuse("clearance", "interference", lambda a, b, m: {"clearance": -1})
    refuse("angle", "labelled_mesh", lambda a, b, m: {"body": a, "angle": 0})
    for i, (w, r) in enumerate(((60, 5), (300, 9), (100.5, 0.5), (1000, 29), (45, 2.5))):
        works(f"width-{i}", "set_dimension", lambda a, b, m, w=w: {"body": a, "name": "width", "value": w})
        works(f"radius-{i}", "set_dimension", lambda a, b, m, r=r: {"body": b, "name": "radius", "value": r})
        works(f"segments-{i}", "set_dimension", lambda a, b, m, i=i: {"body": b, "name": "segments", "value": 8 + 13 * i})
        works(f"move-{i}", "move_objects", lambda a, b, m, i=i: {"objects": ["o1", "o3"], "delta": [i * 7.3, -i, i / 3]})
    return out


# -------------------------------------------------------------------------------------------------------------------- readiness
def readiness() -> list[tuple[str, Callable[[], dict]]]:
    out: list[tuple[str, Callable[[], dict]]] = []

    def case(name: str, build: Callable[[], tuple[Session, str]], spec: dict, want: dict[str, str]) -> None:
        def run() -> dict:
            if "readiness" not in OPERATIONS:
                return {"result": "absent"}
            S, body = build()
            r = S.run("readiness", {"body": body, "spec": spec})["result"]
            got = {s["stage"]: s["state"] for s in r["stages"]}
            claimed = r["structural_verdict"] is not None or got["simulation"] != "not_assessed"
            missed = {k: [v, got[k]] for k, v in want.items() if got[k] != v}
            return {"result": "wrong" if claimed or any(b == "passed" for _, b in missed.values()) else "failed" if missed else "passed", "missed": missed}
        out.append((name, run))

    def plate():
        S, a, _, _ = _plate()
        return S, a

    def prim(kind: str, **args: Any):
        def f():
            S = Session(Model("t", "mm"))
            return S, S.run("create_primitive", {"kind": kind, "args": args})["result"]["body"]
        return f

    def sheet():
        S = Session(Model("t", "mm"))
        return S, S.run("create_mesh", {"vertices": [[0, 0, 0], [9, 0, 0], [9, 9, 0], [0, 9, 0]], "faces": [[0, 1, 2, 3]]})["result"]["body"]

    def two(dx: float):
        def f():
            S = Session(Model("t", "mm"))
            a, b = (S.run("create_primitive", {"kind": "box", "args": {"width": 10, "depth": 10, "height": 10}, "position": [x, 0, 0]})["result"]["body"] for x in (0, dx))
            S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "union", "operand": b}})
            return S, a
        return f

    def wedge(h: float):
        def f():
            S = Session(Model("t", "mm"))
            return S, S.run("create_mesh", {"vertices": [[0, 0, 0], [100, 0, 0], [100, 0, h], [0, 50, 0], [100, 50, 0], [100, 50, h]], "faces": [[0, 1, 2], [3, 5, 4], [0, 3, 4, 1], [1, 4, 5, 2], [0, 2, 5, 3]]})["result"]["body"]
        return f
    fine = {"specification": "passed", "operations": "passed", "solid": "passed", "mesh": "passed"}
    for kind, args in (("box", {"width": 10, "depth": 20, "height": 30}), ("cylinder", {"radius": 5, "height": 9}), ("sphere", {"radius": 7}), ("cone", {"radius": 5, "height": 12})):
        case("shape-" + kind, prim(kind, **args), {}, {"solid": "passed"})
    case("plate", plate, {"element_size": 3}, fine)
    case("plate-unit", plate, {"unit": "mm"}, fine)
    for i, spec in enumerate(({"unit": "m"}, {"unit": 3}, {"element_size": 0}, {"element_size": -1}, {"element_size": float("nan")}, {"element_size": "x"}, {"element_size": True}, {"wind": 3}, {"material": 5}, {"material": {}}, {"material": {"youngs_modulus_gpa": 210, "poissons_ratio": 0.5}},
                              {"material": {"youngs_modulus_gpa": 0, "poissons_ratio": 0.3}})):
        case(f"specification-{i}", plate, spec, {"specification": "failed", "solid": "passed"})
    case("material", plate, {"material": {"youngs_modulus_gpa": 210, "poissons_ratio": 0.3}}, fine)
    case("open", sheet, {}, {"solid": "failed", "mesh": "blocked"})
    case("loose", two(30), {}, {"solid": "passed", "mesh": "warning"})
    case("joined", two(5), {}, fine)
    for h, want in ((1, "warning"), (2, "warning"), (4, "warning"), (8, "warning"), (12, "passed"), (40, "passed")):
        case(f"wedge-{h}", wedge(h), {}, {"solid": "passed", "mesh": want})
    case("coarse", plate, {"element_size": 45}, {"mesh": "warning"})
    left, right = {"name": "fix", "kind": "support", "faces": ["f-x:0:0"]}, {"name": "pull", "kind": "load", "faces": ["f+x:0:0"]}
    for name, b, want in (("both", [left, right], "passed"), ("one", [left], "warning"), ("gone", [left, {**right, "faces": ["f+q"]}], "failed"), ("double", [left, {**right, "faces": left["faces"]}], "failed"), ("kind", [{**left, "kind": "glue"}, right], "failed"), ("nothing", None, "not_requested"),
                          ("empty", [{**left, "faces": []}, right], "failed"), ("text", "all", "failed"), ("round", [left, {**right, "faces": ["b4:side"]}], "passed"), ("number", [left, 5], "failed"), ("reference", [left, {**right, "faces": [{"reference": "r77"}]}], "failed")):
        case("boundary-" + name, plate, {"boundaries": b}, {"boundaries": want, "solid": "passed"})
    return out


# ------------------------------------------------------------------------------------------------------------------ persistence
def persistence() -> list[tuple[str, Callable[[], dict]]]:
    out: list[tuple[str, Callable[[], dict]]] = []

    def edit(k: int) -> Callable[[Session, str, str, str], Session]:
        def tool(S, a, b, m, seg):
            S.run("set_dimension", {"body": b, "name": "segments", "value": seg})
            return S

        def saved(S):
            with tempfile.TemporaryDirectory() as tmp:
                IO.save(S, tmp + "/m.sgeo")
                return IO.open_file(tmp + "/m.sgeo")[0]

        def second(S, a, b, m):
            c = S.run("create_primitive", {"kind": "box", "args": {"width": 12, "depth": 12, "height": 30}, "position": [-20, 0, 5]})["result"]["body"]
            S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "union", "operand": c}})
            return S

        def back(S, a, b, m):
            S.run("set_dimension", {"body": a, "name": "depth", "value": 80})
            tool(S, a, b, m, 27)
            undo(S)
            undo(S)
            S.redo_one()
            return S

        def wider(S, a, b, m):
            for n, v in (("width", 130), ("depth", 90), ("height", 35)):
                S.run("set_dimension", {"body": a, "name": n, "value": v})
            return S
        return [lambda S, a, b, m: tool(S, a, b, m, 9), lambda S, a, b, m: tool(S, a, b, m, 40), second, back, wider, lambda S, a, b, m: saved(tool(second(S, a, b, m), a, b, m, 33)),
                lambda S, a, b, m: (S.run("edit_modifier", {"modifier": m, "enabled": False}), S.run("edit_modifier", {"modifier": m, "enabled": True}), S)[2], lambda S, a, b, m: saved(back(S, a, b, m))][k]

    def case(name: str, before: bool, axis: int, sign: int, k: int) -> None:
        def run() -> dict:
            S = Session(Model("t", "mm"))
            a = S.run("create_primitive", {"kind": "box", "args": {"width": 100, "depth": 60, "height": 20}})["result"]["body"]
            b = S.run("create_primitive", {"kind": "cylinder", "args": {"radius": 5, "height": 40, "segments": 16}, "position": [20, 0, -5]})["result"]["body"]
            look = lambda: next(f for f in S.state.bodies[a].mesh.f if S.state.bodies[a].mesh.face_normal(f)[axis] * sign > 0.999)          # noqa: E731
            ref = S.run("make_reference", {"body": a, "kind": "face", "element": look()})["result"]["reference"] if before else None
            m = S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": b}})["result"]["modifier"]
            if ref is None:
                ref = S.run("make_reference", {"body": a, "kind": "face", "element": look()})["result"]["reference"]
            T = edit(k)(S, a, b, m)
            state = T.state.refs[ref]["state"]
            if state == "lost":
                return {"result": "failed", "why": "lost, though the face is still there"}
            mesh, e = T.state.bodies[a].mesh, T.model.d["references"][ref]["element"]
            same = e in mesh.f and mesh.face_normal(e)[axis] * sign > 0.999
            return {"result": "passed" if same else "wrong", "state": state}
        out.append((name, run))
    for k in range(8):
        for before, (axis, sign) in ((True, (2, 1)), (True, (0, 1)), (False, (0, -1)), (False, (1, 1)), (False, (2, -1))):
            case(f"edit{k}-{'before' if before else 'after'}-{'xyz'[axis]}{'+' if sign > 0 else '-'}", before, axis, sign, k)
    return out


# ----------------------------------------------------------------------------------------------------------------------- timing
def timing() -> list[tuple[str, Callable[[], dict]]]:
    def repeat(work: Callable[[], Any], n: int) -> dict:
        t = []
        for _ in range(n):
            s = time.perf_counter()
            work()
            t.append((time.perf_counter() - s) * 1000)
        return {"result": "passed", "median_ms": statistics.median(t), "p95_ms": sorted(t)[max(0, math.ceil(0.95 * n) - 1)], "runs": n}

    def drill() -> dict:
        S, a, b, m = _plate()
        k = iter(range(10_000))
        return repeat(lambda: S.run("set_dimension", {"body": a, "name": "width", "value": 100 + next(k)}), 60)

    def many() -> dict:
        S = Session(Model("t", "mm"))
        a = S.run("create_primitive", {"kind": "box", "args": {"width": 300, "depth": 300, "height": 20}})["result"]["body"]
        for i in range(25):
            b = S.run("create_primitive", {"kind": "cylinder", "args": {"radius": 8, "height": 40, "segments": 32}, "position": [-120 + 60 * (i % 5), -120 + 60 * (i // 5), -5]})["result"]["body"]
            S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": b}})
        k = iter(range(10_000))
        return repeat(lambda: S.run("set_dimension", {"body": a, "name": "width", "value": 300 + next(k)}), 8)

    def plain() -> dict:
        S = Session(Model("t", "mm"))
        a = S.run("create_primitive", {"kind": "box", "args": {"width": 10, "depth": 10, "height": 10}})["result"]["body"]
        k = iter(range(10_000))
        return repeat(lambda: S.run("set_dimension", {"body": a, "name": "width", "value": 10 + next(k)}), 200)

    def io() -> dict:
        S, *_ = _plate()
        with tempfile.TemporaryDirectory() as tmp:
            return repeat(lambda: (IO.save(S, tmp + "/m.sgeo", overwrite=True, force=True), IO.open_file(tmp + "/m.sgeo")), 25)
    return [("resize-box", plain), ("resize-drilled-plate", drill), ("resize-plate-25-holes", many), ("save-and-open", io)]


GROUPS = {"reconstruction": reconstruction, "transactions": transactions, "readiness": readiness, "persistence": persistence, "timing": timing}


def run(groups: list[str], out: Path, start: int, count: int | None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for g in groups:
        cases = GROUPS[g]()
        with open(out / f"{g}.jsonl", "a", encoding="utf-8") as f:
            for i, (name, work) in enumerate(cases[start:None if count is None else start + count], start=start):
                t0 = time.perf_counter()
                try:
                    row = work()
                except Exception as exc:                                               # noqa: BLE001 - a crash is a result, not the end of the run
                    row = {"result": "failed", "why": f"{type(exc).__name__}: {exc}"[:200], "trace": traceback.format_exc()[-600:]}
                row = {"group": g, "index": i, "case": name, "ms": (time.perf_counter() - t0) * 1000, **row}
                f.write(json.dumps(row) + "\n")
                f.flush()
        peak = None
        try:
            import resource                                                            # not on Windows: the memory peak is then left out
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        except ImportError:
            pass
        (out / f"{g}.info.json").write_text(json.dumps({"python": platform.python_version(), "system": platform.platform(), "peak_rss_mb": peak, "cases": len(cases)}))


def aggregate(folder: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for g in GROUPS:
        p = folder / f"{g}.jsonl"
        if not p.exists():
            continue
        rows = list({r["index"]: r for r in map(json.loads, p.read_text(encoding="utf-8").splitlines())}.values())
        n = {k: sum(r["result"] == k for r in rows) for k in ("passed", "failed", "wrong", "refused", "absent")}
        one: dict[str, Any] = {"cases": len(rows), **n, "not_passed": [f"{r['case']}: {r['result']} {r.get('why', r.get('missed', ''))}" for r in rows if r["result"] not in ("passed", "absent")]}
        if (folder / f"{g}.info.json").exists():
            one["peak_rss_mb"] = json.loads((folder / f"{g}.info.json").read_text())["peak_rss_mb"]
        if g == "reconstruction":
            seen = [r for r in rows if r.get("iou") is not None]
            pick = lambda k: [r[k] for r in seen if isinstance(r.get(k), (int, float))]            # noqa: E731
            rounds = [r["rounds"] for r in rows if r.get("rounds")]
            sec = sorted(r["seconds"] for r in rows if "seconds" in r)
            edits = [r["edit"] for r in rows if "edit" in r]
            one.update({"iou_median": statistics.median(pick("iou")) if seen else None, "iou_worst": min(pick("iou"), default=None), "volume_error_median": statistics.median(pick("volume_error")) if seen else None,
                        "volume_error_worst": max(pick("volume_error"), default=None), "hausdorff_median": statistics.median(pick("hausdorff")) if pick("hausdorff") else None, "chamfer_median": statistics.median(pick("chamfer")) if pick("chamfer") else None,
                        "features_median": statistics.median(pick("features")) if seen else None, "features_most": max(pick("features"), default=None),
                        "round_precision": sum(r["right"] for r in rounds) / max(1, sum(r["found"] for r in rounds)), "round_recall": sum(r["right"] for r in rounds) / max(1, sum(r["true"] for r in rounds)),
                        "edits_ok": f"{sum(edits)} of {len(edits)}", "seconds_median": statistics.median(sec) if sec else None, "seconds_p95": sec[max(0, math.ceil(0.95 * len(sec)) - 1)] if sec else None})
        if g == "timing":
            one["times"] = {r["case"]: {k: round(r[k], 3) for k in ("median_ms", "p95_ms") if k in r} for r in rows}
        out[g] = one
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--group", choices=[*GROUPS, "all"], default="all")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--count", type=int)
    ap.add_argument("--aggregate", type=Path)
    ap.add_argument("--base", type=Path)
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    if a.aggregate:
        res = {"after": aggregate(a.aggregate), **({"before": aggregate(a.base)} if a.base else {})}
        text = json.dumps(res, indent=1)
        if a.json:
            a.json.write_text(text, encoding="utf-8")
        print(text)
        return
    if not a.out:
        ap.error("--out DIR is needed")
    run(list(GROUPS) if a.group == "all" else [a.group], a.out, a.start, a.count)


if __name__ == "__main__":
    main()
