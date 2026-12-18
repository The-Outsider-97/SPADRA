"""Modeller's "Export for games": a GLB in which parts stay parts, joints stay joints and materials stay materials."""
from __future__ import annotations

import json
import math
import struct
import unittest

from applications.SPADRA.modeller import gameexport as GX
from applications.SPADRA.modeller.errors import ModellerError
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import Session


def read(data: bytes) -> tuple[dict, bytes]:
    magic, version, total = struct.unpack_from("<4sII", data, 0)
    assert (magic, version, total) == (b"glTF", 2, len(data))
    n, kind = struct.unpack_from("<I4s", data, 12)
    assert kind == b"JSON"
    return json.loads(data[20:20 + n]), data[20 + n + 8:]


def box(S: Session, name: str, **extra) -> dict:
    return S.run("create_primitive", {"kind": "box", "name": name, "args": {"width": 100, "depth": 200, "height": 300}, **extra})["result"]


class GameExport(unittest.TestCase):
    def setUp(self) -> None:
        self.S = Session(Model("Critter", "mm"))
        self.body = box(self.S, "Body", position=[1000, 2000, 3000])
        self.wing = box(self.S, "Wing", position=[10, 20, 30], parent=self.body["object"])

    def doc(self) -> dict:
        return read(GX.export_glb(self.S)[0])[0]

    def test_objects_are_named_nodes_in_their_hierarchy(self) -> None:
        d = self.doc()
        root = d["nodes"][d["scenes"][0]["nodes"][0]]
        self.assertEqual(root["name"], "Body")
        self.assertEqual([d["nodes"][i]["name"] for i in root["children"]], ["Wing"])

    def test_the_origin_of_a_part_is_its_joint_in_metres_and_y_up(self) -> None:
        nodes = {n["name"]: n for n in self.doc()["nodes"]}
        for got, want in zip(nodes["Body"]["translation"], [1.0, 3.0, -2.0]):
            self.assertAlmostEqual(got, want)
        for got, want in zip(nodes["Wing"]["translation"], [0.01, 0.03, -0.02]):
            self.assertAlmostEqual(got, want)

    def test_vertices_stay_local_to_their_part(self) -> None:
        d = self.doc()
        acc = d["accessors"][d["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
        size = [acc["max"][i] - acc["min"][i] for i in range(3)]
        for got, want in zip(size, [0.1, 0.3, 0.2]):
            self.assertAlmostEqual(got, want, places=6)
        self.assertLess(max(map(abs, acc["max"] + acc["min"])), 0.5)

    def test_a_rotation_about_z_becomes_a_rotation_about_y(self) -> None:
        self.S.run("set_transform", {"object": self.wing["object"], "rotation": [0, 0, 90]})
        q = next(n for n in self.doc()["nodes"] if n["name"] == "Wing")["rotation"]
        for got, want in zip(q, [0, math.sqrt(0.5), 0, math.sqrt(0.5)]):
            self.assertAlmostEqual(got, want)

    def test_bodies_with_different_materials_become_primitives_of_one_mesh(self) -> None:
        second = box(self.S, "ignored", object=self.body["object"])
        self.S.run("define_material", {"name": "Fur", "colour": "#FF0000"})
        self.S.run("define_material", {"name": "Spots", "colour": "#0000FF"})
        self.S.run("set_body", {"body": self.body["body"], "material": "Fur"})
        self.S.run("set_body", {"body": second["body"], "material": "Spots"})
        d = self.doc()
        mesh = next(m for m in d["meshes"] if m["name"] == "Body")
        mats = [d["materials"][p["material"]] for p in mesh["primitives"]]
        self.assertEqual([m["name"] for m in mats], ["Fur", "Spots"])
        self.assertEqual(mats[0]["pbrMetallicRoughness"]["baseColorFactor"], [1.0, 0.0, 0.0, 1.0])

    def test_opacity_and_glow_are_carried(self) -> None:
        self.S.run("define_material", {"name": "Wing", "colour": "#FFFFFF", "opacity": 0.6, "emissive": "#00FF00"})
        self.S.run("set_object", {"object": self.wing["object"], "material": "Wing"})
        m = next(m for m in self.doc()["materials"] if m["name"] == "Wing")
        self.assertEqual(m["alphaMode"], "BLEND")
        self.assertAlmostEqual(m["pbrMetallicRoughness"]["baseColorFactor"][3], 0.6)
        self.assertEqual(m["emissiveFactor"], [0.0, 1.0, 0.0])

    def test_bad_opacity_and_glow_are_refused(self) -> None:
        for extra in ({"opacity": 1.5}, {"opacity": -0.1}, {"emissive": "bright"}):
            with self.assertRaises(ModellerError):
                self.S.run("define_material", {"name": "X", "colour": "#FFFFFF", **extra})

    def test_hard_edges_stay_hard(self) -> None:
        d = self.doc()
        acc = d["accessors"][d["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
        self.assertEqual(acc["count"], 24)                     # a box: each corner once per face that meets there

    def test_hidden_parts_are_left_out(self) -> None:
        self.S.run("set_object", {"object": self.wing["object"], "visible": False})
        self.assertEqual([n["name"] for n in self.doc()["nodes"]], ["Body"])

    def test_two_parts_with_one_name_get_distinct_node_names(self) -> None:
        box(self.S, "Wing", parent=self.body["object"])
        self.assertEqual(sorted(n["name"] for n in self.doc()["nodes"]), ["Body", "Wing", "Wing_2"])

    def test_an_empty_model_is_refused(self) -> None:
        with self.assertRaises(ModellerError):
            GX.export_glb(Session(Model("Empty", "mm")))

    def test_exporting_changes_nothing(self) -> None:
        before, revision = self.S.model.digest(), self.S.model.d["revision"]
        GX.export_glb(self.S)
        self.assertEqual((self.S.model.digest(), self.S.model.d["revision"]), (before, revision))

    def test_the_viewer_is_told_each_bodys_own_colour(self) -> None:
        self.S.run("define_material", {"name": "Iris", "colour": "#7A4DB0"})
        self.S.run("set_body", {"body": self.body["body"], "material": "Iris"})
        bodies = {b["id"]: b for b in self.S.run("scene", {})["result"]["bodies"]}
        self.assertEqual(bodies[self.body["body"]]["colour"], "#7A4DB0")
        self.assertIsNone(bodies[self.wing["body"]]["colour"])


if __name__ == "__main__":
    unittest.main()
