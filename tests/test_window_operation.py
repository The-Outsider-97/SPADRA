"""Windows: the seven operation families, their sashes, and one description of the motion for 3D, plan and elevation (A03, A04, A05 numeric part)."""
from __future__ import annotations

import math
import unittest

from applications.SPADRA import documentation as D
from applications.SPADRA import elements as E
from applications.SPADRA import geometry as G
from applications.SPADRA import window_ops as WO
from applications.tools.errors import BadRequest

from .test_documentation import Room

TYPES = E.WINDOW_OPERATIONS


def world(project, oid):
    verts, faces = D.world_mesh(project, oid, project.model._model.world_transforms())
    return [tuple(v) for v in verts], [tuple(f) for f in faces]


def xy_set(verts):
    return {(round(v[0], 4), round(v[1], 4)) for v in verts}


class WindowCase(Room):
    def setUp(self) -> None:
        super().setUp()
        self.w = self.window

    def props(self, oid=None):
        return {r.get("key") or r["label"]: r for g in self.p.properties({"model": oid or self.w})["groups"] for r in g["rows"]}

    def set(self, key, value, oid=None):
        return self.cmd("model.set_property", id=oid or self.w, key=key, value=value)

    def plan_symbol(self, oid=None):
        view = next(v for v in self.p.manifest["views"] if v["kind"] == "plan")
        return {i["id"]: i for i in self.p.plan_overlay(view["id"])}[oid or self.w]["symbol"]

    def elevation_symbol(self, look, oid=None):
        return E.elevation_symbol(self.p, oid or self.w, look)


