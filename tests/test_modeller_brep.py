"""B-rep: valid topology, exact properties checked against hand formulas, exact fillet and chamfer, and honest refusals."""
from __future__ import annotations

import json
import math
import unittest

from ..modeller import brep as B
from ..modeller import validate as V
from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session


def face_with(b, n):
    return next(k for k, f in b.f.items() if f["surface"]["t"] == "plane" and max(abs(x - y) for x, y in zip(f["surface"]["n"], n)) < 1e-9)


def mesh_ok(b, seg=96):
    m = B.to_mesh(b, seg)
    r = V.check(m)
    assert r["class"] == "closed_solid" and r["ok"], r
    return r


class Primitives(unittest.TestCase):
    def test_each_primitive_is_a_valid_solid_with_exact_properties(self):
        pi = math.pi
        cases = (("box", B.box(10, 20, 30), 2, 0, 6000.0, 2 * (200 + 300 + 600)),
                 ("cylinder", B.cylinder(5, 10), 2, 0, pi * 250, 2 * pi * 25 + 2 * pi * 50),
                 ("cone", B.cone(5, 0, 12), 2, 0, pi * 25 * 12 / 3, pi * 25 + pi * 5 * 13),
                 ("frustum", B.cone(6, 3, 10), 2, 0, pi * 10 / 3 * (36 + 18 + 9), pi * (36 + 9) + pi * (6 + 3) * math.hypot(3, 10)),
                 ("sphere", B.sphere(7), 2, 0, 4 / 3 * pi * 343, 4 * pi * 49),
                 ("torus", B.torus(10, 3), 0, 1, 2 * pi ** 2 * 10 * 9, 4 * pi ** 2 * 30))
        for name, b, euler, genus, vol, area in cases:
            rep = B.validate(b)
            self.assertTrue(rep["ok"], (name, rep["errors"]))
            self.assertEqual((rep["euler"], rep["genus"], rep["shells"]), (euler, genus, 1), name)
            p = B.properties(b)
            self.assertAlmostEqual(p["volume"] / vol, 1.0, 10, name)
            self.assertAlmostEqual(p["area"] / area, 1.0, 10, name)

    def test_primitives(self):
        with self.subTest("the sampled mesh is closed and converges on the exact volume"):
            for b in (B.cylinder(5, 10), B.sphere(7), B.torus(10, 3), B.cone(5, 2, 9)):
                exact = B.properties(b)["volume"]
                coarse, fine = mesh_ok(b, 24)["volume"], mesh_ok(b, 96)["volume"]
                self.assertLess(coarse, exact)                                         # an inscribed solid is smaller
                self.assertGreater(fine, coarse)
                self.assertLess((exact - fine) / exact, 0.01)
        with self.subTest("bad sizes are refused"):
            for fn in (lambda: B.box(0, 1, 1), lambda: B.cylinder(-1, 2), lambda: B.cone(0, 0, 5), lambda: B.torus(2, 3), lambda: B.sphere(float("nan")), lambda: B.cone(1, 1, 0)):
                with self.assertRaises(ModellerError):
                    fn()

    def test_validation_catches_broken_solids(self):
        b = B.box(10, 10, 10)
        face = next(iter(b.f))
        del b.f[face]
        rep = B.validate(b)
        self.assertFalse(rep["ok"])
        self.assertTrue(any("used 1 time" in e for e in rep["errors"]))
        c = B.box(10, 10, 10)
        k = next(iter(c.f))
        c.f[k]["loops"][0] = [[e, -s] for e, s in c.f[k]["loops"][0][::-1]]                 # one face turned inside out
        self.assertTrue(any("same direction" in e or "counter-clockwise" in e for e in B.validate(c)["errors"]))
        d = B.box(10, 10, 10)
        v = next(iter(d.v))
        d.v[v] = [d.v[v][0] + 1.0, d.v[v][1], d.v[v][2]]                                    # a corner pulled off its faces
        self.assertTrue(any("not on the surface" in e for e in B.validate(d)["errors"]))


