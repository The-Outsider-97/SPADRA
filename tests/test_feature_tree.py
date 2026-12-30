"""Recursive feature recovery: solids built outside SPADRA are read into extrusions and revolutions, rebuilt, and compared; the result is one parametric part that can be changed before and after it
is accepted, whose sketches go to Profiler and back, and whose ambiguity is stated. Volumes are compared with the source solid, not with a stored answer."""
from __future__ import annotations

import copy
import json
import math
import tempfile
import unittest

import numpy as np

from applications.SPADRA import recon_export as RX
from applications.SPADRA import recon_features as RF
from applications.SPADRA import recon_recover as RR
from applications.SPADRA import recon_solid as RS
from applications.SPADRA.modeller import interop as IP
from applications.SPADRA.modeller import params as PM
from applications.SPADRA.modeller import recon_apply as RA
from applications.SPADRA.modeller import sgeo_io as IO
from applications.SPADRA.modeller.errors import ModellerError
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import Session
from applications.SPADRA.tests import solid_fixtures as SF
from applications.SPADRA.tests.harness import ServerCase
from applications.tools.errors import BadRequest


_READ: dict = {}


def recover(name: str, turn: int | None = None, **kw):
    """The solid and its report; a shape is read once for all the tests that only look at the report."""
    m = SF.SHAPES[name]()
    key = (name, turn, json.dumps(kw, sort_keys=True))
    if key not in _READ:
        _READ[key] = RR.recover(SF.source(SF.moved(m, turn) if turn is not None else m), **kw)
    return m, copy.deepcopy(_READ[key])


def nodes(c: dict) -> list[dict]:
    out: list[dict] = []

    def walk(n):
        out.append(n)
        for x in n["children"]:
            walk(x)
    walk(c["root"])
    return out


def feature(made: dict, name: str) -> dict:
    return next(f for f in made["features"] if f["feature"] == name)


TURNED = ("bracket", "counterbore", "shaft_with_key", "tube", "half_turn")              # the benchmark turns them all