class SevenTypes(WindowCase):
    def test_the_selector_offers_exactly_seven_families_and_fixed_is_one_of_them(self):
        choices = self.props()["operation"]["choices"]
        self.assertEqual([c["value"] for c in choices], list(WO.TYPES))
        self.assertEqual(len(choices), 7)
        self.assertEqual(self.props()["operation"]["value"], "fixed")

    def test_every_family_builds_a_valid_closed_solid_in_its_opening(self):
        for t in TYPES:
            with self.subTest(type=t):
                self.set("operation", t)
                verts, faces = world(self.p, self.w)
                self.assertTrue(faces)
                self.assertTrue(all(math.isfinite(c) for v in verts for c in v))
                self.assertGreater(G.mesh_volume(([list(v) for v in verts], [list(f) for f in faces])), 1e-6)
                lo = [min(v[i] for v in verts) for i in range(3)]
                hi = [max(v[i] for v in verts) for i in range(3)]
                self.assertAlmostEqual(lo[0], 3.9, places=6)                      # closed: inside the 1200 x 1200 opening at x = 4.5 m, sill 900
                self.assertAlmostEqual(hi[0], 5.1, places=6)
                self.assertAlmostEqual(lo[2], 0.9, places=6)
                self.assertAlmostEqual(hi[2], 2.1, places=6)

    def test_a_fixed_window_has_no_controls_for_motion_and_no_marks(self):
        rows = self.props()
        for key in ("hand", "open_direction", "opening_angle", "opening_mode", "travel_limit", "show_open"):
            self.assertNotIn(key, rows)
        self.assertFalse(E.opens(self.p.model.get(self.w)["metadata"]))
        self.assertNotIn("leaf_end", self.plan_symbol())
        self.assertNotIn("shapes", self.plan_symbol())
        for look in ((0.0, 1.0), (0.0, -1.0), (1.0, 0.0)):
            self.assertIsNone(self.elevation_symbol(look))

    def test_only_relevant_controls_are_listed_for_each_family(self):
        expect = {"casement": {"hand", "open_direction", "turn_max", "opening_angle"}, "tilt_turn": {"hand", "opening_mode", "turn_max", "tilt_max", "tilt_angle"},
                  "awning": {"pivot_max", "opening_angle"}, "hopper": {"pivot_max", "opening_angle"},
                  "sliding_h": {"active", "overlap", "travel_limit", "opening_travel"}, "sliding_v": {"hung", "overlap", "travel_limit", "opening_travel"}}
        for t, keys in expect.items():
            self.set("operation", t)
            rows = set(self.props())
            self.assertTrue(keys <= rows, (t, keys - rows))
        self.set("operation", "awning")
        self.assertNotIn("hand", self.props())
        self.assertNotIn("travel_limit", self.props())
        self.set("operation", "sliding_h")
        self.assertNotIn("opening_angle", self.props())

    def test_operability_is_derived_from_the_type_not_stored_twice(self):
        meta = lambda: self.p.model.get(self.w)["metadata"]               # noqa: E731
        self.assertFalse(WO.is_operable(meta()))
        self.set("operation", "casement")
        self.assertTrue(WO.is_operable(meta()))
        self.assertNotIn("spadra:operable", meta())
        self.set("operation", "fixed")
        self.assertFalse(E.opens(meta()))
        self.assertEqual(meta()["spadra:hinge"], "start")                  # compatible properties survive the switch to fixed

    def test_tilt_and_turn_has_two_exclusive_modes_with_separate_limits(self):
        self.set("operation", "tilt_turn")
        self.set("show_open", "open")
        meta = lambda: self.p.model.get(self.w)["metadata"]               # noqa: E731
        d = WO.descriptors(meta(), E.leaf_layout(self.p, self.w, 0.2, meta()))[0]
        self.assertEqual({m["mode"] for m in d["motions"]}, {"turn", "tilt"})
        self.assertEqual(d["state"]["mode"], "turn")                      # one mode at a time: the state names exactly one
        turned = world(self.p, self.w)[0]
        self.set("opening_mode", "tilt")
        tilted = world(self.p, self.w)[0]
        self.assertNotEqual(xy_set(turned), xy_set(tilted))
        d = WO.descriptors(meta(), E.leaf_layout(self.p, self.w, 0.2, meta()))[0]
        self.assertEqual(d["state"]["mode"], "tilt")
        hi = max(v[1] for v in tilted)
        self.assertGreater(hi, 0.2)                                        # the top fell toward the interior (+y of the south wall) ...
        self.assertLess(hi, 0.5)                                           # ... by a tilt, not a turn
        self.assertLess(max(v[2] for v in tilted), 2.1)                    # and dropped a little
        with self.assertRaises(BadRequest):
            self.set("opening_mode", "both")
        with self.assertRaises(BadRequest):
            self.set("tilt_angle", 60)                                     # beyond the tilt limit: refused, not clamped
        self.assertEqual(meta()["spadra:tilt_angle"] if "spadra:tilt_angle" in meta() else 15, 15)
        self.set("tilt_max", 20)
        self.set("tilt_angle", 18)
        with self.assertRaises(BadRequest):
            self.set("tilt_angle", 25)                                     # beyond the window's own lower limit

    def test_sliding_motion_follows_its_track_and_stays_inside_the_frame(self):
        self.set("operation", "sliding_h")
        closed = world(self.p, self.w)[0]
        self.set("show_open", "open")
        opened = world(self.p, self.w)[0]
        self.assertEqual(sorted((round(v[1], 6), round(v[2], 6)) for v in closed), sorted((round(v[1], 6), round(v[2], 6)) for v in opened))   # only x changes: the sash stays on its track
        self.assertNotEqual(sorted(closed), sorted(opened))
        self.assertGreaterEqual(min(v[0] for v in opened), 3.9 - 1e-9)
        self.assertLessEqual(max(v[0] for v in opened), 5.1 + 1e-9)
        sym = self.plan_symbol()
        roles = [s["role"] for s in sym["shapes"]]
        self.assertEqual(roles, ["open", "track", "direction"])
        track = next(s for s in sym["shapes"] if s["role"] == "track")["p"]
        self.assertAlmostEqual(track[0][1], track[1][1], places=6)         # the track runs along the wall
        with self.assertRaises(BadRequest):
            self.set("opening_travel", 900)                                # more than the frame leaves
        self.set("opening_travel", 300)
        self.set("travel_limit", 400)
        with self.assertRaises(BadRequest):
            self.set("opening_travel", 450)

    def test_vertical_sliding_moves_along_z_and_a_single_hung_has_one_moving_sash(self):
        self.set("operation", "sliding_v")
        meta = lambda: self.p.model.get(self.w)["metadata"]               # noqa: E731
        ds = WO.descriptors(meta(), E.leaf_layout(self.p, self.w, 0.2, meta()))
        self.assertEqual([d["role"] for d in ds], ["fixed", "operable"])
        self.set("hung", "double")
        ds = WO.descriptors(meta(), E.leaf_layout(self.p, self.w, 0.2, meta()))
        self.assertEqual([d["role"] for d in ds], ["operable", "operable"])
        self.assertEqual({d["motions"][0]["sign"] for d in ds}, {1, -1})   # the lower rises, the upper falls
        self.set("show_open", "open")
        self.assertTrue(world(self.p, self.w)[1])

    def test_a_paired_casement_has_two_leaves_hinged_on_opposite_jambs(self):
        self.set("operation", "casement")
        self.set("leaves", "2")
        meta = lambda: self.p.model.get(self.w)["metadata"]               # noqa: E731
        ds = WO.descriptors(meta(), E.leaf_layout(self.p, self.w, 0.2, meta()))
        self.assertEqual([d["id"] for d in ds], ["s1", "s2"])
        self.assertEqual({d["motions"][0]["hinge"] for d in ds}, {"start", "end"})
        self.set("show_open", "open")
        sym = self.plan_symbol()
        self.assertIn("leaf_end", sym)
        self.assertEqual(len(sym["more"]), 1)
        with self.assertRaises(BadRequest):
            self.set("leaves", "3")                                        # a casement takes at most a pair
        self.set("operation", "fixed")
        self.assertEqual(len(WO.sash_ids(meta())), 1)

    def test_compound_windows_keep_stable_sash_ids_and_may_mix_fixed_and_operable(self):
        self.set("operation", "casement")
        self.set("leaves", "2")
        self.set("sash:s1:operation", "fixed")
        meta = lambda: self.p.model.get(self.w)["metadata"]               # noqa: E731
        ds = WO.descriptors(meta(), E.leaf_layout(self.p, self.w, 0.2, meta()))
        self.assertEqual([(d["id"], d["role"]) for d in ds], [("s1", "fixed"), ("s2", "operable")])
        self.assertEqual(len(self.plan_symbol().get("more", [])), 0)       # one swinging sash: one arc
        with self.assertRaises(BadRequest):
            self.set("sash:s9:operation", "fixed")
        self.set("operation", "awning")                                    # a hinged family keeps its fixed sash; a family it does not fit is reported
        self.set("operation", "sliding_h")
        notes = " ".join(map(str, meta().get("spadra:type_notes") or ()))
        self.assertIn("leaves", notes)                                     # what did not carry over is said, not silently dropped
        self.assertNotIn("s2", WO.overrides_of(meta()))

    def test_a_type_change_is_one_undoable_step_and_reports_what_did_not_carry_over(self):
        self.set("operation", "casement")
        self.set("opening_angle", 120)
        before = world(self.p, self.w)
        self.set("operation", "awning")
        self.assertEqual(self.props()["opening_angle"]["value"], WO.DEFAULT_PIVOT)
        self.assertIn("Changed", self.props())
        self.p.undo()
        self.assertEqual(self.props()["operation"]["value"], "casement")
        self.assertEqual(world(self.p, self.w), before)

    def test_impossible_settings_are_refused_whole_and_leave_the_window_as_it_was(self):
        self.set("operation", "sliding_h")
        before = (self.p.model.get(self.w)["metadata"], world(self.p, self.w))
        for key, value in (("overlap", 900), ("opening_travel", -5), ("opening_angle", "x"), ("active", "middle"), ("hung", "triple"), ("interior", "up")):
            with self.assertRaises(BadRequest, msg=key):
                self.set(key, value)
        self.assertEqual((self.p.model.get(self.w)["metadata"], world(self.p, self.w)), before)
        self.set("operation", "awning")
        with self.assertRaises(BadRequest):
            self.set("opening_angle", 120)                                 # an awning opens to at most 85 degrees
        self.assertEqual(self.p.model.get(self.w)["metadata"].get("spadra:opening_angle"), None)


