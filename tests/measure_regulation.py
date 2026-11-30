"""Measure (not claim) what the regulation check and the history cost on projects of 100, 1000 and 3000 doors.

    python -m applications.SPADRA.tests.measure_regulation [--sizes 100 1000 3000] [--runs 5] [--json out.json]

Doors are added with the normal ``model.add_door`` command in walls 30 m long, a third of them too narrow. Reported, in milliseconds (min / median / max over ``runs``):
  * evaluate, cold   the first full check of a revision (every door, every rule)
  * evaluate, cached the same revision asked again
  * edit, re-check   one door is widened (the command, which regenerates its wall), then the whole project is checked again in full (there is no partial update to be wrong)
  * add_door         the same door sequence in a fresh project without and with the history observer (the cost of provenance per command)
Nothing here is a pass/fail threshold; the numbers describe the machine they were taken on. Sizes are doors, so the element count is larger (walls and openings too).
"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

from ..project import Project
from ..provenance_bridge import SpadraProvenance
from ..regulations import engine as EN


def timed(runs: int, fn) -> dict[str, float]:
    samples = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return {"min": round(min(samples), 2), "median": round(statistics.median(samples), 2), "max": round(max(samples), 2)}


def build(doors: int, history: SpadraProvenance | None) -> tuple[Project, list[str], str]:
    p = Project.create("Measure")
    if history is not None:
        history.on_new(p)
    level = p.manifest["levels"][0]["id"]
    ids, wall, used = [], "", 0
    for i in range(doors):
        if i % 20 == 0:
            wall = p.execute("model.add_wall", {"start": [0, i * 4], "end": [30000, i * 4], "level": level, "thickness": 250, "height": 3.2})["result"]["id"]
            used = 0
        ids.append(p.execute("model.add_door", {"wall": wall, "offset": 1.0 + used * 1.4, "width": 800 if i % 3 == 0 else 950, "height": 2300})["result"]["id"])
        used += 1
    p.execute("regulation.configure", {"enabled": True, "jurisdiction": "NL", "project_status": "new_build", "reference_date": "2026-11-26", "building_function": "kantoorfunctie"})
    return p, ids, level


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sizes", type=int, nargs="+", default=[100, 1000, 3000])
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--json")
    args = ap.parse_args(argv)
    out: dict = {"machine": {"python": sys.version.split()[0], "platform": platform.platform(), "processor": platform.processor()}, "runs": args.runs, "sizes": {}}
    for n in args.sizes:
        with tempfile.TemporaryDirectory() as tmp:
            history = SpadraProvenance(Path(tmp))
            t0 = time.perf_counter()
            p, doors, level = build(n, history)
            built = round(time.perf_counter() - t0, 2)
            cold = timed(args.runs, lambda: EN.evaluate(p, use_cache=False))
            report = EN.evaluate(p, use_cache=False)
            cached = timed(args.runs, lambda: EN.evaluate(p))
            target = [d for d in doors if next(f for f in report["findings"] if f["element"] == d and f["rule"].endswith("clear_width"))["status"] == "non_compliant"]

            edit_ms, recheck_ms = [], []

            def edit_then_recheck() -> None:
                t0 = time.perf_counter()
                p.execute("model.set_property", {"id": target.pop(), "key": "width", "value": 960})
                t1 = time.perf_counter()
                EN.evaluate(p)
                edit_ms.append((t1 - t0) * 1000.0); recheck_ms.append((time.perf_counter() - t1) * 1000.0)
            for _ in range(min(args.runs, max(1, len(target)))):
                edit_then_recheck()
            spread = lambda xs: {"min": round(min(xs), 2), "median": round(statistics.median(xs), 2), "max": round(max(xs), 2)}
            edit, recheck = spread(edit_ms), spread(recheck_ms)

            def one_door(history_on: bool) -> dict[str, float]:
                """The same fresh project and the same sequence of doors with and without the history observer, so only the history differs."""
                with tempfile.TemporaryDirectory() as t2:
                    q = Project.create("Twin")
                    if history_on:
                        SpadraProvenance(Path(t2)).on_new(q)
                    w = q.execute("model.add_wall", {"start": [0, 0], "end": [30000, 0], "level": q.manifest["levels"][0]["id"], "thickness": 250, "height": 3.2})["result"]["id"]
                    nxt = iter(range(1000))
                    return timed(min(args.runs, 15), lambda: q.execute("model.add_door", {"wall": w, "offset": 1.0 + next(nxt) * 1.4, "width": 900, "height": 2300}))
            without, with_history = one_door(False), one_door(True)
            out["sizes"][str(n)] = {"doors": n, "findings": len(report["findings"]), "non_compliant": report["summary"]["non_compliant"], "build_seconds": built,
                                    "evaluate_cold_ms": cold, "evaluate_cached_ms": cached, "edit_command_ms": edit, "recheck_after_edit_ms": recheck,
                                    "add_door_with_history_ms": with_history, "add_door_without_history_ms": without, "history_records": history.status(p).get("records")}
            print(f"{n:>5} doors: {len(report['findings'])} findings, cold {cold['median']} ms, cached {cached['median']} ms, edit {edit['median']} ms then re-check {recheck['median']} ms, "
                  f"add_door {without['median']} ms bare / {with_history['median']} ms with history", flush=True)
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
