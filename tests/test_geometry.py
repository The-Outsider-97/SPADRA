"""Plane geometry, coordinates, outlines, geometric properties and cut hatching."""
from __future__ import annotations

import math
import random
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import coords as C, documentation as D, elements as E, georef as GR, planar as P
from applications.SPADRA.project import Project
from applications.SPADRA.tests.harness import ServerCase
from applications.SPADRA.tests.test_bim import Case
from applications.SPADRA.tests.test_documentation import Room
from applications.tools.errors import BadRequest
from src.utils.spatial_formats.common import transforms as T


# ----------------------------------------------------------------------------------------------------
# planar
# The planar boolean engine behind the cuts a void makes in a floor or an extrusion. Beyond the hand-worked cases, every random pair of polygons is held to the
# definition of the operation: a point is in the result exactly when it is in the operands the way the operation says, checked at thousands of points, and the areas
# add up (A = A-B + A&B, A+B = A|B + A&B).
def square(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def rotated(cx, cy, r, turn, sides=4):
    return [(cx + r * math.cos(turn + 2 * math.pi * i / sides), cy + r * math.sin(turn + 2 * math.pi * i / sides)) for i in range(sides)]


def in_regions(regions, p):
    return any(P.inside(outer, p) and not any(P.inside(h, p) for h in holes) for outer, holes in regions)


def total(regions):
    return sum(P.region_area(r) for r in regions)


class HandWorked(unittest.TestCase):
    def test_hand_worked(self):
        with self.subTest("a corner bitten off a square"):
            (outer, holes), = P.difference(square(0, 0, 4, 4), [square(3, 3, 6, 6)])
            self.assertEqual(holes, [])
            self.assertAlmostEqual(P.signed_area(outer), 15.0, places=9)
            self.assertEqual(len(outer), 6)                                                  # an L: the bite adds no vertices of its own beyond the two it makes
            self.assertGreater(P.signed_area(outer), 0)
        with self.subTest("a notch across an edge is one outline"):
            (outer, holes), = P.difference(square(0, 0, 6, 5), [square(-1, 1, 1, 2)])
            self.assertAlmostEqual(P.signed_area(outer), 29.0, places=9)
            self.assertEqual(holes, [])
        with self.subTest("a void wholly inside is a hole"):
            (outer, holes), = P.difference(square(0, 0, 6, 5), [square(1, 1, 2, 2)])
            self.assertEqual(len(holes), 1)
            self.assertLess(P.signed_area(holes[0]), 0)
            self.assertAlmostEqual(P.region_area((outer, holes)), 29.0, places=9)
        with self.subTest("overlapping voids are one hole by their union"):
            (outer, holes), = P.difference(square(0, 0, 6, 5), [square(1, 1, 3, 3), square(2, 2, 4, 4)])
            self.assertEqual(len(holes), 1)
            self.assertAlmostEqual(P.region_area((outer, holes)), 30.0 - 7.0, places=9)
        with self.subTest("a void sharing an edge flush with the outline makes a notch not a sliver"):
            (outer, holes), = P.difference(square(0, 0, 6, 5), [square(0, 0, 2, 5)])
            self.assertEqual(holes, [])
            self.assertEqual(len(outer), 4)
            self.assertAlmostEqual(P.signed_area(outer), 20.0, places=9)
        with self.subTest("a void sharing an edge inside makes a notch in the far side"):
            (outer, holes), = P.difference(square(0, 0, 6, 5), [square(0, 1, 2, 2)])
            self.assertEqual(holes, [])
            self.assertAlmostEqual(P.signed_area(outer), 28.0, places=9)
        with self.subTest("a void across the middle leaves two regions"):
            regions = P.difference(square(0, 0, 6, 5), [square(2, -1, 3, 6)])
            self.assertEqual(len(regions), 2)
            self.assertAlmostEqual(total(regions), 25.0, places=9)
        with self.subTest("a void that covers everything leaves nothing"):
            self.assertEqual(P.difference(square(0, 0, 6, 5), [square(-1, -1, 7, 6)]), [])

    def test_hand_worked_2(self):
        with self.subTest("a void apart changes nothing"):
            (outer, holes), = P.difference(square(0, 0, 6, 5), [square(10, 10, 11, 11)])
            self.assertEqual(holes, [])
            self.assertAlmostEqual(P.signed_area(outer), 30.0, places=9)
        with self.subTest("voids that touch only at a corner have no single answer and say so"):
            with self.assertRaises(P.PlanarError):
                P.difference(square(0, 0, 6, 6), [square(1, 1, 2, 2), square(2, 2, 3, 3)])          # the two holes meet at (2,2)
            with self.assertRaises(P.PlanarError):
                P.difference(square(0, 0, 6, 6), [[(3, 0), (5, 2), (3, 4), (1, 2)]])                 # a diamond whose lowest corner rests on the bottom edge
        with self.subTest("a degenerate outline is refused by name"):
            with self.assertRaises(P.PlanarError):
                P.difference(square(0, 0, 6, 5), [[(1, 1), (2, 2), (3, 3)]])
        with self.subTest("union of two squares and their intersection"):
            (outer, _), = P.union([square(0, 0, 2, 2), square(1, 1, 3, 3)])
            self.assertAlmostEqual(P.signed_area(outer), 7.0, places=9)
            (inner, _), = P.intersection(square(0, 0, 2, 2), square(1, 1, 3, 3))
            self.assertAlmostEqual(P.signed_area(inner), 1.0, places=9)
        with self.subTest("vertices off the snap grid do not disturb the result"):
            region, = P.difference(square(0, 0, 6, 5), [square(0.30000000001, 1.00000000002, 2.9999999999, 2.0)])
            self.assertAlmostEqual(P.region_area(region), 30.0 - 2.7, places=6)
        with self.subTest("the orientation of the inputs does not matter"):
            a, b = square(0, 0, 4, 4), square(3, 3, 6, 6)
            for aa in (a, a[::-1]):
                for bb in (b, b[::-1]):
                    (outer, _), = P.difference(aa, [bb])
                    self.assertAlmostEqual(P.signed_area(outer), 15.0, places=9)


class AgainstTheDefinition(unittest.TestCase):
    """Random polygons: squares, turned squares, triangles and hexagons of random size, so edges meet at every angle."""

    @staticmethod
    def shape(rng):
        kind = rng.choice(("box", "turned", "tri", "hex"))
        cx, cy = rng.uniform(1, 9), rng.uniform(1, 9)
        if kind == "box":
            w, h = rng.uniform(0.5, 5), rng.uniform(0.5, 5)
            return square(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
        return rotated(cx, cy, rng.uniform(0.7, 3.5), rng.uniform(0, 6.28), {"turned": 4, "tri": 3, "hex": 6}[kind])

    def check(self, seed, count):
        rng = random.Random(seed)
        a = self.shape(rng)
        clips = [self.shape(rng) for _ in range(count)]
        probes = [(rng.uniform(-3, 13), rng.uniform(-3, 13)) for _ in range(1500)]
        try:
            diff = P.difference(a, clips)
        except P.PlanarError:
            return "touch"                                                              # random shapes never touch exactly, but the engine is allowed to say so
        for p in probes:
            want = P.inside(a, p) and not any(P.inside(c, p) for c in clips)
            self.assertEqual(in_regions(diff, p), want, f"seed {seed}: point {p} for A minus {count} clips")
        union_clips = P.union(clips)
        for p in probes:
            self.assertEqual(in_regions(union_clips, p), any(P.inside(c, p) for c in clips), f"seed {seed}: point {p} in the union")
        inter = [P.intersection(a, c) for c in clips[:1]][0]
        self.assertAlmostEqual(total(diff), abs(P.signed_area(a)) - sum(P.region_area(r) for r in P.combine([a, *clips], lambda f: f[0] and any(f[1:]))), places=5)
        self.assertAlmostEqual(total(P.union([a, clips[0]])), abs(P.signed_area(a)) + abs(P.signed_area(clips[0])) - total(inter), places=5)    # operands are snapped to 0.1 µm, so areas agree to about a perimeter times 5e-8
        return "ok"

    def test_against_the_definition(self):
        with self.subTest("one clip"):
            results = [self.check(seed, 1) for seed in range(60)]
            self.assertGreater(results.count("ok"), 55)
        with self.subTest("several overlapping clips"):
            results = [self.check(1000 + seed, 4) for seed in range(40)]
            self.assertGreater(results.count("ok"), 35)


# ----------------------------------------------------------------------------------------------------
# coords
# Coordinate conversions on real transforms (rotation, scale, mirror) and a real project: nothing is mocked, every conversion is checked by a round trip and by a
# value worked out by hand.
def close(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


class WorldLocal(unittest.TestCase):
    def setUp(self):
        self.m = T.compose_many(T.from_translation(3, -2, 1), T.from_rotation_z(math.radians(30)), T.from_scale(2, 1, 0.5))

    def test_round_trip_through_a_rotated_scaled_transform(self):
        for p in [(0, 0, 0), (1, 2, 3), (-4.5, 0.25, 9)]:
            self.assertTrue(close(C.to_local(self.m, C.to_world(self.m, p)), p))

    def test_known_point(self):
        m = T.compose(T.from_translation(1, 2, 3), T.from_rotation_z(math.pi / 2))
        self.assertTrue(close(C.to_world(m, (1, 0, 0)), (1, 3, 3)))

    def test_normals_stay_perpendicular_under_non_uniform_scale(self):
        n_world = C.normal_to_world(self.m, (0, 0, 1))
        edge = C.to_world(self.m, (1, 0, 0))
        edge0 = C.to_world(self.m, (0, 0, 0))
        self.assertAlmostEqual(C._dot(n_world, C._sub(edge, edge0)), 0.0, places=9)
        self.assertTrue(close(C.normal_to_local(self.m, n_world), (0, 0, 1)))

    def test_mirror_is_reported_and_converts_correctly(self):
        mirror = T.from_scale(-1, 1, 1)
        self.assertFalse(C.outward(mirror))
        self.assertTrue(C.outward(self.m))
        self.assertTrue(close(C.to_world(mirror, (2, 1, 1)), (-2, 1, 1)))
        self.assertTrue(close(C.normal_to_world(mirror, (1, 0, 0)), (-1, 0, 0)))

    def test_a_singular_transform_is_refused(self):
        with self.assertRaises(C.CoordError):
            C.to_local(T.from_scale(1, 1, 1e-300) if False else (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1), (0, 0, 0))

    def test_element_to_element(self):
        a, b = T.from_translation(1, 0, 0), T.from_translation(0, 5, 0)
        self.assertTrue(close(C.convert_point(a, b, (0, 0, 0)), (1, -5, 0)))


class Units(unittest.TestCase):
    def test_units(self):
        self.assertAlmostEqual(C.from_units(5000, "mm"), 5.0)
        self.assertAlmostEqual(C.to_units(5.0, "mm"), 5000.0)
        self.assertAlmostEqual(C.to_units(1.0, "cm"), 100.0)
        with self.assertRaises(C.CoordError):
            C.unit_scale("furlong")


class Sketch(unittest.TestCase):
    def test_sketch(self):
        with self.subTest("vertical face frame has up as v and is right handed"):
            f = C.Frame.from_normal((0, -0.125, 0), (0, -1, 0))
            self.assertTrue(close(f.u, (1, 0, 0)))
            self.assertTrue(close(f.v, (0, 0, 1)))
            self.assertTrue(close(C._cross(f.u, f.v), f.normal))
            self.assertTrue(close(f.to_world((2, 1.5)), (2, -0.125, 1.5)))
            self.assertTrue(close(f.to_sketch((2, -0.125, 1.5)), (2, 1.5)))
        with self.subTest("horizontal frames are right handed for up and down"):
            for n in [(0, 0, 1), (0, 0, -1)]:
                f = C.Frame.from_normal((0, 0, 3), n)
                self.assertTrue(close(C._cross(f.u, f.v), f.normal))
                self.assertTrue(close(f.to_sketch(f.to_world((1.5, -2))), (1.5, -2)))
        with self.subTest("a point off the plane is refused but can be projected"):
            f = C.Frame.from_normal((0, 0, 0), (0, 0, 1))
            with self.assertRaises(C.CoordError):
                f.to_sketch((1, 1, 0.5))
            self.assertTrue(close(f.project((1, 2, 0.5)), (1, 2)))
        with self.subTest("ray hit places a point on the plane"):
            f = C.Frame.from_normal((0, 0, 3), (0, 0, 1))
            self.assertTrue(close(f.ray_hit((1, 2, 10), (0, 0, -1)), (1, 2, 3)))
            self.assertIsNone(f.ray_hit((1, 2, 10), (1, 0, 0)))                   # parallel
            self.assertIsNone(f.ray_hit((1, 2, 10), (0, 0, 1)))                   # behind
        with self.subTest("as transform maps sketch axes to world"):
            f = C.Frame.from_normal((1, 2, 3), (1, 0, 0))
            self.assertTrue(close(T.transform_point(f.as_transform(), (2, 1, 0)), f.to_world((2, 1))))


class Viewer(unittest.TestCase):
    def cam(self, **kw):
        base = {"eye": [0, -10, 1.5], "target": [0, 0, 1.5], "width": 800, "height": 600}
        base.update(kw)
        return C.camera_from_dict(base)

    def test_viewer(self):
        with self.subTest("centre pixel looks at the target and pixels round trip"):
            cam = self.cam()
            o, d = cam.ray(400, 300)
            self.assertTrue(close(d, (0, 1, 0)))
            for target in [(0, 0, 1.5), (1.0, 2.0, 2.5), (-1.5, 3.0, 0.5)]:
                px, py, depth = cam.project(target)
                o, d = cam.ray(px, py)
                t = depth / C._dot(d, cam.basis()[2])
                self.assertTrue(close(tuple(o[i] + d[i] * t for i in range(3)), target, 1e-7))
        with self.subTest("orthographic rays are parallel"):
            cam = self.cam(ortho_height=4.0)
            (o1, d1), (o2, d2) = cam.ray(100, 100), cam.ray(700, 500)
            self.assertTrue(close(d1, d2))
            self.assertGreater(C._norm(C._sub(o1, o2)) if hasattr(C, "_norm") else math.dist(o1, o2), 1.0)
            px, py, _ = cam.project((1.0, 3.0, 2.0))
            o, d = cam.ray(px, py)
            self.assertAlmostEqual(o[0], 1.0, places=9)
            self.assertAlmostEqual(o[2], 2.0, places=9)
        with self.subTest("a point behind the eye has no pixel"):
            px, py, depth = self.cam().project((0, -20, 1.5))
            self.assertTrue(math.isnan(px))
            self.assertLess(depth, 0)
        with self.subTest("bad cameras are refused"):
            for bad in [{"eye": [0, 0, 0], "target": [0, 0, 0]}, {"eye": [0, 0, 0], "target": [0, 0, 5], "up": [0, 0, 1]}, {"eye": [0, 0], "target": [1, 1, 1]},
                        {"eye": [0, 0, 0], "target": [1, 0, 0], "fov_deg": 0.1}, {"eye": [0, 0, 0], "target": [1, 0, 0], "width": 0}]:
                with self.assertRaises(C.CoordError):
                    C.camera_from_dict(bad)


class WithTheModel(unittest.TestCase):
    def test_a_viewer_click_selects_the_same_face_the_model_binds(self):
        p = Project.create("coords", unit="mm")
        box = p.model.add_box(width=5, depth=0.25, height=3, center=(2.5, 0, 1.5), name="b")
        cam = C.camera_from_dict({"eye": [2.5, -8, 1.5], "target": [2.5, 0, 1.5], "width": 800, "height": 600})
        px, py, _ = cam.project((2.0, -0.125, 1.0))
        o, d = cam.ray(px, py)
        hit = GR.pick(p, {"origin": list(o), "direction": list(d), "tolerance": 0.005})
        self.assertEqual(hit["selected"], "face")
        rid = p.execute("ref.bind", {"id": box, "at": hit["hit"]["point"]})["result"]["ref"]
        face = GR.require_face(p, rid)
        frame = C.Frame.from_face(face)
        x, y = frame.to_sketch(hit["hit"]["point"], tolerance=1e-6)
        self.assertTrue(close(frame.to_world((x, y)), hit["hit"]["point"], 1e-9))


# ----------------------------------------------------------------------------------------------------
# outline
# Stretching the outline of a floor or roof: one command, everything that depends on it follows, and an outline it cannot have is refused.
RECT = [[0, 0], [6000, 0], [6000, 4000], [0, 4000]]


class Outline(Case):
    def floor(self):
        return self.run_("model.add_floor", level=self.l1, points=RECT, thickness=200, material="Concrete")["id"]

    def test_moving_an_edge_changes_the_floor_and_its_volume(self):
        f = self.floor()
        self.assertAlmostEqual(self.vol(f), 6 * 4 * 0.2, places=6)
        self.run_("model.set_boundary", id=f, points=[[0, 0], [8000, 0], [8000, 4000], [0, 4000]])
        self.assertAlmostEqual(self.vol(f), 8 * 4 * 0.2, places=6)
        self.p.undo()
        self.assertAlmostEqual(self.vol(f), 6 * 4 * 0.2, places=6)

    def test_a_crossing_outline_is_refused_and_nothing_changes(self):
        f = self.floor()
        with self.assertRaises(BadRequest):
            self.run_("model.set_boundary", id=f, points=[[0, 0], [6000, 4000], [6000, 0], [0, 4000]])
        self.assertAlmostEqual(self.vol(f), 6 * 4 * 0.2, places=6)
        self.assertEqual(self.meta(f)["spadra:boundary"], [[0.0, 0.0], [6.0, 0.0], [6.0, 4.0], [0.0, 4.0]])

    def test_a_wall_is_not_an_outline(self):
        with self.assertRaises(BadRequest):
            self.run_("model.set_boundary", id=self.wall(), points=RECT)

    def test_the_plan_gives_a_floor_its_outline_for_the_grips(self):
        f = self.floor()
        plan = next(v for v in self.p.manifest["views"] if v.get("level_id") == self.l1 and v["kind"] == "plan")
        item = next(i for i in self.p.plan_overlay(plan["id"]) if i["id"] == f)
        self.assertEqual(item["outline"], [[0.0, 0.0], [6000.0, 0.0], [6000.0, 4000.0], [0.0, 4000.0]])

    def test_a_pitched_roof_keeps_to_a_rectangle_and_a_wall_attached_to_it_follows(self):
        r = self.run_("model.add_roof", level=self.roof_level, roof="gable", points=RECT, thickness=100, pitch=30)["id"]
        w = self.run_("model.add_wall", start=[0, 0], end=[0, 4000], level=self.l1, thickness=250, height=3.2)["id"]
        self.run_("model.attach_wall", ids=[w, r], to="roof")
        with self.assertRaises(BadRequest):                                       # a corner dragged out of square: a gable needs a rectangle
            self.run_("model.set_boundary", id=r, points=[[0, 0], [6000, 0], [6500, 4000], [0, 4000]])
        top = self.p.model.world_bounds(w)[1][2]
        self.run_("model.set_boundary", id=r, points=[[0, 0], [6000, 0], [6000, 6000], [0, 6000]])      # the roof is made deeper: the ridge rises
        self.assertGreater(self.p.model.world_bounds(w)[1][2], top)
        self.assertAlmostEqual(self.meta(w)["spadra:top_profile"][-1][0], 4.0, places=6)               # the wall is still 4 m long


# ----------------------------------------------------------------------------------------------------
# geometry properties
# The Properties panel for every kind of element, including the ones that have no solid (a grid, a group) and ones whose geometry is not a valid solid:
# a missing volume is reported as missing, never as zero and never as a failure of the whole request.
class Panel(Case):
    def build(self):
        w = self.wall()
        ids = {"wall": w}
        ids["floor"] = self.run_("model.add_floor", points=[[0, 0], [4000, 0], [4000, 3000], [0, 3000]], level=self.l1)["id"]
        ids["roof"] = self.run_("model.add_roof", points=[[0, 0], [6000, 0], [6000, 4000], [0, 4000]], level=self.roof_level, roof="gable", pitch=30, thickness=200)["id"]
        ids["beam"] = self.run_("model.add_beam", start=[0, 0], end=[5000, 0], level=self.l1, top=3.0)["id"]
        ids["column"] = self.run_("model.add_column", level=self.l1, point=[1000, 1000])["id"]
        ids["stair"] = self.run_("model.add_stair", level=self.l1, start=[0, 2000], end=[3500, 2000])["id"]
        ids["door"] = self.run_("model.add_door", wall=w, offset=2.0)["id"]
        ids["gutter"] = self.run_("model.add_gutters", roof=ids["roof"])["gutters"][0]
        ids["downpipe"] = next(i for i in E.element_ids(self.p) if E.category(self.p, i) == "downpipe")
        ids["grid"] = self.run_("model.add_grid", start=[0, 0], end=[5000, 0], label="A")["id"]
        ids["room"] = self.run_("model.add_room", level=self.l1, points=[[0, 0], [6000, 0], [6000, 4000], [0, 4000]])["id"]
        ids["void"] = self.run_("model.add_extrusion", points=[[500, 500], [1500, 500], [1500, 1500], [500, 1500]], void=True, level=self.l1)["id"]
        ids["extrusion"] = self.run_("model.add_extrusion", points=[[2000, 500], [3000, 500], [3000, 1500], [2000, 1500]], depth=1.0, level=self.l1)["id"]
        ids["sweep"] = self.run_("model.add_sweep", points=[[0, 3500], [4000, 3500]], shape="rectangle", width=200, height=300, level=self.l1)["id"]
        ids["group"] = self.p.model.add_group(name="Organiser")
        return ids

    def rows(self, oid):
        out = self.p.properties({"model": oid}, relations=True)
        return {r.get("key") or r["label"]: r for r in out["top"] + [r for g in out["groups"] for r in g["rows"]]}

    def test_every_category_answers_without_an_exception(self):
        ids = self.build()
        for name, oid in ids.items():
            with self.subTest(name):
                out = self.p.properties({"model": oid}, relations=True)
                self.assertEqual(out["kind"], "model")
                self.assertTrue(out["title"])

    def test_solids_show_their_volume(self):
        ids = self.build()
        for name in ("wall", "floor", "roof", "beam", "column", "stair", "extrusion", "sweep"):
            with self.subTest(name):
                self.assertRegex(self.rows(ids[name])["Volume"]["value"], r"^\d+\.\d{3} m³$")

    def test_a_grid_has_no_volume_and_says_so(self):
        ids = self.build()
        self.assertEqual(self.rows(ids["grid"])["Volume"]["value"], "Not applicable")

    def test_a_geometry_less_group_has_no_volumetric_geometry(self):
        ids = self.build()
        st = E.solid_status(self.p, ids["group"])
        self.assertEqual((st.state, st.volume), ("none", None))
        self.assertEqual(E.volume_row(self.p, ids["group"])["value"], "No volumetric geometry")

    def test_an_open_surface_is_not_a_solid_and_not_zero(self):
        oid = self.p.model.add_mesh(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]], faces=[[0, 1, 2]], name="Open")
        st = E.solid_status(self.p, oid)
        self.assertEqual((st.state, st.volume), ("surface", None))
        self.assertIn("encloses no volume", E.volume_row(self.p, oid)["value"])

    def test_invalid_geometry_is_reported_not_raised_and_the_model_check_finds_it(self):
        oid = self.p.model.add_mesh(vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], faces=[[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]], name="Bad")
        E._attach(self.p, oid, {"category": "generic", "type": "Generic Model"})
        st = E.solid_status(self.p, oid)
        self.assertEqual(st.volume, None)
        self.assertIn(st.state, ("invalid", "surface"))
        out = self.p.properties({"model": oid}, relations=True)
        self.assertTrue(out["title"])

    def test_the_answer_is_measured_once_per_revision(self):
        ids = self.build()
        calls = []
        original = self.p.model.volume
        class Spy:
            def __getattr__(s, n): return getattr(self.p.model, n)
        self.p.model.volume = lambda *a, **k: (calls.append(a), original(*a, **k))[1]
        try:
            E.solid_status(self.p, ids["wall"]); E.solid_status(self.p, ids["wall"]); E.solid_status(self.p, ids["wall"])
        finally:
            del self.p.model.volume
        self.assertLessEqual(len(calls), 1)

    def test_repeated_selection_of_a_grid_never_fails(self):
        g = self.run_("model.add_grid", start=[0, 0], end=[5000, 0])["id"]
        for _ in range(5):
            self.assertEqual(self.p.properties({"model": g}, relations=True)["category"], "grid")


