"""Pure evidence guards; no project, geometry kernel or ledger required."""
import copy
import unittest
from ..regulations.safety import fingerprint, model_errors, regressions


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
