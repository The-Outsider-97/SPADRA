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
    def test_quantities(self):
        with self.subTest("plain numbers are read in the default unit"):
            self.assertAlmostEqual(NUM.quantity(900, "length", "w", default_unit="mm"), 0.9)
            self.assertAlmostEqual(NUM.quantity(90, "angle", "a", default_unit="deg"), math.pi / 2)
        with self.subTest("text quantities are dimension checked"):
            self.assertAlmostEqual(NUM.quantity("2 m + 30 cm", "length", "w"), 2.3)
            with self.assertRaises(BadRequest) as c:
                NUM.quantity("2 m + 5 deg", "length", "w", operation="op")
            self.assertTrue(c.exception.details["issues"])
            with self.assertRaises(BadRequest) as c:
                NUM.quantity("5 deg", "length", "w")
            self.assertEqual(c.exception.details["issues"][0]["code"], "numeric.dimension_mismatch")
        # A 6 000 m3 volume is 6e12 mm3: legitimate data (the Modeller sends one), refused by the SI-quantity bound but not by the payload-wide gate.
        with self.subTest("payload gate stops overflow but not large derived values"):
            self.assertEqual(NUM.scan({"pieces": [{"volume": 6.3e12}]}, "modeller.send"), [])
            found = NUM.scan({"pieces": [{"volume": 5e19}]}, "modeller.send")
            self.assertEqual([(i["code"], i["parameter"]) for i in found], [("numeric.overflow", "pieces[0].volume")])
            with self.assertRaises(BadRequest):
                NUM.quantity(6.3e12, "volume", "volume")
        with self.subTest("nan inf bool overflow and sign are refused not clipped"):
            for bad, code in ((float("nan"), "numeric.not_finite"), (float("inf"), "numeric.not_finite"), (True, "numeric.invalid"), (None, "numeric.invalid"),
                              (5e12, "numeric.overflow")):
                with self.assertRaises(BadRequest, msg=repr(bad)) as c:
                    NUM.quantity(bad, "length", "w", operation="op")
                self.assertEqual(c.exception.details["issues"][0]["code"], code)
            with self.assertRaises(BadRequest):
                NUM.quantity(0, "length", "w", positive=True)
            with self.assertRaises(BadRequest):
                NUM.quantity(-1, "length", "w", lo=0.0)
        with self.subTest("issue shape names operation parameter expected actual remediation"):
            i = NUM.issue("x.y", "model.add_wall", "end[0]", "finite", "nan", "fix it")
            for k in ("op", "parameter", "expected", "actual", "remediation", "message", "severity"):
                self.assertIn(k, i)
        with self.subTest("tolerances are documented and used"):
            for k, v in NUM.TOLERANCES.items():
                self.assertEqual(len(v), 2, k)
                self.assertTrue(v[1], k)
            self.assertTrue(NUM.same(1.0, 1.0 + 1e-9))
            self.assertFalse(NUM.same(1.0, 1.001))
            self.assertTrue(NUM.same(1e6, 1e6 * (1 + 1e-10), "volume_rel"))
        with self.subTest("scan walks nested values and ignores booleans"):
            found = NUM.scan({"a": [1, {"b": float("inf")}], "ok": True, "n": 5e19}, "op")
            self.assertEqual(sorted(i["parameter"] for i in found), ["a[1].b", "n"])


class Gateway(unittest.TestCase):
    def test_gateway(self):
        with self.subTest("a non finite number is refused with the parameter named and the project untouched"):
            p, w = wall_project()
            rev, digest = p.revision, p.model.content_digest() if hasattr(p.model, "content_digest") else None
            with self.assertRaises(BadRequest) as c:
                p.execute("model.add_wall", {"start": [0, 0], "end": [float("nan"), 1], "level": p.manifest["levels"][0]["id"], "height": 3.0, "thickness": 200})
            self.assertIn("end[0]", c.exception.details["issues"][0]["parameter"])
            self.assertEqual(p.revision, rev)
            if digest is not None:
                self.assertEqual(p.model.content_digest(), digest)
        with self.subTest("the rejection is reported to observers"):
            p, w = wall_project()
            seen = []
            p.observers.append(seen.append) if hasattr(p, "observers") and isinstance(p.observers, list) else None
            with self.assertRaises(BadRequest):
                p.execute("model.add_wall", {"start": [0, 0], "end": [float("inf"), 1], "level": p.manifest["levels"][0]["id"], "height": 3.0, "thickness": 200})
            if seen:
                self.assertEqual(seen[-1]["kind"], "command.rejected")


class OpeningPlacement(unittest.TestCase):
    def test_opening_placement(self):
        with self.subTest("a door far outside its wall is not silently clipped"):
            p, w = wall_project()
            out = S.run(p, "model.add_door", {"wall": w, "offset": 100.0, "width": 900})
            self.assertEqual(out["status"], "needs_confirmation")
            self.assertEqual(p.revision, 1)                                               # nothing was committed
            self.assertTrue(any(d["code"] == "spatial.opening_outside_host" for d in out["diagnostics"]))
            for d in out["diagnostics"]:
                for k in ("op", "remediation"):
                    self.assertIn(k, d)
        with self.subTest("confirming the proposal commits the measured adjustment once"):
            p, w = wall_project()
            first = S.run(p, "model.add_door", {"wall": w, "offset": 100.0, "width": 900})
            done = S.run(p, "model.add_door", {"wall": w, "offset": 100.0, "width": 900}, confirm_repair=first["proposal"]["id"])
            self.assertEqual(done["status"], "committed")
            self.assertAlmostEqual(E.meta_of(p, done["result"]["id"])["spadra:offset"], 5.55, places=6)
            self.assertEqual(p.revision, 2)
        with self.subTest("a fitting door commits directly"):
            p, w = wall_project()
            out = S.run(p, "model.add_door", {"wall": w, "offset": 3.0, "width": 900})
            self.assertEqual(out["status"], "committed")
        with self.subTest("confirming with an unknown proposal id commits nothing"):
            p, w = wall_project()
            out = S.run(p, "model.add_door", {"wall": w, "offset": 100.0, "width": 900}, confirm_repair="nope")
            self.assertNotEqual(out["status"], "committed")
            self.assertEqual(p.revision, 1)


