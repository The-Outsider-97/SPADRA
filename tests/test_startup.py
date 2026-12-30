"""Start-up: the environment check, the client build, the launch options, and requirements.txt agreeing with what the check looks for."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from .. import startup as ST
from ..utils.spadra_errors import StartupError

APP = Path(__file__).resolve().parents[1]
CHECKOUT = Path(__file__).parents[3]                  # the folder `python -m applications.SPADRA` is run from (not resolved: the test tree links in)


def run_spadra(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "SLAI_ROOT"}
    return subprocess.run([sys.executable, "-m", "applications.SPADRA", *args], cwd=CHECKOUT, capture_output=True, text=True, timeout=timeout, env=env)


class PythonCheck(unittest.TestCase):
    def root_declaring(self, spec: str) -> Path:
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / "pyproject.toml").write_text(f'[project]\nrequires-python = "{spec}"\n')
        return Path(tmp.name)

    def test_python_check(self) -> None:
        with self.subTest("inside the declared range is ok"):
            self.assertEqual(ST.check_python(self.root_declaring(">=3.10,<3.13"), (3, 11, 4)).status, "ok")
        with self.subTest("newer than the range only warns"):
            f = ST.check_python(self.root_declaring(">=3.10,<3.13"), (3, 13, 1))
            self.assertEqual(f.status, "warn"); self.assertIn("newer", f.detail)
        with self.subTest("without a declared range ten is the floor"):
            self.assertEqual(ST.check_python(None, (3, 10, 0)).status, "ok")
            self.assertEqual(ST.check_python(None, (3, 8, 0)).status, "error")
        with self.subTest("it reports the interpreter it ran on and never looks for another"):
            self.assertIn(sys.executable, ST.check_python(None).detail)
            source = (APP / "startup.py").read_text(encoding="utf-8")
            self.assertNotIn("venv.create", source); self.assertNotIn("os.execv", source); self.assertNotIn("pip\", \"install", source)

    def test_older_than_the_range_stops_start_up_and_names_the_fix(self) -> None:
        f = ST.check_python(self.root_declaring(">=3.10,<3.13"), (3, 9, 18))
        self.assertEqual(f.status, "error")
        self.assertIn("3.9.18", f.detail); self.assertIn(">=3.10,<3.13", f.detail); self.assertIn("SLAI environment", f.fix)


class Dependencies(unittest.TestCase):
    def check(self, installed: str | None, importable: bool, *, required: bool, minimum: str = "6.0"):
        return ST.check_dependency("PyYAML", "yaml", minimum, "the configuration repository", required=required,
                                   installed=lambda _: installed, importable=lambda _: importable)

    def test_dependencies(self) -> None:
        with self.subTest("missing required blocks with the install command"):
            f = self.check(None, False, required=True)
            self.assertEqual(f.status, "error"); self.assertIn("pip install -r", f.fix); self.assertIn("requirements.txt", f.fix)
        with self.subTest("missing optional only warns and says what still works"):
            f = self.check(None, False, required=False)
            self.assertEqual(f.status, "warn"); self.assertIn("still starts", f.fix)
        with self.subTest("distribution without an importable module is missing"):
            self.assertEqual(self.check("6.0.3", False, required=True).status, "error")
        with self.subTest("old version is flagged with the upgrade command"):
            f = self.check("5.4.1", True, required=True)
            self.assertEqual(f.status, "error"); self.assertIn("--upgrade", f.fix)
        with self.subTest("current version is ok"):
            self.assertEqual(self.check("6.0.3", True, required=True).status, "ok")
        with self.subTest("version comparison is numeric not textual"):
            self.assertEqual(self.check("10.0", True, required=True, minimum="9.0").status, "ok")


class Client(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name) / "App"
        (self.app / "src" / "client").mkdir(parents=True)
        (self.app / "src" / "client" / "main.ts").write_text("export {};")
        (self.app / "tsconfig.build.json").write_text("{}")
        self.dist = self.app / "dist"

    def build(self, record: bool = True) -> None:
        """A build as the build script leaves it: the compiled module, index.html and (unless ``record`` is False, an older script) the record of the sources."""
        (self.dist / "js" / "App" / "src" / "client").mkdir(parents=True, exist_ok=True)
        (self.dist / "js" / "App" / "src" / "client" / "main.js").write_text("export {};")
        (self.dist / "index.html").write_text("<!doctype html>")
        if record:
            (self.dist / ST.BUILD_RECORD).write_text(json.dumps({"format": 1, "files": ST.client_inputs(self.app)}))
        past = time.time() + 5
        os.utime(self.dist / "index.html", (past, past))

    def test_not_built_is_an_error_naming_the_command(self) -> None:
        f = ST.check_client(self.app, self.dist)
        self.assertEqual(f.status, "error"); self.assertIn("npm run build", f.fix)

    def test_a_fresh_build_is_ok_whatever_the_file_times_say(self) -> None:
        self.build()
        self.assertEqual(ST.check_client(self.app, self.dist).status, "ok")
        later = time.time() + 7200                                   # sources unpacked from an archive made on a machine whose clock runs ahead
        os.utime(self.app / "src" / "client" / "main.ts", (later, later))
        os.utime(self.app / "tsconfig.build.json", (later, later))
        self.assertEqual(ST.check_client(self.app, self.dist).status, "ok")

    def test_an_edit_after_the_build_is_found_by_content_and_named(self) -> None:
        self.build()
        (self.app / "src" / "client" / "main.ts").write_text("export const x = 1;")
        f = ST.check_client(self.app, self.dist)
        self.assertEqual(f.status, "warn"); self.assertIn("src/client/main.ts", f.detail)
        (self.app / "src" / "client" / "main.ts").write_text("export {};")             # put back: the content matches the build again
        self.assertEqual(ST.check_client(self.app, self.dist).status, "ok")

    def test_added_and_removed_sources_count_as_changes(self) -> None:
        self.build()
        (self.app / "src" / "client" / "extra.ts").write_text("export {};")
        self.assertEqual(ST.client_changes(self.app, self.dist), ["App/src/client/extra.ts"])
        (self.app / "src" / "client" / "extra.ts").unlink(); (self.app / "src" / "client" / "main.ts").unlink()
        self.assertEqual(ST.client_changes(self.app, self.dist), ["App/src/client/main.ts"])

    def test_compiled_output_that_is_missing_makes_the_build_incomplete(self) -> None:
        self.build()
        (self.dist / "js" / "App" / "src" / "client" / "main.js").unlink()
        f = ST.check_client(self.app, self.dist)
        self.assertEqual(f.status, "error"); self.assertIn("main.js", f.detail)

    def test_a_build_without_a_record_falls_back_to_file_times(self) -> None:
        self.build(record=False)
        self.assertEqual(ST.check_client(self.app, self.dist).status, "ok")
        later = time.time() + 60
        os.utime(self.app / "src" / "client" / "main.ts", (later, later))
        f = ST.check_client(self.app, self.dist)
        self.assertEqual(f.status, "warn"); self.assertIn("no record", f.detail)

    def test_a_dist_without_its_scripts_is_not_a_build(self) -> None:
        self.dist.mkdir(); (self.dist / "index.html").write_text("x")
        self.assertEqual(ST.check_client(self.app, self.dist).status, "error")

    def test_the_build_script_and_the_check_agree_on_the_record(self) -> None:
        """The real build script's record, made on this tree, is exactly what the check computes (the two are written separately, in JavaScript and Python)."""
        here = Path(ST.__file__).resolve().parent
        record = here / "dist" / ST.BUILD_RECORD
        if not record.is_file():
            self.skipTest("the client has not been built here")
        self.assertEqual(ST.client_changes(here, here / "dist"), [], "the built client does not match the sources it was built from; run npm run build")


