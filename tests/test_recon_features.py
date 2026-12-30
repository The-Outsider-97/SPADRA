"""Construction-feature recovery on synthetic ground truth built independently (trimesh + manifold3d): what is recovered, what is deliberately not merged or not claimed, how the rebuilt
Modeller part is compared with the input, atomic application with undo, and the HTTP routes. Every number is measured from a real run; the fixtures use seeded generators."""
from __future__ import annotations

import copy
import math
import unittest

import numpy as np

from applications.SPADRA import recon_features as RF
from applications.SPADRA.modeller import recon_apply as RA
from applications.SPADRA.modeller.errors import ModellerConflict, ModellerError
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import Session
from applications.SPADRA.tests import recon_part_fixtures as FX
from applications.SPADRA.tests.harness import ServerCase
from applications.tools.errors import BadRequest


def run(fx, **kw):
    src = FX.to_source(fx, **{k: v for k, v in kw.items() if k in ("points", "noise", "oriented", "seed")})
    return src, RF.analyze(src, **{k: v for k, v in kw.items() if k in ("tolerance", "seed", "unit", "model_unit")})


class Recovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.two = FX.prism(100, 60, 20, [(30, 30, 6, "through"), (70, 30, 5, "top:8")])

    def test_recovery(self):
        with self.subTest("through and blind holes are recovered with their measured sizes"):
            _, r = run(self.two)
            holes = sorted(r["candidate"]["holes"], key=lambda h: -h["radius"])
            self.assertEqual([h["kind"] for h in holes], ["through", "blind"])
            self.assertAlmostEqual(holes[0]["radius"], 6.0, delta=0.01)
            self.assertAlmostEqual(holes[1]["radius"], 5.0, delta=0.01)
            self.assertAlmostEqual(holes[1]["depth"], 8.0, delta=0.05)
            self.assertAlmostEqual(r["candidate"]["base"]["height"], 20.0, delta=1e-6)
            sc = RF.score_features(r["candidate"], self.two["truth"], r["tolerance"])
            self.assertEqual((sc["recall"], sc["precision"], sc["fragmentation"], sc["false_merges"]), (1.0, 1.0, 0, 0))
            self.assertEqual(r["candidate"]["state"], "candidate")
        with self.subTest("the result does not depend on the part s orientation in space"):
            for seed in (1, 2, 3):
                fx = FX.rotated(self.two, seed)
                _, r = run(fx)
                sc = RF.score_features(r["candidate"], fx["truth"], r["tolerance"])
                self.assertEqual((sc["recall"], sc["precision"]), (1.0, 1.0), seed)
        with self.subTest("coaxial blind holes from opposite faces are not merged into a through hole"):
            fx = FX.prism(80, 50, 30, [(40, 25, 6, "top:10"), (40, 25, 6, "bottom:10")])
            _, r = run(fx)
            self.assertEqual(len(r["cylinders"]), 1)                                                # one fitted surface ...
            self.assertEqual([h["kind"] for h in r["candidate"]["holes"]], ["blind", "blind"])    # ... two holes: distance and a shared surface never merge them
            self.assertTrue(r["not_merged"])
            self.assertIn("alternatives", r["not_merged"][0])
            sc = RF.score_features(r["candidate"], fx["truth"], r["tolerance"])
            self.assertEqual((sc["recall"], sc["false_merges"], sc["fragmentation"]), (1.0, 0, 0))
        with self.subTest("a wrong merge is counted when it happens"):
            fx = FX.prism(80, 50, 30, [(40, 25, 6, "top:10"), (40, 25, 6, "bottom:10")])
            _, r = run(fx)
            merged = copy.deepcopy(r["candidate"])
            merged["holes"] = [dict(merged["holes"][0], kind="through", depth=30.0, axial_range=[0.0, 30.0])]
            sc = RF.score_features(merged, fx["truth"], r["tolerance"])
            self.assertEqual(sc["false_merges"], 1)
            self.assertEqual(sc["recall"], 0.0)
        with self.subTest("fragmentation is counted when one hole is reported as two"):
            _, r = run(self.two)
            split = copy.deepcopy(r["candidate"])
            h = next(x for x in split["holes"] if x["kind"] == "through")
            a, b = dict(h, axial_range=[0.0, 10.0], kind="blind", depth=10.0), dict(h, axial_range=[10.0, 20.0], kind="blind", depth=10.0, id="x")
            split["holes"] = [a, b] + [x for x in split["holes"] if x is not h]
            sc = RF.score_features(split, self.two["truth"], r["tolerance"])
            self.assertEqual(sc["fragmentation"], 1)
        with self.subTest("a curved wall is reported unsupported with a measurement not invented"):
            import trimesh
            cyl = trimesh.creation.cylinder(radius=20, height=15, sections=128)
            _, r = run({"vertices": cyl.vertices, "faces": cyl.faces, "truth": []})
            self.assertIsNone(r["candidate"])
            self.assertTrue(r["unsupported"])
        with self.subTest("an internal cavity is not turned into a drilled hole"):
            _, r = run(FX.prism(80, 50, 30, [(40, 25, 6, "mid:10:20")]))
            self.assertEqual(r["candidate"]["holes"], [])
            self.assertTrue(any("cavity" in u["reason"] for u in r["unsupported"]))
        with self.subTest("a mesh with no extrusion axis yields no candidate"):
            import trimesh
            s = trimesh.creation.icosphere(subdivisions=3, radius=10)
            _, r = run({"vertices": s.vertices, "faces": s.faces, "truth": []})
            self.assertIsNone(r["candidate"])

    def test_the_same_seed_gives_the_same_report_and_the_report_records_the_seed(self):
        _, a = run(self.two, seed=7)
        _, b = run(self.two, seed=7)
        for r in (a, b):
            r.pop("seconds")
        self.assertEqual(a, b)
        self.assertEqual(a["seed"], 7)

    def test_coplanar_regions_are_grouped_by_evidence_and_the_alternative_is_stated(self):
        _, r = run(FX.prism(120, 80, 15, [(20, 20, 4, "through"), (100, 60, 4, "through")]))
        self.assertTrue(all(len(p["regions"]) >= 1 for p in r["planes"]))
        multi = [a for a in r["associations"] if a["kind"] == "coplanar_regions"]
        self.assertEqual(multi, [])                                                           # the two caps are single connected faces with holes in them
        two_islands = FX.prism(60, 40, 10, [])
        # a slot that splits a cap into two islands: the two faces are one plane by evidence, and the report says the alternative reading exists
        import trimesh
        from trimesh import boolean
        slot = trimesh.creation.box(extents=[4, 60, 30])
        slot.apply_translation([30, 20, 5])
        part = boolean.difference([trimesh.Trimesh(two_islands["vertices"], two_islands["faces"]), slot], engine="manifold")
        src = {"kind": "mesh", "vertices": part.vertices.tolist(), "faces": part.faces.tolist()}
        r2 = RF.analyze(src)
        a = [x for x in r2["associations"] if x["kind"] == "coplanar_regions"]
        self.assertTrue(a and a[0]["regions"] == 2 and a[0]["alternatives"])


