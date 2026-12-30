"""What a model export says it does not carry. A reconstructed wall's confidence, evidence and observed/inferred state, a persistent geometry reference, the commit record and the
assistant's settings live in the SPADRA project or in element metadata; a surface format (GLB, STL, OBJ) carries none of it and the native file carries only part. Real project, real
exports: the report must name each, with counts, rather than leave a reader to assume a file is the whole truth."""
from __future__ import annotations

import math
import unittest

from applications.SPADRA import recon_topology as RT
from applications.SPADRA.project import Project
from applications.SPADRA import interop as IO


def wall(wid, a, b):
    return {"id": wid, "start": list(a), "end": list(b), "thickness_mm": 200.0, "length_mm": math.dist(a, b), "openings": [], "confidence": 0.9, "evidence": {}}


def plan(walls):
    return {"version": "spadra.reconstruction.v1", "walls": list(walls), "spaces": []}


def reconstructed_project():
    """A room of four walls with an 800 mm gap in the last, closed by an accepted (inferred) wall, plus a box with a persistent face reference."""
    ws = [wall("a", (0, 0), (4000, 0)), wall("b", (4000, 0), (4000, 3000)), wall("c", (4000, 3000), (0, 3000)), wall("d", (0, 3000), (0, 800))]
    first = RT.analyse(plan(ws))
    cid = first["topology"]["proposal"]["chosen"][0]
    p = Project.create("warn", unit="mm")
    p.execute("reconstruct.build", {"model": RT.analyse(plan(ws), accept=[cid])["model"], "min_confidence": 0.0})
    box = p.model.add_box(width=1, depth=1, height=1, center=(10, 10, 0), name="block")
    p.execute("ref.bind", {"id": box, "normal": [0, 0, 1]})
    return p


class Warnings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = reconstructed_project()

    def test_warnings(self):
        with self.subTest("a surface export names the reconstruction and reference data it cannot carry"):
            for fmt in ("glb", "stl", "obj"):
                _, report = IO.export_model(self.p, fmt)
                text = " | ".join(report["unsupported"])
                self.assertRegex(text, r"\d+ element\(s\) were reconstructed from a plan \(1 inferred, not in the source drawing", fmt)
                self.assertIn("confidence, evidence and observed/inferred state", text)
                self.assertRegex(text, r"1 persistent geometry reference\(s\) on 1 element\(s\)")
                self.assertEqual(report["status"], "partial")
        with self.subTest("a project without either says nothing about them"):
            q = Project.create("plain", unit="mm")
            q.model.add_box(width=1, depth=1, height=1, center=(0, 0, 0), name="b")
            _, report = IO.export_model(q, "glb")
            self.assertFalse([u for u in report["unsupported"] if "reconstructed" in u or "geometry reference" in u])
        with self.subTest("the native export lists the commit record the provenance and the assistants settings it leaves in the project"):
            q = Project.create("native", unit="mm")
            q.model.add_box(width=1, depth=1, height=1, center=(0, 0, 0), name="b")
            _, none = IO.export_model(q, "sgeo")
            self.assertEqual(none["lost"], [])                                                        # nothing to report: nothing is said
            q.manifest["commits"] = {"k1": {"decision": "approved"}, "k2": {"decision": "approved"}}
            q.manifest["assistance"] = {"format": 1, "mode": "proactive", "learning": {"enabled": True, "retention_days": 365, "since": None, "kinds": {}}, "dismissed": {}}
            _, report = IO.export_model(q, "sgeo")
            text = " | ".join(report["lost"])
            self.assertIn("2 commit decision(s)", text)
            self.assertIn("the assistant's mode and project learning counts", text)
            self.assertEqual(report["status"], "partial")
        with self.subTest("the default assistant settings are not reported as lost"):
            q = Project.create("quiet", unit="mm")
            q.model.add_box(width=1, depth=1, height=1, center=(0, 0, 0), name="b")
            q.manifest["assistance"] = {"format": 1, "mode": "manual", "learning": {"enabled": False, "retention_days": 365, "since": None, "kinds": {}}, "dismissed": {}}
            _, report = IO.export_model(q, "sgeo")
            self.assertFalse([x for x in report["lost"] if "assistant" in x])


if __name__ == "__main__":
    unittest.main()
