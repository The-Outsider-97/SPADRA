"""Doors: swing, frame and leaf, custom panels, opening direction and the 3D angle."""
from __future__ import annotations

import itertools
import math
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import animation_bridge as AB, documentation as D_doorpanels, documentation as D_openingdirection, door_swing as D, elements as E, motion_laws as ML
from applications.SPADRA.project import Project
from applications.SPADRA.tests.harness import ServerCase
from applications.SPADRA.tests.test_bim import Case
from applications.SPADRA.tests.test_documentation import Room
from applications.tools.errors import BadRequest, Conflict


# ----------------------------------------------------------------------------------------------------
# door swing
# Hinged-door swing: the direction from hinge and swing side, the swept-leaf clearance check, and the command that writes the motion.
# The pure geometry and the plan run everywhere; keys evaluated by SGEO need the SLAI Animation Agent and are skipped where it is absent.
AVAILABLE = AB.BRIDGE.available
SKIP = f"the SLAI Animation Agent is not importable here ({AB.BRIDGE.reason})"
LEAF = [(0, -0.025), (0.9, -0.025), (0.9, 0.025), (0, 0.025)]


class Geometry(unittest.TestCase):
    def test_geometry(self):
        with self.subTest("turn sign follows hinge and swing side"):
            self.assertEqual([D.turn_sign(h, s) for h in ("start", "end") for s in (1, -1)], [1, -1, -1, 1])
        with self.subTest("sweep stops before a wall at the right angle"):
            wall = [(-1, 0.5), (2, 0.5), (2, 0.7), (-1, 0.7)]
            r = D.sweep(LEAF, (0, 0), 90, {"w": wall})
            self.assertEqual(r["obstructions"], ["w"])
            self.assertEqual((r["clear_to"], r["obstructed_at"]), (32.0, 33.0))          # tip height 0.498 m at 32 degrees, 0.512 m at 33 (wall face at 0.5)
        with self.subTest("sweeping the other way is clear"):
            wall = [(-1, 0.5), (2, 0.5), (2, 0.7), (-1, 0.7)]
            r = D.sweep(LEAF, (0, 0), -90, {"w": wall})
            self.assertEqual((r["clear_to"], r["obstructions"]), (-90, []))
        with self.subTest("touching is not hitting"):
            wall = [(-1, -1), (2, -1), (2, -0.025), (-1, -0.025)]                       # flush against the leaf's lower face at rest; the leaf turns away from it
            self.assertEqual(D.sweep(LEAF, (0, 0), 60, {"w": wall})["obstructions"], [])
            self.assertEqual(D.sweep(LEAF, (0, 0), -2, {"w": wall}, step=0.5)["obstructions"], ["w"])      # turned the other way it moves into it


class Planning(unittest.TestCase):
    def setUp(self):
        self.p = Project.create("Door")
        self.level = self.p.manifest["levels"][0]["id"]
        self.wall = self.p.execute("model.add_wall", {"start": [0, 0], "end": [4000, 0], "level": self.level, "thickness": 200, "height": 3})["result"]["id"]
        self.door = self.p.execute("model.add_door", {"wall": self.wall, "offset": 2.0, "width": 900})["result"]["id"]

    def obstacle(self, y_mm):
        return self.p.execute("model.add_wall", {"start": [0, y_mm], "end": [4000, y_mm], "level": self.level, "thickness": 200, "height": 3})["result"]["id"]

    def test_a_free_door_opens_fully_and_turns_toward_its_swing_side(self):
        r = D.plan(self.p, self.door, 90)
        self.assertEqual((r["obstructions"], r["clear_to_degrees"], r["turn_degrees"]), ([], r["turn_degrees"], 90.0))
        self.assertTrue(r["checked"])

    def test_an_obstruction_limits_the_opening_and_is_named(self):
        wall = self.obstacle(600)
        r = D.plan(self.p, self.door, 90)
        self.assertEqual(r["obstructions"], [wall])
        self.assertTrue(0 < abs(r["clear_to_degrees"]) < 45, r["clear_to_degrees"])
        self.assertGreater(r["clear_to_degrees"] * r["turn_degrees"], 0)               # same direction as the turn

    def test_swinging_the_other_way_is_not_blocked_by_that_wall(self):
        self.obstacle(600)
        self.p.execute("model.set_property", {"id": self.door, "key": "swing", "value": "right"})
        r = D.plan(self.p, self.door, 90)
        self.assertEqual((r["obstructions"], r["turn_degrees"]), ([], -90.0 if r["hinge"] == "start" else 90.0))

    def test_the_hinge_side_flips_the_turn(self):
        a = D.plan(self.p, self.door, 90, check=False)["turn_degrees"]
        self.p.execute("model.set_property", {"id": self.door, "key": "hinge", "value": "end"})
        self.assertEqual(D.plan(self.p, self.door, 90, check=False)["turn_degrees"], -a)

    def test_refusals(self):
        for bad in (0, -5, 181, float("nan"), True, "90"):
            with self.assertRaises(BadRequest, msg=bad):
                D.plan(self.p, self.door, bad)
        with self.assertRaises(BadRequest):
            D.plan(self.p, self.wall, 90)
        window = self.p.execute("model.add_window", {"wall": self.wall, "offset": 1.0, "width": 900})["result"]["id"]
        with self.assertRaises(BadRequest):
            D.plan(self.p, window, 90)

    def test_cladding_hard_against_the_jamb_is_cleared_by_a_leaf_that_turns_on_its_real_hinge(self):
        """The hinge pin is on the leaf's own swing-side face at the hinge edge, so the leaf turns away from the jamb. Facade panels hard against the jamb on the swing
        side are touched by well under a millimetre (the free edge's back corner), not entered by the 25 mm that a pin in the middle of the leaf's thickness would give."""
        self.p.execute("procedural.facade", {"wall": self.wall, "panel_width": 1000, "panel_height": 1000})
        r = D.plan(self.p, self.door, 90)
        self.assertEqual(r["obstructions"], [])
        deepest = max(r["contacts_mm"].values(), default=0.0)
        self.assertLess(deepest, 1.0, r["contacts_mm"])
        strict = D.plan(self.p, self.door, 90, tolerance_mm=0)
        self.assertEqual(strict["tolerance_mm"], 0.0)
        self.assertEqual(strict["contacts_mm"], r["contacts_mm"])                         # what is touched is listed whatever the tolerance
        for bad in (-1, 51, True, float("nan")):
            with self.assertRaises(BadRequest, msg=bad):
                D.plan(self.p, self.door, 90, tolerance_mm=bad)

    def test_the_command_refuses_an_obstructed_door_and_changes_nothing(self):
        self.obstacle(600)
        before = self.p.revision
        with self.assertRaises(Conflict) as cm:
            self.p.execute("anim.swing_door", {"id": self.door, "degrees": 90})
        self.assertIn("would hit", str(cm.exception))
        self.assertEqual(self.p.revision, before)


@unittest.skipUnless(AVAILABLE, SKIP)
class Evaluated(unittest.TestCase):
    def leaf_mean_y(self, p, door, t):
        verts = next(o for o in p.scene_data(time=t)["objects"] if o["id"] == door)["vertices"]
        return sum(v[1] for v in verts) / len(verts)

    def test_the_leaf_ends_on_its_swing_side_for_every_hinge_and_swing(self):
        for hinge in ("start", "end"):
            for swing, want in (("left", 1), ("right", -1)):
                p = Project.create("Door")
                level = p.manifest["levels"][0]["id"]
                wall = p.execute("model.add_wall", {"start": [0, 0], "end": [4000, 0], "level": level, "thickness": 200, "height": 3})["result"]["id"]
                door = p.execute("model.add_door", {"wall": wall, "offset": 2.0, "width": 900})["result"]["id"]
                p.execute("model.set_property", {"id": door, "key": "hinge", "value": hinge})
                p.execute("model.set_property", {"id": door, "key": "swing", "value": swing})
                p.execute("anim.settings", {"duration": 2})
                p.execute("anim.swing_door", {"id": door, "degrees": 90, "start": 0, "end": 2})
                self.assertLess(abs(self.leaf_mean_y(p, door, 0)), 1e-6, (hinge, swing))
                self.assertGreater(self.leaf_mean_y(p, door, 2) * want, 0.3, (hinge, swing))     # opened onto the swing side, about 0.55 m from the wall line


