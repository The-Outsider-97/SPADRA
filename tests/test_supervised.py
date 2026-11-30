"""The supervised execution pipeline on real projects and the real SGEO kernel. The failing case is the real one: a cutting plane 1e-8 m from a corner makes the kernel refuse
with "degenerate or overflowing mesh triangle" (measured, not simulated); the repair is run and validated on a scratch copy before anything is proposed."""
from __future__ import annotations

import math
import unittest

from applications.SPADRA import georef as GR
from applications.SPADRA import supervised as S
from applications.SPADRA.project import Project

S3 = math.sqrt(3.0)
OBLIQUE = [0.7071067811865476, 0.7071067811865476, 0.0]


def split(oid, origin, normal, side="negative"):
    return {"id": oid, "operation": "split", "policy": "exact", "parameters": {"origin": list(origin), "normal": list(normal), "side": side}}


def corner_cut(oid, eps, side="negative"):
    """A plane eps metres inside the (1,1,1) corner of a 2 m box centred on the origin."""
    d = 3 / S3 - eps
    return split(oid, [d / S3] * 3, [1 / S3] * 3, side)


class Base(unittest.TestCase):
    def setUp(self):
        self.p = Project.create("sup", unit="mm")
        self.box = self.p.model.add_box(width=2, depth=2, height=2, center=(0, 0, 0), name="b")

    def fp(self):
        return GR.fingerprint(*GR.local_mesh(self.p, self.box))

    def stage(self, out, name):
        return next(s for s in out["stages"] if s["stage"] == name)


class Happy(Base):
    def test_a_good_split_is_committed_through_every_stage_and_is_deterministic(self):
        out = S.run(self.p, "model.modifier", split(self.box, [0.5, 0, 0], [1, 0, 0]))
        self.assertEqual(out["status"], "committed")
        self.assertEqual(out["revision_after"], out["revision_before"] + 1)
        self.assertEqual(out["checked"], ["request", "preflight", "isolated_execution", "kernel_validation", "constraints", "commit"])
        self.assertTrue(self.stage(out, "commit")["deterministic"])
        other = Project.create("sup2", unit="mm")
        b2 = other.model.add_box(width=2, depth=2, height=2, center=(0, 0, 0), name="b")
        again = S.run(other, "model.modifier", split(b2, [0.5, 0, 0], [1, 0, 0]))
        self.assertEqual(GR.fingerprint(*GR.local_mesh(other, b2)), self.fp())             # the same request gives the same mesh
        self.assertEqual(again["digest"], S.digest("model.modifier", split(b2, [0.5, 0, 0], [1, 0, 0])))

    def test_a_dry_run_verifies_and_changes_nothing(self):
        before, rev = self.fp(), self.p.revision
        out = S.run(self.p, "model.modifier", split(self.box, [0.5, 0, 0], [1, 0, 0]), dry_run=True)
        self.assertEqual(out["status"], "verified")
        self.assertEqual((self.p.revision, self.fp()), (rev, before))
        self.assertNotIn("commit", out["checked"])

    def test_the_measured_health_of_the_result_is_reported(self):
        out = S.run(self.p, "model.modifier", split(self.box, [0.5, 0, 0], [1, 0, 0]), dry_run=True)
        h = self.stage(out, "kernel_validation")["measured"][self.box]
        self.assertEqual((h["open_edges"], h["nonmanifold_edges"], h["slivers"], h["kernel_degenerate"]), (0, 0, 0, 0))
        self.assertAlmostEqual(h["volume"], 2 * 2 * 1.5, places=6)


