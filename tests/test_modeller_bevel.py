"""Chamfer, bevel and fillet: exact where the shape allows a hand calculation, closed and valid everywhere, and refused (not folded) when too wide."""
from __future__ import annotations

import math
import unittest

from ..modeller import bevel as BV
from ..modeller import geom as G
from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session

L = 1000.0


def closed(mesh) -> bool:
    return all(len(f) == 2 for f in mesh.edges().values())


def euler(mesh) -> int:
    return len(mesh.v) - len(mesh.edges()) + len(mesh.f)


def cube():
    return G.box(L, L, L)


def vertical_edges(mesh):
    out = []
    for e in mesh.edges():
        a, b = G.split_edge_id(e)
        pa, pb = mesh.v[a], mesh.v[b]
        if abs(pa[0] - pb[0]) < 1e-9 and abs(pa[1] - pb[1]) < 1e-9 and abs(pa[2] - pb[2]) > 1e-9:
            out.append(e)
    return out


class Chamfer(unittest.TestCase):
    def test_chamfer(self):
        with self.subTest("every edge of a cube matches the hand calculation"):
            w = 100.0
            out, rep = BV.bevel(cube(), mode="chamfer", size=w, angle=30)
            self.assertTrue(closed(out))
            self.assertEqual(euler(out), 2)
            self.assertEqual((len(out.v), len(out.f)), (24, 26))                      # 6 trimmed faces + 12 strips + 8 corner triangles
            # 12 prisms of length L - 2w, and at each corner the cube [0,w]^3 loses 3/4 w^3 where three chamfer planes meet, plus 1/12 w^3 for the flat corner triangle
            expected = L ** 3 - 12 * (w * w / 2) * (L - 2 * w) - 8 * (w ** 3 * 0.75 + w ** 3 / 12)
            self.assertAlmostEqual(out.signed_volume(), expected, delta=1e-3)
            self.assertEqual(rep["beveled"], 12)
        with self.subTest("a single edge removes exactly a prism even at its ends"):
            w = 120.0
            m = cube()
            edge = vertical_edges(m)[0]
            out, rep = BV.bevel(m, mode="chamfer", size=w, edges=[edge])
            self.assertTrue(closed(out))
            self.assertAlmostEqual(out.signed_volume(), L ** 3 - (w * w / 2) * L, delta=1e-4)
            self.assertEqual(rep["beveled"], 1)
            self.assertEqual(len(out.f), 7)                                            # the strip is the only new face: the end faces are simply trimmed
            for fid in rep["faces"]:
                self.assertIn(fid, out.f)                                              # every original face keeps its id
        with self.subTest("widths are measured along the faces"):
            m = cube()
            edge = vertical_edges(m)[0]
            out, rep = BV.bevel(m, mode="chamfer", size=100, edges=[edge])
            a, b = G.split_edge_id(edge)
            strip = next(f for f in out.f if f.startswith("bv:"))
            xs = sorted(round(out.v[i][0], 6) for i in out.f[strip])
            ys = sorted(round(out.v[i][1], 6) for i in out.f[strip])
            corner = (min(m.v[a][0], m.v[b][0]), min(m.v[a][1], m.v[b][1]))
            self.assertTrue(xs[-1] - xs[0] in (100.0, 0.0) and ys[-1] - ys[0] in (100.0, 0.0))
            self.assertAlmostEqual(math.hypot(xs[-1] - xs[0], ys[-1] - ys[0]), 100 * math.sqrt(2), 6)   # the cut across the edge is the hypotenuse of two legs of 100
        with self.subTest("two edges meeting at a corner and a corner where only one edge is cut"):
            m = cube()
            es = vertical_edges(m)
            # two edges of one face share no vertex, so pick two edges that do: a vertical edge and a horizontal one at its top
            v = G.split_edge_id(es[0])[1]
            horiz = next(e for e in m.edges() if v in G.split_edge_id(e) and e not in es)
            out, _ = BV.bevel(m, mode="chamfer", size=100, edges=[es[0], horiz])
            self.assertTrue(closed(out))
            self.assertEqual(euler(out), 2)
            self.assertLess(out.signed_volume(), L ** 3)
            self.assertGreater(out.signed_volume(), L ** 3 - 2 * 5000 * L)


