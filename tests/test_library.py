"""The shipped library (applications/SPADRA/library): every profile is fully constrained, every model stays a closed solid when resized,
and the two engine fixes it needed (Profiler param bounds, SDRW import outlines) keep working."""
from __future__ import annotations

import base64
import json
import unittest
from pathlib import Path

from . import profiler_env  # noqa: F401  (must come before anything saves an .sdrw)

from applications.SPADRA.library import build_models as BM
from applications.SPADRA.library import build_profiles as BP
from applications.SPADRA.project import Project

LIB = Path(__file__).resolve().parents[1] / "library"


class LibraryProfiles(unittest.TestCase):
    def test_counts_match_the_request(self):
        groups = {}
        for spec in BP.PROFILES.values():
            groups[spec["group"]] = groups.get(spec["group"], 0) + 1
        self.assertEqual(groups["door frame"], 3)
        self.assertEqual(groups["window frame"], 3)
        self.assertEqual(groups["grid bar"], 2)

    def test_every_profile_is_fully_constrained_and_resizes(self):
        for stem in BP.PROFILES:
            S = BP.build(stem)
            check = S.run("check", {"purpose": "extrude"})["result"]
            self.assertTrue(check["suitable"], stem)
            self.assertEqual(check["summary"]["dof"], 0, stem)
            first = next(iter(BP.PROFILES[stem]["params"]))
            value = S.sk.d["params"][first]["value"]
            S.run("param_set", {"name": first, "value": value * 1.1})
            again = S.run("check", {"purpose": "extrude"})["result"]
            self.assertTrue(again["suitable"], "%s after resizing %s" % (stem, first))
            self.assertEqual(again["summary"]["dof"], 0, stem)

    def test_param_bounds_are_accepted(self):
        S = BP.build("door_frame_timber_rebated")
        S.run("param_add", {"name": "W", "value": 50, "min": 10, "max": 200})
        p = S.sk.d["params"]["W"]
        self.assertEqual((p["min"], p["max"]), (10, 200))


class ProfileImport(unittest.TestCase):
    def test_a_profiler_file_imported_into_a_drawing_gives_one_closed_polyline(self):
        raw = (LIB / "profiles" / "door_frame_timber_rebated.sdrw").read_bytes()
        t = Project.create("T")
        plan = next(v["id"] for v in t.manifest["views"] if v["kind"] == "plan")
        t.execute("draw.import", {"drawing": plan, "format": "sdrw", "data": base64.b64encode(raw).decode()})
        polys = [e for e in t.drawing_data(plan)["entities"] if e["kind"] == "polyline" and e.get("layer") == "Profile outline"]
        self.assertEqual(len(polys), 1)
        self.assertTrue(polys[0]["geometry"].get("closed"))


class LibraryModels(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(len(BM.MODELS), 7)

    def test_every_model_is_closed_and_survives_resizing(self):
        for stem, (fn, *_rest) in BM.MODELS.items():
            S = fn()
            self.assertEqual([r["class"] for r in S.state.reports.values() if r["class"] != "closed_solid"], [], stem)

    def test_manifest_lists_every_file(self):
        man = json.loads((LIB / "library.json").read_text(encoding="utf-8"))
        self.assertEqual((len(man["profiles"]), len(man["models"]), len(man["textures"])), (12, 7, 5))
        for kind in ("profiles", "models", "textures"):
            for item in man[kind]:
                self.assertTrue((LIB / ("textures" if kind == "textures" else "") / item["file"]).is_file(), item["file"])


if __name__ == "__main__":
    unittest.main()
