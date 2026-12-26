"""Walls: reference sides, locks, stretching and trimming, flipping, and how little a change rewrites."""
from __future__ import annotations

import copy
import math
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import elements as E, model_constraints as MC
from applications.SPADRA.project import Project
from applications.SPADRA.tests.test_bim import Case
from applications.SPADRA.tests.test_dimensions_associative import Base
from applications.SPADRA.tests.test_wall_joins import Joints, area
from applications.tools.errors import BadRequest


# ----------------------------------------------------------------------------------------------------
# wall reference
# Wall placement: the reference line (near face, centre, far face, plus a numeric offset) a wall is drawn along, and what keeps it there.
NS = "spadra"


class WallReference(Case):
    def add(self, a, b, **extra):
        return self.run_("model.add_wall", start=list(a), end=list(b), level=self.l1, thickness=250, height=3.2, **extra)["id"]

    def span_y(self, oid):
        lo, hi = self.p.model.bounds(oid)
        return round(lo[1], 6), round(hi[1], 6)

    def centre(self, oid):
        s = self.meta(oid)[f"{NS}:start"]
        e = self.meta(oid)[f"{NS}:end"]
        return (round(s[0], 6), round(s[1], 6)), (round(e[0], 6), round(e[1], 6))

    # ---------------------------------------------------------------- creation
    def test_near_centre_and_far_put_the_drawn_line_on_that_face(self):
        # path +x: the left (far) side is +y, the near face is the right-hand one
        self.assertEqual(self.span_y(self.add((0, 0), (6000, 0), reference="near")), (0.0, 0.25))
        self.assertEqual(self.span_y(self.add((0, 1000), (6000, 1000), reference="centre")), (0.875, 1.125))
        self.assertEqual(self.span_y(self.add((0, 3000), (6000, 3000), reference="far")), (2.75, 3.0))

    def test_an_old_wall_without_a_reference_is_centred_and_unchanged(self):
        w = self.add((0, 0), (6000, 0))
        self.assertEqual(self.meta(w)[f"{NS}:reference"], "centre")
        self.assertEqual(self.span_y(w), (-0.125, 0.125))

    def test_the_offset_moves_the_wall_from_its_reference_toward_the_far_side(self):
        self.assertEqual(self.span_y(self.add((0, 0), (6000, 0), reference="centre", reference_offset=100)), (-0.025, 0.225))
        self.assertEqual(self.span_y(self.add((0, 2000), (6000, 2000), reference="near", reference_offset=-50)), (1.95, 2.2))

    def test_near_and_far_follow_the_direction_of_the_path(self):
        a = self.span_y(self.add((6000, 0), (0, 0), reference="near"))              # drawn the other way, the right-hand face is the -y one...
        self.assertEqual(a, (-0.25, 0.0))                                           # ...and the wall lies on that side of the line

    def test_a_bad_reference_is_refused(self):
        with self.assertRaises(BadRequest):
            self.add((0, 0), (1000, 0), reference="inside")

    # ---------------------------------------------------------------- after drawing
    def test_changing_the_reference_keeps_the_line_and_moves_the_wall_to_it(self):
        w = self.add((0, 0), (6000, 0), reference="near")
        self.run_("model.set_property", id=w, key="reference", value="far")
        self.assertEqual(self.span_y(w), (-0.25, 0.0))                              # the line stays at y=0; the wall now hangs on its other side
        self.run_("model.set_property", id=w, key="reference", value="centre")
        self.assertEqual(self.span_y(w), (-0.125, 0.125))
        self.run_("model.set_property", id=w, key="reference_offset", value=200)
        self.assertEqual(self.span_y(w), (0.075, 0.325))

    def test_the_reference_survives_a_thickness_change(self):
        for ref, expect in (("near", (0.0, 0.4)), ("far", (-0.4, 0.0)), ("centre", (-0.2, 0.2))):
            w = self.add((0, 0), (6000, 0), reference=ref)
            self.run_("model.set_property", id=w, key="thickness", value=400)
            self.assertEqual(self.span_y(w), expect, ref)
            self.run_("model.set_property", id=w, key="thickness", value=250)
            self.run_("model.delete", id=w)

    def test_a_layered_wall_keeps_its_reference_when_a_layer_is_added(self):
        w = self.add((0, 0), (6000, 0), reference="near")
        self.run_("model.add_layer", id=w, side="right", material="Mineral wool", thickness=100)
        self.assertAlmostEqual(self.meta(w)[f"{NS}:ref_thickness"], 0.35, places=9)
        self.assertAlmostEqual(self.span_y(w)[1] - self.span_y(w)[0], 0.35, places=6)
        self.assertAlmostEqual(self.span_y(w)[0], 0.0, places=6)                    # the near face is still on the drawn line

    # ---------------------------------------------------------------- corners and thickness
    def test_walls_drawn_around_a_corner_by_their_faces_meet_in_a_corner(self):
        a = self.add((0, 0), (6000, 0), reference="near")
        b = self.add((6000, 0), (6000, 4000), reference="near")
        self.assertEqual(self.centre(a)[1], (5.875, 0.125))                          # both centre lines end where they cross
        self.assertEqual(self.centre(b)[0], (5.875, 0.125))
        self.assertEqual(self.meta(a)[f"{NS}:joins"], [b])
        lo, hi = self.p.model.bounds(a)
        self.assertAlmostEqual(lo[0], 0.0, places=6)
        self.assertAlmostEqual(hi[0], 6.0, places=6)                                 # the outer corner is the drawn point, not 125 mm beyond it

    def test_thickening_one_wall_of_a_corner_keeps_the_corner_closed(self):
        a = self.add((0, 0), (6000, 0), reference="near")
        b = self.add((6000, 0), (6000, 4000), reference="near")
        self.run_("model.set_property", id=a, key="thickness", value=400)
        self.assertEqual(self.span_y(a), (0.0, 0.4))
        self.assertEqual(self.centre(a)[1], self.centre(b)[0])                       # the walls still share their corner
        self.assertEqual(self.meta(b)[f"{NS}:joins"], [a])

    def test_changing_the_reference_of_a_wall_in_a_corner_keeps_it_joined(self):
        a = self.add((0, 0), (6000, 0))
        b = self.add((6000, 0), (6000, 4000))
        self.run_("model.set_property", id=a, key="reference", value="near")
        self.assertEqual(self.span_y(a), (0.0, 0.25))
        self.assertEqual(self.centre(a)[1], self.centre(b)[0])

    def test_a_door_does_not_move_when_a_corner_wall_is_re_referenced(self):
        a = self.add((0, 0), (6000, 0))
        b = self.add((6000, 0), (6000, 4000))
        d = self.run_("model.add_door", wall=b, offset=2.0, width=900, height=2100)["id"]
        before = self.p.model.bounds(d)
        self.run_("model.set_property", id=a, key="reference", value="near")
        lo, hi = self.p.model.bounds(d)
        self.assertAlmostEqual(lo[1], before[0][1], places=6)                        # the door stays where it was in the room
        self.assertAlmostEqual(hi[1], before[1][1], places=6)

    # ---------------------------------------------------------------- flip
    def test_flip_reverses_the_path_without_moving_the_wall(self):
        w = self.add((0, 0), (6000, 0), reference="near", reference_offset=30)
        d = self.run_("model.add_door", wall=w, offset=1.5, width=900, height=2100, hinge="start", swing="left")["id"]
        box0, door0 = self.p.model.bounds(w), self.p.model.bounds(d)
        v0 = self.vol(w)
        self.run_("model.flip_wall", id=w)
        m = self.meta(w)
        self.assertEqual(m[f"{NS}:reference"], "far")
        self.assertAlmostEqual(m[f"{NS}:reference_offset"], -0.03)
        self.assertEqual(self.centre(w), ((6.0, 0.155), (0.0, 0.155)))
        for was, now in ((box0, self.p.model.bounds(w)), (door0, self.p.model.bounds(d))):
            for i in (0, 1):
                for j in range(3):
                    self.assertAlmostEqual(was[i][j], now[i][j], places=6)
        self.assertAlmostEqual(self.vol(w), v0, places=6)
        self.assertEqual(self.meta(d)[f"{NS}:hinge"], "end")                         # the same jamb, now at the other end of the path
        self.run_("model.flip_wall", id=w)
        self.assertEqual(self.meta(w)[f"{NS}:reference"], "near")
        self.assertEqual(self.centre(w), ((0.0, 0.155), (6.0, 0.155)))
        self.assertEqual(self.meta(d)[f"{NS}:hinge"], "start")

    def test_flipping_a_wall_in_a_corner_keeps_the_corner(self):
        a = self.add((0, 0), (6000, 0))
        b = self.add((6000, 0), (6000, 4000))
        E.set_wall_corner_mode(self.p, a, b, "end", "through_selected")             # a saved corner style names the wall's ends
        before = dict(self.p.manifest["wall_corners"])
        self.assertTrue(all(f"{a}:end" in k for k in before))
        self.run_("model.flip_wall", id=a)
        self.assertEqual(self.meta(a)[f"{NS}:joins"], [b])
        self.assertEqual(self.meta(b)[f"{NS}:joins"], [a])
        self.assertTrue(all(f"{a}:start" in k and f"{a}:end" not in k for k in self.p.manifest["wall_corners"]))   # the style followed the wall's end

    # ---------------------------------------------------------------- properties and persistence
    def test_properties_expose_the_reference_and_offset(self):
        w = self.add((0, 0), (6000, 0), reference="far", reference_offset=40)
        rows = self.rows(w)
        self.assertEqual(rows["reference"]["value"], "far")
        self.assertEqual(rows["reference_offset"]["value"], 40)
        group = next(g for g in self.p.properties({"model": w})["groups"] if g["title"] == "Placement")
        self.assertEqual(group["action"]["command"], "model.flip_wall")

    def test_the_reference_survives_save_and_reload_and_undo(self):
        w = self.add((0, 0), (6000, 0), reference="near", reference_offset=20)
        with tempfile.TemporaryDirectory() as tmp:
            self.p.save(Path(tmp) / "w.spadra")
            self.p = type(self.p).open(Path(tmp) / "w.spadra")
        self.assertEqual(self.meta(w)[f"{NS}:reference"], "near")
        self.assertEqual(self.span_y(w), (0.02, 0.27))
        self.run_("model.set_property", id=w, key="reference", value="far")
        self.p.undo()
        self.assertEqual(self.meta(w)[f"{NS}:reference"], "near")
        self.assertEqual(self.span_y(w), (0.02, 0.27))

    def test_the_reference_line_is_derived_from_the_centre_line(self):
        w = self.add((0, 0), (6000, 0), reference="far", reference_offset=40)
        a, b = E.wall_reference_line(self.meta(w))
        self.assertAlmostEqual(a[1], 0.0, places=9)
        self.assertAlmostEqual(b[0], 6.0, places=9)

    def test_the_plan_exposes_the_reference_line_for_display_and_snapping(self):
        w = self.add((0, 0), (6000, 0), reference="near")
        plan = next(v for v in self.p.manifest["views"] if v.get("level_id") == self.l1 and v["kind"] == "plan")
        item = next(i for i in self.p.plan_overlay(plan["id"]) if i["id"] == w)
        ref = item["reference"]
        self.assertEqual(ref["kind"], "near")
        self.assertAlmostEqual(ref["a"][1], 0.0, places=6)                           # the drawn line, not the centre line (y = 125 mm)
        self.assertGreater(item["axis"]["a"][1], ref["a"][1])                        # the centre line lies on the far side of a near-face line