# ----------------------------------------------------------------------------------------------------
# door frame leaf
# Door and frame depth offsets are independent, and the plan's swing is the 3D leaf's swing: the same hinge axis, the same effective leaf width, the same side.
NS = "spadra"
F = 1000.0                                                                         # the test project draws in millimetres


class FrameAndLeaf(Case):
    def setUp(self) -> None:
        super().setUp()
        self.w = self.wall(a=(0, 0), b=(6000, 0))
        self.d = self.run_("model.add_door", wall=self.w, offset=3.0, width=900, height=2100)["id"]
        self.plan = next(v for v in self.p.manifest["views"] if v.get("level_id") == self.l1 and v["kind"] == "plan")

    def box(self, oid):
        lo, hi = self.p.model.bounds(oid)
        return lo, hi

    def y_of(self, oid):
        lo, hi = self.box(oid)
        return round(lo[1], 6), round(hi[1], 6)

    def symbol(self, oid):
        return next(i for i in self.p.plan_overlay(self.plan["id"]) if i["id"] == oid)["symbol"]

    def hinge_3d(self, oid):
        t = self.p.model.world_transform(oid)
        return t[3], t[7]

    def free_point_3d(self, oid):
        """The leaf's free edge on the hinge face line, from the solid itself: local (2 * centre x, 0), the leaf's own frame, through the object's transform."""
        g = self.p.model.get(oid)["geometry"]
        t = self.p.model.world_transform(oid)
        x, y = 2 * g["center"][0], g["center"][1] + (1 if self.meta(oid)[f"{NS}:swing"] > 0 else -1) * g["size"][1] / 2
        return t[0] * x + t[1] * y + t[3], t[4] * x + t[5] * y + t[7]

    # ------------------------------------------------------------------------------------------------ independent offsets
    def test_the_leaf_offset_moves_the_leaf_and_not_the_frame(self):
        frame = self.run_("model.add_opening_profile", opening=self.d, width=50, depth=100)["id"]
        f0, l0 = self.y_of(frame), self.y_of(self.d)
        self.run_("model.set_property", id=self.d, key="leaf_depth_offset", value=30)
        self.assertEqual(self.y_of(frame), f0)
        self.assertEqual(self.y_of(self.d), (round(l0[0] + 0.03, 6), round(l0[1] + 0.03, 6)))

    def test_the_frame_offset_moves_the_frame_and_not_the_leaf(self):
        frame = self.run_("model.add_opening_profile", opening=self.d, width=50, depth=100)["id"]
        f0, l0 = self.y_of(frame), self.y_of(self.d)
        self.run_("model.set_property", id=self.d, key="frame_depth_offset", value=-40)
        self.assertEqual(self.y_of(self.d), l0)
        self.assertEqual(self.y_of(frame), (round(f0[0] - 0.04, 6), round(f0[1] - 0.04, 6)))

    def test_positive_and_negative_offsets_are_independent_in_every_combination(self):
        frame = self.run_("model.add_opening_profile", opening=self.d, width=50, depth=100)["id"]
        base_f, base_l = self.y_of(frame), self.y_of(self.d)
        for fo, lo in itertools.product((-60, 0, 45), (-30, 0, 70)):
            self.run_("model.set_property", id=self.d, key="frame_depth_offset", value=fo)
            self.run_("model.set_property", id=self.d, key="leaf_depth_offset", value=lo)
            self.assertEqual(self.y_of(frame), (round(base_f[0] + fo / 1000, 6), round(base_f[1] + fo / 1000, 6)), (fo, lo))
            self.assertEqual(self.y_of(self.d), (round(base_l[0] + lo / 1000, 6), round(base_l[1] + lo / 1000, 6)), (fo, lo))

    def test_the_legacy_single_offset_still_moves_both_and_old_projects_look_the_same(self):
        frame = self.run_("model.add_opening_profile", opening=self.d, width=50, depth=100)["id"]
        self.run_("model.set_property", id=self.d, key="depth_ref", value="near")
        self.run_("model.set_property", id=self.d, key="depth_offset", value=20)
        self.assertEqual(self.y_of(self.d), (-0.08, -0.03))                         # as before the split
        self.assertAlmostEqual(self.box(frame)[0][1], -0.105, places=6)
        meta = self.meta(self.d)
        del meta[f"{NS}:frame_depth_offset"], meta[f"{NS}:leaf_depth_offset"]       # a project saved before the split has only depth_offset
        self.assertEqual((E.frame_depth_offset(meta), E.leaf_depth_offset(meta)), (0.02, 0.02))
        E.regenerate_wall(self.p, self.w)
        self.assertEqual(self.y_of(self.d), (-0.08, -0.03))

    def test_the_properties_panel_offers_both_offsets_and_applies_them(self):
        rows = self.rows(self.d)
        self.assertIn("frame_depth_offset", rows)
        self.assertIn("leaf_depth_offset", rows)
        self.run_("model.set_property", id=self.d, key="leaf_depth_offset", value=12.5)
        self.assertEqual(self.rows(self.d)["leaf_depth_offset"]["value"], 12.5)
        self.assertEqual(self.rows(self.d)["frame_depth_offset"]["value"], 0)

    def test_the_offsets_follow_a_wall_thickness_change_and_survive_save_and_reopen(self):
        frame = self.run_("model.add_opening_profile", opening=self.d, width=50, depth=100)["id"]
        self.run_("model.set_property", id=self.d, key="depth_ref", value="near")
        self.run_("model.set_property", id=self.d, key="frame_depth_offset", value=10)
        self.run_("model.set_property", id=self.d, key="leaf_depth_offset", value=-15)
        self.run_("model.set_property", id=self.w, key="thickness", value=400)
        self.assertAlmostEqual(self.box(frame)[0][1], -0.2 + 0.01, places=6)         # near face flush, then +10 mm
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.spadra"
            self.p.save(path)
            q = Project.open(path)
        meta = q.model.get(self.d)["metadata"]
        self.assertEqual((meta[f"{NS}:frame_depth_offset"], meta[f"{NS}:leaf_depth_offset"]), (0.01, -0.015))

    # ------------------------------------------------------------------------------------------------ the swing in 2D is the leaf in 3D
    def check_plan_matches_3d(self, oid):
        sym = self.symbol(oid)
        hx, hy = self.hinge_3d(oid)
        self.assertAlmostEqual(sym["hinge"][0] / F, hx, places=6)                    # the arc starts at the object's origin: the hinge axis
        self.assertAlmostEqual(sym["hinge"][1] / F, hy, places=6)
        fx, fy = self.free_point_3d(oid)
        self.assertAlmostEqual(math.hypot(fx - hx, fy - hy) * F, sym["radius"], places=4)      # the arc's radius is the 3D leaf's width
        closed = math.atan2(fy - hy, fx - hx)
        ends = [sym["start_angle"], sym["end_angle"]]
        self.assertTrue(any(abs(((a - closed + math.pi) % (2 * math.pi)) - math.pi) < 1e-6 for a in ends), (closed, ends))   # the arc runs from the closed leaf

    def test_the_arc_starts_at_the_hinge_axis_of_the_leaf_not_the_wall_face(self):
        sym = self.symbol(self.d)
        self.assertEqual([round(v, 6) for v in sym["hinge"]], [2550.0, 25.0])        # the leaf's own swing-side face, 25 mm off the centre line, not the face at 125
        self.check_plan_matches_3d(self.d)

    def test_plan_and_3d_agree_for_every_hinge_swing_wall_angle_and_offset(self):
        for k, (hinge, swing, ang, off) in enumerate(itertools.product(("start", "end"), ("left", "right"), (0, 30, 135, -90), (0, 40, -40))):
            a = math.radians(ang)
            wall = self.wall(a=(0, 10000 * (k + 1)), b=(6000 * math.cos(a), 10000 * (k + 1) + 6000 * math.sin(a)))
            door = self.run_("model.add_door", wall=wall, offset=3.0, width=900, height=2100, hinge=hinge, swing=swing)["id"]
            self.run_("model.set_property", id=door, key="leaf_depth_offset", value=off)
            self.run_("model.set_property", id=door, key="frame_depth_offset", value=-off)
            with self.subTest(hinge=hinge, swing=swing, angle=ang, offset=off):
                self.check_plan_matches_3d(door)

    def test_the_effective_leaf_width_is_the_same_in_plan_elevation_and_3d_when_there_is_a_frame(self):
        self.run_("model.add_opening_profile", opening=self.d, width=60, depth=100)
        g = self.p.model.get(self.d)["geometry"]
        self.assertAlmostEqual(g["size"][0], 0.9 - 2 * (0.06 + 0.003), places=6)     # 3D: the opening less the frame and its clearance
        sym = self.symbol(self.d)
        self.assertAlmostEqual(sym["radius"], g["size"][0] * F, places=6)            # 2D radius = the real leaf
        self.assertAlmostEqual(sym["leaf"]["width"], g["size"][0] * F, places=6)
        leaf = next(s for s in sym["shapes"] if s["role"] == "leaf")
        xs = sorted({round(q[0], 6) for q in leaf["p"]})
        self.assertEqual(xs, [round((2.55 + 0.063) * F, 6), round((3.45 - 0.063) * F, 6)])    # the leaf drawn in the opening is the leaf, not the nominal opening
        self.check_plan_matches_3d(self.d)
        elev = E.elevation_symbol(self.p, self.d, (0.0, 1.0))
        self.assertAlmostEqual(abs(elev["head"][0] - elev["apex"][0]), g["size"][0], places=6)   # the elevation's swing symbol spans the same leaf

    def test_frame_and_leaf_depth_show_in_the_symbol_and_the_leaf_stands_in_the_frame(self):
        self.run_("model.add_opening_profile", opening=self.d, width=50, depth=100)
        self.run_("model.set_property", id=self.d, key="frame_depth_offset", value=20)
        self.run_("model.set_property", id=self.d, key="leaf_depth_offset", value=-10)
        sym = self.symbol(self.d)
        self.assertAlmostEqual(sym["leaf"]["frame_y"], 20.0, places=6)
        self.assertAlmostEqual(sym["leaf"]["y"], -10.0, places=6)
        leaf = next(s for s in sym["shapes"] if s["role"] == "leaf")
        self.assertEqual(sorted({round(q[1], 6) for q in leaf["p"]}), [-35.0, 15.0])

    def test_a_mirrored_wall_keeps_door_frame_and_leaf_where_they_were(self):
        frame = self.run_("model.add_opening_profile", opening=self.d, width=50, depth=100)["id"]
        self.run_("model.set_property", id=self.d, key="leaf_depth_offset", value=30)
        self.run_("model.set_property", id=self.d, key="frame_depth_offset", value=-20)
        before = (self.box(self.d), self.box(frame), [round(v, 6) for v in self.symbol(self.d)["hinge"]])
        self.run_("model.flip_wall", id=self.w)
        after = (self.box(self.d), self.box(frame), [round(v, 6) for v in self.symbol(self.d)["hinge"]])
        for a, b in zip(before[0] + before[1], after[0] + after[1]):
            for u, v in zip(a, b):
                self.assertAlmostEqual(u, v, places=6)
        self.assertEqual(before[2], after[2])                                         # the arc still starts at the same place in the room
        self.check_plan_matches_3d(self.d)

    def test_the_swing_direction_and_hinge_edit_the_same_model_for_plan_and_3d(self):
        self.run_("model.set_property", id=self.d, key="swing", value="right")
        self.run_("model.set_property", id=self.d, key="hinge", value="end")
        sym = self.symbol(self.d)
        self.assertEqual([round(v, 6) for v in sym["hinge"]], [3450.0, -25.0])
        self.check_plan_matches_3d(self.d)
        self.assertLess(self.free_point_3d(self.d)[0], self.hinge_3d(self.d)[0])      # an end hinge: the leaf lies toward the wall's start

    # ------------------------------------------------------------------------------------------------ the opening angle
    def test_the_plan_draws_the_leaf_open_by_the_configured_angle_about_the_same_hinge(self):
        for deg in (45, 90, 135):
            self.run_("model.set_property", id=self.d, key="opening_angle", value=deg)
            sym = self.symbol(self.d)
            self.assertAlmostEqual(math.degrees(sym["end_angle"] - sym["start_angle"]), deg, places=6)
            dx, dy = sym["leaf_end"][0] - sym["hinge"][0], sym["leaf_end"][1] - sym["hinge"][1]
            self.assertAlmostEqual(math.hypot(dx, dy), 900.0, places=6)
            self.assertAlmostEqual(math.degrees(math.atan2(dy, dx)), deg, places=6)    # start hinge, swing left: counter-clockwise from the closed leaf along +x
            self.assertEqual([round(v, 6) for v in sym["hinge"]], [2550.0, 25.0])
        for bad in (0, 4, 171, 360):
            with self.assertRaises(Exception):
                self.run_("model.set_property", id=self.d, key="opening_angle", value=bad)

    def test_the_swing_plan_uses_the_doors_own_opening_angle_by_default(self):
        from applications.SPADRA import door_swing as DS
        self.run_("model.set_property", id=self.d, key="opening_angle", value=60)
        self.assertEqual(DS.plan(self.p, self.d, check=False)["requested_degrees"], 60.0)
        self.assertEqual(DS.plan(self.p, self.d, 90, check=False)["requested_degrees"], 90.0)

    # ------------------------------------------------------------------------------------------------ warnings
    def test_a_frame_that_sticks_out_of_the_wall_is_reported_like_a_leaf(self):
        self.run_("model.add_opening_profile", opening=self.d, width=50, depth=100)
        self.run_("model.set_property", id=self.d, key="frame_depth_offset", value=200)
        msgs = [i["message"] for i in E.check(self.p) if i["severity"] == "warning"]
        self.assertTrue(any("frame stands" in m for m in msgs), msgs)


