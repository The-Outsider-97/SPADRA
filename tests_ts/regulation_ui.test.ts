// Regulation results in the client: the list and the marks on the views.
import assert from "node:assert/strict";
import { describe, it, test } from "node:test";
import { alsoAffects } from "../src/client/assistant.js";
import { rgba, withAlpha } from "../src/client/palette.js";
import { ALERT_STYLE, alertBox, alertColor, alertDistance, alertFillAlpha, regulationAlerts } from "../src/client/regulation_alerts.js";
import { STATUS_TEXT, mm, percent, settingsPatch, statusKey, visibleFindings, type Finding, type Report } from "../src/client/regulation_ui.js";

// ----------------------------------------------------------------------------------------------------
{ // regulation ui
const f = (id: string, status: string, name: string): Finding => ({ id, rule: "r", title: "t", citation: "c", element: id, element_name: name, level_name: null, unit: "m", status,
  explanation: "", value: 0.8, limit: 0.85, headroom: -0.05, assumptions: [], evidence_grade: "unverified", needs: [], correctable: false, correction_note: null, dataset: { id: "d", version: "1" } });

test("the findings list puts the worst status first and the filter keeps only what was asked for", () => {
  const all = [f("a", "compliant", "Door B"), f("b", "non_compliant", "Door Z"), f("c", "approaching_limit", "Door A"), f("d", "non_compliant", "Door C")];
  assert.deepEqual(visibleFindings(all, "all").map((x) => x.id), ["d", "b", "c", "a"]);
  assert.deepEqual(visibleFindings(all, "attention").map((x) => x.id), ["d", "b", "c"]);
  assert.deepEqual(visibleFindings(all, "compliant").map((x) => x.id), ["a"]);
});

test("metres are shown as millimetres and other units as they are", () => {
  assert.equal(mm(0.792, "m"), "792 mm");
  assert.equal(mm(null, "m"), "–");
  assert.equal(mm(2.3, "m²"), "2.3 m²");
  assert.equal(percent(0.05), "5%");
});

test("the settings patch stores the margin as a fraction, sends the revision, and refuses a margin that is not a percentage", () => {
  const form = { enabled: true, jurisdiction: "NL", status: "", fn: "kantoor", date: "", marginPercent: "5", acceptUnverified: false };
  assert.deepEqual(settingsPatch(form, 7), { expected_revision: 7, enabled: true, jurisdiction: "NL", project_status: null, building_function: "kantoor", reference_date: null, warning_margin: 0.05, accept_unverified: false });
  assert.throws(() => settingsPatch({ ...form, marginPercent: "75" }, 7), /between 0 and 50/);
  assert.throws(() => settingsPatch({ ...form, marginPercent: "abc" }, 7), /between 0 and 50/);
});

test("history kinds are shown in words, an unknown kind as it is, and the detail is one short line", async () => {
  const { eventText, eventDetail } = await import("../src/client/regulation_ui.js");
  assert.equal(eventText("spadra.proposal.executed"), "Correction applied");
  assert.equal(eventText("something.new"), "something.new");
  assert.equal(eventDetail({ payload: { label: "Set width", op: "model.set_property" } }), "Set width");
  assert.equal(eventDetail({ payload: {} }), "");
  assert.equal(eventDetail({ payload: { title: "x".repeat(500) } }).length, 160);
});

test("only figures checked against the official text may say a rule is met or not", () => {
  for (const status of ["compliant", "non_compliant"]) {
    assert.match(STATUS_TEXT[statusKey(status, "unverified")]!, /[Uu]nverified screening/);
    assert.match(STATUS_TEXT[statusKey(status, undefined)]!, /[Uu]nverified screening/);
    assert.match(STATUS_TEXT[statusKey(status, "official")]!, /checked rule/);
  }
  assert.equal(statusKey("insufficient_data", "unverified"), "insufficient_data");
});

test("what a proposal reaches beyond the named elements is put in words, and nothing is said when it reaches nothing else", () => {
  assert.equal(alsoAffects({}), "");
  assert.equal(alsoAffects({ also_affects: [{ name: "Door 1", effect: "removed" }] }), "This also reaches: Door 1 (removed).");
  assert.match(alsoAffects({ also_affects: Array.from({ length: 9 }, (_, i) => ({ name: `W${i}`, effect: "changed" })) }), /W5 \(changed\) and 3 more\./);
});
}