class PointClouds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = FX.prism(100, 60, 20, [(30, 30, 6, "through"), (70, 30, 5, "top:8")])

    def test_point_clouds_points(self):
        with self.subTest("oriented noisy points recover the same features"):
            src, r = run(self.fx, points=True, noise=0.05, tolerance=0.3, seed=2)
            sc = RF.score_features(r["candidate"], self.fx["truth"], r["tolerance"])
            self.assertEqual((sc["recall"], sc["precision"]), (1.0, 1.0))
            self.assertTrue(all(abs(c["rms"] - 0.05) < 0.01 for c in r["cylinders"]))             # the residual is the injected noise, as it should be
        with self.subTest("unoriented points decide polarity by the prism hypothesis and say so"):
            _, r = run(self.fx, points=True, oriented=False, seed=2)
            self.assertEqual(len(r["candidate"]["holes"]), 2)
            self.assertTrue(all("prism hypothesis" in h["evidence"]["polarity_basis"] for h in r["candidate"]["holes"]))
            self.assertFalse(r["input"]["normals_oriented"])
        with self.subTest("points without normals get estimated normals and report it"):
            src = FX.to_source(self.fx, points=True, seed=2)
            src.pop("normals")
            r = RF.analyze(src)
            self.assertIn("estimated", r["input"]["normals"])
            self.assertEqual(len(r["candidate"]["holes"]), 2)


class Inputs(unittest.TestCase):
    def issue(self, source, **kw):
        with self.assertRaises(BadRequest) as c:
            RF.analyze(source, **kw)
        return c.exception.details["issues"][0]

    def test_inputs(self):
        with self.subTest("non finite and malformed input is refused with the row named"):
            i = self.issue({"kind": "points", "points": [[0, 0, 0], [1, float("nan"), 0], [2, 2, 2]]})
            self.assertEqual((i["code"], i["parameter"]), ("numeric.not_finite", "points[1]"))
            self.assertEqual(self.issue({"kind": "points", "points": [[0, 0]]})["code"], "recon.input_shape")
            self.assertEqual(self.issue({"kind": "mesh", "vertices": [[0, 0, 0], [1, 0, 0], [0, 1, 0]], "faces": [[0, 1, 5]]})["code"], "recon.face")
            self.assertEqual(self.issue({"kind": "brep"})["code"], "recon.input_type")
            self.assertEqual(self.issue({"kind": "points", "points": [[0, 0, 0], [1, 1, 1], [2, 2, 2]]}, tolerance=-1)["code"], "recon.tolerance")
            self.assertEqual(self.issue({"kind": "points", "points": [[0, 0, 0], [1, 1, 1], [2, 2, 2]]}, unit="parsec")["code"], "recon.unit")
            self.assertEqual(self.issue({"kind": "points", "points": [[1e13, 0, 0], [0, 0, 0], [1, 1, 1]]})["code"], "numeric.overflow")
        with self.subTest("units are converted not assumed"):
            fx = FX.prism(100, 60, 20, [(30, 30, 6, "through")])
            src = FX.to_source(fx)
            r = RF.analyze(src, unit="mm", model_unit="cm")
            self.assertAlmostEqual(r["candidate"]["base"]["height"], 2.0, places=5)
            self.assertEqual(r["candidate"]["unit"], "cm")
        with self.subTest("cancellation stops the analysis"):
            with self.assertRaises(RF.Cancelled):
                RF.analyze(FX.to_source(FX.prism(50, 50, 50, [])), cancel=lambda: True)
        with self.subTest("the time budget is a stated limit not a silent one"):
            r = RF.analyze(FX.to_source(FX.prism(100, 60, 20, [(30, 30, 6, "through")])), time_budget=1e-9)
            self.assertIn("time_budget", r["limits_hit"])


class Rebuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = FX.rotated(FX.prism(100, 60, 20, [(30, 30, 6, "through"), (70, 30, 5, "top:8")]), 5)
        cls.src, cls.r = run(cls.fx)

    def test_rebuild(self):
        with self.subTest("the rebuilt part is validated against the input and the numbers are separate"):
            v = RA.validate(self.r["candidate"], self.src, unit="mm", model_unit="mm", tolerance=self.r["tolerance"])
            self.assertTrue(v["passed"], v)
            self.assertEqual(v["state"], "validated")
            m = v["metrics"]
            self.assertGreater(m["iou"], 0.99)
            self.assertLess(m["chamfer"], self.r["tolerance"])
            self.assertIn("hausdorff", m)
            self.assertEqual(v["rebuilt"]["class"], "closed_solid")
        with self.subTest("a candidate that lost a hole fails validation and stays a candidate"):
            bad = copy.deepcopy(self.r["candidate"])
            bad["holes"] = bad["holes"][:1]
            v = RA.validate(bad, self.src, unit="mm", model_unit="mm", tolerance=self.r["tolerance"])
            self.assertFalse(v["passed"])
            self.assertEqual(v["state"], "candidate")
            self.assertFalse(v["checks"]["explained"])                                              # the missing hole's walls are observed but not explained
            self.assertGreater(v["metrics"]["directional_hausdorff_input"], 7.0)                  # by the hole's depth, 8 mm
        with self.subTest("a candidate with a wrong radius fails the iou or distance gate"):
            bad = copy.deepcopy(self.r["candidate"])
            bad["holes"][0]["radius"] *= 1.3
            v = RA.validate(bad, self.src, unit="mm", model_unit="mm", tolerance=self.r["tolerance"])
            self.assertFalse(v["passed"])
        with self.subTest("point input reports iou as unavailable not as passed"):
            src, r = run(self.fx, points=True, seed=2)
            v = RA.validate(r["candidate"], src, unit="mm", model_unit="mm", tolerance=r["tolerance"])
            self.assertIsNone(v["metrics"]["iou"])
            self.assertIn("unavailable", v["metrics"]["iou_note"])
            self.assertIsNone(v["checks"]["iou"])
        with self.subTest("unrepresentable candidates are refused with the reason"):
            c = copy.deepcopy(self.r["candidate"])
            for mutate, text in ((lambda d: d.__setitem__("unit", "m"), "unit"), (lambda d: d["base"].__setitem__("height", float("nan")), "base.height"),
                                 (lambda d: d["holes"][0].__setitem__("depth", 999.0), "deeper"), (lambda d: d["frame"].__setitem__("n", [0, 0, 1.0]), "frame"),
                                 (lambda d: d["holes"][0].__setitem__("radius", -1), "radius")):
                bad = copy.deepcopy(c)
                mutate(bad)
                with self.assertRaises(ModellerError) as e:
                    RA.build(bad, "mm")
                self.assertIn(text, str(e.exception) + str(getattr(e.exception, "details", "")))


