"""NURBS: exact where the mathematics is exact (circles, spheres, tori, interpolation, knot insertion), approximate and said so where it is sampled."""
from __future__ import annotations

import json
import math
import random
import unittest

from ..modeller import geom as G
from ..modeller import nurbs as N
from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session


def area(mesh) -> float:
    total = 0.0
    for fid in mesh.f:
        loop = [mesh.v[v] for v in mesh.f[fid]]
        n = G.newell(loop)
        total += 0.5 * G.length(n)
    return total


class Basis(unittest.TestCase):
    def test_basis(self):
        with self.subTest("partition of unity and derivative"):
            U = [0, 0, 0, 0, 0.3, 0.7, 1, 1, 1, 1]
            for u in (0.0, 0.1, 0.3, 0.5, 0.7, 0.99, 1.0):
                span = N.find_span(6, 3, u, U)
                Nb, D = N.basis_and_derivative(span, u, 3, U)
                self.assertAlmostEqual(sum(Nb), 1.0, 12)
                self.assertAlmostEqual(sum(D), 0.0, 9)
                h = 1e-6
                if 0.0 < u < 1.0 and abs(u - 0.3) > 1e-3 and abs(u - 0.7) > 1e-3:
                    sp2 = N.find_span(6, 3, u + h, U)
                    n2 = N.basis(sp2, u + h, 3, U)
                    if sp2 == span:
                        for k in range(4):
                            self.assertAlmostEqual((n2[k] - Nb[k]) / h, D[k], 4)
        with self.subTest("bad knots are refused with a reason"):
            pts = [(0, 0, 0), (1, 1, 0), (2, 0, 0), (3, 1, 0)]
            for knots, word in (([0, 0, 0, 1, 1], "need 7 knots"), ([0, 0, 1, 0.5, 1, 1, 1], "must not decrease"), ([0, 0.1, 0.2, 0.3, 0.4, 0.5, 1], "clamped"),
                                ([0, 0, 0, 0, 1, 1, 1], "clamped")):
                with self.assertRaises(ModellerError) as c:
                    N.Curve(2, knots, pts)
                self.assertIn(word, str(c.exception))
            with self.assertRaises(ModellerError):
                N.Curve(0, [0, 1], pts[:1])
            with self.assertRaises(ModellerError) as c:
                N.Curve(2, [0, 0, 0, 0.5, 1, 1, 1][:7], pts, [1, 1, 0, 1])
            self.assertIn("greater than zero", str(c.exception))
            with self.assertRaises(ModellerError):
                N.Curve(2, [0, 0, 0, 0.5, 1, 1, 1], [(0, 0, 0), (1, float("nan"), 0), (2, 0, 0), (3, 1, 0)])