// ----------------------------------------------------------------------------------------------------
{ // regulation alerts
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
  it("builds a box and its twelve edges around axis-aligned geometry", () => {
    const b = alertBox([[1,2,3],[2,2,3],[2,5,3],[1,5,3],[1,2,7],[2,2,7],[2,5,7],[1,5,7]],0)!;
    assert.deepEqual(b.lo,[1,2,3]); assert.deepEqual(b.hi,[2,5,7]);
    assert.deepEqual(b.u,[1,0]);
    assert.equal(b.triangles.length,108); assert.equal(b.edges.length,72);
  });
  it("fits a rotated element with a box that turns with it, not a loose world-axis box", () => {
    const a = Math.PI / 5, c = Math.cos(a), s = Math.sin(a), at = (x: number, y: number, z: number): [number, number, number] => [x * c - y * s + 4, x * s + y * c - 2, z];
    const verts = [at(0,0,0), at(3,0,0), at(3,0.2,0), at(0,0.2,0), at(0,0,2), at(3,0,2), at(3,0.2,2), at(0,0.2,2)];
    const b = alertBox(verts, 0)!;
    const along = Math.abs(b.u[0] * c + b.u[1] * s), across = Math.abs(-b.u[0] * s + b.u[1] * c);
    assert.ok(Math.abs(along - 1) < 1e-9 || Math.abs(across - 1) < 1e-9, "the box takes the element's own direction (or its quarter turn)");
    const [short, long] = [b.half[0], b.half[1]].sort((x, y) => x - y) as [number, number];
    assert.ok(Math.abs(long - 1.5) < 1e-9 && Math.abs(short - 0.1) < 1e-9 && Math.abs(b.half[2] - 1) < 1e-9);
    const world = (b.hi[0] - b.lo[0]) * (b.hi[1] - b.lo[1]), mine = 4 * b.half[0] * b.half[1];
    assert.ok(mine < world / 4, "far tighter than a box on the world axes");
  });
  it("winds every face counter-clockwise seen from outside, so culling keeps the near side", () => {
    const b = alertBox([[0,0,0],[2,1,0],[0,0,3],[2,1,3],[2,0,0],[0,1,3]], 0.01)!;
    for (let t = 0; t < b.triangles.length; t += 9) {
      const p = [0,1,2].map((k) => b.triangles.slice(t + 3 * k, t + 3 * k + 3));
      const e1 = p[1]!.map((v, i) => v - p[0]![i]!), e2 = p[2]!.map((v, i) => v - p[0]![i]!);
      const n = [e1[1]! * e2[2]! - e1[2]! * e2[1]!, e1[2]! * e2[0]! - e1[0]! * e2[2]!, e1[0]! * e2[1]! - e1[1]! * e2[0]!];
      const mid = p[0]!.map((v, i) => (v + p[1]![i]! + p[2]![i]!) / 3 - b.centre[i]!);
      assert.ok(n[0]! * mid[0]! + n[1]! * mid[1]! + n[2]! * mid[2]! > 0, "normal points away from the centre");
    }
  });
  it("picks a box only in the forward direction and rejects misses", () => {
    const b = alertBox([[1,2,3],[2,2,3],[2,5,3],[1,5,3],[1,2,7],[2,2,7],[2,5,7],[1,5,7]],0)!;
    assert.ok(Math.abs(alertDistance([0,3,4],[1,0,0],b)! - 1) < 1e-9);
    assert.equal(alertDistance([0,0,0],[1,0,0],b),null);
    assert.equal(alertDistance([3,3,4],[1,0,0],b),null);
  });
  it("picks a rotated box where the element is and not in the empty corner of its world bounds", () => {
    const a = Math.PI / 4, c = Math.cos(a), s = Math.sin(a), at = (x: number, y: number, z: number): [number, number, number] => [x * c - y * s, x * s + y * c, z];
    const b = alertBox([at(0,0,0), at(4,0,0), at(4,0.2,0), at(0,0.2,0), at(0,0,1), at(4,0,1), at(4,0.2,1), at(0,0.2,1)], 0)!;
    const onWall = at(2, 0.1, 0.5), corner: [number, number, number] = [b.hi[0] - 0.05, b.lo[1] + 0.05, 0.5];
    assert.ok(alertDistance([onWall[0], onWall[1], 5], [0,0,-1], b) !== null);
    assert.equal(alertDistance([corner[0], corner[1], 5], [0,0,-1], b), null);
  });
  it("rejects invalid box geometry and zero direction", () => {
    assert.equal(alertBox([]),null); assert.equal(alertBox([[Infinity,0,0]]),null);
    assert.equal(alertDistance([1,3,4],[0,0,0],alertBox([[1,2,3],[2,2,3],[2,5,3],[1,5,3],[1,2,7],[2,2,7],[2,5,7],[1,5,7]],0)!),null);
  });
  it("uses one fill opacity for both viewers: 0.25, kept inside a visible range", () => {
    assert.equal(alertFillAlpha(), 0.25);
    const saved = ALERT_STYLE.fillAlpha;
    try { ALERT_STYLE.fillAlpha = 5; assert.equal(alertFillAlpha(), 0.9); ALERT_STYLE.fillAlpha = NaN; assert.equal(alertFillAlpha(), 0.25); } finally { ALERT_STYLE.fillAlpha = saved; }
  });
});

describe("viewport regulation alert colours", () => {
  it("reach both viewers as the amber and yellow they are defined as, not a fallback grey", () => {
    for (const [kind, want] of [["screening", [196, 123, 0]], ["verified_rule", [255, 212, 0]]] as const) {
      assert.deepEqual(rgba(alertColor(kind)).slice(0, 3).map((c) => Math.round(c * 255)), want);                 // what the 3D view hands to WebGL
      assert.equal(withAlpha(alertColor(kind), alertFillAlpha()), `rgba(${want.join(", ")}, 0.25)`);              // what the plan fills with
    }
  });
  it("reads the colour forms style sheets use", () => {
    assert.deepEqual(rgba("#fff"), [1, 1, 1, 1]);
    assert.deepEqual(rgba(" #000000 "), [0, 0, 0, 1]);
    assert.deepEqual(rgba("#ff000080").map((c) => Math.round(c * 255)), [255, 0, 0, 128]);
    assert.deepEqual(rgba("rgb(255, 255, 255)"), [1, 1, 1, 1]);
    assert.deepEqual(rgba("not a colour"), [0.1, 0.1, 0.12, 1]);
  });
});
}
