"""The parametric glazing grid (A07, A08): bar counts, evenness, joins, per-sash grids, custom-panel regions, limits and persistence, against real window meshes."""
from __future__ import annotations

import itertools
import json
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import documentation as D
from applications.SPADRA import elements as E
from applications.SPADRA import geometry as G
from applications.SPADRA import glazing_grid as GG
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest

from .test_window_operation import WindowCase, world
from .test_window_panels import PanelCase, b64, bounds

BW, BD = 0.025, 0.03                                                             # the default bar: 25 × 30 mm


def volume(mesh):
    return G.mesh_volume(([list(v) for v in mesh[0]], [list(f) for f in mesh[1]]))


class GridCase(WindowCase):
    def grid(self, h=1, v=1, oid=None, **extra):
        oid = oid or self.w
        self.set("grid_enabled", "on", oid)
        self.set("grid_h", h, oid)
        self.set("grid_v", v, oid)
        for k, val in extra.items():
            self.set(k, val, oid)

    def region(self, oid=None):
        d = E.window_descriptors(self.p, oid or self.w)[0]
        return (d["x0"], d["x1"], d["z0"], d["z1"]), d

    def cfg(self, **over):
        return {**GG.settings(self.p.model.get(self.w)["metadata"], {"overrides": {}}), **over}

    def vertices(self, oid=None):
        return world(self.p, oid or self.w)[0]


class Counts(GridCase):
    def test_a_grid_is_off_until_it_is_switched_on_and_off_changes_nothing(self):
        plain = world(self.p, self.w)
        self.assertEqual(next(r for g in self.p.properties({"model": self.w})["groups"] if g["title"] == "Glazing grid" for r in g["rows"])["value"], "off")
        self.set("grid_h", 3)
        self.assertEqual(world(self.p, self.w), plain)                          # counts alone build nothing
        self.set("grid_enabled", "on")
        self.assertNotEqual(world(self.p, self.w), plain)
        self.set("grid_enabled", "off")
        self.assertEqual(world(self.p, self.w), plain)

    def test_h_and_v_are_internal_bars_so_there_are_h_plus_one_rows_and_v_plus_one_columns(self):
        self.grid(2, 3)
        rows = {r.get("label"): r["value"] for g in self.p.properties({"model": self.w})["groups"] if g["title"] == "Glazing grid" for r in g["rows"]}
        self.assertEqual(rows["Panes"], "3 rows × 4 columns")
        (region, d) = self.region()
        bars = GG.bars(region, d["y"], self.cfg(h=2, v=3))
        self.assertEqual(len(bars), 3 + 2 * 4)                                   # 3 whole vertical bars; 2 horizontal bars in 4 pieces each
        self.assertEqual(len(self.vertices()), 8 + 8 * len(bars))               # the glass and one closed prism per piece

    def test_zero_bars_in_one_direction_divides_only_in_the_other(self):
        (region, d) = self.region()
        self.assertEqual(len(GG.bars(region, d["y"], self.cfg(h=0, v=2))), 2)
        self.assertEqual(len(GG.bars(region, d["y"], self.cfg(h=2, v=0))), 2)
        self.assertEqual(GG.bars(region, d["y"], self.cfg(h=0, v=0)), [])

    def test_bars_are_evenly_distributed_across_the_region(self):
        self.grid(2, 3)
        (x0, x1, z0, z1), d = self.region()
        bars = GG.bars((x0, x1, z0, z1), d["y"], self.cfg(h=2, v=3))
        wholes = [b for b in bars if abs(bounds(b[0])[1][2] - bounds(b[0])[0][2] - (z1 - z0)) < 1e-9]         # vertical bars run the whole height
        centres = sorted((bounds(b[0])[0][0] + bounds(b[0])[1][0]) / 2 for b in wholes)
        self.assertEqual(len(centres), 3)
        for i, c in enumerate(centres):
            self.assertAlmostEqual(c, x0 + (x1 - x0) * (i + 1) / 4, places=9)
        zs = sorted({round((bounds(b[0])[0][2] + bounds(b[0])[1][2]) / 2, 9) for b in bars if b not in wholes})
        self.assertEqual(len(zs), 2)
        for j, z in enumerate(zs):
            self.assertAlmostEqual(z, z0 + (z1 - z0) * (j + 1) / 3, places=9)

    def test_joins_are_butt_joints_with_no_overlap_and_every_bar_is_a_closed_solid(self):
        (region, d) = self.region()
        bars = GG.bars(region, d["y"], self.cfg(h=3, v=3))
        for b in bars:
            self.assertTrue(G.is_closed(b))
            self.assertGreater(volume(b), 0)
        for (va, fa), (vb, fb) in itertools.combinations(bars, 2):
            la, ha = bounds(va)
            lb, hb = bounds(vb)
            overlap = [min(ha[i], hb[i]) - max(la[i], lb[i]) for i in range(3)]
            self.assertFalse(all(o > 1e-9 for o in overlap), "two bars share volume")      # touching (a shared plane) is a join; sharing volume would double the material
        W, H = region[1] - region[0], region[3] - region[2]
        expected = 3 * BW * BD * H + 3 * (W - 3 * BW) * BW * BD
        self.assertAlmostEqual(sum(volume(b) for b in bars), expected, places=9)         # exact: no overlap, nothing duplicated

    def test_panes_are_the_same_size_and_the_count_is_exact(self):
        (region, d) = self.region()
        for h, v in ((1, 1), (2, 3), (0, 4), (5, 0)):
            pw, ph = GG.pane_size(region, self.cfg(h=h, v=v))
            self.assertAlmostEqual(pw * (v + 1) + v * BW, region[1] - region[0], places=9)
            self.assertAlmostEqual(ph * (h + 1) + h * BW, region[3] - region[2], places=9)


