"""SPADRA's send ledger under competing processes, crashes, a full disk and Windows permissions. The competitors are real operating-system processes and the journal is SLAI's
real encrypted one; only the delivery route is the test's."""
from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from applications.SPADRA import comm_authorization as CA
from applications.SPADRA.tests.comm_worker import PAYLOAD
from applications.SPADRA.tests.test_comm_authorization import Base, policy
from applications.SPADRA.utils import windows_acl as ACL

ROOT = Path(__file__).resolve().parents[3]


class Competing(Base):
    def setUp(self):
        super().setUp()
        self.work = Path(self.temp.name) / "work"
        (self.work / "delivered").mkdir(parents=True)

    def worker(self, mode, entry=None):
        command = [sys.executable, "-m", "applications.SPADRA.tests.comm_worker", mode, str(self.service), self.pin, str(self.policy_path), str(self.outbox), str(self.work), *([entry] if entry else [])]
        process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (process.kill() if process.poll() is None else None, process.communicate()))
        return process

    def until(self, check, seconds=60):
        deadline = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), deadline, "the other process did not get there")
            time.sleep(0.01)

    def deliveries(self):
        return len(list((self.work / "delivered").iterdir()))

    def test_opening_the_same_outbox_neither_ends_nor_repeats_what_another_process_is_sending(self):
        busy = self.worker("hang")
        self.until((self.work / "inside").exists)
        second = CA.CommunicationBridge(self.journal, self.route, self.policy_path, self.outbox)             # a second SPADRA starts while the first is inside the route
        [entry] = second.entries()
        self.assertEqual(entry["state"], "submitted", "a live attempt is not an interrupted one")
        real = second.ledger.attempt
        with patch.object(second.ledger, "attempt", side_effect=lambda timeout=0.2: real(timeout)):          # the same lock, without the fifteen-second wait
            refused = second.retry(entry["id"], PAYLOAD, confirm_duplicate=True)
            self.assertEqual((refused["ok"], refused["state"]), (False, "busy"))
            self.assertEqual(second.send("planner", "event", PAYLOAD, session_id="s")["state"], "busy")
        self.assertEqual(self.deliveries(), 1)
        self.assertEqual(len(second.entries()), 1, "a send that never started leaves nothing behind")
        started = time.monotonic()
        self.assertTrue(second.cancel(entry["id"])["ok"], "a cancel does not wait for the delivery")
        self.assertLess(time.monotonic() - started, 5)
        busy.kill(); busy.wait()

    def test_a_sender_that_dies_after_another_window_opened_is_noticed_without_a_restart_or_a_send(self):
        dying = self.worker("hang")
        self.until((self.work / "inside").exists)
        bridge = CA.CommunicationBridge(self.journal, self.route, self.policy_path, self.outbox)
        self.assertEqual(bridge.entries()[0]["state"], "submitted", "it is alive, so it is left alone")
        dying.kill(); dying.communicate()
        self.until(lambda: bridge.entries()[0]["state"] != "submitted", 10)
        self.assertEqual(bridge.entries()[0]["state"], "uncertain")
        self.assertEqual(self.delivered, [])

    def test_a_killed_sender_is_uncertain_for_the_next_process_and_is_not_repeated_without_a_yes(self):
        dying = self.worker("hang")
        self.until((self.work / "inside").exists)
        dying.kill(); dying.communicate()                                                                   # no clean-up runs there. In a Windows virtual environment python.exe only starts the real one: its closed pipes say that one has ended
        bridge = CA.CommunicationBridge(self.journal, self.route, self.policy_path, self.outbox)
        self.until(lambda: bridge.entries()[0]["state"] != "submitted", 10)                                 # Windows frees the locks of an ended process a moment later
        [entry] = bridge.entries()
        self.assertEqual(entry["state"], "uncertain")
        self.assertFalse(bridge.retry(entry["id"], PAYLOAD)["ok"])
        self.assertEqual(self.delivered, [])
        with self.subTest("an operator settles it in SLAI's journal"):
            with patch.object(self.journal, "delivery_state", return_value={"delivery": "acknowledged", "attempts": 1, "lease_live": False}):
                settled = bridge.retry(entry["id"], PAYLOAD, confirm_duplicate=True)
            self.assertEqual((settled["ok"], settled["state"], self.delivered), (True, "delivered", []))

    def test_many_processes_retrying_one_entry_deliver_it_once(self):
        self.write_policy(policy(revoked=True))
        entry = self.bridge.send("planner", "event", PAYLOAD, session_id="s")["entry"]
        self.assertEqual(self.states()[entry]["state"], "denied")
        self.write_policy(policy())
        workers = [self.worker("retry", entry) for _ in range(4)]
        self.until(lambda: len(list(self.work.glob("ready-*"))) == len(workers))
        (self.work / "go").write_text("x", encoding="utf-8")
        out = []
        for w in workers:
            text, error = w.communicate(timeout=120)
            self.assertEqual(w.returncode, 0, error[-800:])
            out.append(json.loads(text.strip().splitlines()[-1]))
        self.assertEqual(sorted(o["ok"] for o in out), [False, False, False, True], out)
        self.assertEqual(self.deliveries(), 1)
        self.assertEqual((self.states()[entry]["state"], self.states()[entry]["attempts"]), ("delivered", 2))