class Curves(unittest.TestCase):
    def test_curves(self):
        with self.subTest("arcs are exact circles"):
            for start, end in ((0, 90), (0, 180), (30, 300), (0, 360), (45, 100)):
                c = N.arc((1, 2, 3), (1, 0, 0), (0, 0, 1), 7.5, start, end)
                for u, p in c.sample(12):
                    self.assertAlmostEqual(G.length(G.sub(p, (1, 2, 3))), 7.5, 10)
                    t = c.tangent(u)
                    self.assertAlmostEqual(G.dot(t, G.sub(p, (1, 2, 3))), 0.0, 6)                        # the tangent of a circle is perpendicular to the radius
                self.assertAlmostEqual(c.length(256), 7.5 * math.radians(end - start), delta=1e-3)       # a polyline of 256 chords per span is a little short of the arc
                a0 = math.radians(start)
                p0 = c.point(c.domain[0])
                self.assertAlmostEqual(p0[0], 1 + 7.5 * math.cos(a0), 10)
                self.assertAlmostEqual(p0[2], 3 + 7.5 * math.sin(a0), 10)
        with self.subTest("knot insertion does not change the curve"):
            rnd = random.Random(7)
            pts = [(rnd.uniform(-5, 5), rnd.uniform(-5, 5), rnd.uniform(-5, 5)) for _ in range(7)]
            w = [rnd.uniform(0.5, 2.0) for _ in pts]
            c = N.Curve(3, N.uniform_knots(3, 7), pts, w)
            d = c.inserted(0.3).inserted(0.6, 2).inserted(0.3)
            self.assertEqual(len(d.points), 7 + 4)
            for k in range(41):
                u = k / 40
                a, b = c.point(u), d.point(u)
                self.assertLess(G.length(G.sub(a, b)), 1e-10)
        with self.subTest("insertion refuses a knot that is already full"):
            c = N.Curve(2, N.uniform_knots(2, 5), [(i, i % 2, 0) for i in range(5)])
            c = c.inserted(0.5).inserted(0.5)
            with self.assertRaises(ModellerError) as e:
                c.inserted(0.5)
            self.assertIn("repeats", str(e.exception))
            with self.assertRaises(ModellerError):
                c.inserted(1.0)
        with self.subTest("interpolation passes through the points"):
            pts = [(0, 0, 0), (1, 2, 0), (3, 3, 1), (4, 1, 2), (6, 0, 2), (7, 2, 3)]
            c = N.interpolate_curve(pts, 3)
            t = N.parametrize(pts)
            for u, p in zip(t, pts):
                self.assertLess(G.length(G.sub(c.point(u), p)), 1e-9)
            with self.assertRaises(ModellerError):
                N.interpolate_curve([(0, 0, 0), (0, 0, 0), (1, 1, 1)])


