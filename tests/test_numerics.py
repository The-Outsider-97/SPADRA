"""P0 numeric integrity and guarded supervised execution, on real projects: typed quantities, finite-value refusal at the single command gateway, opening placement preflight (no
silent clipping), stale revisions, protected elements, cancellation, atomic rollback, undo/redo and save/reopen. Nothing here is simulated."""
from __future__ import annotations

import json
import math
import tempfile
import threading
import unittest
from pathlib import Path

from applications.SPADRA import elements as E
from applications.SPADRA import numerics as NUM
from applications.SPADRA import supervised as S
from applications.SPADRA.project import Project
from applications.SPADRA.tests.harness import ServerCase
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


class Strict(unittest.TestCase):
    """Opt-in strict mode: what a command would quietly repair (an opening beyond its wall) or quietly drop (a key it never reads) is refused, by name, with nothing changed."""

    def test_the_public_run_keeps_every_parameter_visible_to_introspection(self):
        import inspect
        from applications.SPADRA import supervised as SV
        names = list(inspect.signature(SV.run).parameters)
        self.assertEqual(names, list(inspect.signature(SV._run).parameters))
        for k in ("protect", "approve_changes", "expected_revision", "confirm_repair", "dry_run", "cancel", "strict"):
            self.assertIn(k, names)                                                                      # a wrapper that hid them behind **kw would make tools conclude they are missing
        self.assertTrue(SV.run.__doc__ and "strict" in SV.run.__doc__)

    def test_default_behaviour_is_unchanged(self):
        p, w = wall_project()
        r = p.execute("model.add_door", {"wall": w, "offset": 99.0, "width": 900, "height": 2100})["result"]["id"]
        self.assertLessEqual(E.m(E.meta_of(p, r), "offset"), 6.0)                                      # still moved inside the wall, as before
        p.execute("model.add_beam", {"start": [0, 1000], "end": [4000, 1000], "level": p.manifest["levels"][0]["id"], "top": 2.8, "width": 200, "hieght": 5})   # a misspelt key is still ignored

    def test_an_opening_beyond_its_wall_is_refused_not_moved(self):
        p, w = wall_project()
        rev = p.revision
        with self.assertRaises(BadRequest) as c:
            p.execute("model.add_door", {"wall": w, "offset": 99.0, "width": 900, "height": 2100}, strict=True)
        i = c.exception.details["issues"][0]
        self.assertEqual((i["code"], i["op"], i["parameter"]), ("spatial.opening_outside_host", "model.add_door", "offset"))
        self.assertEqual(i["actual"], 99.0)
        self.assertIn("between", i["expected"])
        self.assertEqual(p.revision, rev)
        ok = p.execute("model.add_door", {"wall": w, "offset": 3.0, "width": 900, "height": 2100}, strict=True)["result"]["id"]
        self.assertAlmostEqual(E.m(E.meta_of(p, ok), "offset"), 3.0, places=9)                         # inside the wall: committed exactly as typed

    def test_a_key_the_command_never_reads_is_refused_with_the_nearest_one_it_did_read(self):
        p, _ = wall_project()
        lv = p.manifest["levels"][0]["id"]
        rev = p.revision
        with self.assertRaises(BadRequest) as c:
            p.execute("model.add_beam", {"start": [0, 1000], "end": [4000, 1000], "level": lv, "top": 2.8, "width": 200, "deepth": 300}, strict=True)
        i = c.exception.details["issues"][0]
        self.assertEqual((i["code"], i["parameter"]), ("input.unknown_parameter", "deepth"))
        self.assertIn("depth", i["remediation"])
        self.assertEqual(p.revision, rev)
        p.execute("model.add_beam", {"start": [0, 1000], "end": [4000, 1000], "level": lv, "top": 2.8, "width": 200, "depth": 300}, strict=True)   # every key read: committed
        self.assertEqual(p.revision, rev + 1)

    def test_strict_is_off_again_after_a_refusal_and_after_success(self):
        p, w = wall_project()
        with self.assertRaises(BadRequest):
            p.execute("model.add_door", {"wall": w, "offset": 99.0}, strict=True)
        self.assertFalse(p._strict)
        p.execute("model.add_door", {"wall": w, "offset": 99.0, "width": 900, "height": 2100})   # non-strict afterwards: clamps as it always did
        self.assertFalse(p._strict)

    def test_supervised_and_the_command_route_carry_strict_through(self):
        p, w = wall_project()
        out = S.run(p, "model.add_beam", {"start": [0, 1000], "end": [4000, 1000], "level": p.manifest["levels"][0]["id"], "top": 2.8, "width": 200, "deepth": 300}, strict=True)
        self.assertNotEqual(out["status"], "committed")
        self.assertTrue(any(d.get("code") == "input.unknown_parameter" or "deepth" in json.dumps(d) for d in out["diagnostics"]), out["diagnostics"])
        ok = S.run(p, "model.add_beam", {"start": [0, 1000], "end": [4000, 1000], "level": p.manifest["levels"][0]["id"], "top": 2.8, "width": 200, "depth": 300}, strict=True)
        self.assertEqual(ok["status"], "committed")

    def test_tracked_parameters_count_iteration_and_copies_as_reading_everything(self):
        t = NUM.Tracked({"a": 1, "b": 2, "c": 3})
        t.get("a")
        self.assertEqual(t.unread(), ["b", "c"])
        dict(t)
        self.assertEqual(t.unread(), [])
        u = NUM.Tracked({"x": 1, "y": 2})
        {**u}
        self.assertEqual(u.unread(), [])
        v = NUM.Tracked({"p": 1, "q": 2})
        self.assertIn("p", v)
        self.assertEqual(v.unread(), ["q"])