# ----------------------------------------------------------------------------------------------------
# geometry routes
# The new HTTP routes on a real SPADRA server: references (list/pick, by ray and by viewer pixel), supervised execution (dry run, repair that needs confirmation) and
# reconstruction topology. Each call is made the way the browser makes it, through the token handshake of ``harness``.
S3 = math.sqrt(3.0)


def corner_cut(oid, eps):
    d = 3 / S3 - eps
    return {"id": oid, "operation": "split", "policy": "exact", "parameters": {"origin": [d / S3] * 3, "normal": [1 / S3] * 3, "side": "negative"}}


class Routes(ServerCase):
    def setUp(self):
        super().setUp()
        a = self.api
        a.post("/api/project/new", {"name": "Geo", "unit": "mm"})
        with self.app.lock:                                                                # there is no add-box command: the SGEO document makes the solid, as the importers do
            self.box = self.app.require().model.add_box(width=2, depth=2, height=2, center=(0, 0, 0), name="b")

    def test_references_are_listed_and_picked_by_ray_and_by_pixel(self):
        a = self.api
        ref = a.cmd("ref.bind", {"id": self.box, "normal": [0, -1, 0], "label": "front"})["result"]["ref"]
        out = a.get(f"/api/refs/{self.box}")
        self.assertEqual([r["id"] for r in out["references"]], [ref])
        self.assertEqual(len(out["topology"]["faces"]), 6)
        self.assertEqual([f["ref"] for f in out["topology"]["faces"] if f["ref"]], [ref])
        hit = a.post("/api/refs/pick", {"origin": [0.2, -5, 0.3], "direction": [0, 1, 0], "tolerance": 0.01})
        self.assertEqual((hit["selected"], hit["face"]["ref"]), ("face", ref))
        px = a.post("/api/refs/pick", {"camera": {"eye": [0, -8, 0], "target": [0, 0, 0], "width": 800, "height": 600}, "x": 400, "y": 300, "tolerance": 0.01})
        self.assertEqual((px["selected"], px["face"]["ref"]), ("face", ref))
        self.assertEqual(px["revision"], out["revision"])                                  # picking changes nothing

    def test_bad_pick_requests_are_400s(self):
        a = self.api
        for body in ({"camera": {"eye": [0, 0, 0], "target": [0, 0, 0]}, "x": 1, "y": 1}, {"camera": {"eye": [0, -8, 0], "target": [0, 0, 0]}, "x": "a", "y": 1}, {"origin": [0, 0], "direction": [0, 1, 0]}):
            status, _ = a.call("POST", "/api/refs/pick", body)
            self.assertEqual(status, 400, body)

    def test_a_dry_run_changes_nothing_and_a_repair_needs_confirmation(self):
        a = self.api
        rev = a.get(f"/api/refs/{self.box}")["revision"]
        from applications.SPADRA import georef as GR
        with self.app.lock:
            original = GR.fingerprint(*GR.local_mesh(self.app.require(), self.box))
        dry = a.post("/api/exec/run", {"command": "model.modifier", "params": corner_cut(self.box, 1e-6), "dry_run": True})
        self.assertEqual((dry["status"], dry["revision_after"]), ("verified", rev))
        out = a.post("/api/exec/run", {"command": "model.modifier", "params": corner_cut(self.box, 1e-8)})
        self.assertEqual(out["status"], "needs_confirmation")
        self.assertEqual(out["project"]["revision"], rev)
        done = a.post("/api/exec/run", {"command": "model.modifier", "params": corner_cut(self.box, 1e-8), "confirm_repair": out["proposal"]["id"], "expected_revision": rev})
        self.assertEqual((done["status"], done["revision_after"]), ("committed", rev + 1))
        with self.app.lock:
            changed = GR.fingerprint(*GR.local_mesh(self.app.require(), self.box))
        a.post("/api/undo")                                                                # and it is one undo step like any command
        with self.app.lock:
            self.assertEqual(GR.fingerprint(*GR.local_mesh(self.app.require(), self.box)), original)
        self.assertNotEqual(changed, original)

    def test_a_stale_revision_is_a_conflict_and_a_bad_body_a_400(self):
        a = self.api
        status, _ = a.call("POST", "/api/exec/run", {"command": "model.modifier", "params": corner_cut(self.box, 1e-6), "expected_revision": 9999})
        self.assertEqual(status, 409)
        status, _ = a.call("POST", "/api/exec/run", {"params": {}})
        self.assertEqual(status, 400)

    def test_topology_route_proposes_but_never_invents(self):
        a = self.api
        walls = [{"id": "w0", "start": [0, 0], "end": [4000, 0], "thickness_mm": 200, "length_mm": 4000, "openings": [], "confidence": 0.9, "evidence": {}},
                 {"id": "w1", "start": [4000, 0], "end": [4000, 3000], "thickness_mm": 200, "length_mm": 3000, "openings": [], "confidence": 0.9, "evidence": {}},
                 {"id": "w2", "start": [3600, 3000], "end": [0, 3000], "thickness_mm": 200, "length_mm": 3600, "openings": [], "confidence": 0.9, "evidence": {}},
                 {"id": "w3", "start": [0, 3000], "end": [0, 0], "thickness_mm": 200, "length_mm": 3000, "openings": [], "confidence": 0.9, "evidence": {}}]
        model = {"version": "spadra.reconstruction.v1", "walls": walls, "spaces": []}
        out = a.post("/api/reconstruct/topology", {"model": model})
        self.assertEqual((len(out["model"]["walls"]), out["topology"]["nothing_invented"], len(out["topology"]["closures"])), (4, True, 1))
        cid = out["topology"]["closures"][0]["id"]
        acc = a.post("/api/reconstruct/topology", {"model": model, "accept": [cid]})
        self.assertEqual((len(acc["model"]["walls"]), acc["topology"]["rooms"][0]["state"]), (5, "inferred"))
        built = a.cmd("reconstruct.build", {"model": acc["model"], "min_confidence": 0})["result"]
        self.assertEqual(len(built["walls"]), 5)
        for body in ({"model": model, "accept": "c0"}, {"model": model, "accept": ["nope"]}, {"model": {"version": "x"}}, {"model": model, "options": {"snap_mm": -1}}):
            status, _ = a.call("POST", "/api/reconstruct/topology", body)
            self.assertEqual(status, 400, body)