class Build(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name)

    def test_without_node_it_says_so(self) -> None:
        with mock.patch.object(ST, "npm_command", return_value=None):
            with self.assertRaises(StartupError) as caught:
                ST.build_client(self.app)
        self.assertIn("Node.js", caught.exception.message)

    def test_without_installed_tools_it_asks_for_npm_install(self) -> None:
        with mock.patch.object(ST, "npm_command", return_value="npm"):
            with self.assertRaises(StartupError) as caught:
                ST.build_client(self.app)
        self.assertIn("npm install", caught.exception.hint)

    def test_it_runs_npm_run_build_in_the_application_folder(self) -> None:
        (self.app / "node_modules").mkdir()
        calls = []
        def fake(cmd, **kw):
            calls.append((cmd, kw["cwd"])); return SimpleNamespace(returncode=0, stdout="", stderr="")
        with mock.patch.object(ST, "npm_command", return_value="npm.cmd"):
            ST.build_client(self.app, run=fake)
        self.assertEqual(calls, [(["npm.cmd", "run", "build"], self.app)])

    def test_a_failed_build_raises_with_the_end_of_its_output(self) -> None:
        (self.app / "node_modules").mkdir()
        out = "\n".join(f"line {i}" for i in range(100)) + "\nerror TS2322: Type 'x' is not assignable"
        with mock.patch.object(ST, "npm_command", return_value="npm"):
            with self.assertRaises(StartupError) as caught:
                ST.build_client(self.app, run=lambda *a, **k: SimpleNamespace(returncode=2, stdout=out, stderr=""))
        self.assertIn("TS2322", caught.exception.details["output"]); self.assertNotIn("line 10\n", caught.exception.details["output"])
        self.assertEqual(caught.exception.details["exit"], 2)

    def test_npm_command_is_the_cmd_script_on_windows(self) -> None:
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(ST.shutil, "which", side_effect=lambda n: n):
            self.assertEqual(ST.npm_command(), "npm.cmd")


