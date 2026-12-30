"""Modeller end to end over HTTP: real server, real SGEO files on disk."""
from __future__ import annotations

import unittest

from . import profiler_env  # noqa: F401  (must come before anything saves an .sgeo; see that module for what it can skip)
from .harness import ServerCase
from ..modeller.errors import ModellerError, ModellerNotFound
from ..modeller.model import Model
from ..modeller.agent import _apply as apply_steps
from ..modeller.session import MAX_UNDO, Session


class ModellerApi(ServerCase):
    def new(self, template="blank", **kw):
        return self.api.post("/api/modeller/new", {"template": template, **kw})

    def op(self, sid, op, **args):
        return self.api.post("/api/modeller/%s/op" % sid, {"op": op, "args": args})

    def test_registry_lists_modeller_as_ready(self):
        items = {i["id"]: i for i in self.api.get("/api/plugins")["plugins"]}
        self.assertEqual(items["modeller"]["state"], "ready")
        self.assertIn("boolean", items["modeller"]["exchange"])
        if not items["modeller"]["exchange"]["boolean"]:
            self.assertIn("trimesh", " ".join(items["modeller"]["notes"]))
        self.assertEqual(self.api.get("/api/plugins")["ribbons"]["Plug-ins"], ["profiler", "modeller", "cadcon", "modelpainter"])

    def test_info_and_catalog(self):
        info = self.api.get("/api/modeller")
        self.assertEqual({t["id"] for t in info["templates"]}, {"blank", "tower", "column", "slab", "facade", "shell", "space_frame", "sunflower"})
        self.assertIn("create_primitive", info["operations"])
        cat = self.api.get("/api/modeller/catalog")
        self.assertIn("box", cat["primitives"])
        self.assertIn("twist", {m["kind"] for m in cat["modifiers"]})

    def test_parametric_tower_regenerates_and_undoes(self):
        v = self.new("tower")
        sid = v["status"]["id"]
        self.assertEqual(v["diagnostics"]["bodies"]["b2"]["class"], "closed_solid")
        before = v["scene"]["bodies"][0]["positions"]
        out = self.api.post("/api/modeller/%s/op" % sid, {"op": "set_param", "args": {"key": "Twist", "value": 180}, "view": True})
        self.assertTrue(out["changed"])
        self.assertNotEqual(out["scene"]["bodies"][0]["positions"], before)
        undone = self.api.post("/api/modeller/%s/undo" % sid)
        self.assertEqual(undone["scene"]["bodies"][0]["positions"], before)
        self.assertTrue(self.api.post("/api/modeller/%s/redo" % sid)["status"]["can_undo"])

    def test_invalid_edit_is_refused_and_leaves_model_unchanged(self):
        sid = self.new("column")["status"]["id"]
        rev = self.api.get("/api/modeller/%s" % sid)["status"]["revision"]
        status, body = self.api.call("POST", "/api/modeller/%s/op" % sid, {"op": "set_param", "args": {"key": "Height", "expression": "Diameter /"}})
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])
        self.assertEqual(self.api.get("/api/modeller/%s" % sid)["status"]["revision"], rev)
        status, _ = self.api.call("POST", "/api/modeller/%s/op" % sid, {"op": "no_such_op", "args": {}})
        self.assertEqual(status, 400)

    def test_stale_revision_is_a_conflict(self):
        sid = self.new("slab")["status"]["id"]
        self.op(sid, "set_param", key="Length", value=7000)
        status, _ = self.api.call("POST", "/api/modeller/%s/op" % sid, {"op": "set_param", "args": {"key": "Length", "value": 8000}, "expected_revision": 0})
        self.assertEqual(status, 409)

    def test_preview_changes_nothing(self):
        sid = self.new("column")["status"]["id"]
        before = self.api.get("/api/modeller/%s" % sid)
        pv = self.api.post("/api/modeller/%s/preview" % sid, {"op": "set_param", "args": {"key": "Height", "value": 9000}})
        self.assertAlmostEqual(pv["scene"]["bodies"][0]["bounds"][1][2], 9000, 6)
        after = self.api.get("/api/modeller/%s" % sid)
        self.assertEqual(after["status"], before["status"])
        self.assertFalse(after["status"]["can_undo"])

    def test_save_open_roundtrip_conflict_and_close(self):
        sid = self.new("tower")["status"]["id"]
        path = str(self.dir / "tower.sgeo") if hasattr(self, "dir") else str(__import__("pathlib").Path(self.tmp.name) / "tower.sgeo")
        saved = self.api.post("/api/modeller/%s/save" % sid, {"path": path})
        self.assertTrue(saved["path"].endswith("tower.sgeo"))
        self.assertFalse(saved["status"]["dirty"])
        self.op(sid, "set_param", key="Height", value=45000)
        self.assertTrue(self.api.get("/api/modeller/%s" % sid)["status"]["dirty"])
        self.api.post("/api/modeller/%s/save" % sid, {})
        o = self.api.post("/api/modeller/open", {"path": path})
        self.assertEqual(o["report"]["kind"], "modeller")
        self.assertAlmostEqual(o["scene"]["bodies"][0]["bounds"][1][2], 45000, 6)
        self.assertFalse(o["status"]["dirty"])
        self.op(o["status"]["id"], "set_param", key="Height", value=1000)
        status, _ = self.api.call("POST", "/api/modeller/%s/close" % o["status"]["id"], {})
        self.assertEqual(status, 409)
        self.assertEqual(self.api.post("/api/modeller/%s/close" % o["status"]["id"], {"discard": True})["closed"], o["status"]["id"])
        # saving a new name over an existing file is refused until confirmed
        status, _ = self.api.call("POST", "/api/modeller/%s/save" % sid, {"path": path, "overwrite": False})
        self.assertEqual(status, 409)

    def test_autosave_and_recovery(self):
        sid = self.new("slab")["status"]["id"]
        self.op(sid, "set_param", key="Width", value=5000)
        a = self.api.post("/api/modeller/%s/autosave" % sid)
        self.assertIsNotNone(a["autosaved"])
        rec = self.api.get("/api/modeller")["recoverable"]
        self.assertEqual(len(rec), 1)
        r = self.api.post("/api/modeller/open", {"recover": rec[0]["path"]})
        self.assertTrue(r["report"]["recovered"])
        self.assertTrue(r["status"]["dirty"])
        self.assertAlmostEqual(r["scene"]["bodies"][0]["bounds"][1][1], 2500, 6)

    def test_corrupt_file_is_refused_with_a_reason(self):
        sid = self.new("column")["status"]["id"]
        path = __import__("pathlib").Path(self.tmp.name) / "c.sgeo"
        self.api.post("/api/modeller/%s/save" % sid, {"path": str(path)})
        raw = bytearray(path.read_bytes())
        raw[len(raw) // 2] ^= 0xFF
        path.write_bytes(bytes(raw))
        status, body = self.api.call("POST", "/api/modeller/open", {"path": str(path)})
        self.assertEqual(status, 400)
        self.assertIn("not a readable SGEO file", body["error"]["message"] if "error" in body else str(body))


class MalformedArguments(unittest.TestCase):
    """Whatever arrives, an operation either does what was asked or refuses and leaves the model exactly as it was."""

    def setUp(self):
        self.S = Session(Model("Malformed", unit="mm"))
        made = self.S.run("create_primitive", {"kind": "box"})["result"]
        self.oid, self.bid = made["object"], made["body"]

    def refused(self, op, args, kind=ModellerError):
        before, revision, undo = self.S.model.digest(), self.S.model.d["revision"], len(self.S.undo)
        with self.assertRaises(kind) as raised:
            self.S.run(op, args)
        self.assertEqual((self.S.model.digest(), self.S.model.d["revision"], len(self.S.undo)), (before, revision, undo))
        return raised.exception

    def test_a_value_that_cannot_be_saved_never_stays_in_the_model(self):
        for key in ("visible", "locked", "name", "category", "material", "group"):
            for bad in (float("nan"), float("inf"), [1], {"a": 1}):
                with self.subTest(key=key, bad=str(bad)):
                    self.refused("set_object", {"object": self.oid, key: bad})
        self.refused("new_object", {"category": float("nan")})                      # found only when the finished model is written down: refused there, and rolled back
        self.assertTrue(self.S.run("set_object", {"object": self.oid, "name": "Still works", "visible": False, "locked": True, "material": None, "group": None})["changed"])
        self.S.undo_one()

    def test_a_tick_is_not_a_size_and_a_list_is_not_a_name(self):
        self.refused("set_transform", {"object": self.oid, "position": [True, True, True]})
        self.refused("move_objects", {"objects": [self.oid], "delta": [True, 0, 0]})
        self.refused("set_model", {"tolerance": True})
        self.refused("set_model", {"tolerance": 10 ** 400})
        self.refused("new_object", {"name": ["a"]})
        self.refused("flip_faces", {"body": self.bid, "allow_invalid": "no"})       # a text is not a yes: it would have switched validation off
        with self.assertRaises(ModellerError):
            self.S.preview("flip_faces", {"body": self.bid, "allow_invalid": "no"})

    def test_an_id_that_does_not_exist_or_is_no_id_is_not_found(self):
        for bad in ("nowhere", 7, True, ["a"], {"a": 1}):
            with self.subTest(bad=str(bad)):
                self.refused("delete_object", {"object": bad}, ModellerNotFound)
                self.refused("set_body", {"body": bad, "name": "x"}, ModellerNotFound)
                with self.assertRaises(ModellerNotFound):
                    self.S.run("stack", {"body": bad})

    def test_a_question_with_the_wrong_kind_of_value_is_a_bad_request(self):
        for op, args in (("snap", {"point": True}), ("plane_hit", {"origin": "zz", "direction": [0, 0, 1]}), ("interference", {"clearance": 10 ** 400}), ("check_formula", {"expression": []})):
            with self.subTest(op):
                self.refused(op, args)


class ProposalsWithALongHistory(unittest.TestCase):
    """The undo history is capped. A proposal of several steps is one undo, and a refused one leaves no trace, also when that cap is reached."""

    def setUp(self):
        self.S = Session(Model("History", unit="mm"))
        self.oid = self.S.run("create_primitive", {"kind": "box"})["result"]["object"]
        for _ in range(MAX_UNDO + 5):
            self.S.run("move_objects", {"objects": [self.oid], "delta": [1, 0, 0]})
        self.assertEqual(len(self.S.undo), MAX_UNDO)

    def move(self, oid):
        return {"kind": "op", "op": "move_objects", "args": {"objects": [oid], "delta": [5, 0, 0]}, "label": "move"}

    def test_a_refused_proposal_leaves_the_history_as_it_was(self):
        before, history = self.S.model.digest(), [m.digest() for _, m in self.S.undo]
        with self.assertRaises(ModellerNotFound):
            apply_steps(self.S, [self.move(self.oid), self.move("nowhere")], "assistant")
        self.assertEqual((self.S.model.digest(), [m.digest() for _, m in self.S.undo]), (before, history))
        self.S.undo_one()
        self.assertEqual(self.S.model.digest(), history[-1])

    def test_an_accepted_proposal_is_one_undo(self):
        before = self.S.model.digest()
        apply_steps(self.S, [self.move(self.oid)] * 3, "assistant")
        self.assertEqual(self.S.undo_one(), "Assistant: move")
        self.assertEqual(self.S.model.digest(), before)


if __name__ == "__main__":
    unittest.main()


class ModellerProject(ServerCase):
    """Hand-off to a real project, Edit in Modeller, resync, and the library, over HTTP."""

    def setUp(self):
        super().setUp()
        self.api.post("/api/project/new", {"name": "P", "unit": "mm"})

    def new(self, template="column", **kw):
        return self.api.post("/api/modeller/new", {"template": template, **kw})

    def test_send_creates_a_linked_object_and_resync_follows_the_model(self):
        sid = self.new("column")["status"]["id"]
        chk = self.api.post("/api/modeller/%s/check" % sid, {})
        self.assertTrue(chk["ok"], chk)
        sent = self.api.post("/api/modeller/%s/send" % sid, {"mode": "embedded", "at": [1000, 2000, 0]})
        oid = sent["result"]["id"]
        link = self.api.get("/api/modeller-link?id=%s" % oid)
        self.assertTrue(link["linked"])
        self.assertEqual(link["mode"], "embedded")
        # change the source model, bring the object up to date
        self.api.post("/api/modeller/%s/op" % sid, {"op": "set_param", "args": {"key": "Height", "value": 4000}})
        res = self.api.post("/api/modeller/resync", {"id": oid, "sid": sid})
        self.assertEqual(res["result"]["updated"], [oid])
        # Edit in Modeller opens the embedded model with its parameters
        o = self.api.post("/api/modeller/open", {"project_object": oid})
        self.assertEqual(o["report"]["linked_object"], oid)
        self.assertEqual(o["status"]["entities"]["bodies"], 1)

    def test_a_model_that_is_not_ready_is_refused_with_reasons_and_changes_nothing(self):
        sid = self.new("blank")["status"]["id"]
        status, body = self.api.call("POST", "/api/modeller/%s/send" % sid, {})
        self.assertEqual(status, 400)
        self.assertIn("nothing to send", body["error"]["message"])
        self.api.post("/api/modeller/%s/op" % sid, {"op": "create_primitive", "args": {"kind": "plane", "args": {"width": 1000, "depth": 1000}}})
        chk = self.api.post("/api/modeller/%s/check" % sid, {})
        self.assertFalse(chk["ok"])
        self.assertTrue(chk["problems"])
        ok = self.api.post("/api/modeller/%s/check" % sid, {"allow_open": True})
        self.assertTrue(ok["ok"])

    def test_per_instance_parameters_on_send(self):
        sid = self.new("column")["status"]["id"]
        a = self.api.post("/api/modeller/%s/send" % sid, {"mode": "embedded", "overrides": {"Height": 5000}})
        b = self.api.post("/api/modeller/%s/send" % sid, {"mode": "embedded", "overrides": {"Height": 2000}})
        self.assertNotEqual(a["result"]["id"], b["result"]["id"])
        la = self.api.get("/api/modeller-link?id=%s" % a["result"]["id"])
        self.assertEqual(la["overrides"], {"Height": 5000})
        status, body = self.api.call("POST", "/api/modeller/%s/send" % sid, {"overrides": {"Nope": 1}})
        self.assertEqual(status, 404)

    def test_library_add_list_open_and_insert(self):
        sid = self.new("tower")["status"]["id"]
        added = self.api.post("/api/modeller/library/add", {"sid": sid, "name": "Twisted tower", "category": "structure", "tags": ["tower", "demo"]})
        self.assertEqual(added["category"], "structure")
        self.assertTrue(any(p["name"] == "Twist" for p in added["parameters"]) or added["parameters"] == [])
        items = self.api.get("/api/modeller/library")["items"]
        self.assertEqual([i["name"] for i in items], ["Twisted tower"])
        o = self.api.post("/api/modeller/open", {"library": "Twisted tower"})
        self.assertIsNone(o["status"]["path"])
        ins = self.api.post("/api/modeller/library/insert", {"name": "Twisted tower", "at": [0, 0, 0]})
        self.assertEqual(len(ins["result"]["ids"]), 1)
        self.api.post("/api/modeller/library/remove", {"name": "Twisted tower"})
        self.assertEqual(self.api.get("/api/modeller/library")["items"], [])

    def test_export_copy_leaves_the_model_bound_to_its_own_file(self):
        sid = self.new("slab")["status"]["id"]
        mine = str(__import__("pathlib").Path(self.tmp.name) / "mine.sgeo")
        self.api.post("/api/modeller/%s/save" % sid, {"path": mine})
        copy = str(__import__("pathlib").Path(self.tmp.name) / "copy.sgeo")
        self.api.post("/api/modeller/%s/export" % sid, {"path": copy})
        self.assertEqual(self.api.get("/api/modeller/%s" % sid)["status"]["path"], mine)
        self.assertTrue(__import__("pathlib").Path(copy).is_file())

    def test_sent_geometry_has_the_right_size_place_and_updates_on_resync(self):
        sid = self.new("column")["status"]["id"]
        oid = self.api.post("/api/modeller/%s/send" % sid, {"mode": "embedded", "at": [1000, 2000, 500], "rotation": 90})["result"]["id"]

        def box():
            mesh = self.app.project.model.to_mesh([oid])                    # world space
            pts = mesh["vertices"]
            return [(min(p[i] for p in pts), max(p[i] for p in pts)) for i in range(3)]
        b = box()
        self.assertAlmostEqual(b[2][0], 0.5, 6)                    # placed at z = 500 mm
        self.assertAlmostEqual(b[2][1], 3.5, 6)                    # a 3000 mm column
        self.assertAlmostEqual((b[0][0] + b[0][1]) / 2, 1.0, 3)    # centred on x = 1000 mm
        self.assertAlmostEqual((b[1][0] + b[1][1]) / 2, 2.0, 3)
        self.api.post("/api/modeller/resync", {"id": oid, "overrides": {"Height": 6000}})
        self.assertAlmostEqual(box()[2][1], 6.5, 6)               # the instance's own value, from the embedded model, same placement
        self.assertEqual(self.api.get("/api/modeller-link?id=%s" % oid)["overrides"], {"Height": 6000})
