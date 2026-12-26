"""Proposals and the design workflow, from request to accepted change."""
from __future__ import annotations

import copy
import unittest
from unittest import mock

from applications.SPADRA import assistant as AST, design_workflow as DW, families as FM, scripting as SC
from applications.SPADRA.assistant import Assistant
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest, Conflict


# ----------------------------------------------------------------------------------------------------
# proposals
# Computation results become reviewable proposals: nothing changes until a person consents, a stale or rejected proposal changes nothing, and provenance is kept.
SRC = "def run(model, params):\n    return {'width': params['w']}\n"


class Proposals(unittest.TestCase):
    def setUp(self):
        self.p = Project.create("Prop")
        self.a = Assistant()
        self.fid = self.p.execute("family.define", {"name": "Door", "shape": "box", "parameters": {"width": {"default": 900, "min": 600, "max": 1800, "scope": "type"},
                                                                                                    "height": {"default": 2100}, "depth": {"default": 40}}})["result"]["id"]
        self.p.execute("family.type_define", {"id": self.fid, "name": "D-900", "values": {"width": 900}})
        self.sid = self.p.execute("script.add", {"name": "w", "source": SRC, "inputs": {"w": {"type": "length", "default": 1.0}}, "outputs": {"width": "length"}})["result"]["id"]
        if not SC.isolation()["untrusted_execution"]:
            self.p.execute("script.approve", {"id": self.sid, "version": 1, "sha256": SC.sha256(SRC)})

    def width(self):
        return {t["name"]: t["values"]["width"] for t in FM.describe(self.p, FM.family(self.p, self.fid))["types"]}["D-900"]

    def proposal(self):
        rec = SC.run(self.p, {"script": self.sid})
        pl = SC.plan(self.p, {"run": rec["id"], "targets": [{"output": "width", "family": self.fid, "type": "D-900", "parameter": "width"}]})
        steps = pl["steps"] + [{"op": "script.record", "params": {"record": pl["record"]}}]
        return self.a.propose_commands(self.p, source="script:w v1", title="t", explanation="e", steps=steps, evidence_kind="script")["proposal"]

    def test_nothing_changes_until_consent_then_all_steps_apply_and_provenance_is_kept(self):
        rev = self.p.revision
        prop = self.proposal()
        self.assertEqual((self.p.revision, self.width()), (rev, 900))                  # a proposal is not a change
        self.assertEqual([c["label"] for c in prop["changes"]][:1], ["Width"] if prop["changes"] else [])
        with self.assertRaises(Conflict):                                              # a run without consent is refused
            self.a.run(self.p, prop["id"])
        self.a.approve(self.p, prop["id"], expected_revision=rev)
        self.assertEqual(self.width(), 1000)
        log = self.p.manifest["script_applications"][0]
        self.assertEqual((log["script"], log["sha256"]), (self.sid, SC.sha256(SRC)))
        for _ in range(prop["steps"].__len__()):
            self.p.undo()
        self.assertEqual(self.width(), 900)

    def test_a_stale_proposal_cannot_be_approved(self):
        prop = self.proposal()
        self.p.execute("family.type_define", {"id": self.fid, "name": "D-1000", "values": {"width": 1000}})      # the project moves on
        with self.assertRaises(Conflict):
            self.a.approve(self.p, prop["id"])
        self.assertEqual(self.width(), 900)

    def test_rejected_and_refused_proposals_change_nothing(self):
        prop = self.proposal()
        self.a.reject(self.p, prop["id"])
        with self.assertRaises(Conflict):
            self.a.approve(self.p, prop["id"])
        self.assertEqual(self.width(), 900)
        with self.assertRaises(BadRequest):                                             # a step the project would refuse never becomes a proposal
            self.a.propose_commands(self.p, source="x", title="t", explanation="e",
                                    steps=[{"op": "family.type_update", "params": {"id": self.fid, "name": "D-900", "values": {"width": 99999}}}])
        with self.assertRaises(BadRequest):
            self.a.propose_commands(self.p, source="x", title="t", explanation="e", steps=[])

    def test_a_forged_provenance_record_is_refused(self):
        rec = SC.run(self.p, {"script": self.sid})
        pl = SC.plan(self.p, {"run": rec["id"], "targets": [{"output": "width", "family": self.fid, "type": "D-900", "parameter": "width"}]})
        bad = dict(pl["record"], sha256="0" * 64)
        with self.assertRaises(Conflict):
            self.p.execute("script.record", {"record": bad})


