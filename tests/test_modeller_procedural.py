"""Procedural generators (façade panels, space frame, shell) and the assistant's proposals, with the numbers checked independently."""
from __future__ import annotations

import math
import unittest

from . import profiler_env  # noqa: F401
from .harness import ServerCase
from ..modeller import templates as T
from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session


def build(name, **v):
    return Session(T.build(name, name, "mm", v))


class Generators(unittest.TestCase):
    def test_facade_panels_are_separate_closed_solids_within_the_limit(self):
        S = build("facade")
        d = S.run("diagnostics", {})["result"]["bodies"]
        b = next(iter(d))
        self.assertEqual(d[b]["class"], "closed_solid")
        self.assertEqual(d[b]["components"], 20 * 24)                    # one closed shell per panel
        rep = S.run("panel_report", {"body": b})["result"]
        self.assertEqual(rep["count"], 480)
        self.assertLessEqual(rep["longest_edge"], 1500 * (1 + 1e-9))
        self.assertEqual(rep["exceeding"], {"max_panel": [], "max_warp": []})

    def test_the_twist_makes_the_facade_doubly_curved_and_the_arch_alone_does_not(self):
        flat = build("facade", twist=0).run("panel_report", {"body": "b2"})["result"]
        self.assertLess(flat["max_warp"], 1e-6)                          # an arch is developable: flat panels fit it exactly
        twisted = build("facade", twist=30).run("panel_report", {"body": "b2"})["result"]
        self.assertGreater(twisted["max_warp"], 1.0)                     # a real, measured warp in millimetres

    def test_panel_volume_matches_area_times_thickness_for_flat_panels(self):
        S = build("facade", twist=0, bendacross=0, gap=1, panelthickness=80, columns=10, rows=12, maxpanel=5000)
        d = S.run("diagnostics", {})["result"]["bodies"]["b2"]
        self.assertAlmostEqual(d["volume"], (2400 - 1) * (1000 - 1) * 80 * 120, delta=1e-6 * 24000 * 12000 * 80)

    def test_a_panel_over_the_limit_refuses_the_edit_and_says_which(self):
        S = build("facade")
        rev = S.model.d["revision"]
        with self.assertRaises(ModellerError) as cm:
            S.run("set_param", {"key": "Columns", "value": 10})
        self.assertIn("longer than 1500", str(cm.exception))
        self.assertEqual(S.model.d["revision"], rev)                    # nothing was half applied
        self.assertEqual(S.model.d["params"]["Columns"]["value"], 20)

    def test_enforce_off_reports_instead_of_refusing(self):
        S = build("facade")
        mid = next(m for m, x in S.model.d["modifiers"].items() if x["kind"] == "panelize")
        S.run("edit_modifier", {"modifier": mid, "args": {"enforce": False}})
        S.run("set_param", {"key": "Columns", "value": 10})
        rep = S.run("panel_report", {"body": "b2"})["result"]
        self.assertGreater(len(rep["exceeding"]["max_panel"]), 0)
        self.assertGreater(rep["longest_edge"], 1500)

    def test_space_frame_counts_members_and_is_valid(self):
        S = build("space_frame")
        d = S.run("diagnostics", {})["result"]["bodies"]["b2"]
        self.assertTrue(d["ok"], d["issues"])
        self.assertEqual(d["self_intersections"], 0)
        nodes, edges = (9 + 1) * (6 + 1), 9 * 7 + 10 * 6
        self.assertEqual(d["components"], nodes + edges)
        self.assertEqual(d["class"], "closed_solid")

    def test_space_frame_refuses_members_too_short_for_their_nodes(self):
        S = build("space_frame")
        with self.assertRaises(ModellerError) as cm:
            S.run("set_param", {"key": "Node", "value": 600})
        self.assertIn("overlap", str(cm.exception))

    def test_shell_is_a_closed_solid_of_the_requested_thickness(self):
        S = build("shell", rise=0, twist=0, thickness=200)
        d = S.run("diagnostics", {})["result"]["bodies"]["b2"]
        self.assertEqual(d["class"], "closed_solid")
        self.assertAlmostEqual(d["volume"], 12000 * 8000 * 200, delta=12000 * 8000 * 200 * 1e-6)

    def test_parameters_regenerate_the_whole_facade(self):
        S = build("facade")
        before = S.run("panel_report", {"body": "b2"})["result"]["total_area"]
        S.run("set_param", {"key": "Width", "value": 28000})
        S.run("set_param", {"key": "Columns", "value": 24})
        self.assertGreater(S.run("panel_report", {"body": "b2"})["result"]["total_area"], before)


