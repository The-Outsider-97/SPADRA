"""Moving whole objects with the pointer: one ``move_objects`` operation, world displacement, one undo step, locked objects refuse the lot, a parent carries its children."""
from __future__ import annotations

import unittest

from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session


def box(S, **kw):
    return S.run("create_primitive", {"kind": "box", "args": {"width": 1000, "depth": 1000, "height": 1000}, **kw})["result"]["object"]


class MoveObjects(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))
        self.a, self.b = box(self.S), box(self.S)
        self.S.run("set_transform", {"object": self.b, "position": [5000, 0, 0]})

    def world(self, oid):
        o = next(o for o in self.S.run("scene", {})["result"]["objects"] if o["id"] == oid)
        return [o["matrix"][3], o["matrix"][7], o["matrix"][11]]

    def test_several_objects_move_by_one_world_displacement_and_one_undo_restores_all(self):
        before = (self.world(self.a), self.world(self.b))
        r = self.S.run("move_objects", {"objects": [self.a, self.b], "delta": [100, -50, 25]})["result"]
        self.assertEqual(r["moved"], 2)
        for oid, was in zip((self.a, self.b), before):
            self.assertEqual([round(v, 6) for v in self.world(oid)], [was[0] + 100, was[1] - 50, was[2] + 25])
        self.S.undo_one()
        self.assertEqual((self.world(self.a), self.world(self.b)), before, "one undo puts both back")

    def test_a_locked_object_refuses_the_whole_move_and_names_itself(self):
        self.S.run("set_object", {"object": self.b, "locked": True})
        before = (self.world(self.a), self.world(self.b))
        with self.assertRaises(ModellerError) as cm:
            self.S.run("move_objects", {"objects": [self.a, self.b], "delta": [100, 0, 0]})
        self.assertIn("locked", str(cm.exception))
        self.assertEqual((self.world(self.a), self.world(self.b)), before, "nothing moved")

    def test_a_child_of_a_turned_parent_moves_by_the_world_displacement(self):
        g = self.S.run("group_objects", {"objects": [self.a], "name": "G"})["result"]["group"]
        self.S.run("set_transform", {"object": g, "rotation": [0, 0, 90]})
        before = self.world(self.a)
        self.S.run("move_objects", {"objects": [self.a], "delta": [100, 0, 0]})
        after = self.world(self.a)
        self.assertEqual([round(after[i] - before[i], 6) for i in range(3)], [100, 0, 0])

    def test_a_parent_and_its_child_picked_together_move_once(self):
        g = self.S.run("group_objects", {"objects": [self.a], "name": "G"})["result"]["group"]
        before = self.world(self.a)
        r = self.S.run("move_objects", {"objects": [g, self.a], "delta": [200, 0, 0]})["result"]
        self.assertEqual(r["moved"], 1)
        self.assertEqual(round(self.world(self.a)[0] - before[0], 6), 200)

    def test_bad_requests_are_refused_with_a_sentence(self):
        for args in ({"delta": [1, 0, 0]}, {"objects": [], "delta": [1, 0, 0]}, {"objects": [self.a]}, {"objects": [self.a], "delta": [1, 0]},
                     {"objects": ["nope"], "delta": [1, 0, 0]}):
            with self.assertRaises(ModellerError):
                self.S.run("move_objects", args)


if __name__ == "__main__":
    unittest.main()
