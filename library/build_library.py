"""Builds the whole SPADRA library: profiles (Profiler), models (Modeller), textures. Run from the repository root:

    python -m applications.SPADRA.library.build_library          # (re)creates every file, replacing the ones that exist

The scene (``scene/``) is built by ``build_scene.py``. Every profile and model is made with the same operations a person has in Profiler and Modeller, so each file
opens in those apps with its parameters, dimensions and constraints intact.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from applications.SPADRA.modeller import library as ML
from applications.SPADRA.profiler import sdrw_io as PIO

from . import build_appliances as BA
from . import build_horrah as BH
from . import build_models as BM
from . import build_profiles as BP
from . import build_textures as BT
from . import build_vehicles as BV

ROOT = Path(__file__).resolve().parent


def build(root: Path = ROOT) -> dict:
    for sub in ("profiles", "profiles/handles", "models", "textures", "scene"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    manifest: dict = {"profiles": [], "models": [], "textures": []}
    for stem, spec in BP.PROFILES.items():
        S = BP.build(stem)
        check = S.run("check", {"purpose": "extrude"})["result"]
        if not check["suitable"] or check["summary"]["dof"] != 0:
            raise SystemExit("%s is not a fully constrained, valid profile: %s" % (stem, check))
        sub = "profiles/handles" if spec["group"] == "handle" else "profiles"
        res = PIO.save_copy(S, str(root / sub / (stem + ".sdrw")), overwrite=True)
        manifest["profiles"].append({"file": "%s/%s.sdrw" % (sub, stem), "name": spec["name"], "group": spec["group"], "description": spec["description"],
                                     "parameters": {k: S.sk.d["params"][k]["value"] for k in spec["params"]}, "area_mm2": check["summary"]["area"], "bytes": res["bytes"]})
    for stem, (fn, category, tags, description) in {**BM.MODELS, **BA.MODELS, **BV.MODELS, **BH.MODELS}.items():
        S = fn()
        bad = [S.model.d["bodies"][b]["name"] for b, r in S.state.reports.items() if r["class"] != "closed_solid"]
        if bad:
            raise SystemExit("%s has parts that are not closed solids: %s" % (stem, bad))
        info = ML.add(S, root / "models", S.model.d["name"], category=category, tags=tags, description=description, overwrite=True)
        manifest["models"].append({"file": "models/%s" % Path(info["path"]).name, "name": info["name"], "category": category, "tags": tags, "description": description,
                                   "size_mm": [round(x, 1) for x in info["size"]], "parameters": {p["name"] if isinstance(p, dict) and "name" in p else str(p): p.get("value") if isinstance(p, dict) else None for p in info["parameters"]} if isinstance(info["parameters"], list) else info["parameters"]})
    manifest["textures"] = BT.build(root / "textures")
    (root / "library.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    m = build()
    print("profiles %d, models %d, textures %d" % (len(m["profiles"]), len(m["models"]), len(m["textures"])))
    sys.exit(0)