class Surfaces(unittest.TestCase):
    def test_surfaces(self):
        with self.subTest("sphere points lie on the sphere and normals point out"):
            s = N.primitive("sphere", {"radius": 25})
            for i in range(0, 21):
                for j in range(0, 21):
                    u, v = i / 20, j / 20
                    p = s.point(u, v)
                    self.assertAlmostEqual(G.length(p), 25.0, 9)
                    n = s.normal(u, v)
                    if n is not None:
                        self.assertGreater(G.dot(n, G.unit(p)), 0.999999)
            self.assertIsNone(s.normal(0.5, 0.0))                                      # a pole: refused, not guessed
        with self.subTest("torus volume and area"):
            R, r = 10.0, 2.0
            m = N.tessellate(N.primitive("torus", {"major": R, "minor": r}), 96, 48)
            self.assertEqual(len(m.v) - len(m.edges()) + len(m.f), 0)                  # genus 1
            self.assertAlmostEqual(m.signed_volume() / (2 * math.pi ** 2 * R * r * r), 1.0, delta=0.01)
            self.assertAlmostEqual(area(m) / (4 * math.pi ** 2 * R * r), 1.0, delta=0.01)
        with self.subTest("cylinder and cone sides"):
            m = N.tessellate(N.primitive("cylinder", {"radius": 3, "height": 10}), 96, 2)
            self.assertAlmostEqual(area(m) / (2 * math.pi * 3 * 10), 1.0, delta=0.002)
            cone = N.tessellate(N.primitive("cone", {"radius": 3, "radius_top": 0, "height": 8}), 96, 4)
            slant = math.hypot(3, 8)
            self.assertAlmostEqual(area(cone) / (math.pi * 3 * slant), 1.0, delta=0.002)
            self.assertEqual(sum(1 for f in cone.edges().values() if len(f) == 1), 96)  # open only along the base circle
        with self.subTest("extrude an arc is a cylinder wall"):
            wall = N.extrude(N.arc((0, 0, 0), (1, 0, 0), (0, 1, 0), 5, 0, 360), (0, 0, 20))
            for u in (0.0, 0.4, 1.0):
                for v in (0.0, 0.3, 0.9):
                    p = wall.point(u, v)
                    self.assertAlmostEqual(math.hypot(p[0], p[1]), 5.0, 9)
                    self.assertAlmostEqual(p[2], 20 * u, 9)
        with self.subTest("interpolated surface passes through every grid point"):
            grid = [[(i * 10, j * 10, 3 * math.sin(i) + 2 * math.cos(j)) for j in range(5)] for i in range(4)]
            s = N.interpolate_surface(grid, 3, 3)
            us, vs = N.grid_parameters([[tuple(p) for p in r] for r in grid])
            for i in range(4):
                for j in range(5):
                    self.assertLess(G.length(G.sub(s.point(us[i], vs[j]), grid[i][j])), 1e-7)
            self.assertEqual((s.nu, s.nv), (4, 5))
        with self.subTest("refinement keeps the shape"):
            s = N.primitive("torus", {"major": 10, "minor": 2})
            r = s.refined("u", [0.1, 0.9]).refined("v", [0.2, 0.6, 0.8])
            self.assertEqual((r.nu, r.nv), (s.nu + 2, s.nv + 3))
            for i in range(11):
                for j in range(11):
                    self.assertLess(G.length(G.sub(s.point(i / 10, j / 10), r.point(i / 10, j / 10))), 1e-9)
        with self.subTest("skin joins compatible curves and refuses the rest"):
            a = N.arc((0, 0, 0), (1, 0, 0), (0, 1, 0), 5, 0, 360)
            b = N.arc((0, 0, 10), (1, 0, 0), (0, 1, 0), 3, 0, 360)
            c = N.arc((0, 0, 20), (1, 0, 0), (0, 1, 0), 5, 0, 360)
            s = N.skin([a, b, c], 2)
            for v in (0.0, 0.5, 1.0):
                r = math.hypot(*s.point(0.25, v)[:2])
                self.assertGreater(r, 2.9)
            self.assertLess(G.length(G.sub(s.point(0.0, 0.0), a.point(0.0))), 1e-9)
            self.assertLess(G.length(G.sub(s.point(0.7, 1.0), c.point(0.7))), 1e-9)
            d = N.arc((0, 0, 30), (1, 0, 0), (0, 1, 0), 5, 0, 90)
            with self.assertRaises(ModellerError) as e:
                N.skin([a, d])
            self.assertIn("does not match", str(e.exception))

    def test_the_sampled_sphere_is_closed_and_converges_on_the_volume(self):
        exact = 4 / 3 * math.pi * 1000
        last = None
        for n in (12, 24, 48):
            m = N.tessellate(N.primitive("sphere", {"radius": 10}), n, n)
            self.assertTrue(all(len(f) == 2 for f in m.edges().values()))
            self.assertEqual(len(m.v) - len(m.edges()) + len(m.f), 2)
            vol = m.signed_volume()
            self.assertGreater(vol, 0)
            self.assertLess(vol, exact)                                            # an inscribed solid is always smaller
            if last is not None:
                self.assertGreater(vol, last)
            last = vol
            self.assertLess(N.max_deviation_from_sphere(m, (0, 0, 0), 10), 1e-9)   # every vertex is exactly on the sphere
        self.assertLess((exact - last) / exact, 0.01)

    def test_refusals(self):
        flat = [[(i, j, 0) for j in range(3)] for i in range(3)]
        with self.assertRaises(ModellerError):
            N.Surface.from_dict({"points": flat[:1]})
        with self.assertRaises(ModellerError):
            N.Surface.from_dict({"points": flat, "degree_u": 3})
        with self.assertRaises(ModellerError):
            N.Surface.from_dict({"points": flat, "weights": [[1, 1, 1], [1, 0, 1], [1, 1, 1]]})
        with self.assertRaises(ModellerError):
            N.tessellate(N.Surface.from_dict({"points": flat, "degree_u": 2, "degree_v": 2}), 1, 24)
        with self.assertRaises(ModellerError):
            N.primitive("sphere", {"radius": -1})
        with self.assertRaises(ModellerError):
            N.primitive("torus", {"major": 2, "minor": 3})
        with self.assertRaises(ModellerError):
            N.primitive("teapot", {})