class Profiles(unittest.TestCase):
    def test_extrude_with_a_hole_and_with_arcs(self):
        sq = {"points": [[0, 0], [40, 0], [40, 30], [0, 30]]}
        tube = B.extrude(sq, [{"circle": {"center": [20, 15], "radius": 6}}], 10)
        rep = B.validate(tube)
        self.assertTrue(rep["ok"], rep["errors"])
        self.assertEqual(rep["genus"], 1)
        self.assertAlmostEqual(B.properties(tube)["volume"], 40 * 30 * 10 - math.pi * 36 * 10, 8)
        mesh_ok(tube)
        pts = [[10, 0], [30, 0], [40, 10], [40, 20], [30, 30], [10, 30], [0, 20], [0, 10]]
        arcs = {str(i): {"center": c, "ccw": True} for i, c in ((1, [30, 10]), (3, [30, 20]), (5, [10, 20]), (7, [10, 10]))}
        pad = B.extrude({"points": pts, "arcs": arcs}, None, 10)
        self.assertTrue(B.validate(pad)["ok"])
        self.assertAlmostEqual(B.properties(pad)["volume"], (40 * 30 - (4 - math.pi) * 100) * 10, 8)
        self.assertEqual(sum(1 for f in pad.f.values() if f["surface"]["t"] == "cylinder"), 4)
        mesh_ok(pad)

    def test_profiles(self):
        with self.subTest("a clockwise outline is accepted"):
            cw = B.extrude({"points": [[0, 0], [0, 30], [40, 30], [40, 0]]}, None, 5)
            self.assertTrue(B.validate(cw)["ok"])
            self.assertAlmostEqual(B.properties(cw)["volume"], 6000.0, 8)
        with self.subTest("profile refusals"):
            with self.assertRaises(ModellerError) as e:
                B.revolve({"points": [[-1, 0], [4, 0], [4, 5]]})
            self.assertIn("crosses the axis", str(e.exception))
            with self.assertRaises(ModellerError) as e:
                B.extrude({"points": [[0, 0], [10, 0], [10, 10]], "arcs": {"1": {"center": [0, 0], "ccw": True}}}, None, 5)
            self.assertIn("not a circular arc", str(e.exception))
            for bad in ({"points": [[0, 0], [1, 1]]}, {"points": [[0, 0], [0, 0], [1, 1]]}, {"points": [[0, "a"], [1, 1], [2, 0]]}, {"circle": {"center": [0, 0], "radius": 0}}, "nope"):
                with self.assertRaises(ModellerError):
                    B.extrude(bad, None, 5)
            with self.assertRaises(ModellerError):
                B.revolve({"circle": {"center": [5, 0], "radius": 2}})
            with self.assertRaises(ModellerError):
                B.revolve({"points": [[0, 0], [1, 0], [1, 1]]}, 400)

    def test_revolve_matches_pappus_and_hand_volumes(self):
        prof = {"points": [[0, 0], [10, 0], [10, 5], [4, 5], [4, 12], [0, 12]]}
        full = B.revolve(prof, 360)
        self.assertTrue(B.validate(full)["ok"])
        self.assertAlmostEqual(B.properties(full)["volume"], math.pi * (100 * 5 + 16 * 7), 8)
        quarter = B.revolve(prof, 90)
        self.assertTrue(B.validate(quarter)["ok"], B.validate(quarter)["errors"])
        self.assertAlmostEqual(B.properties(quarter)["volume"], math.pi * (100 * 5 + 16 * 7) / 4, 8)
        mesh_ok(full), mesh_ok(quarter)
        half_disc = B.revolve({"points": [[5, -3], [5, 3]], "arcs": {"0": {"center": [5, 0], "ccw": True}}}, 360)       # a torus-like ring, D-shaped section
        self.assertTrue(B.validate(half_disc)["ok"])
        pappus = 2 * math.pi * (5 + 4 * 3 / (3 * math.pi)) * (math.pi * 9 / 2)
        self.assertAlmostEqual(B.properties(half_disc)["volume"], pappus, 8)
        ball = B.revolve({"points": [[0, -7], [0, 7]], "arcs": {"0": {"center": [0, 0], "ccw": True}}}, 360)
        self.assertEqual(B.validate(ball)["euler"], 2)
        self.assertAlmostEqual(B.properties(ball)["volume"], 4 / 3 * math.pi * 343, 8)
        cone = B.revolve({"points": [[0, 0], [6, 0], [0, 9]]}, 360)
        self.assertAlmostEqual(B.properties(cone)["volume"], math.pi * 36 * 9 / 3, 8)