# ----------------------------------------------------------------------------------------------------
# opening direction
# Doors and windows show which way they open in every 2D drawing: in a section or elevation as two lines from the hinge edge (solid when the
# leaf opens toward the viewer, dashed when it opens away), on a plan as the swing arc, and the person can turn it off per view.
class OpeningDirection(Room):
    """The room's south wall runs along y = 0; a door opens to the wall's left (+y, into the room) unless told otherwise."""

    def item(self, projection, oid):
        return next((i for i in projection["items"] if i["id"] == oid), None)

    def opening(self, side, oid):
        it = self.item(self.elevation(side), oid)
        return it["opening"] if it else None

    def plan(self):
        view = next(v for v in self.p.manifest["views"] if v["kind"] == "plan")
        return {w["id"]: w for w in self.p.plan_overlay(view["id"])}, view

    def test_a_door_opening_away_from_the_viewer_is_dashed_and_its_apex_is_at_the_hinge(self):
        o = self.opening("south", self.door)                                   # the south elevation looks +y; the door opens +y: away
        self.assertFalse(o["toward"])
        a, b = o["lines"]
        self.assertEqual(a[:2], b[:2])                                          # both lines start at the apex
        self.assertAlmostEqual(a[0], 1050.0, places=3)                          # hinge "start": the jamb at x = 1500 − 450
        self.assertAlmostEqual(a[1], 1050.0, places=3)                          # at mid height of a 2100 door
        self.assertAlmostEqual(a[2], 1950.0, places=3)                          # to the free jamb ...
        self.assertAlmostEqual(a[3], 2100.0, places=3)                          # ... at the head
        self.assertAlmostEqual(b[2], 1950.0, places=3)
        self.assertAlmostEqual(b[3], 0.0, places=3)                             # ... and at the floor

    def test_turning_the_swing_side_turns_dashed_into_solid(self):
        self.cmd("model.set_property", id=self.door, key="swing", value="right")
        self.assertTrue(self.opening("south", self.door)["toward"])
        self.p.undo()
        self.assertFalse(self.opening("south", self.door)["toward"])

    def test_seen_from_the_other_side_the_same_door_flips(self):
        self.assertTrue(self.opening("north", self.door)["toward"])             # looking -y at a door that opens +y: toward the viewer

    def test_the_hinge_decides_which_edge_the_apex_is_on(self):
        self.cmd("model.set_property", id=self.door, key="hinge", value="end")
        a, b = self.opening("south", self.door)["lines"]
        self.assertAlmostEqual(a[0], 1950.0, places=3)
        self.assertAlmostEqual(a[2], 1050.0, places=3)

    def test_a_fixed_window_has_no_symbol_and_a_casement_has_one(self):
        self.assertIsNone(self.opening("south", self.window))
        self.cmd("model.set_property", id=self.window, key="operation", value="casement")
        o = self.opening("south", self.window)
        self.assertEqual(o["kind"], "window")
        a, b = o["lines"]
        self.assertAlmostEqual(a[1], 900 + 600, places=3)                       # mid height of the sash
        self.assertAlmostEqual(a[0], 4500 - 600, places=3)
        self.cmd("model.set_property", id=self.window, key="swing", value="right")
        self.assertTrue(self.opening("south", self.window)["toward"])

    def test_a_wall_seen_edge_on_has_no_symbol(self):
        self.assertIsNone(self.opening("east", self.door))                       # the east elevation looks along the south wall

    def test_a_section_that_cuts_the_symbol_in_two_draws_none_of_it(self):
        _, pr = self.section((1500, -2000), (1500, 6000))                       # the cut plane passes through the middle of the door
        self.assertIsNone(self.item(pr, self.door)["opening"])

    def test_a_section_that_looks_at_the_door_draws_it(self):
        _, pr = self.section((0, -1000), (6000, -1000))                         # looks +y at the south wall from outside
        o = self.item(pr, self.door)["opening"]
        self.assertFalse(o["toward"])
        self.assertAlmostEqual(o["lines"][0][0], 1050.0, places=3)

    def test_the_plan_shows_the_swing_of_doors_and_casements_and_not_of_fixed_windows(self):
        plan, _ = self.plan()
        self.assertIn("hinge", plan[self.door]["symbol"])
        self.assertNotIn("hinge", plan[self.window]["symbol"])
        self.cmd("model.set_property", id=self.window, key="operation", value="casement")
        sym = self.plan()[0][self.window]["symbol"]
        self.assertIn("hinge", sym)
        self.assertIn("a", sym)                                                  # the glass line is still there
        self.assertAlmostEqual(sym["radius"], 1200.0, places=3)

    def test_the_view_can_hide_the_direction_in_plan_and_in_elevation(self):
        _, plan_view = self.plan()
        elevation = next(v for v in self.p.manifest["views"] if v.get("side") == "south")
        self.cmd("view.set_option", id=plan_view["id"], key="opening_direction", value="hidden")
        plan, _ = self.plan()
        self.assertNotIn("hinge", plan[self.door]["symbol"])                     # no leaf and no arc ...
        self.assertEqual(len(plan[self.door]["polygon"]), 4)                     # ... but the door is still there
        self.assertIsNotNone(self.opening("south", self.door))                  # other views keep theirs
        self.cmd("view.set_option", id=elevation["id"], key="opening_direction", value="hidden")
        self.assertNotIn("opening", self.item(self.elevation("south"), self.door))
        self.p.undo()
        self.assertIsNotNone(self.opening("south", self.door))

    def test_the_option_is_for_drawing_views_and_for_this_one_setting(self):
        schedule = self.cmd("view.add_schedule", category="door")["id"]
        with self.assertRaises(BadRequest):
            self.cmd("view.set_option", id=schedule, key="opening_direction", value="hidden")
        with self.assertRaises(BadRequest):
            self.cmd("view.set_option", id=self.p.manifest["views"][0]["id"], key="colour", value="hidden")

    def test_the_properties_panel_offers_the_option_and_the_window_operation(self):
        elevation = next(v for v in self.p.manifest["views"] if v.get("side") == "south")
        rows = {r["key"]: r for g in self.p.properties({"view": elevation["id"]})["groups"] for r in g["rows"] if "key" in r}
        self.assertEqual(rows["opening_direction"]["value"], "shown")
        w = {r.get("key") or r["label"]: r for g in self.p.properties({"model": self.window})["groups"] for r in g["rows"]}
        self.assertEqual(w["operation"]["value"], "fixed")
        self.assertNotIn("swing", w)                                             # a fixed window has no swing side
        self.cmd("model.set_property", id=self.window, key="operation", value="casement")
        w = {r.get("key") or r["label"]: r for g in self.p.properties({"model": self.window})["groups"] for r in g["rows"]}
        self.assertIn("swing", w)
        with self.assertRaises(BadRequest):
            self.cmd("model.set_property", id=self.window, key="operation", value="sliding")

    def test_the_symbol_follows_the_model_when_the_door_moves(self):
        self.cmd("model.set_property", id=self.door, key="offset", value=2.5)
        a = self.opening("south", self.door)["lines"][0]
        self.assertAlmostEqual(a[0], 2050.0, places=3)


