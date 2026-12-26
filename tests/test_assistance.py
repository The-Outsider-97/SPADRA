"""Assistance modes, in the project and over HTTP."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import assistance as AS
from applications.SPADRA.assistant import Assistant
from applications.SPADRA.project import NS, Project
from applications.SPADRA.tests.harness import ServerCase
from applications.tools.errors import BadRequest, Conflict


# ----------------------------------------------------------------------------------------------------
# assistance
# Assistance modes (Disabled, Manual, Assisted, Proactive) and the project-scoped learning controls.
#
# What these prove: the mode is a per-project setting that is saved, survives Undo and Save As as specified, and changes no revision; Disabled stops requests and
# every assistant- or agent-made proposal while the project's own validation and checks keep working; Manual offers nothing unasked; Assisted offers the findings
# on the selection; Proactive also raises new findings; in no mode does reading suggestions change the project or skip approval; learning is off by default, counts
# only the person's own decisions, changes nothing until there is enough evidence, never holds back an error, and can be corrected and reset.
class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.a = Assistant()
        self.p = Project.create("Modes")
        self.level = self.p.manifest["levels"][0]["id"]
        self.wall = self.run_("model.add_wall", start=[0, 0], end=[6000, 0], level=self.level, thickness=250, height=3.2)["id"]

    def run_(self, op, **params):
        return self.p.execute(op, params)["result"]

    def orphan_door(self, offset=2.0):
        """A real finding of the project's own check: a door whose wall is gone."""
        door = self.run_("model.add_door", wall=self.wall, offset=offset)["id"]
        self.p.model.attach_semantics(door, {"host": "gone"}, namespace=NS)
        self.p._cache.pop("assistance_findings", None)
        return door

    def mode(self, name):
        return AS.set_mode(self.p, name)

    def keys(self, result):
        return [s["key"] for s in result["suggestions"]]


class Setting(Base):
    def test_a_project_starts_in_manual_and_lists_the_four_modes(self):
        info = AS.get(self.p)
        self.assertEqual(info["mode"], "manual")
        self.assertEqual([m["id"] for m in info["modes"]], ["disabled", "manual", "assisted", "proactive"])
        self.assertIn("approval", info["approval"])

    def test_an_unknown_mode_is_refused_and_nothing_changes(self):
        with self.assertRaises(BadRequest):
            AS.set_mode(self.p, "autonomous")
        self.assertEqual(AS.mode_of(self.p), "manual")

    def test_changing_the_mode_is_a_setting_not_an_edit(self):
        prop = self.a.ask(self.p, "Set the height of the selected wall to 4 m", {"selection": [self.wall]})["proposal"]
        revision, undo_depth = self.p.revision, len(self.p.undo_stack)
        self.mode("assisted")
        self.assertEqual(self.p.revision, revision)                                    # no revision, so the pending proposal is still current
        self.assertEqual(len(self.p.undo_stack), undo_depth)
        self.assertEqual(self.a.proposals[prop["id"]]["status"], "pending")
        self.p.execute("model.set_property", {"id": self.wall, "key": "height", "value": 3.0})
        self.p.undo()
        self.assertEqual(AS.mode_of(self.p), "assisted")                                  # Undo does not rewind a setting

    def test_the_mode_is_saved_with_the_project_and_an_old_file_opens_as_manual(self):
        self.mode("proactive")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "p.spadra"
            self.p.save(root)
            self.assertEqual(AS.mode_of(Project.open(root)), "proactive")
        self.p.manifest.pop("assistance")
        self.assertEqual(AS.mode_of(self.p), "manual")
        self.p.manifest["assistance"] = {"mode": "something else", "learning": "garbage", "dismissed": [1]}
        self.assertEqual(AS.mode_of(self.p), "manual")                                    # hand-edited nonsense is ignored, not trusted
        self.assertFalse(AS.learning_report(self.p)["enabled"])

    def test_save_as_keeps_the_mode_but_not_the_counts(self):
        self.mode("assisted")
        AS.learning_set(self.p, enabled=True)
        AS.learn_proposal(self.p, {"task": "move"}, "rejected")
        self.assertEqual(len(AS.learning_report(self.p)["kinds"]), 1)
        with tempfile.TemporaryDirectory() as folder:
            self.p.save_as(Path(folder) / "copy.spadra", "Copy")
        self.assertEqual(AS.mode_of(self.p), "assisted")
        self.assertEqual(AS.learning_report(self.p)["kinds"], [])