class Fillet(unittest.TestCase):
    def test_a_rounded_cube_is_close_to_the_exact_one_and_every_arc_is_tangent_and_on_radius(self):
        r, n = 100.0, 6
        out, rep = BV.bevel(cube(), mode="fillet", size=r, segments=n, angle=30)
        self.assertTrue(closed(out))
        self.assertEqual(euler(out), 2)
        a = L - 2 * r
        exact = a ** 3 + 6 * a * a * r + 3 * math.pi * a * r * r + 4 / 3 * math.pi * r ** 3            # the Minkowski sum of a cube and a ball
        v = out.signed_volume()
        self.assertLess(v, exact)                                                # arcs are inscribed polygons, so the solid is slightly smaller
        self.assertGreater(v, exact * 0.998)
        # every vertex of the arc at the end of the edge along z through (0, 0) lies on the circle about (r, r) of radius r, at height r
        lo = cube().bounds()[0]                                                    # the box is centred on the origin
        arc = [(p[0] - lo[0], p[1] - lo[1]) for p in out.v.values() if abs(p[2] - lo[2] - r) < 1e-6 and 1e-6 < p[0] - lo[0] < r - 1e-6 and 1e-6 < p[1] - lo[1] < r - 1e-6]
        self.assertEqual(len(arc), n - 1)
        for x, y in arc:
            self.assertAlmostEqual(math.hypot(x - r, y - r), r, 6)

    def test_fillet_edge(self):
        with self.subTest("one filleted edge removes exactly the inscribed arc area times its length"):
            r, n = 80.0, 8
            m = cube()
            out, _ = BV.bevel(m, mode="fillet", size=r, segments=n, edges=[vertical_edges(m)[0]])
            removed = r * r - (n / 2) * r * r * math.sin(math.pi / (2 * n))
            self.assertTrue(closed(out))
            self.assertAlmostEqual(out.signed_volume(), L ** 3 - removed * L, delta=1e-3)
        with self.subTest("the fillet radius is the radius on an edge that is not a right angle"):
            # a regular hexagonal prism: interior angle 120 degrees. Tangent length is r / tan(60 deg) and the area lost per edge is r^2 (cot(60) - n/2 sin(60 deg / n)).
            R, H, r, n = 500.0, 1000.0, 60.0, 5
            m = G.build_primitive("cylinder", {"radius": R, "height": H, "segments": 6, "height_segments": 1})
            es = vertical_edges(m)
            self.assertEqual(len(es), 6)
            out, rep = BV.bevel(m, mode="fillet", size=r, segments=n, edges=es)
            theta = math.radians(120.0)
            lost = r * r * (1 / math.tan(theta / 2) - (n / 2) * math.sin((math.pi - theta) / n))
            hexagon = 3 * math.sqrt(3) / 2 * R * R
            self.assertTrue(closed(out))
            self.assertAlmostEqual(out.signed_volume(), H * (hexagon - 6 * lost), delta=1e-2)
            self.assertAlmostEqual(rep["widths"][0], r / math.tan(theta / 2), 6)

    def test_a_concave_edge_gets_a_cove_that_adds_material(self):
        # an L-shaped prism: its inner vertical edge is concave
        H, r, n = 600.0, 100.0, 6
        pts = [(0, 0), (2000, 0), (2000, 1000), (1000, 1000), (1000, 2000), (0, 2000)]
        m = G.PolyMesh()
        for i, (x, y) in enumerate(pts):
            m.vertex("b%d" % i, (x, y, 0.0))
            m.vertex("t%d" % i, (x, y, H))
        m.face("bot", ["b%d" % i for i in reversed(range(6))])
        m.face("top", ["t%d" % i for i in range(6)])
        for i in range(6):
            j = (i + 1) % 6
            m.face("s%d" % i, ["b%d" % i, "b%d" % j, "t%d" % j, "t%d" % i])
        v0 = m.signed_volume()
        self.assertAlmostEqual(v0, 3_000_000 * H, delta=1e-3)
        inner = G.edge_id("b3", "t3")
        out, _ = BV.bevel(m, mode="fillet", size=r, segments=n, edges=[inner])
        added = r * r * (1.0 - (n / 2) * math.sin(math.pi / (2 * n)))
        self.assertTrue(closed(out))
        self.assertAlmostEqual(out.signed_volume(), v0 + added * H, delta=1e-3)