# ----------------------------------------------------------------------------------------------------
# door panels
# Door panels: a door is a list of panels, each with its own width, hinge, swing side and operation, edited separately.
class OpeningProfiles(Case):
    def setUp(self) -> None:
        super().setUp()
        self.host = self.wall(a=(0, 0), b=(6000, 0))

    def frame(self, opening, **kwargs):
        return self.run_("model.add_opening_profile", opening=opening, **kwargs)["id"]

    def test_door_has_three_closed_profile_members_and_reduced_panel_without_changing_nominal_size(self):
        door = self.run_("model.add_door", wall=self.host, offset=3.0, width=900, height=2100)["id"]
        initial = self.vol(door)
        frame = self.frame(door, width=50)
        self.assertEqual(E.category(self.p, frame), "opening_profile")
        self.assertEqual(len(self.p.model.tessellate(frame)["faces"]), 36)
        expected_volume = 0.05 * E.wall_frame(self.p, self.host)["thickness"] * (2 * (2.1 - 0.05) + 0.9)
        self.assertAlmostEqual(self.vol(frame), expected_volume, places=6)
        self.assertLess(self.vol(door), initial)
        self.assertAlmostEqual(E.m(self.meta(door), "width"), 0.9)
        self.assertAlmostEqual(E.m(self.meta(door), "height"), 2.1)
        self.assertEqual(E.opening_profile(self.p, door), frame)
        self.assertFalse([x for x in E.check(self.p) if x["severity"] == "error"])

    def test_window_has_four_closed_members_and_follows_host_thickness_and_size(self):
        window = self.run_("model.add_window", wall=self.host, offset=3.0, width=1200, height=1200, sill=900)["id"]
        frame = self.frame(window, width=50)
        self.assertEqual(len(self.p.model.tessellate(frame)["faces"]), 48)
        v0 = self.vol(frame)
        thickness0 = E.wall_frame(self.p, self.host)["thickness"]
        self.run_("model.set_property", id=self.host, key="thickness", value=300)
        self.assertAlmostEqual(self.vol(frame), v0 * (0.3 / thickness0), places=6)
        self.run_("model.set_property", id=window, key="width", value=1500)
        self.assertGreater(self.vol(frame), v0 * (0.3 / thickness0))
        self.assertAlmostEqual(E.m(self.meta(window), "width"), 1.5)

    def test_frame_constraints_rollback_and_removal_restores_panel(self):
        door = self.run_("model.add_door", wall=self.host, offset=3.0, width=550, height=1200)["id"]
        initial = self.vol(door)
        with self.assertRaises(BadRequest):
            self.frame(door, width=250)
        self.assertIsNone(E.opening_profile(self.p, door))
        frame = self.frame(door, width=50)
        with self.assertRaises(BadRequest):
            self.run_("model.set_property", id=frame, key="face_width", value=250)
        self.assertAlmostEqual(E.m(self.meta(frame), "face_width"), 0.05)
        self.run_("model.remove_opening_profile", opening=door)
        self.assertIsNone(E.opening_profile(self.p, door))
        self.assertAlmostEqual(self.vol(door), initial, places=6)

    def test_existing_sdrw_section_is_real_extruded_geometry_and_persists(self):
        door = self.run_("model.add_door", wall=self.host, offset=3.0, width=900, height=2100)["id"]
        drawing = next(iter(self.p.drawings))
        outline = self.run_("draw.polyline", drawing=drawing, points=[[0, 0], [50, 0], [45, 200], [0, 200]], closed=True)["id"]
        frame = self.frame(door, profile_drawing=drawing, profile_entity=outline)
        self.assertEqual(E.m(self.meta(frame), "section_source"), {"drawing": drawing, "entity": outline})
        self.assertGreater(self.vol(frame), 0)
        self.assertNotAlmostEqual(self.vol(frame), 0.0625, places=5)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "profiles.spadra"
            self.p.save(target)
            reopened = Project.open(target)
            self.assertEqual(E.opening_profile(reopened, door), frame)
            self.assertAlmostEqual(reopened.model.volume(frame, unit="m"), self.vol(frame), places=6)
        self.run_("model.add_opening_profile", opening=door, width=60, replace=True)
        self.assertEqual(E.opening_profile(self.p, door), frame)
        self.assertIsNone(E.m(self.meta(frame), "section"))

    def test_a_polyline_drawn_back_to_its_first_point_is_closed_and_usable_as_a_frame_profile(self):
        door = self.run_("model.add_door", wall=self.host, offset=3.0, width=900, height=2100)["id"]
        drawing = next(iter(self.p.drawings))
        corners = [[0, 0], [50, 0], [50, 100], [30, 100], [30, 200], [0, 200]]
        # drawn through the command with the first point repeated: it is stored closed, without the repeated point
        looped = self.run_("draw.polyline", drawing=drawing, points=corners + [corners[0]], closed=False)["id"]
        shape = self.p.drawing(drawing).get(looped)
        self.assertTrue(shape["geometry"]["closed"])
        self.assertEqual(len(shape["geometry"]["points"]), 6)
        frame = self.frame(door, profile_drawing=drawing, profile_entity=looped)
        self.assertEqual(E.m(self.meta(frame), "section_source"), {"drawing": drawing, "entity": looped})
        self.assertGreater(self.vol(frame), 0)

    def test_an_older_open_polyline_that_returns_to_its_start_is_still_accepted_as_a_profile(self):
        window = self.run_("model.add_window", wall=self.host, offset=3.0, width=1200, height=1200, sill=900)["id"]
        drawing = next(iter(self.p.drawings))
        doc = self.p.drawing(drawing)
        legacy = doc.add_polyline([(0, 0), (50, 0), (50, 200), (0, 200), (0, 0)], closed=False)      # as earlier versions stored it
        self.assertFalse(doc.get(legacy)["geometry"]["closed"])
        self.assertGreater(self.vol(self.frame(window, profile_drawing=drawing, profile_entity=legacy)), 0)

    def test_profile_rejects_open_or_self_intersecting_sdrw_contours(self):
        window = self.run_("model.add_window", wall=self.host, offset=3.0, width=1200, height=1200, sill=900)["id"]
        drawing = next(iter(self.p.drawings))
        open_line = self.run_("draw.polyline", drawing=drawing, points=[[0, 0], [50, 0], [50, 200]], closed=False)["id"]
        with self.assertRaises(BadRequest):
            self.frame(window, profile_drawing=drawing, profile_entity=open_line)
        with self.assertRaises(BadRequest):
            self.frame(window, section=[[0, 0], [50, 200], [0, 200], [50, 0]])
        self.assertIsNone(E.opening_profile(self.p, window))

    def test_sdrw_rectangle_source_edit_refits_profile_with_one_undo_transaction(self):
        door = self.run_("model.add_door", wall=self.host, offset=3.0, width=900, height=2100)["id"]
        drawing = next(iter(self.p.drawings))
        rectangle = self.run_("draw.rectangle", drawing=drawing, corner=[0, 0], width=50, height=200)["id"]
        frame = self.frame(door, profile_drawing=drawing, profile_entity=rectangle)
        original_volume = self.vol(frame)
        original_leaf = self.vol(door)
        self.run_("draw.scale", drawing=drawing, ids=[rectangle], factor=1.2, about=[0, 0])
        self.assertAlmostEqual(E.m(self.meta(frame), "face_width"), 0.06)
        self.assertNotAlmostEqual(self.vol(frame), original_volume)
        self.assertNotAlmostEqual(self.vol(door), original_leaf)
        with self.assertRaises(BadRequest):
            self.run_("draw.delete", drawing=drawing, ids=[rectangle])
        self.assertIsNotNone(self.p.drawing(drawing).get(rectangle))
        self.p.undo()
        self.assertAlmostEqual(E.m(self.meta(frame), "face_width"), 0.05)
        self.assertAlmostEqual(self.vol(frame), original_volume, places=7)
        self.assertAlmostEqual(self.vol(door), original_leaf, places=7)
        self.p.redo()
        self.assertAlmostEqual(E.m(self.meta(frame), "face_width"), 0.06)