@unittest.skipIf(SF.M is None, "manifold3d is not installed")
class Reading(unittest.TestCase):
    def test_every_named_shape_is_rebuilt_whatever_way_it_is_turned(self):
        for name in SF.SHAPES:
            for turn in (None, 3) if name in TURNED else (None,):
                with self.subTest(shape=name, turned=turn is not None):
                    m, r = recover(name, turn)
                    self.assertIsNotNone(r["candidate"], r["unsupported"])
                    self.assertEqual(r["candidate"]["state"], "validated", r["validation"])
                    self.assertAlmostEqual(r["validation"]["rebuilt"]["volume"] / m.volume(), 1.0, delta=2e-3)

    def test_a_drilled_plate_has_its_true_sizes(self):
        _, r = recover("counterbore")
        n = nodes(r["candidate"])
        self.assertEqual([x["role"] for x in n], ["base", "cut", "cut"])
        self.assertEqual(sorted(round(x["dims"]["radius"], 6) for x in n[1:]), [5.0, 10.0])
        self.assertEqual(sorted(round(v, 6) for v in n[0]["dims"].values()), [20.0, 60.0, 60.0])

    def test_a_feature_in_a_feature_is_nested(self):
        _, r = recover("pocket_with_island")
        n = nodes(r["candidate"])
        self.assertEqual(len(n), 3)
        self.assertAlmostEqual(r["validation"]["metrics"]["iou"], 1.0, places=5)

    def test_the_same_input_gives_the_same_tree(self):
        src = SF.source(SF.SHAPES["shaft_with_key"]())
        a, b = (RR.recover(src, method="tree", validate=False)["candidate"] for _ in range(2))
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))

    def test_other_equally_good_readings_are_named_in_the_input_s_own_unit_and_axes(self):
        _, r = recover("counterbore")
        said = {a["id"]: [x["text"] for x in a["alternatives"]] for a in r["candidate"]["ambiguous"]}
        self.assertIn("An outline of 4 sides extruded 20 mm along z", said["base"])
        self.assertIn("An outline of 4 sides extruded 60 mm along y", said["base"])
        self.assertTrue(RA.is_ambiguous(r["candidate"]))

    def test_another_reading_can_be_chosen_and_builds_the_same_solid(self):
        m, r = recover("counterbore", method="tree", choose={"b": 1})
        self.assertEqual(nodes(r["candidate"])[0]["chosen"], 1)
        self.assertEqual(r["candidate"]["state"], "validated")
        self.assertAlmostEqual(r["validation"]["rebuilt"]["volume"] / m.volume(), 1.0, places=6)

    def test_what_cannot_be_read_is_listed_and_not_made_up(self):
        blob = SF.M.Manifold.sphere(20, 24).warp(lambda p: (p[0] * (1 + 0.3 * math.sin(p[2] / 5)), p[1] * (1 + 0.2 * math.cos(p[0] / 4)), p[2]))
        r = RR.recover(SF.source(blob), time_budget=8.0)
        if r["candidate"] is not None:
            self.assertNotEqual(r["candidate"]["state"], "validated")
        self.assertTrue(r["unsupported"] or r["limits_hit"] or r["unexplained_fraction"] > 0)

    def test_two_separate_solids_are_not_silently_one(self):
        r = RR.recover(SF.source(SF.box(30, 30, 30) + SF.box(10, 10, 10, (60, 0, 0))))
        self.assertTrue(any("separate" in u["reason"] or "separate" in u["what"] for u in r["unsupported"]), r["unsupported"])
        self.assertNotEqual((r["candidate"] or {}).get("state"), "validated")

    def test_the_result_is_in_the_model_s_unit(self):
        r = RR.recover(SF.source(SF.SHAPES["counterbore"](), 0.001), unit="m", model_unit="mm")
        self.assertEqual(r["candidate"]["unit"], "mm")
        self.assertEqual(sorted(round(n["dims"]["radius"], 5) for n in nodes(r["candidate"])[1:]), [5.0, 10.0])

    def test_seeded_random_parts_are_rebuilt_or_refused_but_never_wrongly_validated(self):
        ok = 0
        for seed in range(40, 50):
            m = SF.random_part(seed)
            r = RR.recover(SF.source(m), method="tree")
            c = r["candidate"]
            if c is None or c["state"] != "validated":
                continue
            with self.subTest(seed=seed):
                S, made = RA.build(c, "mm")
                v, t = RA.body_triangles(S, made["body"])
                self.assertAlmostEqual(SF.volume(v, t) / m.volume(), 1.0, delta=1e-3)
                ok += 1
        self.assertGreaterEqual(ok, 8)


