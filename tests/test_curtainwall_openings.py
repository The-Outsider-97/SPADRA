"""Windows that open, glazing grids and custom panels in the fields of a curtain wall: the same functions as a window or a door in a wall, from the same modules, so a
field behaves as a window does (the families, their limits and their motions, the bars, a panel file that must fit) and nothing about the old fixed glass changes."""
from __future__ import annotations

import base64
import unittest
from pathlib import Path

from applications.SPADRA import curtainwall as CW
from applications.SPADRA import elements as E
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest

LIBRARY = Path(__file__).resolve().parent.parent / "library" / "models"


def asset(name: str) -> str:
    return base64.b64encode((LIBRARY / name).read_bytes()).decode()


class Fields(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("CW openings")
        lv = self.p.manifest["levels"][0]["id"]
        self.cw = self.cmd("model.add_curtainwall", start=[0, 0], end=[6000, 0], level=lv, height=3000)["id"]
        self.key = "panel:1:1:"

    def cmd(self, op, **params):
        return self.p.execute(op, params)["result"]

    def prop(self, key, value, field=True):
        return self.cmd("model.set_property", id=self.cw, key=(self.key + key) if field else key, value=value)

    def members(self, kind=None, cell="1,1"):
        return [q for q in CW.members(self.p, E.meta_of(self.p, self.cw)) if (kind is None or q["kind"] == kind) and q["cell"] == cell]

    def box(self, parts):
        vs = [v for q in parts for v in q["mesh"][0]]
        return [min(v[i] for v in vs) for i in range(3)] + [max(v[i] for v in vs) for i in range(3)]

    def window(self, op=None):
        self.prop("type", "Window")
        if op:
            self.prop("win_operation", op)

    # -- nothing changes for what was there ---------------------------------------------------------------------------
    def test_a_plain_window_field_is_still_one_sheet_of_glass(self):
        before = [(q["kind"], q["id"], len(q["mesh"][1])) for q in CW.members(self.p, E.meta_of(self.p, self.cw))]
        self.window()
        self.assertEqual([(q["kind"], q["id"], len(q["mesh"][1])) for q in CW.members(self.p, E.meta_of(self.p, self.cw))], before)

    # -- operation ---------------------------------------------------------------------------------------------------
    def test_every_family_builds_its_sashes_and_the_glass_sits_inside_the_ring(self):
        expected = {"casement": 1, "tilt_turn": 1, "awning": 1, "hopper": 1, "sliding_h": 2, "sliding_v": 2}
        self.window()
        for op, sashes in expected.items():
            self.prop("win_operation", op)
            glass = self.members("glass")
            self.assertEqual(len(glass), sashes, op)
            rings = [q for q in self.members("frame") if q["role"] == "sash"]
            self.assertEqual(len(rings), 4 * sashes, op)
            for pane in glass:
                self.assertGreater(pane["area"], 0)

    def test_a_pair_of_casements_and_the_leaf_count_limit(self):
        self.window("casement")
        self.prop("win_leaves", 2)
        self.assertEqual(len(self.members("glass")), 2)
        with self.assertRaises(BadRequest) as ctx:
            self.prop("win_leaves", 3)
        self.assertIn("at most 2", str(ctx.exception))
        self.assertEqual(len(self.members("glass")), 2)                       # refused: nothing changed

    def test_an_open_sash_moves_by_its_own_motion_and_closing_it_puts_it_back(self):
        self.window("casement")
        closed = self.box(self.members("glass"))
        self.prop("win_show_open", "open")
        opened = self.box(self.members("glass"))
        self.assertNotEqual([round(c, 4) for c in closed], [round(c, 4) for c in opened])
        self.prop("win_show_open", "closed")
        self.assertEqual([round(c, 6) for c in self.box(self.members("glass"))], [round(c, 6) for c in closed])

    def test_an_opening_angle_outside_the_family_is_refused_with_the_limit(self):
        self.window("casement")
        self.prop("win_show_open", "open")
        with self.assertRaises(BadRequest) as ctx:
            self.prop("win_opening_angle", 175)
        self.assertTrue("170" in str(ctx.exception) or "angle" in str(ctx.exception))

    def test_a_sliding_sash_travels_along_the_wall(self):
        self.window("sliding_h")
        closed = self.box([q for q in self.members("glass")])
        self.prop("win_show_open", "open")
        opened = self.box(self.members("glass"))
        self.assertGreater(opened[3] - opened[0], 0)
        self.assertNotEqual([round(c, 4) for c in closed], [round(c, 4) for c in opened])
        self.assertAlmostEqual(closed[1], opened[1], places=6)                # across the wall nothing moves

    def test_a_fixed_window_refuses_motion_settings_like_a_window_in_a_wall(self):
        self.window()
        with self.assertRaises(BadRequest):
            self.prop("win_opening_angle", 30)

    # -- grid ---------------------------------------------------------------------------------------------------------
    def test_a_glazing_grid_adds_bars_and_the_counts_are_checked(self):
        self.window()
        self.prop("win_grid_enabled", "on")
        self.prop("win_grid_h", 2)
        self.prop("win_grid_v", 3)
        bars = [q for q in self.members("frame") if q["role"] == "bar"]
        self.assertGreaterEqual(len(bars), 5)                                 # at least one bar for each of the 2 + 3 lines
        for bar in bars:
            self.assertGreater(bar["volume"], 0)
        with self.assertRaises(BadRequest):
            self.prop("win_grid_h", -1)
        with self.assertRaises(BadRequest):
            self.prop("win_grid_v", "many")
        self.prop("win_grid_enabled", "off")
        self.assertEqual([q for q in self.members("frame") if q["role"] == "bar"], [])

    def test_bars_move_with_the_sash(self):
        self.window("awning")
        self.prop("win_grid_enabled", "on")
        closed = self.box([q for q in self.members("frame") if q["role"] == "bar"])
        self.prop("win_show_open", "open")
        opened = self.box([q for q in self.members("frame") if q["role"] == "bar"])
        self.assertNotEqual([round(c, 4) for c in closed], [round(c, 4) for c in opened])

    def test_bars_and_rings_are_not_grid_members_in_the_quantities(self):
        before = CW.quantities(self.p, self.cw)
        self.window("casement")
        self.prop("win_grid_enabled", "on")
        after = CW.quantities(self.p, self.cw)
        self.assertEqual((before["frame_members"], before["frame_length"]), (after["frame_members"], after["frame_length"]))
        self.assertGreater(after["by_role"]["sash"]["count"], 0)
        self.assertGreater(after["by_role"]["bar"]["count"], 0)

    # -- wall-wide defaults and per-field overrides -------------------------------------------------------------------
    def test_the_walls_default_reaches_every_window_field_and_a_field_can_differ(self):
        for cell in ("0,1", "1,1", "2,1"):
            c, r = cell.split(",")
            self.prop(f"panel:{c}:{r}:type", "Window", field=False)
        self.prop("win_operation", "awning", field=False)
        for cell in ("0,1", "1,1", "2,1"):
            self.assertEqual(len(self.members("glass", cell)), 1)
            self.assertEqual(len([q for q in self.members("frame", cell) if q["role"] == "sash"]), 4, cell)
        self.prop("win_operation", "fixed")                                    # this field alone goes back to fixed
        self.assertEqual([q for q in self.members("frame", "1,1") if q["role"] == "sash"], [])
        self.assertEqual(len([q for q in self.members("frame", "2,1") if q["role"] == "sash"]), 4)

    # -- custom panels ------------------------------------------------------------------------------------------------
    def test_a_custom_panel_is_the_sash_and_removing_it_clears_the_project(self):
        self.window("casement")
        r = self.cmd("model.set_panel_asset", ids=[self.cw], col=1, row=1, data=asset("Door panel - glazed.sgeo"), name="glazed.sgeo")
        self.assertEqual(r["asset"]["name"], "glazed")
        self.assertEqual(len(self.p.manifest.get("panel_assets")), 1)
        self.assertEqual([q["role"] for q in self.members("frame") if q["role"] == "sash"], [])   # the file is the whole sash: no generated ring
        self.cmd("model.set_panel_asset", ids=[self.cw], col=1, row=1, asset=None)
        self.assertFalse(self.p.manifest.get("panel_assets"))
        self.assertEqual(len([q for q in self.members("frame") if q["role"] == "sash"]), 4)

    def test_a_custom_leaf_in_a_door_field_and_it_stays_inside_the_field(self):
        self.cmd("model.set_property", id=self.cw, key="panel:1:0:type", value="Door")             # a door stands on the floor: the bottom row
        self.cmd("model.set_panel_asset", ids=[self.cw], col=1, row=0, data=asset("Door panel - four panel.sgeo"), name="four.sgeo")
        leaf = self.members("door", "1,0")[0]
        cell = next(c for c in CW.cells(CW.spec(E.meta_of(self.p, self.cw))) if c["key"] == "1,0")
        lo = self.box([leaf])
        self.assertGreaterEqual(lo[0], cell["u0"] - 1e-6)
        self.assertLessEqual(lo[3], cell["u1"] + 1e-6)
        self.assertLessEqual(lo[5], cell["z1"] + 1e-6)

    def test_a_panel_is_refused_on_a_field_that_cannot_take_one(self):
        self.prop("type", "Opaque panel")
        with self.assertRaises(BadRequest):
            self.cmd("model.set_panel_asset", ids=[self.cw], col=1, row=1, data=asset("Door panel - glazed.sgeo"), name="g.sgeo")
        self.assertFalse(self.p.manifest.get("panel_assets"))

    def test_a_file_that_is_not_a_panel_changes_nothing(self):
        self.window("casement")
        with self.assertRaises(BadRequest):
            self.cmd("model.set_panel_asset", ids=[self.cw], col=1, row=1, data=base64.b64encode(b"not a panel").decode(), name="x.sgeo")
        self.assertFalse(self.p.manifest.get("panel_assets"))

    # -- undo, properties, the rest of the wall -----------------------------------------------------------------------
    def test_undo_restores_the_field(self):
        self.window()
        before = len(self.p.model.get(self.cw)["geometry"]["faces"])
        self.prop("win_operation", "casement")
        self.assertGreater(len(self.p.model.get(self.cw)["geometry"]["faces"]), before)
        self.p.undo()
        self.assertEqual(len(self.p.model.get(self.cw)["geometry"]["faces"]), before)

    def test_the_properties_offer_the_controls_of_the_family(self):
        self.window("casement")
        keys = [r.get("key") for r in CW.component_properties(self.p, self.cw, "cell:1,1")["top"]]
        for k in ("win_operation", "win_hand", "win_open_direction", "win_opening_angle", "win_show_open", "win_grid_enabled", "panel_asset", "handle_type"):
            self.assertIn(self.key + k, keys)
        self.prop("win_operation", "sliding_h")
        keys = [r.get("key") for r in CW.component_properties(self.p, self.cw, "cell:1,1")["top"]]
        self.assertNotIn(self.key + "win_hand", keys)
        self.assertIn(self.key + "win_active", keys)
        titles = [g["title"] for g in self.p.properties({"model": self.cw})["groups"]]
        self.assertIn("Window fields (default)", titles)
        self.assertIn("Handles (default)", titles)

    def test_the_parts_colours_still_add_up_and_the_drawings_still_build(self):
        self.window("tilt_turn")
        self.prop("win_grid_enabled", "on")
        self.cmd("model.add_handle", ids=[self.cw], col=1, row=1)
        meta = E.meta_of(self.p, self.cw)
        faces = len(self.p.model.get(self.cw)["geometry"]["faces"])
        self.assertEqual(sum(r["count"] for r in CW.part_colors(self.p, meta, faces)), faces)
        self.assertEqual(sum(r["count"] for r in meta["spadra:component_faces"]), faces)
        self.assertTrue(CW.world_members(self.p, self.cw))
        self.assertTrue(CW.cut_parts(self.p, self.cw) is not None)

    def test_moving_the_wall_keeps_the_fields_as_they_are(self):
        self.window("casement")
        self.prop("win_show_open", "open")
        before = [len(q["mesh"][1]) for q in self.members()]
        self.cmd("model.move", id=self.cw, dx=1.0, dy=2.0, dz=0.0)
        self.assertEqual([len(q["mesh"][1]) for q in self.members()], before)


if __name__ == "__main__":
    unittest.main()