# ----------------------------------------------------------------------------------------------------
# wall locks
# Wall locks: the end or a face of a wall held to a grid line, a reference line or another wall, and the line held to the wall: whichever moves, the other follows, in
# the same command and the same undo step.
class WallLocks(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Locks")
        self.lv = self.p.manifest["levels"][0]["id"]

    def cmd(self, op, **params):
        return self.p.execute(op, params)["result"]

    def wall(self, a, b, t=200):
        return self.cmd("model.add_wall", start=a, end=b, level=self.lv, height=3.0, thickness=t)["id"]

    def grid(self, a, b, label):
        return self.cmd("model.add_grid", start=a, end=b, label=label)["id"]

    def ends(self, oid):
        m = E.meta_of(self.p, oid)
        return [[round(c * 1000, 3) for c in m["spadra:start"]], [round(c * 1000, 3) for c in m["spadra:end"]]]

    # -- ends ---------------------------------------------------------------------------------------------------------
    def test_lock_snaps_the_end_onto_the_grid_and_names_the_part(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([5200, -1000], [5200, 4000], "B")
        r = self.cmd("model.lock_wall", id=w, target=g)
        self.assertEqual(r["part"], "end")                                   # the end nearest to the line
        self.assertEqual(self.ends(w)[1], [5200.0, 0.0])
        self.assertEqual(self.ends(w)[0], [0.0, 0.0])                        # the other end did not move

    def test_moving_the_wall_moves_the_grid(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([5000, -1000], [5000, 4000], "B")
        self.cmd("model.lock_wall", id=w, target=g)
        self.cmd("model.move", id=w, dx=1.5, dy=0.0, dz=0.0)
        self.assertEqual(self.ends(g), [[6500.0, -1000.0], [6500.0, 4000.0]])

    def test_lengthening_and_shortening_the_wall_moves_the_grid(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([5000, -1000], [5000, 4000], "B")
        self.cmd("model.lock_wall", id=w, target=g)
        self.cmd("model.set_wall_ends", id=w, end=[7000, 0])
        self.assertEqual(self.ends(g)[0][0], 7000.0)
        self.cmd("model.set_wall_ends", id=w, end=[3000, 0])
        self.assertEqual(self.ends(g)[0][0], 3000.0)

    def test_moving_the_grid_lengthens_the_wall_along_its_own_direction(self):
        w, g = self.wall([0, 0], [5000, 300], t=200), self.grid([5000, -1000], [5000, 4000], "B")
        self.cmd("model.lock_wall", id=w, target=g)
        self.cmd("model.set_grid", id=g, start=[6000, -1000], end=[6000, 4000])
        (sx, sy), (ex, ey) = self.ends(w)
        self.assertEqual((sx, sy), (0.0, 0.0))                               # the other end stays
        self.assertAlmostEqual(ex, 6000.0, places=3)
        self.assertAlmostEqual(ey / ex, 300 / 5000, places=6)               # and it still points the same way

    def test_a_distance_from_the_line_is_held(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([5000, -1000], [5000, 4000], "B")
        self.cmd("model.lock_wall", id=w, target=g, offset=250)
        self.assertEqual(self.ends(w)[1][0], 5250.0)
        self.cmd("model.set_grid", id=g, start=[6000, -1000], end=[6000, 4000])
        self.assertEqual(self.ends(w)[1][0], 6250.0)

    def test_both_ends_to_two_grids(self):
        w = self.wall([0, 0], [5000, 0])
        a, b = self.grid([-100, -1000], [-100, 4000], "A"), self.grid([5200, -1000], [5200, 4000], "B")
        self.cmd("model.lock_wall", id=w, target=a)
        self.cmd("model.lock_wall", id=w, target=b)
        self.assertEqual(self.ends(w), [[-100.0, 0.0], [5200.0, 0.0]])
        self.cmd("model.move", id=w, dx=1.0, dy=0.0, dz=0.0)
        self.assertEqual((self.ends(a)[0][0], self.ends(b)[0][0]), (900.0, 6200.0))
        self.cmd("model.set_grid", id=b, start=[5000, -1000], end=[5000, 4000])
        self.assertEqual(self.ends(w), [[900.0, 0.0], [5000.0, 0.0]])
        self.cmd("model.set_grid", id=a, start=[500, -1000], end=[500, 4000])
        self.assertEqual(self.ends(w)[0][0], 500.0)

    def test_two_walls_on_one_grid_follow_it_together(self):
        a, b = self.wall([0, 0], [5000, 0]), self.wall([0, 3000], [5000, 3000])
        g = self.grid([5000, -1000], [5000, 4000], "B")
        self.cmd("model.lock_wall", id=a, target=g)
        self.cmd("model.lock_wall", id=b, target=g)
        self.cmd("model.set_grid", id=g, start=[5800, -1000], end=[5800, 4000])
        self.assertEqual((self.ends(a)[1][0], self.ends(b)[1][0]), (5800.0, 5800.0))
        self.cmd("model.set_wall_ends", id=a, end=[4000, 0])                    # one wall is shortened: the grid and the other wall follow
        self.assertEqual((self.ends(g)[0][0], self.ends(b)[1][0]), (4000.0, 4000.0))

    # -- faces and lines ----------------------------------------------------------------------------------------------
    def test_a_face_held_to_a_grid_follows_it_and_leads_it(self):
        w, g = self.wall([0, 0], [5000, 0], t=200), self.grid([-500, 1000], [6000, 1000], "1")
        self.cmd("model.lock_wall", id=w, target=g, part="left")             # the far face (left of the path) on the grid line
        self.assertEqual(self.ends(w), [[0.0, 900.0], [5000.0, 900.0]])      # the centre line stands half a thickness from it
        self.cmd("model.set_grid", id=g, start=[-500, 2000], end=[6000, 2000])
        self.assertEqual(self.ends(w), [[0.0, 1900.0], [5000.0, 1900.0]])
        self.cmd("model.move", id=w, dx=0.0, dy=-1.0, dz=0.0)
        self.assertEqual(self.ends(g), [[-500.0, 1000.0], [6000.0, 1000.0]])

    def test_a_turned_wall_turns_its_line(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([-1000, 0], [6000, 0], "1")
        self.cmd("model.lock_wall", id=w, target=g, part="axis")
        self.cmd("model.rotate", ids=[w], angle=90, centre=[0, 0])
        (x0, y0), (x1, y1) = self.ends(g)
        self.assertAlmostEqual(x0, 0.0, places=2)
        self.assertAlmostEqual(x1, 0.0, places=2)
        self.assertGreater(abs(y1 - y0), 1000)                               # it now runs along y, as the wall does

    def test_a_wall_locked_to_a_reference_line_and_the_other_way(self):
        w = self.wall([0, 0], [4000, 0])
        ref = self.cmd("model.add_reference_line", start=[0, 1000], end=[4000, 1000], level=self.lv)["id"]
        self.cmd("model.lock_wall", id=w, target=ref, part="axis")
        self.assertEqual(self.ends(w)[0][1], 1000.0)
        self.cmd("model.move", id=w, dx=0.0, dy=2.0, dz=0.0)
        self.assertAlmostEqual(E.meta_of(self.p, ref)["spadra:start"][1], 3.0)

    def test_a_pinned_reference_line_refuses_the_wall_that_would_move_it(self):
        w = self.wall([0, 0], [4000, 0])
        ref = self.cmd("model.add_reference_line", start=[4200, -1000], end=[4200, 2000], level=self.lv)["id"]
        self.cmd("model.lock_wall", id=w, target=ref)
        self.cmd("model.set_property", id=ref, key="pinned", value="pinned")
        with self.assertRaises(BadRequest) as ctx:
            self.cmd("model.set_wall_ends", id=w, end=[4500, 0])
        self.assertIn("pinned", str(ctx.exception))
        self.assertEqual(self.ends(w)[1], [4200.0, 0.0])                     # nothing changed

    def test_a_wall_locked_to_another_wall(self):
        a, b = self.wall([0, 0], [5000, 0]), self.wall([5000, -2000], [5000, 3000])
        self.cmd("model.lock_wall", id=a, target=b, part="end")
        self.cmd("model.set_wall_ends", id=b, start=[6000, -2000], end=[6000, 3000])
        self.assertEqual(self.ends(a)[1][0], 6000.0)

    # -- refusals, undo, ownership ------------------------------------------------------------------------------------
    def test_a_lock_that_would_turn_the_wall_back_is_refused_and_changes_nothing(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([5000, -1000], [5000, 4000], "B")
        self.cmd("model.lock_wall", id=w, target=g)
        before = (self.ends(w), self.ends(g))
        with self.assertRaises(BadRequest):
            self.cmd("model.set_grid", id=g, start=[-500, -1000], end=[-500, 4000])
        self.assertEqual((self.ends(w), self.ends(g)), before)

    def test_undo_takes_the_lock_and_what_it_moved_back_together(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([5000, -1000], [5000, 4000], "B")
        self.cmd("model.lock_wall", id=w, target=g)
        self.cmd("model.set_wall_ends", id=w, end=[7000, 0])
        self.p.undo()
        self.assertEqual((self.ends(w)[1][0], self.ends(g)[0][0]), (5000.0, 5000.0))
        self.p.undo()                                                        # the lock itself
        self.assertFalse(self.p.manifest.get("wall_locks"))

    def test_unlock_frees_both(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([5000, -1000], [5000, 4000], "B")
        self.cmd("model.lock_wall", id=w, target=g)
        self.cmd("model.unlock_wall", id=w)
        self.cmd("model.set_grid", id=g, start=[9000, 0], end=[9000, 3000])
        self.assertEqual(self.ends(w)[1][0], 5000.0)

    def test_deleting_the_grid_drops_the_lock(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([5000, -1000], [5000, 4000], "B")
        self.cmd("model.lock_wall", id=w, target=g)
        self.cmd("model.delete", id=g)
        self.assertFalse(self.p.manifest.get("wall_locks"))
        self.cmd("model.move", id=w, dx=1.0, dy=0.0, dz=0.0)                # and the wall is free

    def test_a_wall_end_has_one_lock(self):
        w = self.wall([0, 0], [5000, 0])
        a, b = self.grid([5000, -1000], [5000, 4000], "A"), self.grid([5400, -1000], [5400, 4000], "B")
        self.cmd("model.lock_wall", id=w, target=a, part="end")
        self.cmd("model.lock_wall", id=w, target=b, part="end")             # replaces the first
        self.assertEqual(len(self.p.manifest["wall_locks"]), 1)
        self.assertEqual(self.ends(w)[1][0], 5400.0)

    def test_a_door_that_no_longer_fits_refuses_the_change(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([5000, -1000], [5000, 4000], "B")
        self.cmd("model.add_door", wall=w, point=[4500, 0], width=900, height=2100)
        self.cmd("model.lock_wall", id=w, target=g)
        with self.assertRaises(BadRequest):
            self.cmd("model.set_grid", id=g, start=[4200, -1000], end=[4200, 4000])
        self.assertEqual(self.ends(w)[1][0], 5000.0)

    def test_the_properties_set_and_free_a_lock(self):
        w, g = self.wall([0, 0], [5000, 0]), self.grid([5000, -1000], [5000, 4000], "B")
        rows = [r for grp in self.p.properties({"model": w})["groups"] if grp["title"].startswith("Locks") for r in grp["rows"]]
        self.assertEqual([r["key"] for r in rows], ["lock:start", "lock:end", "lock:axis", "lock:left", "lock:right"])
        self.assertIn(g, [c["value"] for c in rows[0]["choices"]])
        self.cmd("model.set_property", id=w, key="lock:end", value=g)
        self.assertEqual(len(self.p.manifest["wall_locks"]), 1)
        self.cmd("model.set_property", id=w, key="lock_offset:end", value=100)
        self.assertEqual(self.ends(w)[1][0], 5100.0)
        self.cmd("model.set_property", id=w, key="lock:end", value="")
        self.assertFalse(self.p.manifest.get("wall_locks"))
        grid_rows = [r for grp in self.p.properties({"model": g})["groups"] if "locked" in grp["title"] for r in grp["rows"]]
        self.assertEqual(grid_rows[0]["value"], "None locked to it")


# ----------------------------------------------------------------------------------------------------
# wall editing
# Editing walls the way a person drags them: stretching an end, turning elements about a point. Every edit is one undoable change, and the
# joints with neighbouring walls and the openings in the wall follow it.
class Stretch(Joints):
    def test_stretching_an_end_changes_only_that_end_and_rejoins(self):
        a, b = self.wall((0, 0), (4000, 0)), self.wall((4000, 0), (4000, 3000))
        self.p.execute("model.set_wall_ends", {"id": a, "end": [2000, 0]})
        f = E.wall_frame(self.p, a)
        self.assertEqual((f["start"], round(f["length"], 9)), ((0.0, 0.0), 2.0))
        self.assertEqual(E.wall_frame(self.p, b)["ends"], ((0.0, 0.0), (0.0, 0.0)))     # b no longer meets a: it is square-ended again
        self.assertEqual(self.meta(b)["spadra:joins"], [])

    def test_stretching_through_a_wall_makes_a_T_joint(self):
        a, b = self.wall((0, 0), (4000, 0)), self.wall((4000, 0), (4000, 3000))
        self.p.execute("model.set_wall_ends", {"id": a, "end": [6000, 0]})
        self.assertEqual(self.meta(b)["spadra:joins"], [a])                              # b is cut flush to a, which runs through
        self.assertEqual(E.wall_frame(self.p, a)["ends"], ((0.0, 0.0), (0.0, 0.0)))

    def test_both_ends_in_one_step_and_one_undo(self):
        a = self.wall((0, 0), (4000, 0))
        before = self.p.revision
        self.p.execute("model.set_wall_ends", {"id": a, "start": [0, 1000], "end": [5000, 1000]})
        self.assertEqual(self.p.revision, before + 1)
        self.assertEqual(E.wall_frame(self.p, a)["start"], (0.0, 1.0))
        self.p.undo()
        self.assertEqual(E.wall_frame(self.p, a)["start"], (0.0, 0.0))

    def test_stretching_onto_another_wall_makes_the_joint(self):
        a, b = self.wall((0, 0), (3000, 0)), self.wall((4000, 0), (4000, 3000))
        self.assertEqual(self.meta(a)["spadra:joins"], [])
        self.p.execute("model.set_wall_ends", {"id": a, "end": [4000, 0]})
        self.assertEqual(self.meta(a)["spadra:joins"], [b])
        self.assertEqual(self.meta(b)["spadra:joins"], [a])

    def test_a_door_left_past_the_end_refuses_the_whole_edit(self):
        a = self.wall((0, 0), (4000, 0))
        self.p.execute("model.add_door", {"wall": a, "offset": 3.0})
        with self.assertRaises(BadRequest):
            self.p.execute("model.set_wall_ends", {"id": a, "end": [2000, 0]})
        self.assertEqual(E.wall_frame(self.p, a)["end"], (4.0, 0.0))             # nothing changed

    def test_refuses_a_zero_length_wall_and_other_elements(self):
        a = self.wall((0, 0), (4000, 0))
        with self.assertRaises(BadRequest):
            self.p.execute("model.set_wall_ends", {"id": a, "end": [0, 0]})
        self.assertEqual(E.wall_frame(self.p, a)["end"], (4.0, 0.0))
        col = self.p.execute("model.add_column", {"point": [1000, 1000], "level": self.level})["result"]["id"]
        with self.assertRaises(BadRequest):
            self.p.execute("model.set_wall_ends", {"id": col, "end": [0, 0]})
        with self.assertRaises(BadRequest):
            self.p.execute("model.set_wall_ends", {"id": a})


class PlanAxis(Joints):
    def test_every_piece_of_a_wall_carries_its_centre_line_and_thickness_in_drawing_units(self):
        a = self.wall((0, 0), (4000, 0), thickness=250)
        self.p.execute("model.add_door", {"wall": a, "offset": 2.0})                     # the door splits the wall's plan outline in two pieces
        pieces = [i for i in E.plan_items(self.p, self.level, 1000.0) if i["id"] == a]
        self.assertEqual(len(pieces), 2)
        for piece in pieces:
            self.assertEqual(piece["axis"], {"a": [0.0, 0.0], "b": [4000.0, 0.0], "thickness": 250.0})


class Rotate(Joints):
    def test_a_wall_turns_about_a_point(self):
        a = self.wall((1000, 0), (3000, 0))
        self.p.execute("model.rotate", {"ids": [a], "centre": [0, 0], "angle": 90})
        f = E.wall_frame(self.p, a)
        self.assertAlmostEqual(f["start"][0], 0.0, places=9)
        self.assertAlmostEqual(f["start"][1], 1.0, places=9)
        self.assertAlmostEqual(f["end"][1], 3.0, places=9)
        self.assertAlmostEqual(f["length"], 2.0, places=9)
        self.assert_plan_matches_solid(a)

    def test_walls_that_turn_together_stay_joined(self):
        a, b = self.wall((0, 0), (4000, 0)), self.wall((4000, 0), (4000, 3000))
        before = (area(self.plan(a)[0]), area(self.plan(b)[0]))
        self.p.execute("model.rotate", {"ids": [a, b], "centre": [2000, 1500], "angle": 33})
        self.assertEqual(self.meta(a)["spadra:joins"], [b])
        self.assertAlmostEqual(area(self.plan(a)[0]), before[0], places=3)
        self.assertAlmostEqual(area(self.plan(b)[0]), before[1], places=3)
        self.assert_plan_matches_solid(a)
        self.assert_plan_matches_solid(b)

    def test_a_turned_wall_leaves_the_wall_it_met(self):
        a, b = self.wall((0, 0), (4000, 0)), self.wall((4000, 0), (4000, 3000))
        self.p.execute("model.rotate", {"ids": [a], "centre": [0, 0], "angle": 45})
        self.assertEqual(self.meta(b)["spadra:joins"], [])

    def test_a_door_turns_with_its_wall_and_cannot_turn_alone(self):
        a = self.wall((0, 0), (4000, 0))
        d = self.p.execute("model.add_door", {"wall": a, "offset": 2.0})["result"]["id"]
        with self.assertRaises(BadRequest):
            self.p.execute("model.rotate", {"ids": [d], "centre": [0, 0], "angle": 10})
        self.p.execute("model.rotate", {"ids": [a], "centre": [0, 0], "angle": 90})
        self.assertEqual((self.meta(d)["spadra:host"], self.meta(d)["spadra:offset"]), (a, 2.0))     # still in its wall, at the same place along it
        self.assertAlmostEqual(E.wall_frame(self.p, a)["end"][1], 4.0, places=9)

    def test_all_or_none_and_one_undo(self):
        a = self.wall((0, 0), (4000, 0))
        d = self.p.execute("model.add_door", {"wall": a, "offset": 2.0})["result"]["id"]
        with self.assertRaises(BadRequest):
            self.p.execute("model.rotate", {"ids": [a, d], "centre": [0, 0], "angle": 10})
        self.assertEqual(E.wall_frame(self.p, a)["end"], (4.0, 0.0))
        self.p.execute("model.rotate", {"ids": [a], "centre": [0, 0], "angle": 90})
        self.p.undo()
        self.assertEqual(E.wall_frame(self.p, a)["end"], (4.0, 0.0))

    def test_every_kind_of_element_that_can_turn_does(self):
        col = self.p.execute("model.add_column", {"point": [1000, 0], "level": self.level})["result"]["id"]
        beam = self.p.execute("model.add_beam", {"start": [0, 0], "end": [2000, 0], "level": self.level})["result"]["id"]
        floor = self.p.execute("model.add_floor", {"points": [[0, 0], [2000, 0], [2000, 1000], [0, 1000]], "level": self.level})["result"]["id"]
        self.p.execute("model.rotate", {"ids": [col, beam, floor], "centre": [0, 0], "angle": 90})
        self.assertAlmostEqual(self.meta(col)["spadra:point"][1], 1.0, places=9)
        self.assertAlmostEqual(self.meta(col)["spadra:rotation"], math.pi / 2, places=9)
        self.assertAlmostEqual(self.meta(beam)["spadra:end"][1], 2.0, places=9)
        self.assertAlmostEqual(self.meta(floor)["spadra:boundary"][1][1], 2.0, places=9)

    def test_validation(self):
        a = self.wall((0, 0), (4000, 0))
        for bad in ({"ids": [], "centre": [0, 0], "angle": 10}, {"ids": [a], "centre": [0], "angle": 10}, {"ids": [a], "centre": [0, 0]},
                    {"ids": [a], "centre": [0, 0], "angle": 1000}, {"ids": ["nope"], "centre": [0, 0], "angle": 10}):
            with self.assertRaises(Exception):
                self.p.execute("model.rotate", bad)


# ----------------------------------------------------------------------------------------------------
# wall rebuild writes
# Rebuilding a wall writes only what changed. Every write to the model re-validates the whole document, so rewriting every hosted opening on every rebuild made
# one edit cost the square of the number of openings (13 s with 100 windows on one wall).
class WallRebuildWrites(Case):
    def build(self, count: int):
        wall = self.wall(a=(0, 0), b=(count * 1500 + 1000, 0))
        windows = [self.run_("model.add_window", wall=wall, offset=0.75 + 1.5 * i, width=900)["id"] for i in range(count)]
        return wall, windows

    def writes(self, action) -> int:
        before = self.p.model.revision
        action()
        return self.p.model.revision - before

    def test_rebuilding_an_unchanged_wall_writes_nothing(self) -> None:
        wall, _ = self.build(6)
        self.assertEqual(self.writes(lambda: E.regenerate_wall(self.p, wall)), 0)

    def test_editing_one_window_costs_the_same_writes_however_many_share_the_wall(self) -> None:
        counts = []
        for n in (2, 8):
            self.setUp()
            _, windows = self.build(n)
            counts.append(self.writes(lambda: self.run_("model.set_property", id=windows[0], key="width", value=950)))
        self.assertEqual(counts[0], counts[1])

    def test_the_edited_window_and_the_wall_are_still_rebuilt(self) -> None:
        wall, windows = self.build(3)
        solid = lambda oid: (self.p.model.get(oid)["geometry"], self.p.model.get(oid)["transform"])                  # noqa: E731
        before = [solid(oid) for oid in (wall, *windows)]
        self.run_("model.set_property", id=windows[0], key="width", value=950)
        after = [solid(oid) for oid in (wall, *windows)]
        self.assertNotEqual(after[0], before[0])
        self.assertNotEqual(after[1], before[1])
        self.assertEqual(after[2:], before[2:])


# ----------------------------------------------------------------------------------------------------
# flip wall references
# Flip wall reverses a wall's path without moving it, so whatever refers to the wall by its direction has to keep meaning the same physical end and face:
# face-to-face dimensions, locks to lines, hosting on a reference plane and stored model constraints.
class FlipWallReferences(Base):
    def flip(self, wall):
        self.run_("model.flip_wall", id=wall)

    def span(self, oid):
        return sorted((self.pos(oid), self.pos(oid, "end")))

    def test_a_face_dimension_keeps_its_value_and_still_follows_the_same_face(self) -> None:
        room = self.room()
        self.flip(self.north)
        self.assertAlmostEqual(self.value(room), 3750)
        self.run_("model.set_property", id=self.north, key="thickness", value=350)       # thicker about its centre line: the room face comes 50 mm closer
        self.assertAlmostEqual(self.value(room), 3700)

    def test_a_locked_dimension_survives_a_flip(self) -> None:
        room = self.room()
        self.run_("dimension.set", drawing=self.plan, id=room, locked=True)
        before = (self.span(self.south), self.span(self.north))
        self.flip(self.north)
        self.assertEqual((self.span(self.south), self.span(self.north)), before)
        self.assertAlmostEqual(self.value(room), 3750)

    def test_flipping_a_locked_wall_moves_neither_the_line_nor_the_wall(self) -> None:
        for part, a, b in (("left", (0, 6000), (6000, 6000)), ("right", (0, 6000), (6000, 6000)), ("axis", (0, 6000), (6000, 6000)),
                           ("start", (0, -1000), (0, 7000)), ("end", (0, -1000), (0, 7000))):
            with self.subTest(part=part):
                self.setUp()
                grid = self.run_("model.add_grid", start=list(a), end=list(b))["id"]
                self.run_("model.lock_wall", id=self.north, target=grid, part=part, snap=False)
                before = (self.span(grid), self.span(self.north))
                self.flip(self.north)
                self.assertEqual((self.span(grid), self.span(self.north)), before)
                self.run_("model.move", id=grid, dx=0.5 if part in ("start", "end") else 0, dy=0 if part in ("start", "end") else 0.5)
                after = self.span(self.north)                                           # the lock still holds the same physical end or face
                if part == "start":                                                     # the old start is at x = 0
                    self.assertAlmostEqual(after[0][0], 0.5)
                    self.assertAlmostEqual(after[1][0], 6.0)
                elif part == "end":
                    self.assertAlmostEqual(after[0][0], 0.0)
                    self.assertAlmostEqual(after[1][0], 6.5)
                else:
                    self.assertAlmostEqual(after[0][1], 4.5)

    def test_flipping_the_wall_that_others_are_locked_to_moves_nothing(self) -> None:
        self.run_("model.lock_wall", id=self.south, target=self.north, part="axis", snap=False)
        before = (self.span(self.south), self.span(self.north))
        self.flip(self.north)
        self.assertEqual((self.span(self.south), self.span(self.north)), before)

    def test_openings_on_a_wall_hosted_on_a_reference_line_stay_put(self) -> None:
        line = self.run_("model.add_reference_line", start=[0, 8000, 0], end=[6000, 8000, 0])["id"]
        wall = self.run_("model.place_on_reference", host=line, plane="longitudinal", start=[0, 0, 0], end=[5000, 0, 0], wall=True, level=self.l1)["id"]
        window = self.run_("model.add_window", wall=wall, offset=1.0, width=1000)["id"]
        self.flip(wall)
        self.assertEqual(self.pos(wall), (5.0, 8.0))                                    # the path is reversed, not turned back by the host
        self.assertAlmostEqual(E.m(E.meta_of(self.p, window), "offset"), 4.0)           # the same place, measured from the new start

    def test_stored_constraints_keep_naming_the_same_ends_and_angle(self) -> None:
        self.run_("model.constraint_add", kind="fixed", refs=[{"element": self.north, "part": "start"}], value=[0, 4000])
        self.run_("model.constraint_add", kind="angle", refs=[{"element": self.south}, {"element": self.north}], value=0)
        self.flip(self.north)
        fixed, angle = MC.constraints(self.p)
        self.assertEqual(fixed["refs"][0]["part"], "end")
        self.assertAlmostEqual(angle["value"], 3.141592653589793)
        self.assertFalse(MC.analyze(self.p)["moves"])                                   # still satisfied where the walls stand
        self.p.undo()
        self.assertEqual(MC.constraints(self.p)[0]["refs"][0]["part"], "start")

    def test_flip_twice_and_undo_restore_the_records(self) -> None:
        room = self.room()
        grid = self.run_("model.add_grid", start=[0, 6000], end=[6000, 6000])["id"]
        self.run_("model.lock_wall", id=self.north, target=grid, part="left", snap=False)
        start = copy.deepcopy((self.p.manifest["wall_locks"], self.g(room)))
        self.flip(self.north)
        self.p.undo()
        self.assertEqual((self.p.manifest["wall_locks"], self.g(room)), start)
        self.flip(self.north)
        self.flip(self.north)
        self.assertAlmostEqual(self.value(room), 3750)
        self.assertEqual(self.p.manifest["wall_locks"], start[0])


if __name__ == "__main__":
    unittest.main()