@unittest.skipIf(SF.M is None, "manifold3d is not installed")
class Limits(unittest.TestCase):
    def test_bad_input_is_refused_by_name(self):
        good = SF.source(SF.SHAPES["box"]())
        cases = {"open": {**good, "faces": good["faces"][:-1]}, "flat": {**good, "vertices": [[x, y, 0.0] for x, y, _ in good["vertices"]]}, "nan": {**good, "vertices": [[float("nan"), 0, 0], *good["vertices"][1:]]},
                 "dangling": {**good, "faces": [[0, 1, 999], *good["faces"][1:]]}, "empty": {"kind": "mesh", "vertices": [], "faces": []}, "kind": {"kind": "voxels"}, "none": None, "brep": {"kind": "brep", "brep": {}},
                 "body": {"kind": "body", "session": "x", "body": "y"}, "choose": None}
        for name, src in cases.items():
            with self.subTest(name), self.assertRaises(BadRequest):
                RR.recover(good if name == "choose" else src, method="tree", **({"choose": {"b": "first"}} if name == "choose" else {}))

    def test_a_mesh_turned_inside_out_is_read_as_the_solid_it_bounds_or_refused(self):
        good = SF.source(SF.SHAPES["box"]())
        try:
            r = RR.recover({**good, "faces": [f[::-1] for f in good["faces"]]}, method="tree")
        except BadRequest:
            return
        self.assertGreater(r["input"]["volume"], 0)

    def test_the_time_limit_is_kept_and_reported(self):
        import time
        m = SF.random_part(12) + SF.random_part(14).translate((20, 10, 5))
        t = time.monotonic()
        r = RS.analyze_solid(*SF.arrays(max(m.decompose(), key=lambda s: s.volume())), unit="mm", time_budget=1.0)
        self.assertLess(time.monotonic() - t, 6.0)
        self.assertTrue(r["candidate"] is not None or r["limits_hit"] or r["unsupported"])

    def test_cancelling_stops_at_the_next_step(self):
        calls = []

        def stop():
            calls.append(1)
            return len(calls) > 3
        with self.assertRaises(RF.Cancelled):
            RR.recover(SF.source(SF.SHAPES["shaft_with_key"]()), method="tree", cancel=stop)

    def test_a_malformed_tree_is_refused_and_names_the_part(self):
        _, r = recover("counterbore")
        good = r["candidate"]
        S = Session(Model("t", "mm"))
        digest = S.model.digest()

        def bad(change):
            c = copy.deepcopy(good)
            change(c)
            return c
        deep = copy.deepcopy(good)
        n = deep["root"]
        for i in range(40):
            n["children"] = [{**copy.deepcopy(good["root"]["children"][0]), "id": "cut%d" % (i + 10), "children": []}]
            n = n["children"][0]
        cases = {"unit": bad(lambda c: c.update(unit="m")), "root": bad(lambda c: c.update(root=None)), "op": bad(lambda c: c["root"].update(op="loft")), "role": bad(lambda c: c["root"].update(role="cut")),
                 "radius": bad(lambda c: c["root"]["children"][0]["dims"].update(radius=-1)), "nan": bad(lambda c: c["root"]["dims"].update(height=float("nan"))), "axis": bad(lambda c: c["root"]["frame"].update(n=[0, 0, 0])),
                 "twice": bad(lambda c: c["root"]["children"].append(copy.deepcopy(c["root"]["children"][0]))), "base off": bad(lambda c: c["root"].update(enabled=False)), "deep": deep,
                 "edit of nothing": bad(lambda c: c.update(edits={"cut9": {"enabled": False}})), "edit of a size it has not": bad(lambda c: c.update(edits={"cut1": {"sizes": {"width": 3}}})),
                 "edit to zero": bad(lambda c: c.update(edits={"cut1": {"sizes": {"radius": 0}}})), "base switched off": bad(lambda c: c.update(edits={"base": {"enabled": False}}))}
        for name, c in cases.items():
            with self.subTest(name):
                with self.assertRaises(ModellerError):
                    S.run("apply_reconstruction", {"candidate": c})
                self.assertEqual((S.model.digest(), S.model.d["revision"]), (digest, 0))


