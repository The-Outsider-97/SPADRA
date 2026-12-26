"""Scripts: the sandbox, their parameters and their records."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import scripting as SC
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest, Conflict, NotFound


# ----------------------------------------------------------------------------------------------------
# scripting
# Python scripts in SPADRA (P0-02): versioning and approval, typed inputs and outputs, the read-only model API, preview-then-apply, and - on a
# machine that can enforce it - the operating-system sandbox, attacked directly (the static scan is bypassed on purpose to show the boundary is the OS).
SANDBOX = SC.isolation()["untrusted_execution"]
needs_sandbox = unittest.skipUnless(SANDBOX, "this machine cannot enforce the OS sandbox (see isolation())")

WIDTHS = """
import math
def run(model, params):
    doors = model.elements(category="door")
    return {"count": len(doors), "clear": params["width"] - 2 * params["frame"], "area": params["width"] * 2.1}
"""
IO = dict(inputs={"width": {"type": "length", "default": 0.9, "min": 0.6, "max": 1.8}, "frame": {"type": "length", "default": 0.035}},
          outputs={"count": "integer", "clear": {"type": "length", "min": 0.0}, "area": "area"})


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Scripts")
        self.level = self.p.manifest["levels"][0]["id"]

    def x(self, op, **params):
        return self.p.execute(op, params)["result"]

    def add(self, source=WIDTHS, name="Door check", **io):
        return self.x("script.add", name=name, source=source, **(io or IO))["id"]

    def run_(self, sid, **kw):
        return SC.run(self.p, {"script": sid, **kw})

    def family(self):
        fid = self.x("family.define", name="Door", shape="box", parameters={"width": {"default": 900, "min": 600, "max": 1800}, "height": {"default": 2100}, "depth": {"default": 40}})["id"]
        self.x("family.type_define", id=fid, name="D-900", values={"width": 900})
        return fid


class Registry(Base):
    def test_versions_hash_and_approval(self):
        sid = self.add()
        v1 = SC.source_of(self.p, sid)
        self.assertEqual(v1["version"], 1)
        self.assertEqual(v1["sha256"], SC.sha256(WIDTHS))
        self.x("script.update", id=sid, source=WIDTHS + "\n# edit\n")
        d = SC.describe(self.p)["scripts"][0]
        self.assertEqual([v["version"] for v in d["versions"]], [1, 2])
        self.assertEqual(d["current"], 2)
        with self.assertRaises(Conflict):                                    # an approval belongs to the hash that was reviewed
            self.x("script.approve", id=sid, version=2, sha256=v1["sha256"])
        self.x("script.approve", id=sid, version=2, sha256=SC.sha256(WIDTHS + "\n# edit\n"))
        self.assertTrue(SC.describe(self.p)["scripts"][0]["versions"][1]["approved"])
        self.x("script.update", id=sid, source=WIDTHS)                       # editing adds version 3, unapproved
        self.assertFalse(SC.describe(self.p)["scripts"][0]["versions"][2]["approved"])
        self.assertEqual(SC.source_of(self.p, sid, 1)["source"], WIDTHS)     # old versions stay

    def test_undo_removes_a_script_and_save_reopen_keeps_it(self):
        sid = self.add()
        self.x("script.approve", id=sid, version=1, sha256=SC.sha256(WIDTHS))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.spadra"
            self.p.save(path)
            q = Project.open(path)
        info = SC.describe(q)["scripts"][0]
        self.assertEqual((info["name"], info["versions"][0]["approved"], info["versions"][0]["outputs"]["clear"]["type"]), ("Door check", True, "length"))
        self.p.undo()                                                         # approval undone
        self.assertFalse(SC.describe(self.p)["scripts"][0]["versions"][0]["approved"])
        self.p.undo()
        self.assertEqual(SC.describe(self.p)["scripts"], [])

    def test_rejected_sources_and_declarations(self):
        for src, why in (("import os\ndef run(model, params):\n    return {}\n", "cannot be imported"),
                         ("def run(model, params):\n    return open('/etc/passwd')\n", "'open'"),
                         ("def run(model, params):\n    return ().__class__\n", "underscore"),
                         ("def run(model, params):\n    return eval('1')\n", "'eval'"),
                         ("def run(a):\n    return 1\n", "run(model, params)"),
                         ("x = 1\n", "must define run"),
                         ("def run(model, params) return 1", "Syntax error")):
            with self.assertRaises(BadRequest, msg=src) as cm:
                self.add(src, **IO)
            self.assertIn(why, str(cm.exception))
        with self.assertRaises(BadRequest):
            self.add(WIDTHS, inputs={"w": {"type": "furlongs"}}, outputs={})
        with self.assertRaises(Conflict):
            self.add(); self.add()                                            # names are unique
        self.assertEqual(len(SC.describe(self.p)["scripts"]), 1)             # the failures stored nothing


class Running(Base):
    def test_typed_inputs_outputs_and_units(self):
        sid = self.add()
        if not SANDBOX:
            self.x("script.approve", id=sid, version=1, sha256=SC.sha256(WIDTHS))
        rec = self.run_(sid, inputs={"width": {"value": 1000, "unit": "mm"}})
        self.assertEqual(rec["status"], "ok", rec)
        self.assertAlmostEqual(rec["outputs"]["clear"], 1.0 - 0.07)
        self.assertAlmostEqual(rec["outputs"]["area"], 2.1)
        self.assertEqual(rec["outputs"]["count"], 0)
        bad = self.run_(sid, inputs={"width": 5.0})
        self.assertEqual(bad["status"], "invalid_input")                      # above max
        self.assertEqual(self.run_(sid, inputs={"nope": 1})["status"], "invalid_input")

    def test_determinism_and_seed(self):
        src = "import random\ndef run(model, params):\n    return {'r': random.random()}\n"
        sid = self.add(src, inputs={}, outputs={"r": "number"})
        if not SANDBOX:
            self.x("script.approve", id=sid, version=1, sha256=SC.sha256(src))
        a, b, c = self.run_(sid, seed=7), self.run_(sid, seed=7), self.run_(sid, seed=8)
        self.assertEqual(a["result_sha256"], b["result_sha256"])
        self.assertNotEqual(a["result_sha256"], c["result_sha256"])
        self.assertEqual((a["seed"], a["revision"], a["sha256"]), (7, self.p.revision, SC.sha256(src)))

    def test_the_model_api_is_read_only_and_a_run_changes_nothing(self):
        fid = self.family()
        door = self.x("family.place", family=fid, level=self.level, point=[0, 0])["id"]
        src = ("def run(model, params):\n"
               "    rows = model.elements()\n"
               "    rows[0]['category'] = 'hacked'\n"
               "    rows.clear()\n"
               "    again = model.elements()\n"
               "    lv = model.levels(); lv[0]['elevation'] = 99\n"
               "    return {'n': len(again), 'first': again[0]['id'], 'elevation': model.levels()[0]['elevation'], 'has_bounds': 'bounds' in again[0]}\n")
        sid = self.add(src, inputs={}, outputs={"n": "integer", "first": "text", "elevation": "length", "has_bounds": "boolean"})
        if not SANDBOX:
            self.x("script.approve", id=sid, version=1, sha256=SC.sha256(src))
        before_rev, before_ids = self.p.revision, SC.snapshot(self.p)
        rec = self.run_(sid)
        self.assertEqual(rec["status"], "ok", rec)
        self.assertEqual((rec["outputs"]["n"], rec["outputs"]["first"], rec["outputs"]["elevation"]), (1, door, 0.0))
        self.assertEqual(self.p.revision, before_rev)                          # a run is not a commit
        self.assertEqual(SC.snapshot(self.p), before_ids)

    def test_invalid_outputs_are_refused_with_the_reason(self):
        for body, io, expect in (("return {'a': 'text'}", {"a": "number"}, "finite number"),
                                 ("return {'a': 1, 'b': 2}", {"a": "number"}, "undeclared"),
                                 ("return {}", {"a": "number"}, "missing"),
                                 ("return {'a': 5.0}", {"a": {"type": "number", "max": 1}}, "above its maximum"),
                                 ("return {'a': float('nan')}", {"a": "number"}, "NaN"),
                                 ("return {'a': 1.5}", {"a": "integer"}, "whole number"),
                                 ("return [1, 2]", {"a": "number"}, "dict"),
                                 ("return {'a': True}", {"a": "number"}, "finite number")):
            src = f"def run(model, params):\n    {body}\n"
            sid = self.add(src, name=body, inputs={}, outputs=io)
            if not SANDBOX:
                self.x("script.approve", id=sid, version=1, sha256=SC.sha256(src))
            rec = self.run_(sid)
            self.assertIn(rec["status"], ("invalid_output", "error"), (body, rec))
            self.assertIn(expect, rec["error"], (body, rec))

    def test_script_errors_are_reported_not_raised(self):
        src = "def run(model, params):\n    return {'a': 1 / 0}\n"
        sid = self.add(src, inputs={}, outputs={"a": "number"})
        if not SANDBOX:
            self.x("script.approve", id=sid, version=1, sha256=SC.sha256(src))
        rec = self.run_(sid)
        self.assertEqual(rec["status"], "error")
        self.assertIn("ZeroDivisionError", rec["error"])

    def test_untrusted_source_is_not_run_where_no_sandbox_exists(self):
        saved = dict(SC._isolation_cache)
        SC._isolation_cache.clear()
        SC._isolation_cache.update({"platform": "win32", "level": "process-isolated", "untrusted_execution": False, "mechanisms": [], "probe": None, "notes": []})
        try:
            sid = self.add()
            rec = self.run_(sid)
            self.assertEqual(rec["status"], "refused")
            self.assertIn("not been approved", rec["error"])
            self.x("script.approve", id=sid, version=1, sha256=SC.sha256(WIDTHS))
            ok = self.run_(sid)
            self.assertEqual((ok["status"], ok["isolation"]), ("ok", "process-isolated"))   # labelled for what it is
            self.x("script.update", id=sid, source=WIDTHS + "\n# changed\n")               # a new version is unapproved again
            self.assertEqual(self.run_(sid)["status"], "refused")
        finally:
            SC._isolation_cache.clear()
            SC._isolation_cache.update(saved)


class Applying(Base):
    SRC = "def run(model, params):\n    return {'width': params['w'] * 1.0}\n"

    def setUp(self):
        super().setUp()
        self.fid = self.family()
        self.sid = self.add(self.SRC, inputs={"w": {"type": "length", "default": 1.2}}, outputs={"width": {"type": "length", "min": 0.6, "max": 1.8}})
        if not SANDBOX:
            self.x("script.approve", id=self.sid, version=1, sha256=SC.sha256(self.SRC))

    def width_of_type(self):
        fam = [f for f in self.p.model.list_families()] if hasattr(self.p.model, "list_families") else None
        from applications.SPADRA import families as FM
        return {t["name"]: t["values"].get("width") for t in FM.describe(self.p, FM.family(self.p, self.fid))["types"]}["D-900"]

    def test_apply_is_one_undoable_transaction_and_provenance_is_kept(self):
        rec = self.run_(self.sid)
        self.assertEqual(self.width_of_type(), 900)                           # the preview changed nothing
        r = self.x("script.apply", run=rec["id"], targets=[{"output": "width", "family": self.fid, "type": "D-900", "parameter": "width"}])
        self.assertEqual(r["applied"], 1)
        self.assertEqual(self.width_of_type(), 1200)                          # SI metres -> the family's mm
        log = self.p.manifest["script_applications"][0]
        self.assertEqual((log["script"], log["version"], log["sha256"], log["result_sha256"]), (self.sid, 1, rec["sha256"], rec["result_sha256"]))
        self.p.undo()
        self.assertEqual(self.width_of_type(), 900)
        self.assertNotIn("script_applications", self.p.manifest) if not self.p.manifest.get("script_applications") else None
        self.assertEqual(self.p.manifest.get("script_applications", []), [])

    def test_a_run_cannot_be_applied_to_a_project_that_moved_on_or_twice(self):
        rec = self.run_(self.sid)
        target = [{"output": "width", "family": self.fid, "type": "D-900", "parameter": "width"}]
        self.x("family.type_define", id=self.fid, name="D-1000", values={"width": 1000})      # the project changes after the preview
        with self.assertRaises(Conflict):
            self.x("script.apply", run=rec["id"], targets=target)
        fresh = self.run_(self.sid)
        self.x("script.apply", run=fresh["id"], targets=target)
        with self.assertRaises(Conflict):                                      # applying moved the revision, so the same run cannot be applied again
            self.x("script.apply", run=fresh["id"], targets=target)

    def test_a_bad_target_changes_nothing(self):
        rec = self.run_(self.sid)
        rev = self.p.revision
        good = {"output": "width", "family": self.fid, "type": "D-900", "parameter": "width"}
        for bad in ({"output": "width", "family": self.fid, "type": "D-900", "parameter": "nope"},
                    {"output": "width", "family": self.fid, "type": "D-900", "parameter": "width"} | {"output": "other"}):
            with self.assertRaises(BadRequest):
                self.x("script.apply", run=rec["id"], targets=[good, bad])
        self.assertEqual((self.p.revision, self.width_of_type()), (rev, 900))
        with self.assertRaises(NotFound):
            self.x("script.apply", run="run-none", targets=[good])

    def test_a_value_outside_the_family_limits_is_refused_atomically(self):
        src = "def run(model, params):\n    return {'width': 5.0}\n"
        sid = self.add(src, name="too wide", inputs={}, outputs={"width": "length"})
        if not SANDBOX:
            self.x("script.approve", id=sid, version=1, sha256=SC.sha256(src))
        rec = self.run_(sid)
        self.assertEqual(rec["status"], "ok")
        rev = self.p.revision
        with self.assertRaises(BadRequest):                                    # the family's own max (1800 mm) still applies
            self.x("script.apply", run=rec["id"], targets=[{"output": "width", "family": self.fid, "type": "D-900", "parameter": "width"}])
        self.assertEqual((self.p.revision, self.width_of_type()), (rev, 900))


class WithoutResourceLimits(Base):
    """Windows has no ``resource`` module. A run there used to be refused outright ("the sandbox the run needs could not be applied"), approved or not, so no script
    ever ran. This runs the real runner with ``resource`` made unimportable (what Windows looks like to it) and checks that an approved script runs and says what was
    not applied."""

    def test_the_runner_runs_without_the_resource_module_and_applies_no_limits(self):
        import os
        import subprocess
        wrapper = Path(tempfile.mkdtemp()) / "no_resource.py"
        wrapper.write_text("import runpy, sys\nsys.modules['resource'] = None\nrunpy.run_path(sys.argv[1], run_name='__main__')\n", encoding="utf-8")
        request = {"source": "def run(model, params):\n    return {'a': params['x'] * 2}\n", "snapshot": {}, "params": {"x": 21}, "seed": 0,
                   "limits": {"cpu_seconds": 5, "memory_bytes": 10 ** 9}, "sandbox": False}
        done = subprocess.run([sys.executable, "-I", "-S", str(wrapper), str(SC.RUNNER)], input=json.dumps(request).encode(), capture_output=True, timeout=30,
                              env={"PYTHONHASHSEED": "0", **({"SYSTEMROOT": os.environ["SYSTEMROOT"]} if "SYSTEMROOT" in os.environ else {})})
        reply = json.loads(done.stdout.decode())
        self.assertEqual((reply["ok"], reply["result"], reply["limits"]), (True, {"a": 42}, []))

    def test_an_approved_script_runs_where_there_is_no_sandbox_and_an_unapproved_one_does_not(self):
        from unittest import mock
        no_sandbox = {"platform": "win32", "level": "process-isolated", "untrusted_execution": False, "mechanisms": ["separate process"], "probe": None, "notes": []}
        sid = self.x("script.add", name="Plain", source=WIDTHS, **IO)["id"]
        with mock.patch.object(SC, "isolation", return_value=no_sandbox):                        # what any machine without the OS sandbox reports
            refused = SC.run(self.p, {"script": sid, "inputs": {"width": {"value": 1000, "unit": "mm"}}})
            self.assertEqual(refused["status"], "refused")                                       # not approved: not run
            self.x("script.approve", id=sid, version=1, sha256=SC.sha256(WIDTHS))
            rec = SC.run(self.p, {"script": sid, "inputs": {"width": {"value": 1000, "unit": "mm"}}})
        self.assertEqual((rec["status"], rec["isolation"]), ("ok", "process-isolated"), rec)
        self.assertAlmostEqual(rec["outputs"]["clear"], 0.93)


@needs_sandbox
class Sandbox(Base):
    """Attacks go through the runner directly, *without* the static scan, so what is tested is the operating system's refusal."""

    PRELUDE = """
def run(model, params):
    out = {}
    for c in ().__class__.__base__.__subclasses__():
        if c.__name__ == '_wrap_close':
            g = c.__init__.__globals__
            break
    def attempt(name, fn):
        try:
            fn()
            out[name] = 'WORKED'
        except BaseException as e:
            out[name] = 'refused'
"""
    FILES = PRELUDE + """
    attempt('read', lambda: g['read'](g['open']('/etc/passwd', 0), 10))
    attempt('create', lambda: g['open']('/tmp/spadra_escape_marker', 65, 0o644))
    attempt('listdir', lambda: g['listdir']('/'))
    return out
"""
    PROCESSES = PRELUDE + """
    def system():
        if g['system']('true') != 0:
            raise OSError('did not run')
    attempt('system', system)
    attempt('fork', lambda: g['fork']())
    attempt('exec', lambda: g['execv']('/bin/true', ['true']))
    return out
"""

    def raw(self, source, *, timeout=10.0, sandbox=True, **limits):
        lim = {"cpu_seconds": 5, "memory_bytes": 512 * 1024 * 1024, **limits}
        return SC._invoke({"source": source, "snapshot": {"revision": 1, "unit": "mm", "levels": [], "elements": [], "families": []}, "params": {}, "seed": 0, "limits": lim, "sandbox": sandbox}, timeout)

    def test_isolation_report_is_measured_not_assumed(self):
        info = SC.isolation(refresh=True)
        self.assertEqual(info["level"], "os-sandboxed")
        self.assertTrue(info["probe"] and not any(info["probe"].values()), info)
        self.assertTrue(any(m.startswith("landlock") for m in info["mechanisms"]) and "seccomp-bpf" in info["mechanisms"])

    def test_a_script_that_escapes_the_builtins_still_cannot_use_the_files(self):
        control = self.raw(self.FILES, sandbox=False)["reply"]["result"]
        self.assertEqual(set(control.values()), {"WORKED"}, control)         # the attack is real: with no sandbox every step succeeds
        self.assertTrue(Path("/tmp/spadra_escape_marker").exists())
        Path("/tmp/spadra_escape_marker").unlink()
        got = self.raw(self.FILES)
        self.assertTrue(got["reply"]["ok"], got)
        self.assertEqual(set(got["reply"]["result"].values()), {"refused"}, got["reply"]["result"])
        self.assertFalse(Path("/tmp/spadra_escape_marker").exists())

    def test_a_script_that_escapes_the_builtins_cannot_start_processes(self):
        got = self.raw(self.PROCESSES)
        self.assertTrue(got["reply"]["ok"], got)
        self.assertEqual(set(got["reply"]["result"].values()), {"refused"}, got["reply"]["result"])

    def test_sockets_and_processes_are_refused_by_the_kernel(self):
        src = ("def run(model, params):\n"
               "    for c in ().__class__.__base__.__subclasses__():\n"
               "        if c.__name__ == '_wrap_close':\n"
               "            g = c.__init__.__globals__; break\n"
               "    import sys\n    return 1\n")
        got = self.raw(src)
        self.assertFalse(got["reply"]["ok"])                                    # 'sys' is not importable at all
        probe = SC.isolation()["probe"]
        self.assertEqual({k for k, v in probe.items() if v}, set())

    def test_infinite_loop_is_stopped(self):
        got = self.raw("def run(model, params):\n    while True:\n        pass\n", timeout=1.5, cpu_seconds=30)
        self.assertTrue(got["timed_out"])
        self.assertLess(got["duration_s"], 6)

    def test_cpu_limit_stops_a_loop_before_the_timeout(self):
        got = self.raw("def run(model, params):\n    while True:\n        pass\n", timeout=20, cpu_seconds=1)
        self.assertFalse(got["timed_out"])
        self.assertIsNone(got["reply"])
        self.assertLess(got["duration_s"], 10)

    def test_memory_bomb_is_contained(self):
        got = self.raw("def run(model, params):\n    x = [0] * (10 ** 10)\n    return {}\n", memory_bytes=256 * 1024 * 1024)
        self.assertTrue(got["reply"] is None or not got["reply"]["ok"])
        self.assertIn("MemoryError", json.dumps(got["reply"]) if got["reply"] else "MemoryError")

    def test_oversized_output_is_cut_off(self):
        got = self.raw("def run(model, params):\n    return {'a': 'x' * (3 * 10 ** 6)}\n")
        self.assertTrue(got["output_too_large"] or got["reply"] is None or not got["reply"]["ok"])

    def test_through_the_api_a_hostile_script_never_reaches_the_runner(self):
        for src in ("import socket\ndef run(model, params):\n    return {}\n", "import subprocess\ndef run(model, params):\n    return {}\n"):
            with self.assertRaises(BadRequest):
                self.add(src, name=src[:20], inputs={}, outputs={"a": "number"})

    def test_a_script_cannot_reach_the_project_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "secret.txt"
            secret.write_text("TOP-SECRET")
            src = ("def run(model, params):\n"
                   "    for c in ().__class__.__base__.__subclasses__():\n"
                   "        if c.__name__ == '_wrap_close':\n"
                   "            g = c.__init__.__globals__; break\n"
                   f"    fd = g['open']({str(secret)!r}, 0)\n"
                   "    return {'data': g['read'](fd, 20).decode()}\n")
            got = self.raw(src)
        self.assertFalse(got["reply"]["ok"])
        self.assertNotIn("TOP-SECRET", json.dumps(got["reply"]))