class AnyTopology(unittest.TestCase):
    def test_an_icosahedron_with_five_edges_at_every_corner(self):
        m = G.polyhedron("icosahedron", 1000.0)
        edge_len = G.length(G.sub(m.v[next(iter(m.v))], m.v[next(iter(m.v))]))
        e0 = next(iter(m.edges()))
        a, b = G.split_edge_id(e0)
        edge_len = G.length(G.sub(m.v[a], m.v[b]))
        out, rep = BV.bevel(m, mode="chamfer", size=0.08 * edge_len, angle=10)
        self.assertTrue(closed(out))
        self.assertEqual(euler(out), 2)
        self.assertEqual(rep["beveled"], 30)
        self.assertEqual(rep["patches"], 12)
        self.assertLess(out.signed_volume(), m.signed_volume())
        self.assertGreater(out.signed_volume(), 0.9 * m.signed_volume())
        for f in out.f:
            self.assertGreater(G.length(G.newell(out.points(out.f[f]))), 0.0)

    def test_any_topology(self):
        with self.subTest("a fillet on the same mesh has curved corners and stays closed"):
            m = G.polyhedron("icosahedron", 1000.0)
            a, b = G.split_edge_id(next(iter(m.edges())))
            edge_len = G.length(G.sub(m.v[a], m.v[b]))
            out, rep = BV.bevel(m, mode="fillet", size=0.05 * edge_len, segments=4, angle=10)
            self.assertTrue(closed(out))
            self.assertEqual(euler(out), 2)
            self.assertTrue(any(v.endswith("@apex") for v in out.v), "the rounded corners have an apex")
        with self.subTest("faces restrict the edges"):
            m = cube()
            top = max(m.f, key=lambda f: m.face_center(f)[2])
            out, rep = BV.bevel(m, mode="chamfer", size=100, faces=[top], angle=30)
            self.assertEqual(rep["beveled"], 4)
            self.assertTrue(closed(out))
            # four edges of the top face: four prisms of length L - 100 (each end is trimmed by the neighbouring cut), the same prism-and-corner arithmetic as the full cube
            self.assertLess(out.signed_volume(), L ** 3 - 4 * 5000 * (L - 2 * 100))
            self.assertGreater(out.signed_volume(), L ** 3 - 4 * 5000 * L)
        with self.subTest("the same input gives the same result"):
            a, _ = BV.bevel(cube(), mode="fillet", size=90, segments=5, angle=30)
            b, _ = BV.bevel(cube(), mode="fillet", size=90, segments=5, angle=30)
            self.assertEqual(a.to_dict(), b.to_dict())

    def test_flat_edges_between_coplanar_faces_are_left_alone(self):
        m = G.box(L, L, L, 3, 3, 3)                                                # 54 faces, the edges inside each side are flat
        out, rep = BV.bevel(m, mode="chamfer", size=50, angle=30)
        self.assertTrue(closed(out))
        self.assertEqual(rep["beveled"], 12 * 3)                                  # the 12 cube edges, each of three segments
        self.assertGreater(rep["skipped"]["flat"], 0)


class Refusals(unittest.TestCase):
    def test_refusals(self):
        with self.subTest("a bevel too wide for the shape is refused naming where"):
            with self.assertRaises(ModellerError) as cm:
                BV.bevel(cube(), mode="chamfer", size=600, angle=30)
            self.assertIn("too wide", str(cm.exception))
            with self.assertRaises(ModellerError):
                BV.bevel(cube(), mode="fillet", size=700, segments=4, angle=30)
        with self.subTest("bad arguments"):
            m = cube()
            for kw in ({"mode": "chamfer", "size": 0}, {"mode": "chamfer", "size": -5}, {"mode": "fillet", "size": 10, "segments": 1}, {"mode": "bevel", "size": 10, "segments": 99},
                       {"mode": "round", "size": 10}, {"mode": "chamfer", "size": float("nan")}):
                with self.assertRaises(ModellerError, msg=str(kw)):
                    BV.bevel(m, **kw)
            with self.assertRaises(ModellerError):
                BV.bevel(m, mode="chamfer", size=10, edges=["no|such"])
            with self.assertRaises(ModellerError):
                BV.bevel(m, mode="chamfer", size=10, faces=["nope"])
        with self.subTest("nothing sharp enough says so"):
            with self.assertRaises(ModellerError) as cm:
                BV.bevel(cube(), mode="chamfer", size=10, angle=120)
            self.assertIn("no edge", str(cm.exception))

    def test_open_surfaces_and_boundary_corners_are_refused_with_the_vertex_named(self):
        p = G.plane(1000, 1000, 2, 2)
        e = next(e for e, f in p.edges().items() if len(f) == 2)
        with self.assertRaises(ModellerError):
            BV.bevel(p, mode="chamfer", size=10, edges=[e])                       # flat: nothing to cut
        m = cube()
        top = max(m.f, key=lambda f: m.face_center(f)[2])
        open_box = m.clone()
        del open_box.f[top]
        edge = vertical_edges(open_box)[0]
        with self.assertRaises(ModellerError) as cm:
            BV.bevel(open_box, mode="chamfer", size=50, edges=[edge])
        self.assertIn("boundary", str(cm.exception))


