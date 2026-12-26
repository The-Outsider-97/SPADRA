"""Feature recovery on inputs that were not made for SPADRA: published 3D scans of real objects and CAD parts drawn by other people.

    python -m applications.SPADRA.tests.evaluate_scans --cache DIR [--json FILE]

The files are downloaded once into DIR from the public repositories named below and checked against the digest they had when the published numbers were measured. They are not part of SPADRA.

What it can and cannot say. None of these inputs comes with the maker's own list of holes and sizes, so **precision and recall of features cannot be measured on them**; those come from fixtures
with known truth (benchmark_p0_p1.py). Measured here: is an unsupported shape ever offered as a validated part (it must not be), how much of the surface the found planes and cylinders explain,
how uncertain the fits are, and, where a part is proposed, how far the rebuilt solid is from the input. Each number stands alone; there is no score."""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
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