class Panels(Case):
    def setUp(self) -> None:
        super().setUp()
        self.w = self.wall(a=(0, 0), b=(6000, 0))
        self.d = self.run_("model.add_door", wall=self.w, offset=3.0, width=1800, height=2100)["id"]

    def panels(self):
        return self.meta(self.d).get("spadra:panels")

    def plan_symbol(self):
        plan = next(v for v in self.p.manifest["views"] if v.get("level_id") == self.l1 and v["kind"] == "plan")
        return next(i for i in self.p.plan_overlay(plan["id"]) if i["id"] == self.d)["symbol"]

    def test_a_door_is_one_panel_until_one_is_added(self):
        self.assertIsNone(self.panels())
        rows = self.rows(self.d)
        self.assertIn("hinge", rows)
        self.assertNotIn("panel:p1:width", rows)
        vol = self.vol(self.d)
        self.run_("model.add_panel", id=self.d)
        self.assertEqual(len(self.panels()), 2)
        self.assertAlmostEqual(sum(q["width"] for q in self.panels()), 1.8, places=9)
        self.assertAlmostEqual(self.meta(self.d)["spadra:width"], 1.8, places=9)
        self.assertAlmostEqual(self.vol(self.d), vol, places=6)                         # same leaf area, now as two leaves

    def test_the_new_panel_is_hinged_on_the_opposite_jamb(self):
        self.run_("model.add_panel", id=self.d)
        a, b = self.panels()
        self.assertEqual((a["hinge"], b["hinge"]), ("start", "end"))
        self.assertAlmostEqual(a["width"], 0.9)

    def test_changing_one_panel_does_not_change_the_other_hinge_or_the_door_width(self):
        self.run_("model.add_panel", id=self.d)
        a, b = self.panels()
        self.run_("model.set_property", id=self.d, key=f"panel:{a['id']}:swing", value="right")
        a2, b2 = self.panels()
        self.assertEqual((a2["swing"], b2["swing"]), (-1, 1))
        self.assertAlmostEqual(self.meta(self.d)["spadra:width"], 1.8)

    def test_a_panel_width_is_taken_from_its_neighbour_and_the_door_stays_as_wide(self):
        self.run_("model.add_panel", id=self.d)
        a, b = self.panels()
        self.run_("model.set_property", id=self.d, key=f"panel:{a['id']}:width", value=1200)
        a2, b2 = self.panels()
        self.assertAlmostEqual(a2["width"], 1.2)
        self.assertAlmostEqual(b2["width"], 0.6)
        with self.assertRaises(BadRequest) as c:
            self.run_("model.set_property", id=self.d, key=f"panel:{a['id']}:width", value=1780)
        self.assertIn("narrower", c.exception.message)
        self.assertAlmostEqual(self.panels()[0]["width"], 1.2)

    def test_a_fixed_panel_has_no_swing_symbol(self):
        self.run_("model.add_panel", id=self.d)
        sym = self.plan_symbol()
        self.assertIn("more", sym)                                                       # two swinging leaves: the first and one more
        a, b = self.panels()
        self.run_("model.set_property", id=self.d, key=f"panel:{b['id']}:operation", value="fixed")
        sym = self.plan_symbol()
        self.assertNotIn("more", sym)
        self.assertAlmostEqual(sym["radius"], 900.0, places=3)                           # 900 mm leaf, drawn in mm
        self.run_("model.set_property", id=self.d, key=f"panel:{a['id']}:operation", value="fixed")
        self.assertNotIn("hinge", self.plan_symbol())

    def test_each_swinging_panel_gets_its_own_symbol_in_elevation(self):
        self.run_("model.add_panel", id=self.d)
        a, b = self.panels()
        self.run_("model.set_property", id=self.d, key=f"panel:{b['id']}:swing", value="right")      # the two leaves open to opposite sides of the wall
        from applications.SPADRA import elements as E
        sym = E.elevation_symbol(self.p, self.d, (0.0, 1.0))
        self.assertEqual(len(sym["more"]), 1)
        self.assertNotEqual(sym["toward"], sym["more"][0]["toward"])

    def test_removing_a_panel_gives_its_width_to_the_neighbour(self):
        self.run_("model.add_panel", id=self.d)
        a, b = self.panels()
        self.run_("model.remove_panel", id=self.d, panel=b["id"])
        self.assertEqual(len(self.panels()), 1)
        self.assertAlmostEqual(self.panels()[0]["width"], 1.8)
        with self.assertRaises(BadRequest):
            self.run_("model.remove_panel", id=self.d, panel=a["id"])

    def test_door_hinge_and_swing_belong_to_the_panels_once_there_are_several(self):
        self.run_("model.add_panel", id=self.d)
        with self.assertRaises(BadRequest):
            self.run_("model.set_property", id=self.d, key="hinge", value="end")
        rows = self.rows(self.d)
        self.assertNotIn("hinge", rows)
        self.assertIn(f"panel:{self.panels()[0]['id']}:hinge", rows)

    def test_the_door_width_scales_its_panels(self):
        self.run_("model.add_panel", id=self.d)
        self.run_("model.set_property", id=self.d, key="width", value=1400)
        self.assertAlmostEqual(sum(q["width"] for q in self.panels()), 1.4, places=9)
        self.assertAlmostEqual(self.panels()[0]["width"], 0.7)

    def test_undo_takes_the_panel_away(self):
        self.run_("model.add_panel", id=self.d)
        self.p.undo()
        self.assertIsNone(self.panels())

    def test_the_door_still_fits_its_opening_and_the_wall_keeps_it(self):
        self.run_("model.add_panel", id=self.d)
        self.run_("model.add_panel", id=self.d)
        self.assertEqual(len(self.panels()), 3)
        self.assertAlmostEqual(sum(q["width"] for q in self.panels()), 1.8, places=9)
        lo, hi = self.p.model.world_bounds(self.d)
        self.assertAlmostEqual(hi[0] - lo[0], 1.8, places=6)
        self.assertAlmostEqual(lo[0], 2.1, places=6)


