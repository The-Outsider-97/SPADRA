"""Regulation checks: findings, provenance, corrections, and that they never change a project by themselves."""
from __future__ import annotations

import copy
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from applications.SPADRA.project import Project
from applications.SPADRA.regulations import __main__ as CLI, config as CFG, corrections as CO, datasets as DS, engine as EN, expr as X, ingest as IN, safety as SAFE
from applications.SPADRA.regulations.safety import fingerprint, model_errors, regressions
from applications.SPADRA.tests.harness import ServerCase
from applications.SPADRA.tests.test_bim import Case
from applications.tools.errors import BadRequest, Conflict


# ----------------------------------------------------------------------------------------------------
# regulation
# Regulation assistance: the expression language, the dataset store (hashing, pinning, licences), settings, the engine's statuses, corrections with preview, apply,
# verification and rollback, history gating, the HTTP API and the model check. The engine is exercised against the real installed NL dataset; engine mechanics that the real
# dataset cannot show (an unknown operation, a tampered file, a restricted licence carrying rules) use small synthetic datasets built in a temporary folder and are never
# installed under ``data/``.
try:
    from src.agents.provenance.provenance_audit import AuditLedger  # noqa: F401
    HAVE_LEDGER = True
except Exception:                                                  # noqa: BLE001
    HAVE_LEDGER = False

C = lambda v: {"op": "const", "value": v}                           # noqa: E731
F = lambda n: {"op": "fact", "name": n}                            # noqa: E731


class Expressions(unittest.TestCase):
    def test_expressions(self) -> None:
        with self.subTest("arithmetic comparison and rounding"):
            e = {"op": "ceil_to", "value": {"op": "add", "args": [C(0.85), {"op": "mul", "args": [C(2), F("inset")]}]}, "step": 0.01}
            self.assertEqual(X.evaluate(e, {"inset": 0.054}), 0.96)
            self.assertEqual(X.evaluate({"op": "ceil_to", "value": C(0.85), "step": 0.01}, {}), 0.85)               # exact stays exact: no creeping up by float noise
            self.assertTrue(X.evaluate({"op": "ge", "a": C(0.85), "b": C(0.85 + 1e-12)}, {}))
            self.assertFalse(X.evaluate({"op": "ge", "a": C(0.8499), "b": C(0.85)}, {}))
            self.assertEqual(X.evaluate({"op": "if", "cond": {"op": "lt", "a": C(1), "b": C(2)}, "then": C("a"), "else": C("b")}, {}), "a")
        with self.subTest("an unknown fact is missing never defaulted"):
            with self.assertRaises(X.Missing) as cm:
                X.evaluate({"op": "add", "args": [C(1), F("nope")]}, {"other": 3})
            self.assertEqual(cm.exception.name, "nope")
            with self.assertRaises(X.Missing):
                X.evaluate(F("x"), {"x": None})
        with self.subTest("table lookup and designation"):
            tables = {"t": {"columns": {"h": {}}, "rows": {"a": {"values": {"h": 2.1}}, "b": {"values": {"h": None}}}}}
            self.assertEqual(X.evaluate({"op": "table", "table": "t", "row": C("a"), "column": "h"}, {}, tables), 2.1)
            self.assertTrue(X.evaluate({"op": "table_has", "table": "t", "row": C("a")}, {}, tables))
            self.assertFalse(X.evaluate({"op": "table_has", "table": "t", "row": C("b")}, {}, tables))
            self.assertFalse(X.evaluate({"op": "table_has", "table": "t", "row": C("zzz")}, {}, tables))
            with self.assertRaises(X.Missing):
                X.evaluate({"op": "table", "table": "t", "row": C("b"), "column": "h"}, {}, tables)

    def test_bad_trees_are_refused_before_they_run(self) -> None:
        self.assertTrue(X.validate({"op": "system", "cmd": "x"}))
        self.assertTrue(X.validate({"op": "add", "args": []}))
        self.assertTrue(X.validate({"op": "const", "value": float("inf")}))
        self.assertTrue(X.validate("__import__('os')"))
        deep = C(1)
        for _ in range(X.MAX_DEPTH + 3):
            deep = {"op": "abs", "value": deep}
        self.assertTrue(any("deeper" in p for p in X.validate(deep)))
        wide = {"op": "add", "args": [C(1)] * 16}
        for _ in range(10):
            wide = {"op": "add", "args": [wide] * 3}
        self.assertTrue(X.validate(wide))
        self.assertTrue(X.validate({"op": "table", "table": "nope", "row": C(1), "column": "h"}, tables={}))
        with self.assertRaises(X.ExprError):
            X.evaluate({"op": "div", "a": C(1), "b": C(0)}, {})