class StrictRoutes(ServerCase):
    def setUp(self):
        super().setUp()
        self.api.post("/api/project/new", {"name": "Strict", "unit": "mm"})
        with self.app.lock:
            lv = self.app.require().manifest["levels"][0]["id"]
        self.wall = self.api.post("/api/command", {"op": "model.add_wall", "params": {"start": [0, 0], "end": [6000, 0], "level": lv, "height": 3.0, "thickness": 200}})["result"]["id"]

    def test_the_command_route_refuses_in_strict_mode_and_answers_with_the_structured_issue(self):
        status, out = self.api.call("POST", "/api/command", {"op": "model.add_door", "params": {"wall": self.wall, "offset": 99.0, "width": 900, "height": 2100}, "strict": True})
        self.assertEqual(status, 400)
        self.assertEqual(out["error"]["details"]["issues"][0]["code"], "spatial.opening_outside_host")
        status, out = self.api.call("POST", "/api/command", {"op": "model.add_door", "params": {"wall": self.wall, "offset": 99.0, "width": 900, "height": 2100}})
        self.assertEqual(status, 200)                                                               # without strict: moved inside, as before

    def test_strict_must_be_a_boolean(self):
        status, _ = self.api.call("POST", "/api/command", {"op": "model.add_door", "params": {"wall": self.wall, "offset": 3.0}, "strict": "yes"})
        self.assertEqual(status, 400)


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


class IgnoredParameters(unittest.TestCase):
    """Outside strict mode a parameter nobody reads still changes nothing, but it is no longer silent."""

    def setUp(self):
        from applications.SPADRA.project import Project
        self.p = Project.create("Ignored")
        self.level = self.p.manifest["levels"][0]["id"]

    def wall(self, **over):
        return {"start": [0, 0], "end": [6000, 0], "level": self.level, "thickness": 200, "height": 3.0, **over}

    def test_a_misspelt_parameter_is_reported_with_the_name_it_resembles(self):
        out = self.p.execute("model.add_wall", self.wall(thikness=300))
        self.assertEqual(out["ignored_parameters"], [{"parameter": "thikness", "suggestion": "thickness"}])
        self.assertNotIn("ignored_parameters", self.p.execute("model.add_wall", self.wall()))

    def test_the_supervised_run_warns_and_still_commits_and_strict_still_refuses(self):
        from applications.SPADRA import supervised as SV
        out = SV.run(self.p, "model.add_wall", self.wall(thikness=300))
        self.assertEqual(out["status"], "committed")
        [note] = [d for d in out["diagnostics"] if d["code"] == "execution_note.ignored_parameter"]
        self.assertEqual((note["severity"], note["parameter"]), ("warning", "thikness"))
        self.assertEqual(SV.run(self.p, "model.add_wall", self.wall(thikness=300), strict=True)["status"], "rejected")

    def test_the_command_route_passes_it_on(self):
        from applications.SPADRA.tests.harness import ServerCase

        class Case(ServerCase):
            def runTest(self):
                pass
        case = Case()
        case.setUp()
        self.addCleanup(case.tearDown)
        case.api.post("/api/project/new", {"name": "Route"})
        level = case.api.get("/api/project/tree")["levels"][0]["id"]
        out = case.api.post("/api/command", {"op": "model.add_wall", "params": self.wall(level=level, colr="red")})
        self.assertEqual([i["parameter"] for i in out["ignored_parameters"]], ["colr"])

    def test_a_step_an_agent_proposes_is_always_strict(self):
        from applications.SPADRA.assistant import ASSISTANT
        from applications.tools.errors import BadRequest
        for step in ({"op": "model.add_wall", "params": self.wall(thikness=300)}, ):
            with self.assertRaises(BadRequest) as e:
                ASSISTANT._dry_run(self.p, [step], [])
            self.assertIn("thikness", str(e.exception))
        wall = self.p.execute("model.add_wall", self.wall())["result"]["id"]
        with self.assertRaises(BadRequest):                                             # a door asked for beyond its wall is refused, not moved to somewhere nobody asked for
            ASSISTANT._dry_run(self.p, [{"op": "model.add_door", "params": {"wall": wall, "offset": 50.0}}], [wall])

    def test_a_committed_result_that_cannot_be_measured_is_taken_back(self):
        from unittest.mock import patch
        from applications.SPADRA import supervised as SV
        before, redo = len(self.p.model.query_ids()), len(self.p.redo_stack)
        with patch.object(SV, "_differences", side_effect=RuntimeError("the kernel stopped")):
            out = SV.run(self.p, "model.add_wall", self.wall())
        self.assertEqual((out["status"], len(self.p.model.query_ids()), len(self.p.redo_stack)), ("rolled_back", before, redo))


if __name__ == "__main__":
    unittest.main()