# ----------------------------------------------------------------------------------------------------
# door kinematics
# Door kinematics and time-dependent parameters (report 8.4 and 8.5): the explicit smoothstep law, the motion verifier, hinge-anchored resizing and the
# sinusoidal / linear motion laws, each checked against the exact formula. Evaluated animation needs the SLAI Animation Agent; those tests skip where it is absent.
AVAILABLE_doorkinematics = AB.BRIDGE.available
SKIP_doorkinematics = f"the SLAI Animation Agent is not importable here ({AB.BRIDGE.reason})"


def door_project(*, angle: float = 0.0, hinge: str = "start", swing: str = "left", width: int = 900, duration: float = 2.0):
    p = Project.create("Kinematics")
    level = p.manifest["levels"][0]["id"]
    x1, y1 = 6.0 * math.cos(math.radians(angle)), 6.0 * math.sin(math.radians(angle))
    wall = p.execute("model.add_wall", {"start": [0, 0], "end": [x1 * 1000, y1 * 1000], "level": level, "thickness": 200, "height": 3})["result"]["id"]
    door = p.execute("model.add_door", {"wall": wall, "offset": 3.0, "width": width, "hinge": hinge, "swing": swing})["result"]["id"]
    return p, wall, door


class Law(unittest.TestCase):
    def test_law(self):
        with self.subTest("smoothstep values for a 90 degree swing over two seconds"):
            got = [D.eased_angle(t, 0.0, 2.0, 90.0) for t in (0.0, 0.5, 1.0, 1.5, 2.0)]
            for g, want in zip(got, (0.0, 14.0625, 45.0, 75.9375, 90.0)):
                self.assertAlmostEqual(g, want, places=9)
        with self.subTest("smoothstep is clamped and has zero end slopes"):
            self.assertEqual((D.smoothstep(-1), D.smoothstep(2)), (0.0, 1.0))
            h = 1e-6
            self.assertAlmostEqual((D.smoothstep(h) - D.smoothstep(0)) / h, 0.0, places=4)
            self.assertAlmostEqual((D.smoothstep(1) - D.smoothstep(1 - h)) / h, 0.0, places=4)
        with self.subTest("an empty time span is refused"):
            with self.assertRaises(BadRequest):
                D.eased_angle(1.0, 1.0, 1.0, 90.0)


