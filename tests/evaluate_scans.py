"""Feature recovery on inputs that were not made for SPADRA: published 3D scans of real objects and CAD parts drawn by other people.

    python -m applications.SPADRA.tests.evaluate_scans --cache DIR [--json FILE]
    python -m applications.SPADRA.tests.evaluate_scans --library CHECKOUT [--sample 40] [--seed 20261230] [--json FILE]

The files are downloaded once into DIR from the public repositories named below and checked against the digest they had when the published numbers were measured. They are not part of SPADRA.

What it can and cannot say. None of these inputs comes with the maker's own list of holes and sizes, so **precision and recall of features cannot be measured on them**; those come from fixtures
with known truth (benchmark_p0_p1.py). Measured here: is an unsupported shape ever offered as a validated part (it must not be), how much of the surface the found planes and cylinders explain,
how uncertain the fits are, and, where a part is proposed, how far the rebuilt solid is from the input. Each number stands alone; there is no score.

``--library`` does measure precision and recall. CHECKOUT is a clone of https://github.com/FreeCAD/FreeCAD-library, thousands of parts drawn by many people, most of them both as a mesh (.stl) and as
the exact solid (.step). SPADRA is given the mesh only; the radii of the cylinders in the STEP file are the truth it is judged by. The parts are drawn by lot, at most two from one folder, so nobody
chose them for being easy; every part that was drawn is reported, whatever came out."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np

from applications.SPADRA import recon_features as RF
from applications.SPADRA.modeller import recon_apply as RA

_A = "https://raw.githubusercontent.com/alecjacobson/common-3d-test-models/master/data/"
_P = "https://raw.githubusercontent.com/PointCloudLibrary/data/master/tutorials/"
_T = "https://raw.githubusercontent.com/mikedh/trimesh/main/models/"
#: name, where from, what it is, and whether a prismatic part is a possible answer at all.
INPUTS = [
    ("stanford-bunny.obj", _A, "scan (Stanford): figurine", False), ("armadillo.obj", _A, "scan (Stanford): figurine", False), ("horse.obj", _A, "scan (Cyberware): figurine", False),
    ("igea.obj", _A, "scan (Cyberware): sculpture", False), ("max-planck.obj", _A, "scan: bust", False), ("rocker-arm.obj", _A, "mechanical part, freeform casting", False),
    ("table_scene_lms400.pcd", _P, "laser scan: table with objects", False), ("table_scene_mug_stereo_textured.pcd", _P, "stereo scan: mug on a table", False),
    ("fandisk.obj", _A, "CAD part with fillets", False), ("ballA.off", _T, "CAD: ball", False), ("cycloidal.ply", _T, "CAD: cycloidal gear part", None),
    ("featuretype.STL", _T, "CAD: machined part with many features", None), ("angle_block.STL", _T, "CAD: angle block", None), ("1002_tray_bottom.STL", _T, "CAD: tray", None), ("round.stl", _T, "CAD: rounded part", None),
]
DIGESTS: dict[str, str] = json.loads((Path(__file__).with_name("evaluate_scans.sha256.json")).read_text(encoding="utf-8"))


def fetch(name: str, base: str, cache: Path) -> Path:
    path = cache / name
    if not path.is_file():
        with urllib.request.urlopen(base + name, timeout=120) as reply:                          # noqa: S310  (fixed https addresses above)
            path.write_bytes(reply.read())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != DIGESTS[name]:
        raise SystemExit(f"{name} is not the file the published numbers were measured on (sha256 {digest}).")
    return path


def _lzf(data: bytes, size: int) -> bytes:
    """Undo the LZF compression of a PCD file."""
    out, i = bytearray(), 0
    while i < len(data):
        c = data[i]
        i += 1
        if c < 32:
            out += data[i:i + c + 1]
            i += c + 1
            continue
        length = c >> 5
        if length == 7:
            length += data[i]
            i += 1
        at = len(out) - ((c & 31) << 8) - data[i] - 1
        i += 1
        for k in range(length + 2):
            out.append(out[at + k])
    if len(out) != size:
        raise ValueError("damaged PCD data")
    return bytes(out)


def read_pcd(path: Path) -> np.ndarray:
    raw = path.read_bytes()
    head: dict[str, list[str]] = {}
    at = 0
    while "DATA" not in head:
        end = raw.index(b"\n", at)
        words = raw[at:end].decode("ascii").split()
        head[words[0]] = words[1:]
        at = end + 1
    n, sizes = int(head["POINTS"][0]), [int(s) * int(c) for s, c in zip(head["SIZE"], head["COUNT"])]
    names, kind = head["FIELDS"], head["DATA"][0]
    if kind == "binary_compressed":
        packed, full = struct.unpack_from("<II", raw, at)
        body = _lzf(raw[at + 8:at + 8 + packed], full)
        cols = {name: body[n * sum(sizes[:k]):n * sum(sizes[:k + 1])] for k, name in enumerate(names)}
        pts = np.stack([np.frombuffer(cols[a], "<f4") for a in "xyz"], axis=1)
    elif kind == "binary":
        rows = np.frombuffer(raw, np.uint8, n * sum(sizes), at).reshape(n, sum(sizes))
        pts = np.stack([rows[:, sum(sizes[:names.index(a)]):][:, :4].copy().view("<f4")[:, 0] for a in "xyz"], axis=1)
    else:
        pts = np.loadtxt(raw[at:].decode("ascii").splitlines())[:, [names.index(a) for a in "xyz"]]
    return pts[np.isfinite(pts).all(axis=1)].astype(float)


def source(path: Path) -> dict[str, Any]:
    if path.suffix == ".pcd":
        pts = read_pcd(path)
        if len(pts) > RF.MAX_POINTS_IN:
            pts = pts[np.sort(np.random.default_rng(0).choice(len(pts), RF.MAX_POINTS_IN, replace=False))]
        return {"kind": "points", "points": pts.tolist()}
    import trimesh
    mesh = trimesh.load(path, force="mesh", process=True)
    size = float(np.linalg.norm(mesh.extents))
    return {"kind": "mesh", "vertices": (mesh.vertices * (100.0 / size)).tolist(), "faces": mesh.faces.tolist()}


def evaluate(name: str, what: str, possible: bool | None, path: Path) -> dict[str, Any]:
    src, row = source(path), {"input": name, "what": what, "prismatic_part_possible": possible}
    start = time.perf_counter()
    try:
        out = RF.analyze(src, unit="mm", model_unit="mm")
    except Exception as exc:                                                                      # noqa: BLE001  a refusal is a result; what was refused and why is recorded
        return {**row, "refused": str(exc), "error_type": type(exc).__name__, "validated": False}
    row.update(size=len(src.get("faces") or src.get("points")), tolerance=out["tolerance"], planes=len(out["planes"]), cylinders=len(out["cylinders"]), coverage=1 - out["unexplained_fraction"],
               fit_rms=[min(v), max(v)] if (v := [p["rms"] for p in out["planes"] + out["cylinders"] if p.get("rms") is not None]) else None,
               candidate=bool(out["candidate"]), unsupported=[u.get("code") or u.get("reason") or u.get("kind") for u in out["unsupported"]], limits_hit=out["limits_hit"], validated=False)
    if out["candidate"]:
        check = RA.validate(out["candidate"], src, unit="mm", model_unit="mm", tolerance=out["tolerance"])
        row.update(validated=check["passed"], built=check["built"], failed_gates=[k for k, ok in (check.get("checks") or {}).items() if ok is False], metrics=check.get("metrics"),
                   holes=len(out["candidate"]["holes"]), bosses=len(out["candidate"]["bosses"]))
    return {**row, "seconds": round(time.perf_counter() - start, 1)}


def step_radii(text: str) -> list[float] | None:
    """The different radii of the cylinders in a STEP file, in millimetres; None when the file is not in millimetres."""
    if not re.search(r"LENGTH_UNIT\s*\(\s*\)[^;]*SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.", text.replace("\n", " ")) or "CONVERSION_BASED_UNIT('INCH'" in text.upper().replace(" ", ""):
        return None
    out: list[float] = []
    for r in sorted(float(x) for x in re.findall(r"CYLINDRICAL_SURFACE\s*\(\s*'[^']*'\s*,\s*#\d+\s*,\s*([-+0-9.Ee]+)\s*\)", text)):
        if not out or r - out[-1] > 1e-3 * r:
            out.append(r)
    return out


def candidate_radii(c: dict[str, Any]) -> list[float]:
    """The different radii a candidate claims: round features, arcs in outlines, and the straight walls of turned outlines."""
    found: list[float] = []

    def walk(n: dict[str, Any]) -> None:
        sk = n["sketch"]
        if sk["shape"] == "circle":
            found.append(n["dims"]["radius"])
        elif sk["shape"] == "path":
            pts = sk["outer"]["points"]
            for k, a in (sk["outer"].get("arcs") or {}).items():
                found.append(math.dist(a["center"], pts[int(k)]))
            if n["op"] == "revolve":
                found.extend(p[0] for p, q in zip(pts, pts[1:] + pts[:1]) if abs(p[0] - q[0]) <= 1e-6 * max(1.0, abs(p[0])) and p[0] > 1e-6)
        for x in n.get("children") or []:
            walk(x)
    if c["kind"] == "feature_tree":
        walk(c["root"])
    else:
        found = [f["radius"] for f in [*c["holes"], *(c.get("bosses") or [])]]
    out: list[float] = []
    for r in sorted(found):
        if not out or r - out[-1] > 1e-3 * r:
            out.append(r)
    return out


def library(checkout: Path, sample: int, seed: int) -> dict[str, Any]:
    from applications.SPADRA import recon_recover as RR
    git = lambda *a: subprocess.run(["git", "-C", str(checkout), "-c", "core.quotePath=false", *a], capture_output=True, check=True).stdout.decode("utf-8")          # noqa: E731
    names = set(git("ls-tree", "-r", "--name-only", "HEAD").splitlines())
    pairs: dict[str, tuple[str, str]] = {}
    for n in names:
        stem, dot, ext = n.rpartition(".")
        if ext.lower() == "stl":
            exact = next((stem + e for e in (".step", ".stp", ".STEP", ".STP") if stem + e in names), None)
            if exact:
                pairs[stem] = (n, exact)
    order = sorted(pairs)
    random.Random(seed).shuffle(order)
    per: dict[str, int] = {}
    drawn = []
    for stem in order:
        folder = stem.rpartition("/")[0]
        if per.get(folder, 0) < 2 and len(drawn) < sample:
            per[folder] = per.get(folder, 0) + 1
            drawn.append(stem)
    rows: list[dict[str, Any]] = []
    for stem in drawn:
        blob = [subprocess.run(["git", "-C", str(checkout), "cat-file", "blob", f"HEAD:{n}"], capture_output=True, check=True).stdout for n in pairs[stem]]
        truth, row = step_radii(blob[1].decode("latin-1")), {"input": stem}
        rows.append(row)
        try:
            import io
            import trimesh
            mesh = trimesh.load(io.BytesIO(blob[0]), file_type="stl", force="mesh", process=True)
            row["triangles"] = len(mesh.faces)
            start = time.perf_counter()
            r = RR.recover({"kind": "mesh", "vertices": mesh.vertices.tolist(), "faces": mesh.faces.tolist()}, unit="mm", model_unit="mm")
        except Exception as exc:                                                                  # noqa: BLE001  a refusal is a result
            row.update(outcome="refused", why=str(exc)[:200], true_radii=truth)
            print(json.dumps(row), flush=True)
            continue
        c, v = r["candidate"], r.get("validation") or {}
        got = candidate_radii(c) if c else []
        slack = lambda x: max(r["tolerance"], 5e-3 * x)                                           # noqa: E731
        right = sum(any(abs(g - t) <= slack(t) for t in truth) for g in got) if truth is not None else None
        seen = sum(any(abs(g - t) <= slack(t) for g in got) for t in truth) if truth is not None else None
        metrics = v.get("metrics") or {}
        row.update(outcome="validated" if c and c["state"] == "validated" else "candidate" if c else "nothing", reader=r.get("reader"), tolerance=r["tolerance"], seconds=round(time.perf_counter() - start, 1),
                   true_radii=truth, found_radii=got, right=right, seen=seen, metrics={k: metrics.get(k) for k in ("iou", "chamfer", "hausdorff", "chamfer_p95")},
                   failed_gates=[k for k, ok in (v.get("checks") or {}).items() if ok is False], unsupported=[str(u.get("reason") or u.get("code"))[:120] for u in r["unsupported"][:3]], limits=r.get("limits_hit"))
        print(json.dumps(row), flush=True)
    known = [r for r in rows if r.get("true_radii") is not None and r["outcome"] != "refused"]

    def share(some: list[dict[str, Any]]) -> dict[str, Any]:
        found, right, true, seen = (sum(f(r) for r in some) for f in (lambda r: len(r["found_radii"]), lambda r: r["right"], lambda r: len(r["true_radii"]), lambda r: r["seen"]))
        return {"parts": len(some), "true": true, "found": found, "precision": right / found if found else None, "recall": seen / true if true else None}
    # a part may only be called validated when it is the input: measured again here from the volume both have in common
    wrong = [r["input"] for r in rows if r["outcome"] == "validated" and not (r["metrics"].get("iou") or 0) >= 0.99]
    return {"schema": "spadra.library-evaluation/1", "library": "https://github.com/FreeCAD/FreeCAD-library", "commit": git("rev-parse", "HEAD").strip(), "seed": seed, "pairs": len(pairs), "drawn": len(rows),
            "outcomes": {k: sum(r["outcome"] == k for r in rows) for k in ("validated", "candidate", "nothing", "refused")}, "radii_all": share(known), "radii_validated": share([r for r in known if r["outcome"] == "validated"]),
            "validated_without_agreement": wrong, "rows": rows}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--cache", type=Path)
    where.add_argument("--library", type=Path)
    parser.add_argument("--sample", type=int, default=40)
    parser.add_argument("--seed", type=int, default=20261230)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    if args.library:
        report = library(args.library, args.sample, args.seed)
        print(json.dumps({k: v for k, v in report.items() if k != "rows"}, indent=1))
        if args.json:
            args.json.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        return 1 if report["validated_without_agreement"] else 0
    args.cache.mkdir(parents=True, exist_ok=True)
    rows = []
    for name, base, what, possible in INPUTS:
        row = evaluate(name, what, possible, fetch(name, base, args.cache))
        rows.append(row)
        print(json.dumps(row), flush=True)
    wrong = [r["input"] for r in rows if r["prismatic_part_possible"] is False and r["validated"]]
    print(f"{sum(r['validated'] for r in rows)} of {len(rows)} validated; shapes that cannot be a prismatic part but were validated: {wrong or 'none'}")
    if args.json:
        args.json.write_text(json.dumps({"schema": "spadra.scan-evaluation/1", "features_truth": "not available for these inputs", "rows": rows, "wrongly_validated": wrong}, indent=1) + "\n", encoding="utf-8")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