class CommitAdapters(unittest.TestCase):
    def test_present_adapters_are_ok(self) -> None:
        with mock.patch("applications.tools.commit_host.planning_types", return_value=object()):
            self.assertEqual(ST.check_commit_adapters().status, "ok")

    def test_absent_adapters_only_warn_and_say_what_is_refused(self) -> None:
        from applications.tools.errors import DependencyMissing
        with mock.patch("applications.tools.commit_host.planning_types", side_effect=DependencyMissing("missing", details={"import_error": "No module named 'x'"})):
            found = ST.check_commit_adapters()
        self.assertEqual(found.status, "warn")                                  # SPADRA starts; only approving a proposal is refused
        self.assertIn("approving assistant proposals will be refused", found.detail)
        self.assertIn("No module named 'x'", found.fix)


class OtherAgents(unittest.TestCase):
    def test_the_agents_spadra_does_not_use_are_reported_from_what_imports_on_this_computer(self):
        from .. import agent_hub as AH
        seen = {"planning": {"importable": True, "error": None}, "reasoning": {"importable": True, "error": None}}
        gone = {"importable": False, "error": "ModuleNotFoundError: No module named 'torch'"}
        with mock.patch.object(AH.HUB, "probe", side_effect=lambda key: seen.get(key, gone)):
            finding = ST.check_other_agents()
        self.assertEqual(finding.status, "ok")                                  # informational: an agent SPADRA does not use never blocks or warns
        self.assertIn("import here: Planning, Reasoning.", finding.detail)
        self.assertEqual(finding.detail.count("ModuleNotFoundError: No module named 'torch'"), 1)      # the same error for many agents is said once
        self.assertIn("Language", finding.detail.split("Do not import here:")[1])
        for used in ("STEM", "Spatial", "Simulation", "Optimization", "Animation", "Observability"):
            self.assertNotIn(used, finding.detail)                              # the agents SPADRA uses are reported by their own lines

    def test_it_is_part_of_the_check_and_not_of_a_normal_start(self):
        with mock.patch.object(ST, "check_other_agents", return_value=ST.Finding("Other SLAI agents (SPADRA does not use them)", "ok", "import here: none")) as other, \
                mock.patch.object(ST, "check_agents", return_value=[]):
            names = [f.name for f in ST.check_environment(CHECKOUT, APP / "dist", agents=True)]
            self.assertIn("Other SLAI agents (SPADRA does not use them)", names)
            other.reset_mock()
            ST.check_environment(CHECKOUT, APP / "dist", agents=False)
            other.assert_not_called()


class Report(unittest.TestCase):
    def test_report(self) -> None:
        with self.subTest("render counts problems and shows fixes only where needed"):
            text = ST.render([ST.Finding("A", "ok", "fine", "never shown"), ST.Finding("B", "warn", "meh", "do x"), ST.Finding("C", "error", "bad", "do y")])
            self.assertIn("Cannot start: 1 blocking problem(s), 1 warning(s).", text)
            self.assertIn("-> do x", text); self.assertIn("-> do y", text); self.assertNotIn("never shown", text)
        with self.subTest("ready when nothing blocks"):
            self.assertTrue(ST.render([ST.Finding("A", "warn", "meh")]).endswith("Ready: 0 blocking problem(s), 1 warning(s)."))


