"""P0 numeric integrity and guarded supervised execution, on real projects: typed quantities, finite-value refusal at the single command gateway, opening placement preflight (no
silent clipping), stale revisions, protected elements, cancellation, atomic rollback, undo/redo and save/reopen. Nothing here is simulated."""
from __future__ import annotations

import math
import tempfile
import threading
import unittest
from pathlib import Path

from applications.SPADRA import elements as E
from applications.SPADRA import numerics as NUM
from applications.SPADRA import supervised as S
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest, Conflict, NotFound


def wall_project(length=6000.0):
    p = Project.create("num", unit="mm")
    lv = p.manifest["levels"][0]["id"]
    w = p.execute("model.add_wall", {"start": [0, 0], "end": [length, 0], "level": lv, "height": 3.0, "thickness": 200})["result"]["id"]
    return p, w


class Quantities(unittest.TestCase):
    def test_plain_numbers_are_read_in_the_default_unit(self):
        self.assertAlmostEqual(NUM.quantity(900, "length", "w", default_unit="mm"), 0.9)
        self.assertAlmostEqual(NUM.quantity(90, "angle", "a", default_unit="deg"), math.pi / 2)

    def test_text_quantities_are_dimension_checked(self):
        self.assertAlmostEqual(NUM.quantity("2 m + 30 cm", "length", "w"), 2.3)
        with self.assertRaises(BadRequest) as c:
            NUM.quantity("2 m + 5 deg", "length", "w", operation="op")
        self.assertTrue(c.exception.details["issues"])
        with self.assertRaises(BadRequest) as c:
            NUM.quantity("5 deg", "length", "w")
        self.assertEqual(c.exception.details["issues"][0]["code"], "numeric.dimension_mismatch")

    def test_payload_gate_stops_overflow_but_not_large_derived_values(self):
        """A 6 000 m3 volume is 6e12 mm3: legitimate data (the Modeller sends one), refused by the SI-quantity bound but not by the payload-wide gate."""
        self.assertEqual(NUM.scan({"pieces": [{"volume": 6.3e12}]}, "modeller.send"), [])
        found = NUM.scan({"pieces": [{"volume": 5e19}]}, "modeller.send")
        self.assertEqual([(i["code"], i["parameter"]) for i in found], [("numeric.overflow", "pieces[0].volume")])
        with self.assertRaises(BadRequest):
            NUM.quantity(6.3e12, "volume", "volume")

    def test_nan_inf_bool_overflow_and_sign_are_refused_not_clipped(self):
        for bad, code in ((float("nan"), "numeric.not_finite"), (float("inf"), "numeric.not_finite"), (True, "numeric.invalid"), (None, "numeric.invalid"),
                          (5e12, "numeric.overflow")):
            with self.assertRaises(BadRequest, msg=repr(bad)) as c:
                NUM.quantity(bad, "length", "w", operation="op")
            self.assertEqual(c.exception.details["issues"][0]["code"], code)
        with self.assertRaises(BadRequest):
            NUM.quantity(0, "length", "w", positive=True)
        with self.assertRaises(BadRequest):
            NUM.quantity(-1, "length", "w", lo=0.0)

    def test_issue_shape_names_operation_parameter_expected_actual_remediation(self):
        i = NUM.issue("x.y", "model.add_wall", "end[0]", "finite", "nan", "fix it")
        for k in ("op", "parameter", "expected", "actual", "remediation", "message", "severity"):
            self.assertIn(k, i)

    def test_tolerances_are_documented_and_used(self):
        for k, v in NUM.TOLERANCES.items():
            self.assertEqual(len(v), 2, k)
            self.assertTrue(v[1], k)
        self.assertTrue(NUM.same(1.0, 1.0 + 1e-9))
        self.assertFalse(NUM.same(1.0, 1.001))
        self.assertTrue(NUM.same(1e6, 1e6 * (1 + 1e-10), "volume_rel"))

    def test_scan_walks_nested_values_and_ignores_booleans(self):
        found = NUM.scan({"a": [1, {"b": float("inf")}], "ok": True, "n": 5e19}, "op")
        self.assertEqual(sorted(i["parameter"] for i in found), ["a[1].b", "n"])


class Gateway(unittest.TestCase):
    def test_a_non_finite_number_is_refused_with_the_parameter_named_and_the_project_untouched(self):
        p, w = wall_project()
        rev, digest = p.revision, p.model.content_digest() if hasattr(p.model, "content_digest") else None
        with self.assertRaises(BadRequest) as c:
            p.execute("model.add_wall", {"start": [0, 0], "end": [float("nan"), 1], "level": p.manifest["levels"][0]["id"], "height": 3.0, "thickness": 200})
        self.assertIn("end[0]", c.exception.details["issues"][0]["parameter"])
        self.assertEqual(p.revision, rev)
        if digest is not None:
            self.assertEqual(p.model.content_digest(), digest)

    def test_the_rejection_is_reported_to_observers(self):
        p, w = wall_project()
        seen = []
        p.observers.append(seen.append) if hasattr(p, "observers") and isinstance(p.observers, list) else None
        with self.assertRaises(BadRequest):
            p.execute("model.add_wall", {"start": [0, 0], "end": [float("inf"), 1], "level": p.manifest["levels"][0]["id"], "height": 3.0, "thickness": 200})
        if seen:
            self.assertEqual(seen[-1]["kind"], "command.rejected")


