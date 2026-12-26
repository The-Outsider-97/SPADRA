"""3D constraints and dimensions: formula-driven, minimum-motion, conflicts named, and atomic."""
from __future__ import annotations

import unittest

from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session


class Constraints(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))
        self.o1 = self.box()
        self.o2 = self.box()
        self.S.run("set_transform", {"object": self.o2, "position": [5000, 300, 200]})

    def box(self):
        return self.S.run("create_primitive", {"kind": "box", "args": {"width": 1000, "depth": 1000, "height": 1000}})["result"]["object"]

    def t(self, o):
        return self.S.model.d["objects"][o]["transform"]

    def test_driving_distance_follows_a_formula_and_moves_only_the_named_object(self):
        self.S.run("define_param", {"name": "Gap", "type": "length", "value": 2500})
        self.S.run("add_dimension", {"kind": "axis_distance", "a": {"object": self.o1, "point": "max"}, "b": {"object": self.o2, "point": "min"}, "axis": "x", "value": "Gap", "move": self.o2})
        self.assertAlmostEqual(self.t(self.o2)["pos"][0], 3500, 6)                 # 500 (edge of o1) + 2500 + 500 (half of o2)
        self.assertEqual(self.t(self.o1)["pos"], [0.0, 0.0, 0.0])
        self.assertEqual(self.t(self.o2)["rot"], [0.0, 0.0, 0.0])                  # a distance never turns an object
        self.assertEqual(self.t(self.o2)["pos"][1:], [300.0, 200.0])               # and moves it only along what it constrains
        self.S.run("set_param", {"key": "Gap", "value": 4000})
        self.assertAlmostEqual(self.t(self.o2)["pos"][0], 5000, 6)

    def test_align_and_measured_values_and_freedom(self):
        self.S.run("add_constraint", {"kind": "align", "a": {"object": self.o1}, "b": {"object": self.o2}, "axis": "y", "value": 0, "move": self.o2})
        self.assertAlmostEqual(self.t(self.o2)["pos"][1], 0, 6)
        q = self.S.run("constraints", {})["result"]
        self.assertEqual(q["items"][0]["status"], "ok")
        self.assertEqual(q["freedom"]["objects"][self.o2], 2)                      # x and z are still free

    def test_conflicting_constraints_are_refused_and_named_and_nothing_changes(self):
        self.S.run("add_constraint", {"kind": "align", "a": {"object": self.o1}, "b": {"object": self.o2}, "axis": "y", "value": 0, "move": self.o2})
        rev, pos = self.S.model.d["revision"], list(self.t(self.o2)["pos"])
        with self.assertRaises(ModellerError) as cm:
            self.S.run("add_constraint", {"kind": "align", "a": {"object": self.o1}, "b": {"object": self.o2}, "axis": "y", "value": 50, "move": self.o2})
        self.assertIn("cannot all be satisfied", str(cm.exception))
        self.assertEqual(len(cm.exception.details["constraints"]), 2)
        self.assertEqual(self.S.model.d["revision"], rev)
        self.assertEqual(self.t(self.o2)["pos"], pos)
        self.assertEqual(len(self.S.model.d["constraints"]), 1)

    def test_pinned_object_is_not_moved_and_the_failure_says_so(self):
        self.S.run("pin_object", {"object": self.o2})
        with self.assertRaises(ModellerError) as cm:
            self.S.run("add_dimension", {"kind": "distance", "a": {"object": self.o1}, "b": {"object": self.o2}, "value": 100, "move": self.o2})
        self.assertIn("nothing it is allowed to move", str(cm.exception))

    def test_angle_dimension_and_perpendicular(self):
        self.S.run("add_dimension", {"kind": "angle", "u": {"object": self.o1, "axis": "x"}, "v": {"object": self.o2, "axis": "x"}, "value": 30, "move": self.o2})
        self.assertAlmostEqual(self.t(self.o2)["rot"][2], 30, 6)
        self.S.run("add_constraint", {"kind": "perpendicular", "u": {"object": self.o1, "axis": "z"}, "v": {"object": self.o2, "axis": "z"}, "move": self.o2})
        from ..modeller import solver as SV
        F = SV.Frame(self.S.model, self.S.state)
        u, v = F.axis({"object": self.o1, "axis": "z"}), F.axis({"object": self.o2, "axis": "z"})
        self.assertAlmostEqual(u[0] * v[0] + u[1] * v[1] + u[2] * v[2], 0, 6)
        self.assertAlmostEqual(SV.measure(next(iter(self.S.model.d["dimensions"].values())), F), 30, 5)
        for r in self.t(self.o2)["rot"]:
            self.assertTrue(-180 < r <= 180)

    def test_reference_dimension_reports_and_flags_a_violated_expectation(self):
        self.S.run("add_dimension", {"kind": "distance", "a": {"object": self.o1}, "b": {"object": self.o2}, "driving": False, "expect": 5000})
        row = self.S.run("constraints", {})["result"]["items"][0]
        self.assertEqual(row["status"], "violated")
        self.assertAlmostEqual(row["measured"], (5000 ** 2 + 300 ** 2 + 200 ** 2) ** 0.5, 6)
        self.assertEqual(self.t(self.o2)["pos"], [5000.0, 300.0, 200.0])           # a reference dimension never moves anything

    def test_size_dimension_measures_a_body(self):
        self.S.run("add_dimension", {"kind": "size", "object": self.o2, "axis": "z", "driving": False})
        self.assertAlmostEqual(self.S.run("constraints", {})["result"]["items"][0]["measured"], 1000, 6)

    def test_unknown_or_dangling_references_are_refused(self):
        with self.assertRaises(ModellerError):
            self.S.run("add_constraint", {"kind": "coincident", "a": {"object": "nope"}, "b": {"object": self.o2}})
        with self.assertRaises(ModellerError):
            self.S.run("add_dimension", {"kind": "parallel", "u": {"object": self.o1, "axis": "x"}, "v": {"object": self.o2, "axis": "x"}})
        self.S.run("add_constraint", {"kind": "coincident", "a": {"object": self.o1}, "b": {"object": self.o2}, "move": self.o2})
        with self.assertRaises(ModellerError) as cm:
            self.S.run("delete_object", {"object": self.o1})
        self.assertIn("refers to this object", str(cm.exception))

    def test_undo_restores_the_pose_before_the_constraint(self):
        before = list(self.t(self.o2)["pos"])
        self.S.run("add_constraint", {"kind": "coincident", "a": {"object": self.o1}, "b": {"object": self.o2}, "move": self.o2})
        self.assertEqual(self.t(self.o2)["pos"], [0.0, 0.0, 0.0])
        self.S.undo_one()
        self.assertEqual(self.t(self.o2)["pos"], before)
        self.assertEqual(self.S.model.d["constraints"], {})

    def test_constraints_survive_save_and_reopen(self):
        from . import profiler_env  # noqa: F401
        import tempfile
        import os
        from ..modeller import sgeo_io as IO
        self.S.run("define_param", {"name": "Gap", "type": "length", "value": 2500})
        self.S.run("add_dimension", {"kind": "axis_distance", "a": {"object": self.o1, "point": "max"}, "b": {"object": self.o2, "point": "min"}, "axis": "x", "value": "Gap", "move": self.o2})
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.sgeo")
            IO.save(self.S, p)
            S2, _ = IO.open_file(p)
        S2.run("set_param", {"key": "Gap", "value": 1000})
        self.assertAlmostEqual(S2.model.d["objects"][self.o2]["transform"]["pos"][0], 2000, 6)