class InTheModel(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))
        r = self.S.run("create_primitive", {"kind": "box", "args": {"width": 1000, "depth": 1000, "height": 1000}})["result"]
        self.body = self.S.model.d["objects"][r["object"]]["bodies"][0]

    def report(self):
        return self.S.run("diagnostics", {})["result"]["bodies"][self.body]

    def volume(self):
        return self.report()["volume"]

    def test_modifiers_are_parametric_and_the_result_is_a_valid_solid(self):
        self.S.run("define_param", {"name": "Edge", "type": "length", "value": 100})
        self.S.run("add_modifier", {"body": self.body, "kind": "chamfer", "args": {"width": "Edge"}})
        rep = self.report()
        self.assertTrue(rep["ok"], rep["issues"])
        self.assertEqual(rep["class"], "closed_solid")
        v1 = self.volume()
        self.S.run("set_param", {"key": "Edge", "value": 200})
        v2 = self.volume()
        self.assertLess(v2, v1)
        w = 200.0
        self.assertAlmostEqual(v2, L ** 3 - 12 * (w * w / 2) * (L - 2 * w) - 8 * (w ** 3 * 0.75 + w ** 3 / 12), delta=1e-2)

    def test_a_change_that_makes_it_too_wide_is_refused_and_leaves_the_model_alone(self):
        self.S.run("define_param", {"name": "Edge", "type": "length", "value": 100})
        self.S.run("add_modifier", {"body": self.body, "kind": "chamfer", "args": {"width": "Edge"}})
        rev = self.S.model.d["revision"]
        with self.assertRaises(ModellerError):
            self.S.run("set_param", {"key": "Edge", "value": 700})
        self.assertEqual(self.S.model.d["revision"], rev)
        self.assertTrue(self.report()["ok"])

    def test_fillet_and_bevel_modifiers_report_that_they_approximate(self):
        for kind, args in (("fillet", {"radius": 80, "segments": 4}), ("bevel", {"width": 80, "segments": 3})):
            S = Session(Model("T", "mm"))
            o = S.run("create_primitive", {"kind": "box", "args": {"width": 1000, "depth": 1000, "height": 1000}})["result"]["object"]
            bid = S.model.d["objects"][o]["bodies"][0]
            S.run("add_modifier", {"body": bid, "kind": kind, "args": args})
            self.assertFalse(S.state.bodies[bid].exact, kind)
        S = Session(Model("T", "mm"))
        o = S.run("create_primitive", {"kind": "box", "args": {"width": 1000, "depth": 1000, "height": 1000}})["result"]["object"]
        bid = S.model.d["objects"][o]["bodies"][0]
        S.run("add_modifier", {"body": bid, "kind": "chamfer", "args": {"width": 80}})
        self.assertTrue(S.state.bodies[bid].exact)

    def test_a_face_reference_follows_the_trimmed_face(self):
        faces = self.S.state.bodies[self.body].mesh.f
        top = max(faces, key=lambda f: self.S.state.bodies[self.body].mesh.face_center(f)[2])
        ref = self.S.run("make_reference", {"kind": "face", "body": self.body, "element": top})["result"]["reference"]
        self.S.run("add_modifier", {"body": self.body, "kind": "chamfer", "args": {"width": 100}})
        row = next(i for i in self.S.run("references", {})["result"]["items"] if i["id"] == ref)
        self.assertEqual(row["status"]["state"], "ok")

    def test_edit_in_place_on_an_editable_mesh_is_one_undoable_step(self):
        self.S.run("convert_to_mesh", {"body": self.body})
        before = self.S.state.bodies[self.body].mesh.to_dict()
        out = self.S.run("bevel_edges", {"body": self.body, "mode": "fillet", "size": 100, "segments": 4, "angle": 30})["result"]
        self.assertEqual(out["beveled"], 12)
        self.assertTrue(self.report()["ok"])
        self.assertEqual(self.report()["class"], "closed_solid")
        self.S.undo_one()
        self.assertEqual(self.S.state.bodies[self.body].mesh.to_dict(), before)

    def test_an_edit_on_a_body_with_modifiers_says_what_to_do(self):
        self.S.run("add_modifier", {"body": self.body, "kind": "taper", "args": {}})
        with self.assertRaises(ModellerError) as cm:
            self.S.run("bevel_edges", {"body": self.body, "mode": "chamfer", "size": 10})
        self.assertIn("Convert to mesh", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
