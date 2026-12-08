"""A shape sent from the Modeller can be moved in SPADRA, and sending the model again keeps it where the person put it."""
from __future__ import annotations

import unittest

from .. import elements as E
from ..modeller import transfer as T
from ..modeller.model import Model
from ..modeller.session import Session
from ..project import Project
from . import profiler_env  # noqa: F401
from ...tools.errors import BadRequest


def centre(p, oid):
    verts = p.model.get(oid)["geometry"]["vertices"]
    t = p.model.get(oid)["transform"]
    return [round(t[3], 6), round(t[7], 6), round(t[11], 6)] if verts else None


class SendMoveTests(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("Move", "mm"))
        self.S.run("create_primitive", {"kind": "box"})
        self.p = Project.create("Send move")
        out = self.p.execute("modeller.send", {"payload": T.prepare(self.S, {"mode": "embedded", "project_unit": self.p.manifest["unit"], "name": "Box"})})
        self.oid = out["result"]["ids"][0]

    def test_a_sent_shape_moves_as_a_whole(self):
        before = centre(self.p, self.oid)
        self.p.execute("model.move", {"id": self.oid, "dx": 1.5, "dy": -0.5, "dz": 0.25})
        after = centre(self.p, self.oid)
        self.assertEqual([round(a - b, 6) for a, b in zip(after, before)], [1.5, -0.5, 0.25])
        self.assertEqual(T.offset_of(E.meta_of(self.p, self.oid)), [1.5, -0.5, 0.25])

    def test_the_move_is_one_undoable_step(self):
        before = centre(self.p, self.oid)
        self.p.execute("model.move", {"id": self.oid, "dx": 2.0, "dy": 0.0, "dz": 0.0})
        self.p.undo()
        self.assertEqual(centre(self.p, self.oid), before)
        self.assertEqual(T.offset_of(E.meta_of(self.p, self.oid)), [0.0, 0.0, 0.0])

    def test_two_moves_add_up(self):
        self.p.execute("model.move", {"id": self.oid, "dx": 1.0, "dy": 0.0, "dz": 0.0})
        self.p.execute("model.move", {"id": self.oid, "dx": 0.5, "dy": 1.0, "dz": 0.0})
        self.assertEqual(T.offset_of(E.meta_of(self.p, self.oid)), [1.5, 1.0, 0.0])

    def test_sending_the_model_again_keeps_the_new_place(self):
        self.p.execute("model.move", {"id": self.oid, "dx": 3.0, "dy": 0.0, "dz": 0.0})
        placed = centre(self.p, self.oid)
        self.S.run("create_primitive", {"kind": "box"})                      # change the model, then bring the project up to date
        payload = T.prepare(self.S, {"mode": "embedded", "project_unit": self.p.manifest["unit"], "name": "Box"})
        self.p.execute("modeller.resync", {"id": self.oid, "payload": payload})
        self.assertEqual(centre(self.p, self.oid)[0], placed[0])

    def test_an_element_made_by_a_procedural_group_is_still_refused(self):
        oid = self.p.model.add_box(width=1.0, depth=1.0, height=1.0, name="Panel")
        E._attach(self.p, oid, {"category": "generic", "type": "Panel"})
        with self.assertRaises(BadRequest):
            self.p.execute("model.move", {"id": oid, "dx": 1.0, "dy": 0.0, "dz": 0.0})


if __name__ == "__main__":
    unittest.main()