if __name__ == "__main__":
    unittest.main()


class ConstraintPanelContract(unittest.TestCase):
    """The Modeller window builds its constraint form from the server's ``kinds`` table and sends the argument shapes below. These tests hold both ends to the same facts."""

    def setUp(self):
        self.S = Session(Model("T", "mm"))
        self.o1 = self.S.run("create_primitive", {"kind": "box", "args": {"width": 1000, "depth": 1000, "height": 1000}})["result"]["object"]
        self.o2 = self.S.run("create_primitive", {"kind": "box", "args": {"width": 1000, "depth": 1000, "height": 1000}})["result"]["object"]
        self.S.run("set_transform", {"object": self.o2, "position": [5000, 300, 200]})

    def test_the_kinds_the_client_tests_assume_are_what_the_server_sends(self):
        import json
        import re
        from pathlib import Path
        src = (Path(__file__).parent.parent / "tests_ts" / "modeller_input.test.ts").read_text(encoding="utf-8")
        block = src[src.index("const KINDS"):src.index("const OBJS")]
        rows = re.findall(r"^ {2,4}(\w+): (\{.*\}),$", block, re.M)
        self.assertGreaterEqual(len(rows), 8)
        server = self.S.run("constraints", {})["result"]["kinds"]
        for name, body in rows:
            fixture = json.loads(re.sub(r"(\w+):", r'"\1":', body))
            for k in ("label", "anchors", "axes", "value", "equations"):
                self.assertEqual(list(server[name][k]) if isinstance(fixture[k], list) else server[name][k], fixture[k], "%s.%s differs between the server and the client's fixture" % (name, k))
            for flag in ("dimension", "needs_axis", "optional_value", "measure_only"):
                self.assertEqual(bool(server[name].get(flag)), bool(fixture.get(flag)), "%s.%s" % (name, flag))

    def test_every_argument_shape_the_form_produces_is_accepted(self):
        o1, o2 = self.o1, self.o2
        sent = [
            ("add_dimension", {"kind": "distance", "a": {"object": o1, "point": "max"}, "b": {"object": o2, "point": "origin"}, "value": "2000", "driving": False}),
            ("add_dimension", {"kind": "axis_distance", "a": {"object": o1, "point": "max"}, "b": {"object": o2, "point": "min"}, "axis": "x", "value": 2500, "driving": True, "move": o2}),
            ("add_dimension", {"kind": "size", "object": o1, "axis": "x", "expect": 1000}),
            ("add_constraint", {"kind": "align", "a": {"object": o1, "point": "origin"}, "b": {"object": o2, "point": "origin"}, "axis": "y", "move": o2}),
            ("add_constraint", {"kind": "parallel", "u": {"object": o1, "axis": "z"}, "v": {"object": o2, "axis": "z"}, "move": o2}),
            ("add_dimension", {"kind": "angle", "u": {"object": o1, "axis": "x"}, "v": {"object": o2, "axis": "x"}, "axis": "z", "value": 0, "driving": True}),
        ]
        for op, args in sent:
            if op == "add_dimension" and args["kind"] == "distance":
                args = {**args, "value": 2000}                                     # the client sends a plain number as a number
            self.S.run(op, args)
        q = self.S.run("constraints", {})["result"]
        self.assertEqual(len(q["items"]), len(sent))
        self.assertTrue(all(r["status"] in ("ok", "violated") for r in q["items"]), [r for r in q["items"] if r["status"] == "broken"])

    def test_pinned_objects_are_listed_so_the_window_can_show_and_toggle_them(self):
        self.assertEqual(self.S.run("constraints", {})["result"]["pinned"], [])
        self.S.run("pin_object", {"object": self.o1, "pinned": True})
        self.assertEqual(self.S.run("constraints", {})["result"]["pinned"], [self.o1])
        self.S.run("pin_object", {"object": self.o1, "pinned": False})
        self.assertEqual(self.S.run("constraints", {})["result"]["pinned"], [])
        self.assertEqual(self.S.run("constraints", {})["result"]["freedom"], {"objects": {}, "free": 0})