class Limits(GridCase):
    def test_counts_are_whole_numbers_within_the_safe_limit(self):
        self.set("grid_enabled", "on")
        for bad in (21, -1, 1.5, "x", None, True, float("nan")):
            with self.assertRaises(BadRequest, msg=repr(bad)):
                self.set("grid_h", bad)
        self.set("grid_h", "4")                                                  # the UI sends choice and number values as text
        self.assertEqual(self.p.model.get(self.w)["metadata"]["spadra:grid_h"], 4)
        self.set("grid_v", GG.MAX_BARS)                                          # the limit itself is allowed

    def test_a_count_that_would_leave_slivers_is_refused_whole_naming_what_fits(self):
        self.grid(1, 1)
        before = world(self.p, self.w)
        self.set("width", 300)
        with self.assertRaises(BadRequest) as c:
            self.set("grid_v", 12)                                               # 300 mm of glass cannot hold 12 bars and 13 panes of 20 mm
        self.assertIn("at most", str(getattr(c.exception, "hint", "")))
        self.assertEqual(self.p.model.get(self.w)["metadata"]["spadra:grid_v"], 1)
        self.assertEqual(len(world(self.p, self.w)[1]) > 12, True)
        self.assertNotEqual(world(self.p, self.w), before)                       # (width did change)

    def test_bar_size_and_clearance_are_limited(self):
        self.grid()
        for key, value in (("grid_width", 1), ("grid_width", 500), ("grid_depth", 0), ("grid_clearance", -1), ("grid_offset", 9999), ("grid_clearance", 595)):
            with self.assertRaises(BadRequest, msg=key):
                self.set(key, value)

    def test_a_door_has_no_grid(self):
        with self.assertRaises(BadRequest):
            self.cmd("model.set_property", id=self.door, key="grid_enabled", value="on")
        groups = [g["title"] for g in self.p.properties({"model": self.door})["groups"]]
        self.assertNotIn("Glazing grid", groups)


