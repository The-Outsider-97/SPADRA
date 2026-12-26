"""SPADRA as a program: started, used, stopped and started again on the same data, with every agent and with none. Real processes, real HTTP, no stand-ins."""
from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path

from applications.SPADRA.project import Project
from applications.SPADRA.tests.harness import Api

ROOT = Path(__file__).resolve().parents[3]
#: Runs SPADRA in a process where importing any of the named packages fails exactly as it does on a computer that does not have them.
WITHOUT = '''
import sys
blocked = tuple({blocked!r})
class Without:
    def __init__(self, finder):
        self._finder = finder
    def __getattr__(self, name):
        return getattr(self._finder, name)
    def find_spec(self, name, path=None, target=None):
        if name in blocked or name.startswith(tuple(b + "." for b in blocked)):
            return None
        return self._finder.find_spec(name, path, target)
sys.meta_path[:] = [Without(f) for f in sys.meta_path]
from applications.SPADRA.app import main
raise SystemExit(main(sys.argv[1:]))
'''


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Program:
    def __init__(self, data: Path, blocked: tuple[str, ...] = ()) -> None:
        start = ["-c", WITHOUT.format(blocked=list(blocked))] if blocked else ["-m", "applications.SPADRA"]
        flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        self.process = subprocess.Popen([sys.executable, *start, "--no-browser", "--port", str(free_port()), "--data-dir", str(data)], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}, **flags)
        self.out, self.url = "", ""
        ready = threading.Event()

        def read() -> None:
            for line in self.process.stdout:
                self.out += line
                found = re.search(r"Open\s*:\s*(http\S+)", line)
                if found:
                    self.url = found.group(1)
                    ready.set()
            ready.set()
        threading.Thread(target=read, daemon=True).start()
        if not ready.wait(60) or not self.url:
            self.process.kill()
            raise AssertionError("SPADRA did not start:\n" + self.out)
        parts = urllib.parse.urlsplit(self.url)
        self.api = Api(parts.port, signed_in=False)
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", parts.port)
        conn.request("GET", f"/?{parts.query}")
        reply = conn.getresponse()
        reply.read()
        self.api.cookie = reply.getheader("Set-Cookie", "").split(";")[0]
        conn.close()

    def stop(self) -> int:
        self.process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
        return self.process.wait(30)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name) / "data"

    def start(self, blocked=()):
        program = Program(self.data, blocked)
        self.addCleanup(lambda: (program.process.kill() if program.process.poll() is None else None, program.process.wait(30), program.process.stdout.close()))
        return program

    def draw(self, api, name):
        """Ordinary CAD work: a project, a wall with a door, a dimensioned drawing, undo, save."""
        api.post("/api/project/new", {"name": name, "persist": True})
        level = api.get("/api/project/tree")["levels"][0]["id"]
        cmd = lambda op, params: api.post("/api/command", {"op": op, "params": params})["result"]                            # noqa: E731
        wall = cmd("model.add_wall", {"start": [0, 0], "end": [6000, 0], "level": level, "thickness": 200, "height": 3.0})["id"]
        cmd("model.add_door", {"wall": wall, "offset": 2.0})
        cmd("model.set_property", {"id": wall, "key": "height", "value": 3.4})
        api.post("/api/undo")
        self.assertTrue(api.get("/api/check")["ok"])
        return api.post("/api/project/save")["path"]

    def test_it_starts_works_stops_cleanly_and_continues_where_it_was(self):
        first = self.start()
        capabilities = first.api.get("/api/bootstrap")["capabilities"]
        for name in ("animation", "engineering", "simulation", "optimization", "spatial", "history"):
            self.assertTrue(capabilities[name], f"{name} is there with SLAI installed")
        path = self.draw(first.api, "Lifecycle")
        first.api.post("/api/command", {"op": "project.set", "params": {"description": "not saved"}})
        self.assertIsNotNone(first.api.post("/api/project/autosave")["autosaved"])
        started = time.monotonic()
        first.stop()
        self.assertLess(time.monotonic() - started, 20)
        self.assertNotIn("Traceback", first.out)
        self.assertFalse(Path(path, ".saving").exists())
        second = self.start()
        [copy] = second.api.get("/api/project/autosaves")["autosaves"]
        self.assertEqual((copy["name"], copy["in_use"]), ("Lifecycle", False), "the unsaved work is there, and nobody is said to be using it")
        reopened = second.api.post("/api/project/open", {"path": path})
        self.assertEqual((reopened["name"], reopened["warnings"]), ("Lifecycle", []))
        self.assertEqual(second.api.get("/api/bootstrap")["recent"][0]["name"], "Lifecycle")
        second.stop()
        self.assertNotIn("Traceback", second.out)

    def test_without_any_agent_the_drawing_office_still_works_and_says_what_is_missing(self):
        program = self.start(("src.agents",))
        capabilities = program.api.get("/api/bootstrap")["capabilities"]
        for name in ("engineering", "simulation", "optimization", "spatial"):
            self.assertFalse(capabilities[name], f"{name} is not claimed")
        for name in ("drawing2d", "model3d", "walls", "sections"):
            self.assertTrue(capabilities[name])
        path = self.draw(program.api, "No agents")
        self.assertFalse(program.api.get("/api/communication")["enabled"])
        status, body = program.api.call("GET", "/api/agents")
        self.assertEqual(status, 200)
        status, body = program.api.call("POST", "/api/simulation/beam", {"id": "x"})
        self.assertIn(status, range(400, 600))
        self.assertNotIn("Traceback", str(body))
        program.stop()
        self.assertNotIn("Traceback", program.out)
        project = Project.open(path)
        self.assertEqual((project.name, project.warnings), ("No agents", []))

    def test_without_communication_or_its_cryptography_nothing_else_changes(self):
        program = self.start(("src.communication", "cryptography"))
        self.draw(program.api, "No communication")
        report = program.api.get("/api/communication")
        self.assertFalse(report["enabled"])
        self.assertTrue(any("cannot be imported" in m for m in report["missing"]), report)
        program.stop()

    def test_without_the_optional_libraries_a_project_is_still_drawn_saved_and_opened(self):
        program = self.start(("portalocker", "fontTools", "uharfbuzz", "cv2", "skimage", "pytesseract", "pdfplumber", "openpyxl", "ezdxf", "ifcopenshell"))
        path = self.draw(program.api, "Minimal")
        program.api.post("/api/command", {"op": "project.set", "params": {"description": "again"}})
        self.assertIsNotNone(program.api.post("/api/project/autosave")["autosaved"])
        program.api.post("/api/project/save")
        program.stop()
        self.assertEqual(Project.open(path).manifest["description"], "again")


if __name__ == "__main__":
    unittest.main()
