"""Native benchmark of the geometry-reference, supervised-execution and topology code (real projects, real kernel, wall-clock). Run: python -m applications.SPADRA.tests.bench_geometry

Prints one JSON document. It measures; it does not assert: a slow machine is not a failing test. The numbers are only comparable on the same machine, which is why the
"baseline" rows are measured here too (the same command with the reference hook switched off)."""
from __future__ import annotations

import json
import math
import statistics
import sys
import time

from applications.SPADRA import georef as GR
from applications.SPADRA import recon_topology as RT
from applications.SPADRA import supervised as SV
from applications.SPADRA.project import Project


def timed(fn, repeat=5):
    xs = []
    for _ in range(repeat):
        t = time.perf_counter()
        fn()
        xs.append((time.perf_counter() - t) * 1000)
    return {"median_ms": round(statistics.median(xs), 3), "min_ms": round(min(xs), 3), "max_ms": round(max(xs), 3), "runs": repeat}


def scene(n, tracked):
    p = Project.create("bench", unit="mm")
    ids = []
    for i in range(n):
        ids.append(p.model.add_box(width=1, depth=1, height=1, center=(i % 40 * 2.0, i // 40 * 2.0, 0), name=f"b{i}"))
    for oid in ids[:tracked]:
        p.execute("ref.bind", {"id": oid, "normal": [0, 0, 1]})
    return p, ids


def hook_overhead():
    rows = []
    for n in (100, 300, 1000):
        p, ids = scene(n, 0)
        real = GR.reconcile
        step = [0]

        def move():
            step[0] += 1
            p.execute("model.move", {"id": ids[0], "dx": 0.001 * (step[0] % 2 * 2 - 1), "dy": 0, "dz": 0})
        with_hook = timed(move, 7)
        GR.reconcile = lambda project: None
        try:
            without = timed(move, 7)
        finally:
            GR.reconcile = real
        rows.append({"instances": n, "tracked": 0, "with_reference_hook": with_hook, "baseline_without_hook": without})
    return rows


def reconcile_cost():
    rows = []
    for n, tracked in ((100, 10), (300, 30), (1000, 100)):
        p, ids = scene(n, tracked)
        step = [0]

        def move():
            step[0] += 1
            p.execute("model.move", {"id": ids[0], "dx": 0.001 * (step[0] % 2 * 2 - 1), "dy": 0, "dz": 0})
        rows.append({"instances": n, "tracked_elements": tracked, "edit_one_tracked_element": timed(move, 7)})
    return rows


def topology_scaling():
    rows = []
    for k in (1, 8, 24):
        p = Project.create("t", unit="mm")
        oid = p.model.add_box(width=2, depth=2, height=2, center=(0, 0, 0), name="b")
        rid = p.execute("ref.bind", {"id": oid, "normal": [0, 0, 1]})["result"]["ref"]
        if k > 1:                                                             # a k x k subdivided top face: 2k^2 triangles that must merge back into one planar face
            p.execute("model.modifier", {"id": oid, "operation": "face_subdivide", "face_id": GR.info(p, rid)["sgeo"], "policy": "exact", "parameters": {"rows": k, "columns": k}})
        v, f = GR.local_mesh(p, oid)
        top = GR.GT.build_topology(v, f, GR.TOL)
        rows.append({"triangles": len(f), "faces": len(top.faces), "build_topology": timed(lambda: GR.GT.build_topology(v, f, GR.TOL), 5),
                     "reconcile_after_edit": timed(lambda: GR.reconcile_element(p, oid), 5)})
    return rows


def supervised_overhead():
    p = Project.create("s", unit="mm")
    oid = p.model.add_box(width=2, depth=2, height=2, center=(0, 0, 0), name="b")
    params = {"id": oid, "operation": "split", "policy": "exact", "parameters": {"origin": [0.5, 0, 0], "normal": [1, 0, 0], "side": "negative"}}
    def raw():
        q = p.scratch()
        q.execute("model.modifier", params)
    return {"raw_command_on_copy": timed(raw, 7), "supervised_dry_run": timed(lambda: SV.run(p, "model.modifier", params, dry_run=True), 7)}


def reconstruction_scaling():
    rows = []
    for n in (4, 40, 200):
        side = max(1, int(math.sqrt(n / 2)))
        walls = []
        k = 0
        for i in range(side + 1):
            for j in range(side):
                for a, b in (((j * 4000, i * 3000), ((j + 1) * 4000 - 20, i * 3000)), ((i * 4000, j * 3000), (i * 4000 + 15, (j + 1) * 3000))):
                    walls.append({"id": f"w{k}", "start": list(a), "end": list(b), "thickness_mm": 200, "length_mm": math.dist(a, b), "openings": [], "confidence": 0.9, "evidence": {}})
                    k += 1
        plan = {"version": "spadra.reconstruction.v1", "walls": walls[:600], "spaces": []}
        out = RT.analyse(plan)
        rows.append({"walls": len(plan["walls"]), "rooms_found": len(out["topology"]["rooms"]), "closures": len(out["topology"]["closures"]), "analyse": timed(lambda: RT.analyse(plan), 3)})
    return rows


if __name__ == "__main__":
    which = sys.argv[1:] or ["hook", "reconcile", "topology", "supervised", "reconstruction"]
    table = {"hook": hook_overhead, "reconcile": reconcile_cost, "topology": topology_scaling, "supervised": supervised_overhead, "reconstruction": reconstruction_scaling}
    print(json.dumps({k: table[k]() for k in which}, indent=1))
