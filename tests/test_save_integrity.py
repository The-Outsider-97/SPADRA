"""What is on disk after a save that did not end well: a killed process at every write, a full disk, a second window, a damaged manifest. The competing and dying processes are
real ones. In every case a complete version can be opened, and never a mixture of two."""
from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from applications.SPADRA import project as PJ
from applications.SPADRA.project import AutosaveOwner, Project
from applications.SPADRA.tests.harness import ServerCase
from applications.tools.errors import BadRequest, Conflict, StorageError

ROOT = Path(__file__).resolve().parents[3]


def worker(*args):
    return subprocess.Popen([sys.executable, "-m", "applications.SPADRA.tests.save_worker", *map(str, args)], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.folder = self.dir / "House.spadra"
        self.project = Project.create("First version", root=None)
        level = self.project.manifest["levels"][0]["id"]
        self.project.execute("model.add_wall", {"start": [0, 0], "end": [6000, 0], "level": level, "thickness": 200, "height": 3.0})
        self.project.save(self.folder)

    def whole(self, folder=None):
        """The project opens, and every file is the one its manifest lists."""
        folder = folder or self.folder
        p = Project.open(folder)
        for rel, entry in p.manifest["files"].items():
            self.assertEqual(PJ.sha256_hex((folder / rel).read_bytes()), entry["sha256"], rel)
        self.assertFalse([w for w in p.warnings if "outside SPADRA" in w], p.warnings)
        self.assertFalse((folder / PJ.SAVING_DIR).exists())
        return p


class Crashes(Base):
    def test_a_process_killed_at_any_write_leaves_one_whole_version(self):
        seen, n = [], 0
        while True:
            run = worker("crash", self.folder, n)
            _, error = run.communicate(timeout=120)
            self.assertIn(run.returncode, (0, 9), error[-800:])
            p = self.whole()
            seen.append(p.name)
            if run.returncode == 0:
                break
            if p.name == "Second version":                                                     # start each round from the first version
                p.execute("project.set", {"name": "First version"})
                p.save()
            n += 1
            self.assertLess(n, 200)
        self.assertEqual(seen[-1], "Second version")
        self.assertIn("First version", seen[:-1])
        self.assertIn("Second version", seen[:-1], "a save that was complete but not yet in place is finished when the folder is opened")
        switched = seen.index("Second version")
        self.assertEqual(set(seen[switched:]), {"Second version"}, "there is one point at which the new version counts")

    def test_the_person_is_told_what_happened_to_the_interrupted_save(self):
        staging = self.folder / PJ.SAVING_DIR
        staging.mkdir()
        (staging / "model.sgeo").write_bytes(b"half")
        self.assertTrue(any("interrupted" in w for w in Project.open(self.folder).warnings))
        self.assertEqual(self.whole().warnings, [])


class FullDisk(Base):
    def full_after(self, writes):
        real, left = PJ.atomic_write, [writes]

        def write(path, data, **kw):
            left[0] -= 1
            if left[0] < 0:
                raise StorageError("The disk is full") from OSError(errno.ENOSPC, "No space left on device")
            real(path, data, **kw)
        return patch.object(PJ, "atomic_write", side_effect=write)

    def test_a_save_that_runs_out_of_room_changes_nothing_and_succeeds_once_there_is_room(self):
        before = {p.relative_to(self.folder): p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}
        self.project.execute("project.set", {"name": "Second version"})
        revision, commits = self.project.revision, self.project.manifest["files"]
        backup_writes = len(list(self.folder.rglob("*.sdrw"))) + 2
        for writes in (backup_writes, backup_writes + 3):                                       # the backup fits, the new version does not
            with self.full_after(writes), self.assertRaises(StorageError):
                self.project.save()
            now = {p.relative_to(self.folder): p.read_bytes() for p in self.folder.rglob("*") if p.is_file() and PJ.BACKUP_DIR not in p.parts}
            self.assertEqual(now, before)
        self.assertEqual((self.project.dirty, self.project.revision, self.project.manifest["files"]), (True, revision, commits))
        self.assertEqual(self.whole().name, "First version")
        self.project.save()
        self.assertEqual(self.whole().name, "Second version")

    def test_a_backup_that_does_not_fit_leaves_no_half_copy(self):
        self.project.execute("project.set", {"name": "Second version"})
        with self.full_after(2), self.assertRaises(StorageError):
            self.project.save()
        self.assertEqual([p for p in (self.folder / PJ.BACKUP_DIR).iterdir()], [])

    def test_a_first_save_that_fails_leaves_no_folder_in_the_way(self):
        p, target = Project.create("New"), self.dir / "New.spadra"
        with self.full_after(1), self.assertRaises(StorageError):
            p.save(target)
        self.assertFalse(target.exists())
        p.save(target)

    def test_a_recovery_copy_that_does_not_fit_keeps_the_last_complete_one_and_no_litter(self):
        base = self.dir / "autosave"
        self.project.execute("project.set", {"name": "Second version"})
        kept = self.project.autosave(base)
        self.project.execute("project.set", {"name": "Third version"})
        for _ in range(3):
            with self.full_after(2), self.assertRaises(StorageError):
                self.project.autosave(base)
        folder = base / self.project.manifest["id"]
        self.assertEqual([p.name for p in folder.iterdir()], [kept["id"]])
        self.assertEqual(Project.recover_autosave(base, self.project.manifest["id"], kept["id"]).name, "Second version (recovered)")
        self.assertIsNotNone(self.project.autosave(base), "and it is tried again the next time")

    @unittest.skipUnless(sys.platform == "linux" and os.path.ismount("/dev/shm"), "needs a small real file system")
    def test_the_same_on_a_file_system_that_is_really_full(self):
        mount = self.dir / "small"
        mount.mkdir()
        if subprocess.run(["mount", "-t", "tmpfs", "-o", "size=1m", "tmpfs", str(mount)], capture_output=True).returncode:
            self.skipTest("this account may not mount a file system")
        self.addCleanup(subprocess.run, ["umount", str(mount)], capture_output=True)
        folder = mount / "Small.spadra"
        self.project.save_as(folder)
        filler = mount / "filler"
        filler.write_bytes(b"")
        with open(filler, "ab", buffering=0) as handle:
            try:
                while True:
                    handle.write(b"x" * 4096)
            except OSError as exc:
                self.assertEqual(exc.errno, errno.ENOSPC)
        name = self.project.name
        self.project.execute("project.set", {"name": "Does not fit"})
        with self.assertRaises(StorageError):
            self.project.save()
        self.assertEqual(self.whole(folder).name, name)
        filler.unlink()
        self.project.save()
        self.assertEqual(self.whole(folder).name, "Does not fit")


class TwoWindows(Base):
    def test_of_several_windows_saving_at_once_one_wins_whole_and_the_others_are_told(self):
        go = self.dir / "go"
        runs = [worker("save", self.folder, go, f"Window {k}") for k in range(4)]
        time.sleep(4)
        go.write_text("x", encoding="ascii")
        out = []
        for r in runs:
            text, error = r.communicate(timeout=120)
            self.assertEqual(r.returncode, 0, error[-800:])
            out.append(text.strip())
        self.assertEqual(sorted(out), ["refused"] * 3 + ["saved"])
        self.assertEqual(self.whole().name, f"Window {out.index('saved')}")

    def test_a_save_waits_for_another_one_and_says_so_when_it_takes_too_long(self):
        with PJ.PL.process_lock(self.folder / PJ.SAVE_LOCK, 0), patch.object(PJ, "SAVE_LOCK_SECONDS", 0.1), self.assertRaises(Conflict) as e:
            self.project.save()
        self.assertIn("Another SPADRA window", str(e.exception))

    def test_a_window_that_saves_does_not_throw_away_the_unsaved_work_of_another(self):
        base, ready = self.dir / "autosave", self.dir / "ready"
        other = worker("hold", base, ready)
        try:
            deadline = time.monotonic() + 60
            while not ready.exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
            mine = AutosaveOwner(base)
            self.addCleanup(mine.release)
            p = Project.create("Mine")
            p.manifest["id"] = "shared-project"
            for k in range(4):                                                                 # more than are kept: only this window's own are thinned out
                p.execute("project.set", {"name": f"Mine {k}"})
                p.autosave(base, mine)
            rows = Project.list_autosaves(base, "shared-project")
            self.assertEqual(sorted(r["name"] for r in rows), ["Mine 2", "Mine 3", "Other window"])
            self.assertTrue(all(r["in_use"] for r in rows))
            self.assertEqual(Project.discard_autosaves(base, "shared-project", mine), 2)
            [left] = Project.list_autosaves(base, "shared-project")
            self.assertEqual((left["name"], left["in_use"]), ("Other window", True))
        finally:
            other.kill(); other.communicate()
        [left] = Project.list_autosaves(base, "shared-project")
        self.assertFalse(left["in_use"], "once that window is gone its work is there to recover")
        self.assertEqual(Project.discard_autosaves(base, "shared-project", mine), 1)

    def test_a_project_id_can_never_name_another_folder(self):
        base = self.dir / "autosave"
        base.mkdir()
        (self.dir / "precious.txt").write_text("x", encoding="ascii")
        for bad in ("..", ".", "", "a/b", "..\\x", ".owners", "x" * 90):
            with self.assertRaises(BadRequest):
                Project.discard_autosaves(base, bad)
            with self.assertRaises(BadRequest):
                Project.recover_autosave(base, bad, "20261224T000000Z-r1")
        self.assertTrue((self.dir / "precious.txt").exists())


class DamagedManifest(ServerCase):
    def setUp(self):
        super().setUp()
        self.api.post("/api/project/new", {"name": "House", "persist": True})
        self.folder = Path(self.api.get("/api/project/properties")["path"])
        self.api.post("/api/command", {"op": "project.set", "params": {"name": "House two"}})
        self.api.post("/api/project/save", {})                                                 # this save makes a backup of the version before it
        self.api.post("/api/project/close", {})

    def damage(self):
        good = json.loads((self.folder / "project.json").read_text(encoding="utf-8"))
        return ["", "{", "[]", '"x"', "null", json.dumps({**good, "format": "x"}), json.dumps({**good, "views": {"a": 1}}), json.dumps({**good, "levels": [1]}),
                json.dumps({**good, "version": [1]}), json.dumps({k: v for k, v in good.items() if k != "sheets"}), "\x00" * 400]

    def test_every_kind_of_damage_is_refused_by_name_and_the_backup_opens(self):
        for text in self.damage():
            (self.folder / "project.json").write_text(text, encoding="utf-8")
            status, body = self.api.call("POST", "/api/project/open", {"path": str(self.folder)})
            with self.subTest(text=text[:40]):
                self.assertEqual(status, 400, body)
                self.assertEqual(body["error"]["details"]["damaged"], "project.json")
                self.assertEqual(len(body["error"]["details"]["backups"]), 1)
        (self.folder / "project.json").unlink()
        status, body = self.api.call("POST", "/api/project/open", {"path": str(self.folder)})
        self.assertEqual((status, len(body["error"]["details"]["backups"])), (400, 1))
        backup = body["error"]["details"]["backups"][0]["id"]
        got = self.api.post("/api/project/recover", {"backup": backup, "path": str(self.folder)})
        self.assertEqual((got["name"], got["dirty"], got["path"]), ("House (recovered)", True, None))

    def test_a_folder_that_never_was_a_project_is_still_not_found(self):
        empty = self.folder.parent / "Empty.spadra"
        empty.mkdir()
        self.assertEqual(self.api.call("POST", "/api/project/open", {"path": str(empty)})[0], 404)


if __name__ == "__main__":
    unittest.main()