class Outcomes(Base):
    def _failing_after_delivery(self):
        real = self.bridge.ledger.write

        def write(entry, event, **fields):
            if event in ("journalled", "outcome"):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(entry, event, **fields)
        return patch.object(self.bridge.ledger, "write", side_effect=write)

    def test_a_delivery_whose_outcome_could_not_be_written_is_reported_truthfully_and_never_repeated(self):
        with self._failing_after_delivery():
            out = self.bridge.send("planner", "event", PAYLOAD, session_id="s")
        self.assertEqual((out["ok"], out["state"], out["recorded"], len(self.delivered)), (True, "delivered", False, 1))
        self.assertEqual(self.bridge.ledger.entries()[out["entry"]]["state"], "submitted", "the ledger could not be told")
        again = self.bridge.retry(out["entry"], PAYLOAD, confirm_duplicate=True)                              # the journal knows; it is asked before anything is sent
        self.assertEqual((again["ok"], again["state"], len(self.delivered)), (False, "delivered", 1))
        self.assertEqual(self.states()[out["entry"]]["reason"], "established from the communication journal")

    def test_a_restart_after_that_reads_the_outcome_from_the_journal(self):
        with self._failing_after_delivery():
            out = self.bridge.send("planner", "event", PAYLOAD, session_id="s")
        fresh = CA.CommunicationBridge(self.journal, self.route, self.policy_path, self.outbox)
        self.assertEqual({e["id"]: e["state"] for e in fresh.entries()}[out["entry"]], "delivered")

    def test_a_ledger_that_cannot_be_written_stops_the_message_before_anything_leaves(self):
        with patch.object(self.bridge.ledger, "write", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            out = self.bridge.send("planner", "event", PAYLOAD, session_id="s")
        self.assertEqual((out["ok"], out["state"], self.delivered, self.journalled()), (False, "ledger_unavailable", [], []))
        real = self.bridge.ledger.write
        with patch.object(self.bridge.ledger, "write", side_effect=lambda e, event, **f: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")) if event == "dispatch_started" else real(e, event, **f)):
            out = self.bridge.send("planner", "event", PAYLOAD, session_id="s")
        self.assertEqual((out["state"], self.delivered), ("not_dispatched", []), "without a durable intent the route is not touched")

    def test_a_route_that_says_it_did_not_take_the_message_may_be_retried_freely(self):
        from src.communication import RetryableDelivery

        def refuse(recipient, record):
            raise RetryableDelivery("inbox full")
        bridge = CA.CommunicationBridge(self.journal, refuse, self.policy_path, self.outbox)
        out = bridge.send("planner", "event", PAYLOAD, session_id="s")
        self.assertEqual(out["state"], "not_dispatched")
        bridge._deliver = self.route
        self.assertEqual((bridge.retry(out["entry"], PAYLOAD)["state"], len(self.delivered)), ("delivered", 1))

    def test_every_attempt_carries_the_same_execution_id(self):
        self.fail_route = True
        out = self.bridge.send("planner", "event", PAYLOAD, session_id="s")
        self.fail_route = False
        self.bridge.retry(out["entry"], PAYLOAD, confirm_duplicate=True)
        records = self.journalled()
        self.assertEqual({r["correlation_id"] for r in records}, {out["entry"]})
        self.assertEqual(len({r["id"] for r in records}), 2)

    def test_a_cancel_that_arrives_after_the_delivery_does_not_rewrite_it(self):
        out = self.bridge.send("planner", "event", PAYLOAD, session_id="s")
        self.assertFalse(self.bridge.cancel(out["entry"])["ok"])
        self.bridge.ledger.write(out["entry"], "cancelled", reason="written by an older version that did not hold the lock")
        self.assertEqual(self.states()[out["entry"]]["state"], "delivered")

    def test_a_delivery_route_may_send_a_message_itself(self):
        def relay(recipient, record):
            self.delivered.append(record)
            if len(self.delivered) == 1:
                self.assertEqual(self.bridge.send("planner", "event", PAYLOAD, session_id="nested")["state"], "delivered")
        self.bridge = CA.CommunicationBridge(self.journal, relay, self.policy_path, self.outbox)
        self.assertEqual(self.bridge.send("planner", "event", PAYLOAD, session_id="s")["state"], "delivered")
        self.assertEqual([e["state"] for e in self.bridge.entries()], ["delivered", "delivered"])

    def test_threads_of_one_process_send_one_at_a_time_and_lose_nothing(self):
        inside, most = [0], [0]

        def route(recipient, record):
            inside[0] += 1; most[0] = max(most[0], inside[0]); time.sleep(0.01); inside[0] -= 1
        bridge = CA.CommunicationBridge(self.journal, route, self.policy_path, self.outbox)
        states = []
        threads = [threading.Thread(target=lambda: states.append(bridge.send("planner", "event", PAYLOAD, session_id="s")["state"])) for _ in range(8)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual((states, most[0], len(bridge.entries())), (["delivered"] * 8, 1, 8))


class Permissions(Base):
    ME = "S-1-5-21-1-2-3-1001"

    def test_the_access_list_is_read_strictly(self):
        me = self.ME
        cases = {
            f"O:{me}D:P(A;;FA;;;{me})(A;;FA;;;SY)(A;;FA;;;BA)": [],
            f"O:BAD:P(A;;FA;;;{me})(A;;0x1200a9;;;BU)(A;;FR;;;WD)": [],                                    # others may read
            f"O:{me}D:AI(A;ID;0x1301bf;;;AU)(A;ID;FA;;;SY)": ["Authenticated Users"],                       # what a folder on a second drive inherits by default
            f"O:{me}D:(A;;FW;;;WD)": ["Everyone"], f"O:{me}D:(A;;WD;;;BU)": ["Users"], f"O:{me}D:(A;;GA;;;S-1-5-21-9-9-9-1002)": ["S-1-5-21-9-9-9-1002"],
            f"O:{me}D:(D;;FA;;;WD)(A;;FA;;;WD)": ["Everyone"],                                              # a deny does not excuse an allow
            f"O:S-1-5-21-9-9-9-1002D:P(A;;FA;;;{me})": ["the owner S-1-5-21-9-9-9-1002"],
            f"O:{me}D:NO_ACCESS_CONTROL": ["Everyone (there is no access list)"], f"O:{me}": ["Everyone (there is no access list)"],
            f"D:P(A;;FA;;;{me})": ["an unknown owner"], f"O:{me}D:(A;;ZZ;;;BU)": ["Users"],
            f'O:{me}D:(XA;;FW;;;BU;(@User.x == (1)))': ["Users"],
            f'O:{me}D:(XA;;FR;;;BU;(@User.x == ")"))(A;;FW;;;WD)': ["Everyone"], f"O:{me}D:(A;;FA;;;{me})(A;;FW;;;WD": ["an unreadable entry"], f"O:{me}D:(A;;FA;;;{me})?": ["an unreadable entry"],
            f"O:{me}D:P(A;OICIIO;GA;;;CO)(A;;FA;;;{me})": [],
        }
        for sddl, expected in cases.items():
            with self.subTest(sddl=sddl):
                self.assertEqual(ACL.parse_writers(sddl, me), expected)

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_a_ledger_folder_others_could_write_is_closed_when_it_is_ours(self):
        os.chmod(self.outbox, 0o777)
        CA.CommunicationBridge(self.journal, self.route, self.policy_path, self.outbox)
        self.assertEqual(self.outbox.stat().st_mode & 0o022, 0)

    def test_the_status_says_what_is_wrong_with_the_policy_and_nothing_in_it(self):
        self.policy_path.write_text('{"schema": "secret-thing"', encoding="utf-8")
        env = {CA.ENV["service"]: str(self.service), CA.ENV["root"]: self.pin, CA.ENV["policy"]: str(self.policy_path), CA.ENV["outbox"]: str(self.outbox)}
        report = CA.status(env)
        self.assertTrue(any("not valid JSON" in m for m in report["missing"]), report)
        self.assertNotIn("secret-thing", json.dumps(report))

    @unittest.skipUnless(os.name == "nt", "NTFS access lists")
    def test_on_windows_a_policy_everyone_can_change_is_denied_until_it_is_closed(self):
        self.assertEqual(ACL.untrusted_writers(self.outbox), [])                                            # the folder SPADRA makes is private
        with patch.object(ACL, "descriptor", return_value=f"O:{ACL.current_user_sid()}D:(A;;0x1301bf;;;AU)"):
            self.assertEqual(self.send()["state"], "denied")
        self.assertEqual(self.send()["state"], "delivered")


if __name__ == "__main__":
    unittest.main()
