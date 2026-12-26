"""Curtain walls: connections, openings, spacing, and doors under a roof."""
from __future__ import annotations

import base64
import math
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import attachments as AT, curtainwall as CW, elements as E, geometry as G
from applications.SPADRA.project import NS, Project
from applications.SPADRA.tests.harness import ServerCase
from applications.tools.errors import BadRequest


# ----------------------------------------------------------------------------------------------------
# curtainwall connections
# Curtain walls that know their surroundings (issue sheet 11-11-2026, items 3 and 4): parts that can be picked and edited one by one, a base that stands on
# the floor's top surface, a top attached to a roof, ends hosted by walls, connected runs drawn in one go, the four corners (L, Quad, Trapezoid, V) and door
# leaves opened in 3D.
class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Curtain wall connections")
        self.l0, self.l1, self.lr = (l["id"] for l in self.p.manifest["levels"])

    def cmd(self, op, **params):
        return self.p.execute(op, params)["result"]

    def cw(self, **kw):
        params = {"start": [0, 0], "end": [6000, 0], "level": self.l0, "height": 3000, **kw}
        return self.cmd("model.add_curtainwall", **params)

    def meta(self, oid):
        return E.meta_of(self.p, oid)

    def scene(self, oid):
        return next(o for o in self.p.scene_data()["objects"] if o["id"] == oid)

    def closed(self, oid):
        o = self.scene(oid)
        return G.is_closed((o["vertices"], o["faces"]))


class Parts(Case):
    def test_every_face_belongs_to_a_named_part_and_a_point_picks_the_part_under_it(self):
        oid = self.cw()["id"]
        o = self.scene(oid)
        self.assertEqual(sum(r["count"] for r in o["components"]), len(o["faces"]))
        ids = {r["id"] for r in o["components"]}
        self.assertTrue({"v:start", "v:end", "h:bottom", "h:top", "cell:0,0"} <= ids)
        sp = CW.spec(self.meta(oid))
        V, Hh = CW.axes(sp, "v"), CW.axes(sp, "h")
        mid_u = (V[0] + V[1]) / 2
        self.assertEqual(CW.pick(self.p, oid, [mid_u, 0.0, 1.0])["part"], "cell:0,0")           # a point in the first field, 1 m up
        self.assertEqual(CW.pick(self.p, oid, [V[1], 0.0, 1.0])["part"], "v:0")                  # on the first mullion: the mullion, not the field
        self.assertEqual(CW.pick(self.p, oid, [mid_u, 0.0, Hh[1]])["part"], "h:0")
        self.assertEqual(CW.pick(self.p, oid, [mid_u, 0.0, 2.5])["part"], "cell:0,1")

    def test_a_picked_field_and_member_have_their_own_properties_that_edit_the_wall(self):
        oid = self.cw()["id"]
        panel = self.p.properties({"model": oid, "part": "cell:1,0"})
        keys = {r.get("key") for r in panel["top"]}
        self.assertIn("panel:1:0:type", keys)
        self.assertIn("Panel 2.1", panel["title"])
        self.cmd("model.set_property", id=oid, key="panel:1:0:type", value="Opaque panel")
        self.assertEqual(CW.cell_spec(CW.spec(self.meta(oid)), next(c for c in CW.cells(CW.spec(self.meta(oid))) if c["key"] == "1,0"))["type"], "Opaque panel")
        member = self.p.properties({"model": oid, "part": "v:0"})
        self.assertIn("Mullion 1", member["title"])
        self.cmd("model.set_property", id=oid, key="line:v:0", value="removed")
        self.assertTrue(CW.lines(CW.spec(self.meta(oid)), "v")[0]["removed"])
        self.p.undo()
        self.assertFalse(CW.lines(CW.spec(self.meta(oid)), "v")[0]["removed"])