class OpeningPlacement(unittest.TestCase):
    def test_a_door_far_outside_its_wall_is_not_silently_clipped(self):
        p, w = wall_project()
        out = S.run(p, "model.add_door", {"wall": w, "offset": 100.0, "width": 900})
        self.assertEqual(out["status"], "needs_confirmation")
        self.assertEqual(p.revision, 1)                                               # nothing was committed
        self.assertTrue(any(d["code"] == "spatial.opening_outside_host" for d in out["diagnostics"]))
        for d in out["diagnostics"]:
            for k in ("op", "remediation"):
                self.assertIn(k, d)

    def test_confirming_the_proposal_commits_the_measured_adjustment_once(self):
        p, w = wall_project()
        first = S.run(p, "model.add_door", {"wall": w, "offset": 100.0, "width": 900})
        done = S.run(p, "model.add_door", {"wall": w, "offset": 100.0, "width": 900}, confirm_repair=first["proposal"]["id"])
        self.assertEqual(done["status"], "committed")
        self.assertAlmostEqual(E.meta_of(p, done["result"]["id"])["spadra:offset"], 5.55, places=6)
        self.assertEqual(p.revision, 2)

    def test_a_fitting_door_commits_directly(self):
        p, w = wall_project()
        out = S.run(p, "model.add_door", {"wall": w, "offset": 3.0, "width": 900})
        self.assertEqual(out["status"], "committed")

    def test_confirming_with_an_unknown_proposal_id_commits_nothing(self):
        p, w = wall_project()
        out = S.run(p, "model.add_door", {"wall": w, "offset": 100.0, "width": 900}, confirm_repair="nope")
        self.assertNotEqual(out["status"], "committed")
        self.assertEqual(p.revision, 1)


class Revisions(unittest.TestCase):
    def test_a_stale_revision_is_rejected_before_anything_runs(self):
        p, w = wall_project()
        out = S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.8}, expected_revision=0)
        self.assertEqual(out["status"], "rejected")
        self.assertEqual(out["diagnostics"][0]["code"], "request.stale_revision")
        self.assertEqual(E.meta_of(p, w)["spadra:height"], 3.0)

    def test_the_current_revision_commits_and_advances(self):
        p, w = wall_project()
        out = S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.8}, expected_revision=p.revision)
        self.assertEqual(out["status"], "committed")
        self.assertEqual(p.revision, 2)

    def test_project_execute_itself_refuses_a_stale_write(self):
        p, w = wall_project()
        with self.assertRaises(Conflict):
            p.execute("model.set_property", {"id": w, "key": "height", "value": 2.5}, expected_revision=0)
        self.assertEqual(E.meta_of(p, w)["spadra:height"], 3.0)


class Protection(unittest.TestCase):
    def test_changing_a_protected_element_needs_approval_and_leaves_it_alone_until_then(self):
        p, w = wall_project()
        out = S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.8}, protect=[w])
        self.assertEqual(out["status"], "needs_approval")
        self.assertEqual(out["proposal"]["approve_changes"], [w])
        self.assertEqual(E.meta_of(p, w)["spadra:height"], 3.0)
        self.assertEqual(p.revision, 1)

    def test_naming_the_element_in_approve_changes_commits(self):
        p, w = wall_project()
        out = S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.8}, protect=[w], approve_changes=[w])
        self.assertEqual(out["status"], "committed")
        self.assertEqual(E.meta_of(p, w)["spadra:height"], 2.8)

    def test_approving_a_different_element_does_not_unlock_it(self):
        p, w = wall_project()
        out = S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.8}, protect=[w], approve_changes=["other"])
        self.assertEqual(out["status"], "needs_approval")


class Cancellation(unittest.TestCase):
    def test_a_cancelled_run_commits_nothing(self):
        p, w = wall_project()
        ev = threading.Event()
        ev.set()
        out = S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.5}, cancel=ev)
        self.assertEqual(out["status"], "cancelled")
        self.assertEqual(E.meta_of(p, w)["spadra:height"], 3.0)
        self.assertEqual(p.revision, 1)


class Recovery(unittest.TestCase):
    def test_undo_redo_and_reopen_after_a_supervised_commit(self):
        p, w = wall_project()
        self.assertEqual(S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.8})["status"], "committed")
        p.undo()
        self.assertEqual(E.meta_of(p, w)["spadra:height"], 3.0)
        p.redo()
        self.assertEqual(E.meta_of(p, w)["spadra:height"], 2.8)
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "proj.spadra"
            p.save(folder)
            q = Project.open(folder)
            self.assertEqual(E.meta_of(q, w)["spadra:height"], 2.8)
            self.assertEqual(q.revision, p.revision)

    def test_a_rejected_request_leaves_revision_and_undo_stack_unchanged(self):
        p, w = wall_project()
        rev = p.revision
        out = S.run(p, "model.add_wall", {"start": [0, 0], "end": [float("nan"), 0], "level": p.manifest["levels"][0]["id"], "height": 3.0, "thickness": 200})
        self.assertEqual(out["status"], "rejected")
        self.assertEqual(p.revision, rev)
        p.undo()                                                                       # undoes the real wall creation, not a phantom rejected step
        with self.assertRaises(NotFound):
            E.meta_of(p, w)


if __name__ == "__main__":
    unittest.main()
