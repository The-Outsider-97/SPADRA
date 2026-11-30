"""Modeller performance and memory, measured on the computer that runs it.

    python -m applications.SPADRA.benchmarks.modeller_benchmark [--json out.json]

Every number is wall-clock time (``time.perf_counter``, best of three after one warm-up) or peak Python allocation (``tracemalloc``) for the operation named, run
through the same ``Session.run`` a person's click goes through. Nothing is estimated. The numbers describe THIS computer and Python only; they are not promises.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
import tracemalloc

try:                                                                        # the SGEO schema check needs jsonschema 4; a bench needs none of it
    from ..tests import profiler_env  # noqa: F401
except Exception:                                                           # pragma: no cover
    pass
from ..modeller import templates as T
from ..modeller.model import Model
from ..modeller.session import Session


def best(fn, n=3):
    fn()
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        times.append(time.perf_counter() - t0)
    return min(times)


def peak(fn):
    tracemalloc.start()
    fn()
    _, p = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return p / 2**20


def plane_session(nx, ny, mods=()):
    S = Session(Model("B", "mm"))
    r = S.run("create_primitive", {"kind": "plane", "args": {"width": 20000, "depth": 12000, "nx": nx, "ny": ny}})["result"]
    for k, a in mods:
        S.run("add_modifier", {"body": r["body"], "kind": k, "args": a})
    return S, r["body"]


def main() -> dict:
    out: dict = {"python": sys.version.split()[0], "platform": platform.platform(), "processor": platform.processor() or platform.machine(), "rows": []}
    add = lambda name, **kw: out["rows"].append({"case": name, **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in kw.items()}})

    for tpl in ("tower", "facade", "shell", "space_frame"):
        S = Session(T.build(tpl, tpl, "mm"))
        faces = sum(len(r.mesh.f) for r in S.state.bodies.values())
        add("build template: " + tpl, seconds=best(lambda: Session(T.build(tpl, tpl, "mm"))), faces=faces, peak_mb=peak(lambda: Session(T.build(tpl, tpl, "mm"))))

    counter = [0]

    def bump(S, key, base):
        counter[0] += 1
        S.run("set_param", {"key": key, "value": base + counter[0] * 0.01})        # a different value every call, so every call is a real change

    S = Session(T.build("tower", "t", "mm"))
    add("tower: change the Twist parameter (only the twist step is recomputed)", seconds=best(lambda: bump(S, "Twist", 90), 5), stats=S.stats())
    S = Session(T.build("facade", "f", "mm"))
    add("facade (480 panels): change Twist (re-evaluates twist, panels and validation)", seconds=best(lambda: bump(S, "Twist", 30), 3))
    S = Session(T.build("space_frame", "s", "mm"))
    add("space frame (%d members): change Rise" % (S.run("diagnostics", {})["result"]["bodies"]["b2"]["components"]), seconds=best(lambda: bump(S, "Rise", 35), 3))

    for n in (50, 100, 200):
        name = "plane %dx%d (%d faces) + bend + twist" % (n, n, n * n)
        build = lambda n=n: plane_session(n, n, [("bend", {"angle": 30, "axis": "y", "toward": "z"}), ("twist", {"angle": 20, "axis": "y"})])
        t = best(build, 1)
        add(name, seconds=t, peak_mb=peak(build))
    S, b = plane_session(100, 100, [("bend", {"angle": 30, "axis": "y", "toward": "z"})])
    add("plane 100x100 + bend: tessellate for the viewport", seconds=best(lambda: S.run("scene", {})))
    n = [0]
    add("plane 100x100 + bend: edit the bend angle", seconds=best(lambda: (n.__setitem__(0, n[0] + 1), S.run("edit_modifier", {"modifier": next(iter(S.model.d["modifiers"])), "args": {"angle": 30 + n[0]}}))[1], 3))
    S.run("convert_to_mesh", {"body": b})
    add("10,000-face editable mesh: extrude 1 face", seconds=best(lambda: S.run("extrude_faces", {"body": b, "faces": [next(iter(S.state.bodies[b].mesh.f))], "distance": 10}), 1))
    out["notes"] = ["best of 3 runs after a warm-up (1 run for the largest cases); times are for Python on this computer",
                    "peak_mb is tracemalloc's peak Python allocation during the whole case, not process memory"]
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    a = ap.parse_args()
    res = main()
    for r in res["rows"]:
        print("%-78s %s" % (r["case"], {k: v for k, v in r.items() if k != "case"}))
    if a.json:
        open(a.json, "w", encoding="utf-8").write(json.dumps(res, indent=2))