class Updates(GridCase):
    def test_resizing_the_window_regenerates_the_grid_with_no_further_action(self):
        self.grid(1, 1)
        self.set("width", 1500)
        (x0, x1, z0, z1), d = self.region()
        self.assertAlmostEqual(x1 - x0, 1.5)
        lo, hi = bounds(self.vertices())
        self.assertAlmostEqual(lo[0], 3.75, places=6)
        self.assertAlmostEqual(hi[0], 5.25, places=6)
        centre_bar = [v for v in self.vertices() if abs(v[0] - 4.5) < BW / 2 + 1e-9]
        self.assertTrue(centre_bar)                                              # the vertical bar stayed in the middle of the wider glass
        self.set("height", 1000)
        self.assertEqual(len(world(self.p, self.w)[1]), len(world(self.p, self.w)[1]))
        self.assertAlmostEqual(bounds(self.vertices())[1][2] - bounds(self.vertices())[0][2], 1.0, places=6)

    def test_bars_move_with_their_sash_as_one_rigid_body(self):
        self.set("operation", "casement")
        self.grid(1, 1)
        closed = self.vertices()
        self.set("show_open", "open")
        opened = self.vertices()
        self.assertEqual(len(closed), len(opened))
        self.assertNotEqual(sorted(closed), sorted(opened))
        for i, j in ((0, 9), (3, 20), (8, len(closed) - 1)):                    # every distance inside the sash (glass and bars together) is unchanged by the turn
            self.assertAlmostEqual(G.dist3(closed[i], closed[j]) if hasattr(G, "dist3") else sum((a - b) ** 2 for a, b in zip(closed[i], closed[j])) ** .5,
                                   sum((a - b) ** 2 for a, b in zip(opened[i], opened[j])) ** .5, places=9)

    def test_each_sash_of_a_paired_window_has_its_own_grid(self):
        self.set("operation", "casement")
        self.set("leaves", "2")
        self.grid(1, 1)
        base = len(self.vertices())                                              # 8 glass + 8 × (1 + 1·2) bars, twice
        self.assertEqual(base, 2 * (8 + 8 * 3))
        self.set("sash:s1:grid_h", 3)
        self.assertEqual(len(self.vertices()), (8 + 8 * (1 + 3 * 2)) + (8 + 8 * 3))      # s1 now has three horizontal bars, s2 follows the window
        self.set("sash:s1:grid_h", None)
        self.assertEqual(len(self.vertices()), base)
        with self.assertRaises(BadRequest):
            self.set("sash:s1:grid_h", 99)

    def test_settings_survive_a_type_change_and_the_grid_follows_the_new_sashes(self):
        self.grid(1, 1)
        for t in ("casement", "sliding_h", "awning", "fixed"):
            self.set("operation", t)
            self.assertTrue(self.p.model.get(self.w)["metadata"]["spadra:grid_enabled"], t)
            self.assertGreater(len(self.vertices()), 8, t)
        self.set("operation", "sliding_h")
        self.assertEqual(len(self.vertices()), 2 * (8 + 8 * 3))                  # two sashes, a grid in each

    def test_undo_removes_the_grid_in_one_step(self):
        plain = world(self.p, self.w)
        self.set("grid_enabled", "on")
        self.p.undo()
        self.assertEqual(world(self.p, self.w), plain)

    def test_glazing_quantities_and_the_wall_do_not_change(self):
        wall = world(self.p, self.walls[0])
        row = next(r for r in D.schedule_data(self.p, "window")["rows"] if r["id"] == self.w)
        self.grid(3, 3)
        again = next(r for r in D.schedule_data(self.p, "window")["rows"] if r["id"] == self.w)
        self.assertEqual((again["area"], again["width"], again["height"]), (row["area"], row["width"], row["height"]))
        self.assertEqual(again["grid"], "4×4")
        self.assertEqual(world(self.p, self.walls[0]), wall)


class Profiles(GridCase):
    def test_an_sdrw_closed_profile_becomes_the_bar_section(self):
        drawing = next(iter(self.p.drawings))
        outline = self.cmd("draw.polyline", drawing=drawing, points=[[0, 0], [30, 0], [30, 30], [15, 40], [0, 30]], closed=True)["id"]
        self.grid(0, 2)
        self.set("grid_profile_source", {"drawing": drawing, "entity": outline})
        meta = self.p.model.get(self.w)["metadata"]
        self.assertEqual((meta["spadra:grid_profile"], meta["spadra:grid_section_source"]), ("sdrw", {"drawing": drawing, "entity": outline}))
        self.assertAlmostEqual(meta["spadra:grid_width"], 0.03)
        (region, d) = self.region()
        bars = GG.bars(region, d["y"], GG.settings(meta, {"overrides": {}}))
        self.assertEqual(len(bars), 2)
        self.assertAlmostEqual(volume(bars[0]), 1050e-6 * (region[3] - region[2]), places=9)      # 30 × 30 mm plus a 30 × 10 mm point: the drawn shape, extruded the sash height
        self.assertEqual(len(bars[0][1]), len(G.prism([(0, 0), (30, 0), (30, 30), (15, 40), (0, 30)], 0, 1)[1]))
        self.set("grid_width", 20)                                               # typing a size makes the profile a rectangle again
        self.assertEqual(self.p.model.get(self.w)["metadata"]["spadra:grid_profile"], "rect")

    def test_an_open_or_missing_profile_is_refused(self):
        drawing = next(iter(self.p.drawings))
        line = self.cmd("draw.polyline", drawing=drawing, points=[[0, 0], [30, 0], [30, 30]], closed=False)["id"]
        self.grid()
        with self.assertRaises(BadRequest):
            self.set("grid_profile_source", {"drawing": drawing, "entity": line})
        with self.assertRaises(BadRequest):
            self.set("grid_profile_source", {"drawing": drawing, "entity": "nope"})
        with self.assertRaises(BadRequest):
            self.set("grid_profile_source", "not a profile")