# ----------------------------------------------------------------------------------------------------
# script records
# Scripts as replayable, permissioned computations (report 6.6, P1-02): every run record carries the hashes of its source, inputs, model snapshot and
# environment; a script reads only what its version declared; a run bound to a revision refuses a model that has moved; and a replay either reproduces the
# recorded result hash or says exactly why it could not be compared.
COUNT = """
def run(model, params):
    return {"n": len(model.elements()), "unit": model.unit, "frame": model.frame['coordinates']}
"""
COUNT_IO = dict(inputs={}, outputs={"n": "integer", "unit": "text", "frame": "text"})


class Records(Base):
    def approved(self, source=WIDTHS, name="Door check", io=IO, **extra):
        sid = self.x("script.add", name=name, source=source, **io, **extra)["id"]
        if not SANDBOX:
            self.x("script.approve", id=sid, version=1, sha256=SC.sha256(source))
        return sid

    def test_a_run_record_carries_source_input_snapshot_and_environment_hashes(self) -> None:
        sid = self.approved()
        rec = self.run_(sid, inputs={"width": 1.0}, seed=7)
        self.assertEqual(rec["status"], "ok", rec)
        self.assertEqual(rec["schema"], SC.RUN_SCHEMA)
        self.assertEqual(rec["sha256"], SC.sha256(WIDTHS))
        self.assertEqual(rec["inputs_sha256"], hashlib.sha256(SC.canonical(rec["inputs"]).encode()).hexdigest())
        self.assertEqual(rec["snapshot_sha256"], SC.snapshot_sha256(SC.snapshot(self.p)))
        self.assertEqual(rec["environment_sha256"], hashlib.sha256(SC.canonical(rec["environment"]).encode()).hexdigest())
        for key in ("interpreter", "python", "system", "runner_sha256", "api", "hash_seed", "locale", "clock", "random"):
            self.assertIn(key, rec["environment"])
        self.assertEqual((rec["seed"], rec["revision"], rec["reads"]), (7, self.p.revision, list(SC.READ_SCOPES)))
        self.assertIn("timeout_s", rec["limits"])

    def test_the_snapshot_hash_ignores_the_revision_counter_but_not_the_content(self) -> None:
        before_hash, before_revision = SC.snapshot_sha256(SC.snapshot(self.p)), self.p.revision
        fid = self.family()
        self.x("family.place", family=fid, level=self.level, point=[0, 0])
        self.assertNotEqual(SC.snapshot_sha256(SC.snapshot(self.p)), before_hash)               # content changed
        self.p.undo(), self.p.undo(), self.p.undo()
        self.assertGreater(self.p.revision, before_revision)                                    # the counter only moves forward...
        self.assertEqual(SC.snapshot_sha256(SC.snapshot(self.p)), before_hash)                  # ...and the content is what it was

    def test_replay_reproduces_the_result_hash_when_nothing_changed(self) -> None:
        sid = self.approved()
        rec = self.run_(sid, inputs={"width": 1.2, "frame": 0.05}, seed=3)
        out = SC.replay(self.p, {"run": rec["id"]})
        self.assertEqual((out["status"], out["reproduced"], out["environment_changed"]), ("reproduced", True, []), out)
        self.assertEqual(out["replay_result_sha256"], rec["result_sha256"])

    def test_replay_reproduces_after_the_revision_moved_but_the_content_did_not_and_refuses_when_it_did(self) -> None:
        sid = self.approved(COUNT, "Count", COUNT_IO)
        fid = self.family()
        rec = self.run_(sid)
        self.x("family.type_define", id=fid, name="D-1000", values={"width": 1000})            # the family list the script may read changes with it
        moved = SC.replay(self.p, {"run": rec["id"]})
        self.assertEqual((moved["status"], moved["reproduced"]), ("snapshot_changed", None), moved)
        self.assertNotIn("replay", moved)                                                       # nothing was run
        self.p.undo()                                                                           # same content, later revision
        again = SC.replay(self.p, {"run": rec["id"]})
        self.assertEqual(again["status"], "reproduced", again)                                  # same content again: a fair comparison, and the hash matches

    def test_a_replay_names_an_environment_that_changed_and_a_changed_result(self) -> None:
        sid = self.approved()
        rec = self.run_(sid, inputs={"width": 1.0})
        rec["environment"] = {**rec["environment"], "python": "0.0.0-recorded-elsewhere"}
        self.assertEqual(SC.replay(self.p, {"run": rec["id"]})["environment_changed"], ["python"])
        rec["result_sha256"] = "0" * 64                                                         # as if the earlier result had been different
        self.assertEqual(SC.replay(self.p, {"run": rec["id"]})["status"], "different")

    def test_only_a_finished_recorded_run_can_be_replayed(self) -> None:
        sid = self.approved()
        bad = self.run_(sid, inputs={"width": 99})
        self.assertEqual(bad["status"], "invalid_input")
        with self.assertRaises(BadRequest):
            SC.replay(self.p, {"run": bad["id"]})
        with self.assertRaises(NotFound):
            SC.replay(self.p, {"run": "run-nope"})