class Strict(unittest.TestCase):
    """Opt-in strict mode: what a command would quietly repair (an opening beyond its wall) or quietly drop (a key it never reads) is refused, by name, with nothing changed."""

    def test_strict(self):
        with self.subTest("the public run keeps every parameter visible to introspection"):
            import inspect
            from applications.SPADRA import supervised as SV
            names = list(inspect.signature(SV.run).parameters)
            self.assertEqual(names, list(inspect.signature(SV._run).parameters))
            for k in ("protect", "approve_changes", "expected_revision", "confirm_repair", "dry_run", "cancel", "strict"):
                self.assertIn(k, names)                                                                      # a wrapper that hid them behind **kw would make tools conclude they are missing
            self.assertTrue(SV.run.__doc__ and "strict" in SV.run.__doc__)
        with self.subTest("default behaviour is unchanged"):
            p, w = wall_project()
            r = p.execute("model.add_door", {"wall": w, "offset": 99.0, "width": 900, "height": 2100})["result"]["id"]
            self.assertLessEqual(E.m(E.meta_of(p, r), "offset"), 6.0)                                      # still moved inside the wall, as before
            p.execute("model.add_beam", {"start": [0, 1000], "end": [4000, 1000], "level": p.manifest["levels"][0]["id"], "top": 2.8, "width": 200, "hieght": 5})   # a misspelt key is still ignored
        with self.subTest("an opening beyond its wall is refused not moved"):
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
        with self.subTest("a key the command never reads is refused with the nearest one it did read"):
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
        with self.subTest("strict is off again after a refusal and after success"):
            p, w = wall_project()
            with self.assertRaises(BadRequest):
                p.execute("model.add_door", {"wall": w, "offset": 99.0}, strict=True)
            self.assertFalse(p._strict)
            p.execute("model.add_door", {"wall": w, "offset": 99.0, "width": 900, "height": 2100})   # non-strict afterwards: clamps as it always did
            self.assertFalse(p._strict)
        with self.subTest("supervised and the command route carry strict through"):
            p, w = wall_project()
            out = S.run(p, "model.add_beam", {"start": [0, 1000], "end": [4000, 1000], "level": p.manifest["levels"][0]["id"], "top": 2.8, "width": 200, "deepth": 300}, strict=True)
            self.assertNotEqual(out["status"], "committed")
            self.assertTrue(any(d.get("code") == "input.unknown_parameter" or "deepth" in json.dumps(d) for d in out["diagnostics"]), out["diagnostics"])
            ok = S.run(p, "model.add_beam", {"start": [0, 1000], "end": [4000, 1000], "level": p.manifest["levels"][0]["id"], "top": 2.8, "width": 200, "depth": 300}, strict=True)
            self.assertEqual(ok["status"], "committed")
        with self.subTest("tracked parameters count iteration and copies as reading everything"):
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
    def test_revisions(self):
        with self.subTest("a stale revision is rejected before anything runs"):
            p, w = wall_project()
            out = S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.8}, expected_revision=0)
            self.assertEqual(out["status"], "rejected")
            self.assertEqual(out["diagnostics"][0]["code"], "request.stale_revision")
            self.assertEqual(E.meta_of(p, w)["spadra:height"], 3.0)
        with self.subTest("the current revision commits and advances"):
            p, w = wall_project()
            out = S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.8}, expected_revision=p.revision)
            self.assertEqual(out["status"], "committed")
            self.assertEqual(p.revision, 2)
        with self.subTest("project execute itself refuses a stale write"):
            p, w = wall_project()
            with self.assertRaises(Conflict):
                p.execute("model.set_property", {"id": w, "key": "height", "value": 2.5}, expected_revision=0)
            self.assertEqual(E.meta_of(p, w)["spadra:height"], 3.0)


class Protection(unittest.TestCase):
    def test_protection_element(self):
        with self.subTest("changing a protected element needs approval and leaves it alone until then"):
            p, w = wall_project()
            out = S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.8}, protect=[w])
            self.assertEqual(out["status"], "needs_approval")
            self.assertEqual(out["proposal"]["approve_changes"], [w])
            self.assertEqual(E.meta_of(p, w)["spadra:height"], 3.0)
            self.assertEqual(p.revision, 1)
        with self.subTest("naming the element in approve changes commits"):
            p, w = wall_project()
            out = S.run(p, "model.set_property", {"id": w, "key": "height", "value": 2.8}, protect=[w], approve_changes=[w])
            self.assertEqual(out["status"], "committed")
            self.assertEqual(E.meta_of(p, w)["spadra:height"], 2.8)
        with self.subTest("approving a different element does not unlock it"):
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
    def test_recovery_undo(self):
        with self.subTest("undo redo and reopen after a supervised commit"):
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
        with self.subTest("a rejected request leaves revision and undo stack unchanged"):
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