class Floor(Case):
    def test_the_base_stands_on_the_floors_top_surface_and_follows_it(self):
        floor = self.cmd("model.add_floor", points=[[-1000, -1000], [8000, -1000], [8000, 5000], [-1000, 5000]], level=self.l0, thickness=300)["id"]
        self.cmd("model.set_property", id=floor, key="offset", value=200)                         # its top 200 mm above Level 0
        oid = self.cw()["id"]
        wall = self.cmd("model.add_wall", start=[0, 3000], end=[6000, 3000], level=self.l0, height=3, thickness=200)["id"]
        self.assertAlmostEqual(CW.base_z(self.p, self.meta(oid)), 0.2, places=9)
        self.assertAlmostEqual(self.p.model.world_bounds(oid)[0][2], 0.2, places=9)
        self.assertAlmostEqual(self.p.model.world_bounds(wall)[0][2], 0.2, places=9)              # the same for a wall
        self.cmd("model.set_property", id=floor, key="offset", value=350)
        self.assertAlmostEqual(self.p.model.world_bounds(oid)[0][2], 0.35, places=9)
        self.assertAlmostEqual(self.p.model.world_bounds(wall)[0][2], 0.35, places=9)
        self.cmd("model.set_property", id=oid, key="base_offset", value=50)                        # an offset of its own is kept above the floor
        self.assertAlmostEqual(self.p.model.world_bounds(oid)[0][2], 0.4, places=9)
        self.cmd("model.delete", id=floor)
        self.assertAlmostEqual(self.p.model.world_bounds(oid)[0][2], 0.4, places=9)               # the floor gone: it stays where it was
        self.assertIsNone(AT.base_attachment(self.meta(oid)))

    def test_a_floor_of_another_level_or_beside_it_is_not_its_floor(self):
        self.cmd("model.add_floor", points=[[-1000, -1000], [8000, -1000], [8000, 5000], [-1000, 5000]], level=self.l1, thickness=300)
        self.cmd("model.add_floor", points=[[10000, 0], [12000, 0], [12000, 2000], [10000, 2000]], level=self.l0, thickness=300)
        oid = self.cw()["id"]
        self.assertIsNone(AT.base_attachment(self.meta(oid)))


class Roof(Case):
    def setUp(self) -> None:
        super().setUp()
        self.roof = self.cmd("model.add_roof", points=[[-500, -2000], [6500, -2000], [6500, 2000], [-500, 2000]], level=self.l1, roof="gable", pitch=30, thickness=200)["id"]

    def test_the_top_follows_the_roofs_underside_and_nothing_enters_the_roof(self):
        oid = self.cw(start=[0, 0], end=[6000, 0], height=3000)["id"]
        self.cmd("model.attach_wall", ids=[oid, self.roof], to="roof")
        self.assertIsNone(self.meta(oid).get(f"{NS}:top_profile"))                                  # along the ridge the underside is level
        self.cmd("model.detach_wall", ids=[oid])
        across = self.cw(start=[3000, -1800], end=[3000, 1800], height=3000)["id"]
        self.cmd("model.attach_wall", ids=[across, self.roof], to="roof")
        prof = self.meta(across)[f"{NS}:top_profile"]
        self.assertEqual(len(prof), 3)                                                              # up to the ridge and down again
        self.assertTrue(self.closed(across))
        facets = E.roof_facets(self.p, self.meta(self.roof))
        for x, y, z in self.scene(across)["vertices"]:
            under = min(pl[0] * x + pl[1] * y + pl[2] for ring, pl in facets)                        # the underside is the lower of the two slopes
            self.assertLessEqual(z, max(pl[0] * x + pl[1] * y + pl[2] for ring, pl in facets) + 1e-6)
        ids = {r["id"] for r in self.scene(across)["components"]}
        self.assertIn("top", ids)
        self.assertNotIn("h:top", ids)
        self.cmd("model.set_property", id=self.roof, key="pitch", value=35)                         # the roof changes: the top follows
        self.assertNotEqual(self.meta(across)[f"{NS}:top_profile"], prof)
        self.assertTrue(self.closed(across))

    def test_a_door_field_the_roof_comes_down_into_is_refused(self):
        across = self.cw(start=[3000, -1800], end=[3000, 1800], height=3000, h_mode="count", h_value=0)["id"]
        self.cmd("model.set_property", id=across, key="panel:0:0:type", value="Door")
        with self.assertRaises(BadRequest):
            self.cmd("model.attach_wall", ids=[across, self.roof], to="roof")