@unittest.skipUnless(AVAILABLE_doorkinematics, SKIP_doorkinematics)
class Verified(unittest.TestCase):
    def test_a_swung_door_passes_every_check(self):
        for hinge, swing in (("start", "left"), ("start", "right"), ("end", "left"), ("end", "right")):
            with self.subTest(hinge=hinge, swing=swing):
                p, _, door = door_project(hinge=hinge, swing=swing)
                p.execute("anim.settings", {"duration": 2.0, "fps": 24})
                p.execute("anim.swing_door", {"id": door, "degrees": 90, "start": 0, "end": 2.0})
                v = D.verify_motion(p, door)
                self.assertTrue(v["ok"], v["checks"])
                self.assertLess(v["max_angle_error_deg"], 1e-6)
                self.assertLess(v["max_hinge_drift_m"], 1e-9)
                self.assertGreaterEqual(v["samples"], 49)

    def test_the_motion_on_a_rotated_wall_is_checked_in_the_walls_frame(self):
        p, _, door = door_project(angle=37.0)
        p.execute("anim.settings", {"duration": 2.0, "fps": 24})
        p.execute("anim.swing_door", {"id": door, "degrees": 75, "start": 0.5, "end": 1.5})
        self.assertTrue(D.verify_motion(p, door)["ok"])

    def test_a_door_with_no_swing_is_refused_not_passed(self):
        p, _, door = door_project()
        with self.assertRaises(BadRequest):
            D.verify_motion(p, door)

    def test_a_motion_that_is_not_the_smoothstep_law_fails_the_law_check(self):
        p, _, door = door_project()
        p.execute("anim.settings", {"duration": 2.0, "fps": 24})
        p.execute("anim.swing_door", {"id": door, "degrees": 90, "start": 0, "end": 2.0})
        p.execute("anim.interpolation", {"id": door, "property": "turn", "interpolation": "linear"})
        v = D.verify_motion(p, door)
        self.assertFalse(v["ok"])
        self.assertFalse(v["checks"]["follows_smoothstep_law"])
        self.assertTrue(v["checks"]["hinge_axis_fixed_in_world"])             # still the same pivot: only the timing differs
        self.assertGreater(v["max_angle_error_deg"], 1.0)

    def test_the_sample_count_is_bounded(self):
        p, _, door = door_project()
        p.execute("anim.swing_door", {"id": door, "degrees": 90, "start": 0, "end": 1.0})
        for bad in (2, 1001, True, "9"):
            with self.assertRaises(BadRequest):
                D.verify_motion(p, door, samples=bad)


class HingedResize(unittest.TestCase):
    def test_hinged_resize(self):
        with self.subTest("hinge anchor keeps the hinge and moves the free edge"):
            for hinge in ("start", "end"):
                for angle in (0.0, 37.0):
                    with self.subTest(hinge=hinge, angle=angle):
                        p, _, door = door_project(hinge=hinge, angle=angle)
                        before = D.hinge_position(p, door)
                        r = p.execute("model.resize_door", {"id": door, "width": 1200})["result"]
                        after = D.hinge_position(p, door)
                        self.assertAlmostEqual(r["hinge_moved_m"], 0.0, places=9)
                        self.assertAlmostEqual(math.dist(before, after), 0.0, places=9)
                        self.assertAlmostEqual(r["width"], 1.2, places=9)
                        expected = 3.0 - 0.45 + 0.6 if hinge == "start" else 3.0 + 0.45 - 0.6
                        self.assertAlmostEqual(r["offset"], expected, places=9)
        with self.subTest("shrinking also keeps the hinge"):
            p, _, door = door_project(hinge="end")
            before = D.hinge_position(p, door)
            p.execute("model.resize_door", {"id": door, "width": 700})
            self.assertAlmostEqual(math.dist(before, D.hinge_position(p, door)), 0.0, places=9)
        with self.subTest("centre anchor is what a plain width edit does"):
            p, _, door = door_project()
            r = p.execute("model.resize_door", {"id": door, "width": 800, "anchor": "centre"})["result"]
            self.assertAlmostEqual(r["offset"], 3.0, places=9)
            self.assertAlmostEqual(r["hinge_moved_m"], 0.05, places=9)             # hinge at 2.55 -> 2.60: the centre stays, so the hinge edge moves by half the change
        with self.subTest("a door too wide for the wall is refused and left alone"):
            p, wall, door = door_project()
            before_hinge, before_rev = D.hinge_position(p, door), p.manifest.get("revision")
            with self.assertRaises(BadRequest):
                p.execute("model.resize_door", {"id": door, "width": 20000})
            self.assertEqual(D.hinge_position(p, door), before_hinge)
            self.assertEqual(p.manifest.get("revision"), before_rev)
        with self.subTest("only a door and known anchors are accepted"):
            p, wall, door = door_project()
            with self.assertRaises(BadRequest):
                p.execute("model.resize_door", {"id": door, "width": 900, "anchor": "left"})
            with self.assertRaises(BadRequest):
                p.execute("model.resize_door", {"id": wall, "width": 900})
        with self.subTest("undo restores the door"):
            p, _, door = door_project()
            before = D.hinge_position(p, door)
            p.execute("model.resize_door", {"id": door, "width": 1100})
            p.undo()
            self.assertEqual(D.hinge_position(p, door), before)

    @unittest.skipUnless(AVAILABLE_doorkinematics, SKIP_doorkinematics)
    def test_the_swing_still_verifies_and_stays_on_its_pivot_after_a_hinged_resize(self):
        p, _, door = door_project()
        p.execute("anim.settings", {"duration": 2.0, "fps": 24})
        p.execute("anim.swing_door", {"id": door, "degrees": 90, "start": 0, "end": 2.0})
        before = D.hinge_position(p, door)
        p.execute("model.resize_door", {"id": door, "width": 1000})
        v = D.verify_motion(p, door)
        self.assertTrue(v["ok"], v["checks"])
        self.assertAlmostEqual(math.dist(before, D.hinge_position(p, door)), 0.0, places=9)


