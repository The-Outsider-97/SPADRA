"""Crash recovery of the open project: a recovery copy of unsaved work that is complete or absent (never half-written), checked file by file when it is opened, never changing the
project that is open, and gone once the work is saved. Real projects, real files; a crash is simulated by making the writer fail part-way."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from applications.SPADRA import elements as E
from applications.SPADRA import project as P
from applications.SPADRA.project import Project
from applications.SPADRA.tests.harness import ServerCase
from applications.SPADRA.utils.spadra_errors import BackupDamaged
from applications.tools.errors import BadRequest, Conflict, NotFound


def make(unit="mm"):
    p = Project.create("auto", unit=unit)
    lv = p.manifest["levels"][0]["id"]
    w = p.execute("model.add_wall", {"start": [0, 0], "end": [6000, 0], "level": lv, "height": 3.0, "thickness": 200})["result"]["id"]
    return p, lv, w


class Autosave(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / "autosave"

    def test_nothing_is_written_when_nothing_changed(self):
        p, lv, w = make()
        p.dirty = False
        self.assertIsNone(p.autosave(self.base))
        p.dirty = True
        first = p.autosave(self.base)
        self.assertIsNotNone(first)
        self.assertIsNone(p.autosave(self.base))                                            # same revision: a cheap no-op
        p.execute("model.add_wall", {"start": [0, 1000], "end": [4000, 1000], "level": lv, "height": 3.0, "thickness": 200})
        self.assertIsNotNone(p.autosave(self.base))

    def test_it_never_touches_the_open_project(self):
        p, lv, w = make()
        before = (p.revision, p.dirty, p.root, len(p.undo_stack), json.dumps(p.manifest, sort_keys=True, default=str))
        p.autosave(self.base)
        self.assertEqual((p.revision, p.dirty, p.root, len(p.undo_stack), json.dumps(p.manifest, sort_keys=True, default=str)), before)
        self.assertIn(w, E.element_ids(p))
        p.undo()                                                                            # the undo history is exactly as it was: the wall is undone
        self.assertNotIn(w, E.element_ids(p))

    def test_the_newest_two_complete_copies_are_kept_and_listed_newest_first(self):
        p, lv, w = make()
        revs = []
        for i in range(4):
            p.execute("model.add_wall", {"start": [0, 1000 * (i + 1)], "end": [4000, 1000 * (i + 1)], "level": lv, "height": 3.0, "thickness": 200})
            revs.append(p.autosave(self.base)["revision"])
        listed = Project.list_autosaves(self.base, p.manifest["id"])
        self.assertEqual([a["revision"] for a in listed], [revs[3], revs[2]])
        self.assertEqual(len(list((self.base / p.manifest["id"]).iterdir())), 2)

    def test_a_recovered_copy_has_the_unsaved_work_a_new_identity_and_leaves_the_original_alone(self):
        p, lv, w = make()
        p.execute("model.add_door", {"wall": w, "offset": 3.0, "width": 900, "height": 2100})
        info = p.autosave(self.base)
        old_id, rev = p.manifest["id"], p.revision
        q = Project.recover_autosave(self.base, old_id, info["id"])
        self.assertEqual(q.revision, rev)
        self.assertTrue(q.dirty)
        self.assertIsNone(q.root)
        self.assertNotEqual(q.manifest["id"], old_id)
        self.assertTrue(q.name.endswith("(recovered)"))
        self.assertEqual(sorted(E.element_ids(q)), sorted(E.element_ids(p)))
        self.assertEqual(len(E.element_ids(q)), 2)                                          # the wall and the door that had not been saved
        self.assertEqual(p.manifest["id"], old_id)                                          # the project it came from is as it was
        self.assertEqual(len(Project.list_autosaves(self.base, old_id)), 1)                 # and the autosave is still there until the copy is saved

    def test_an_interrupted_write_is_invisible_and_the_previous_copy_survives(self):
        p, lv, w = make()
        good = p.autosave(self.base)
        p.execute("model.add_wall", {"start": [0, 2000], "end": [4000, 2000], "level": lv, "height": 3.0, "thickness": 200})
        calls = {"n": 0}
        real = P.atomic_write_json

        def dying(path, data, *a, **k):
            if Path(path).name == "autosave.json":
                raise OSError("the power went out")
            return real(path, data, *a, **k)
        with mock.patch.object(P, "atomic_write_json", dying):
            with self.assertRaises(OSError):
                p.autosave(self.base)
        listed = Project.list_autosaves(self.base, p.manifest["id"])
        self.assertEqual([a["id"] for a in listed], [good["id"]])                           # the half-written folder has no marker: not offered
        self.assertEqual(Project.recover_autosave(self.base, p.manifest["id"], good["id"]).revision, good["revision"])
        p.dirty = True
        self.assertIsNotNone(p.autosave(self.base))                                         # the next one succeeds, and the leftover folder is cleaned up
        self.assertTrue(all((d / "autosave.json").is_file() for d in (self.base / p.manifest["id"]).iterdir()))

    def test_a_file_that_does_not_match_its_recorded_hash_is_refused_not_opened(self):
        p, lv, w = make()
        info = p.autosave(self.base)
        (Path(info["path"]) / "model.sgeo").write_bytes(b"not the model any more")
        with self.assertRaises(BackupDamaged):
            Project.recover_autosave(self.base, p.manifest["id"], info["id"])
        with self.assertRaises(NotFound):
            Project.recover_autosave(self.base, p.manifest["id"], "20200101T000000Z-r1")
        with self.assertRaises(BadRequest):
            Project.recover_autosave(self.base, "../elsewhere", info["id"])
        with self.assertRaises(BadRequest):
            Project.discard_autosaves(self.base, "../elsewhere")

    def test_a_crash_leaves_work_that_a_fresh_process_can_find_and_open(self):
        p, lv, w = make()
        p.execute("model.add_door", {"wall": w, "offset": 2.0, "width": 900, "height": 2100})
        info = p.autosave(self.base)
        pid, rev = p.manifest["id"], p.revision
        del p                                                                               # the process "dies": only the files remain
        found = Project.list_autosaves(self.base)
        self.assertEqual([(a["project"], a["revision"]) for a in found], [(pid, rev)])
        q = Project.recover_autosave(self.base, found[0]["project"], found[0]["id"])
        self.assertEqual(q.revision, rev)
        self.assertEqual(len(E.element_ids(q)), 2)


class AutosaveRoutes(ServerCase):
    def setUp(self):
        super().setUp()
        self.api.post("/api/project/new", {"name": "Crash", "unit": "mm"})
        with self.app.lock:
            self.lv = self.app.require().manifest["levels"][0]["id"]
        self.api.post("/api/command", {"op": "model.add_wall", "params": {"start": [0, 0], "end": [6000, 0], "level": self.lv, "height": 3.0, "thickness": 200}})

    def test_autosave_list_recover_and_discard_through_the_api(self):
        out = self.api.post("/api/project/autosave", {})
        self.assertIsNotNone(out["autosaved"])
        self.assertTrue(out["dirty"])
        self.assertIsNone(self.api.post("/api/project/autosave", {})["autosaved"])
        listed = self.api.get("/api/project/autosaves")["autosaves"]
        self.assertEqual([(a["revision"], a["current"]) for a in listed], [(out["revision"], True)])
        pid, aid = listed[0]["project"], listed[0]["id"]
        status, body = self.api.call("POST", "/api/project/autosave/recover", {"project": pid, "id": aid})
        self.assertEqual(status, 409)                                                       # the open project has unsaved changes: say so first
        rec = self.api.post("/api/project/autosave/recover", {"project": pid, "id": aid, "discard": True})
        self.assertTrue(rec["name"].endswith("(recovered)"))
        self.assertEqual(self.api.post("/api/project/autosave/discard", {"project": pid})["removed"], 1)
        self.assertEqual(self.api.get("/api/project/autosaves")["autosaves"], [])

    def test_saving_removes_the_recovery_copies_of_what_is_now_on_disk(self):
        self.api.post("/api/project/autosave", {})
        self.assertEqual(len(self.api.get("/api/project/autosaves")["autosaves"]), 1)
        self.api.post("/api/project/save", {"name": "Saved"})
        self.assertEqual(self.api.get("/api/project/autosaves")["autosaves"], [])

    def test_after_a_crash_the_work_comes_back_through_the_api_and_the_copy_stays_until_it_is_saved(self):
        self.api.post("/api/project/autosave", {})
        with self.app.lock:
            before = sorted(E.element_ids(self.app.require()))
            self.assertEqual(len(before), 1)
            revision = self.app.require().revision
            self.app.project = None                                                          # the process dies: no close, no cleanup
        listed = self.api.get("/api/project/autosaves")["autosaves"]
        self.assertEqual([(a["revision"], a["current"]) for a in listed], [(revision, False)])    # not the open project's (there is none): offered
        rec = self.api.post("/api/project/autosave/recover", {"project": listed[0]["project"], "id": listed[0]["id"]})
        self.assertEqual(rec["revision"], revision)
        self.assertTrue(rec["dirty"])
        with self.app.lock:
            after = sorted(E.element_ids(self.app.require()))
        self.assertEqual(after, before)
        self.assertEqual(len(self.api.get("/api/project/autosaves")["autosaves"]), 1)        # still there: the recovered copy is not saved yet
        self.api.post("/api/project/save", {"name": "Recovered and kept"})
        self.assertEqual(self.api.get("/api/project/autosaves")["autosaves"], [])            # saved: nothing left to recover

    def test_a_clean_project_writes_nothing(self):
        self.api.post("/api/project/save", {"name": "Clean"})
        self.assertIsNone(self.api.post("/api/project/autosave", {})["autosaved"])

    def test_bad_requests_are_400_not_crashes(self):
        self.assertEqual(self.api.call("POST", "/api/project/autosave/recover", {"project": "../x", "id": "20200101T000000Z-r1", "discard": True})[0], 400)
        self.assertEqual(self.api.call("POST", "/api/project/autosave/discard", {"project": "../x"})[0], 400)


if __name__ == "__main__":
    unittest.main()