class AlternativesProposal(unittest.TestCase):
    """Design alternatives become one proposal that adds each option as a named type: nothing until consent, then all of them, one undo each."""

    def setUp(self):
        from applications.SPADRA import optimization as OPZ
        self.OPZ = OPZ
        self.p = Project.create("Alt")
        self.a = Assistant()
        self.fid = self.p.execute("family.define", {"name": "Door", "shape": "box", "parameters": {
            "width": {"default": 900, "min": 600, "max": 1800, "scope": "type"}, "height": {"default": 2100}, "depth": {"default": 40}, "frame": {"default": 35, "min": 20, "max": 80},
            "clear_width": {"type": "length", "expression": "width - 2 * frame"}, "leaf_area": {"type": "area", "expression": "width * height"}}})["result"]["id"]

    def names(self):
        return {t["name"] for t in FM.describe(self.p, FM.family(self.p, self.fid))["types"]}

    def test_options_apply_only_after_consent_and_undo_one_by_one(self):
        out = self.OPZ.alternatives_family(self.p, {"family": self.fid, "variables": {"width": {"min": 700, "max": 1400}, "frame": {"min": 25, "max": 60}},
                                                    "objectives": [{"expression": "leaf_area", "sense": "min"}], "constants": {"m": {"type": "length", "value": 800}},
                                                    "constraints": ["clear_width >= m"], "count": 3, "candidates": 150, "seed": 2})
        steps = [{"op": x["command"]["command"], "params": x["command"]["params"]} for x in out["alternatives"] if x.get("command")]
        self.assertEqual(len(steps), 3)
        rev = self.p.revision
        prop = self.a.propose_commands(self.p, source="alternatives", title="t", explanation="e", steps=steps, evidence_kind="optimization")["proposal"]
        self.assertEqual((self.p.revision, self.names()), (rev, set()))
        with self.assertRaises(Conflict):
            self.a.run(self.p, prop["id"])
        self.a.approve(self.p, prop["id"], expected_revision=rev)
        self.assertEqual(self.names(), {x["type_name"] for x in out["alternatives"]})
        for _ in steps:
            self.p.undo()
        self.assertEqual(self.names(), set())


# ----------------------------------------------------------------------------------------------------
# proposal lifecycle
# P2-03 (report Table 17): out-of-order, stale, cancelled and repeated approvals never commit twice or against the wrong model.
#
# Two proposals are made for the same revision (two agents, or one agent twice). Whatever order people act in, the model only ever receives a proposal that
# was current when it was approved, at most once, and a proposal that was cancelled, rejected, superseded or already run cannot be run.
class Lifecycle(Proposals):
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


del Proposals                                                                                         # only Lifecycle is collected, not the inherited tests twice


# ----------------------------------------------------------------------------------------------------
# design workflow
# The typed, revision-aware design workflow (report 7.3): contract, per-stage status/agent/revision, stale evidence, typed failures, and no committed change
# without a person's approval. Nothing here claims an engineering approval: the specialist checks that do not exist are reported ``unavailable``.
BEAM = {"kind": "beam", "type": "B1", "support": "simply_supported", "load": "uniform", "line_load_n_per_m": 5000, "youngs_modulus_gpa": 30,
        "width_mm": [50, 400], "height_mm": [100, 600], "seed": 1}


class Base(unittest.TestCase):
    def setUp(self):
        self.p = Project.create("Workflow")
        self.fid = self.p.execute("family.from_template", {"template": "beam"})["result"]["id"]
        self.p.execute("family.type_define", {"id": self.fid, "name": "B1", "values": {}})

    def contract(self, **kw):
        c = {"project_id": self.p.manifest["id"], "expected_revision": self.p.revision, "family_id": self.fid, "parameter_ids": ["width", "height"], "correlation_key": "run-1",
             "objective": copy.deepcopy(BEAM), "budgets": {"evaluations": 800}}
        c.update(kw)
        return c

    def stages(self, result):
        return {s["stage"]: s for s in result["stages"]}

    def width(self):
        """The width B1 fixes, or None while it follows the family default."""
        return {t["name"]: t["values"].get("width") for t in FM.describe(self.p, FM.family(self.p, self.fid))["types"]}["B1"]


