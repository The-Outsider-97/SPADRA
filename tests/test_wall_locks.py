"""Wall locks: the end or a face of a wall held to a grid line, a reference line or another wall, and the line held to the wall: whichever moves, the other follows, in
the same command and the same undo step."""
from __future__ import annotations

import math
import unittest

from applications.SPADRA import elements as E
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest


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


if __name__ == "__main__":
    unittest.main()