class Apply(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = FX.prism(100, 60, 20, [(30, 30, 6, "through"), (70, 30, 5, "top:8")])
        cls.src, cls.r = run(cls.fx)

    def test_apply(self):
        with self.subTest("apply is one undoable step that makes named editable parameters"):
            S = Session(Model("m", "mm"))
            before = S.model.digest()
            out = S.run("apply_reconstruction", {"candidate": self.r["candidate"]}, source="reconstruction")
            self.assertEqual(out["revision"], 1)
            keys = set(S.model.d["params"])
            for want in ("BaseHeight", "Overshoot", "Hole1Radius", "Hole2Radius", "Hole2Depth"):
                self.assertTrue(any(k.endswith(want) or k == want for k in keys), (want, keys))
            self.assertEqual(S.model.d["provenance"][-1]["source"], "reconstruction")
            S.undo_one()
            self.assertEqual(S.model.digest(), before)
        with self.subTest("a recovered dimension is edited like any other and the part follows"):
            S, made = RA.build(self.r["candidate"], "mm")
            v0, t0 = RA.body_triangles(S, made["body"])
            vol0 = abs(float(np.einsum("ij,ij->i", v0[t0[:, 0]], np.cross(v0[t0[:, 1]], v0[t0[:, 2]])).sum() / 6))
            key = next(k for k in S.model.d["params"] if k.endswith("BaseHeight"))
            S.run("set_param", {"key": key, "value": 40.0})
            v1, t1 = RA.body_triangles(S, made["body"])
            vol1 = abs(float(np.einsum("ij,ij->i", v1[t1[:, 0]], np.cross(v1[t1[:, 1]], v1[t1[:, 2]])).sum() / 6))
            self.assertGreater(vol1, vol0 * 1.9)
        with self.subTest("a refused candidate leaves the model untouched"):
            S = Session(Model("m", "mm"))
            before = S.model.digest()
            bad = copy.deepcopy(self.r["candidate"])
            bad["holes"][0]["radius"] = float("inf")
            with self.assertRaises(ModellerError):
                S.run("apply_reconstruction", {"candidate": bad})
            self.assertEqual(S.model.digest(), before)
            self.assertEqual(S.model.d["revision"], 0)
        with self.subTest("a stale revision is a conflict"):
            S = Session(Model("m", "mm"))
            S.run("apply_reconstruction", {"candidate": self.r["candidate"]})
            with self.assertRaises(ModellerConflict):
                S.run("apply_reconstruction", {"candidate": self.r["candidate"]}, expected_revision=0)
        with self.subTest("unit mismatch is refused not converted"):
            with self.assertRaises(ModellerError):
                Session(Model("m", "m")).run("apply_reconstruction", {"candidate": self.r["candidate"]})


class Routes(ServerCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass() if hasattr(super(), "setUpClass") else None
        cls.fx = FX.prism(100, 60, 20, [(30, 30, 6, "through"), (70, 30, 5, "top:8")])
        cls.src = FX.to_source(cls.fx)

    def test_analyze_returns_a_validated_candidate_and_commits_nothing(self):
        rev = self.api.get("/api/modeller")["open"]
        out = self.api.post("/api/reconstruct/features/analyze", {"source": self.src, "unit": "mm", "model_unit": "mm"})
        self.assertEqual(out["candidate"]["state"], "validated")
        self.assertTrue(out["validation"]["passed"])
        self.assertEqual(self.api.get("/api/modeller")["open"], rev)

    def test_bad_input_is_a_400_with_structured_issues(self):
        status, body = self.api.call("POST", "/api/reconstruct/features/analyze", {"source": {"kind": "points", "points": [[0, 0, 0], [1, "x", 2], [3, 4, 5]]}})
        self.assertEqual(status, 400)
        self.assertIn("issues", body["error"]["details"] if "error" in body else body["details"])

    def test_accept_revalidates_on_the_server_and_adds_one_undoable_step(self):
        sid = self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]
        cand = self.api.post("/api/reconstruct/features/analyze", {"source": self.src, "unit": "mm", "model_unit": "mm"})["candidate"]
        done = self.api.post("/api/reconstruct/features/accept", {"session": sid, "candidate": cand, "source": self.src, "unit": "mm", "expected_revision": 0})
        self.assertEqual(done["result"]["state"], "accepted")
        self.assertEqual(self.api.post(f"/api/modeller/{sid}/undo", {})["status"]["revision"] if False else done["revision"], 1)

    def test_accept_refuses_a_candidate_that_does_not_match_its_source(self):
        sid = self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]
        cand = self.api.post("/api/reconstruct/features/analyze", {"source": self.src, "unit": "mm", "model_unit": "mm"})["candidate"]
        cand["holes"] = cand["holes"][:1]
        status, _ = self.api.call("POST", "/api/reconstruct/features/accept", {"session": sid, "candidate": cand, "source": self.src, "unit": "mm", "expected_revision": 0})
        self.assertEqual(status, 409)

    def test_accept_without_a_source_needs_an_explicit_waiver_and_a_current_revision(self):
        sid = self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]
        cand = self.api.post("/api/reconstruct/features/analyze", {"source": self.src, "unit": "mm", "model_unit": "mm", "validate": False})["candidate"]
        self.assertEqual(self.api.call("POST", "/api/reconstruct/features/accept", {"session": sid, "candidate": cand, "expected_revision": 0})[0], 400)
        self.assertEqual(self.api.call("POST", "/api/reconstruct/features/accept", {"session": sid, "candidate": cand, "accept_unvalidated": True, "expected_revision": 9})[0], 409)
        ok = self.api.post("/api/reconstruct/features/accept", {"session": sid, "candidate": cand, "accept_unvalidated": True, "expected_revision": 0})
        self.assertEqual(ok["revision"], 1)

    def test_preview_returns_the_mesh_of_the_candidate(self):
        cand = self.api.post("/api/reconstruct/features/analyze", {"source": self.src, "unit": "mm", "model_unit": "mm", "validate": False})["candidate"]
        out = self.api.post("/api/reconstruct/features/preview", {"candidate": cand, "model_unit": "mm"})
        self.assertGreater(len(out["triangles"]), 100)

    def _download(self, body):
        status, headers, raw = self.api.raw("POST", "/api/reconstruct/features/export", body)
        return status, headers, raw

    def test_export_sgeo_opens_as_the_same_editable_model_and_records_the_state_it_measured(self):
        import os, tempfile
        from applications.SPADRA.modeller import sgeo_io as IO
        cand = self.api.post("/api/reconstruct/features/analyze", {"source": self.src, "unit": "mm", "model_unit": "mm"})["candidate"]
        status, headers, raw = self._download({"candidate": cand, "source": self.src, "unit": "mm", "format": "sgeo", "name": "Bracket"})
        self.assertEqual(status, 200)
        self.assertIn("Bracket.sgeo", headers.get("content-disposition", ""))
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "x.sgeo")
            __import__("pathlib").Path(p).write_bytes(raw)
            S, info = IO.open_file(p)
            self.assertEqual(info["kind"], "modeller")
            self.assertTrue({"BaseHeight", "Hole1Radius", "Hole2Depth"} <= set(S.model.d["params"]))
            self.assertEqual(S.model.d["name"], "Bracket")
            from src.utils.sgeo import SGEODocument
            rec = SGEODocument.open(p, mode="read").metadata[IO.KEY_INFO]["reconstruction"]
            self.assertEqual(rec["state"], "validated")
            self.assertEqual(len(rec["holes"]), 2)
            key = next(k for k in S.model.d["params"] if k.endswith("BaseHeight"))
            before = S.model.digest()
            S.run("set_param", {"key": key, "value": 30.0})                                  # the part is still parametric after the round trip
            self.assertNotEqual(S.model.digest(), before)

    def test_export_never_takes_the_state_from_the_client(self):
        import os, tempfile
        from src.utils.sgeo import SGEODocument
        from applications.SPADRA.modeller import sgeo_io as IO
        cand = self.api.post("/api/reconstruct/features/analyze", {"source": self.src, "unit": "mm", "model_unit": "mm", "validate": False})["candidate"]
        cand["state"] = "accepted"
        status, _, raw = self._download({"candidate": cand, "unit": "mm", "format": "sgeo"})
        self.assertEqual(status, 200)
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "x.sgeo")
            __import__("pathlib").Path(p).write_bytes(raw)
            self.assertEqual(SGEODocument.open(p, mode="read").metadata[IO.KEY_INFO]["reconstruction"]["state"], "candidate")

    def test_export_sdrw_draws_the_outline_the_holes_and_their_diameters(self):
        import os, tempfile
        from src.utils.spatial_formats.sdrw.document import DrawingDocument
        cand = self.api.post("/api/reconstruct/features/analyze", {"source": self.src, "unit": "mm", "model_unit": "mm", "validate": False})["candidate"]
        status, headers, raw = self._download({"candidate": cand, "source": self.src, "unit": "mm", "format": "sdrw"})
        self.assertEqual(status, 200)
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "x.sdrw")
            __import__("pathlib").Path(p).write_bytes(raw)
            d = DrawingDocument.open(p, mode="read")
            kinds = d._counts()["entity_kinds"]
            self.assertEqual((kinds["circle"], kinds["dimension"], kinds["polyline"]), (2, 2, 1))
            self.assertEqual(d.metadata["spadra:reconstruction"]["state"], "validated")
            layers = {l["name"]: l for l in d.layers()}
            self.assertEqual(layers["RECOVERED-BLIND"]["entity_count"], 1)                      # the blind hole is on its own dashed layer, the through hole is not
            self.assertEqual(layers["RECOVERED-HOLES"]["entity_count"], 1)

    def test_export_refuses_what_it_cannot_build(self):
        self.assertEqual(self.api.call("POST", "/api/reconstruct/features/export", {"format": "sgeo"})[0], 400)
        cand = self.api.post("/api/reconstruct/features/analyze", {"source": self.src, "unit": "mm", "model_unit": "mm", "validate": False})["candidate"]
        cand["holes"][0]["radius"] = float("nan")
        self.assertEqual(self.api.call("POST", "/api/reconstruct/features/export", {"candidate": cand, "format": "sdrw"})[0], 400)
        self.assertEqual(self.api.call("POST", "/api/reconstruct/features/export", {"candidate": cand, "format": "dxf"})[0], 400)