class Rounding(unittest.TestCase):
    def setUp(self):
        self.box = B.box(100, 60, 40)
        self.top, self.front = face_with(self.box, (0, 0, 1)), face_with(self.box, (0, -1, 0))
        self.edge = B.edges_between(self.box, [self.top, self.front])[0]

    def test_fillet_and_chamfer_remove_exactly_the_hand_calculated_volume(self):
        full = 100 * 60 * 40
        nb, rep = B.round_edge(self.box, self.edge, "fillet", 8)
        self.assertTrue(B.validate(nb)["ok"])
        self.assertAlmostEqual(B.properties(nb)["volume"], full - 100 * 64 * (1 - math.pi / 4), 8)
        self.assertEqual(sum(1 for f in nb.f.values() if f["surface"]["t"] == "cylinder"), 1)
        self.assertTrue(rep["convex"])
        mesh_ok(nb)
        nc, _ = B.round_edge(self.box, self.edge, "chamfer", 8)
        self.assertTrue(B.validate(nc)["ok"])
        self.assertAlmostEqual(B.properties(nc)["volume"], full - 100 * 32, 8)
        self.assertEqual(len(nc.f), 7)
        mesh_ok(nc)

    def test_a_fillet_is_tangent_to_both_faces(self):
        nb, _ = B.round_edge(self.box, self.edge, "fillet", 8)
        cyl = next(f for f in nb.f.values() if f["surface"]["t"] == "cylinder")
        s = cyl["surface"]
        top_z, front_y = 20.0, -30.0
        axis_pt = s["o"]
        self.assertAlmostEqual(axis_pt[2], top_z - 8, 9)                            # the axis sits one radius below the top face ...
        self.assertAlmostEqual(axis_pt[1], front_y + 8, 9)                          # ... and one radius behind the front face
        self.assertAlmostEqual(s["r"], 8.0, 12)

    def test_concave_edges_and_an_angle_that_is_not_ninety(self):
        ell = B.extrude({"points": [[0, 0], [60, 0], [60, 20], [20, 20], [20, 60], [0, 60]]}, None, 30)
        concave = next(e for e in B.edges_between(ell, list(ell.f)) if abs(ell.v[ell.e[e]["v"][0]][0] - 20) < 1e-9 and abs(ell.v[ell.e[e]["v"][0]][1] - 20) < 1e-9 and ell.e[e]["curve"]["t"] == "line" and abs(ell.v[ell.e[e]["v"][0]][2] - ell.v[ell.e[e]["v"][1]][2]) > 1)
        base = 30 * (60 * 20 + 20 * 40)
        self.assertAlmostEqual(B.properties(ell)["volume"], base, 8)
        out, rep = B.round_edge(ell, concave, "fillet", 5)
        self.assertFalse(rep["convex"])
        self.assertTrue(B.validate(out)["ok"], B.validate(out)["errors"])
        self.assertAlmostEqual(B.properties(out)["volume"], base + 30 * 25 * (1 - math.pi / 4), 8)      # a concave round ADDS material
        mesh_ok(out)
        tri = B.extrude({"points": [[0, 0], [40, 0], [0, 30]]}, None, 20)
        corner = next(e for e in tri.e if tri.e[e]["curve"]["t"] == "line" and abs(tri.v[tri.e[e]["v"][0]][2] - tri.v[tri.e[e]["v"][1]][2]) > 1 and abs(tri.v[tri.e[e]["v"][0]][0] - 40) < 1e-9)
        alpha = math.atan2(30, 40)                                                    # the corner at (40, 0): a 36.87 degree wedge
        out, rep = B.round_edge(tri, corner, "fillet", 3)
        self.assertAlmostEqual(math.degrees(alpha), rep["angle_degrees"], 6)
        self.assertAlmostEqual(rep["setback"], 3 / math.tan(alpha / 2), 9)
        removed = 20 * (3 * 3 / math.tan(alpha / 2) - 3 * 3 * (math.pi - alpha) / 2)    # r^2 (cot(a/2) - (pi - a)/2) times the length
        self.assertAlmostEqual(B.properties(out)["volume"], 20 * 600 - removed, 7)
        self.assertTrue(B.validate(out)["ok"])
        mesh_ok(out)

    def test_two_far_apart_edges_one_after_the_other(self):
        bottom = face_with(self.box, (0, 0, -1))
        e2 = B.edges_between(self.box, [bottom, face_with(self.box, (0, 1, 0))])[0]
        out, rep = B.round_edges(self.box, [self.edge, e2], "fillet", 6)
        self.assertEqual(len(rep), 2)
        self.assertAlmostEqual(B.properties(out)["volume"], 240000 - 2 * 100 * 36 * (1 - math.pi / 4), 7)
        self.assertTrue(B.validate(out)["ok"])
        mesh_ok(out)

    def test_refusals_say_why(self):
        cases = []
        cases.append((lambda: B.round_edge(self.box, self.edge, "fillet", 45), "too wide"))
        cases.append((lambda: B.round_edge(self.box, self.edge, "fillet", 0), "greater than zero"))
        cases.append((lambda: B.round_edge(self.box, self.edge, "melt", 1), "fillet or chamfer"))
        cases.append((lambda: B.round_edge(self.box, "E999", "fillet", 1), "no edge"))
        cyl = B.cylinder(10, 20)
        circle = next(k for k, e in cyl.e.items() if e["curve"]["t"] == "arc")
        cases.append((lambda: B.round_edge(cyl, circle, "fillet", 1), "curved"))
        seam = next(k for k, e in cyl.e.items() if e["curve"]["t"] == "line")
        cases.append((lambda: B.round_edge(cyl, seam, "fillet", 1), "between two different faces"))
        cases.append((lambda: B.edges_between(self.box, ["nope"]), "no such face"))
        cases.append((lambda: B.edges_between(self.box, [self.top]), "no edge lies between"))
        for fn, word in cases:
            with self.assertRaises(ModellerError) as e:
                fn()
            self.assertIn(word, str(e.exception))
        e1, e2 = B.edges_between(self.box, [self.top, self.front])[0], B.edges_between(self.box, [self.top, face_with(self.box, (1, 0, 0))])[0]
        once, _ = B.round_edge(self.box, e1, "fillet", 6)
        with self.assertRaises(ModellerError) as e:
            B.round_edge(once, e2, "fillet", 6)
        self.assertIn("corner blend", str(e.exception))                              # they meet at a corner, which this kernel cannot blend
        ramp = B.extrude({"points": [[0, 0], [40, 0], [0, 30]]}, None, 20)
        top = face_with(ramp, (0, 0, 1))
        wall = next(k for k, f in ramp.f.items() if f["surface"]["t"] == "plane" and abs(f["surface"]["n"][0] - 0.6) < 1e-9)
        with self.assertRaises(ModellerError) as e:
            B.round_edge(ramp, B.edges_between(ramp, [top, wall])[0], "fillet", 2)
        self.assertIn("not perpendicular", str(e.exception))                   # the end faces lean, so the round would end in an ellipse
        cone_edge = next(k for k, e in B.revolve({"points": [[0, 0], [10, 0], [6, 10], [0, 10]]}, 360).e.items())
        self.assertTrue(cone_edge)


