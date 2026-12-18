"""Flip wall reverses a wall's path without moving it, so whatever refers to the wall by its direction has to keep meaning the same physical end and face:
face-to-face dimensions, locks to lines, hosting on a reference plane and stored model constraints."""
from __future__ import annotations

import copy

from .. import elements as E
from .. import model_constraints as MC
from .test_dimensions_associative import Base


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