class Datasets(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "regs"
        shutil.copytree(DS.DATA_ROOT, self.root)

    def nl(self) -> DS.Dataset:
        return next(d for d in DS.load_all(self.root) if d.id == "nl.bbl")

    def test_the_installed_datasets_load_and_match_their_manifests(self) -> None:
        loaded = DS.load_all()
        self.assertEqual({d.jurisdiction for d in loaded}, {"NL", "AW", "US"})
        for d in loaded:
            self.assertEqual(d.problems, [], d.id)
        self.assertEqual(DS.dataset_sha256(self.nl().data), self.nl().sha256)

    def test_a_changed_dataset_is_refused_as_tampered(self) -> None:
        path = self.nl().path / "dataset.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["rules"][0]["check"]["limit"] = C(0.5)                                  # someone lowers the limit
        path.write_text(json.dumps(data), encoding="utf-8")
        d = self.nl()
        self.assertFalse(d.usable)
        self.assertTrue(any("tampered" in p for p in d.problems))

    def test_hash_does_not_depend_on_line_endings_or_key_order(self) -> None:
        path = self.nl().path / "dataset.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(dict(reversed(list(data.items()))), indent=4).replace("\n", "\r\n"), encoding="utf-8")
        self.assertTrue(self.nl().usable)

    def test_a_restricted_licence_may_not_carry_rules_or_source_text(self) -> None:
        d = copy.deepcopy(self.nl().data)
        d["source"]["licence"]["class"] = "restricted"
        self.assertTrue(any("licensed import only" in p for p in DS.validate_dataset(d)))
        d = copy.deepcopy(self.nl().data)
        d["rules"][0]["assumptions"] = ["x" * 500]
        self.assertTrue(any("longer than" in p for p in DS.validate_dataset(d)))
        d = copy.deepcopy(self.nl().data)
        d["rules"][0]["article_text"] = "the whole article"
        self.assertTrue(any("source text" in p for p in DS.validate_dataset(d)))

    def test_the_aw_and_us_datasets_hold_no_rules_and_say_why(self) -> None:
        for d in DS.load_all():
            if d.jurisdiction in ("AW", "US"):
                self.assertEqual(d.data["rules"], [])
                self.assertTrue(d.data["blocked"]["reason"])
                self.assertTrue(d.data["import_required"])

    def test_selection_by_date_and_by_pin(self) -> None:
        ds, why = DS.select("NL", "2026-11-26", root=self.root)
        self.assertEqual((ds.id, why), ("nl.bbl", ""))
        none, why = DS.select("NL", "2020-01-01", root=self.root)
        self.assertIsNone(none)
        self.assertIn("No installed NL dataset is in force on 2020-01-01", why)
        pinned, _ = DS.select("NL", None, pin=ds.pin(), root=self.root)
        self.assertEqual(pinned.sha256, ds.sha256)
        gone, why = DS.select("NL", None, pin={"id": "nl.bbl", "version": "x", "sha256": "0" * 64}, root=self.root)
        self.assertIsNone(gone)
        self.assertIn("not installed", why)
        self.assertIsNone(DS.select("NL", None, root=self.root)[0])                 # no date, no pin: nothing is guessed

    def test_the_source_register_lists_every_source_with_a_licence(self) -> None:
        reg = DS.source_register()
        ids = {s["id"] for s in reg["sources"]}
        self.assertTrue({"nl.bbl", "aw.bouwbesluit", "us.icc"} <= ids)
        for s in reg["sources"]:
            self.assertIn(s["licence_class"], DS.LICENCE_CLASSES)
        self.assertEqual(next(s for s in reg["sources"] if s["id"] == "us.icc")["status"], "blocked")


SYNTHETIC_XML = """<?xml version="1.0" encoding="UTF-8"?>
<wetgeving><!-- SYNTHETIC test document in the shape of a BWB consolidation; not the real Bbl -->
<artikel><kop><label>Artikel</label><nr>4.179</nr></kop><lid><lidnr>1</lidnr><al>Een bouwwerk heeft ruimten die voldoende bereikbaar zijn. Zie tabel 4.179.</al></lid></artikel>
<artikel><kop><label>Artikel</label><nr>4.180</nr></kop><lid><lidnr>1</lidnr><al>Een doorgang heeft een vrije breedte van ten minste {width} m en ten minste de in tabel 4.179 aangegeven vrije hoogte.</al></lid></artikel>
<table><tgroup><tbody>
<row><entry>6.</entry><entry>Kantoorfunctie</entry><entry>1</entry><entry>2</entry><entry>{office}</entry><entry>{office}</entry></row>
<row><entry>b.</entry><entry>andere woonfunctie</entry><entry>1</entry><entry>2</entry><entry>2,3</entry><entry>2,3</entry></row>
</tbody></tgroup></table></wetgeving>"""


def synthetic(width: str = "0,85", office: str = "2,1") -> bytes:
    return SYNTHETIC_XML.format(width=width, office=office).encode("utf-8")


class Ingestion(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "regs"
        shutil.copytree(DS.DATA_ROOT, self.root)

    def manifest(self) -> dict:
        return json.loads((self.root / "NL" / "nl.bbl" / "2025-01-10" / "manifest.json").read_text(encoding="utf-8"))

    def verify(self, xml: bytes) -> dict:
        return IN.verify("NL", "nl.bbl", "2025-01-10", xml=xml, source="synthetic-test-xml", root=self.root)

    def test_a_dataset_that_matches_the_source_becomes_verified_official(self) -> None:
        result = self.verify(synthetic())
        self.assertEqual(result["status"], "verified_official")
        self.assertTrue(all(c["ok"] for c in result["checks"]))
        self.assertEqual(len(result["source"]["sha256"]), 64)
        self.assertEqual(next(d for d in DS.load_all(self.root) if d.id == "nl.bbl").verification, "verified_official")

    def test_a_figure_that_differs_from_the_source_fails_and_says_which(self) -> None:
        result = self.verify(synthetic(width="0,80"))
        self.assertEqual(result["status"], "failed")
        bad = [c for c in result["checks"] if not c["ok"]]
        self.assertEqual(len(bad), 1)
        self.assertIn("0,85", bad[0]["detail"])
        result = self.verify(synthetic(office="2,0"))
        self.assertEqual(result["status"], "failed")
        self.assertIn("2,1", [c for c in result["checks"] if not c["ok"]][0]["detail"])

    def test_a_missing_article_is_a_failure_not_a_skip(self) -> None:
        xml = synthetic().replace(b"4.180", b"4.999")
        result = self.verify(xml)
        self.assertEqual(result["status"], "failed")
        self.assertIn("not found", " ".join(c["detail"] for c in result["checks"]))

    def test_hostile_or_broken_xml_is_refused(self) -> None:
        for xml in (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>', b"<not closed", b"x" * (IN.MAX_XML_BYTES + 1)):
            with self.assertRaises(IN.IngestError):
                IN.verify("NL", "nl.bbl", "2025-01-10", xml=xml, source="t", root=self.root)
        self.assertEqual(self.manifest()["verification"]["status"], "unverified")           # a refused source changes nothing

    def test_a_network_failure_leaves_the_manifest_alone(self) -> None:
        before = self.manifest()
        with mock.patch.object(IN, "fetch", side_effect=IN.IngestError("The source could not be downloaded (URLError). Nothing was changed.")):
            with self.assertRaises(IN.IngestError):
                IN.verify("NL", "nl.bbl", "2025-01-10", date="2026-09-24", root=self.root)
        self.assertEqual(self.manifest(), before)
        with self.assertRaises(IN.IngestError):
            IN.verify("NL", "nl.bbl", "2025-01-10", root=self.root)                           # neither a file nor a date
        with self.assertRaises(IN.IngestError):
            IN.fetch("http://example.org/x.xml")                                              # https only

    def test_changing_the_content_and_sealing_again_resets_verification(self) -> None:
        self.verify(synthetic())
        path = self.root / "NL" / "nl.bbl" / "2025-01-10" / "dataset.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["rules"][0]["title"] = "Vrije breedte van een doorgang (edited)"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(next(d for d in DS.load_all(self.root) if d.id == "nl.bbl").usable)           # edited after sealing: refused until sealed again
        manifest = IN.seal("NL", "nl.bbl", "2025-01-10", root=self.root)
        self.assertEqual(manifest["verification"]["status"], "unverified")

    def test_a_verified_dataset_enables_corrections_without_accepting_unverified(self) -> None:
        self.verify(synthetic())
        p = Project.create("V")
        level = p.manifest["levels"][0]["id"]
        wall = p.execute("model.add_wall", {"start": [0, 0], "end": [9000, 0], "level": level, "thickness": 250, "height": 3.2})["result"]["id"]
        p.execute("model.add_door", {"wall": wall, "offset": 3.0, "width": 800, "height": 2300})
        p.execute("regulation.configure", {"enabled": True, "jurisdiction": "NL", "project_status": "new_build", "reference_date": "2026-11-26", "building_function": "kantoorfunctie"})
        with mock.patch.object(DS, "DATA_ROOT", self.root):
            report = EN.evaluate(p, root=self.root, use_cache=False)
        f = next(f for f in report["findings"] if f["rule"].endswith("clear_width"))
        self.assertEqual((f["evidence_grade"], f["correctable"]), ("official", True))

    def test_the_command_line_lists_and_reports(self) -> None:
        self.assertEqual(CLI.main(["list"]), 0)
        with mock.patch.object(IN, "DS", DS), mock.patch.object(DS, "DATA_ROOT", self.root):
            self.assertEqual(CLI.main(["seal", "NL", "nl.bbl", "2025-01-10"]), 0)
            self.assertEqual(CLI.main(["seal", "NL", "nl.bbl", "9999"]), 1)


class Settings(Case):
    def test_off_by_default_and_a_default_project_keeps_no_entry(self) -> None:
        self.assertFalse(CFG.current(self.p)["enabled"])
        self.assertNotIn("regulation", self.p.manifest)
        self.assertEqual(EN.evaluate(self.p)["state"], "disabled")
        self.assertEqual(self.p.check()["issues"] and [i for i in self.p.check()["issues"] if i["category"] == "regulation"], [])

    def test_enabling_pins_the_dataset_and_is_undoable(self) -> None:
        self.run_("regulation.configure", enabled=True, jurisdiction="NL", project_status="new_build", reference_date="2026-11-26", building_function="kantoorfunctie")
        cfg = CFG.current(self.p)
        self.assertEqual(cfg["dataset"]["id"], "nl.bbl")
        self.assertEqual(len(cfg["dataset"]["sha256"]), 64)
        self.p.undo()
        self.assertNotIn("regulation", self.p.manifest)

    def test_invalid_settings_are_refused_with_a_reason(self) -> None:
        for patch, needle in [({"enabled": True}, "jurisdiction"), ({"jurisdiction": "FR"}, "jurisdiction"), ({"warning_margin": 0.9}, "warning_margin"),
                              ({"warning_margin": True}, "warning_margin"), ({"reference_date": "26-11-2026"}, "date"), ({"project_status": "wish"}, "project_status"),
                              ({"colour": "red"}, "Unknown"), ({"enabled": "yes"}, "enabled")]:
            with self.assertRaises(BadRequest, msg=str(patch)) as cm:
                self.run_("regulation.configure", **patch)
            self.assertIn(needle, str(cm.exception))
        with self.assertRaises(BadRequest):
            self.run_("regulation.configure", jurisdiction="NL", reference_date="2026-11-26", building_function="not.a.function", enabled=False)
        self.assertNotIn("regulation", self.p.manifest)                           # a refused change leaves nothing behind

    def test_a_stale_revision_is_refused(self) -> None:
        with self.assertRaises(Conflict):
            self.p.execute("regulation.configure", {"jurisdiction": "NL"}, expected_revision=99)

    def test_settings_survive_save_and_reopen(self) -> None:
        self.run_("regulation.configure", enabled=True, jurisdiction="NL", project_status="new_build", reference_date="2026-11-26", building_function="woonfunctie.andere", warning_margin=0.1)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "r.spadra"
            self.p.save(folder)
            again = Project.open(folder)
            self.assertEqual(CFG.current(again), CFG.current(self.p))


class Findings(Case):
    def setUp(self) -> None:
        super().setUp()
        self.w = self.wall(a=(0, 0), b=(12000, 0))

    def door(self, width: int, height: int = 2300, offset: float = 2.0, frame: int | None = None) -> str:
        d = self.run_("model.add_door", wall=self.w, offset=offset, width=width, height=height)["id"]
        if frame:
            self.run_("model.add_opening_profile", opening=d, width=frame, depth=100)
        return d

    def on(self, **kw) -> dict:
        base = dict(enabled=True, jurisdiction="NL", project_status="new_build", reference_date="2026-11-26", building_function="kantoorfunctie", warning_margin=0.05)
        base.update(kw)
        self.run_("regulation.configure", **base)
        return EN.evaluate(self.p)

    def by(self, report: dict, element: str, rule: str) -> dict:
        return next(f for f in report["findings"] if f["element"] == element and f["rule"].endswith(rule))

    def test_the_four_outcomes_and_the_exact_limit(self) -> None:
        small, near, fine = self.door(800, offset=2.0), self.door(860, offset=5.0), self.door(1000, offset=8.0)
        r = self.on(warning_margin=0.05)
        self.assertEqual(self.by(r, small, "clear_width")["status"], "non_compliant")
        self.assertEqual(self.by(r, near, "clear_width")["status"], "approaching_limit")
        self.assertEqual(self.by(r, fine, "clear_width")["status"], "compliant")
        exact, under = self.door(850, offset=10.0), self.door(849, offset=11.5)
        r = self.on(warning_margin=0)
        self.assertEqual(self.by(r, exact, "clear_width")["status"], "compliant")           # the limit itself passes: "ten minste"
        self.assertEqual(self.by(r, under, "clear_width")["status"], "non_compliant")
        self.assertAlmostEqual(self.by(r, under, "clear_width")["headroom"], -0.001)

    def test_the_warning_margin_is_advice_and_never_moves_the_legal_limit(self) -> None:
        d = self.door(860)
        wide = self.on(warning_margin=0.5)
        f = self.by(wide, d, "clear_width")
        self.assertEqual((f["status"], f["limit"]), ("approaching_limit", 0.85))
        self.assertIn("850 mm", f["explanation"])
        self.assertIn("advice", f["explanation"])
        none = self.on(warning_margin=0)
        self.assertEqual(self.by(none, d, "clear_width")["status"], "compliant")

    def test_the_frame_reduces_the_clear_opening_and_the_finding_says_how(self) -> None:
        d = self.door(900, frame=54)
        f = self.by(self.on(), d, "clear_width")
        self.assertAlmostEqual(f["value"], 0.792)
        self.assertEqual(f["status"], "non_compliant")
        self.assertTrue(any("frame's face width" in a for a in f["assumptions"]))
        self.assertTrue(any("doorway to" in a for a in f["assumptions"]))                  # the applicability caveat of art. 4.180 lid 1 is on every finding

    def test_the_height_limit_comes_from_the_table_for_the_building_function(self) -> None:
        d = self.door(1000, height=2200)
        self.assertEqual(self.by(self.on(building_function="kantoorfunctie", warning_margin=0), d, "clear_height")["status"], "compliant")
        f = self.by(self.on(building_function="woonfunctie.andere", warning_margin=0), d, "clear_height")
        self.assertEqual((f["status"], f["limit"]), ("non_compliant", 2.3))

    def test_missing_data_is_insufficient_not_pass_or_fail(self) -> None:
        d = self.door(800)
        r = self.on(building_function=None)
        for rule in ("clear_width", "clear_height"):
            f = self.by(r, d, rule)
            self.assertEqual(f["status"], "insufficient_data")
            self.assertIn("building function", f["explanation"])
        self.assertEqual(r["summary"]["non_compliant"], 0)

    def test_a_function_the_table_designates_nothing_for_is_not_applicable(self) -> None:
        d = self.door(800)
        for fn in ("industriefunctie.licht", "overige_gebruiksfunctie", "bouwwerk_geen_gebouw"):
            self.assertEqual(self.by(self.on(building_function=fn), d, "clear_width")["status"], "not_applicable", fn)

    def test_another_project_status_is_unsupported_not_compliant(self) -> None:
        d = self.door(1000)
        for status in ("renovation", "existing"):
            f = self.by(self.on(project_status=status), d, "clear_width")
            self.assertEqual(f["status"], "unsupported")
            self.assertIn("new construction", f["explanation"])
        self.assertEqual(self.by(self.on(project_status=None), d, "clear_width")["status"], "insufficient_data")

    def test_blocked_jurisdictions_are_unsupported_and_say_why(self) -> None:
        self.door(800)
        for j in ("AW", "US"):
            r = self.on(jurisdiction=j, building_function=None)
            self.assertEqual((r["state"], r["findings"]), ("unsupported", []))
            self.assertTrue(r["reason"])

    def test_a_date_with_no_dataset_is_unsupported(self) -> None:
        self.door(800)
        r = self.on(reference_date="2019-06-01")
        self.assertEqual(r["state"], "unsupported")
        self.assertIn("in force on 2019-06-01", r["reason"])

    def test_finding_ids_are_stable_and_follow_the_dataset(self) -> None:
        a, b = self.door(800, offset=2.0), self.door(900, offset=6.0)
        first = self.on()
        again = EN.evaluate(self.p, use_cache=False)
        self.assertEqual([f["id"] for f in first["findings"]], [f["id"] for f in again["findings"]])
        self.assertEqual(len({f["id"] for f in first["findings"]}), 4)
        self.assertEqual(first, again | {"computed_ms": first["computed_ms"]})
        self.run_("model.set_property", id=a, key="width", value=1000)
        moved = EN.evaluate(self.p)
        self.assertEqual(self.by(moved, a, "clear_width")["id"], self.by(first, a, "clear_width")["id"])      # same element, same rule, same dataset: same id
        self.assertNotEqual(EN.finding_id("r", "a" * 64, "e"), EN.finding_id("r", "b" * 64, "e"))

    def test_the_report_follows_the_model_and_is_cached_per_revision(self) -> None:
        d = self.door(800)
        r1 = self.on()
        self.assertIs(EN.evaluate(self.p), r1)                                            # nothing changed: the same report
        self.run_("model.set_property", id=d, key="width", value=1000)
        r2 = EN.evaluate(self.p)
        self.assertEqual(self.by(r2, d, "clear_width")["status"], "compliant")
        self.assertGreater(r2["revision"], r1["revision"])

    def test_report_limit_disables_all_corrections(self) -> None:
        self.door(800)
        self.on(accept_unverified=True)
        with mock.patch.object(EN, "MAX_FINDINGS", 1):
            report = EN.evaluate(self.p, use_cache=False)
        self.assertFalse(report["complete"])
        self.assertTrue(report["findings"])
        self.assertFalse(any(f["correctable"] for f in report["findings"]))

    def test_failed_manifest_verification_cannot_reuse_a_cached_report(self) -> None:
        self.door(800)
        report = self.on(accept_unverified=True)
        cfg = report["config"]
        ds, _ = DS.select(cfg["jurisdiction"], cfg["reference_date"], pin=cfg["dataset"])
        failed = copy.deepcopy(ds)
        failed.manifest["verification"]["status"] = "failed"
        with mock.patch.object(DS, "select", return_value=(failed, "")):
            result = EN.evaluate(self.p)
        self.assertEqual(result["state"], "dataset_problem")
        self.assertFalse(result["findings"])

    def test_an_unverified_dataset_is_graded_and_disables_corrections_by_default(self) -> None:
        d = self.door(800)
        f = self.by(self.on(), d, "clear_width")
        self.assertEqual(f["evidence_grade"], "unverified")
        self.assertFalse(f["correctable"])
        self.assertIn("official source", f["correction_note"])
        f = self.by(self.on(accept_unverified=True), d, "clear_width")
        self.assertTrue(f["correctable"])

    def test_the_model_check_carries_regulation_warnings_only_when_on(self) -> None:
        self.door(800)
        self.assertEqual([i for i in self.p.check()["issues"] if i["category"] == "regulation"], [])
        self.on()
        issues = [i for i in self.p.check()["issues"] if i["category"] == "regulation"]
        self.assertTrue(issues)
        self.assertTrue(all(i["severity"] in ("warning", "info") for i in issues))        # a screening result never makes the model "not ok"
        self.run_("regulation.configure", enabled=False)
        self.assertEqual([i for i in self.p.check()["issues"] if i["category"] == "regulation"], [])

    def test_a_scratch_copy_is_evaluated_without_touching_the_project(self) -> None:
        d = self.door(800)
        self.on()
        scratch = self.p.scratch()
        scratch.execute("model.set_property", {"id": d, "key": "width", "value": 1200})
        self.assertEqual(self.by(EN.evaluate(scratch, use_cache=False), d, "clear_width")["status"], "compliant")
        self.assertEqual(self.by(EN.evaluate(self.p), d, "clear_width")["status"], "non_compliant")

    def test_evaluation_reports_how_long_it_took(self) -> None:
        self.door(800)
        r = self.on()
        self.assertGreaterEqual(r["computed_ms"], 0)
        self.assertLess(r["computed_ms"], 1000)


@unittest.skipUnless(HAVE_LEDGER, "needs SLAI's src/agents/provenance package")
class Corrections(ServerCase):
    def setUp(self) -> None:
        super().setUp()
        from ..assistant import ASSISTANT
        self.A = ASSISTANT
        self.p = self.app.new_project("Reg", "mm")
        self.level = self.p.manifest["levels"][0]["id"]
        self.wall = self.p.execute("model.add_wall", {"start": [0, 0], "end": [12000, 0], "level": self.level, "thickness": 250, "height": 3.2})["result"]["id"]
        self.door = self.p.execute("model.add_door", {"wall": self.wall, "offset": 3.0, "width": 800, "height": 2300})["result"]["id"]
        self.p.execute("model.add_opening_profile", {"opening": self.door, "width": 54, "depth": 100})
        self.configure(accept_unverified=True)

    def configure(self, **kw) -> dict:
        base = dict(enabled=True, jurisdiction="NL", project_status="new_build", reference_date="2026-11-26", building_function="kantoorfunctie", warning_margin=0)
        base.update(kw)
        self.p.execute("regulation.configure", base)
        return EN.evaluate(self.p)

    def finding(self, rule: str = "clear_width") -> dict:
        return next(f for f in EN.evaluate(self.p)["findings"] if f["rule"].endswith(rule) and f["element"] == self.door)

    def kinds(self) -> list[str]:
        return [e["kind"] for e in self.app.provenance.events(self.p, limit=1000)["events"]]

    def test_the_preview_is_tried_on_a_copy_and_changes_nothing(self) -> None:
        revision = self.p.revision
        pre = CO.preview(self.p, self.finding()["id"])
        self.assertEqual((pre["correction"]["key"], pre["correction"]["from"], pre["correction"]["to"], pre["correction"]["unit"]), ("width", 800.0, 960.0, "mm"))
        self.assertEqual(pre["predicted"]["status"], "compliant")
        self.assertEqual(pre["before_sha256"], SAFE.fingerprint(EN.evaluate(self.p)))
        self.assertEqual(self.p.revision, revision)
        self.assertEqual(self.finding()["status"], "non_compliant")

    def test_propose_approve_verify_undo(self) -> None:
        fid = self.finding()["id"]
        msg = CO.propose(self.p, fid)
        prop = msg["proposal"]
        self.assertEqual((prop["task"], prop["status"], prop["post_check"]["kind"]), ("regulation", "pending", "regulation"))
        self.assertEqual(self.finding()["status"], "non_compliant")                    # a proposal changes nothing
        out = self.app.commits.approve(prop["id"], expected_revision=prop["revision"], confirm_high_risk=False)
        self.assertEqual(out["kind"], "success")
        self.assertEqual(self.finding()["status"], "compliant")
        self.assertTrue(any(v["label"].endswith("finding resolved") and v["ok"] for v in prop["result"]["verification"]))
        kinds = self.kinds()
        for k in ("spadra.proposal.made", "spadra.proposal.approved", "spadra.proposal.executed", "spadra.command", "regulation.correction.validated"):
            self.assertIn(k, kinds)
        made = [e for e in self.app.provenance.events(self.p)["events"] if e["kind"] == "spadra.proposal.made"][-1]
        self.assertEqual(made["actor"]["type"], "system")                              # the rule engine proposed it: not an AI and not the person
        self.assertEqual(made["payload"]["regulation"]["finding"], fid)
        self.assertEqual(made["payload"]["regulation"]["before_sha256"], prop["post_check"]["before_sha256"])
        self.assertTrue(self.app.provenance.verify(self.p)["ok"])
        self.p.undo()
        self.assertEqual(self.finding()["status"], "non_compliant")

    def test_a_stale_proposal_is_refused(self) -> None:
        prop = CO.propose(self.p, self.finding()["id"])["proposal"]
        self.p.execute("model.set_property", {"id": self.door, "key": "height", "value": 2310})
        with self.assertRaises(Conflict):
            self.app.commits.approve(prop["id"], expected_revision=prop["revision"], confirm_high_risk=False)
        self.assertAlmostEqual(self.finding()["value"], 0.692)                         # not applied
        refused = [e for e in self.app.provenance.events(self.p, limit=1000)["events"] if e["kind"] == "spadra.proposal.refused"]
        self.assertEqual(len(refused), 1)                                              # the refusal and its reason are on record
        self.assertIn("project changed", refused[0]["payload"]["error"])

    def test_a_correction_that_does_not_verify_is_undone(self) -> None:
        prop = CO.propose(self.p, self.finding()["id"])["proposal"]
        bad = [{"label": "finding resolved", "wanted": "compliant", "found": "non_compliant", "ok": False, "strict": True}]
        with mock.patch.object(CO, "post_check", return_value=bad):
            out = self.app.commits.approve(prop["id"], expected_revision=prop["revision"], confirm_high_risk=False)
        self.assertEqual(out["kind"], "failed")
        self.assertEqual(self.finding()["status"], "non_compliant")
        self.assertEqual(self.p.model.get(self.door)["metadata"]["spadra:width"], 0.8)  # the width is back
        self.assertIn("spadra.proposal.failed", self.kinds())

    def test_without_a_writable_history_the_correction_is_not_applied(self) -> None:
        prop = CO.propose(self.p, self.finding()["id"])["proposal"]
        before = self.p.revision
        with mock.patch.object(type(self.app.provenance), "ready", return_value=False):
            with self.assertRaises(Conflict) as cm:
                self.A.approve(self.p, prop["id"], expected_revision=prop["revision"])
        self.assertIn("history", str(cm.exception))
        self.assertEqual(self.p.revision, before)
        self.assertEqual(self.finding()["status"], "non_compliant")

    def test_a_refused_commit_closes_the_proposal_with_the_reason_and_a_new_one_works(self) -> None:
        prop = CO.propose(self.p, self.finding()["id"])["proposal"]
        before = self.p.revision
        with mock.patch.object(type(self.app.provenance), "ready", return_value=False):
            with self.assertRaises(Conflict):
                self.app.commits.approve(prop["id"], expected_revision=prop["revision"], confirm_high_risk=False)
        self.assertEqual((prop["status"], self.p.revision, self.finding()["status"]), ("stale", before, "non_compliant"))
        self.assertIn("history", prop["status_note"])                                     # the card says why, instead of still waiting
        self.assertIn("spadra.proposal.refused", self.kinds())
        with self.assertRaises(Conflict):
            self.app.commits.approve(prop["id"], expected_revision=prop["revision"], confirm_high_risk=False)
        again = CO.propose(self.p, self.finding()["id"])["proposal"]
        self.assertEqual(self.app.commits.approve(again["id"], expected_revision=again["revision"], confirm_high_risk=False)["kind"], "success")

    def test_a_history_write_that_raises_rolls_the_correction_back(self) -> None:
        prop = CO.propose(self.p, self.finding()["id"])["proposal"]
        original = self.app.provenance.record
        def record(project, kind, **kw):
            if kind == "regulation.correction.validated":
                raise OSError("disk full")
            return original(project, kind, **kw)
        with mock.patch.object(self.app.provenance, "record", side_effect=record):
            out = self.app.commits.approve(prop["id"], expected_revision=prop["revision"], confirm_high_risk=False)
        self.assertEqual((out["kind"], self.finding()["status"], prop["status"]), ("failed", "non_compliant", "failed"))
        self.assertIn("disk full", prop["status_note"])
        self.assertEqual(self.p.model.get(self.door)["metadata"]["spadra:width"], 0.8)

    def test_the_history_binds_approval_and_outcome_to_the_proposal_digest(self) -> None:
        prop = CO.propose(self.p, self.finding()["id"])["proposal"]
        self.app.commits.approve(prop["id"], expected_revision=prop["revision"], confirm_high_risk=False, proposal_sha256=prop["sha256"])
        events = {e["kind"]: e for e in self.app.provenance.events(self.p, limit=1000)["events"]}
        for kind in ("spadra.proposal.made", "spadra.proposal.approved", "spadra.proposal.executed"):
            self.assertEqual(events[kind]["payload"]["proposal_sha256"], prop["sha256"], kind)
        self.assertEqual(events["regulation.correction.validated"]["payload"]["proposal_sha256"], prop["sha256"])
        self.assertTrue(events["spadra.proposal.executed"]["payload"]["footprint_matched_preview"])
        self.assertEqual(prop["footprint"]["changed"].count(f"model/{self.door}"), 1)

    def test_evidence_change_at_same_revision_refuses_approval(self) -> None:
        prop = CO.propose(self.p, self.finding()["id"])["proposal"]
        report = copy.deepcopy(EN.evaluate(self.p))
        report["dataset"]["verification"] = "verified_official"
        before = self.p.revision
        with mock.patch.object(EN, "evaluate", return_value=report):
            with self.assertRaises(Conflict):
                CO.preflight(self.p, prop)
        self.assertEqual(self.p.revision, before)

    def test_missing_durable_validation_record_rolls_back(self) -> None:
        prop = CO.propose(self.p, self.finding()["id"])["proposal"]
        original = self.app.provenance.record
        def record(project, kind, **kw):
            if kind == "regulation.correction.validated":
                return None
            return original(project, kind, **kw)
        with mock.patch.object(self.app.provenance, "record", side_effect=record):
            out = self.A.approve(self.p, prop["id"], expected_revision=prop["revision"])
        self.assertEqual(out["kind"], "failed")
        self.assertEqual(self.finding()["status"], "non_compliant")

    def test_an_unverified_dataset_blocks_corrections_unless_accepted(self) -> None:
        self.configure(accept_unverified=False)
        with self.assertRaises(Conflict) as cm:
            CO.preview(self.p, self.finding()["id"])
        self.assertIn("official source", str(cm.exception))

    def test_only_a_non_compliant_finding_has_a_correction(self) -> None:
        self.p.execute("model.set_property", {"id": self.door, "key": "width", "value": 1000})
        with self.assertRaises(Conflict):
            CO.preview(self.p, self.finding()["id"])
        with self.assertRaises(Exception):
            CO.preview(self.p, "doesnotexist00000")

    def test_a_height_correction_and_a_correction_the_model_refuses(self) -> None:
        self.configure(building_function="woonfunctie.andere")
        pre = CO.preview(self.p, self.finding("clear_height")["id"])
        self.assertEqual((pre["correction"]["key"], pre["correction"]["to"]), ("height", 2360.0))      # 2.3 m + the 54 mm head, rounded up to 10 mm
        self.p.execute("model.set_property", {"id": self.door, "key": "height", "value": 2100})
        self.p.execute("model.set_property", {"id": self.wall, "key": "height", "value": 2.2})
        with self.assertRaises(Conflict) as cm:
            CO.preview(self.p, self.finding("clear_height")["id"])
        self.assertIn("refuse", str(cm.exception))

    def test_the_http_flow_configure_check_correct_apply_export(self) -> None:
        api = self.api
        code, st = api.call("GET", "/api/regulation")
        self.assertEqual(code, 200)
        data = st["data"]
        self.assertEqual(data["report"]["state"], "ok")
        self.assertEqual([j["id"] for j in data["options"]["jurisdictions"]], ["NL", "AW", "US"])
        self.assertFalse([j for j in data["options"]["jurisdictions"] if j["id"] in ("AW", "US") and j["available"]])
        code, out = api.call("POST", "/api/regulation/configure", {"warning_margin": 0.1, "expected_revision": data["revision"] + 99})
        self.assertEqual(code, 409)
        code, out = api.call("POST", "/api/regulation/configure", {"warning_margin": 0.1, "expected_revision": data["revision"]})
        self.assertEqual(code, 200)
        self.assertEqual(out["data"]["config"]["warning_margin"], 0.1)
        code, chk = api.call("POST", "/api/regulation/check", {})
        self.assertEqual(code, 200)
        fid = next(f["id"] for f in chk["data"]["report"]["findings"] if f["status"] == "non_compliant" and f["rule"].endswith("clear_width"))
        self.assertIn("regulation.checked", self.kinds())
        code, again = api.call("POST", "/api/regulation/check", {})
        self.assertEqual(self.kinds().count("regulation.checked"), 1)                      # the same result is not recorded twice
        code, detail = api.call("GET", f"/api/regulation/finding/{fid}")
        self.assertEqual(code, 200)
        self.assertEqual(detail["data"]["rule"]["corrections"][0]["id"], "widen_opening")
        code, prop = api.call("POST", "/api/regulation/correct", {"finding": fid, "expected_revision": self.p.revision + 99})
        self.assertEqual(code, 409)
        rev = self.p.revision
        code, prop = api.call("POST", "/api/regulation/correct", {"finding": fid, "expected_revision": rev})
        self.assertIn(code, (200, 201))
        pid = prop["data"]["proposal"]["id"]
        self.assertEqual(self.p.revision, rev)                                             # nothing applied by asking
        code, refused = api.call("POST", "/api/regulation/apply", {"proposal": pid, "expected_revision": rev})
        self.assertEqual(code, 400, refused)                                               # an approval says which content it approves
        code, refused = api.call("POST", "/api/regulation/apply", {"proposal": pid, "expected_revision": rev, "proposal_sha256": "0" * 64})
        self.assertEqual(code, 409, refused)
        self.assertEqual(self.p.revision, rev)
        code, applied = api.call("POST", "/api/regulation/apply", {"proposal": pid, "expected_revision": rev, "proposal_sha256": prop["data"]["proposal"]["sha256"]})
        self.assertEqual(code, 200, applied)
        self.assertEqual(applied["data"]["report"]["summary"]["non_compliant"], 0)
        code, _ = api.call("POST", "/api/regulation/apply", {"proposal": "nope", "proposal_sha256": "0" * 64})
        self.assertEqual(code, 404)
        status, headers, body = api.raw("GET", "/api/regulation/export?format=csv")
        self.assertEqual(status, 200)
        self.assertIn(b"nl.bbl.4.180.1.clear_width", body)
        status, _, body = api.raw("GET", "/api/regulation/export?format=json")
        self.assertEqual(json.loads(body)["dataset"]["id"], "nl.bbl")
        code, src = api.call("GET", "/api/regulation/sources")
        self.assertEqual(code, 200)

    def test_a_non_regulation_proposal_cannot_be_applied_through_the_regulation_route(self) -> None:
        msg = self.A.propose_commands(self.p, source="assistant-test", title="t", explanation="x", steps=[{"op": "model.set_property", "params": {"id": self.door, "key": "height", "value": 2310}}],
                                      targets=[self.door])
        code, out = self.api.call("POST", "/api/regulation/apply", {"proposal": msg["proposal"]["id"]})
        self.assertEqual(code, 404)


class Performance(unittest.TestCase):
    def test_the_engine_scales_to_a_thousand_synthetic_doors(self) -> None:
        """Measured on synthetic fact sets (the model is not rebuilt a thousand times): the evaluation itself is linear and small."""
        ds = DS.select("NL", "2026-11-26")[0]
        from ..regulations import facts as FC
        facts = [FC.ElementFacts(f"d{i}", "door", f"Door {i}", None, None, {"door.clear_width_m": 0.7 + (i % 40) * 0.01, "door.clear_height_m": 2.0 + (i % 30) * 0.01}) for i in range(1000)]
        started = time.perf_counter()
        gf = {"building.function": "kantoorfunctie", "project.status": "new_build"}
        rows = [EN._apply(rule, ef, gf, ds, 0.05, False, False) for rule in ds.data["rules"] for ef in facts]
        elapsed = time.perf_counter() - started
        self.assertEqual(len(rows), 2000)
        self.assertLess(elapsed, 2.0)


# ----------------------------------------------------------------------------------------------------
# regulation safety
# Pure evidence guards; no project, geometry kernel or ledger required.
def finding(fid, status, headroom):
    return {"id": fid, "status": status, "headroom": headroom}


def report(*findings):
    return {"state": "ok", "complete": True, "config": {"enabled": True}, "dataset": {"sha256": "a", "verification": "unverified"}, "findings": list(findings)}


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.before = report(finding("target", "non_compliant", -.1), finding("other", "non_compliant", -.2))
        self.after = report(finding("target", "compliant", .01), finding("other", "non_compliant", -.2))

    def test_resolved(self):
        self.assertEqual(regressions(self.before, self.after, "target"), [])

    def test_target_unresolved(self):
        for status in ("unsupported", "not_applicable", "insufficient_data", "non_compliant"):
            with self.subTest(status=status):
                self.assertTrue(regressions(self.before, report(finding("target", status, None)), "target"))

    def test_disappearing_findings(self):
        self.assertTrue(regressions(self.before, report(finding("target", "compliant", .01)), "target"))
        self.assertTrue(regressions(self.before, report(finding("other", "compliant", .01)), "target"))

    def test_existing_violation_worsens(self):
        self.after["findings"][1]["headroom"] = -.3
        self.assertTrue(regressions(self.before, self.after, "target"))

    def test_new_violation_or_unknown(self):
        for status in ("non_compliant", "insufficient_data", "unsupported", "approaching_limit"):
            with self.subTest(status=status):
                after = copy.deepcopy(self.after)
                after["findings"].append(finding("new", status, None))
                self.assertTrue(regressions(self.before, after, "target"))

    def test_status_deterioration(self):
        self.before["findings"][1] = finding("other", "compliant", .2)
        self.after["findings"][1] = finding("other", "approaching_limit", .01)
        self.assertTrue(regressions(self.before, self.after, "target"))

    def test_incomplete_or_changed_dataset(self):
        self.after["complete"] = False
        self.assertTrue(regressions(self.before, self.after, "target"))
        self.after["complete"] = True
        self.after["dataset"]["verification"] = "verified_official"
        self.assertTrue(regressions(self.before, self.after, "target"))

    def test_fingerprint_ignores_timing_and_order_but_not_evidence(self):
        a = copy.deepcopy(self.before)
        a["revision"] = 100
        a["computed_ms"] = 30
        a["findings"].reverse()
        self.assertEqual(fingerprint(a), fingerprint(self.before))
        a["findings"][0]["headroom"] = -.3
        self.assertNotEqual(fingerprint(a), fingerprint(self.before))
        a = copy.deepcopy(self.before)
        a["dataset"]["verification"] = "verified_official"
        self.assertNotEqual(fingerprint(a), fingerprint(self.before))

    def test_model_errors_exclude_warnings_and_sort(self):
        self.assertEqual(model_errors({"issues": [{"severity": "warning", "message": "warning"},
            {"severity": "error", "category": "geometry", "ref": "b", "message": "bad"},
            {"severity": "error", "category": "geometry", "ref": "a", "message": "bad"}]}),
            [["geometry", "a", "bad"], ["geometry", "b", "bad"]])


if __name__ == "__main__":
    unittest.main()