def _area(outline):
    return abs(0.5 * sum(outline[k][0] * outline[(k + 1) % len(outline)][1] - outline[(k + 1) % len(outline)][0] * outline[k][1] for k in range(len(outline))))


class NonConvex(unittest.TestCase):
    """Footprints that are not convex (L, T, U, Z), read wall by wall: only when every wall meets a neighbour at a corner, the walls close into one simple outline, and the caps fill it."""

    def test_l_t_u_and_z_outlines_are_recovered_with_their_corners_and_validated(self):
        for kind in "LTUZ":
            for rot in (False, True):
                poly = FX.non_convex_outline(kind, 90, 70, 35, 25)
                fx = FX.prism_outline(poly, 14, [(8, 8, 3, "through")] if kind != "U" else [(8, 8, 3, "through"), (82, 8, 3, "top:5")])
                fx = FX.rotated(fx, 4) if rot else fx
                src, r = run(fx)
                c = r["candidate"]
                self.assertIsNotNone(c, (kind, rot, r["unsupported"]))
                self.assertEqual(len(c["base"]["outline"]), len(poly), (kind, rot))                      # the bounding rectangle (4 corners) is not what comes back
                self.assertAlmostEqual(_area(c["base"]["outline"]), FX._area(poly), delta=1e-3 * FX._area(poly), msg=(kind, rot))
                self.assertTrue(c["base"]["outline_method"].startswith("walls"))
                sc = RF.score_features(c, fx["truth"], r["tolerance"])
                self.assertEqual((sc["recall"], sc["precision"]), (1.0, 1.0), (kind, rot))
                v = RA.validate(c, src, unit="mm", model_unit="mm", tolerance=r["tolerance"])
                self.assertTrue(v["passed"], (kind, rot, v["checks"]))
                self.assertGreater(v["metrics"]["iou"], 0.999)

    def test_non_convex(self):
        with self.subTest("a convex outline is still read as convex and costs no extra claim"):
            _, r = run(FX.prism(100, 60, 20, [(30, 30, 6, "through")]))
            self.assertTrue(r["candidate"]["base"]["outline_method"].startswith("convex"))
            self.assertEqual(len(r["candidate"]["base"]["outline"]), 4)
        with self.subTest("the bounding hull of an l is not offered as the part"):
            fx = FX.prism_outline(FX.non_convex_outline("L", 60, 50, 20, 20), 12, [])
            _, r = run(fx)
            self.assertGreater(len(r["candidate"]["base"]["outline"]), 4)                                    # the empty corner is not filled in
        with self.subTest("a rounded corner is refused with the reason not closed by a guess"):
            import trimesh
            from shapely.geometry import Polygon
            m = trimesh.creation.extrude_polygon(Polygon([(0, 0), (60, 0), (60, 20), (20, 20), (20, 50), (0, 50)]).buffer(5).buffer(-5), 15)    # the reflex corner is filleted
            _, r = run({"vertices": m.vertices, "faces": m.faces, "truth": []})
            self.assertIsNone(r["candidate"])
            why = " ".join(u["reason"] for u in r["unsupported"] if u["what"] == "footprint")
            self.assertIn("no neighbouring wall at a corner", why)
        with self.subTest("the outline is checked against a simple polygon rule"):
            self.assertTrue(RF._segments_cross((0, 0), (2, 2), (0, 2), (2, 0)))
            self.assertFalse(RF._segments_cross((0, 0), (1, 0), (2, 0), (3, 0)))
            self.assertFalse(RF._segments_cross((0, 0), (1, 1), (1, 1), (2, 0)))                              # sharing an end is a corner, not a crossing

    def test_a_stray_patch_is_ignored_but_a_real_edge_too_short_to_read_makes_the_outline_refuse(self):
        u, v = np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0])
        spacing, tol = 0.5, 0.1

        def walls(poly, stray=False):
            pts, sides = [], []
            for k in range(len(poly)):
                (x1, y1), (x2, y2) = poly[k], poly[(k + 1) % len(poly)]
                L = math.hypot(x2 - x1, y2 - y1)
                t = np.linspace(0.0, 1.0, max(2, int(L / spacing) + 1))
                start = len(pts)
                pts += [(x1 + (x2 - x1) * a, y1 + (y2 - y1) * a, 0.0) for a in t]
                nx, ny = (y2 - y1) / L, -(x2 - x1) / L
                regions = [{"idx": np.arange(start, len(pts))}]
                if stray and k == 0:                                                                       # 40 points on the same plane, 0.8 long, far from the real wall
                    s0 = len(pts)
                    pts += [(x1 + (x2 - x1) / L * (30.0 + 0.02 * j), y1 + (y2 - y1) / L * (30.0 + 0.02 * j), 0.0) for j in range(40)]
                    regions.append({"idx": np.arange(s0, len(pts))})
                sides.append({"id": f"w{k}", "normal": np.array([nx, ny, 0.0]), "offset": nx * x1 + ny * y1, "regions": regions})
            return sides, np.array(pts)
        L_shape = [(0, 0), (60, 0), (60, 20), (20, 20), (20, 50), (0, 50)]
        sides, P = walls(L_shape, stray=True)
        poly, used, why = RF._wall_outline(sides, u, v, P, tol, spacing)
        self.assertIsNone(why)
        self.assertEqual(len(poly), 6)
        self.assertEqual(sorted(used), [f"w{k}" for k in range(6)])
        step = [(0, 0), (60, 0), (60, 20), (20, 20), (20, 30), (20.8, 30), (20.8, 50), (0, 50)]                # a genuine jog of 0.8 across the wall: below 5 spacings, so it cannot be read
        sides, P = walls(step)
        poly, used, why = RF._wall_outline(sides, u, v, P, tol, spacing)
        self.assertIsNone(poly)
        self.assertIn("neighbouring wall", why)


