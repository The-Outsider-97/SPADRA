"""Materials: a named colour that objects point at, and that the scene sends to the viewer."""
from __future__ import annotations

import unittest

from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session


class MaterialTests(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("Materials", "mm"))
        self.obj = self.S.run("create_primitive", {"kind": "box"})["result"]["object"]

    def colour_of(self):
        return next(o["colour"] for o in self.S.run("scene", {})["result"]["objects"] if o["id"] == self.obj)

    def test_an_object_gets_its_materials_colour(self):
        self.assertIsNone(self.colour_of())
        self.S.run("define_material", {"name": "petal", "colour": "#f4b400"})
        self.S.run("set_object", {"object": self.obj, "material": "petal"})
        self.assertEqual(self.colour_of(), "#F4B400")
        self.S.run("define_material", {"name": "petal", "colour": "#112233"})        # redefining recolours every object that uses it
        self.assertEqual(self.colour_of(), "#112233")

    def test_a_material_that_was_never_defined_has_no_colour(self):
        self.S.run("set_object", {"object": self.obj, "material": "unknown"})
        self.assertIsNone(self.colour_of())

    def test_bad_colours_are_refused(self):
        for bad in ("red", "#fff", "#12345g", "123456", "#1234567", ""):
            with self.assertRaises(ModellerError, msg=bad):
                self.S.run("define_material", {"name": "m", "colour": bad})

    def test_materials_survive_undo_and_redo(self):
        self.S.run("define_material", {"name": "petal", "colour": "#F4B400"})
        self.S.run("set_object", {"object": self.obj, "material": "petal"})
        self.S.undo_one()
        self.assertIsNone(self.colour_of())
        self.S.redo_one()
        self.assertEqual(self.colour_of(), "#F4B400")


if __name__ == "__main__":
    unittest.main()
