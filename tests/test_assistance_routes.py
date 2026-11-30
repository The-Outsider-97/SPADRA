"""The assistance routes on a real SPADRA server, called the way the browser calls them: choose the mode, read suggestions for a selection, dismiss one, and the learning
controls. In every mode a change still goes through a proposal and approval."""
from __future__ import annotations

import unittest

from applications.SPADRA.project import NS
from applications.SPADRA.tests.harness import ServerCase


class Routes(ServerCase):
    def setUp(self):
        super().setUp()
        a = self.api
        a.post("/api/project/new", {"name": "Modes", "unit": "mm"})
        with self.app.lock:
            project = self.app.require()
            level = project.manifest["levels"][0]["id"]
        self.wall = a.cmd("model.add_wall", {"start": [0, 0], "end": [6000, 0], "level": level, "thickness": 250, "height": 3.2})["result"]["id"]
        self.door = a.cmd("model.add_door", {"wall": self.wall, "offset": 2.0})["result"]["id"]
        with self.app.lock:
            self.app.require().model.attach_semantics(self.door, {"host": "gone"}, namespace=NS)

    def test_the_mode_defaults_to_manual_is_chosen_and_reported_with_the_assistant_history(self):
        a = self.api
        info = a.get("/api/assistant/mode")
        self.assertEqual((info["mode"], [m["id"] for m in info["modes"]]), ("manual", ["disabled", "manual", "assisted", "proactive"]))
        out = a.post("/api/assistant/mode", {"mode": "assisted"})
        self.assertEqual(out["mode"], "assisted")
        self.assertEqual(a.get("/api/assistant")["assistance"], {"mode": "assisted", "learning": False})
        status, _ = a.call("POST", "/api/assistant/mode", {"mode": "autonomous"})
        self.assertEqual(status, 400)

    def test_disabled_refuses_requests_with_a_409_and_the_project_is_untouched(self):
        a = self.api
        a.post("/api/assistant/mode", {"mode": "disabled"})
        revision = a.get("/api/assistant")["revision"]
        status, body = a.call("POST", "/api/assistant/ask", {"request": "Set the height of the selected wall to 4 m", "context": {"selection": [self.wall]}})
        self.assertEqual(status, 409)
        self.assertEqual(a.get("/api/assistant")["revision"], revision)

    def test_suggestions_follow_the_mode_and_never_change_the_project(self):
        a = self.api
        revision = a.get("/api/assistant")["revision"]
        self.assertEqual(a.get(f"/api/assistant/suggestions?selection={self.door}")["suggestions"], [])          # Manual
        a.post("/api/assistant/mode", {"mode": "assisted"})
        out = a.get(f"/api/assistant/suggestions?selection={self.door}")
        self.assertEqual([(s["ref"], s["severity"]) for s in out["suggestions"]], [(self.door, "error")])
        self.assertEqual(a.get(f"/api/assistant/suggestions?selection={self.wall}")["suggestions"], [])
        self.assertEqual(a.get("/api/assistant")["revision"], revision)

    def test_dismiss_and_restore(self):
        a = self.api
        a.post("/api/assistant/mode", {"mode": "assisted"})
        key = a.get(f"/api/assistant/suggestions?selection={self.door}")["suggestions"][0]["key"]
        a.post("/api/assistant/suggestions/feedback", {"key": key, "outcome": "dismissed"})
        self.assertEqual(a.get(f"/api/assistant/suggestions?selection={self.door}")["suggestions"], [])
        self.assertEqual(a.post("/api/assistant/suggestions/feedback", {"outcome": "restore"})["restored"], 1)
        status, _ = a.call("POST", "/api/assistant/suggestions/feedback", {"key": key, "outcome": "bogus"})
        self.assertEqual(status, 400)

    def test_learning_controls(self):
        a = self.api
        self.assertFalse(a.get("/api/assistant/learning")["enabled"])
        self.assertTrue(a.post("/api/assistant/learning", {"enabled": True})["enabled"])
        prop = a.post("/api/assistant/ask", {"request": "Set the height of the selected wall to 4 m", "context": {"selection": [self.wall]}})["message"]["proposal"]
        a.post("/api/assistant/reject", {"proposal": prop["id"]})
        kinds = {k["kind"]: k for k in a.get("/api/assistant/learning")["kinds"]}
        self.assertEqual(kinds["proposal:set_property"]["rejected"], 1)
        out = a.post("/api/assistant/learning", {"forget": "proposal:set_property"})
        self.assertEqual(out["kinds"], [])
        status, _ = a.call("POST", "/api/assistant/learning", {"enabled": "yes"})
        self.assertEqual(status, 400)

    def test_a_change_needs_approval_in_every_mode(self):
        a = self.api
        for mode in ("manual", "assisted", "proactive"):
            a.post("/api/assistant/mode", {"mode": mode})
            height_before = a.get("/api/assistant")["revision"]
            msg = a.post("/api/assistant/ask", {"request": "Set the height of the selected wall to 4 m", "context": {"selection": [self.wall]}})["message"]
            self.assertEqual((msg["kind"], msg["proposal"]["status"]), ("proposal", "pending"), mode)
            self.assertEqual(a.get("/api/assistant")["revision"], height_before, mode)                 # nothing applied until approval
            a.post("/api/assistant/reject", {"proposal": msg["proposal"]["id"]})


if __name__ == "__main__":
    unittest.main()