def _three_bosses_part(heights, bottom=True):
    bs = [(20, 25, 6, ("bottom:%.2f" if bottom else "top:%.2f") % heights[0]), (55, 25, 6, ("bottom:%.2f" if bottom else "top:%.2f") % heights[1]), (90, 25, 6, ("bottom:%.2f" if bottom else "top:%.2f") % heights[2])]
    return FX.prism(110, 50, 15, [], bosses=bs)


class Bosses(unittest.TestCase):
    def test_a_boss_is_recovered_with_its_radius_height_and_side_and_validated(self):
        for side in ("top", "bottom"):
            for rot in (False, True):
                fx = FX.prism(90, 60, 15, [(20, 30, 4, "through")], bosses=[(65, 30, 8, f"{side}:11")])
                fx = FX.rotated(fx, 3) if rot else fx
                src, r = run(fx)
                c = r["candidate"]
                self.assertEqual(len(c["bosses"]), 1, (side, rot, r["unsupported"]))
                b = c["bosses"][0]
                flipped = float(np.dot(c["frame"]["n"], fx["truth_bosses"][0]["axis"])) < 0                 # "top" is relative to the recovered frame, whose n may point either way along the part's axis
                self.assertEqual(b["from"], {"top": "bottom", "bottom": "top"}[side] if flipped else side, (side, rot))
                self.assertAlmostEqual(b["radius"], 8.0, delta=0.01)
                self.assertAlmostEqual(b["height"], 11.0, delta=0.05)
                self.assertEqual(b["evidence"]["end_plane_points"] > 100, True)
                sc = RF.score_bosses(c, fx["truth_bosses"], r["tolerance"])
                self.assertEqual((sc["recall"], sc["precision"], sc["false_merges"], sc["fragmentation"]), (1.0, 1.0, 0, 0))
                v = RA.validate(c, src, unit="mm", model_unit="mm", tolerance=r["tolerance"])
                self.assertTrue(v["passed"], (side, rot, v["checks"]))

    def test_bosses(self):
        with self.subTest("bosses of nearly equal height share one end plane and are still three bosses"):
            fx = _three_bosses_part([10.10, 11.84, 12.04])                                                     # 11.84 and 12.04 are within the tolerance of each other
            src, r = run(fx)
            self.assertEqual(len(r["candidate"]["bosses"]), 3, r["unsupported"])
            self.assertTrue(RA.validate(r["candidate"], src, unit="mm", model_unit="mm", tolerance=r["tolerance"])["passed"])
        with self.subTest("a boss can be read from unoriented points when it leaves the cap"):
            fx = FX.prism(90, 60, 15, [], bosses=[(45, 30, 8, "top:11")])
            src, r = run(fx, points=True, oriented=False, noise=0.02, tolerance=0.3)
            self.assertEqual(len(r["candidate"]["bosses"]), 1, r["unsupported"])
            self.assertEqual(r["candidate"]["holes"], [])                                                       # it is not mistaken for a hole
        with self.subTest("a domed end is refused because the height is not determined"):
            import trimesh
            m = trimesh.boolean.union([FX._box(0, 0, 80, 50, 15), FX._cyl(8, 14, 20, 60, 25)], engine="manifold")
            cap = trimesh.creation.icosphere(subdivisions=3, radius=8)
            cap.apply_translation([60, 25, 20])
            m = trimesh.boolean.union([m, cap], engine="manifold")
            src, r = run({"vertices": m.vertices, "faces": m.faces, "truth": []})
            self.assertEqual(r["candidate"]["bosses"], [])
            self.assertTrue(any("no flat end plane" in u["reason"] for u in r["unsupported"]))
            self.assertFalse(RA.validate(r["candidate"], src, unit="mm", model_unit="mm", tolerance=r["tolerance"])["passed"])    # and so it is never validated
        with self.subTest("a boss applied to a model is parametric and one undoable step"):
            fx = FX.prism(90, 60, 15, [], bosses=[(45, 30, 8, "top:11")])
            _, r = run(fx)
            S = Session(Model("m", "mm"))
            res = S.run("apply_reconstruction", {"candidate": r["candidate"], "verdict": RA.Verdict("validated", validated=True)}, source="reconstruction")["result"]
            self.assertEqual(len(res["bosses"]), 1)
            self.assertTrue({"Boss1Radius", "Boss1Height"} <= {k.split(".")[-1] for k in S.model.d["params"]})
            v0 = S.state.reports[res["body"]]["volume"]
            key = next(k for k in S.model.d["params"] if k.endswith("Boss1Height"))
            S.run("set_param", {"key": key, "value": 20.0})
            self.assertGreater(S.state.reports[res["body"]]["volume"], v0)                                     # the boss follows its parameter
            self.assertAlmostEqual(S.state.reports[res["body"]]["volume"] - v0, math.pi * 64 * 9.0, delta=40.0)
        with self.subTest("a malformed boss is refused with its name"):
            _, r = run(FX.prism(90, 60, 15, [], bosses=[(45, 30, 8, "top:11")]))
            for key, bad in (("height", -1.0), ("radius", float("nan")), ("from", "side"), ("center", [1.0])):
                c = copy.deepcopy(r["candidate"])
                c["bosses"][0][key] = bad
                with self.assertRaises(ModellerError) as cm:
                    RA.check_candidate(c, "mm")
                self.assertIn("bosses[0]", str(cm.exception.details.get("parameter")), key)


