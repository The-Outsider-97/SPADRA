"""SPADRA under a running SLAI Communication host: the launcher starts it, and every agent task is recorded exactly once.

The host, journal and Governance core are real (SLAI's own host test case builds them); only the agent is a stand-in.
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

SLAI = Path(__file__).resolve().parents[3]
# "tests" has to mean SLAI's package. Run from SPADRA's folder (npm run test:py), SPADRA's own tests folder has that name and is found first.
sys.path.insert(0, str(SLAI))
try:
    from tests.test_communication_host import UNAVAILABLE, HostCase
except ImportError as exc:                                    # no SLAI checkout: nothing to test against
    UNAVAILABLE, HostCase = f"SLAI is not importable here: {exc.name}", unittest.TestCase
finally:
    sys.path.remove(str(SLAI))

from applications.SPADRA.agent_hub import HUB, invoke_task
from applications.SPADRA.app import start_communication


class _Agent:
    name = "STEMAgent"

    def __init__(self):
        self.tasks = []

    def perform_task(self, request):
        self.tasks.append(request)
        return {"status": "success", "result": 1}


class OffTests(unittest.TestCase):
    def test_the_default_mode_changes_nothing(self):
        with mock.patch.dict(os.environ, {"SLAI_COMMUNICATION_MODE": "off"}):
            self.assertEqual(start_communication(), (None, None))

    def test_the_default_mode_does_not_load_the_agent_stack(self):
        """Every SPADRA start passes through here: asking whether communication is off must not cost seconds of loading."""
        code = ("import sys; from applications.SPADRA.app import start_communication; "
                "assert start_communication() == (None, None); print('torch' in sys.modules)")
        run = subprocess.run([sys.executable, "-c", code], cwd=SLAI, env={**os.environ, "SLAI_COMMUNICATION_MODE": "off"},
                             capture_output=True, text=True, timeout=180)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.split()[-1], "False")


@unittest.skipIf(UNAVAILABLE, UNAVAILABLE or "")
class RunningTests(HostCase):
    def setUp(self):
        super().setUp()
        from src.agents.governance.processing_context import DataClass, LawfulBasis, Operation
        from tests.compliance._fixtures import make_activity
        self.core.activities.register(make_activity(
            "act-spadra", basis=LawfulBasis.LEGITIMATE_INTERESTS, purposes=("agent_coordination", "communication_access"),
            operations=(Operation.SHARE, Operation.STORE, Operation.RETRIEVE, Operation.PROCESS), recipients=("application", "runtime", "STEMAgent"),
            data_categories=(DataClass.PERSONAL, DataClass.NON_PERSONAL)), actor="test")

    def start(self, activity="act-spadra"):
        environment = {"SLAI_COMMUNICATION_MODE": "required", "SLAI_COMM_SERVICE_DIR": str(self.service), "SLAI_COMM_TRUSTED_ROOT": self.pin,
                       "SLAI_COMM_TENANT": "t1", "SLAI_COMM_ACTIVITY": activity, "SLAI_COMM_DESTINATION": "NL",
                       "SLAI_GOVERNANCE_STATE": str(self.base / "governance")}
        with mock.patch.dict(os.environ, environment), mock.patch("src.communication.communication_host._shared_core", return_value=self.core):
            host, notice = start_communication()
        self.addCleanup(host.stop)
        self.assertIsNone(notice)
        return host

    def records(self):
        return sorted((r["sender"], r["recipient"], r["kind"]) for r in self.stored())

    ONCE = [("STEMAgent", "application", "response"), ("application", "STEMAgent", "task")]

    def test_a_direct_agent_task_is_recorded_once(self):
        self.start()
        invoke_task(_Agent(), {"operation": "convert"})
        self.assertEqual(self.records(), self.ONCE)

    def test_a_timed_agent_task_is_not_recorded_twice(self):
        self.start()
        with HUB.timed("STEM Agent", "convert"):
            invoke_task(_Agent(), {"operation": "convert"})
        self.assertEqual(self.records(), self.ONCE)

    def test_required_mode_refuses_to_start_without_its_prerequisites(self):
        from src.communication.communication_host import CommunicationStartupError
        with self.assertRaises(CommunicationStartupError):
            self.start(activity="missing")


if __name__ == "__main__":
    unittest.main()