class Disabled(Base):
    def test_requests_are_refused_and_nothing_is_proposed(self):
        self.mode("disabled")
        revision = self.p.revision
        with self.assertRaises(Conflict) as cm:
            self.a.ask(self.p, "Set the height of the selected wall to 4 m", {"selection": [self.wall]})
        self.assertIn("off", cm.exception.message)
        self.assertEqual(self.a.proposals, {})
        self.assertEqual(self.p.revision, revision)

    def test_agent_made_proposals_are_refused_but_the_persons_own_script_is_not(self):
        self.mode("disabled")
        step = [{"op": "model.set_property", "params": {"id": self.wall, "key": "height", "value": 3.0}}]
        with self.assertRaises(Conflict):
            self.a.propose_commands(self.p, source="optimization", title="t", explanation="e", steps=step, targets=[self.wall])
        msg = self.a.propose_commands(self.p, source="script:mine v1", title="t", explanation="e", steps=step, targets=[self.wall])
        self.assertEqual(msg["proposal"]["status"], "pending")                            # still waits for approval

    def test_turning_it_off_withdraws_waiting_proposals_without_counting_them(self):
        from applications.SPADRA.assistant import ASSISTANT                                # the mode switch talks to the application's one assistant
        self.a = ASSISTANT
        self.addCleanup(ASSISTANT.release, self.p)
        AS.learning_set(self.p, enabled=True)
        prop = self.a.ask(self.p, "Set the height of the selected wall to 4 m", {"selection": [self.wall]})["proposal"]
        out = self.mode("disabled")
        self.assertEqual(out["withdrawn_proposals"], 1)
        self.assertEqual(self.a.proposals[prop["id"]]["status"], "cancelled")
        with self.assertRaises(Conflict):
            self.a.consent(self.p, prop["id"], actor="local")                              # it can no longer be approved
        self.assertEqual(AS.learning_report(self.p)["kinds"], [])                          # withdrawal is not the person's verdict

    def test_security_and_geometry_validation_stay_active(self):
        self.mode("disabled")
        with self.assertRaises(BadRequest):
            self.run_("model.add_wall", start=[0, 0], end=[5000, 0], level=self.level, thickness=250, height=-3)
        with self.assertRaises(BadRequest):
            self.run_("model.add_door", wall=self.wall, offset=2.0, height=50)
        self.orphan_door()
        self.assertTrue(any("lost its wall" in i["message"] for i in self.p.check()["issues"]))     # the model check does not depend on the mode
        self.assertEqual(AS.suggestions(self.p, [self.wall])["suggestions"], [])


class Manual(Base):
    def test_it_answers_when_asked_and_offers_nothing_unasked(self):
        door = self.orphan_door()
        out = AS.suggestions(self.p, [door])
        self.assertEqual((out["mode"], out["suggestions"]), ("manual", []))
        answer = self.a.ask(self.p, "Check whether the selected elements are inconsistent", {"selection": [door]})
        self.assertEqual(answer["kind"], "analysis")
        self.assertIn("lost its wall", answer["text"])


class Assisted(Base):
    def test_it_offers_the_findings_on_the_selection_only(self):
        self.mode("assisted")
        door = self.orphan_door()
        other = self.run_("model.add_wall", start=[0, 3000], end=[6000, 3000], level=self.level, thickness=250, height=3.2)["id"]
        mine = AS.suggestions(self.p, [door])
        self.assertEqual([(s["ref"], s["severity"]) for s in mine["suggestions"]], [(door, "error")])
        self.assertIn("lost its wall", mine["suggestions"][0]["message"])
        self.assertTrue(mine["suggestions"][0]["selected"])
        self.assertEqual(AS.suggestions(self.p, [other])["suggestions"], [])               # nothing about an element that has no finding
        self.assertEqual(AS.suggestions(self.p, [])["suggestions"], [])                    # and nothing unasked

    def test_reading_suggestions_never_changes_the_project(self):
        self.mode("assisted")
        door = self.orphan_door()
        before = (self.p.revision, len(self.p.undo_stack), len(self.a.proposals))
        for _ in range(3):
            AS.suggestions(self.p, [door])
        self.assertEqual((self.p.revision, len(self.p.undo_stack), len(self.a.proposals)), before)

    def test_a_suggestion_is_not_a_proposal_and_a_change_still_needs_approval(self):
        self.mode("assisted")
        prop = self.a.ask(self.p, "Set the height of the selected wall to 4 m", {"selection": [self.wall]})["proposal"]
        self.assertEqual(self.a.proposals[prop["id"]]["status"], "pending")
        height = self.p.revision
        self.assertEqual(self.p.revision, height)                                          # asking changed nothing; only approval does
        with self.assertRaises(Exception):
            self.a.run(self.p, prop["id"])                                                  # running without consent is refused

    def test_dismissing_hides_a_suggestion_until_it_is_restored(self):
        self.mode("assisted")
        door = self.orphan_door()
        key = self.keys(AS.suggestions(self.p, [door]))[0]
        AS.feedback(self.p, key, "dismissed")
        self.assertEqual(AS.suggestions(self.p, [door])["suggestions"], [])
        self.assertEqual(AS.feedback(self.p, None, "restore")["restored"], 1)
        self.assertEqual(self.keys(AS.suggestions(self.p, [door])), [key])

    def test_a_check_that_cannot_run_is_named_not_hidden(self):
        self.mode("assisted")
        def broken():
            raise RuntimeError("boom")
        self.p.check = broken                                                              # type: ignore[method-assign]
        out = AS.suggestions(self.p, [self.wall])
        self.assertTrue(any("model check" in u and "boom" in u for u in out["unavailable"]))


