"""SPADRA's Communication authorization: a real SLAI encrypted journal, a real Governance boundary, an operator policy file, a recipient callback.

Nothing here is a cryptographic or governance test double: the journal is ``src.communication.CommunicationJournal`` (native SLDC) and the lease is a real
``ReassessmentEngine``. The delivery route is the one thing a host supplies, so the test supplies it."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from applications.SPADRA import comm_authorization as CA

try:
    from src.communication.communication_storage import CommunicationJournal
    HAVE_SLAI = True
except Exception:                                                              # noqa: BLE001
    HAVE_SLAI = False

READER_PASSWORD = "fixture-reader-passphrase-01"


def policy(**over):
    base = {"schema": CA.POLICY_SCHEMA, "sender": "spadra", "revoked": False,
            "rules": [{"recipient": "planner", "kinds": ["event"], "classifications": ["internal"], "sessions": ["*"], "fields": ["element", "action"]}]}
    base.update(over)
    return base


@unittest.skipUnless(HAVE_SLAI, "SLAI Communication (and its cryptography dependency) is not importable here")
class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.service = root / "service"
        self.pin = CommunicationJournal.initialize(self.service)
        self.journal = CommunicationJournal(self.service, self.pin)
        self.journal.add_user("reader", READER_PASSWORD, dict(agents=["spadra"], sessions=["*"], kinds=["event"], classifications=["internal"]))
        self.policy_path = root / "policy.json"
        self.write_policy(policy())
        self.outbox = root / "outbox"
        self.delivered: list[dict] = []
        self.fail_route = False
        self.bridge = CA.CommunicationBridge(self.journal, self.route, self.policy_path, self.outbox)

    def write_policy(self, data):
        self.policy_path.write_text(json.dumps(data), encoding="utf-8")
        os.chmod(self.policy_path, 0o600)

    def route(self, recipient, record):
        if self.fail_route:
            raise ConnectionError("recipient unreachable")
        self.delivered.append(record)

    def send(self, **over):
        args = dict(recipient="planner", kind="event", payload={"element": "w1", "action": "moved", "note": "internal remark"}, session_id="project_1")
        args.update(over)
        return self.bridge.send(args.pop("recipient"), args.pop("kind"), args.pop("payload"), **args)

    def journalled(self):
        return self.journal.view("reader", READER_PASSWORD)["records"]

    def states(self):
        return {e["id"]: e for e in self.bridge.entries()}


class FailsClosed(unittest.TestCase):
    def test_nothing_is_configured_so_nothing_can_be_sent(self):
        with self.assertRaises(CA.CommunicationUnavailable) as raised:
            CA.from_environment(lambda *_: None, env={})
        text = " ".join(raised.exception.missing)
        for name in CA.ENV.values():
            if name != CA.ENV["sender"]:
                self.assertIn(name, text)

    def test_a_missing_delivery_route_is_named_and_status_shows_no_secret(self):
        with tempfile.TemporaryDirectory() as d:
            env = {CA.ENV["service"]: d, CA.ENV["root"]: "pin-not-printed", CA.ENV["policy"]: str(Path(d) / "none.json"), CA.ENV["outbox"]: str(Path(d) / "out")}
            with self.assertRaises(CA.CommunicationUnavailable) as raised:
                CA.from_environment(None, env=env)
            self.assertTrue(any("delivery route" in m for m in raised.exception.missing))
            report = CA.status(env)
            self.assertFalse(report["enabled"])
            self.assertNotIn("pin-not-printed", json.dumps(report))
            self.assertFalse((Path(d) / "out").exists(), "asking for the status must not create anything")


class Delivery(Base):
    def test_a_permitted_message_is_journalled_minimised_delivered_and_recorded(self):
        out = self.send()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["state"], "delivered")
        [record] = self.journalled()
        self.assertEqual(record["sender"], "spadra")
        self.assertEqual(record["payload"], {"element": "w1", "action": "moved"})
        self.assertEqual([r["id"] for r in self.delivered], [record["id"]])
        self.assertEqual(self.delivered[0]["payload"], {"element": "w1", "action": "moved"})
        entry = self.states()[out["entry"]]
        self.assertEqual(entry["dropped_fields"], ["note"])
        raw = (self.outbox / "outbox.jsonl").read_text()
        self.assertNotIn("internal remark", raw)
        self.assertNotIn("moved", raw)
        statuses = [e["status"] for e in self.journal.read_audit()["events"] if e["operation_id"] == record["id"]]
        self.assertCountEqual(statuses, ["intent", "returned"])

    def test_the_sender_comes_from_configuration_and_cannot_be_chosen_by_the_caller(self):
        with self.assertRaises(TypeError):
            self.bridge.send("planner", "event", {}, session_id="s", sender="someone-else")        # type: ignore[call-arg]
        other = CA.CommunicationBridge(self.journal, self.route, self.policy_path, self.outbox, sender="other")
        self.assertEqual(other.send("planner", "event", {"element": "w1"}, session_id="s")["state"], "denied", "a policy written for one sender is not a licence for another")

    def test_there_is_no_default_authority(self):
        for kwargs in ({"recipient": "stranger"}, {"kind": "task"}, {"classification": "confidential"}):
            out = self.send(**kwargs)
            self.assertEqual(out["state"], "denied", kwargs)
        self.assertEqual(self.journalled(), [])
        self.assertEqual(self.delivered, [])

    def test_a_policy_that_is_revoked_or_unreadable_denies_everything(self):
        self.write_policy(policy(revoked=True))
        self.assertEqual(self.send()["state"], "denied")
        self.policy_path.write_text("{ not json", encoding="utf-8")
        self.assertEqual(self.send()["state"], "denied")
        self.policy_path.unlink()
        self.assertEqual(self.send()["state"], "denied")
        self.write_policy(policy(rules=[{"recipient": "*", "kinds": ["event"], "classifications": ["internal"], "sessions": ["*"], "fields": []}]))
        self.assertEqual(self.send()["state"], "denied", "a wildcard recipient is not allowed")
        self.assertEqual(self.delivered, [])

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_a_policy_other_users_can_write_is_not_trusted(self):
        os.chmod(self.policy_path, 0o666)
        self.assertEqual(self.send()["state"], "denied")

    def test_a_message_the_schema_refuses_is_rejected_and_nothing_leaves(self):
        out = self.send(payload={"element": "w1", "password": "x"})
        self.assertEqual(out["state"], "rejected")
        self.assertEqual(self.delivered, [])


class RevokeCancelRetry(Base):
    def _between_journal_and_delivery(self, action):
        """Run ``action`` once, after the message and its delivery claim are committed and before the delivery route is touched
        (SLAI's ``append(..., dispatch=True)`` commits both in one ledger entry)."""
        real = self.journal.append
        done = []

        def hook(record, *args, **kwargs):
            path = real(record, *args, **kwargs)
            if kwargs.get("dispatch") and not done:
                done.append(1)
                action()
            return path
        return patch.object(self.journal, "append", side_effect=hook)

    def test_a_revocation_between_the_journal_and_the_delivery_stops_the_delivery_and_a_retry_recovers(self):
        with self._between_journal_and_delivery(lambda: self.write_policy(policy(revoked=True))):
            out = self.send()
        self.assertEqual(out["state"], "not_dispatched")
        self.assertEqual(self.delivered, [])
        self.assertEqual(len(self.journalled()), 1, "the attempt is on record")
        self.write_policy(policy())                                                              # the operator restores the permission
        again = self.bridge.retry(out["entry"], {"element": "w1", "action": "moved", "note": "internal remark"})
        self.assertEqual(again["state"], "delivered", again)
        entry = self.states()[out["entry"]]
        self.assertEqual((entry["attempts"], len(entry["message_ids"]), len(self.delivered)), (2, 2, 1))

    def _restart(self):
        return CA.CommunicationBridge(self.journal, self.route, self.policy_path, self.outbox)

    def test_a_crash_after_delivery_is_uncertain_after_restart_not_stuck(self):
        class Died(BaseException):
            pass

        def route(recipient, record):
            self.delivered.append(record)
            raise Died()
        self.bridge = CA.CommunicationBridge(self.journal, route, self.policy_path, self.outbox)
        with self.assertRaises(Died):
            self.send()
        self.bridge = self._restart()
        entry = self.bridge.entries()[0]
        self.assertEqual(entry["state"], "uncertain")
        payload = {"element": "w1", "action": "moved", "note": "internal remark"}
        self.assertFalse(self.bridge.retry(entry["id"], payload)["ok"], "a possible duplicate needs an explicit yes")
        self.assertEqual(self.bridge.retry(entry["id"], payload, confirm_duplicate=True)["state"], "delivered")
        self.assertEqual(len(self.delivered), 2)

    def test_a_crash_before_the_route_is_free_to_retry_after_restart(self):
        class Died(BaseException):
            pass
        with patch.object(self.bridge._client, "send", side_effect=Died()), self.assertRaises(Died):
            self.send()
        self.bridge = self._restart()
        entry = self.bridge.entries()[0]
        self.assertEqual((entry["state"], self.delivered), ("not_dispatched", []))
        again = self.bridge.retry(entry["id"], {"element": "w1", "action": "moved", "note": "internal remark"})
        self.assertEqual((again["state"], len(self.delivered)), ("delivered", 1))

    def test_a_cancel_written_after_a_torn_line_is_not_lost(self):
        self.fail_route = True
        out = self.send()
        with open(self.bridge.ledger.path, "ab") as stream:
            stream.write(b'{"at":"2026","entry":"x","ev')                               # a crash in the middle of a write
        self.bridge.cancel(out["entry"])
        self.assertEqual(self.states()[out["entry"]]["state"], "cancelled")

    def test_a_cancel_between_the_journal_and_the_delivery_is_final(self):
        holder = {}
        with self._between_journal_and_delivery(lambda: self.bridge.cancel(holder["entry"])):
            real = self.bridge._attempt

            def attempt(entry, *a):
                holder["entry"] = entry
                return real(entry, *a)
            with patch.object(self.bridge, "_attempt", side_effect=attempt):
                out = self.send()
        self.assertEqual(self.delivered, [])
        self.assertEqual(self.states()[out["entry"]]["state"], "cancelled", "a later 'not dispatched' outcome must not undo a cancel")
        retry = self.bridge.retry(out["entry"], {"element": "w1", "action": "moved", "note": "internal remark"})
        self.assertFalse(retry["ok"])
        self.assertEqual(self.delivered, [])

    def test_a_cancel_survives_a_restart(self):
        out = self.send(recipient="stranger")
        self.assertTrue(self.bridge.cancel(out["entry"])["ok"])
        restarted = CA.CommunicationBridge(self.journal, self.route, self.policy_path, self.outbox)
        self.assertEqual({e["id"]: e["state"] for e in restarted.entries()}[out["entry"]], "cancelled")
        self.assertFalse(restarted.retry(out["entry"], {"element": "w1", "action": "moved", "note": "internal remark"})["ok"])

    def test_a_route_that_fails_after_it_was_invoked_is_uncertain_and_a_duplicate_needs_confirmation(self):
        self.fail_route = True
        out = self.send()
        self.assertEqual(out["state"], "uncertain")
        payload = {"element": "w1", "action": "moved", "note": "internal remark"}
        self.fail_route = False
        refused = self.bridge.retry(out["entry"], payload)
        self.assertFalse(refused["ok"])
        self.assertEqual(self.delivered, [])
        accepted = self.bridge.retry(out["entry"], payload, confirm_duplicate=True)
        self.assertEqual(accepted["state"], "delivered")
        self.assertFalse(self.bridge.retry(out["entry"], payload, confirm_duplicate=True)["ok"], "a delivered entry is never sent again")

    def test_a_retry_must_carry_the_original_payload_and_attempts_are_bounded(self):
        self.write_policy(policy(revoked=True))
        out = self.send()
        self.write_policy(policy())
        self.assertFalse(self.bridge.retry(out["entry"], {"element": "w2", "action": "moved", "note": "internal remark"})["ok"])
        self.write_policy(policy(revoked=True))
        original = {"element": "w1", "action": "moved", "note": "internal remark"}
        results = [self.bridge.retry(out["entry"], original) for _ in range(4)]
        self.assertEqual([r["state"] for r in results[:2]], ["denied", "denied"])
        self.assertIn("attempts", results[2]["reason"])
        self.assertEqual(self.delivered, [])

    def test_a_torn_last_ledger_line_after_a_crash_does_not_lose_earlier_entries(self):
        out = self.send()
        with open(self.outbox / "outbox.jsonl", "a", encoding="ascii") as handle:
            handle.write('{"at": "2026-11-30T00:00:00+00:00", "entry": "abc", "ev')
        self.assertEqual(self.states()[out["entry"]]["state"], "delivered")


class UnderGovernance(Base):
    """The SLAI Governance boundary in ``enforce`` mode: a governed sender context, a lease that can be withdrawn while the message is in flight."""

    def setUp(self):
        super().setUp()
        from src.agents.governance.effect_boundary import EffectBoundary, install_effect_boundary, installed_effect_boundary
        from src.agents.governance.processing_context import Decision, Operation, ProcessingContext, ProcessingDecision
        from src.agents.governance.reassessment import ReassessmentEngine
        self.context = ProcessingContext(Operation.SHARE, "coordination", agent_id="spadra", recipients=("planner",))
        self.decision = ProcessingDecision(self.context.request_id, Decision.ALLOW, (), "policy", "test-context")
        self.engine = ReassessmentEngine(lambda _: self.decision)
        self.addCleanup(self.engine.close)
        self.lease = self.engine.track(self.context, self.decision)
        self.addCleanup(install_effect_boundary, installed_effect_boundary())
        install_effect_boundary(EffectBoundary(self.engine, mode_provider=lambda: "enforce"))
        # the sender must be built after the boundary is installed: it binds to the authority it was issued under
        self.bridge = CA.CommunicationBridge(self.journal, self.route, self.policy_path, self.outbox)

    def scope(self):
        from src.agents.governance.effect_boundary import governed_scope
        return governed_scope("spadra", replace(self.decision, authorization_id=self.lease.auth_id), self.context)

    def test_without_a_governed_sender_context_enforcement_denies_before_anything_is_written(self):
        out = self.send()
        self.assertEqual(out["state"], "denied")
        self.assertEqual(self.journalled(), [])
        self.assertEqual(self.delivered, [])

    def test_inside_a_governed_context_the_message_is_delivered(self):
        with self.scope():
            out = self.send()
        self.assertEqual(out["state"], "delivered", out)
        self.assertEqual(len(self.delivered), 1)

    def test_a_lease_withdrawn_while_the_message_is_in_flight_stops_delivery(self):
        real = self.journal.append

        def hook(record, *args, **kwargs):
            path = real(record, *args, **kwargs)
            self.engine.terminate(self.lease.auth_id, "permission withdrawn")
            return path
        with self.scope(), patch.object(self.journal, "append", side_effect=hook):
            out = self.send()
        self.assertEqual(out["state"], "not_dispatched")
        self.assertEqual(self.delivered, [])
        self.assertIn("not_dispatched", [e["status"] for e in self.journal.read_audit()["events"]])

    def test_a_context_governed_for_another_agent_is_not_accepted(self):
        from src.agents.governance.effect_boundary import governed_scope
        with governed_scope("someone-else", replace(self.decision, authorization_id=self.lease.auth_id), self.context):
            out = self.send()
        self.assertEqual(out["state"], "denied")
        self.assertEqual(self.delivered, [])


class Routes(Base):
    """The two HTTP routes, on a real SPADRA server."""

    def setUp(self):
        super().setUp()
        from applications.SPADRA.tests.harness import ServerCase

        class Case(ServerCase):
            def runTest(self):
                pass
        self.case = Case()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.addCleanup(CA.reset_shared)
        CA.reset_shared()

    def test_status_names_what_is_missing_and_cancel_refuses_without_a_connection(self):
        with patch.dict(os.environ, {}, clear=False):
            for name in CA.ENV.values():
                os.environ.pop(name, None)
            out = self.case.api.get("/api/communication")
        self.assertFalse(out["enabled"])
        self.assertTrue(any(CA.ENV["service"] in m for m in out["missing"]))
        status, body = self.case.api.call("POST", "/api/communication/cancel", {"entry": "abc"})
        self.assertEqual(status, 409, body)

    def test_the_ledger_is_listed_and_an_entry_can_be_cancelled(self):
        CA._SHARED["bridge"] = self.bridge
        sent = self.send(recipient="stranger")                                                   # denied: not delivered, so it can still be cancelled
        out = self.case.api.get("/api/communication")
        self.assertTrue(out["enabled"])
        self.assertEqual([e["id"] for e in out["ledger"]], [sent["entry"]])
        done = self.case.api.post("/api/communication/cancel", {"entry": sent["entry"], "reason": "operator"})
        self.assertEqual(done["state"], "cancelled")
        delivered = self.send()
        self.assertFalse(self.case.api.post("/api/communication/cancel", {"entry": delivered["entry"]})["ok"], "a delivered message cannot be cancelled")


if __name__ == "__main__":
    unittest.main()
