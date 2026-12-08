"""Measure (not claim) the latency of everyday operations on projects of 100 to 5,000 placed elements.

    python -m applications.SPADRA.tests.benchmark_scale [--scales 100,300,1000,5000] [--runs 20] [--op-budget-s 40] [--place 100,300] [--json out.json]

The project at each scale is built in one SGEO transaction (copies of one command-placed door), because placing thousands one command at a time is the very
cost under test; ``--place`` times that one-at-a-time path separately. Operations: place one more element, move one, edit the type all of them depend on,
undo that edit, read the 3D scene, and serialize the model. Each reports p50/p95 over as many of ``--runs`` samples as fit in ``--op-budget-s`` (at least 3;
the count is recorded). Every scale also checks correctness: element count, the width of every instance after the type edit and after its undo.
Peak RSS is the process high-water mark. No browser frame time is measured here. The numbers describe the machine they were taken on and nothing else.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time

from applications.SPADRA.project import Project

from .benchmark_parametric import door_family, peak_rss_mb, quantiles


def point(i: int) -> list[float]:
    return [(i % 50) * 1500.0, (i // 50) * 1500.0]


def project_with_family() -> tuple[Project, str, str]:
    p = Project.create("Scale")
    level = p.manifest["levels"][0]["id"]
    fid = door_family(p)
    p.execute("family.type_define", {"id": fid, "name": "D", "values": {"width": 900}})
    return p, level, fid


def built(n: int) -> tuple[Project, str, str, list[str]]:
    p, level, fid = project_with_family()
    first = p.execute("family.place", {"family": fid, "level": level, "point": point(0), "type": "D"})["result"]["id"]
    template = p.model.get(first)
    ops = []
    for i in range(1, n):
        t = list(template["transform"])
        t[3], t[7] = point(i)[0] / 1000.0, point(i)[1] / 1000.0
        ops.append({"op": "instantiate", "family_id": fid, "family_type": "D", "name": template["name"], "transform": t,
                    "metadata": {**template["metadata"], "spadra:point": point(i)}})
    ids = [first]
    for start in range(0, len(ops), 1000):                                   # SGEO's batch limit
        ids += p.model.apply(ops[start:start + 1000])
    return p, level, fid, ids


def sample(fn, runs: int, budget_s: float) -> dict:
    samples, started = [], time.perf_counter()
    while len(samples) < runs and (len(samples) < 3 or time.perf_counter() - started < budget_s):
        samples.append(fn() * 1000.0)
    return quantiles(samples)


def clock(fn) -> float:
    t = time.perf_counter()
    fn()
    return time.perf_counter() - t


def widths(p: Project, ids: list[str]) -> set[float]:
    wanted = set(ids)
    return {round(o["geometry"]["size"][0], 9) for o in p.model._model.objects if o["id"] in wanted}


def measure(n: int, runs: int, budget_s: float) -> dict:
    started = time.perf_counter()
    p, level, fid, ids = built(n)
    row: dict = {"elements": n, "batch_setup_ms": round((time.perf_counter() - started) * 1000.0, 1), "failures": []}
    if len(p.model) != n or widths(p, ids) != {0.9}:
        row["failures"].append("setup does not hold the expected elements")
    counter = [n]

    def place() -> float:
        counter[0] += 1
        taken = clock(lambda: p.execute("family.place", {"family": fid, "level": level, "point": point(counter[0]), "type": "D"}))
        p.undo()                                                             # keep the size fixed
        return taken

    def move() -> float:
        taken = clock(lambda: p.execute("model.move", {"id": ids[n // 2], "dx": 0.01}))
        p.undo()
        return taken

    undo_samples: list[float] = []

    def type_edit() -> float:
        taken = clock(lambda: p.execute("family.type_update", {"id": fid, "name": "D", "values": {"width": 1000}}))
        if widths(p, ids) != {1.0}:
            row["failures"].append("type edit did not reach every instance")
        undo_samples.append(clock(p.undo))
        if widths(p, ids) != {0.9} or len(p.model) != n:
            row["failures"].append("undo did not restore every instance")
        return taken

    row["place_one"] = sample(place, runs, budget_s)
    row["move_one"] = sample(move, runs, budget_s)
    row["type_edit_all"] = sample(type_edit, runs, budget_s)
    row["undo_type_edit"] = quantiles([s * 1000.0 for s in undo_samples])
    row["read_scene"] = sample(lambda: (p._cache.clear(), clock(lambda: json.dumps(p.scene_data(5_000_000))))[1], runs, budget_s)
    row["serialize_model"] = sample(lambda: clock(p.model.dumps), runs, budget_s)
    row["peak_rss_mb_so_far"] = peak_rss_mb()
    row["failures"] = sorted(set(row["failures"]))
    return row


def placing(n: int) -> dict:
    p, level, fid = project_with_family()
    each = [clock(lambda i=i: p.execute("family.place", {"family": fid, "level": level, "point": point(i), "type": "D"})) * 1000.0 for i in range(n)]
    return {"elements": n, "total_ms": round(sum(each), 1), "per_place": quantiles(each), "last_10_per_place": quantiles(each[-10:]),
            "correct": len(p.model) == n}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--scales", default="100,300,1000,5000")
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--op-budget-s", type=float, default=40.0)
    ap.add_argument("--place", default="", help="also time one-command-at-a-time placement up to these counts")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    report = {"environment": {"python": platform.python_version(), "platform": platform.platform(), "cpu_count": os.cpu_count()}, "scales": [], "placing": []}

    def write() -> None:
        if a.json:
            with open(a.json, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=1)

    for n in (int(x) for x in a.place.split(",") if x):
        report["placing"].append(placing(n))
        print(json.dumps(report["placing"][-1]), flush=True)
        write()
    for n in (int(x) for x in a.scales.split(",") if x):
        report["scales"].append(measure(n, a.runs, a.op_budget_s))
        print(json.dumps(report["scales"][-1]), flush=True)
        write()
    return 1 if any(r["failures"] for r in report["scales"]) or not all(r["correct"] for r in report["placing"]) else 0


if __name__ == "__main__":
    sys.exit(main())
