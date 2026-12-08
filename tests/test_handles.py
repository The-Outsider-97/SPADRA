"""Handles on doors, windows and the fields of a curtain wall: they are part of the host's mesh (so they move, turn, open and undo with it), they are the right way round,
they follow the family of the window, and a custom handle file can be used."""
from __future__ import annotations

import base64
import unittest
from pathlib import Path

from applications.SPADRA import curtainwall as CW
from applications.SPADRA import elements as E
from applications.SPADRA import panel_assets as PA
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest

LIBRARY = Path(__file__).resolve().parent.parent / "library" / "models"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Handles")
        self.lv = self.p.manifest["levels"][0]["id"]

    def cmd(self, op, **params):
        return self.p.execute(op, params)["result"]

    def volumes(self, oid):
        """The signed volume (cm³) of the body and of the handles of an element that carries both."""
        g = self.p.model.get(oid)["geometry"]
        if "vertices" not in g:                                              # a plain box: no handle, no mesh
            return None, 0, 0
        v, f = g["vertices"], g["faces"]
        n = int(E.meta_of(self.p, oid).get("spadra:handle_faces") or 0)
        return round(PA._signed_volume(v, f[:len(f) - n]) * 1e6), round(PA._signed_volume(v, f[len(f) - n:]) * 1e6) if n else 0, n


class WallHosted(Base):
    def setUp(self) -> None:
        super().setUp()
        self.w = self.cmd("model.add_wall", start=[0, 0], end=[6000, 0], level=self.lv, height=3.0, thickness=300)["id"]
        self.door = self.cmd("model.add_door", wall=self.w, point=[1500, 0], width=900, height=2100)["id"]
        self.win = self.cmd("model.add_window", wall=self.w, point=[4000, 0], width=1200, height=1200)["id"]

    def test_a_door_gets_a_lever_on_both_faces_and_it_is_solid(self):
        before = self.volumes(self.door)
        self.assertEqual(before[2], 0)
        self.cmd("model.add_handle", ids=[self.door])
        body, handle, n = self.volumes(self.door)
        self.assertGreater(n, 0)
        self.assertGreater(body, 0)                                          # the leaf is whole (a closed solid), with the handles after it
        self.assertGreater(handle, 0)                                        # faces look out: a positive volume

    def test_sides_and_types_change_the_handle_but_never_its_orientation(self):
        for kind in ("lever", "knob"):
            sizes = {}
            for sides in ("both", "interior", "exterior"):
                for direction in ("hinge", "free"):
                    self.cmd("model.add_handle", ids=[self.door], type=kind, sides=sides, direction=direction)
                    _, handle, n = self.volumes(self.door)
                    self.assertGreater(handle, 0, (kind, sides, direction))
                    sizes[(sides, direction)] = handle
            self.assertAlmostEqual(sizes[("both", "hinge")], 2 * sizes[("interior", "hinge")], delta=2)

    def test_remove_and_undo(self):
        self.cmd("model.add_handle", ids=[self.door])
        self.cmd("model.remove_handle", ids=[self.door])
        self.assertEqual(self.volumes(self.door)[2], 0)
        self.p.undo()
        self.assertGreater(self.volumes(self.door)[2], 0)

    def test_a_handle_turns_with_an_open_door(self):
        self.cmd("model.add_handle", ids=[self.door])
        verts = self.p.model.get(self.door)["geometry"]["vertices"]
        closed = self.p.model.get(self.door)["transform"]
        self.cmd("model.set_property", id=self.door, key="show_open", value=True)
        self.assertNotEqual(closed, self.p.model.get(self.door)["transform"])        # the leaf and its handles are one mesh: they turn about the hinge together
        self.assertEqual(verts, self.p.model.get(self.door)["geometry"]["vertices"])
        self.assertGreater(self.volumes(self.door)[1], 0)

    def test_every_window_family_carries_one_and_a_fixed_window_says_so(self):
        r = self.cmd("model.add_handle", ids=[self.win])
        self.assertEqual(r["not_drawn"], [self.win])                         # a fixed window has no sash
        self.assertIn("fixed window", r["note"])
        for op in ("casement", "tilt_turn", "awning", "hopper", "sliding_h", "sliding_v"):
            self.cmd("model.set_property", id=self.win, key="operation", value=op)
            self.cmd("model.add_handle", ids=[self.win])
            for shown in (False, True):
                self.cmd("model.set_property", id=self.win, key="show_open", value=shown)
                body, handle, n = self.volumes(self.win)
                self.assertGreater(n, 0, (op, shown))
                self.assertGreater(handle, 0, (op, shown))

    def test_a_door_refuses_a_window_handle_and_a_window_a_knob_is_fine(self):
        with self.assertRaises(BadRequest):
            self.cmd("model.add_handle", ids=[self.door], type="cockspur")
        self.cmd("model.set_property", id=self.win, key="operation", value="casement")
        self.cmd("model.add_handle", ids=[self.win], type="cockspur")
        self.assertGreater(self.volumes(self.win)[2], 0)

    def test_the_properties_show_the_handle_group(self):
        groups = {g["title"]: g for g in self.p.properties({"model": self.door})["groups"]}
        self.assertEqual([r["key"] for r in groups["Handle"]["rows"]], ["handle_type"])
        self.cmd("model.add_handle", ids=[self.door])
        keys = [r["key"] for r in {g["title"]: g for g in self.p.properties({"model": self.door})["groups"]}["Handle"]["rows"]]
        for k in ("handle_sides", "handle_height", "handle_edge", "handle_direction", "handle_scale", "handle_material"):
            self.assertIn(k, keys)

    def test_a_custom_handle_file_is_used_and_kept_in_the_project(self):
        raw = (LIBRARY / "Door handle - lever.sgeo").read_bytes()
        self.cmd("model.add_handle", ids=[self.door], data=base64.b64encode(raw).decode(), name="lever.sgeo")
        self.assertEqual(len(self.p.manifest["handle_assets"]), 1)
        self.assertGreater(self.volumes(self.door)[1], 0)
        self.cmd("model.remove_handle", ids=[self.door])
        self.assertFalse(self.p.manifest["handle_assets"])                   # nothing uses it any more

    def test_a_handle_that_is_not_a_handle_is_refused(self):
        with self.assertRaises(BadRequest):
            self.cmd("model.add_handle", ids=[self.door], type="spanner")