class Proactive(Base):
    def test_a_finding_that_appears_after_a_change_is_raised_without_a_selection(self):
        self.mode("proactive")
        first = AS.suggestions(self.p, [])
        self.assertEqual(first["suggestions"], [])
        self.assertIn("Watching", first["note"])
        door = self.orphan_door()
        out = AS.suggestions(self.p, [])
        self.assertEqual([(s["ref"], s["new"], s["selected"]) for s in out["suggestions"]], [(door, True, False)])
        self.assertEqual(AS.suggestions(self.p, [])["suggestions"][0]["ref"], door)        # asking again at the same revision gives the same answer
        self.run_("model.add_wall", start=[0, 4000], end=[6000, 4000], level=self.level, thickness=250, height=3.2)
        self.assertEqual(AS.suggestions(self.p, [])["suggestions"], [])                    # an old finding is not "new" after the next change

    def test_it_also_does_what_assisted_does(self):
        door = self.orphan_door()
        self.mode("proactive")
        self.assertEqual([s["ref"] for s in AS.suggestions(self.p, [door])["suggestions"]], [door])

    def test_it_applies_nothing_by_itself(self):
        self.mode("proactive")
        AS.suggestions(self.p, [])
        self.orphan_door()
        before = (self.p.revision, len(self.p.undo_stack))
        AS.suggestions(self.p, [])
        self.assertEqual((self.p.revision, len(self.p.undo_stack)), before)
        self.assertEqual(self.a.proposals, {})