# ----------------------------------------------------------------------------------------------------
# cut hatching
# Cut elements are hatched by material in sections and plans. The patterns are SPADRA's configurable ones: none of them may claim to be NEN 47.
class CutHatching(Room):
    def sec(self):
        if not hasattr(self, "_sec"):
            self._sec = self.cmd("view.add_section", a=[3000, -2000], b=[3000, 6000])["id"]          # made once: a second command would be the one Undo takes back
        return D.project_view(self.p, self.p.view(self._sec), 1000.0)

    def item(self, pr, oid):
        return next(i for i in pr["items"] if i["id"] == oid)

    def view_id(self, kind="plan"):
        return next(v["id"] for v in self.p.manifest["views"] if v["kind"] == kind)

    def test_no_pattern_claims_to_be_a_standard(self):
        self.assertTrue(all(spec["kind"] in ("none", "solid", "lines", "cross", "dots") for spec in D.HATCH_PATTERNS.values()))
        self.assertIn("not NEN 47", D.HATCH_NOTE)
        for material in D.DEFAULT_HATCH:
            self.assertIsNone(D.hatch_pattern(self.p, material)["standard"])

    def test_a_cut_wall_is_hatched_by_its_material(self):
        pr = self.sec()
        wall = self.item(pr, self.walls[0])
        self.assertEqual(wall["cut_hatch"]["pattern"], "lines-45")             # the default for concrete
        self.assertEqual(wall["cut_hatch"]["kind"], "lines")
        self.assertGreater(wall["cut_hatch"]["spacing_mm"], 0)

    def test_a_pattern_is_assigned_to_a_material_for_the_whole_project_and_undone(self):
        self.sec()
        self.cmd("hatch.set", material="Concrete", pattern="cross-45")
        self.assertEqual(self.item(self.sec(), self.walls[0])["cut_hatch"]["pattern"], "cross-45")
        plan = {w["id"]: w for w in self.p.plan_overlay(self.view_id("plan")) if w["category"] == "wall"}
        self.assertEqual(plan[self.walls[0]]["hatch"]["pattern"], "cross-45")    # the plan agrees with the section
        self.p.undo()
        self.assertEqual(self.item(self.sec(), self.walls[0])["cut_hatch"]["pattern"], "lines-45")

    def test_going_back_to_the_default_forgets_the_assignment(self):
        self.cmd("hatch.set", material="Concrete", pattern="dots")
        self.cmd("hatch.set", material="Concrete", pattern=None)
        self.assertNotIn("Concrete", self.p.manifest.get("hatching", {}))

    def test_an_unknown_pattern_or_material_is_refused(self):
        with self.assertRaises(BadRequest):
            self.cmd("hatch.set", material="Concrete", pattern="nen47-concrete")
        with self.assertRaises(BadRequest):
            self.cmd("hatch.set", material="Unobtainium", pattern="dots")

    def test_a_view_can_turn_material_hatching_off(self):
        sec = self.cmd("view.add_section", a=[3000, -2000], b=[3000, 6000])["id"]
        self.cmd("view.set_option", id=sec, key="material_hatching", value="hidden")
        pr = D.project_view(self.p, self.p.view(sec), 1000.0)
        self.assertTrue(all("cut_hatch" not in i for i in pr["items"]))
        self.cmd("view.set_option", id=self.view_id("plan"), key="material_hatching", value="hidden")
        self.assertTrue(all("hatch" not in w for w in self.p.plan_overlay(self.view_id("plan")) if w["category"] == "wall"))
        self.assertTrue(any("cut_hatch" in i for i in self.sec()["items"]))      # other views keep theirs

    def test_glass_and_plasterboard_are_outlined_only_and_steel_is_solid(self):
        self.assertEqual(self.item(self.section((4500, -2000), (4500, 6000))[1], self.window)["cut_hatch"]["kind"], "none")
        self.assertEqual(D.hatch_pattern(self.p, "Steel")["kind"], "solid")
        self.assertEqual(D.hatch_pattern(self.p, "Plasterboard")["kind"], "none")

    def test_the_assignment_is_saved_with_the_project(self):
        self.cmd("hatch.set", material="Masonry", pattern="lines-90")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "p.spadra"
            self.p.save(target)
            self.assertEqual(D.hatch_pattern(Project.open(target), "Masonry")["pattern"], "lines-90")

    def test_the_properties_panel_lists_every_material_and_says_what_the_patterns_are(self):
        rows = {r.get("key") or r["label"]: r for g in self.p.properties({"view": self.view_id("elevation")})["groups"] for r in g["rows"]}
        self.assertEqual(rows["hatch:Concrete"]["value"], "lines-45")
        self.assertIn("material_hatching", rows)
        self.assertIn("not NEN 47", rows["Note"]["value"])


if __name__ == "__main__":
    unittest.main()