class CurtainWallFields(Base):
    def setUp(self) -> None:
        super().setUp()
        self.cw = self.cmd("model.add_curtainwall", start=[0, 0], end=[6000, 0], level=self.lv, height=3000)["id"]

    def members(self, kind, cell=None):
        return [q for q in CW.members(self.p, E.meta_of(self.p, self.cw)) if q["kind"] == kind and (cell is None or q["cell"] == cell)]

    def test_a_door_field_takes_a_handle_and_the_colour_run_is_the_handles(self):
        self.cmd("model.set_property", id=self.cw, key="panel:0:0:type", value="Door")
        self.cmd("model.add_handle", ids=[self.cw], col=0, row=0)
        held = self.members("handle", "0,0")
        self.assertEqual(len(held), 1)
        self.assertGreater(held[0]["volume"], 0)
        meta = E.meta_of(self.p, self.cw)
        faces = len(self.p.model.get(self.cw)["geometry"]["faces"])
        runs = CW.part_colors(self.p, meta, faces)
        self.assertEqual(sum(r["count"] for r in runs), faces)
        self.assertEqual(runs[-1]["color"], held[0]["color"])

    def test_a_double_door_has_a_handle_on_each_leaf_and_an_open_one_turns(self):
        self.cmd("model.set_property", id=self.cw, key="panel:0:0:type", value="Door")
        self.cmd("model.set_property", id=self.cw, key="panel:0:0:door_type", value="Double Door")
        self.cmd("model.add_handle", ids=[self.cw], col=0, row=0)
        closed = self.members("handle", "0,0")[0]
        self.cmd("model.set_property", id=self.cw, key="panel:0:0:show_open", value="open")
        opened = self.members("handle", "0,0")[0]
        self.assertEqual(len(closed["mesh"][1]), len(opened["mesh"][1]))
        self.assertNotEqual(closed["mesh"][0], opened["mesh"][0])
        self.assertGreater(opened["volume"], 0)

    def test_a_sliding_door_takes_no_hinged_handle(self):
        self.cmd("model.set_property", id=self.cw, key="panel:0:0:type", value="Door")
        self.cmd("model.set_property", id=self.cw, key="panel:0:0:door_type", value="Sliding Door")
        self.cmd("model.add_handle", ids=[self.cw], col=0, row=0)
        self.assertEqual(self.members("handle", "0,0"), [])

    def test_a_window_field_handle_follows_its_family(self):
        self.cmd("model.set_property", id=self.cw, key="panel:1:1:type", value="Window")
        self.cmd("model.add_handle", ids=[self.cw], col=1, row=1)
        self.assertEqual(self.members("handle", "1,1"), [])                  # fixed: no sash
        for op in ("casement", "tilt_turn", "awning", "hopper", "sliding_h", "sliding_v"):
            self.cmd("model.set_property", id=self.cw, key="panel:1:1:win_operation", value=op)
            held = self.members("handle", "1,1")
            self.assertEqual(len(held), 1, op)
            self.assertGreater(held[0]["volume"], 0, op)

    def test_a_wall_wide_handle_reaches_every_door_and_window_field(self):
        self.cmd("model.set_property", id=self.cw, key="panel:0:0:type", value="Door")
        self.cmd("model.set_property", id=self.cw, key="panel:2:1:type", value="Window")
        self.cmd("model.set_property", id=self.cw, key="panel:2:1:win_operation", value="casement")
        self.cmd("model.add_handle", ids=[self.cw])
        self.assertEqual(sorted(q["cell"] for q in self.members("handle")), ["0,0", "2,1"])
        self.cmd("model.add_handle", ids=[self.cw], col=0, row=0, type="none")           # one field opts out
        self.assertEqual([q["cell"] for q in self.members("handle")], ["2,1"])

    def test_a_door_field_refuses_a_window_handle_and_remove_clears_it(self):
        self.cmd("model.set_property", id=self.cw, key="panel:0:0:type", value="Door")
        with self.assertRaises(BadRequest):
            self.cmd("model.add_handle", ids=[self.cw], col=0, row=0, type="cockspur")
        self.cmd("model.add_handle", ids=[self.cw], col=0, row=0)
        self.cmd("model.remove_handle", ids=[self.cw], col=0, row=0)
        self.assertEqual(self.members("handle"), [])

    def test_handles_are_not_counted_as_frame_or_glazing(self):
        self.cmd("model.set_property", id=self.cw, key="panel:0:0:type", value="Door")
        before = CW.quantities(self.p, self.cw)
        self.cmd("model.add_handle", ids=[self.cw], col=0, row=0)
        after = CW.quantities(self.p, self.cw)
        for k in ("frame_members", "frame_length", "glazing_area", "door_leaf_area", "door_leaves"):
            self.assertEqual(before[k], after[k], k)
        volumes = {r["material"]: r["volume_m3"] for r in CW.material_volumes(self.p, self.cw)}
        self.assertGreater(volumes["Steel"], 0)                              # the handle's own material is listed

    def test_the_field_properties_show_the_handle(self):
        self.cmd("model.set_property", id=self.cw, key="panel:0:0:type", value="Door")
        keys = [r.get("key") for r in CW.component_properties(self.p, self.cw, "cell:0,0")["top"]]
        self.assertIn("panel:0:0:handle_type", keys)
        self.assertIn("panel:0:0:panel_asset", keys)


if __name__ == "__main__":
    unittest.main()
