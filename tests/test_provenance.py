"""SPADRA's history: what is recorded, what is not, how it survives save/reopen/Save As, how tampering and a failing ledger are reported.
Uses SLAI's real ``AuditLedger``; the lineage-graph mirror is exercised only where the Provenance Agent can be loaded."""
from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from unittest import mock

from .. import provenance_bridge as PB
from .harness import ServerCase

try:
    from src.agents.provenance.provenance_audit import AuditLedger  # noqa: F401
    HAVE_LEDGER = True
except Exception:                                                  # noqa: BLE001
    HAVE_LEDGER = False


@unittest.skipUnless(HAVE_LEDGER, "needs SLAI's src/agents/provenance package")
class History(ServerCase):
    def setUp(self) -> None:
        super().setUp()
        self.p = self.app.new_project("History", "mm")
        self.level = self.p.manifest["levels"][0]["id"]

    def wall(self, x: int = 0) -> str:
        return self.p.execute("model.add_wall", {"start": [x, 0], "end": [x + 4000, 0], "level": self.level, "thickness": 200, "height": 3.0})["result"]["id"]

    def kinds(self, **kw) -> list[str]:
        return [e["kind"] for e in self.app.provenance.events(self.p, **kw)["events"]]

    def test_a_new_project_and_each_command_are_recorded_with_revisions(self) -> None:
        wid = self.wall()
        events = self.app.provenance.events(self.p)["events"]
        self.assertEqual(events[0]["kind"], "spadra.project.new")
        cmd = [e for e in events if e["kind"] == "spadra.command"][-1]
        self.assertEqual(cmd["payload"]["op"], "model.add_wall")
        self.assertEqual(cmd["revision"], {"before": 0, "after": 1})
        self.assertEqual(cmd["actor"]["type"], "human")
        self.assertIn(wid, cmd["payload"]["result_ids"])
        self.assertEqual(self.app.provenance.verify(self.p)["ok"], True)

    def test_a_rejected_command_is_recorded_and_changes_nothing(self) -> None:
        before = self.p.revision
        with self.assertRaises(Exception):
            self.p.execute("model.add_wall", {"start": [0, 0], "end": [0, 0], "level": "nope", "thickness": 200, "height": 3.0})
        self.assertEqual(self.p.revision, before)
        rows = [e for e in self.app.provenance.events(self.p)["events"] if e["kind"] == "spadra.command.rejected"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["payload"]["op"], "model.add_wall")

    def test_a_stale_revision_is_recorded_as_rejected(self) -> None:
        self.wall()
        with self.assertRaises(Exception):
            self.p.execute("model.add_wall", {"start": [0, 500], "end": [3000, 500], "level": self.level, "thickness": 200, "height": 3.0}, expected_revision=0)
        rows = [e for e in self.app.provenance.events(self.p)["events"] if e["kind"] == "spadra.command.rejected"]
        self.assertEqual(rows[-1]["payload"]["error"], "Conflict")

    def test_undo_and_redo_are_recorded_and_history_is_not_undone(self) -> None:
        self.wall()
        self.p.undo()
        self.p.redo()
        kinds = self.kinds()
        self.assertEqual([k for k in kinds if k in ("spadra.command", "spadra.undo", "spadra.redo")], ["spadra.command", "spadra.undo", "spadra.redo"])
        self.assertEqual(self.p.revision, 3)

    def test_a_scratch_copy_records_nothing(self) -> None:
        self.wall()
        n = self.app.provenance.status(self.p)["records"]
        scratch = self.p.scratch()
        scratch.execute("model.add_wall", {"start": [0, 900], "end": [2000, 900], "level": self.level, "thickness": 200, "height": 3.0})
        self.assertEqual(self.app.provenance.status(self.p)["records"], n)

    def test_large_parameters_are_kept_as_a_digest_not_copied(self) -> None:
        big = {"id": "x" * 10, "blob": "A" * 5000}
        out = PB._bounded(big)
        self.assertNotIn("params", out)
        self.assertEqual(out["params_bytes"], len(json.dumps(big, sort_keys=True, separators=(",", ":"))))
        self.assertEqual(len(out["params_sha256"]), 64)

    def test_an_ai_origin_is_recorded_as_ai_not_as_the_person(self) -> None:
        ai = {"id": "spadra-assistant", "type": "ai"}
        with PB.context(actor=ai, origin="assistant", note="proposal"):
            self.wall(9000)
        row = [e for e in self.app.provenance.events(self.p)["events"] if e["kind"] == "spadra.command"][-1]
        self.assertEqual(row["actor"]["type"], "ai")
        self.assertEqual(row["payload"]["origin"], "assistant")

    def test_save_carries_the_history_and_reopen_verifies_it(self) -> None:
        self.wall()
        folder = self.dir / "h.spadra"
        self.app.save_project(str(folder), None)
        saved = folder / "provenance" / "ledger.jsonl"
        self.assertTrue(saved.is_file())
        manifest = json.loads((folder / "project.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["provenance"]["schema"], "spadra.provenance.v1")
        self.assertEqual(manifest["provenance"]["head"]["seq"], len(saved.read_text(encoding="utf-8").splitlines()))
        self.app.close_project(discard=True)
        q = self.app.open_project(str(folder))
        self.assertEqual(self.app.history_check["state"], "verified")
        self.assertIn("spadra.project.open", [e["kind"] for e in self.app.provenance.events(q)["events"]])

    def test_a_changed_saved_history_is_reported_not_trusted(self) -> None:
        self.wall()
        folder = self.dir / "t.spadra"
        self.app.save_project(str(folder), None)
        ledger = folder / "provenance" / "ledger.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines()
        rec = json.loads(lines[1])
        rec["payload"]["label"] = "rewritten"
        lines[1] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
        ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.app.close_project(discard=True)
        q = self.app.open_project(str(folder))
        self.assertEqual(self.app.history_check["state"], "damaged")
        self.assertTrue(any("history" in w for w in q.warnings))

    def test_a_cut_saved_history_is_caught_by_the_manifest_head(self) -> None:
        for i in range(3):
            self.wall(i * 5000)
        folder = self.dir / "c.spadra"
        self.app.save_project(str(folder), None)
        ledger = folder / "provenance" / "ledger.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines()
        ledger.write_text("\n".join(lines[:-2]) + "\n", encoding="utf-8")              # a clean prefix: the chain alone cannot see this
        self.app.close_project(discard=True)
        self.app.open_project(str(folder))
        self.assertEqual(self.app.history_check["state"], "damaged")
        self.assertIs(self.app.history_check["anchor"]["ok"], False)

    def test_a_project_saved_before_history_existed_says_so(self) -> None:
        self.wall()
        folder = self.dir / "old.spadra"
        self.app.save_project(str(folder), None)
        shutil.rmtree(folder / "provenance")
        m = json.loads((folder / "project.json").read_text(encoding="utf-8"))
        m.pop("provenance", None)
        (folder / "project.json").write_text(json.dumps(m), encoding="utf-8")
        self.app.close_project(discard=True)
        shutil.rmtree(self.app.provenance.dir, ignore_errors=True)
        self.app.open_project(str(folder))
        self.assertIn(self.app.history_check["state"], ("none",))
        self.assertIn("unknown", self.app.history_check["detail"])

    def test_save_as_makes_a_copy_with_its_own_id_and_the_original_history(self) -> None:
        self.wall()
        original = self.p.manifest["id"]
        first = self.dir / "a.spadra"
        self.app.save_project(str(first), None)
        self.app.save_project(str(self.dir / "b.spadra"), "Copy", save_as=True)
        copy_id = self.p.manifest["id"]
        self.assertNotEqual(copy_id, original)
        events = self.app.provenance.events(self.p)["events"]
        kinds = [e["kind"] for e in events]
        self.assertIn("spadra.project.copy", kinds)
        self.assertIn("spadra.command", kinds)                                          # the copy carries how it came to be
        copy = [e for e in events if e["kind"] == "spadra.project.copy"][0]
        self.assertEqual(copy["payload"]["from_project"], original)
        self.assertEqual(self.app.provenance.verify(self.p)["ok"], True)
        self.assertTrue((self.dir / "b.spadra" / "provenance" / "ledger.jsonl").is_file())

    def test_a_failing_ledger_never_blocks_modelling_and_catches_up(self) -> None:
        self.wall()
        ledger = self.app.provenance._open(self.p)
        with mock.patch.object(type(ledger), "append", side_effect=OSError("disk full")):
            self.wall(5000)
            self.wall(10000)
            status = self.app.provenance.status(self.p)
            self.assertEqual(status["state"], "degraded")
            self.assertEqual(status["pending"], 2)
            self.assertFalse(self.app.provenance.ready(self.p))
        self.wall(15000)                                                                # the next event retries the two that waited, in order
        status = self.app.provenance.status(self.p)
        self.assertEqual((status["state"], status["pending"]), ("ok", 0))
        walls = [e for e in self.app.provenance.events(self.p)["events"] if e["kind"] == "spadra.command"]
        self.assertEqual([w["revision"]["after"] for w in walls], [1, 2, 3, 4])
        self.assertEqual(self.app.provenance.verify(self.p)["ok"], True)

    def test_an_element_with_no_record_has_an_unknown_history(self) -> None:
        wid = self.wall()
        known = self.app.provenance.element(self.p, wid)
        self.assertTrue(known["known"])
        self.assertEqual(known["events"][0]["payload"]["op"], "model.add_wall")
        unknown = self.app.provenance.element(self.p, "never-recorded")
        self.assertFalse(unknown["known"])
        self.assertEqual(unknown["events"], [])

    def test_the_api_reports_status_events_and_verification(self) -> None:
        self.wall()
        code, status = self.api.call("GET", "/api/provenance/status")
        self.assertEqual(code, 200)
        status = status["data"]
        self.assertEqual(status["state"], "ok")
        code, ev = self.api.call("GET", "/api/provenance/events?kind=spadra.command&limit=5")
        self.assertEqual(code, 200)
        self.assertEqual({e["kind"] for e in ev["data"]["events"]}, {"spadra.command"})
        code, ver = self.api.call("POST", "/api/provenance/verify", {})
        self.assertEqual((code, ver["data"]["ok"]), (200, True))
        code, exp = self.api.call("POST", "/api/provenance/export", {"redact": ["payload"]})
        self.assertEqual(code, 200)
        code, _ = self.api.call("GET", "/api/provenance/events?actor=robot")
        self.assertEqual(code, 400)

    def test_the_hub_lists_the_provenance_agent_as_integrated(self) -> None:
        from ..agent_hub import BY_KEY, roles
        self.assertTrue(BY_KEY["provenance"].integrated)
        row = [r for r in roles() if r["role"] == "Provenance"][0]
        self.assertTrue(row["agent_calls"])


@unittest.skipUnless(HAVE_LEDGER, "needs SLAI's src/agents/provenance package")
class ProposalHistory(ServerCase):
    def setUp(self) -> None:
        super().setUp()
        from ..assistant import ASSISTANT
        self.A = ASSISTANT
        self.p = self.app.new_project("Proposals", "mm")
        self.level = self.p.manifest["levels"][0]["id"]
        self.wid = self.p.execute("model.add_wall", {"start": [0, 0], "end": [5000, 0], "level": self.level, "thickness": 200, "height": 3.0})["result"]["id"]

    def propose(self, steps=None):
        steps = steps or [{"op": "model.set_property", "params": {"id": self.wid, "key": "height", "value": 2.8}}]
        msg = self.A.propose_commands(self.p, source="assistant-test", title="Lower the wall", explanation="x", steps=steps, targets=[self.wid], evidence={"secret": "do not copy"}, evidence_kind="test")
        return msg["proposal"]

    def rows(self, prefix: str = "spadra.proposal"):
        return [e for e in self.app.provenance.events(self.p)["events"] if e["kind"].startswith(prefix)]

    def test_an_ai_proposal_a_human_approval_and_the_resulting_command_are_separate_linked_events(self) -> None:
        prop = self.propose()
        self.A.approve(self.p, prop["id"], actor="test")
        made, approved, executed = (self.rows()[i] for i in range(3))
        self.assertEqual((made["kind"], made["actor"]["type"]), ("spadra.proposal.made", "ai"))
        self.assertEqual((approved["kind"], approved["actor"]["type"]), ("spadra.proposal.approved", "human"))
        self.assertEqual(executed["kind"], "spadra.proposal.executed")
        self.assertIn(made["event_id"], approved["causes"])
        command = [e for e in self.app.provenance.events(self.p)["events"] if e["kind"] == "spadra.command" and e["payload"]["op"] == "model.set_property"][0]
        self.assertEqual(command["actor"]["type"], "human")
        self.assertEqual(command["payload"]["origin"], f"proposal:{prop['id']}")
        self.assertEqual(set(command["causes"]), {made["event_id"], approved["event_id"]})
        self.assertIn("proposed by", command["payload"]["note"])

    def test_the_evidence_text_is_not_copied_into_the_history(self) -> None:
        self.propose()
        made = self.rows()[0]
        self.assertNotIn("do not copy", json.dumps(made))
        self.assertEqual(len(made["payload"]["evidence_sha256"]), 64)

    def test_a_rejected_proposal_is_recorded_and_changes_nothing(self) -> None:
        prop = self.propose()
        revision = self.p.revision
        self.A.reject(self.p, prop["id"])
        self.assertEqual(self.p.revision, revision)
        self.assertEqual([r["kind"] for r in self.rows()], ["spadra.proposal.made", "spadra.proposal.rejected"])

    def test_a_failed_run_records_the_failure_and_the_undo(self) -> None:
        steps = [{"op": "model.set_property", "params": {"id": self.wid, "key": "height", "value": 2.8}},
                 {"op": "model.set_property", "params": {"id": "missing", "key": "height", "value": 2.8}}]
        try:
            prop = self.propose(steps)
        except Exception:                                                      # the dry run refuses it up front: nothing to run, and no proposal is recorded
            self.assertEqual(self.rows(), [])
            return
        self.A.approve(self.p, prop["id"], actor="test")
        kinds = [r["kind"] for r in self.rows()]
        self.assertIn("spadra.proposal.failed", kinds)
        self.assertIn("spadra.undo", [e["kind"] for e in self.app.provenance.events(self.p)["events"]])


if __name__ == "__main__":
    unittest.main()