class Refusals(Base):
    def test_bad_requests_are_rejected_before_anything_runs(self):
        rev = self.p.revision
        for command, params in [("model.no_such_command", {}), ("", {}), ("model.modifier", "text"), ("model.modifier", {"id": "ghost", "operation": "split"})]:
            out = S.run(self.p, command, params)
            self.assertEqual(out["status"], "rejected", (command, params))
            self.assertEqual(self.p.revision, rev)
        big = S.run(self.p, "model.modifier", {"blob": "x" * (S.MAX_PARAM_BYTES + 1)})
        self.assertEqual(big["status"], "rejected")
        self.assertEqual(big["diagnostics"][0]["code"], "request.size")

    def test_an_empty_result_is_classified_and_leaves_the_project_untouched(self):
        before, rev = self.fp(), self.p.revision
        out = S.run(self.p, "model.modifier", split(self.box, [50, 0, 0], [1, 0, 0], "positive"))
        self.assertEqual(out["status"], "rejected")
        self.assertIn("kernel.empty_result", [d["code"] for d in out["diagnostics"]])
        self.assertIn("preflight.plane_misses", [d["code"] for d in out["diagnostics"]])
        self.assertEqual((self.p.revision, self.fp()), (rev, before))

    def test_a_constraint_that_the_result_breaks_rejects_it(self):
        rev = self.p.revision
        out = S.run(self.p, "model.modifier", split(self.box, [0.5, 0, 0], [1, 0, 0]), constraints=[{"type": "volume_range", "id": self.box, "min": 7.0}])
        self.assertEqual(out["status"], "rejected")
        self.assertIn("constraint.volume", [d["code"] for d in out["diagnostics"]])
        self.assertEqual(self.p.revision, rev)
        ok = S.run(self.p, "model.modifier", split(self.box, [0.5, 0, 0], [1, 0, 0]), constraints=[{"type": "volume_range", "id": self.box, "min": 5.0, "max": 7.0}], dry_run=True)
        self.assertEqual(ok["status"], "verified")
        bad = S.run(self.p, "model.modifier", split(self.box, [0.5, 0, 0], [1, 0, 0]), constraints=[{"type": "nonsense"}], dry_run=True)
        self.assertEqual(bad["status"], "rejected")


class RealKernelFailure(Base):
    def test_the_kernel_refusal_is_reproduced_and_explained(self):
        rev = self.p.revision
        out = S.run(self.p, "model.modifier", corner_cut(self.box, 1e-8), max_shift=1e-9)           # repair range too small to help
        codes = [d["code"] for d in out["diagnostics"]]
        self.assertIn("kernel.degenerate_triangle", codes)
        self.assertIn("preflight.sliver_risk", codes)                                                  # predicted before the kernel ran
        self.assertEqual(out["status"], "rejected")
        self.assertEqual(self.p.revision, rev)

    def test_the_same_cut_just_beyond_the_failing_range_needs_no_repair(self):
        self.assertEqual(S.run(self.p, "model.modifier", corner_cut(self.box, 1e-6), dry_run=True)["status"], "verified")

    def test_a_repair_is_proposed_validated_and_applied_only_when_confirmed(self):
        before, rev = self.fp(), self.p.revision
        out = S.run(self.p, "model.modifier", corner_cut(self.box, 1e-8))
        self.assertEqual(out["status"], "needs_confirmation")
        prop = out["proposal"]
        self.assertTrue(prop["validated"])
        self.assertLessEqual(abs(prop["shift_m"]), S.MAX_SHIFT_DEFAULT)
        self.assertEqual((self.p.revision, self.fp()), (rev, before))                                  # a proposal changes nothing
        wrong = S.run(self.p, "model.modifier", corner_cut(self.box, 1e-8), confirm_repair="not-the-id")
        self.assertEqual(wrong["status"], "needs_confirmation")
        self.assertEqual(self.p.revision, rev)
        done = S.run(self.p, "model.modifier", corner_cut(self.box, 1e-8), confirm_repair=prop["id"])
        self.assertEqual(done["status"], "committed")
        self.assertEqual(done["repaired"]["id"], prop["id"])
        self.assertEqual(self.p.revision, rev + 1)
        self.assertIn("repair.applied", [d["code"] for d in done["diagnostics"]])
        h = S._health(self.p, self.box)
        self.assertEqual((h["open_edges"], h["nonmanifold_edges"], h["kernel_degenerate"]), (0, 0, 0))
        self.assertAlmostEqual(h["volume"], 8.0, places=6)                                             # the intent (a corner cut) survived: still the box, a corner chamfered

    def test_a_repair_never_turns_the_cut_into_a_no_op(self):
        for cand in S._repair_candidates(self.p, corner_cut(self.box, 1e-8), S.MAX_SHIFT_DEFAULT):
            self.assertLess(cand["shift"], 0.0)                                                         # moving outward would slide the plane off the corner: not offered

    def test_the_repair_range_is_bounded(self):
        out = S.run(self.p, "model.modifier", corner_cut(self.box, 1e-8), max_shift=1.0)
        self.assertEqual(out["status"], "rejected")
        self.assertIn("request.max_shift", [d["code"] for d in out["diagnostics"]])