class Permissions(Base):
    def run_with(self, reads, source):
        self.count = getattr(self, "count", 0) + 1
        sid = self.x("script.add", name=f"Reader {self.count}", source=source, inputs={}, outputs={"n": "integer"}, **({"reads": reads} if reads is not None else {}))["id"]
        if not SANDBOX:
            self.x("script.approve", id=sid, version=1, sha256=SC.sha256(source))
        return self.run_(sid)

    def setUp(self) -> None:
        super().setUp()
        fid = self.family()
        self.x("family.place", family=fid, level=self.level, point=[0, 0])

    def test_a_script_that_declared_nothing_extra_reads_everything_as_before(self) -> None:
        rec = self.run_with(None, "def run(model, params):\n    return {'n': len(model.elements()) + len(model.levels()) + len(model.families())}\n")
        self.assertEqual(rec["status"], "ok", rec)
        self.assertEqual(rec["reads"], list(SC.READ_SCOPES))

    def test_reading_what_was_not_declared_is_refused_inside_the_run(self) -> None:
        for reads, call, scope in (([], "model.elements()", "elements"), (["elements"], "model.levels()", "levels"), (["levels", "elements"], "model.families()", "families"),
                                   (["levels"], "model.element('x')", "elements")):
            with self.subTest(reads=reads, call=call):
                rec = self.run_with(reads, f"def run(model, params):\n    return {{'n': len({call})}}\n")
                self.assertEqual(rec["status"], "error", rec)
                self.assertIn(f"read access to '{scope}'", rec["error"])

    def test_bounds_are_a_separate_permission_and_absent_without_it(self) -> None:
        src = "def run(model, params):\n    return {'n': sum(1 for e in model.elements() if 'bounds' in e)}\n"
        with_bounds = self.run_with(["elements", "bounds"], src)
        without = self.run_with(["elements"], src)
        self.assertEqual((with_bounds["status"], without["status"], without["outputs"]["n"]), ("ok", "ok", 0), (with_bounds, without))
        self.assertGreaterEqual(with_bounds["outputs"]["n"], 0)

    def test_the_snapshot_given_to_the_script_contains_only_what_was_granted(self) -> None:
        snap = SC.snapshot(self.p, ["levels"])
        self.assertEqual((snap["granted"], snap["elements"], snap["families"]), (["levels"], [], []))
        self.assertTrue(snap["levels"])
        self.assertEqual((snap["unit"], snap["frame"]["length"], snap["frame"]["angle"]), (self.p.manifest["unit"], "m", "rad"))

    def test_bad_permission_declarations_are_refused(self) -> None:
        for bad in ("elements", ["elements", "elements"], ["write"], [1], {"elements": True}):
            with self.subTest(reads=bad), self.assertRaises(BadRequest):
                self.x("script.add", name=f"Bad {bad}", source="def run(model, params):\n    return {'n': 1}\n", inputs={}, outputs={"n": "integer"}, reads=bad)

    def test_a_new_version_keeps_the_permissions_unless_it_changes_them(self) -> None:
        sid = self.x("script.add", name="Perm", source="def run(model, params):\n    return {'n': 1}\n", inputs={}, outputs={"n": "integer"}, reads=["levels"])["id"]
        self.x("script.update", id=sid, source="def run(model, params):\n    return {'n': 2}\n")
        self.assertEqual(SC.version_of(SC.script(self.p, sid))["reads"], ["levels"])
        self.x("script.update", id=sid, reads=["levels", "elements"])
        self.assertEqual(SC.version_of(SC.script(self.p, sid))["reads"], ["levels", "elements"])


class RevisionGuard(Base):
    def test_a_run_bound_to_a_revision_refuses_a_model_that_moved(self) -> None:
        source = "def run(model, params):\n    return {'n': model.revision}\n"
        sid = self.x("script.add", name="Rev", source=source, inputs={}, outputs={"n": "integer"})["id"]
        if not SANDBOX:
            self.x("script.approve", id=sid, version=1, sha256=SC.sha256(source))
        ok = self.run_(sid, expected_revision=self.p.revision)
        self.assertEqual((ok["status"], ok["outputs"]["n"]), ("ok", self.p.revision))
        stale_for = self.p.revision
        self.x("family.define", name="X", shape="box", parameters={"width": {"default": 500}, "depth": {"default": 500}, "height": {"default": 500}})
        stale = self.run_(sid, expected_revision=stale_for)
        self.assertEqual(stale["status"], "stale", stale)
        self.assertNotIn("outputs", stale)


if __name__ == "__main__":
    unittest.main()