class Hosts(Case):
    def test_an_end_on_a_wall_stays_on_its_face_when_the_wall_moves(self):
        wall = self.cmd("model.add_wall", start=[6000, -2000], end=[6000, 2000], level=self.l0, height=3, thickness=300)["id"]
        oid = self.cw(start=[0, 0], end=[6000, 0])["id"]
        self.assertEqual(self.meta(oid)[f"{NS}:end_hosts"]["end"]["wall"], wall)
        self.assertAlmostEqual(self.meta(oid)[f"{NS}:end"][0], 5.85, places=9)                     # pulled back to the face toward it
        self.cmd("model.move", id=wall, dx=0.5, dy=0)                                             # model.move takes metres
        self.assertAlmostEqual(self.meta(oid)[f"{NS}:end"][0], 6.35, places=9)
        self.cmd("model.set_property", id=wall, key="thickness", value=200)
        self.assertAlmostEqual(self.meta(oid)[f"{NS}:end"][0], 6.4, places=9)
        self.assertAlmostEqual(self.meta(oid)[f"{NS}:start"][0], 0.0, places=9)                    # the other end stays


class Corners(Case):
    def run_of(self, pts, **kw):
        return self.cw(points=pts, start=None, end=None, **kw)["ids"]

    def test_a_run_drawn_in_one_go_is_joined_and_each_corner_has_one_post(self):
        a, b, c = self.run_of([[0, 0], [5000, 0], [5000, 4000], [9000, 4000]])
        self.assertEqual(CW.links_of(self.meta(a))["end"], {"id": b, "end": "start"})
        posts = [q for oid in (a, b, c) for q in CW.spec(self.meta(oid))["corner_posts"]]
        self.assertEqual(len(posts), 2)                                                             # two junctions, one post each
        for oid in (a, b, c):
            self.assertTrue(self.closed(oid))
        j = CW._junction(self.p, a, "end")
        self.assertAlmostEqual(j["angle"], 90.0, places=9)
        self.assertEqual(CW.corner_type(j), "quad")
        ends = CW.spec(self.meta(a))["end_cond"]["end"]
        self.assertTrue(ends["suppress"])
        self.assertAlmostEqual(ends["setback"], 0.045, places=9)                                    # half the other wall's 90 mm frame
        roles = [q["id"] for q in CW.members(self.p, self.meta(a)) if q["kind"] == "frame"]
        self.assertNotIn("v:end", roles)                                                            # its own perimeter member is given up to the post

    def test_the_four_corners_are_built_where_their_angle_allows_and_refused_where_it_does_not(self):
        for angle, allowed in ((90, {"L", "quad", "trapezoid", "V"}), (45, {"L", "quad", "V"}), (160, {"trapezoid", "V"})):
            with self.subTest(angle=angle):
                t = math.radians(180 - angle)
                a, b = self.run_of([[0, 0], [4000, 0], [4000 + 3000 * math.cos(t), 3000 * math.sin(t)]])
                j = CW._junction(self.p, a, "end")
                self.assertAlmostEqual(j["angle"], angle, places=6)
                for kind in ("L", "quad", "trapezoid", "V"):
                    if kind in allowed:
                        self.cmd("model.set_curtainwall_corner", id=a, end="end", type=kind)
                        post = CW.spec(self.meta(min(a, b)))["corner_posts"][0]
                        self.assertEqual(post["type"], kind)
                        poly = [tuple(q) for q in post["poly"]]
                        self.assertTrue(G.is_simple_polygon(poly) and abs(G.signed_area(poly)) > 1e-5)
                        self.assertTrue(self.closed(a) and self.closed(b))
                    else:
                        with self.assertRaises(BadRequest):
                            self.cmd("model.set_curtainwall_corner", id=a, end="end", type=kind)
                for oid in (a, b):
                    self.cmd("model.delete", id=oid)

    def test_a_corner_is_kept_through_edits_saving_and_undo(self):
        a, b = self.run_of([[0, 0], [4000, 0], [4000, 3000]])
        self.cmd("model.set_curtainwall_corner", id=b, end="start", type="L", leg_a=150)
        self.cmd("model.set_property", id=a, key="length", value=3500)                              # the shared end moves: the neighbour's end goes with it
        self.assertAlmostEqual(math.dist(self.meta(a)[f"{NS}:end"], self.meta(b)[f"{NS}:start"]), 0.0, places=9)
        self.assertEqual(CW.corner_type(CW._junction(self.p, a, "end")), "L")
        self.cmd("model.move", id=b, dx=-0.2, dy=0)
        self.assertAlmostEqual(math.dist(self.meta(a)[f"{NS}:end"], self.meta(b)[f"{NS}:start"]), 0.0, places=9)
        self.assertEqual(CW.corner_type(CW._junction(self.p, a, "end")), "L")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "corners.spadra"
            self.p.save(path)
            again = Project.open(path)
            self.assertEqual(CW.corner_type(CW._junction(again, a, "end")), "L")
            self.assertEqual(CW.spec(E.meta_of(again, a))["corner_posts"] + CW.spec(E.meta_of(again, b))["corner_posts"],
                             CW.spec(self.meta(a))["corner_posts"] + CW.spec(self.meta(b))["corner_posts"])
        self.p.undo()
        self.p.undo()
        self.p.undo()
        self.assertEqual(CW.corner_type(CW._junction(self.p, a, "end")), "quad")

    def test_walls_in_a_line_share_one_member(self):
        a, b = self.run_of([[0, 0], [3000, 0], [6000, 0]])
        owner, other = (a, b) if a < b else (b, a)
        self.assertEqual(CW.spec(self.meta(owner))["corner_posts"], [])
        self.assertTrue(CW.spec(self.meta(other))["end_cond"][("start" if other == b else "end")]["suppress"])