@unittest.skipUnless(AVAILABLE_doorkinematics, SKIP_doorkinematics)
class TimeLaws(unittest.TestCase):
    def setUp(self):
        self.p, self.wall, self.door = door_project()
        self.p.execute("anim.settings", {"duration": 4.0, "fps": 24})

    def evaluated_turn(self, t):
        base = self.p.model.world_transform(self.door)
        wt = AB.BRIDGE.evaluate(self.p.model, t).get_object_state(self.door)["world_transform"]
        return math.degrees(math.atan2(wt[4], wt[0]) - math.atan2(base[4], base[0]))

    def test_sinusoid_matches_theta0_plus_a_sin_wt_between_the_keys(self):
        r = self.p.execute("anim.law", {"id": self.door, "kind": "sinusoid", "amplitude": 30, "period": 2.0, "offset": 5, "start": 0, "end": 4.0})["result"]
        self.assertLess(r["max_error"], 0.05)
        for t in (0.1, 0.37, 0.5, 1.0, 1.23, 1.5, 2.9, 3.333):                  # off-key times, so this is interpolation and not the keys themselves
            want = 5 + 30 * math.sin(2 * math.pi * t / 2.0)
            self.assertAlmostEqual(self.evaluated_turn(t), want, delta=0.05, msg=f"t={t}")

    def test_the_error_falls_with_more_keys_and_is_what_the_cubic_error_term_predicts(self):
        errors = []
        for k in (6, 12, 24):
            r = self.p.execute("anim.law", {"id": self.door, "kind": "sinusoid", "amplitude": 30, "period": 2.0, "keys_per_period": k, "tolerance": 5.0})["result"]
            errors.append(r["max_error"])
        self.assertGreater(errors[0], errors[1])
        self.assertGreater(errors[1], errors[2])
        self.assertLess(errors[2], errors[1] / 8)                                  # Hermite with exact tangents: error ~ h^4, so doubling the keys cuts it by about 16
        self.assertLess(errors[1], 1.96e-4 * 30 * 1.5)                              # (2 pi / k)^4 / 384 * A, with slack for frame-rounded key times

    def test_too_coarse_a_sampling_is_refused_and_leaves_the_animation_alone(self):
        self.p.execute("anim.law", {"id": self.door, "kind": "sinusoid", "amplitude": 30, "period": 2.0, "tolerance": 0.05})
        keys_before = [len(t["keyframes"]) for t in self.p.model.animation()["tracks"]]
        with self.assertRaises(Conflict) as ctx:
            self.p.execute("anim.law", {"id": self.door, "kind": "sinusoid", "amplitude": 30, "period": 2.0, "keys_per_period": 4, "tolerance": 0.001})
        self.assertIn("more keys", str(getattr(ctx.exception, "hint", "") or ctx.exception).lower())
        self.assertEqual([len(t["keyframes"]) for t in self.p.model.animation()["tracks"]], keys_before)

    def test_linear_law_is_exact(self):
        r = self.p.execute("anim.law", {"id": self.door, "kind": "linear", "velocity": [0.1, 0.0, 0.02], "offset": [0.0, 0.0, 0.0], "start": 0, "end": 4.0})["result"]
        self.assertEqual(r["keys"], 2)
        self.assertLess(r["max_error"], 1e-9)
        base = self.p.model.world_transform(self.door)
        for t in (0.0, 1.0, 2.5, 4.0):
            wt = AB.BRIDGE.evaluate(self.p.model, t).get_object_state(self.door)["world_transform"]
            self.assertAlmostEqual(wt[3] - base[3], 0.1 * t, places=9)
            self.assertAlmostEqual(wt[11] - base[11], 0.02 * t, places=9)

    def test_the_value_is_held_outside_the_window(self):
        self.p.execute("anim.law", {"id": self.door, "kind": "sinusoid", "amplitude": 30, "period": 1.0, "start": 1.0, "end": 2.0})
        self.assertAlmostEqual(self.evaluated_turn(0.0), 0.0, places=6)
        self.assertAlmostEqual(self.evaluated_turn(3.9), 30 * math.sin(2 * math.pi * 1.0), places=6)       # sin(2 pi) = 0

    def test_a_law_replaces_the_earlier_track_rather_than_adding_to_it(self):
        self.p.execute("anim.swing_door", {"id": self.door, "degrees": 90, "start": 0, "end": 2.0})
        self.p.execute("anim.law", {"id": self.door, "kind": "sinusoid", "amplitude": 10, "period": 2.0})
        turns = [t for t in self.p.model.animation()["tracks"] if t["property"] == "rotation_angle"]
        self.assertEqual(len(turns), 1)
        self.assertAlmostEqual(self.evaluated_turn(0.5), 10.0, delta=0.05)

    def test_undo_restores_the_earlier_animation(self):
        self.p.execute("anim.swing_door", {"id": self.door, "degrees": 90, "start": 0, "end": 2.0})
        before = self.evaluated_turn(1.0)
        self.p.execute("anim.law", {"id": self.door, "kind": "sinusoid", "amplitude": 10, "period": 2.0})
        self.p.undo()
        self.assertAlmostEqual(self.evaluated_turn(1.0), before, places=9)

    def test_bad_input_is_refused_with_a_reason(self):
        cases = [{"kind": "spiral"}, {"kind": "linear"}, {"kind": "linear", "velocity": [0, 0, 0]}, {"kind": "linear", "velocity": [1, 0]},
                 {"kind": "sinusoid", "amplitude": 0, "period": 1}, {"kind": "sinusoid", "amplitude": 30}, {"kind": "sinusoid", "amplitude": 30, "period": 0},
                 {"kind": "sinusoid", "amplitude": 170, "period": 1, "offset": 20}, {"kind": "sinusoid", "amplitude": 30, "period": 1, "start": 2, "end": 1},
                 {"kind": "sinusoid", "amplitude": 30, "period": 1, "end": 99}, {"kind": "sinusoid", "amplitude": 30, "period": 1, "keys_per_period": 2},
                 {"kind": "sinusoid", "amplitude": float("nan"), "period": 1}]
        for c in cases:
            with self.subTest(c=c):
                with self.assertRaises(BadRequest):
                    self.p.execute("anim.law", {"id": self.door, **c})

    def test_a_period_shorter_than_the_frame_resolution_is_refused(self):
        with self.assertRaises(BadRequest):
            self.p.execute("anim.law", {"id": self.door, "kind": "sinusoid", "amplitude": 10, "period": 0.05, "keys_per_period": 12})


@unittest.skipUnless(AVAILABLE_doorkinematics, SKIP_doorkinematics)
class PresetEasing(unittest.TestCase):
    """A preset that starts after 0 s has a hold key at 0 s; its start key must still ease (zero slope), or the motion overshoots before it begins."""
    def test_a_late_slide_stays_between_its_end_points(self):
        p, _, door = door_project()
        p.execute("anim.settings", {"duration": 4.0, "fps": 24})
        p.execute("anim.preset", {"id": door, "kind": "slide", "params": {"by": [2.0, 0, 0]}, "start": 1.0, "end": 3.0})
        base = p.model.world_transform(door)
        xs = [AB.BRIDGE.evaluate(p.model, t / 24).get_object_state(door)["world_transform"][3] - base[3] for t in range(0, 97)]
        self.assertGreaterEqual(min(xs), -1e-9)
        self.assertLessEqual(max(xs), 2.0 + 1e-9)
        self.assertTrue(all(b >= a - 1e-9 for a, b in zip(xs, xs[1:])))
        self.assertAlmostEqual(xs[48], 1.0, places=9)                             # halfway through the window the smoothstep is at 1/2



@unittest.skipUnless(AVAILABLE_doorkinematics, SKIP_doorkinematics)
class Route(ServerCase):
    def test_verify_route_and_commands_over_http(self):
        a = self.api
        a.post("/api/project/new", {"name": "Kinematics", "unit": "mm"})
        level = a.get("/api/project/tree")["levels"][0]["id"]
        wall = a.cmd("model.add_wall", {"start": [0, 0], "end": [6000, 0], "level": level, "thickness": 200, "height": 3})["result"]["id"]
        door = a.cmd("model.add_door", {"wall": wall, "offset": 3.0, "width": 900})["result"]["id"]
        self.assertEqual(a.call("GET", f"/api/doors/{door}/swing/verify")[0], 400)               # no swing animation yet: refused, not passed
        a.cmd("anim.settings", {"duration": 2.0, "fps": 24})
        a.cmd("anim.swing_door", {"id": door, "degrees": 90, "start": 0.25, "end": 1.75})
        status, out = a.call("GET", f"/api/doors/{door}/swing/verify?samples=25")
        self.assertEqual(status, 200)
        self.assertTrue(out["data"]["ok"], out["data"]["checks"])
        self.assertEqual(a.call("GET", f"/api/doors/{door}/swing/verify?samples=abc")[0], 400)
        resized = a.cmd("model.resize_door", {"id": door, "width": 1100})["result"]
        self.assertAlmostEqual(resized["hinge_moved_m"], 0.0, places=9)
        law = a.cmd("anim.law", {"id": door, "kind": "sinusoid", "amplitude": 20, "period": 1.0})["result"]
        self.assertLess(law["max_error"], 0.05)


if __name__ == "__main__":
    unittest.main()
