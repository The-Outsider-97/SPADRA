"""P2-03 (report Table 17): out-of-order, stale, cancelled and repeated approvals never commit twice or against the wrong model.

Two proposals are made for the same revision (two agents, or one agent twice). Whatever order people act in, the model only ever receives a proposal that
was current when it was approved, at most once, and a proposal that was cancelled, rejected, superseded or already run cannot be run."""
from __future__ import annotations

import unittest
from unittest import mock

from applications.tools.errors import Conflict

from .. import assistant as AST

from .test_proposals import Proposals as Base


class Lifecycle(Base):
    def make(self, width_m: float):
        """A proposal that sets D-900's width, from a script run with that input."""
        from applications.SPADRA import scripting as SC
        rec = SC.run(self.p, {"script": self.sid, "inputs": {"w": width_m}})
        pl = SC.plan(self.p, {"run": rec["id"], "targets": [{"output": "width", "family": self.fid, "type": "D-900", "parameter": "width"}]})
        steps = pl["steps"] + [{"op": "script.record", "params": {"record": pl["record"]}}]
        return self.a.propose_commands(self.p, source="script:w v1", title=f"width {width_m}", explanation="e", steps=steps, evidence_kind="script")["proposal"]

    def test_out_of_order_approval_the_later_proposal_commits_and_the_earlier_one_goes_stale(self) -> None:
        first, second = self.make(1.0), self.make(1.2)
        self.assertEqual(first["revision"], second["revision"])
        self.a.approve(self.p, second["id"], expected_revision=second["revision"])               # acted on in the opposite order
        self.assertEqual(self.width(), 1200)
        with self.assertRaises(Conflict):
            self.a.approve(self.p, first["id"], expected_revision=first["revision"])
        self.assertEqual(self.width(), 1200, "the superseded proposal must not overwrite the one that committed")
        self.assertEqual(self.a.proposals[first["id"]]["status"], "stale")
        self.assertEqual(self.a.proposals[second["id"]]["status"], "executed")

    def test_a_cancelled_proposal_cannot_be_consented_or_run(self) -> None:
        prop = self.make(1.0)
        self.a.consent(self.p, prop["id"], actor="person")                                       # consent was given...
        self.a.cancel(self.p, prop["id"])                                                        # ...and then the person withdrew it
        with self.assertRaises(Conflict):
            self.a.run(self.p, prop["id"])
        with self.assertRaises(Conflict):
            self.a.consent(self.p, prop["id"], actor="person")
        self.assertEqual(self.width(), 900)

    def test_approving_twice_applies_once(self) -> None:
        prop = self.make(1.0)
        self.a.approve(self.p, prop["id"], expected_revision=prop["revision"])
        revision, depth = self.p.revision, len(self.p.undo_stack)
        for call in (lambda: self.a.approve(self.p, prop["id"], expected_revision=prop["revision"]), lambda: self.a.run(self.p, prop["id"])):
            with self.assertRaises(Conflict):
                call()
        self.assertEqual((self.p.revision, len(self.p.undo_stack), self.width()), (revision, depth, 1000))

    def test_approving_a_superseded_proposal_again_gives_the_same_refusal(self) -> None:
        prop = self.make(1.0)
        self.p.execute("family.type_define", {"id": self.fid, "name": "D-1000", "values": {"width": 1000}})
        for _ in range(2):
            with self.assertRaises(Conflict) as cm:
                self.a.approve(self.p, prop["id"])
            self.assertIn("project changed", str(cm.exception))
        self.assertEqual(self.width(), 900)

    def test_a_proposal_altered_after_it_was_made_is_never_approved(self) -> None:
        for field, value in (("title", "something harmless"), ("targets", ["another-element"]), ("steps", [])):
            with self.subTest(field=field):
                prop = self.make(1.0)
                prop[field] = value
                with self.assertRaises(Conflict):
                    self.a.consent(self.p, prop["id"], actor="person")
                self.assertEqual((self.a.proposals[prop["id"]]["status"], self.width()), ("failed", 900))

    def test_a_proposal_altered_between_consent_and_run_is_not_run(self) -> None:
        prop = self.make(1.0)
        self.a.consent(self.p, prop["id"], actor="person")
        prop["steps"][0]["params"]["value"] = 5000
        revision = self.p.revision
        with self.assertRaises(Conflict):
            self.a.run(self.p, prop["id"])
        self.assertEqual((self.p.revision, self.width()), (revision, 900))

    def test_rewriting_the_digest_does_not_rescue_a_proposal_altered_after_consent(self) -> None:
        prop = self.make(1.0)
        self.a.consent(self.p, prop["id"], actor="person")
        prop["title"] = "another change"
        prop["sha256"] = AST.proposal_digest(prop)
        with self.assertRaises(Conflict):
            self.a.run(self.p, prop["id"])
        self.assertEqual(self.width(), 900)

    def test_approving_other_content_than_the_proposal_is_refused_and_leaves_it_waiting(self) -> None:
        first, second = self.make(1.0), self.make(1.2)
        with self.assertRaises(Conflict):
            self.a.consent(self.p, first["id"], actor="person", proposal_sha256=second["sha256"])
        self.assertEqual((first["status"], first.get("consent"), self.width()), ("pending", None, 900))
        self.a.approve(self.p, first["id"], proposal_sha256=first["sha256"])
        self.assertEqual(self.width(), 1000)

    def test_a_change_that_reaches_more_than_the_preview_showed_is_taken_back(self) -> None:
        wall = self.p.execute("model.add_wall", {"start": [0, 0], "end": [4000, 0], "level": self.p.manifest["levels"][0]["id"]})["result"]["id"]
        prop = self.make(1.0)
        name = self.p.model.get(wall)["name"]
        original, fired = type(self.p).execute, []

        def execute(project, op, params=None, **kw):
            out = original(project, op, params, **kw)
            if project is self.p and not fired:                       # a side effect the dry run did not have
                fired.append(True)
                original(project, "model.set_property", {"id": wall, "key": "name", "value": "changed behind your back"})
            return out

        with mock.patch.object(type(self.p), "execute", execute):
            out = self.a.approve(self.p, prop["id"])
        self.assertEqual(out["kind"], "failed")
        self.assertIn("other elements than the preview showed", out["text"])
        self.assertEqual((self.width(), self.p.model.get(wall)["name"]), (900, name))

    def test_consent_does_not_survive_the_model_moving_on_before_the_run(self) -> None:
        prop = self.make(1.0)
        self.a.consent(self.p, prop["id"], actor="person")
        self.p.execute("family.type_define", {"id": self.fid, "name": "D-1000", "values": {"width": 1000}})    # something else commits between consent and run
        with self.assertRaises(Conflict):
            self.a.run(self.p, prop["id"])
        self.assertEqual(self.width(), 900)
        self.assertEqual(self.a.proposals[prop["id"]]["status"], "stale")

    def test_a_proposal_cannot_be_run_without_a_persons_consent_whatever_its_status(self) -> None:
        prop = self.make(1.0)
        with self.assertRaises(Conflict):
            self.a.run(self.p, prop["id"])
        self.assertEqual(self.a.proposals[prop["id"]]["status"], "pending")
        self.assertEqual(self.width(), 900)

    def test_a_proposal_made_for_one_project_is_not_found_in_another(self) -> None:
        from applications.SPADRA.project import Project
        prop = self.make(1.0)
        other = Project.create("Other")
        with self.assertRaises(Exception):
            self.a.approve(other, prop["id"])
        self.assertEqual(self.width(), 900)


del Base                                                                                         # only Lifecycle is collected, not the inherited tests twice

if __name__ == "__main__":
    unittest.main()