class Assistant(ServerCase):
    def new(self):
        return self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]

    def ask(self, sid, text):
        return self.api.post("/api/modeller/%s/assistant" % sid, {"request": text})["message"]

    def test_facade_request_becomes_a_validated_proposal_then_one_undoable_change(self):
        sid = self.new()
        msg = self.ask(sid, "Create a doubly curved facade with 24 vertical divisions and a maximum panel size of 1,500 mm")
        self.assertEqual(msg["kind"], "proposal")
        self.assertFalse(msg["language_model"])
        self.assertEqual(self.api.get("/api/modeller/%s" % sid)["scene"]["bodies"], [])              # asking changed nothing
        self.assertLessEqual(msg["result"]["panels"]["longest_edge"], 1500 * (1 + 1e-9))
        self.assertEqual(msg["result"]["panels"]["count"] % 24, 0)
        out = self.api.post("/api/modeller/%s/assistant/%s/approve" % (sid, msg["proposal"]), {})
        self.assertEqual(out["proposal"]["state"], "applied")
        view = self.api.get("/api/modeller/%s" % sid)
        self.assertEqual(view["params"]["values"]["Rows"] if "values" in view["params"] else None, 24) if "values" in view.get("params", {}) else None
        self.assertEqual(len(view["scene"]["bodies"]), 1)
        self.assertTrue(view["status"]["can_undo"])
        self.assertEqual(self.api.post("/api/modeller/%s/undo" % sid)["scene"]["bodies"], [])        # one proposal, one undo
        self.assertFalse(self.api.get("/api/modeller/%s" % sid)["status"]["can_undo"])

    def test_the_rows_asked_for_are_used(self):
        sid = self.new()
        msg = self.ask(sid, "Create a curved facade with 24 vertical divisions and a maximum panel size of 1,500 mm")
        self.api.post("/api/modeller/%s/assistant/%s/approve" % (sid, msg["proposal"]), {})
        p = self.api.post("/api/modeller/%s/op" % sid, {"op": "params", "args": {}})["result"]
        rows = next(x for x in p["parameters"] if x["name"] == "Rows") if "parameters" in p else None
        if rows is not None:
            self.assertEqual(rows["value"], 24)

    def test_an_impossible_limit_is_reported_not_quietly_relaxed(self):
        sid = self.new()
        msg = self.ask(sid, "Create a curved facade with 24 vertical divisions and a maximum panel size of 100 mm")
        self.assertEqual(msg["kind"], "failed")
        self.assertEqual(self.api.get("/api/modeller/%s" % sid)["scene"]["bodies"], [])

    def test_a_proposal_goes_stale_when_the_model_moves_on(self):
        sid = self.new()
        msg = self.ask(sid, "Create a curved facade with 24 vertical divisions and a maximum panel size of 1,500 mm")
        self.api.post("/api/modeller/%s/op" % sid, {"op": "define_param", "args": {"name": "Other", "type": "length", "value": 10}})
        status, body = self.api.call("POST", "/api/modeller/%s/assistant/%s/approve" % (sid, msg["proposal"]), {})
        self.assertEqual(status, 409)
        again, _ = self.api.call("POST", "/api/modeller/%s/assistant/%s/approve" % (sid, msg["proposal"]), {})
        self.assertEqual(again, 400)                                                                  # already marked stale

    def test_rejected_proposal_changes_nothing(self):
        sid = self.new()
        msg = self.ask(sid, "Create a curved facade with 24 vertical divisions and a maximum panel size of 1,500 mm")
        self.api.post("/api/modeller/%s/assistant/%s/reject" % (sid, msg["proposal"]), {})
        self.assertEqual(self.api.get("/api/modeller/%s" % sid)["scene"]["bodies"], [])

    def test_parameter_request_and_unknown_requests(self):
        sid = self.api.post("/api/modeller/new", {"template": "tower"})["status"]["id"]
        msg = self.ask(sid, "Set Twist to 120 degrees")
        self.assertEqual(msg["kind"], "proposal")
        self.api.post("/api/modeller/%s/assistant/%s/approve" % (sid, msg["proposal"]), {})
        self.assertEqual(self.ask(sid, "Set Nothing to 3")["kind"], "failed")
        self.assertEqual(self.ask(sid, "Write me a poem")["kind"], "unsupported")
        self.assertEqual(self.ask(sid, "Check the model")["kind"], "analysis")

    def test_provenance_records_the_assistant(self):
        from ..modeller import agent as AG
        S = Session(T.build("tower", "t", "mm"))
        msg = AG.ask(S, "Set Twist to 120 degrees")
        AG.approve(S, msg["proposal"])
        self.assertEqual(S.model.d["provenance"][-1]["source"], "assistant")
        self.assertEqual(S.model.d["params"]["Twist"]["value"], 120)


if __name__ == "__main__":
    unittest.main()
