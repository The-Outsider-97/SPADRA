import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { alertBox, alertDistance, regulationAlerts } from "../src/client/regulation_alerts.js";
import type { Report, Finding } from "../src/client/regulation_ui.js";
const f = (element: string, status: string, evidence_grade = "unverified", value: number | null = 1.9): Finding =>
  ({ element, status, evidence_grade, value, limit: 2.1 } as Finding);
const report = { revision: 8, state: "ok", config: { enabled: true }, findings: [
  f("a","non_compliant"), f("a","non_compliant","official"), f("b","non_compliant"), f("c","approaching_limit"), f("d","insufficient_data"), f("e","non_compliant","official",null)
]} as Report;
describe("viewport regulation alerts", () => {
  it("deduplicates element alerts and preserves evidence status", () => {
    assert.deepEqual([...regulationAlerts(report,8)], [["a","verified_rule"],["b","screening"]]);
  });
  it("rejects stale, disabled and unsupported reports", () => {
    assert.equal(regulationAlerts(report,9).size,0);
    assert.equal(regulationAlerts({...report,config:{...report.config,enabled:false}},8).size,0);
    assert.equal(regulationAlerts({...report,state:"unsupported"},8).size,0);
  });
  it("builds a world-space box and its twelve edges", () => {
    const b = alertBox([[1,2,3],[2,5,7]],0)!;
    assert.deepEqual(b.lo,[1,2,3]); assert.deepEqual(b.hi,[2,5,7]);
    assert.equal(b.triangles.length,108); assert.equal(b.edges.length,72);
  });
  it("picks a box only in the forward direction and rejects misses", () => {
    const b = alertBox([[1,2,3],[2,5,7]],0)!;
    assert.equal(alertDistance([0,3,4],[1,0,0],b),1);
    assert.equal(alertDistance([0,0,0],[1,0,0],b),null);
    assert.equal(alertDistance([3,3,4],[1,0,0],b),null);
  });
  it("rejects invalid box geometry and zero direction", () => {
    assert.equal(alertBox([]),null); assert.equal(alertBox([[Infinity,0,0]]),null);
    assert.equal(alertDistance([1,3,4],[0,0,0],alertBox([[1,2,3],[2,5,7]],0)!),null);
  });
});