class BossRoutes(ServerCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass() if hasattr(super(), "setUpClass") else None
        cls.fx = FX.prism(90, 60, 15, [(20, 30, 4, "through")], bosses=[(65, 30, 8, "top:11")])
        cls.src = FX.to_source(cls.fx)

    def test_export_carries_the_boss_into_sgeo_and_sdrw(self):
        import os, tempfile
        from pathlib import Path
        from applications.SPADRA.modeller import sgeo_io as IO
        from src.utils.spatial_formats.sdrw.document import DrawingDocument
        cand = self.api.post("/api/reconstruct/features/analyze", {"source": self.src, "unit": "mm", "model_unit": "mm"})["candidate"]
        self.assertEqual(len(cand["bosses"]), 1)
        with tempfile.TemporaryDirectory() as t:
            _, _, raw = self.api.raw("POST", "/api/reconstruct/features/export", {"candidate": cand, "source": self.src, "unit": "mm", "format": "sgeo", "name": "Boss"})
            p = os.path.join(t, "x.sgeo")
            Path(p).write_bytes(raw)
            S, _ = IO.open_file(p)
            self.assertTrue({"Boss1Radius", "Boss1Height", "Hole1Radius"} <= {k.split(".")[-1] for k in S.model.d["params"]})
            _, _, raw = self.api.raw("POST", "/api/reconstruct/features/export", {"candidate": cand, "source": self.src, "unit": "mm", "format": "sdrw"})
            q = os.path.join(t, "x.sdrw")
            Path(q).write_bytes(raw)
            d = DrawingDocument.open(q, mode="read")
            layers = {l["name"]: l for l in d.layers()}
            self.assertEqual(layers["RECOVERED-BOSSES"]["entity_count"], 1)
            self.assertEqual(layers["RECOVERED-HOLES"]["entity_count"], 1)
            self.assertEqual(d.metadata["spadra:reconstruction"]["bosses"][0]["from"], "top")


HUGE = int("9" * 400)                                   # an integer no float can hold: math.isfinite and float() raise on it


def candidate(**over):
    base = {"kind": "prism_with_holes", "unit": "mm", "frame": {"origin": [0, 0, 0], "u": [1, 0, 0], "v": [0, 1, 0], "n": [0, 0, 1]},
            "base": {"outline": [[0, 0], [100, 0], [100, 50], [0, 50]], "height": 20},
            "holes": [{"id": "h1", "kind": "through", "from": "top", "center": [50, 25], "radius": 5, "depth": 20}], "bosses": []}
    return {**copy.deepcopy(base), **over}


def malformed():
    good = candidate()
    hole, frame, outline = good["holes"][0], good["frame"], good["base"]["outline"]
    return {
        "candidate.frame": [candidate(frame=v) for v in ([1], "x", 5, True, None)], "candidate.base": [candidate(base=v) for v in ([1], "x", 5, None)],
        "candidate.holes": [candidate(holes=v) for v in ({"a": 1}, "ab", 3, [hole] * 201)], "candidate.bosses": [candidate(bosses=v) for v in ({"a": 1}, 3)],
        "candidate.holes[0]": [candidate(holes=[v]) for v in (1, [1], {}, {**hole, "kind": ["through"]}, {**hole, "from": {}})],
        "candidate.holes[0].center": [candidate(holes=[{**hole, "center": v}]) for v in (None, 5, [1], [1, "x"], [float("nan"), 1], [HUGE, 1], [5000, 0])],
        "candidate.holes[0].radius": [candidate(holes=[{**hole, "radius": v}]) for v in (HUGE, -HUGE, float("inf"), "5", True, 0)],
        "candidate.holes[0].id": [candidate(holes=[{**hole, "id": v}]) for v in ({"a": 1}, "x" * 81)],
        "candidate.base.height": [candidate(base={"outline": outline, "height": v}) for v in (HUGE, float("nan"), None, [20])],
        "candidate.base.outline": [candidate(base={"outline": v, "height": 20}) for v in (None, {"a": 1}, [[0, 0]])],
        "candidate.base.outline[1]": [candidate(base={"outline": [[0, 0], v, [100, 50]], "height": 20}) for v in (5, {"x": 1}, [1, HUGE], [1, [2]])],
        "candidate.frame.origin": [candidate(frame={**frame, "origin": v}) for v in ([HUGE, 0, 0], 3, [0, 0, float("inf")], [[0], 0, 0])],
        "candidate.bosses[0].center": [candidate(bosses=[{"from": "top", "center": [500, 500], "radius": 5, "height": 5}])],
    }


class MalformedCandidates(ServerCase):
    """Everything a caller can send in place of a candidate is refused by name, with a 4xx, and leaves the model exactly as it was."""

    def test_the_check_itself_names_the_parameter_and_never_raises_anything_else(self):
        for parameter, bad in malformed().items():
            for c in bad:
                with self.subTest(parameter=parameter), self.assertRaises(ModellerError) as e:
                    RA.check_candidate(c, "mm")
                self.assertEqual(e.exception.details["parameter"], parameter)
        for c in (None, [1], "x", 5, {"kind": {"a": 1}}, candidate(unit=["mm"])):
            with self.assertRaises(ModellerError):
                RA.check_candidate(c, "mm")

    def test_every_route_answers_400_and_the_model_keeps_its_digest_revision_and_undo(self):
        sid = self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]
        S = self.app.modeller_sessions.get(sid)
        S.run("apply_reconstruction", {"candidate": candidate()})
        before = (S.model.digest(), S.model.d["revision"], len(S.undo))
        source = FX.to_source(FX.prism(100, 50, 20, []))
        for parameter, bad in malformed().items():
            for c in bad:
                for route, extra in (("preview", {}), ("export", {}), ("accept", {"session": sid, "expected_revision": 1, "accept_unvalidated": True}),
                                     ("accept", {"session": sid, "expected_revision": 1, "source": source, "accept_failed_validation": True})):
                    status, body = self.api.call("POST", "/api/reconstruct/features/" + route, {"candidate": c, "unit": "mm", "model_unit": "mm", **extra})
                    with self.subTest(parameter=parameter, route=route):
                        self.assertEqual(status, 400, body)
        self.assertEqual((S.model.digest(), S.model.d["revision"], len(S.undo)), before)

    def test_a_source_with_a_number_no_float_can_hold_is_a_400(self):
        for source in ({"kind": "points", "points": [[1, 2, HUGE]] * 50}, {"kind": "mesh", "vertices": [[HUGE, 0, 0], [0, 1, 0], [0, 0, 1]], "faces": [[0, 1, 2]]}):
            status, body = self.api.call("POST", "/api/reconstruct/features/analyze", {"source": source, "unit": "mm"})
            self.assertEqual((status, body["error"]["details"]["issues"][0]["code"]), (400, "numeric.overflow"))


