import { test } from "node:test";
import assert from "node:assert/strict";
import { refusalReasons, repairText, type SupervisedAnswer } from "../src/client/repair_ui.js";

const refused: SupervisedAnswer = {
  status: "needs_confirmation", committed: false,
  diagnostics: [
    { code: "preflight.sliver_risk", severity: "warning", message: "the plane passes 1e-08 m from a vertex" },
    { code: "kernel.degenerate_triangle", severity: "error", message: "degenerate or overflowing mesh triangle", hint: "The cutting plane passes within a hair of a vertex" },
    { code: "repair.proposed", severity: "warning", message: "a repair was found" }],
  proposal: { id: "abc", kind: "move_cutting_plane", shift_m: -3.125e-06, max_shift_m: 0.0001 },
};

test("the reasons are the kernel's own refusal and its explanation, not warnings or repair notices", () => {
  assert.deepEqual(refusalReasons(refused), ["degenerate or overflowing mesh triangle: The cutting plane passes within a hair of a vertex"]);
});

test("the server's own list of what was wrong wins over the general diagnostics", () => {
  const withWrong: SupervisedAnswer = { ...refused, wrong: [{ code: "execution.refused", severity: "error", message: "nothing is left on the kept side" }] };
  assert.deepEqual(refusalReasons(withWrong), ["nothing is left on the kept side"]);
});

test("a repair says how far it moves the plane and how far it may", () => {
  const text = repairText(refused.proposal!);
  assert.match(text, /^move the cutting plane −0\.00313 mm along its normal \(at most 0\.1 mm is allowed\)/);
  assert.match(repairText({ ...refused.proposal!, shift_m: 0.00002 }), /\+0\.02 mm/);
});

test("an unknown kind of repair is described in the server's words, never invented", () => {
  assert.equal(repairText({ id: "x", kind: "something_else", shift_m: 0, max_shift_m: 0, effect: "it nudges a vertex" }), "it nudges a vertex");
});
