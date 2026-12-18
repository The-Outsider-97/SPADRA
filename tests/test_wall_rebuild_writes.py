"""Rebuilding a wall writes only what changed. Every write to the model re-validates the whole document, so rewriting every hosted opening on every rebuild made
one edit cost the square of the number of openings (13 s with 100 windows on one wall)."""
from __future__ import annotations

from .. import elements as E
from .test_bim import Case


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