class HappyPath(Base):
    def test_every_stage_names_its_status_agent_and_revision(self):
        r = DW.run(self.p, self.contract())
        self.assertEqual(r["schema"], DW.SCHEMA)
        self.assertEqual(r["correlation_key"], "run-1")
        for s in r["stages"]:
            self.assertIn(s["status"], DW.STATUSES + ("not_run",))
            self.assertTrue(s["agent"])
            self.assertIsInstance(s["revision"], int)
        self.assertEqual([s["stage"] for s in r["stages"]],
                         ["snapshot", "geometry", "quantities", "problem", "solve", "recheck", "simulation", "verification", "revision_check"])
        self.assertEqual(self.stages(r)["solve"]["agent"], "spadra-deterministic-lhs-pattern-search")

    def test_unavailable_specialists_make_the_result_partial_never_success(self):
        r = DW.run(self.p, self.contract())
        st = self.stages(r)
        self.assertEqual((st["simulation"]["status"], st["verification"]["status"]), ("unavailable", "unavailable"))
        self.assertEqual(st["verification"]["coverage"], "none")
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["not_run_or_unavailable"], ["simulation", "verification"])
        self.assertTrue(r["commit_allowed"])
        self.assertEqual(r["approval"], {"required": True, "state": "not_approved", "note": r["approval"]["note"]})
        self.assertFalse(r["proposal"]["approved"])
        self.assertIn("compliance or safety statement", r["approval"]["note"])

    def test_the_result_carries_the_assumptions_and_what_was_not_checked(self):
        r = DW.run(self.p, self.contract())
        self.assertEqual(r["beam"]["assumptions"]["support"], "simply_supported")
        self.assertIn("buckling", r["beam"]["checks_not_performed"])

    def test_the_candidate_is_re_evaluated_independently_and_agrees(self):
        rc = self.stages(DW.run(self.p, self.contract()))["recheck"]
        self.assertEqual(rc["status"], "success")
        self.assertTrue(rc["agrees"])
        self.assertTrue(rc["analytical_check"]["within_limit"])
        self.assertTrue(rc["analytical_check"]["agrees_with_engine"])

    def test_running_changes_nothing_and_is_repeatable(self):
        revision, width = self.p.revision, self.width()
        a, b = DW.run(self.p, self.contract()), DW.run(self.p, self.contract())
        self.assertEqual((self.p.revision, self.width()), (revision, width))
        self.assertEqual(a["contract_sha256"], b["contract_sha256"])
        self.assertEqual(self.stages(a)["solve"]["result_sha256"], self.stages(b)["solve"]["result_sha256"])

    def test_a_generic_family_workflow(self):
        door = self.p.execute("family.from_template", {"template": "door"})["result"]["id"]
        self.p.execute("family.type_define", {"id": door, "name": "D", "values": {}})
        c = self.contract(family_id=door, parameter_ids=["width"], objective={"kind": "family", "type": "D", "variables": {"width": {"min": 700, "max": 1200}},
                                                                             "objectives": [{"expression": "width", "sense": "min"}], "constraints": ["clear_width >= 800 mm"], "seed": 2})
        r = DW.run(self.p, c)
        self.assertEqual(r["status"], "partial")
        self.assertAlmostEqual(r["proposal"]["point"]["width"], 870.0, delta=1.0)             # width - 2 * 35 mm >= 800 mm


class Staleness(Base):
    def test_a_project_that_moved_on_makes_the_result_stale_and_stops_the_run(self):
        c = self.contract()
        self.p.execute("family.type_define", {"id": self.fid, "name": "Other", "values": {"width": 300}})
        r = DW.run(self.p, c)
        self.assertEqual(r["status"], "stale")
        st = self.stages(r)
        self.assertEqual(st["snapshot"]["status"], "stale")
        self.assertEqual(st["solve"]["status"], "not_run")
        self.assertFalse(r["commit_allowed"])
        self.assertIsNone(r["proposal"])
        self.assertEqual(r["revision_now"], self.p.revision)

    def test_a_proposal_from_a_workflow_cannot_be_approved_after_the_project_changes(self):
        r = DW.run(self.p, self.contract())
        assistant = Assistant()
        prop = assistant.propose_commands(self.p, source="workflow", title="t", explanation="e",
                                          steps=[{"op": c["command"], "params": c["params"]} for c in r["proposal"]["commands"]])["proposal"]
        self.p.execute("family.type_define", {"id": self.fid, "name": "Other", "values": {"width": 300}})
        with self.assertRaises(Conflict):
            assistant.approve(self.p, prop["id"])
        self.assertIsNone(self.width())                                                        # B1 still follows the default: nothing was applied

    def test_nothing_is_committed_without_approval_and_approval_applies_it_once(self):
        r = DW.run(self.p, self.contract())
        assistant = Assistant()
        prop = assistant.propose_commands(self.p, source="workflow", title="t", explanation="e",
                                          steps=[{"op": c["command"], "params": c["params"]} for c in r["proposal"]["commands"]])["proposal"]
        self.assertIsNone(self.width())
        assistant.approve(self.p, prop["id"], expected_revision=self.p.revision)
        self.assertAlmostEqual(self.width(), 50.0)
        self.p.undo()
        self.assertIsNone(self.width())