class DoorOpening(Case):
    def test_a_curtain_wall_door_is_shown_open_in_3d_at_its_opening_angle(self):
        oid = self.cw(h_mode="count", h_value=1)["id"]
        self.cmd("model.set_property", id=oid, key="panel:1:0:type", value="Door")
        closed = [q for q in CW.members(self.p, self.meta(oid)) if q["kind"] == "door"][0]["mesh"][0]
        vol = self.p.model.volume(oid, unit="m")
        self.cmd("model.set_property", id=oid, key="panel:1:0:open_to", value=90)
        opened = [q for q in CW.members(self.p, self.meta(oid)) if q["kind"] == "door"][0]["mesh"][0]
        us = [v[0] for v in opened]
        self.assertLess(max(us) - min(us), 0.06)                                                     # a quarter turn: it stands across the wall
        self.assertAlmostEqual(self.p.model.volume(oid, unit="m"), vol, places=9)
        handle = self.scene(oid)["door_handles"][0]
        self.assertTrue(handle["open"])
        self.assertAlmostEqual(handle["angle"], 90.0)
        self.cmd("model.set_property", id=oid, key="panel:1:0:show_open", value="closed")
        again = [q for q in CW.members(self.p, self.meta(oid)) if q["kind"] == "door"][0]["mesh"][0]
        self.assertEqual([[round(c, 9) for c in v] for v in again], [[round(c, 9) for c in v] for v in closed])

    def test_a_door_in_a_wall_is_turned_about_its_hinge_the_same_way(self):
        wall = self.cmd("model.add_wall", start=[0, 0], end=[6000, 0], level=self.l0, height=3, thickness=200)["id"]
        door = self.cmd("model.add_door", wall=wall, offset=2.0, width=900)["id"]
        before = self.scene(door)["vertices"]
        self.cmd("model.set_property", id=door, key="open_to", value=90)
        after = self.scene(door)["vertices"]
        xs = [v[0] for v in after]
        self.assertLess(max(xs) - min(xs), 0.1)
        self.assertEqual(len(self.scene(door)["door_handles"]), 1)
        self.cmd("model.set_property", id=door, key="show_open", value="closed")
        self.assertEqual([[round(c, 9) for c in v] for v in self.scene(door)["vertices"]], [[round(c, 9) for c in v] for v in before])


# ----------------------------------------------------------------------------------------------------
# curtainwall openings
# Windows that open, glazing grids and custom panels in the fields of a curtain wall: the same functions as a window or a door in a wall, from the same modules, so a
# field behaves as a window does (the families, their limits and their motions, the bars, a panel file that must fit) and nothing about the old fixed glass changes.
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