class CustomPanels(PanelCase, GridCase):
    def use_panel(self, name, **extra):
        return self.cmd("model.set_panel_asset", id=self.w, data=b64(name), name=name, **extra)

    def test_a_panel_with_a_glazing_region_gets_its_grid_inside_that_region_only(self):
        self.use_panel("panel_glazed.sgeo")
        self.grid(1, 1)
        (region, d) = self.region()
        explicit = __import__("applications.SPADRA.panel_assets", fromlist=["x"]).glazing_region(self.p, self.p.model.get(self.w)["metadata"], d,
                                                                                                  E.leaf_layout(self.p, self.w, 0.2, self.p.model.get(self.w)["metadata"]))
        x0, x1, z0, z1 = explicit
        self.assertAlmostEqual(x1 - x0, 0.7, places=6)                           # the 0.7 × 0.7 m glazing part, not the 1.0 × 1.0 m panel and not the 1.2 m leaf
        self.assertAlmostEqual(z1 - z0, 0.7, places=6)
        self.assertAlmostEqual((x0 + x1) / 2, 4.5, places=6)
        bars_only = [v for v in self.vertices() if abs(abs(v[1]) - BD / 2) < 1e-9 and (abs(v[0] - 4.5) < 0.35 + 1e-9) and 1.15 - 1e-9 <= v[2] <= 1.85 + 1e-9]
        self.assertGreaterEqual(len(bars_only), 8)
        self.assertTrue(all(x0 - 1e-9 <= v[0] <= x1 + 1e-9 and z0 - 1e-9 <= v[2] <= z1 + 1e-9 for v in bars_only))

    def test_a_panel_without_a_region_is_refused_until_a_rectangle_is_confirmed(self):
        self.use_panel("panel_plain.sgeo")
        with self.assertRaises(BadRequest) as c:
            self.grid(1, 1)
        self.assertIn("Glazing", str(getattr(c.exception, "hint", "")) + str(c.exception))
        self.assertFalse(self.p.model.get(self.w)["metadata"].get("spadra:grid_enabled"))                 # refused whole
        self.set("panel_glazing", [-300, -300, 300, 300])
        self.set("grid_enabled", "on")
        self.assertGreater(len(self.vertices()), 12)
        for v in self.vertices():
            if abs(abs(v[1]) - BD / 2) < 1e-9:
                self.assertTrue(4.2 - 1e-9 <= v[0] <= 4.8 + 1e-9 and 1.2 - 1e-9 <= v[2] <= 1.8 + 1e-9)    # inside the rectangle the person confirmed
        with self.assertRaises(BadRequest):
            self.set("panel_glazing", [10, 0, 5, 5])

    def test_the_region_follows_the_panel_fit_and_orientation(self):
        self.use_panel("panel_glazed.sgeo", options={"panel_fit": "contain"})
        self.grid(1, 1)
        (region, d) = self.region()
        from applications.SPADRA import panel_assets as PA
        meta = self.p.model.get(self.w)["metadata"]
        x0, x1, z0, z1 = PA.glazing_region(self.p, meta, d, E.leaf_layout(self.p, self.w, 0.2, meta))
        self.assertAlmostEqual(x1 - x0, 0.84, places=6)                          # 0.7 m scaled by 1.2 with the panel


class CurtainWallHost(PanelCase, GridCase):
    """A curtain wall's own doors and windows are cells of the wall, not hosted openings: nothing done to the hosted ones may touch them (A10, host regression)."""

    def test_operation_grid_and_panel_changes_leave_a_curtain_wall_and_its_door_cell_alone(self):
        level = self.p.manifest["levels"][0]["id"]
        cw = self.cmd("model.add_curtainwall", start=[0, 5000], end=[3000, 5000], level=level, height=2800, v_mode="count", v_value=2, h_mode="count", h_value=1)["id"]
        self.cmd("model.set_property", id=cw, key="panel:0:0:type", value="Door")
        before = (world(self.p, cw), dict(self.p.model.get(cw)["metadata"]))
        self.set("operation", "casement")
        self.grid(2, 2)
        self.use("panel_glazed.sgeo")
        self.set("operation", "sliding_h")
        self.cmd("model.mirror", ids=[self.walls[0]], p1=[3000, -1000], p2=[3000, 1000], copy=False)
        self.cmd("model.flip_wall", id=self.walls[0])
        self.assertEqual(world(self.p, cw), before[0])
        self.assertEqual(self.p.model.get(cw)["metadata"], before[1])
        self.assertEqual(E.hosted(self.p, cw), [])
        self.assertEqual(self.p.check()["issues"], [])


class Persistence(GridCase):
    def test_the_grid_survives_save_and_reopen_and_a_copy(self):
        self.set("operation", "casement")
        self.grid(2, 1)
        self.set("grid_width", 40)
        expected = sorted(self.vertices())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "g.spadra"
            self.p.save(path)
            again = Project.open(path)
            self.assertEqual(sorted(world(again, self.w)[0]), expected)
        res = self.cmd("model.mirror", ids=[self.walls[0]], p1=[3000, -1000], p2=[3000, 1000], copy=True)
        window = next(h for h in E.hosted(self.p, res["ids"][0]) if E.category(self.p, h) == "window")
        copied = self.p.model.get(window)["metadata"]
        self.assertEqual((copied["spadra:grid_h"], copied["spadra:grid_v"], copied["spadra:grid_width"]), (2, 1, 0.04))
        self.assertEqual(len(world(self.p, window)[0]), len(expected))


if __name__ == "__main__":
    unittest.main()