class InTheModel(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))

    def make(self, **kw):
        return self.S.run("create_brep", kw)["result"]

    def test_create_each_way_and_the_report_agrees_with_the_kernel(self):
        box = self.make(shape="box", size={"width": 100, "depth": 60, "height": 40})
        self.assertEqual(self.S.state.reports[box["body"]]["class"], "closed_solid")
        self.assertAlmostEqual(self.S.state.reports[box["body"]]["volume"], 240000.0, 4)
        cyl = self.make(shape="cylinder", size={"radius": 50, "height": 100}, segments=96)
        info = self.S.run("brep_info", {"body": cyl["body"]})["result"]
        self.assertAlmostEqual(info["volume"], math.pi * 2500 * 100, 4)
        self.assertLess(self.S.state.reports[cyl["body"]]["volume"], info["volume"])                  # the mesh is inscribed; the B-rep number is the exact one
        ext = self.make(method="extrude", outline={"points": [[0, 0], [400, 0], [400, 300], [0, 300]]}, holes=[{"circle": {"center": [200, 150], "radius": 60}}], height=100)
        self.assertEqual(ext["genus"], 1)
        rev = self.make(method="revolve", profile={"points": [[0, 0], [100, 0], [100, 50], [40, 50], [40, 120], [0, 120]]}, angle=360)
        self.assertEqual(rev["genus"], 0)
        self.make(shape="sphere", size={"radius": 80}), self.make(shape="torus", size={"major": 100, "minor": 25}), self.make(shape="cone", size={"radius": 40, "radius_top": 10, "height": 90})

    def test_bad_requests_are_refused_and_leave_the_model_alone(self):
        before = json.dumps(self.S.model.d, sort_keys=True)
        for args in ({"shape": "teapot", "size": {}}, {"shape": "box", "size": {"width": 1}}, {"shape": "sphere", "size": {"radius": -4}}, {"method": "magic"}, {"method": "extrude", "outline": {"points": [[0, 0], [1, 1]]}, "height": 5},
                     {"shape": "sphere", "size": {"radius": 4}, "segments": 2}):
            with self.assertRaises(ModellerError, msg=str(args)):
                self.S.run("create_brep", args)
        self.assertEqual(json.dumps(self.S.model.d, sort_keys=True), before)

    def test_fillet_through_faces_then_undo_and_redo(self):
        r = self.make(shape="box", size={"width": 100, "depth": 60, "height": 40})
        b = r["body"]
        mesh = self.S.state.bodies[b].mesh
        top = next(f for f in mesh.f if mesh.face_normal(f)[2] > 0.99)
        front = next(f for f in mesh.f if mesh.face_normal(f)[1] < -0.99)
        out = self.S.run("brep_fillet", {"body": b, "faces": [top, front], "size": 8})["result"]
        self.assertEqual(out["rounded"], 1)
        exact = self.S.run("brep_info", {"body": b})["result"]["volume"]
        self.assertAlmostEqual(exact, 240000 - 100 * 64 * (1 - math.pi / 4), 5)
        self.assertEqual(self.S.state.reports[b]["class"], "closed_solid")
        faces_after = len(self.S.state.bodies[b].mesh.f)
        self.S.undo_one()
        self.assertLess(len(self.S.state.bodies[b].mesh.f), faces_after)
        self.assertAlmostEqual(self.S.run("brep_info", {"body": b})["result"]["volume"], 240000.0, 6)
        self.S.redo_one()
        self.assertAlmostEqual(self.S.run("brep_info", {"body": b})["result"]["volume"], exact, 6)

    def test_chamfer_by_edge_id_and_refusals_leave_the_model_alone(self):
        r = self.make(shape="box", size={"width": 100, "depth": 60, "height": 40})
        b = r["body"]
        info = self.S.run("brep_info", {"body": b})["result"]
        e = info["edges"][0]["id"]
        before = json.dumps(self.S.model.d, sort_keys=True)
        for args in ({"size": 65, "edges": [e]}, {"size": 5}, {"size": 5, "edges": ["E999"]}, {"size": -1, "edges": [e]}, {"size": 5, "faces": ["nope"]}):
            with self.assertRaises(ModellerError, msg=str(args)):
                self.S.run("brep_chamfer", {"body": b, **args})
        self.assertEqual(json.dumps(self.S.model.d, sort_keys=True), before)
        self.S.run("brep_chamfer", {"body": b, "edges": [e], "size": 5})
        self.assertAlmostEqual(self.S.run("brep_info", {"body": b})["result"]["volume"], 240000 - 12.5 * [x for x in info["edges"] if x["id"] == e][0]["length"], 5)

    def test_only_a_brep_body_can_be_rounded_and_the_model_round_trips(self):
        o = self.S.run("create_primitive", {"kind": "box", "args": {"width": 10, "depth": 10, "height": 10}})["result"]
        with self.assertRaises(ModellerError) as e:
            self.S.run("brep_fillet", {"body": o["body"], "edges": ["E1"], "size": 1})
        self.assertIn("not a B-rep solid", str(e.exception))
        r = self.make(shape="torus", size={"major": 100, "minor": 25})
        again = Session(Model.from_dict(json.loads(json.dumps(self.S.model.d))))
        self.assertEqual(again.state.bodies[r["body"]].mesh.to_dict(), self.S.state.bodies[r["body"]].mesh.to_dict())
        self.S.run("convert_to_mesh", {"body": r["body"]})
        self.assertEqual(self.S.model.body(r["body"])["base"]["kind"], "mesh")

    def test_sampling_is_a_dimension_and_modifiers_work_on_the_sampled_solid(self):
        r = self.make(shape="sphere", size={"radius": 100}, segments=16)
        coarse = len(self.S.state.bodies[r["body"]].mesh.f)
        self.S.run("set_dimension", {"body": r["body"], "name": "segments", "value": 48})
        self.assertGreater(len(self.S.state.bodies[r["body"]].mesh.f), coarse)
        with self.assertRaises(ModellerError) as e:                                                                              # a mesh-level chamfer applies to the sampled solid; a sphere has no sharp edge
            self.S.run("add_modifier", {"body": r["body"], "kind": "chamfer", "args": {"width": 1, "angle": 100}})
        self.assertIn("no edge", str(e.exception))
        box = self.make(shape="box", size={"width": 100, "depth": 100, "height": 100})
        self.S.run("add_modifier", {"body": box["body"], "kind": "chamfer", "args": {"width": 10, "angle": 30}})
        self.assertEqual(self.S.state.reports[box["body"]]["class"], "closed_solid")                                              # modifiers run on the sampled B-rep


if __name__ == "__main__":
    unittest.main()