# ----------------------------------------------------------------------------------------------------
# curtainwall spacing
# Curtain-wall spacing that does not get in the way (follow-up to the issue sheet of 11-11-2026): a spacing rule never makes a member it cannot build
# (a remainder too small for a panel is folded into its neighbour), and a real conflict says exactly which two members clash, where, how much room is
# missing, and offers corrections that have been checked to work, as commands with exact values.
class CaseCurtainwallSpacing(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Spacing")
        self.l0 = self.p.manifest["levels"][0]["id"]

    def cmd(self, op, **params):
        return self.p.execute(op, params)["result"]

    def cw(self, **kw):
        return self.cmd("model.add_curtainwall", **{"start": [0, 0], "end": [6000, 0], "level": self.l0, "height": 3000, **kw})["id"]

    def axes(self, oid, d="h"):
        return [round(x * 1000, 3) for x in CW.axes(CW.spec(E.meta_of(self.p, oid)), d)]


class Remainder(CaseCurtainwallSpacing):
    def test_a_remainder_too_small_for_a_panel_is_folded_into_the_last_bay(self):
        oid = self.cw(height=4291)                                       # 2100 mm transoms would leave 41 mm at the top
        self.assertEqual(self.axes(oid), [25.0, 2125.0, 4266.0])           # one transom; the top bay takes the 41 mm
        self.cmd("model.set_property", id=oid, key="height", value=4500)  # with room for a panel the remainder is a bay again
        self.assertEqual(self.axes(oid), [25.0, 2125.0, 4225.0, 4475.0])

    def test_every_alignment_folds_its_sliver_and_never_makes_one(self):
        w = 0.05
        for align, expect in (("start", [2.1, 2.141]), ("end", [2.141, 2.1]), ("centre", [2.1205, 2.1205])):
            with self.subTest(align=align):
                got = CW.bays(4.241, "centre", 2.1, align, w + CW.MIN_FIELD)
                self.assertEqual([round(b, 6) for b in got], expect)
        self.assertEqual(len(CW.bays(4.241, "centre", 2.1, "start")), 3)       # without a minimum the old behaviour is kept for callers that want it

    def test_making_the_wall_lower_or_the_floor_higher_no_longer_fails(self):
        floor = self.cmd("model.add_floor", points=[[-500, -500], [6500, -500], [6500, 500], [-500, 500]], level=self.l0)
        oid = self.cw(height=4400)
        for h in range(4250, 4400, 7):                                     # every height in between, slivers included
            self.cmd("model.set_property", id=oid, key="height", value=h)
            self.assertTrue(CW._fits(CW.spec(E.meta_of(self.p, oid))))
        self.assertTrue(floor)


class Conflict(CaseCurtainwallSpacing):
    def conflict(self, oid, key, value):
        with self.assertRaises(BadRequest) as cm:
            self.cmd("model.set_property", id=oid, key=key, value=value)
        return cm.exception

    def test_the_error_names_the_wall_the_two_members_and_the_room_missing(self):
        oid = self.cw()
        self.cmd("model.set_property", id=oid, key="h_mode", value="count")
        e = self.conflict(oid, "h_value", 60)
        self.assertIn("Curtain Wall: the bottom member (25 mm above the base) and transom 1", e.message)
        self.assertEqual((e.details["element"], e.details["direction"], e.details["needed_mm"]), (oid, "h", 50.0))
        self.assertLess(e.details["gap_mm"], 50)
        self.assertEqual(e.details["positions_mm"][0], 25.0)

    def test_every_offered_correction_really_makes_the_change_buildable(self):
        oid = self.cw()
        self.cmd("model.set_property", id=oid, key="h_mode", value="count")
        e = self.conflict(oid, "h_value", 60)
        labels = [f["label"] for f in e.details["fixes"]]
        self.assertEqual(labels, ["Use 28 interior transoms, the most that leave room for panels"])     # removing one of 60 would not be enough: not offered
        rev = self.p.revision
        for st in e.details["fixes"][0]["steps"]:
            self.p.execute(st["op"], st["params"])
        self.assertEqual(self.p.revision, rev + 1)
        self.assertEqual(len(self.axes(oid)), 30)

    def test_a_correction_is_applied_before_the_change_it_unblocks(self):
        oid = self.cw(v_mode="count", v_value=1)                                         # one mullion in the middle (3000 mm)
        self.cmd("model.set_property", id=oid, key="line:v:0", value="removed")          # taken out,
        self.cmd("model.set_property", id=oid, key="add_line:v", value=3060)             # and one added by hand 60 mm from where it was
        e = self.conflict(oid, "line:v:0", "present")                                    # putting the first back clashes with the new one
        self.assertIn("mullion 1 (3,000 mm from the start) and mullion 2 (3,060 mm)", e.message)
        fixes = {f["label"]: f["steps"] for f in e.details["fixes"]}
        self.assertEqual(set(fixes), {"Remove mullion 1 (at 3,000 mm)", "Remove mullion 2 (at 3,060 mm)"})     # the rule is not the cause: no spacing change offered
        for st in fixes["Remove mullion 2 (at 3,060 mm)"]:
            self.p.execute(st["op"], st["params"])
        self.cmd("model.set_property", id=oid, key="line:v:0", value="present")          # the original change now goes through
        self.assertEqual(self.axes(oid, "v"), [25.0, 3000.0, 5975.0])


class OverHttp(ServerCase):
    def test_the_corrections_reach_the_client(self):
        a = self.api
        a.post("/api/project/new", {"name": "Spacing", "unit": "mm"})
        level = a.get("/api/project/tree")["levels"][0]["id"]
        oid = a.cmd("model.add_curtainwall", {"start": [0, 0], "end": [6000, 0], "level": level, "height": 4291})["result"]["id"]
        a.cmd("model.set_property", {"id": oid, "key": "h_mode", "value": "count"})
        status, body = a.call("POST", "/api/command", {"op": "model.set_property", "params": {"id": oid, "key": "h_value", "value": 80}})
        self.assertEqual(status, 400)
        err = body["error"]
        self.assertEqual(err["details"]["element"], oid)
        self.assertTrue(err["details"]["fixes"] and err["details"]["fixes"][0]["steps"][0]["params"]["id"] == oid)


# ----------------------------------------------------------------------------------------------------
# curtainwall roof door
# A roof coming down into a door field of a curtain wall (follow-up to the issue sheet of 11-11-2026): the error says which field, where the roof is over
# it and by how much the door would be cut, and offers corrections that were checked to leave every door whole; applying one and attaching again works.
class RoofDoor(unittest.TestCase):
    free, rows, door = 3500, 0, "panel:0:0:type"

    def setUp(self) -> None:
        self.p = Project.create("Roof door")
        lv = [l["id"] for l in self.p.manifest["levels"]]
        self.l0, self.l1 = lv[0], lv[1]
        self.roof = self.cmd("model.add_roof", points=[[-500, -2000], [6500, -2000], [6500, 2000], [-500, 2000]], level=self.l1, roof="gable", pitch=30, thickness=200)["id"]
        # a wall across the gable: its top rises to the ridge, and the field next to the end stands where the roof is low
        self.cw = self.cmd("model.add_curtainwall", start=[3000, -1800], end=[3000, 1800], level=self.l0, height=self.free, v_mode="count", v_value=2, h_mode="count", h_value=self.rows)["id"]
        self.cmd("model.set_property", id=self.cw, key=self.door, value="Door")

    def cmd(self, op, **params):
        return self.p.execute(op, params)["result"]

    def refused(self):
        with self.assertRaises(BadRequest) as ctx:
            self.cmd("model.attach_wall", ids=[self.cw, self.roof], to="roof")
        return ctx.exception

    def test_the_message_names_the_field_and_the_numbers(self):
        err = self.refused()
        d = err.details
        self.assertEqual((d["element"], d["part"], d["cell"]), (self.cw, "cell:0,0", "0,0"))
        self.assertGreater(d["cut_mm"], 0)
        self.assertIn("field 1.1", str(err))
        self.assertIn("1st field from the start", str(err))
        self.assertIn(f"cut off by {d['cut_mm']:,.0f} mm", str(err))
        self.assertNotIn("whole field", str(err))

    def test_every_correction_offered_works_and_none_is_offered_that_does_not(self):
        fixes = self.refused().details["fixes"]
        self.assertGreaterEqual(len(fixes), 2)
        # apply each in turn on a fresh copy of the same wall, then attach: the roof must not cut a door
        for n in range(len(fixes)):
            with self.subTest(fix=fixes[n]["label"]):
                self.setUp()
                fx = self.refused().details["fixes"][n]
                for st in fx["steps"]:
                    self.p.execute(st["op"], st["params"])
                self.cmd("model.attach_wall", ids=[self.cw, self.roof], to="roof")
                sp = CW.spec(E.meta_of(self.p, self.cw))
                self.assertEqual(CW.door_conflicts(sp), [])
                if not fixes[n]["label"].startswith("Make field"):
                    self.assertTrue(any(CW.cell_spec(sp, c)["type"] == "Door" for c in CW.cells(sp)), "a door is still in the wall")

    def test_the_transom_correction_keeps_the_door_as_wide_as_it_was(self):
        fixes = self.refused().details["fixes"]
        fx = next(f for f in fixes if f["label"].startswith("Add a transom"))
        before = next(c for c in CW.cells(CW.spec(E.meta_of(self.p, self.cw))) if c["key"] == "0,0")
        for st in fx["steps"]:
            self.p.execute(st["op"], st["params"])
        after = next(c for c in CW.cells(CW.spec(E.meta_of(self.p, self.cw))) if c["key"] == "0,0")
        self.assertAlmostEqual(after["u1"] - after["u0"], before["u1"] - before["u0"], places=9)
        self.assertLess(after["z1"], before["z1"])
        self.assertEqual(CW.cell_spec(CW.spec(E.meta_of(self.p, self.cw)), after)["type"], "Door")

    def test_the_correction_runs_on_the_wall_as_stored_and_the_refused_change_then_goes_through(self):
        fx = next(f for f in self.refused().details["fixes"] if f["label"].startswith("Add a transom"))
        self.assertLess(fx["steps"][0]["params"]["value"], self.free * 1000)                     # a position the stored (not yet raised) wall has
        self.assertEqual(CW.spec(E.meta_of(self.p, self.cw))["height"], self.free / 1000)       # the refused change left nothing behind

    def test_a_wall_with_no_roof_on_it_is_never_refused(self):
        self.assertEqual(CW.door_conflicts(CW.spec(E.meta_of(self.p, self.cw))), [])


class DoorWhereTheRoofIsLevel(unittest.TestCase):
    """The roof is level over the first and last fields and slopes up across the middle one: a door is whole where the roof is level and cut where it slopes."""

    def setUp(self) -> None:
        self.p = Project.create("Level")
        self.l0 = self.p.manifest["levels"][0]["id"]
        self.cw = self.p.execute("model.add_curtainwall", {"start": [0, 0], "end": [6000, 0], "level": self.l0, "height": 3200, "v_mode": "count", "v_value": 2,
                                                          "h_mode": "count", "h_value": 0})["result"]["id"]
        self.p.execute("model.set_property", {"id": self.cw, "key": "panel:1:0:type", "value": "Door"})
        E._attach(self.p, self.cw, {"top_profile": [[0.0, 2.2], [2.1, 2.2], [3.0, 3.2], [6.0, 3.2]]})          # as an attachment would leave it

    def test_the_door_is_whole_where_the_roof_is_level_and_cut_where_it_slopes(self):
        sp = CW.spec(E.meta_of(self.p, self.cw))
        self.assertEqual([h["cell"] for h in CW.door_conflicts(sp)], ["1,0"])
        self.p.execute("model.set_property", {"id": self.cw, "key": "panel:1:0:type", "value": "Window"})
        self.p.execute("model.set_property", {"id": self.cw, "key": "panel:0:0:type", "value": "Door"})          # a door under the level part: no refusal
        self.assertEqual(CW.door_conflicts(CW.spec(E.meta_of(self.p, self.cw))), [])
        leaf = [r for r in self.p.scene_data()["objects"] if r["id"] == self.cw][0]["components"]
        self.assertTrue(any(r["part"] == "cell:0,0" for r in leaf))

    def test_the_door_can_be_moved_to_a_field_the_roof_does_not_cut(self):
        with self.assertRaises(BadRequest) as ctx:
            CW.check_spec(self.p, E.meta_of(self.p, self.cw), self.cw)
        move = next(f for f in ctx.exception.details["fixes"] if f["label"].startswith("Move the door to field"))
        self.assertEqual([st["params"]["key"] for st in move["steps"][:2]], ["panel:1:0:type", move["steps"][1]["params"]["key"]])      # the cut door becomes a window first
        self.assertEqual((move["steps"][0]["params"]["value"], move["steps"][1]["params"]["value"]), ("Window", "Door"))
        for st in move["steps"]:
            self.p.execute(st["op"], st["params"])
        self.assertEqual(CW.door_conflicts(CW.spec(E.meta_of(self.p, self.cw))), [])


if __name__ == "__main__":
    unittest.main()