class InTheModel(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))

    def make(self, **kw):
        return self.S.run("create_nurbs", kw)["result"]

    def test_every_method_makes_a_valid_body(self):
        sphere = self.make(method="primitive", shape="sphere", size={"radius": 100})
        self.assertEqual(self.S.state.reports[sphere["body"]]["class"], "closed_solid")
        rev = self.make(method="revolve", curve={"through": [[40, 0, 0], [60, 0, 30], [30, 0, 60], [50, 0, 100]], "degree": 3}, axis_dir=[0, 0, 1])
        self.assertGreater(len(self.S.state.bodies[rev["body"]].mesh.f), 0)
        self.assertEqual(self.S.state.reports[rev["body"]]["open_edges"] > 0, True)                  # a revolved open curve is a surface, not a solid
        ext = self.make(method="extrude", curve={"arc": {"radius": 50, "start": 0, "end": 180}}, direction=[0, 0, 80])
        self.assertGreater(len(self.S.state.bodies[ext["body"]].mesh.f), 0)
        itp = self.make(method="interpolate", grid=[[[i * 50, j * 50, (i - j) * 10] for j in range(4)] for i in range(4)])
        self.assertEqual(itp["control_points"], [4, 4])
        net = self.make(method="control_net", surface={"degree_u": 1, "degree_v": 1, "points": [[[0, 0, 0], [100, 0, 0]], [[0, 100, 0], [100, 100, 20]]]})
        self.assertEqual(net["degree"], [1, 1])
        skin = self.make(method="skin", curves=[{"arc": {"radius": 50, "z": 0}}, {"arc": {"radius": 30, "center": [0, 0, 80]}}], degree_v=1)
        self.assertEqual(skin["degree"][1], 1)

    def test_bad_requests_are_refused_and_leave_the_model_alone(self):
        before = json.dumps(self.S.model.d, sort_keys=True)
        for args in ({"method": "teleport"}, {"method": "primitive", "shape": "sphere", "size": {"radius": 0}}, {"method": "primitive", "shape": "sphere", "size": {"radius": 5}, "u_samples": 1},
                     {"method": "interpolate", "grid": [[[0, 0, 0]]]}, {"method": "revolve", "curve": {"points": [[1, 0, 0]]}}, {"method": "skin", "curves": [{"through": [[0, 0, 0], [1, 1, 0], [2, 0, 0]]}]}):
            with self.assertRaises(ModellerError, msg=str(args)):
                self.S.run("create_nurbs", args)
        self.assertEqual(json.dumps(self.S.model.d, sort_keys=True), before)

    def test_edit_changes_the_mesh_and_undo_restores_it(self):
        r = self.make(method="control_net", surface={"degree_u": 2, "degree_v": 2, "points": [[[i * 50, j * 50, 0] for j in range(3)] for i in range(3)]}, u_samples=8, v_samples=8)
        b = r["body"]
        flat = max(p[2] for p in self.S.state.bodies[b].mesh.v.values())
        self.S.run("nurbs_edit", {"body": b, "points": [{"i": 1, "j": 1, "point": [50, 50, 80]}]})
        raised = max(p[2] for p in self.S.state.bodies[b].mesh.v.values())
        self.assertEqual(flat, 0.0)
        self.assertAlmostEqual(raised, 20.0, 6)                                    # the middle of a biquadratic Bezier patch has weight 1/2 x 1/2 on its middle control point
        self.S.undo_one()
        self.assertEqual(max(p[2] for p in self.S.state.bodies[b].mesh.v.values()), 0.0)
        for bad in ({"points": [{"i": 9, "j": 0, "point": [0, 0, 0]}]}, {"points": [{"i": 0, "j": 0, "weight": -1}]}, {"points": []}):
            with self.assertRaises(ModellerError):
                self.S.run("nurbs_edit", {"body": b, **bad})

    def test_a_weight_that_folds_the_surface_is_refused(self):
        r = self.make(method="primitive", shape="sphere", size={"radius": 100})
        with self.assertRaises(ModellerError) as e:
            self.S.run("nurbs_edit", {"body": r["body"], "points": [{"i": 0, "j": 2, "weight": 2.0}]})
        self.assertIn("invalid", str(e.exception))

    def test_refine_keeps_the_mesh_shape_but_adds_control_points(self):
        r = self.make(method="primitive", shape="torus", size={"major": 100, "minor": 20}, u_samples=32, v_samples=16)
        b = r["body"]
        vol = self.S.state.reports[b]["volume"]
        out = self.S.run("nurbs_refine", {"body": b, "direction": "u", "knots": [0.1, 0.35]})["result"]
        self.assertEqual(out["control_points"][0], r["control_points"][0] + 2)
        self.assertAlmostEqual(self.S.state.reports[b]["volume"] / vol, 1.0, delta=0.01)       # sampling positions shift a little with the knots, the surface does not
        with self.assertRaises(ModellerError):
            self.S.run("nurbs_refine", {"body": b, "direction": "w", "knots": [0.5]})
        with self.assertRaises(ModellerError):
            self.S.run("nurbs_refine", {"body": b, "direction": "u", "knots": [1.5]})

    def test_evaluate_matches_the_sampled_mesh(self):
        r = self.make(method="primitive", shape="sphere", size={"radius": 100}, u_samples=16, v_samples=16)
        e = self.S.run("nurbs_evaluate", {"body": r["body"], "u": 0.25, "v": 0.5})["result"]
        self.assertAlmostEqual(G.length(e["point"]), 100.0, 7)
        mesh = self.S.state.bodies[r["body"]].mesh
        self.assertTrue(any(G.length(G.sub(p, e["point"])) < 1e-6 for p in mesh.v.values()))          # 0.25 and 0.5 are sample parameters of a 16 x 16 sampling
        with self.assertRaises(ModellerError):
            self.S.run("nurbs_evaluate", {"body": r["body"], "u": 2.0, "v": 0.5})
        self.assertIsNone(self.S.run("nurbs_evaluate", {"body": r["body"], "u": 0.5, "v": 0.0})["result"]["normal"])

    def test_only_a_nurbs_body_can_be_edited_as_one(self):
        o = self.S.run("create_primitive", {"kind": "box", "args": {"width": 10, "depth": 10, "height": 10}})["result"]
        for name, extra in (("nurbs_edit", {"points": [{"i": 0, "j": 0, "point": [0, 0, 0]}]}), ("nurbs_refine", {"direction": "u", "knots": [0.5]}), ("nurbs_evaluate", {})):
            with self.assertRaises(ModellerError) as e:
                self.S.run(name, {"body": o["body"], **extra})
            self.assertIn("not a NURBS surface", str(e.exception))

    def test_sampling_is_a_dimension_and_the_model_round_trips_through_json(self):
        r = self.make(method="primitive", shape="sphere", size={"radius": 100}, u_samples=8, v_samples=8)
        coarse = len(self.S.state.bodies[r["body"]].mesh.f)
        self.S.run("set_dimension", {"body": r["body"], "name": "u_samples", "value": 16})
        self.S.run("set_dimension", {"body": r["body"], "name": "v_samples", "value": 16})
        self.assertGreater(len(self.S.state.bodies[r["body"]].mesh.f), coarse)
        again = Session(Model.from_dict(json.loads(json.dumps(self.S.model.d))))
        self.assertEqual(again.state.bodies[r["body"]].mesh.to_dict(), self.S.state.bodies[r["body"]].mesh.to_dict())

    def test_it_is_not_exact_and_says_so_and_converts_to_a_mesh(self):
        r = self.make(method="primitive", shape="sphere", size={"radius": 100})
        self.assertFalse(self.S.state.reports[r["body"]].get("exact", False))
        self.S.run("convert_to_mesh", {"body": r["body"]})
        self.assertEqual(self.S.model.body(r["body"])["base"]["kind"], "mesh")

    def test_determinism(self):
        a = self.make(method="primitive", shape="torus", size={"major": 100, "minor": 20})
        S2 = Session(Model("T", "mm"))
        b = S2.run("create_nurbs", {"method": "primitive", "shape": "torus", "size": {"major": 100, "minor": 20}})["result"]
        self.assertEqual(self.S.state.bodies[a["body"]].mesh.to_dict(), S2.state.bodies[b["body"]].mesh.to_dict())


if __name__ == "__main__":
    unittest.main()
