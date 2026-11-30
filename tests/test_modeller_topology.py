"""Topology references: stable under parameter edits, followed through modifiers, re-found by position, and honest when lost."""
from __future__ import annotations

import unittest

from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session


class Topology(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))
        self.S.run("define_param", {"name": "W", "type": "length", "value": 1000})
        r = self.S.run("create_primitive", {"kind": "box", "args": {"width": "W", "depth": 1000, "height": 1000, "nx": 2, "ny": 2, "nz": 2}})["result"]
        self.o, self.b = r["object"], r["body"]
        mesh = self.S.state.bodies[self.b].mesh
        self.top = next(f for f in mesh.f if mesh.face_normal(f)[2] > 0.99)
        self.corner = max(mesh.v, key=lambda v: sum(mesh.v[v]))

    def ref(self, kind, el):
        return self.S.run("make_reference", {"kind": kind, "body": self.b, "element": el})["result"]["reference"]

    def status(self, rid):
        return next(i for i in self.S.run("references", {})["result"]["items"] if i["id"] == rid)["status"]

    def test_references_survive_parameter_changes(self):
        rf, rv = self.ref("face", self.top), self.ref("vertex", self.corner)
        self.S.run("set_param", {"key": "W", "value": 3000})
        self.assertEqual(self.status(rf)["state"], "ok")
        self.assertEqual(self.status(rv)["state"], "ok")

    def test_vertex_reference_drives_a_constraint_and_follows_the_geometry(self):
        rv = self.ref("vertex", self.corner)
        o2 = self.S.run("create_primitive", {"kind": "box", "args": {"width": 200, "depth": 200, "height": 200}})["result"]["object"]
        self.S.run("add_constraint", {"kind": "coincident", "a": {"object": self.o, "point": {"ref": rv}}, "b": {"object": o2}, "move": o2})
        self.assertEqual(self.S.model.d["objects"][o2]["transform"]["pos"], [500.0, 500.0, 1000.0])
        self.S.run("set_param", {"key": "W", "value": 3000})
        self.assertEqual(self.S.model.d["objects"][o2]["transform"]["pos"], [1500.0, 500.0, 1000.0])

    def test_face_split_by_a_modifier_is_reported_with_its_pieces_and_can_be_rebound(self):
        rf = self.ref("face", self.top)
        self.S.run("add_modifier", {"body": self.b, "kind": "subdivision", "args": {"levels": 1}})
        st = self.status(rf)
        self.assertEqual(st["state"], "lost")
        self.assertIn("split into", st["note"])
        self.assertGreater(len(st["candidates"]), 1)
        self.S.run("rebind_reference", {"id": rf, "element": st["candidates"][0]})
        self.assertEqual(self.status(rf)["state"], "ok")

    def test_a_lost_reference_refuses_the_constraint_that_needs_it(self):
        rf = self.ref("face", self.top)
        mid = self.S.run("add_modifier", {"body": self.b, "kind": "subdivision", "args": {"levels": 1}})["result"]["modifier"]
        o2 = self.S.run("create_primitive", {"kind": "box", "args": {"width": 200, "depth": 200, "height": 200}})["result"]["object"]
        with self.assertRaises(ModellerError) as cm:
            self.S.run("add_constraint", {"kind": "coincident", "a": {"object": self.o, "point": {"ref": rf}}, "b": {"object": o2}, "move": o2})
        self.assertIn("lost", str(cm.exception))
        self.S.run("remove_modifier", {"modifier": mid})                                    # removing the modifier brings the original face back
        self.assertEqual(self.status(rf)["state"], "ok")

    def test_unknown_elements_and_in_use_references(self):
        with self.assertRaises(ModellerError):
            self.ref("vertex", "nope")
        rv = self.ref("vertex", self.corner)
        o2 = self.S.run("create_primitive", {"kind": "box", "args": {"width": 200, "depth": 200, "height": 200}})["result"]["object"]
        self.S.run("add_constraint", {"kind": "coincident", "a": {"object": self.o, "point": {"ref": rv}}, "b": {"object": o2}, "move": o2})
        with self.assertRaises(ModellerError):
            self.S.run("remove_reference", {"id": rv})


if __name__ == "__main__":
    unittest.main()
