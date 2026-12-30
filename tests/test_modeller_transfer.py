"""Modeller: what is sent to SPADRA and to files keeps its place, shape and colour."""
from __future__ import annotations

import json
import math
import struct
import unittest

from applications.SPADRA import elements as E
from applications.SPADRA.modeller import gameexport as GX, transfer as T
from applications.SPADRA.modeller.errors import ModellerError
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import Session
from applications.SPADRA.project import Project
from applications.SPADRA.tests import profiler_env
from applications.SPADRA.tests.harness import ServerCase
from applications.tools.errors import BadRequest


# ----------------------------------------------------------------------------------------------------
# modeller send move
# A shape sent from the Modeller can be moved in SPADRA, and sending the model again keeps it where the person put it.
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


# ----------------------------------------------------------------------------------------------------
# modeller send colour
# Sending a model to the project: each object carries the colour its material was given, so the project draws it that colour.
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

    def test_send_colour_material_project(self):
        with self.subTest("material colour reaches the project"):
            p, oid = self.send("petal")
            self.assertEqual(E.m(E.meta_of(p, oid), "color"), "#f4b400")
            self.assertEqual(E.appearance_color(p, E.meta_of(p, oid), oid), "#f4b400")
        with self.subTest("an object without a coloured material keeps the project default"):
            p, oid = self.send(None)
            self.assertIsNone(E.m(E.meta_of(p, oid), "color"))


# ----------------------------------------------------------------------------------------------------
# modeller plan outline
# A Modeller object sent to the project is drawn on the plan of its level: each separate solid piece outlined, picked by its whole outline.
class PlanOutlineTests(unittest.TestCase):
    def test_plan_outline(self):
        with self.subTest("hull and parts"):
            verts = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (10, 10, 0), (11, 10, 0), (10, 11, 0), (0.2, 0.2, 5)]
            faces = [(0, 1, 2), (3, 4, 5)]
            whole, parts = T.plan_outline(verts, faces, 1000.0)
            self.assertEqual(len(parts), 2)                         # two separate pieces
            self.assertGreaterEqual(len(whole), 3)
            xs = [p[0] for p in whole]
            self.assertEqual((min(xs), max(xs)), (0.0, 11000.0))     # scaled by the factor
        with self.subTest("a sent object is on its levels plan"):
            S = Session(Model("Plan", "mm"))
            S.run("create_primitive", {"kind": "box"})
            p = Project.create("Plan outline")
            out = p.execute("modeller.send", {"payload": T.prepare(S, {"mode": "static", "project_unit": p.manifest["unit"], "name": "Thing", "at": [0.0, 0.0, 0.0]})})
            oid = out["result"]["ids"][0]
            level = E.m(E.meta_of(p, oid), "level")
            items = [i for i in E.plan_items(p, level, 1000.0) if i["id"] == oid]
            self.assertEqual(len(items), 1)
            self.assertGreaterEqual(len(items[0]["polygon"]), 3)
            self.assertEqual(len(items[0]["parts"]), 1)


# ----------------------------------------------------------------------------------------------------
# modeller interop
# Profiler <-> Modeller over HTTP: a Profiler region becomes a Modeller body (and refreshes), a Modeller body's cross-section becomes a Profiler drawing.
class ModellerInterop(ServerCase):
    def profiler(self, size=200.0, hole=None):
        p = self.api.post("/api/profiler/new", {"template": "blank", "name": "Plate", "unit": "mm"})
        sid = p["status"]["id"]
        self.api.post("/api/profiler/%s/op" % sid, {"op": "rectangle", "args": {"p1": [0, 0], "p2": [size, size], "constrain": False}})
        if hole:
            self.api.post("/api/profiler/%s/op" % sid, {"op": "circle", "args": {"center": [size / 2, size / 2], "radius": hole}})
        return sid

    def modeller(self):
        return self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]

    def volume(self, msid, bid="b1"):
        d = self.api.get("/api/modeller/%s" % msid)["diagnostics"]["bodies"][bid]
        return d["volume"], d["class"]

    def test_region_with_hole_extrudes_and_refreshes(self):
        psid, msid = self.profiler(200, hole=40), self.modeller()
        out = self.api.post("/api/modeller/%s/import_profile" % msid, {"from": {"sid": psid}, "kind": "extrude", "depth": 100})
        bid = out["result"]["body"]
        self.assertEqual(out["source"]["tool"], "profiler")
        vol, cls = self.volume(msid, bid)
        self.assertEqual(cls, "closed_solid")
        self.assertAlmostEqual(vol, (200 * 200 - math.pi * 40 * 40) * 100, delta=0.01 * 200 * 200 * 100)
        # change the drawing, refresh the body: modifiers stay, geometry follows
        self.api.post("/api/profiler/%s/op" % psid, {"op": "rectangle", "args": {"p1": [300, 0], "p2": [350, 50], "constrain": False}})
        status, _ = self.api.call("POST", "/api/modeller/%s/refresh_profile" % msid, {"body": bid, "from": {"sid": psid}})
        self.assertIn(status, (200, 400))      # two separate regions now: the stored edges still pick the original one
        self.assertEqual(status, 200)
        self.assertAlmostEqual(self.volume(msid, bid)[0], (200 * 200 - math.pi * 40 * 40) * 100, delta=0.01 * 200 * 200 * 100)

    def test_revolve_and_undo(self):
        psid, msid = self.profiler(100), self.modeller()
        self.assertEqual(self.api.get("/api/modeller/%s" % msid)["scene"]["bodies"], [])
        out = self.api.post("/api/modeller/%s/import_profile" % msid, {"from": {"sid": psid}, "kind": "revolve", "plane": "xz", "angle": 360,
                                                                      "axis_point": [-10, 0, 0], "axis_dir": [0, 0, 1]})
        self.assertTrue(out["changed"])
        self.assertEqual(len(out["scene"]["bodies"]), 1)
        self.assertEqual(self.api.post("/api/modeller/%s/undo" % msid)["scene"]["bodies"], [])             # one transaction, one undo

    def test_refresh_of_a_body_that_did_not_come_from_profiler_is_refused(self):
        msid = self.api.post("/api/modeller/new", {"template": "column"})["status"]["id"]
        bid = self.api.get("/api/modeller/%s" % msid)["scene"]["bodies"][0]["id"]
        psid = self.profiler(100)
        status, body = self.api.call("POST", "/api/modeller/%s/refresh_profile" % msid, {"body": bid, "from": {"sid": psid}})
        self.assertEqual(status, 400)

    def test_section_of_a_box_opens_in_profiler(self):
        msid = self.modeller()
        made = self.api.post("/api/modeller/%s/op" % msid, {"op": "create_primitive", "args": {"kind": "box", "args": {"width": 400, "depth": 300, "height": 200}}})
        bid = made["result"]["body"]
        out = self.api.post("/api/modeller/%s/section_to_profiler" % msid, {"body": bid, "axis": "z", "offset": 100})
        self.assertEqual(out["loops"], 1)
        self.assertFalse(out["open_surface"])
        psid = out["profiler"]["status"]["id"]
        regions = self.api.post("/api/profiler/%s/op" % psid, {"op": "regions", "args": {}})["result"]
        self.assertAlmostEqual(regions["regions"][0]["area"], 400 * 300, delta=1.0)
        status, _ = self.api.call("POST", "/api/modeller/%s/section_to_profiler" % msid, {"body": bid, "axis": "z", "offset": 5000})
        self.assertEqual(status, 400)


# ----------------------------------------------------------------------------------------------------
# modeller game export
# Modeller's "Export for games": a GLB in which parts stay parts, joints stay joints and materials stay materials.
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
