"""An array of an array: the second array must add copies of every piece the first one made (it used to reuse the first array's vertex and face ids and
overwrite its copies)."""
from __future__ import annotations

import unittest

from ..modeller.model import Model
from ..modeller.session import Session


class ArrayStackingTests(unittest.TestCase):
    def test_radial_then_linear_keeps_every_copy(self):
        S = Session(Model("Stacked", "mm"))
        r = S.run("create_primitive", {"kind": "box", "args": {"width": 100, "depth": 100, "height": 100}})["result"]
        one = len(S.state.bodies[r["body"]].mesh.v)
        S.run("add_modifier", {"body": r["body"], "kind": "array_radial", "args": {"count": 2, "angle": 360.0, "axis": "z", "centre": [500, 0, 0]}})
        S.run("add_modifier", {"body": r["body"], "kind": "array_linear", "args": {"count": 3, "offset": [0, 0, 400]}})
        mesh = S.state.bodies[r["body"]].mesh
        self.assertEqual(len(mesh.v), one * 6)
        self.assertEqual(len(mesh.f), 6 * 6)
        self.assertEqual(S.state.reports[r["body"]]["class"], "closed_solid")
        self.assertEqual(len({tuple(round(c, 6) for c in p) for p in mesh.v.values()}), one * 6, "no two copies sit on the same vertices")

    def test_first_copy_ids_are_unchanged(self):
        S = Session(Model("Ids", "mm"))
        r = S.run("create_primitive", {"kind": "box", "args": {"width": 100, "depth": 100, "height": 100}})["result"]
        S.run("add_modifier", {"body": r["body"], "kind": "array_linear", "args": {"count": 2, "offset": [200, 0, 0]}})
        ids = set(S.state.bodies[r["body"]].mesh.v)
        self.assertTrue(any(k.endswith("#1") for k in ids) and not any("~" in k for k in ids), "a single array keeps its ids")


if __name__ == "__main__":
    unittest.main()