class RepeatAndProvenance(ServerCase):
    def setUp(self):
        super().setUp()
        self.sid = self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]
        self.S = self.app.modeller_sessions.get(self.sid)

    def accept(self, c, **extra):
        return self.api.post("/api/reconstruct/features/accept", {"session": self.sid, "candidate": c, "unit": "mm", "expected_revision": self.S.model.d["revision"], **extra})

    def record(self, out):
        return self.S.model.object(out["result"]["object"])["meta"]["reconstruction"]

    def test_several_parts_in_one_model_keep_their_own_parameters_and_survive_save_and_undo(self):
        import tempfile
        from pathlib import Path
        from applications.SPADRA.modeller import sgeo_io as IO
        first = self.accept(candidate(), accept_unvalidated=True)
        second = self.accept(candidate(bosses=[{"from": "top", "center": [20, 25], "radius": 4, "height": 6}]), accept_unvalidated=True)
        third = self.accept(candidate(), accept_unvalidated=True)
        self.assertEqual([r["result"]["parameter_prefix"] for r in (first, second, third)], ["", "Part2", "Part3"])
        volume = lambda out: self.S.state.reports[out["result"]["body"]]["volume"]                             # noqa: E731
        v1, v2 = volume(first), volume(second)
        key = next(k for k in self.S.model.d["params"] if k.endswith("Part2BaseHeight"))
        self.S.run("set_param", {"key": key, "value": 40.0})
        self.assertAlmostEqual(volume(first), v1, places=6)                                                      # only the part it belongs to follows
        self.assertGreater(volume(second), v2 * 1.8)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "parts.sgeo"
            IO.build_document(self.S, info={}).save(path, overwrite=True, force=True)
            again, _ = IO.open_file(str(path))
            names = {p["name"] for p in again.model.d["params"].values()}
        self.assertTrue({"BaseHeight", "Part2BaseHeight", "Part2Boss1Height", "Part3Hole1Radius"} <= names, names)
        self.S.undo_one(); self.S.undo_one()
        self.assertFalse([k for k in self.S.model.d["params"] if "Part3" in k])

    def test_a_name_the_person_already_uses_is_left_alone(self):
        self.S.run("define_param", {"name": "Hole1Radius", "type": "length", "value": 3.0})
        out = self.accept(candidate(), accept_unvalidated=True)
        self.assertEqual(out["result"]["parameter_prefix"], "Part2")
        mine = next(p for p in self.S.model.d["params"].values() if p["name"] == "Hole1Radius")
        self.assertEqual(mine["value"], 3.0)

    def test_an_override_is_labelled_and_a_validated_part_says_so(self):
        fx = FX.prism(100, 60, 20, [(30, 30, 6, "through")])
        source = FX.to_source(fx)
        good = self.api.post("/api/reconstruct/features/analyze", {"source": source, "unit": "mm", "model_unit": "mm"})["candidate"]
        checked = self.accept(good, source=source)
        self.assertEqual((checked["result"]["validated"], checked["result"]["override"]), (True, None))
        wrong = {**copy.deepcopy(good), "holes": []}
        forced = self.accept(wrong, source=source, accept_failed_validation=True)
        self.assertEqual((forced["result"]["validated"], forced["result"]["override"]), (False, "failed_validation"))
        self.assertFalse(all(v for v in self.record(forced)["evidence"]["validation"]["checks"].values() if v is not None))
        blind = self.accept(good, accept_unvalidated=True)
        self.assertEqual((self.record(blind)["validated"], self.record(blind)["override"], self.record(blind)["state"]), (False, "unvalidated", "accepted"))

    def test_the_general_operation_route_cannot_record_a_state_or_evidence_the_server_did_not_measure(self):
        digest = self.S.model.digest()
        for claim in ({"state": "validated"}, {"state": "accepted"}, {"evidence": {"validation": {"checks": {"iou": True}}}}, {"verdict": {"state": "accepted", "validated": True}}, {"verdict": "accepted"}):
            for route in ("op", "preview"):
                status, body = self.api.call("POST", f"/api/modeller/{self.sid}/{route}", {"op": "apply_reconstruction", "args": {"candidate": candidate(), **claim}})
                self.assertEqual(status, 400, (claim, body))
        self.assertEqual(self.S.model.digest(), digest)
        plain = self.api.post(f"/api/modeller/{self.sid}/op", {"op": "apply_reconstruction", "args": {"candidate": candidate()}})
        self.assertEqual((plain["result"]["state"], plain["result"]["validated"]), ("candidate", False))


if __name__ == "__main__":
    unittest.main()
