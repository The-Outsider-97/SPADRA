"""Sending a model to the project: each object carries the colour its material was given, so the project draws it that colour."""
from __future__ import annotations

import unittest

from .. import elements as E
from ..modeller import transfer as T
from ..modeller.model import Model
from ..modeller.session import Session
from ..project import Project
from . import profiler_env  # noqa: F401


class SendColourTests(unittest.TestCase):
    def send(self, material: str | None):
        S = Session(Model("Coloured", "mm"))
        S.run("define_material", {"name": "petal", "colour": "#F4B400"})
        obj = S.run("create_primitive", {"kind": "box"})["result"]["object"]
        if material:
            S.run("set_object", {"object": obj, "material": material})
        p = Project.create("Send colour")
        out = p.execute("modeller.send", {"payload": T.prepare(S, {"mode": "static", "project_unit": p.manifest["unit"], "name": "Box"})})
        return p, out["result"]["ids"][0]

    def test_material_colour_reaches_the_project(self):
        p, oid = self.send("petal")
        self.assertEqual(E.m(E.meta_of(p, oid), "color"), "#f4b400")
        self.assertEqual(E.appearance_color(p, E.meta_of(p, oid), oid), "#f4b400")

    def test_an_object_without_a_coloured_material_keeps_the_project_default(self):
        p, oid = self.send(None)
        self.assertIsNone(E.m(E.meta_of(p, oid), "color"))


if __name__ == "__main__":
    unittest.main()