class References(Base):
    def test_a_face_reference_stands_in_for_the_sgeo_face(self):
        rid = self.p.execute("ref.bind", {"id": self.box, "normal": [0, 0, 1]})["result"]["ref"]
        out = S.run(self.p, "model.modifier", {"id": self.box, "operation": "face_subdivide", "face_ref": rid, "policy": "exact", "parameters": {"rows": 1, "columns": 2}})
        self.assertEqual(out["status"], "committed")
        self.assertEqual(GR.info(self.p, rid)["state"], "resolved")
        self.assertEqual(len(GR.info(self.p, rid)["subdivided_into"]), 2)

    def test_an_unresolved_reference_is_refused_with_its_reason_and_nothing_runs(self):
        end = self.p.execute("ref.bind", {"id": self.box, "normal": [1, 0, 0]})["result"]["ref"]
        self.p.execute("model.modifier", split(self.box, [0, 0, 0], OBLIQUE))                          # an oblique cut removes the +x face
        self.assertEqual(GR.info(self.p, end)["state"], "deleted")
        rev = self.p.revision
        out = S.run(self.p, "model.modifier", {"id": self.box, "operation": "face_subdivide", "face_ref": end, "policy": "exact", "parameters": {"rows": 1, "columns": 2}})
        self.assertEqual(out["status"], "rejected")
        self.assertEqual(out["diagnostics"][0]["code"], "preflight.reference_unresolved")
        self.assertIn("deleted", out["diagnostics"][0]["message"])
        self.assertEqual(self.p.revision, rev)

    def test_a_command_that_would_lose_a_reference_is_rejected_unless_the_loss_is_allowed(self):
        end = self.p.execute("ref.bind", {"id": self.box, "normal": [1, 0, 0]})["result"]["ref"]
        rev = self.p.revision
        out = S.run(self.p, "model.modifier", split(self.box, [0, 0, 0], OBLIQUE))
        self.assertEqual(out["status"], "rejected")
        self.assertEqual([d["ref"] for d in out["diagnostics"] if d["code"] == "constraint.reference_lost"], [end])
        self.assertEqual((self.p.revision, GR.info(self.p, end)["state"]), (rev, "resolved"))        # still bound: the command never ran for real
        allowed = S.run(self.p, "model.modifier", split(self.box, [0, 0, 0], OBLIQUE), allow_reference_changes=[end])
        self.assertEqual(allowed["status"], "committed")
        self.assertEqual(GR.info(self.p, end)["state"], "deleted")

    def test_a_reference_that_merely_moves_does_not_block_a_command(self):
        end = self.p.execute("ref.bind", {"id": self.box, "normal": [1, 0, 0]})["result"]["ref"]
        out = S.run(self.p, "model.modifier", split(self.box, [0.5, 0, 0], [1, 0, 0]), constraints=[{"type": "reference_resolved", "ref": end}, {"type": "face_area", "ref": end, "min": 3.9, "max": 4.1}])
        self.assertEqual(out["status"], "committed")
        self.assertAlmostEqual(GR.info(self.p, end)["geometry"]["offset"], 0.5, places=6)


try:
    from src.agents.provenance.provenance_audit import AuditLedger  # noqa: F401
    HAVE_LEDGER = True
except Exception:                                                                                      # noqa: BLE001
    HAVE_LEDGER = False


@unittest.skipUnless(HAVE_LEDGER, "needs SLAI's src/agents/provenance package")
class Provenance(unittest.TestCase):
    """The supervised commit goes through the project's history like any command, with its own origin and (for a repair) the confirmation named in the note."""

    def setUp(self):
        from applications.SPADRA.tests.harness import ServerCase
        self.case = ServerCase("run")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.app = self.case.app
        self.p = self.app.new_project("Prov", "mm")
        self.box = self.p.model.add_box(width=2, depth=2, height=2, center=(0, 0, 0), name="b")

    def rows(self):
        return [e for e in self.app.provenance.events(self.p)["events"] if e["kind"] == "spadra.command"]

    def test_a_supervised_commit_is_recorded_with_its_origin_and_actor(self):
        out = S.run(self.p, "model.modifier", split(self.box, [0.5, 0, 0], [1, 0, 0]), actor={"id": "spadra-agent", "type": "ai"})
        self.assertEqual(out["status"], "committed")
        row = self.rows()[-1]
        self.assertEqual((row["actor"]["type"], row["payload"]["origin"]), ("ai", "supervised-execution"))

    def test_a_dry_run_and_a_proposal_leave_no_command_in_the_history(self):
        n = len(self.rows())
        S.run(self.p, "model.modifier", split(self.box, [0.5, 0, 0], [1, 0, 0]), dry_run=True)
        S.run(self.p, "model.modifier", corner_cut(self.box, 1e-8))
        self.assertEqual(len(self.rows()), n)

    def test_a_confirmed_repair_names_the_confirmation(self):
        prop = S.run(self.p, "model.modifier", corner_cut(self.box, 1e-8))["proposal"]
        S.run(self.p, "model.modifier", corner_cut(self.box, 1e-8), confirm_repair=prop["id"])
        self.assertIn(prop["id"], str(self.rows()[-1]["payload"]))


if __name__ == "__main__":
    unittest.main()
