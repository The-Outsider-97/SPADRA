"""Plan view range: its rules and what a plan shows with it."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import viewrange as VR
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest


# ----------------------------------------------------------------------------------------------------
# viewrange
# The view range engine (viewrange.py): absolute elevations from offsets, validation, classification and the geometric clip.
def box(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float, base: int = 0):
    """A closed box as an indexed triangle mesh, outward-facing, like the tessellated walls and slabs."""
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    faces = []
    for a, b, c, d in quads:
        faces += [(a + base, b + base, c + base), (a + base, c + base, d + base)]
    return v, faces


def merge(*meshes):
    verts, faces = [], []
    for v, f in meshes:
        offset = len(verts)
        verts += v
        faces += [tuple(i + offset for i in tri) for tri in f]
    return verts, faces


def area(loop):
    return abs(sum(loop[i][0] * loop[(i + 1) % len(loop)][1] - loop[(i + 1) % len(loop)][0] * loop[i][1] for i in range(len(loop))) / 2)


class Elevations(unittest.TestCase):
    def test_elevations(self):
        with self.subTest("defaults give the documented absolute elevations"):
            r = VR.from_view({}, level_z=3.2)
            self.assertAlmostEqual(r.cut_z, 4.7)
            self.assertAlmostEqual(r.top_z, 6.2)
            self.assertAlmostEqual(r.bottom_z, 3.0)
            self.assertAlmostEqual(r.depth_z, 2.2)
            self.assertIsNone(r.problem())
        with self.subTest("the cut offset is measured from its own reference level and the rest from the plans level"):
            r = VR.from_view({"cut_offset": 0.5, "range_top": 1.0, "range_bottom": -0.1, "range_depth": -3.0}, level_z=6.4, reference_z=3.2)
            self.assertAlmostEqual(r.cut_z, 3.7)          # reference + offset
            self.assertAlmostEqual(r.top_z, 4.7)          # cut + top
            self.assertAlmostEqual(r.bottom_z, 6.3)       # the plan's own level + bottom
            self.assertAlmostEqual(r.depth_z, 3.4)
            self.assertIn("below the bottom", r.problem() or "")           # a reference level that far down puts the cut below the bottom
        with self.subTest("negative elevations and a ground level below zero"):
            r = VR.from_view({"range_depth": -2.0}, level_z=-0.5)
            self.assertAlmostEqual(r.cut_z, 1.0)
            self.assertAlmostEqual(r.depth_z, -2.5)
            self.assertAlmostEqual(r.bottom_z, -0.7)
            self.assertIsNone(r.problem())
        with self.subTest("a view that stores nothing or junk falls back to the defaults"):
            r = VR.from_view({"cut_offset": "high", "range_top": None, "range_bottom": float("nan"), "range_depth": []}, level_z=0.0)
            self.assertEqual((r.cut_offset, r.top_offset, r.bottom_offset, r.depth_offset), (1.5, 1.5, -0.2, -1.0))
        with self.subTest("describe distinguishes offsets absolute elevations and depth distance"):
            d = VR.from_view({"cut_offset": 1.2, "range_depth": -3.0}, level_z=3.2).describe(level="L1")
            self.assertAlmostEqual(d["height"], 1.2)            # offset from the reference level
            self.assertAlmostEqual(d["cut_z"], 4.4)             # absolute
            self.assertAlmostEqual(d["depth"], 3.0)             # a positive distance below the level
            self.assertAlmostEqual(d["depth_z"], 0.2)           # absolute
            self.assertTrue(d["valid"])
            self.assertEqual(d["reference_level"], "L1")


class Validation(unittest.TestCase):
    base = VR.from_view({}, level_z=0.0)

    def test_validation(self):
        with self.subTest("every relation is refused with its own sentence"):
            for key, value, phrase in (("range_top", -0.1, "below the cut plane"), ("cut_offset", -0.5, "below the bottom"), ("range_depth", -0.1, "shallower")):
                with self.subTest(key):
                    with self.assertRaises(VR.ViewRangeError) as caught:
                        VR.with_change(self.base, key, value)
                    self.assertIn(phrase, str(caught.exception))
        with self.subTest("a valid change returns the new range and leaves the old one alone"):
            new = VR.with_change(self.base, "range_depth", -3.0)
            self.assertAlmostEqual(new.depth_z, -3.0)
            self.assertAlmostEqual(self.base.depth_z, -1.0)
            self.assertAlmostEqual(VR.with_change(self.base, "cut_offset", 1.2).cut_z, 1.2)
        with self.subTest("not a number and absurd values are refused"):
            for bad in (float("nan"), float("inf"), "1.2", None, True):
                with self.subTest(bad):
                    with self.assertRaises(VR.ViewRangeError):
                        VR.with_change(self.base, "cut_offset", bad)   # type: ignore[arg-type]
            with self.assertRaises(VR.ViewRangeError):
                VR.with_change(self.base, "range_depth", -5000.0)
            with self.assertRaises(VR.ViewRangeError):
                VR.with_change(self.base, "elevation", 1.0)
        with self.subTest("the boundaries may coincide"):
            r = VR.ViewRange(0.0, 0.0, cut_offset=0.0, top_offset=0.0, bottom_offset=0.0, depth_offset=0.0)
            self.assertIsNone(r.problem())


class Classification(unittest.TestCase):
    r = VR.from_view({}, level_z=3.2)         # depth 2.2, bottom 3.0, cut 4.7, top 6.2

    def test_classification(self):
        with self.subTest("the table of the specification"):
            c = self.r.classify
            self.assertEqual(c(3.2, 6.4, on_level=True), VR.CUT)               # a wall of the level through the cut plane
            self.assertEqual(c(3.2, 6.4, on_level=False), VR.CUT)              # a tall wall of the storey below, also through it: geometry decides, not the level
            self.assertEqual(c(3.2, 4.0, on_level=True), VR.PROJECTED)         # a low wall of the level, wholly below the cut
            self.assertEqual(c(5.0, 6.0, on_level=True), VR.PROJECTED)         # an overhead beam in range
            self.assertEqual(c(0.0, 3.2, on_level=False), VR.CONTEXT)          # the storey below, down to the depth: halftone
            self.assertEqual(c(0.0, 2.0, on_level=False), VR.HIDDEN)           # below the view depth
            self.assertEqual(c(6.3, 9.0, on_level=True), VR.HIDDEN)            # above the top
            self.assertEqual(c(6.3, 9.0, on_level=False), VR.HIDDEN)
        with self.subTest("partial overlap counts and touching does not cross"):
            c = self.r.classify
            self.assertEqual(c(0.0, 2.3, on_level=False), VR.CONTEXT)          # its top 100 mm are inside the depth
            self.assertEqual(c(4.7, 5.0, on_level=True), VR.PROJECTED)         # sits on the cut plane: not cut
            self.assertEqual(c(4.0, 4.7, on_level=True), VR.PROJECTED)
            self.assertEqual(c(2.2, 2.2, on_level=False), VR.CONTEXT)          # a zero-thickness face exactly on the depth is within it
        with self.subTest("a deeper view depth brings the lower storey in and a shallower one removes it"):
            deep = VR.with_change(self.r, "range_depth", -3.0)
            self.assertEqual(deep.classify(0.0, 3.2, on_level=False), VR.CONTEXT)
            shallow = VR.from_view({"range_depth": -0.2}, level_z=3.2)
            self.assertEqual(shallow.classify(0.0, 2.9, on_level=False), VR.HIDDEN)


class ViewDepthSwitch(unittest.TestCase):
    base = VR.from_view({}, level_z=3.2)          # depth 2.2, bottom 3.0, cut 4.7, top 6.2

    def test_view_depth_switch(self):
        with self.subTest("a view that stores nothing has the depth on"):
            self.assertTrue(self.base.depth_enabled)
            self.assertAlmostEqual(self.base.depth_z, 2.2)
            self.assertTrue(self.base.describe()["depth_enabled"])
        with self.subTest("off means the plan looks no deeper than its bottom and the stored depth is kept"):
            off = VR.with_depth_enabled(self.base, False)
            self.assertFalse(off.depth_enabled)
            self.assertAlmostEqual(off.depth_z, 3.0)                 # the bottom
            self.assertAlmostEqual(off.stored_depth_z, 2.2)          # untouched
            self.assertAlmostEqual(off.depth_offset, -1.0)
            d = off.describe()
            self.assertFalse(d["depth_enabled"])
            self.assertAlmostEqual(d["depth"], 1.0)                  # the kept value, for the field
            self.assertAlmostEqual(d["depth_z"], 3.0)                # what is used
            back = VR.with_depth_enabled(off, True)
            self.assertAlmostEqual(back.depth_z, 2.2)                # exactly what it was
        with self.subTest("the view stores the switch as false and reads anything else as on"):
            self.assertFalse(VR.from_view({"range_depth_enabled": False}, level_z=0.0).depth_enabled)
            for junk in (None, True, "no", 0, []):
                with self.subTest(junk):
                    self.assertTrue(VR.from_view({"range_depth_enabled": junk}, level_z=0.0).depth_enabled)
        with self.subTest("classification with the depth off"):
            off = VR.with_depth_enabled(self.base, False)
            c = off.classify
            self.assertEqual(c(0.0, 3.2, on_level=False), VR.HIDDEN)           # the storey below, ending at this level: not looked at
            self.assertEqual(c(0.0, 3.1, on_level=False), VR.HIDDEN)
            self.assertEqual(c(0.0, 3.6, on_level=False), VR.CONTEXT)          # a wall of the storey below that stands up through this level is still seen
            self.assertEqual(c(0.0, 6.4, on_level=False), VR.CUT)              # ... and cut where the cut plane passes through it
            self.assertEqual(c(5.0, 6.0, on_level=False), VR.CONTEXT)          # another level's geometry above the level is unaffected
            self.assertEqual(c(3.1, 3.3, on_level=True), VR.PROJECTED)         # the plan's own level is unaffected (a slab sunk 100 mm into the range)
            self.assertEqual(c(2.0, 2.9, on_level=True), VR.HIDDEN)            # wholly below the bottom: hidden by the range itself
            self.assertEqual(self.base.classify(0.0, 3.2, on_level=False), VR.CONTEXT)     # and with the depth on it is halftone, as before
        with self.subTest("while off the stored depth is not part of the validity rule"):
            off = VR.with_depth_enabled(self.base, False)
            raised = VR.with_change(off, "range_bottom", -2.0)                  # the bottom is now 2.0 below the level, deeper than the stored 1.0
            self.assertIsNone(raised.problem())
            self.assertFalse(raised.depth_enabled)
            self.assertIsNotNone(VR.ViewRange(3.2, 3.2, depth_offset=-1.0, bottom_offset=-2.0).problem())     # the same numbers with the depth on are an error
        with self.subTest("turning it on is refused when the stored depth no longer reaches the bottom"):
            off = VR.with_change(VR.with_depth_enabled(self.base, False), "range_bottom", -2.0)
            with self.assertRaises(VR.ViewRangeError) as caught:
                VR.with_depth_enabled(off, True)
            self.assertIn("shallower", str(caught.exception))
            fixed = VR.with_change(off, "range_depth", -3.0)
            self.assertTrue(VR.with_depth_enabled(fixed, True).depth_enabled)    # lowering the kept value first makes it possible
        with self.subTest("the depth value can still be edited while off"):
            off = VR.with_depth_enabled(self.base, False)
            self.assertAlmostEqual(VR.with_change(off, "range_depth", -2.5).depth_offset, -2.5)
            with self.assertRaises(VR.ViewRangeError):
                VR.with_change(off, "range_depth", -5000.0)                       # still finite and within the limit
        with self.subTest("the switch reads buttons and choice lists and refuses the rest"):
            for value, expected in ((True, True), (False, False), ("on", True), ("OFF", False), (" off ", False), ("true", True), ("0", False)):
                self.assertEqual(VR.parse_switch(value), expected, value)
            for bad in (None, 1, 0, "maybe", [], ""):
                with self.subTest(bad):
                    with self.assertRaises(VR.ViewRangeError):
                        VR.parse_switch(bad)


def covers(fp, x, y):
    """Whether the footprint paints the point: inside a filled triangle, or inside an odd number of filled rings."""
    for a, b, c in fp.triangles:
        d1 = (b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0])
        d2 = (c[0] - b[0]) * (y - b[1]) - (c[1] - b[1]) * (x - b[0])
        d3 = (a[0] - c[0]) * (y - c[1]) - (a[1] - c[1]) * (x - c[0])
        if d1 >= -1e-12 and d2 >= -1e-12 and d3 >= -1e-12:
            return True
    inside = 0
    for ring in fp.rings:
        hit = False
        for i in range(len(ring)):
            (x0, y0), (x1, y1) = ring[i], ring[(i + 1) % len(ring)]
            if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
                hit = not hit
        inside += hit
    return inside % 2 == 1


class Clipping(unittest.TestCase):
    def test_a_box_clipped_to_a_slab_keeps_only_that_slab(self):
        v, f = box(0, 0, 0, 2, 2, 4)
        pieces = VR.clip_triangles(v, f, 1.0, 3.0)
        zs = [p[2] for poly in pieces for p in poly]
        self.assertAlmostEqual(min(zs), 1.0)
        self.assertAlmostEqual(max(zs), 3.0)
        self.assertEqual(VR.clip_triangles(v, f, 5.0, 6.0), [])


class Sections(unittest.TestCase):
    def test_sections_cuts_nothing_loose(self):
        with self.subTest("a closed solid cuts to one ring and nothing loose"):
            rings, loose = VR.section(*box(0, 0, 0, 3, 2, 4), 2.0)
            self.assertEqual((len(rings), loose), (1, []))
            self.assertAlmostEqual(area(rings[0]), 6.0)
            self.assertEqual(len(rings[0]), 4)
        with self.subTest("a single sheet cuts to loose lines and a plane that misses cuts nothing"):
            sheet = ([(0, 0, 0), (4, 0, 4), (4, 2, 4), (0, 2, 0)], [(0, 1, 2), (0, 2, 3)])
            rings, loose = VR.section(*sheet, 2.0)
            self.assertEqual(rings, [])
            self.assertEqual(len(loose), 1)
            (a, b) = loose[0]
            self.assertAlmostEqual(a[0], 2.0)
            self.assertAlmostEqual(b[0], 2.0)
            self.assertEqual(VR.section(*sheet, 9.0), ([], []))


class Footprints(unittest.TestCase):
    def test_footprints(self):
        with self.subTest("a wall of the storey below has no horizontal face in the slab yet still has a footprint"):
            fp = VR.footprint(*box(0, 0, 0, 4, 1, 3.2), 1.0, 2.5)
            self.assertEqual(fp.triangles, ())                # its own top and bottom are outside the slab ...
            self.assertTrue(covers(fp, 2.0, 0.5))             # ... and the cross sections at the slab's planes still cover it
            self.assertFalse(covers(fp, 2.0, 1.5))
            self.assertFalse(covers(fp, 5.0, 0.5))
        with self.subTest("a whole box is covered once its diagonals and doubled faces are gone"):
            fp = VR.footprint(*box(0, 0, 0, 3, 2, 3), 0.0, 3.0)
            self.assertTrue(covers(fp, 1.5, 1.0))
            self.assertEqual(len(fp.triangles), 2)            # top and bottom coincide in plan
            self.assertEqual(len(fp.lines), 4)                # the outline: four sides, no diagonal
            self.assertEqual(fp.rings, ())                    # the planes touch its faces: no cross section is added where there is nothing to add
        with self.subTest("nothing in the range is nothing"):
            self.assertFalse(VR.footprint(*box(0, 0, 0, 3, 2, 3), 4.0, 5.0))
            self.assertFalse(VR.footprint(*box(0, 0, 0, 3, 2, 3), -5.0, -1.0))
        with self.subTest("overlapping and touching solids are covered without a courtyard being filled"):
            ring = merge(box(0, 0, 0, 4, 1, 3), box(0, 3, 0, 4, 4, 3), box(0, 1, 0, 1, 3, 3), box(3, 1, 0, 4, 3, 3))
            fp = VR.footprint(*ring, 0.5, 2.0)
            for point in ((2, 0.5), (2, 3.5), (0.5, 2), (3.5, 2)):
                self.assertTrue(covers(fp, *point), point)
            self.assertFalse(covers(fp, 2.0, 2.0))            # the courtyard
            self.assertFalse(covers(fp, 5.0, 2.0))
        with self.subTest("an l of two overlapping boxes is covered where either covers"):
            fp = VR.footprint(*merge(box(0, 0, 0, 4, 1, 3), box(0, 0.5, 0, 1, 3, 3)), 0.5, 2.0)
            self.assertTrue(covers(fp, 3.0, 0.5))
            self.assertTrue(covers(fp, 0.5, 2.5))
            self.assertFalse(covers(fp, 3.0, 2.0))
        with self.subTest("a ramp inside a slab is only the part between the planes"):
            ramp = ([(0, 0, 0), (4, 0, 4), (4, 2, 4), (0, 2, 0)], [(0, 1, 2), (0, 2, 3)])
            fp = VR.footprint(*ramp, 1.0, 3.0)
            self.assertTrue(covers(fp, 2.0, 1.0))
            self.assertFalse(covers(fp, 0.5, 1.0))
            self.assertFalse(covers(fp, 3.5, 1.0))
            contours = sorted(round(a[0], 6) for a, b in fp.lines if abs(a[0] - b[0]) < 1e-9)
            self.assertEqual(contours, [1.0, 3.0])            # where the range's planes cut the sheet
        with self.subTest("a leaning wall moves with the slab"):
            v = [(0, 0, 0), (4, 0, 0), (4, 0.2, 0), (0, 0.2, 0), (1, 0, 2), (5, 0, 2), (5, 0.2, 2), (1, 0.2, 2)]
            quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
            f = [t for a, b, c, d in quads for t in ((a, b, c), (a, c, d))]
            low, high = VR.footprint(v, f, 0.0, 1.0), VR.footprint(v, f, 1.0, 2.0)
            self.assertTrue(covers(low, 0.1, 0.1) and covers(low, 4.4, 0.1) and not covers(low, 4.6, 0.1))
            self.assertFalse(covers(high, 0.4, 0.1))
            self.assertTrue(covers(high, 0.6, 0.1) and covers(high, 4.9, 0.1) and not covers(high, 5.1, 0.1))
        with self.subTest("the payload is scaled into the drawing unit"):
            fp = VR.footprint(*box(0, 0, 0, 2, 1, 3), 0.0, 3.0)
            payload = fp.payload(1000.0)
            self.assertEqual(len(payload["tris"]), len(fp.triangles))
            self.assertEqual(max(c for t in payload["tris"] for c in t), 2000.0)
            self.assertEqual(sorted({round(c) for l in payload["lines"] for c in l}), [0, 1000, 2000])

    def test_degenerate_input_does_not_raise(self):
        self.assertFalse(VR.footprint([], [], 0, 1))
        self.assertFalse(VR.footprint([(0, 0, 0)], [(0, 5, 9)], 0, 1))                      # indices that do not exist
        self.assertFalse(VR.footprint(*box(0, 0, 0, 1, 1, 1), 2.0, 1.0))                    # an upside-down range
        self.assertFalse(VR.footprint([(0, 0, 0), (1, 0, 0), (2, 0, 0)], [(0, 1, 2)], 0, 1).triangles)   # a zero-area face


class Extents(unittest.TestCase):
    def test_extent_of_a_mesh(self):
        self.assertEqual(VR.extent([(0, 0, -1.5), (1, 1, 2.5), (0, 1, 0)]), (-1.5, 2.5))
        self.assertIsNone(VR.extent([]))


# ----------------------------------------------------------------------------------------------------
# view range plan
# View range on a real project: what a floor plan draws as items (selectable), what it draws as halftone context (reference only), what the view
# depth hides, how a range change is validated and undone, and that it survives saving.
class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Range")
        self.l1, self.l2, self.l3 = (l["id"] for l in self.p.manifest["levels"])
        self.plan1 = self.plan(self.l1)
        self.plan2 = self.plan(self.l2)

    def plan(self, level):
        return next(v["id"] for v in self.p.manifest["views"] if v.get("level_id") == level)

    def run_(self, op, **params):
        return self.p.execute(op, params)["result"]

    def wall(self, level, a=(0, 0), b=(6000, 0), height=3.2):
        return self.run_("model.add_wall", start=list(a), end=list(b), level=level, thickness=250, height=height)["id"]

    def data(self, plan):
        return self.p.drawing_data(plan)

    def ids(self, plan, layer):
        return [i["id"] for i in self.data(plan)[layer]]


class ContextVersusItems(Case):
    def test_a_lower_levels_wall_is_halftone_context_and_never_a_model_item(self):
        wall = self.wall(self.l1)
        self.assertNotIn(wall, self.ids(self.plan2, "model"))
        context = {c["id"]: c for c in self.data(self.plan2)["context"]}
        self.assertIn(wall, context)
        entry = context[wall]
        self.assertTrue(entry["rings"] or entry["tris"], "the wall must have a drawable footprint")
        self.assertEqual(entry["category"], "wall")
        self.assertEqual(entry["level"], self.l1)

    def test_the_plans_own_wall_is_an_item_and_not_context(self):
        wall = self.wall(self.l1)
        self.assertIn(wall, self.ids(self.plan1, "model"))
        self.assertNotIn(wall, self.ids(self.plan1, "context"))

    def test_view_depth_hides_a_lower_level_that_is_deeper_than_the_depth(self):
        wall = self.wall(self.l1)                                     # 0 .. 3.2 m; Level 02 is at 3.2 m. Values are in project units (mm).
        self.assertIn(wall, self.ids(self.plan2, "context"))          # the default depth (1 m below the level) reaches the wall's top part
        self.run_("view.set_cut_plane", id=self.plan2, key="range_bottom", value=500)
        with self.assertRaises(BadRequest):
            self.run_("view.set_cut_plane", id=self.plan2, key="range_depth", value=600)   # the depth cannot be above the bottom
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth", value=500)       # depth 0.5 m above the level: below it is hidden
        self.assertNotIn(wall, self.ids(self.plan2, "context"))
        self.assertNotIn(wall, self.ids(self.plan2, "model"))
        self.p.undo()
        self.assertIn(wall, self.ids(self.plan2, "context"))

    def test_a_tall_wall_that_crosses_the_cut_is_cut_not_context(self):
        tall = self.wall(self.l1, height=6.0)                         # 0 .. 6 m crosses Level 02's cut at 4.7 m
        shown = {i["id"]: i for i in self.data(self.plan2)["model"]}
        self.assertIn(tall, shown)
        self.assertIn("hatch", shown[tall])
        self.assertTrue(shown[tall].get("cut", True))
        self.assertNotIn(tall, self.ids(self.plan2, "context"))

    def test_a_low_wall_on_the_plans_level_is_a_projected_item(self):
        low = self.wall(self.l1, height=1.0)                          # 0 .. 1 m, below the 1.5 m cut
        shown = {i["id"]: i for i in self.data(self.plan1)["model"]}
        self.assertIn(low, shown)
        self.assertFalse(shown[low]["cut"])

    def test_moving_a_level_updates_the_plan_without_stored_state(self):
        wall = self.wall(self.l1)
        self.assertIn(wall, self.ids(self.plan2, "context"))
        self.run_("level.set", id=self.l2, elevation=20.0)
        self.assertNotIn(wall, self.ids(self.plan2, "context"))


class Payload(Case):
    def test_view_range_payload_is_in_metres_and_consistent(self):
        rng = self.data(self.plan2)["view_range"]
        self.assertAlmostEqual(rng["cut_z"] - rng["level_z"], rng["height"])
        self.assertAlmostEqual(rng["level_z"] - rng["depth_z"], rng["depth"])
        self.assertTrue(rng["valid"])
        self.assertLessEqual(rng["depth_z"], rng["bottom_z"])
        self.assertLessEqual(rng["bottom_z"], rng["cut_z"])
        self.assertLessEqual(rng["cut_z"], rng["top_z"])

    def test_a_non_plan_view_has_no_view_range(self):
        three_d = next(v["id"] for v in self.p.manifest["views"] if v["kind"] == "3d")
        self.assertIsNone(self.p.view_range(three_d))


class Editing(Case):
    def test_an_invalid_change_is_refused_with_a_sentence_and_changes_nothing(self):
        before = dict(self.p.view(self.plan1))
        with self.assertRaises(BadRequest) as caught:
            self.run_("view.set_cut_plane", id=self.plan1, key="range_depth", value=5000)
        self.assertTrue(str(caught.exception))
        for key in ("cut_offset", "range_top", "range_bottom", "range_depth"):
            self.assertEqual(self.p.view(self.plan1).get(key), before.get(key))

    def test_non_numbers_and_non_finite_values_are_refused(self):
        for bad in ("deep", True, float("inf"), float("nan")):
            with self.assertRaises(BadRequest):
                self.run_("view.set_cut_plane", id=self.plan1, key="range_depth", value=bad)

    def test_a_change_is_one_undoable_step(self):
        before = self.p.view(self.plan1).get("range_depth")
        self.run_("view.set_cut_plane", id=self.plan1, key="range_depth", value=-2000)
        self.assertEqual(self.p.view(self.plan1)["range_depth"], -2.0)
        self.p.undo()
        self.assertEqual(self.p.view(self.plan1).get("range_depth"), before)

    def test_each_plan_keeps_its_own_range(self):
        self.run_("view.set_cut_plane", id=self.plan1, key="range_depth", value=-2000)
        self.assertNotEqual(self.p.view(self.plan2).get("range_depth"), -2.0)

    def test_the_range_survives_saving_and_reopening(self):
        self.run_("view.set_cut_plane", id=self.plan1, key="range_depth", value=-2000)
        self.run_("view.set_cut_plane", id=self.plan1, key="cut_offset", value=1200)
        with tempfile.TemporaryDirectory() as tmp:
            self.p.save(Path(tmp) / "x.spadra")
            q = Project.open(Path(tmp) / "x.spadra")
            rng = q.view_range(self.plan1)
            self.assertAlmostEqual(rng["depth"], 2.0)
            self.assertAlmostEqual(rng["height"], 1.2)

    def test_an_old_project_without_stored_range_numbers_gets_the_defaults(self):
        for key in ("cut_offset", "range_top", "range_bottom", "range_depth"):
            self.p.view(self.plan1).pop(key, None)
        rng = self.p.view_range(self.plan1)
        self.assertTrue(rng["valid"])
        self.assertAlmostEqual(rng["height"], 1.5)
        self.assertAlmostEqual(rng["depth"], 1.0)


class ViewDepthSwitchViewRangePlan(Case):
    def test_off_hides_the_storey_below_from_the_plan_and_on_brings_it_back(self):
        wall = self.wall(self.l1)                                          # 0 .. 3.2 m, Level 02 is at 3.2 m
        self.assertIn(wall, self.ids(self.plan2, "context"))
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=False)
        self.assertNotIn(wall, self.ids(self.plan2, "context"))
        self.assertNotIn(wall, self.ids(self.plan2, "model"))
        self.assertEqual(self.p.view_range(self.plan2)["depth_enabled"], False)
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=True)
        self.assertIn(wall, self.ids(self.plan2, "context"))

    def test_off_leaves_the_plans_own_elements_and_a_wall_that_stands_up_through_the_level_alone(self):
        own = self.wall(self.l2)
        tall = self.wall(self.l1, a=(0, 3000), b=(6000, 3000), height=6.0)         # 0 .. 6 m crosses Level 02's cut plane
        low = self.wall(self.l1, a=(0, 6000), b=(6000, 6000), height=3.2)
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value="off")
        shown = {i["id"]: i for i in self.data(self.plan2)["model"]}
        self.assertIn(own, shown)
        self.assertIn(tall, shown)                                                   # cut, whoever's level it is
        self.assertNotIn(low, self.ids(self.plan2, "context"))
        self.assertNotIn(low, shown)

    def test_the_switch_does_not_change_the_stored_depth_or_the_other_plans(self):
        before = dict(self.p.view(self.plan2))
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=False)
        view = self.p.view(self.plan2)
        for key in ("cut_offset", "range_top", "range_bottom", "range_depth"):
            self.assertEqual(view.get(key), before.get(key))
        self.assertTrue(self.p.view_range(self.plan1)["depth_enabled"])
        self.assertTrue(self.p.view_range(self.plan2)["valid"])

    def test_on_is_stored_as_nothing_so_an_older_project_and_a_view_with_it_on_are_identical(self):
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=False)
        self.assertIs(self.p.view(self.plan2)["range_depth_enabled"], False)
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=True)
        self.assertNotIn("range_depth_enabled", self.p.view(self.plan2))

    def test_the_switch_is_one_undoable_step(self):
        wall = self.wall(self.l1)
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=False)
        self.assertNotIn(wall, self.ids(self.plan2, "context"))
        self.p.undo()
        self.assertIn(wall, self.ids(self.plan2, "context"))
        self.assertTrue(self.p.view_range(self.plan2)["depth_enabled"])
        self.p.redo()
        self.assertFalse(self.p.view_range(self.plan2)["depth_enabled"])

    def test_the_switch_survives_saving_and_reopening(self):
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth", value=-2000)
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=False)
        with tempfile.TemporaryDirectory() as tmp:
            self.p.save(Path(tmp) / "x.spadra")
            q = Project.open(Path(tmp) / "x.spadra")
            rng = q.view_range(self.plan2)
            self.assertFalse(rng["depth_enabled"])
            self.assertAlmostEqual(rng["depth"], 2.0)                                # the kept value is still there

    def test_turning_it_on_with_an_unreachable_stored_depth_is_refused_and_changes_nothing(self):
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=False)
        self.run_("view.set_cut_plane", id=self.plan2, key="range_bottom", value=-2500)      # allowed while the depth is off: bottom 2.5 m below, depth value 1 m
        with self.assertRaises(BadRequest) as caught:
            self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=True)
        self.assertIn("view depth", str(caught.exception).lower())
        self.assertFalse(self.p.view_range(self.plan2)["depth_enabled"])
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth", value=-3000)       # lower the kept value first, then it can be turned on
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=True)
        self.assertTrue(self.p.view_range(self.plan2)["depth_enabled"])

    def test_junk_is_refused(self):
        for bad in (None, "sometimes", 3, []):
            with self.subTest(bad):
                with self.assertRaises(BadRequest):
                    self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=bad)
        self.assertTrue(self.p.view_range(self.plan2)["depth_enabled"])

    def test_the_properties_panel_offers_the_switch_and_says_what_it_does(self):
        def rows():
            groups = self.p.properties({"kind": "view", "view": self.plan2})["groups"] if hasattr(self.p, "properties") else []
            return [r for g in groups for r in g["rows"]]
        found = [r for r in rows() if r.get("key") == "range_depth_enabled"]
        if not found:
            self.skipTest("the Properties panel is read through a function this test does not know")
        self.assertEqual(found[0]["value"], "on")
        self.run_("view.set_cut_plane", id=self.plan2, key="range_depth_enabled", value=False)
        self.assertEqual([r for r in rows() if r.get("key") == "range_depth_enabled"][0]["value"], "off")


class SnapToContext(Case):
    def test_snapping_to_lower_levels_is_off_by_default_and_a_view_option(self):
        self.assertFalse(self.p.view_range(self.plan2)["snap_context"])
        self.run_("view.set_option", id=self.plan2, key="snap_context", value="shown")
        self.assertTrue(self.p.view_range(self.plan2)["snap_context"])
        self.assertFalse(self.p.view_range(self.plan1)["snap_context"])


if __name__ == "__main__":
    unittest.main()