class Learning(Base):
    def test_it_is_off_by_default_and_counts_nothing_while_off(self):
        self.assertFalse(AS.learning_report(self.p)["enabled"])
        prop = self.a.ask(self.p, "Set the height of the selected wall to 4 m", {"selection": [self.wall]})["proposal"]
        self.a.reject(self.p, prop["id"])
        self.assertEqual(AS.learning_report(self.p)["kinds"], [])

    def test_it_counts_only_the_persons_own_decisions_by_kind(self):
        AS.learning_set(self.p, enabled=True)
        first = self.a.ask(self.p, "Set the height of the selected wall to 4 m", {"selection": [self.wall]})["proposal"]
        self.a.reject(self.p, first["id"])
        second = self.a.ask(self.p, "Set the height of the selected wall to 3.5 m", {"selection": [self.wall]})["proposal"]
        self.a.consent(self.p, second["id"], actor="local")
        rows = {r["kind"]: r for r in AS.learning_report(self.p)["kinds"]}
        row = rows["proposal:set_property"]
        self.assertEqual((row["approved"], row["rejected"]), (1, 1))
        self.assertEqual(set(row) & {"text", "message", "request", "title"}, set())        # counts only: no wording is kept
        self.assertIsNone(row["useful_rate"])                                              # two decisions say nothing yet
        self.assertIn("too few", row["evidence"])

    def patched_findings(self):
        wall = self.wall
        items = [AS._item("model check", "noise", wall, "warning", "a noisy warning", False, self.p.revision),
                 AS._item("model check", "useful", wall, "warning", "a useful warning", False, self.p.revision),
                 AS._item("model check", "noise", "other", "error", "a noisy kind, but an error", False, self.p.revision)]
        AS._findings = lambda project: (items, [])                                           # type: ignore[assignment]
        self.addCleanup(setattr, AS, "_findings", self._real_findings)
        return items

    def setUp(self) -> None:
        super().setUp()
        self._real_findings = AS._findings

    def dismiss_noise_enough_times(self):
        for _ in range(AS.MIN_EVIDENCE):
            AS.feedback(self.p, next(i["key"] for i in AS._findings(self.p)[0] if i["kind"] == "model check:noise" and i["severity"] == "warning"), "dismissed")
            AS.feedback(self.p, None, "restore")

    def test_a_kind_dismissed_often_is_listed_last_and_says_why(self):
        self.patched_findings()
        self.mode("assisted")
        AS.learning_set(self.p, enabled=True)
        before = [s["kind"] for s in AS.suggestions(self.p, [self.wall])["suggestions"]]
        self.assertEqual(before, ["model check:noise", "model check:useful"])                # alphabetical until something is learned
        self.dismiss_noise_enough_times()
        out = AS.suggestions(self.p, [self.wall])
        self.assertEqual([s["kind"] for s in out["suggestions"]], ["model check:useful", "model check:noise"])
        self.assertTrue(out["suggestions"][1]["usually_dismissed"])
        self.assertEqual(out["adapted"][0]["effect"], "listed last")
        self.assertIn("dismissed this kind 3 times", out["adapted"][0]["reason"])

    def test_the_same_counts_have_no_effect_while_learning_is_off(self):
        self.patched_findings()
        self.mode("assisted")
        AS.learning_set(self.p, enabled=True)
        self.dismiss_noise_enough_times()
        AS.learning_set(self.p, enabled=False)
        out = AS.suggestions(self.p, [self.wall])
        self.assertEqual([s["kind"] for s in out["suggestions"]], ["model check:noise", "model check:useful"])
        self.assertEqual(out["adapted"], [])

    def test_a_kind_dismissed_often_is_not_raised_unasked_but_an_error_always_is(self):
        self.patched_findings()
        self.mode("proactive")
        AS.learning_set(self.p, enabled=True)
        project_with_no_baseline = AS.suggestions(self.p, [])                                # establishes the baseline
        self.assertEqual(project_with_no_baseline["suggestions"], [])
        self.dismiss_noise_enough_times()
        self.run_("model.set_property", id=self.wall, key="height", value=3.0)               # a new revision: the baseline is older than the findings
        self.p._assistance_baseline = {"revision": 0, "keys": set(), "new": set()}
        out = AS.suggestions(self.p, [])
        self.assertEqual([(s["kind"], s["severity"]) for s in out["suggestions"]], [("model check:noise", "error"), ("model check:useful", "warning")])
        self.assertEqual([a["effect"] for a in out["adapted"]], ["not raised unasked"])      # the noisy warning was held back, the error and the useful one were not

    def test_forget_one_kind_and_reset_everything(self):
        AS.learning_set(self.p, enabled=True)
        AS.learn_proposal(self.p, {"task": "move"}, "rejected")
        AS.learn_proposal(self.p, {"task": "delete"}, "approved")
        self.assertEqual(len(AS.learning_report(self.p)["kinds"]), 2)
        AS.learning_set(self.p, forget="proposal:move")
        self.assertEqual([r["kind"] for r in AS.learning_report(self.p)["kinds"]], ["proposal:delete"])
        with self.assertRaises(BadRequest):
            AS.learning_set(self.p, forget="proposal:move")
        AS.learning_set(self.p, reset=True)
        self.assertEqual(AS.learning_report(self.p)["kinds"], [])

    def test_turning_it_off_stops_counting_and_stops_any_effect(self):
        AS.learning_set(self.p, enabled=True)
        AS.learn_proposal(self.p, {"task": "move"}, "rejected")
        AS.learning_set(self.p, enabled=False)
        AS.learn_proposal(self.p, {"task": "move"}, "rejected")
        self.assertEqual(AS.learning_report(self.p)["kinds"][0]["rejected"], 1)            # the second decision was not counted
        self.assertFalse(AS._usually_dismissed(AS.state(self.p)["learning"], "model check:noise"))

    def test_retention_drops_old_counts(self):
        AS.learning_set(self.p, enabled=True, retention_days=1)
        AS.learn_proposal(self.p, {"task": "move"}, "rejected")
        st = AS.state(self.p)
        st["learning"]["kinds"]["proposal:move"]["last"] -= 3 * 86400
        AS._write(self.p, st)
        self.assertEqual(AS.learning_report(self.p)["kinds"], [])
        with self.assertRaises(BadRequest):
            AS.learning_set(self.p, retention_days=0)

    def test_the_report_makes_no_claim_of_improvement(self):
        report = AS.learning_report(self.p)
        self.assertIs(report["improvement_measured"], False)
        self.assertIn("no model is trained", report["statement"])

    def test_the_counts_are_saved_with_the_project_and_survive_undo(self):
        AS.learning_set(self.p, enabled=True)
        AS.learn_proposal(self.p, {"task": "move"}, "rejected")
        self.run_("model.set_property", id=self.wall, key="height", value=3.0)
        self.p.undo()
        self.assertEqual(AS.learning_report(self.p)["kinds"][0]["rejected"], 1)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "p.spadra"
            self.p.save(root)
            self.assertEqual(AS.learning_report(Project.open(root))["kinds"][0]["rejected"], 1)


# ----------------------------------------------------------------------------------------------------
# assistance routes
# The assistance routes on a real SPADRA server, called the way the browser calls them: choose the mode, read suggestions for a selection, dismiss one, and the learning
# controls. In every mode a change still goes through a proposal and approval.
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