class TypedFailures(Base):
    def test_a_missing_assumption_is_unavailable_and_names_it(self):
        obj = copy.deepcopy(BEAM)
        del obj["youngs_modulus_gpa"]
        r = DW.run(self.p, self.contract(objective=obj))
        self.assertEqual(r["status"], "unavailable")
        g = self.stages(r)["geometry"]
        self.assertEqual((g["status"], g["missing"]), ("unavailable", ["youngs_modulus_gpa"]))
        self.assertIsNone(r["proposal"])
        self.assertFalse(r["commit_allowed"])
        self.assertEqual(self.stages(r)["solve"]["status"], "not_run")

    def test_infeasible_bounds_are_infeasible_with_diagnostics_and_no_proposal(self):
        obj = dict(copy.deepcopy(BEAM), width_mm=[50, 60], height_mm=[100, 120])
        r = DW.run(self.p, self.contract(objective=obj))
        self.assertEqual(r["status"], "infeasible")
        s = self.stages(r)["solve"]
        self.assertEqual(s["status"], "infeasible")
        self.assertGreater(s["diagnostics"]["max_constraint_violation"], 0)
        self.assertIsNone(r["proposal"])
        self.assertFalse(r["commit_allowed"])

    def test_a_time_limit_is_a_timeout(self):
        r = DW.run(self.p, self.contract(budgets={"evaluations": 20000, "time_limit_s": 0.001}))
        self.assertEqual(r["status"], "timeout")
        self.assertFalse(r["commit_allowed"])

    def test_a_problem_that_cannot_be_evaluated_fails_with_its_reason(self):
        c = self.contract(objective={"kind": "family", "type": "B1", "variables": {"width": {"min": 100, "max": 300}, "height": {"min": 100, "max": 300}},
                                     "objectives": [{"expression": "width + volume"}]})
        r = DW.run(self.p, c)
        self.assertEqual(r["status"], "failed")
        q = self.stages(r)["quantities"]
        self.assertEqual(q["status"], "failed")
        self.assertIn("dimensions", q["reason"])
        self.assertIsNone(r["proposal"])

    def test_parameter_ids_must_match_what_the_objective_varies(self):
        r = DW.run(self.p, self.contract(parameter_ids=["width"]))
        self.assertEqual(r["status"], "failed")
        self.assertIn("parameter_ids", self.stages(r)["geometry"]["reason"])

    def test_required_verification_that_does_not_exist_is_unavailable_and_blocks_the_proposal(self):
        r = DW.run(self.p, self.contract(verification="required"))
        self.assertEqual(r["status"], "unavailable")
        self.assertFalse(r["commit_allowed"])
        self.assertIsNone(r["proposal"])

    def test_a_non_beam_family_is_unsupported_for_the_beam_objective(self):
        other = self.p.execute("family.define", {"name": "Plain", "shape": "box", "parameters": {"width": 100, "depth": 100, "height": 100}})["result"]["id"]
        obj = dict(copy.deepcopy(BEAM), type=None)
        r = DW.run(self.p, self.contract(family_id=other, objective=obj))
        self.assertEqual(r["status"], "unavailable")
        self.assertEqual(self.stages(r)["geometry"]["refusal"], "unsupported")


class ContractValidation(Base):
    def test_malformed_contracts_are_bad_requests(self):
        for change in ({"project_id": "other"}, {"expected_revision": "x"}, {"expected_revision": True}, {"parameter_ids": []}, {"parameter_ids": ["a", "a"]},
                       {"objective": {"kind": "nonsense"}}, {"budgets": {"seconds": 1}}, {"output_schema": "other/9"}, {"verification": "maybe"}, {"unknown": 1}):
            with self.assertRaises(BadRequest, msg=str(change)):
                DW.run(self.p, self.contract(**change))
        with self.assertRaises(BadRequest):
            DW.run(self.p, "not an object")

    def test_required_fields_are_named(self):
        c = self.contract()
        del c["correlation_key"]
        with self.assertRaises(BadRequest) as caught:
            DW.run(self.p, c)
        self.assertIn("correlation_key", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