@unittest.skipIf(SF.M is None, "manifold3d is not installed")
class Editing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = recover("counterbore")[1]

    def part(self, **edits):
        return RA.build({**self.report["candidate"], **({"edits": edits} if edits else {})}, "mm")

    def test_a_through_hole_stays_through_when_the_plate_gets_thicker_or_thinner(self):
        S, made = self.part()
        h = feature(made, "base")["params"]["height"]
        for height in (30.0, 14.0, 60.0):
            S.run("set_param", {"key": h, "value": height})
            want = 3600 * height - SF.polygon_area(10, 48) * 8 - SF.polygon_area(5, 48) * (height - 8)
            self.assertAlmostEqual(S.state.reports[made["body"]]["volume"], want, delta=1e-5 * want, msg=str(height))
            self.assertTrue(S.state.reports[made["body"]]["ok"])

    def test_the_part_moves_with_everything_that_made_it(self):
        S, made = self.part()
        v = S.state.reports[made["body"]]["volume"]
        S.run("move_objects", {"objects": [made["object"]], "delta": [500, -20, 3]})
        self.assertAlmostEqual(S.state.reports[made["body"]]["volume"], v, places=6)

    def test_an_edit_before_accepting_is_the_same_as_that_edit_after(self):
        S1, a = self.part(cut1={"sizes": {"radius": 12.0}})
        S2, b = self.part()
        S2.run("set_param", {"key": feature(b, "cut1")["params"]["radius"], "value": 12.0})
        self.assertAlmostEqual(S1.state.reports[a["body"]]["volume"], S2.state.reports[b["body"]]["volume"], places=6)

    def test_a_feature_switched_off_before_accepting_is_not_built(self):
        S, made = self.part(cut1={"enabled": False})
        self.assertNotIn("cut1", [f["feature"] for f in made["features"]])
        self.assertGreater(S.state.reports[made["body"]]["volume"], 60 * 60 * 20 - 1700)

    def test_accepting_is_one_step_and_undo_leaves_no_trace(self):
        S = Session(Model("t", "mm"))
        S.run("create_primitive", {"kind": "box", "args": {}})
        d = S.model.digest()
        S.run("apply_reconstruction", {"candidate": self.report["candidate"]})
        S.undo_one()
        self.assertEqual(S.model.digest(), d)

    def test_the_part_survives_save_and_reload_with_its_formulas(self):
        S, made = self.part()
        with tempfile.TemporaryDirectory() as tmp:
            IO.save(S, tmp + "/p.sgeo")
            T, _ = IO.open_file(tmp + "/p.sgeo")
        self.assertEqual(T.model.digest(), S.model.digest())
        for X in (S, T):
            X.run("set_param", {"key": feature(made, "base")["params"]["height"], "value": 33.0})
        self.assertEqual(T.state.reports[made["body"]]["volume"], S.state.reports[made["body"]]["volume"])

    def test_a_thin_walled_section_is_one_outline_with_a_cavity(self):
        arc = lambda x, y, r, k: [(x + r * math.cos(math.pi / 2 * (k + i / 8)), y + r * math.sin(math.pi / 2 * (k + i / 8))) for i in range(9)]              # noqa: E731
        box = lambda w, d, r: [p for k, (x, y) in enumerate(((w / 2 - r, d / 2 - r), (r - w / 2, d / 2 - r), (r - w / 2, r - d / 2), (w / 2 - r, r - d / 2))) for p in arc(x, y, r, k)]              # noqa: E731
        for w, d, t in ((100, 100, 3.6), (150, 250, 6)):                                                                                  # EN 10219: outer corners 1.5 t, inner corners t
            with self.subTest(w=w, d=d, t=t):
                m = SF.M.Manifold.extrude(SF.M.CrossSection([box(w, d, 1.5 * t), box(w - 2 * t, d - 2 * t, t)[::-1]]), 50)
                r = RR.recover(SF.source(m))
                self.assertEqual(r["candidate"]["state"], "validated", r["unsupported"])
                root = r["candidate"]["root"]
                self.assertEqual([c["role"] for c in root["children"]], ["cut"])
                radii = [sorted({round(math.dist(a["center"], n["sketch"]["outer"]["points"][int(k)]), 4) for k, a in n["sketch"]["outer"]["arcs"].items()}) for n in (root, root["children"][0])]
                self.assertEqual(radii, [[round(1.5 * t, 4)], [t]])

    def test_an_angle_bar_with_rounded_toes_is_read(self):
        q = math.pi / 2
        arc = lambda x, y, r, a, b: [(x + r * math.cos(a + (b - a) * i / 8), y + r * math.sin(a + (b - a) * i / 8)) for i in range(9)]              # noqa: E731
        ring = [(0, 0), (50, 0), *arc(46.5, 1.5, 3.5, 0, q), *arc(12, 12, 7, 3 * q, 2 * q), *arc(1.5, 46.5, 3.5, 0, q), (0, 50)]                      # L 50 x 50 x 5: a strip of a toe is taken for a flat face first
        r = RR.recover(SF.source(SF.M.Manifold.extrude(SF.M.CrossSection([ring]), 50)))
        self.assertEqual(r["candidate"]["state"], "validated", r["unsupported"])

    @staticmethod
    def drilled(count, depth=None):
        """A plate with many different round cuts: through it, or each to its own depth."""
        f = {"origin": [0, 0, 0], "u": [1, 0, 0], "v": [0, 1, 0], "n": [0, 0, 1]}
        cuts = [{"id": f"cut{i}", "role": "cut", "op": "extrude", "frame": f, "sketch": {"shape": "circle", "center": [15 + 20 * (i % 10), 15 + 20 * (i // 10)]}, "dims": {"radius": 3 + 0.05 * i, "height": depth(i) if depth else 10},
                 "start": 10 - depth(i) if depth else 0, "tied": True, "passes": [not depth, True], "segments": 12} for i in range(count)]
        return {"kind": "feature_tree", "unit": "mm", "root": {"id": "base", "role": "base", "op": "extrude", "frame": f, "sketch": {"shape": "rectangle", "center": [105, 65]}, "dims": {"width": 210, "depth": 130, "height": 10}, "children": cuts}}

    def test_every_hole_of_a_part_with_many_follows_the_plate_when_it_is_made_thicker(self):
        S, made = RA.build(self.drilled(60), "mm")
        self.assertEqual(made["fixed"], [])
        before = S.state.reports[made["body"]]["volume"]
        S.run("set_param", {"key": feature(made, "base")["params"]["height"], "value": 30})
        self.assertAlmostEqual(S.state.reports[made["body"]]["volume"] / before, 3.0, places=9)                  # a hole that stayed behind would have closed and left material
        S.run("set_param", {"key": feature(made, "cut59")["params"]["radius"], "value": 2.0})                    # and each still has a size of its own
        self.assertGreater(S.state.reports[made["body"]]["volume"] / before, 3.0)

    def test_a_part_with_more_sizes_than_sgeo_evaluates_is_still_built_and_says_which_are_plain_numbers(self):
        S, made = RA.build(self.drilled(60, lambda i: 2 + 0.1 * i), "mm")
        self.assertTrue(0 < len(made["fixed"]) < 60)
        self.assertEqual({f["feature"] for f in made["features"] if not f["params"]}, set(made["fixed"]))
        self.assertLessEqual(len(PM.specs_for(S.model)[0]), 128)
        area = lambda r: 12 / 2 * r * r * math.sin(2 * math.pi / 12)                                             # noqa: E731  the cuts are twelve-sided
        self.assertAlmostEqual(S.state.reports[made["body"]]["volume"], 210 * 130 * 10 - sum(area(3 + 0.05 * i) * (2 + 0.1 * i) for i in range(60)), delta=1e-3)

    def test_the_export_holds_the_parametric_part_and_every_sketch(self):
        c = self.report["candidate"]
        sgeo, sdrw = RX.sgeo_bytes(c, "mm"), RX.sdrw_bytes(c, "mm")
        with tempfile.TemporaryDirectory() as tmp:
            with open(tmp + "/a.sgeo", "wb") as f:
                f.write(sgeo)
            S, _ = IO.open_file(tmp + "/a.sgeo")
            self.assertEqual(len(S.model.d["bodies"]), 3)
            with open(tmp + "/a.sdrw", "wb") as f:
                f.write(sdrw)
            from src.utils.spatial_formats.sdrw.document import DrawingDocument
            d = DrawingDocument.open(tmp + "/a.sdrw")
            circles = [e for e in d.entities if e.get("kind", e.get("type")) == "circle"] if hasattr(d, "entities") else None
        if circles is not None:
            self.assertEqual(len(circles), 2)


@unittest.skipIf(SF.M is None, "manifold3d is not installed")
class Sketches(unittest.TestCase):
    def test_a_sketch_taken_to_profiler_and_straight_back_changes_nothing(self):
        for name in SF.SHAPES:
            with self.subTest(name):
                _, r = recover(name)
                S, made = RA.build(r["candidate"], "mm")
                d = S.model.digest()
                for f in made["features"]:
                    if S.model.body(f["body"])["base"]["kind"] not in IP.SKETCH_BASES:
                        continue
                    P, _ = IP.sketch_session(S, f["body"])
                    out = S.run("set_sketch", {"body": f["body"], **IP.rings_from_sketch(P.sk, "mm")})
                    self.assertFalse(out["result"]["changed"])
                self.assertEqual(S.model.digest(), d)

    def edited(self, name: str, which: str, change):
        _, r = recover(name)
        S, made = RA.build(r["candidate"], "mm")
        body = feature(made, which)["body"]
        P, _ = IP.sketch_session(S, body)
        change(P)
        return S, made, body, IP.rings_from_sketch(P.sk, "mm")

    def test_a_circle_made_bigger_in_profiler_changes_the_parameter_not_the_formula(self):
        def bigger(P):
            e = next(iter(P.sk.edges))
            P.run("scale", {"ids": [e], "center": [0, 0], "factor": 1.25})
        S, made, body, got = self.edited("tube", "cut1", bigger)
        S.run("set_sketch", {"body": body, **got})
        p = feature(made, "cut1")["params"]["radius"]
        self.assertEqual(S.model.body(body)["base"]["args"]["radius"], {"expr": p})
        self.assertAlmostEqual(S.model.d["params"][p]["value"] / 20.0, 1.25, places=6)

    def test_a_bore_as_wide_as_the_tube_is_refused_and_the_part_stays(self):
        S, made, body, got = self.edited("tube", "cut1", lambda P: P.run("scale", {"ids": [next(iter(P.sk.edges))], "center": [0, 0], "factor": 1.5}))
        d = S.model.digest()
        with self.assertRaises(ModellerError):
            S.run("set_sketch", {"body": body, **got})
        self.assertEqual(S.model.digest(), d)

    def test_a_new_outline_keeps_the_names_of_the_sides_that_were_not_touched(self):
        _, r = recover("bracket")
        S, made = RA.build(r["candidate"], "mm")
        body = made["body"]
        rings = [copy.deepcopy(x) for x in IP.sketch_rings(S, body)]
        pts = rings[0]["points"]
        far = max(range(len(pts)), key=lambda i: math.dist(pts[i], [sum(p[k] for p in pts) / len(pts) for k in (0, 1)]))
        prev, here = pts[far - 1], pts[far]
        cut = [here[k] + 0.25 * (prev[k] - here[k]) for k in (0, 1)]
        new = pts[:far] + [cut] + pts[far:]
        off = [new[far][1] - here[1], here[0] - new[far][0]]
        new[far + 1] = [here[0] + 0.1 * off[0], here[1] + 0.1 * off[1]]
        before = {f: S.state.bodies[body].mesh.face_normal(f) for f in S.state.bodies[body].mesh.f if f.split(":")[0].startswith("side")}
        out = S.run("set_sketch", {"body": body, "rings": [{"points": new[::-1], "arcs": {}}]})                     # drawn the other way round as well
        self.assertTrue(out["result"]["changed"])
        after = S.state.bodies[body].mesh
        kept = sum(1 for f, n in before.items() if f in after.f and sum(a * b for a, b in zip(n, after.face_normal(f))) > 0.999)
        self.assertGreaterEqual(kept, len(before) - 3)

    def test_a_drawing_that_is_no_single_outline_is_refused_and_the_part_stays(self):
        for change, why in ((lambda P: P.run("circle", {"center": [500, 500], "radius": 3}), "separate outlines"), (lambda P: P.run("delete", {"ids": [next(iter(P.sk.edges))]}), "no closed outline")):
            _, r = recover("tube")
            S, made = RA.build(r["candidate"], "mm")
            P, _ = IP.sketch_session(S, made["body"])
            change(P)
            with self.assertRaisesRegex(ModellerError, why):
                IP.rings_from_sketch(P.sk, "mm")

    def test_bad_rings_are_refused_without_a_trace(self):
        _, r = recover("tube")
        S, made = RA.build(r["candidate"], "mm")
        d = S.model.digest()
        for rings in ([], None, [{}], [{"points": []}], [{"points": [[0, 0], [1, 0]]}], [{"circle": {"center": [0], "radius": 2}}], [{"circle": {"center": [0, 0], "radius": -2}}], [{"points": [[0, 0], [1, 0], ["x", 1]]}],
                      [{"points": [[0, 0], [10, 10], [10, 0], [0, 10]]}], [{"points": [[0, 0], [1, 0], [1, 1]], "arcs": {"0": {}}}]):
            with self.subTest(rings=rings), self.assertRaises(ModellerError):
                S.run("set_sketch", {"body": made["body"], "rings": rings})
            self.assertEqual(S.model.digest(), d)


@unittest.skipIf(SF.M is None, "manifold3d is not installed")
class BRepSources(unittest.TestCase):
    def test_an_sgeo_brep_is_read_with_every_source_face_accounted_for(self):
        from src.utils.spatial_formats.sgeo import brep_build as BB
        cases = {"cylinder": (BB.brep_cylinder(10, 30), math.pi * 3000), "extrusion": (BB.brep_extrusion([[0, 0], [50, 0], [50, 30], [0, 30]], 12, [[[10, 10], [20, 10], [20, 20], [10, 20]]]), 16800.0)}
        for name, (b, volume) in cases.items():
            with self.subTest(name):
                r = RR.recover({"kind": "brep", "brep": b, "segments": 48})
                self.assertEqual(r["candidate"]["state"], "validated")
                self.assertTrue(r["trace"]["available"])
                self.assertEqual(r["trace"]["unexplained_faces"], [])
                self.assertAlmostEqual(r["validation"]["rebuilt"]["volume"] / volume, 1.0, delta=5e-3)

    def test_a_brep_in_a_plain_sgeo_file_opens_as_a_solid_and_is_kept_exactly(self):
        from src.utils.sgeo import SGEODocument
        from src.utils.spatial_formats.sgeo import brep_build as BB
        with tempfile.TemporaryDirectory() as tmp:
            d = SGEODocument.new("parts", unit="mm")
            d.add_brep(BB.brep_box((10, 20, 30)), name="block")
            d.save(tmp + "/a.sgeo")
            S, report = IO.open_file(tmp + "/a.sgeo")
            self.assertEqual(report["skipped"], [])
            bid = next(iter(S.model.d["bodies"]))
            self.assertAlmostEqual(S.state.reports[bid]["volume"], 6000.0)
            IO.save(S, tmp + "/b.sgeo")
            T, _ = IO.open_file(tmp + "/b.sgeo")
            self.assertEqual(T.model.digest(), S.model.digest())
            r = RR.recover({"kind": "body", "session": "x", "body": bid}, sessions=type("One", (), {"get": staticmethod(lambda _: S)}))
            self.assertEqual(r["candidate"]["state"], "validated")


@unittest.skipIf(SF.M is None, "manifold3d is not installed")
class TreeRoutes(ServerCase):
    def body(self):
        sid = self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]
        run = lambda op, args: self.api.post(f"/api/modeller/{sid}/op", {"op": op, "args": args})["result"]          # noqa: E731
        a = run("create_primitive", {"kind": "box", "args": {"width": 60, "depth": 60, "height": 20}})
        for r, z in ((5, -5), (10, 12)):
            b = run("create_primitive", {"kind": "cylinder", "args": {"radius": r, "height": 40, "segments": 48}, "position": [0, 0, z]})
            run("add_modifier", {"body": a["body"], "kind": "boolean", "args": {"operation": "subtract", "operand": b["body"]}})
        return sid, a, {"kind": "body", "session": sid, "body": a["body"]}

    def test_a_body_is_read_previewed_changed_and_accepted_in_its_place(self):
        sid, a, src = self.body()
        rev = self.api.get(f"/api/modeller/{sid}")["status"]["revision"]
        r = self.api.post("/api/reconstruct/features/analyze", {"source": src, "model_unit": "mm"})
        c = r["candidate"]
        self.assertEqual((c["kind"], c["state"]), ("feature_tree", "validated"))
        p = self.api.post("/api/reconstruct/features/preview", {"candidate": c, "model_unit": "mm"})
        self.assertEqual(len(p["triangle_features"]), len(p["triangles"]))
        self.assertEqual(set(p["triangle_features"]), {f["feature"] for f in p["features"]})
        name = next(f["feature"] for f in p["features"] if f["role"] == "cut")
        changed = {**c, "edits": {name: {"enabled": False}}}
        q = self.api.post("/api/reconstruct/features/preview", {"candidate": changed, "model_unit": "mm", "source": src})
        self.assertFalse(q["validation"]["passed"])
        self.assertEqual(self.api.get(f"/api/modeller/{sid}")["status"]["revision"], rev, "reading and previewing change nothing")
        ask = {"session": sid, "source": src, "expected_revision": rev}
        self.assertEqual(self.api.call("POST", "/api/reconstruct/features/accept", {**ask, "candidate": c})[0], 409, "an ambiguous reading has to be acknowledged")
        self.assertEqual(self.api.call("POST", "/api/reconstruct/features/accept", {**ask, "candidate": changed, "acknowledge_ambiguity": True})[0], 409, "a changed part no longer matches")
        done = self.api.post("/api/reconstruct/features/accept", {**ask, "candidate": c, "acknowledge_ambiguity": True})
        self.assertTrue(done["result"]["validated"])
        scene = self.api.get(f"/api/modeller/{sid}")["scene"]
        by = {o["id"]: o for o in scene["objects"]}
        self.assertFalse(by[a["object"]]["visible"])
        self.assertEqual(len(by[done["result"]["object"]]["recovered"]["features"]), 3)
        self.api.post(f"/api/modeller/{sid}/undo", {})
        self.assertTrue({o["id"]: o for o in self.api.get(f"/api/modeller/{sid}")["scene"]["objects"]}[a["object"]]["visible"], "one undo brings the original back")

    def test_a_sketch_goes_to_profiler_and_comes_back_through_the_routes(self):
        sid, _, src = self.body()
        r = self.api.post("/api/reconstruct/features/analyze", {"source": src, "model_unit": "mm"})
        rev = self.api.get(f"/api/modeller/{sid}")["status"]["revision"]
        done = self.api.post("/api/reconstruct/features/accept", {"session": sid, "source": src, "expected_revision": rev, "candidate": r["candidate"], "acknowledge_ambiguity": True})["result"]
        body = done["features"][1]["body"]
        out = self.api.post(f"/api/modeller/{sid}/sketch_to_profiler", {"body": body})
        pid = out["profiler"]["status"]["id"]
        edge = out["profiler"]["render"]["edges"][0]
        self.assertEqual(edge["type"], "circle")
        same = self.api.post(f"/api/modeller/{sid}/refresh_profile", {"body": body, "from": {"sid": pid}})
        self.assertFalse(same["changed"])
        self.api.post(f"/api/profiler/{pid}/op", {"op": "move", "args": {"ids": [edge["id"]], "dx": 7, "dy": 0}})
        back = self.api.post(f"/api/modeller/{sid}/refresh_profile", {"body": body, "from": {"sid": pid}})
        self.assertTrue(back["changed"])
        self.assertTrue(back["diagnostics"]["bodies"][done["body"]]["ok"])
        self.assertEqual(self.api.call("POST", f"/api/modeller/{sid}/sketch_to_profiler", {"body": "b1000"})[0], 404)

    def test_cancelling_what_is_not_running_is_not_an_error(self):
        self.assertFalse(self.api.post("/api/reconstruct/features/cancel", {"token": "nothing"})["stopping"])


if __name__ == "__main__":
    unittest.main()