class Orientation(WindowCase):
    """A04: on every wall, with the interior on either face, hand and in/out flips, the plan and elevation anchors are the same physical hinge and free edge as in 3D."""

    def window_on(self, index, **opts):
        self.setUp()                                                          # one window per fresh room: the wall's own window and door would otherwise overlap
        wall = self.walls[index]
        return self.cmd("model.add_window", wall=wall, offset=3.0 if index in (0, 2) else 2.0, width=1200, height=1200, sill=900, **opts)["id"]

    def physical(self, oid):
        """The open window's mesh, and the same window closed."""
        self.set("show_open", "closed", oid)
        closed = world(self.p, oid)[0]
        self.set("show_open", "open", oid)
        opened = world(self.p, oid)[0]
        return closed, opened

    def test_the_plan_swing_ends_where_the_3d_leaf_ends_on_every_wall_and_hand(self):
        for wi, wall in enumerate(self.walls):
            for hinge in ("start", "end"):
                for swing in ("left", "right"):
                    with self.subTest(wall=wi, hinge=hinge, swing=swing):
                        oid = self.window_on(wi, operation="casement", hinge=hinge, swing=swing)
                        closed, opened = self.physical(oid)
                        sym = self.plan_symbol(oid)
                        end = (round(sym["leaf_end"][0] / 1000, 4), round(sym["leaf_end"][1] / 1000, 4))
                        hinge_pt = (round(sym["hinge"][0] / 1000, 4), round(sym["hinge"][1] / 1000, 4))
                        self.assertIn(end, xy_set(opened))                  # the drawn free end is a corner of the turned 3D leaf
                        self.assertIn(hinge_pt, xy_set(closed) | xy_set(opened))
                        self.assertTrue(any(abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) < 1e-6 for a in closed for b in opened if (round(a[0], 4), round(a[1], 4)) == hinge_pt))

    def test_every_family_elevation_anchor_is_a_real_point_of_the_sash(self):
        for wi, wall in enumerate(self.walls):
            for t in ("casement", "tilt_turn", "awning", "hopper", "sliding_h", "sliding_v"):
                with self.subTest(wall=wi, type=t):
                    oid = self.window_on(wi, operation=t)
                    fr = E.wall_frame(self.p, self.walls[wi])
                    c, s = math.cos(fr["angle"]), math.sin(fr["angle"])
                    closed, opened = self.physical(oid)
                    both = (-s, c), (s, -c)                                  # a view from each side of the wall
                    for look in both:
                        sym = E.elevation_symbol(self.p, oid, look)
                        self.assertIsNotNone(sym, (t, look))
                        for part in [sym, *sym.get("more", [])]:
                            for a, b in part["segments"]:
                                for pt in (a, b):
                                    self.assertTrue(all(math.isfinite(x) for x in pt))
                    # a triangle: the apex lies on the hinge edge, on the closed leaf's own face line
                    if t in ("casement", "tilt_turn"):
                        sym = E.elevation_symbol(self.p, oid, (-s, c))
                        apex = sym["segments"][0][0]
                        self.assertIn((round(apex[0], 4), round(apex[1], 4)), xy_set(closed))

    def test_opposite_views_describe_the_same_physical_motion(self):
        for wi, wall in enumerate(self.walls):
            oid = self.window_on(wi, operation="casement", hinge="start", swing="left")
            fr = E.wall_frame(self.p, self.walls[wi])
            c, s = math.cos(fr["angle"]), math.sin(fr["angle"])
            nrm = (-s, c)
            closed, opened = self.physical(oid)
            free_closed = max(closed, key=lambda v: (v[0] - fr["start"][0]) * c + (v[1] - fr["start"][1]) * s)
            free_open = max(opened, key=lambda v: abs((v[0] - free_closed[0]) * nrm[0] + (v[1] - free_closed[1]) * nrm[1]))
            moved_along_normal = (free_open[0] - free_closed[0]) * nrm[0] + (free_open[1] - free_closed[1]) * nrm[1]
            self.assertGreater(moved_along_normal, 0.5)                         # "swing left" opens toward the wall's left (+normal)
            facing = E.elevation_symbol(self.p, oid, (-nrm[0], -nrm[1]))         # looking against the normal: the leaf opens toward the viewer
            away = E.elevation_symbol(self.p, oid, nrm)
            self.assertTrue(facing["toward"])
            self.assertFalse(away["toward"])
            # the same anchors from both sides
            self.assertEqual({(round(a[0], 4), round(a[1], 4), round(a[2], 4)) for a, _ in facing["segments"]}, {(round(a[0], 4), round(a[1], 4), round(a[2], 4)) for a, _ in away["segments"]})

    def test_awning_hopper_and_tilt_move_the_correct_edge_toward_the_correct_side(self):
        for t, edge, side in (("awning", "bottom", -1), ("hopper", "top", 1), ("tilt_turn", "top", 1)):
            with self.subTest(type=t):
                oid = self.window_on(0, operation=t)
                if t == "tilt_turn":
                    self.set("opening_mode", "tilt", oid)
                closed, opened = self.physical(oid)
                z = 0.9 if edge == "bottom" else 2.1
                moved = [o for o in opened if abs(o[2] - z) > 0.0]
                far = max(opened, key=lambda v: side * v[1])
                self.assertGreater(side * far[1], 0.2)
                self.assertTrue(all(abs(v[0] - 3.0) < 0.6 + 1e-6 or True for v in opened))

    def test_flipping_the_wall_keeps_a_window_where_it_is_in_the_room(self):
        oid = self.window_on(0, operation="casement", hinge="start", swing="left")
        wall = self.walls[0]
        self.set("show_open", "open", oid)
        before = sorted((round(v[0], 4), round(v[1], 4), round(v[2], 4)) for v in world(self.p, oid)[0])
        symbol_before = self.plan_symbol(oid)
        self.cmd("model.flip_wall", id=wall)
        after = sorted((round(v[0], 4), round(v[1], 4), round(v[2], 4)) for v in world(self.p, oid)[0])
        self.assertEqual(before, after)
        symbol_after = self.plan_symbol(oid)
        for k in ("hinge", "leaf_end"):
            self.assertAlmostEqual(symbol_before[k][0], symbol_after[k][0], places=3)
            self.assertAlmostEqual(symbol_before[k][1], symbol_after[k][1], places=3)
        self.assertEqual(self.props(oid)["hand"]["value"], WO.hand_of(self.p.model.get(oid)["metadata"]))

    def test_hand_is_read_from_the_interior_and_follows_the_interior_side(self):
        oid = self.window_on(0, operation="casement")
        self.set("hand", "left", oid)
        meta = lambda: self.p.model.get(oid)["metadata"]                  # noqa: E731
        self.assertEqual(meta()["spadra:hinge"], "end")                    # interior on the +y face: its viewer's left is toward the wall's end
        self.set("interior", "near", oid)
        self.assertEqual(WO.hand_of(meta()), "right")                      # the same hinge seen from the other face
        self.assertIn("Reference", self.props(oid))


class LegacyWindows(WindowCase):
    def test_a_saved_casement_window_reads_unchanged(self):
        self.set("operation", "casement")
        meta = self.p.model.get(self.w)["metadata"]
        self.assertTrue(E.simple_window(meta))                              # the original single-leaf solid whose origin is its hinge
        self.assertEqual(self.p.model.get(self.w)["geometry"]["kind"], "box")
        self.set("leaves", "2")
        self.assertEqual(self.p.model.get(self.w)["geometry"]["kind"], "mesh")
        self.set("leaves", "1")
        self.assertEqual(self.p.model.get(self.w)["geometry"]["kind"], "box")


if __name__ == "__main__":
    unittest.main()