class Requirements(unittest.TestCase):
    def test_requirements(self) -> None:
        with self.subTest("requirements file lists exactly what the check looks for"):
            listed = {}
            for line in (APP / "requirements.txt").read_text(encoding="utf-8").splitlines():
                m = re.match(r"^([A-Za-z][\w.-]*)\s*>=\s*([\d.]+)", line)
                if m:
                    listed[m.group(1).lower()] = m.group(2)
            checked = {name.lower(): minimum for name, _, minimum, _ in ST.REQUIRED + ST.OPTIONAL}
            self.assertEqual(listed, checked)
        with self.subTest("npm scripts follow the shared build convention"):
            scripts = json.loads((APP / "package.json").read_text(encoding="utf-8"))["scripts"]
            self.assertEqual(scripts["build"], "node ../tools/build/build-static.mjs")
            self.assertEqual(scripts["start"], "python -m applications.SPADRA")
            for name in ("start:dev", "check", "package", "typecheck", "test", "test:py", "test:e2e", "test:all"):
                self.assertIn(name, scripts)

    def test_every_third_party_module_the_application_imports_is_declared(self) -> None:
        declared = {module for _, module, _, _ in ST.REQUIRED + ST.OPTIONAL}
        # Build scripts may also use what requirements-build.txt lists; nothing that runs with SPADRA may.
        build_listed = {m.group(1).lower() for m in re.finditer(r"^([A-Za-z][\w.-]*)\s*>=", (APP / "requirements-build.txt").read_text(encoding="utf-8"), re.M)}
        build_modules = {"pyinstaller": "PyInstaller", "pillow": "PIL"}
        self.assertEqual(build_listed, set(build_modules))
        tools = APP.parent / "tools"
        build_dirs = {tools / "build", tools / "packager"}                          # the launcher builder and the shared packager: both run only on the computer that builds
        packager_boot = {"slai_boot"}                                               # not a library: the packager copies its own entry.py under this name before it is imported
        stdlib = set(sys.stdlib_module_names)
        undeclared = set()
        for path in list(APP.glob("*.py")) + list((APP / "utils").glob("*.py")) + list((APP.parent / "tools").rglob("*.py")):
            if "tests" in path.parts:
                continue
            building = bool(build_dirs.intersection(path.parents))
            allowed = declared | (set(build_modules.values()) if building else set()) | (packager_boot if tools / "packager" in path.parents else set())
            for m in re.finditer(r"^\s*(?:import|from)\s+([A-Za-z_]\w*)", path.read_text(encoding="utf-8"), re.M):
                name = m.group(1)
                if name not in stdlib and name not in {"applications", "src", "logs", "checkpointing", "tools"} and name not in allowed:
                    undeclared.add((path.name, name))
            if not building and path.name != "package_app.py":                      # the packager's own command line; nothing SPADRA starts with may reach the packager
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"(?m)^\s*(?:from|import)\s+[\w.]*\bpackager\b", path.name)
        self.assertEqual(undeclared, set(), "imported but not in requirements.txt / the dependency check (or requirements-build.txt for build scripts)")


class Launch(unittest.TestCase):
    """The real command from the SLAI root, as a person would run it."""

    def test_launch(self) -> None:
        with self.subTest("check reports ready here"):
            done = run_spadra("--check")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("Ready: 0 blocking problem(s)", done.stdout); self.assertIn("Agent: STEM Agent", done.stdout)
        with self.subTest("check fails with the fix when the client is not built"):
            with tempfile.TemporaryDirectory() as empty:
                done = run_spadra("--check", "--client-dir", empty)
            self.assertEqual(done.returncode, 1)
            self.assertIn("Cannot start", done.stdout); self.assertIn("npm run build", done.stdout)
        with self.subTest("production start refuses a missing client with a message and does not serve"):
            with tempfile.TemporaryDirectory() as empty:
                done = run_spadra("--no-browser", "--port", "0", "--client-dir", empty, timeout=30)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn("Web client", done.stderr); self.assertIn("npm run build", done.stderr)
        with self.subTest("check build and dev exclude each other"):
            self.assertEqual(run_spadra("--check", "--dev").returncode, 2)

    def test_a_failed_dev_build_says_why_and_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            with mock.patch.dict(os.environ, {"PATH": empty}):
                done = run_spadra("--build")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertTrue("Node.js" in done.stderr or "npm install" in done.stderr, done.stderr)


if __name__ == "__main__":
    unittest.main()
