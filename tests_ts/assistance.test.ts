import { test } from "node:test";
import assert from "node:assert/strict";
import { MODE_LABEL, evidenceLine, kindLabel } from "../src/client/assistant.js";

test("the four assistance modes are named in the order a person widens them", () => {
  assert.deepEqual(Object.keys(MODE_LABEL), ["disabled", "manual", "assisted", "proactive"]);
  assert.deepEqual(Object.values(MODE_LABEL), ["Disabled", "Manual", "Assisted", "Proactive"]);
});

test("a kind of finding or proposal reads as words", () => {
  assert.equal(kindLabel("model check:hosting"), "Model check · hosting");
  assert.equal(kindLabel("proposal:set_property"), "Proposal · set property");
  assert.equal(kindLabel("plain"), "Plain");
});

test("counts say nothing until there is enough evidence, then a share", () => {
  assert.equal(evidenceLine({ useful: 1, not_useful: 1, useful_rate: null, evidence: "too few decisions (2 of 3)" }), "1 useful · 1 not useful · too few decisions (2 of 3)");
  assert.equal(evidenceLine({ useful: 3, not_useful: 1, useful_rate: 0.75, evidence: "enough" }), "3 useful · 1 not useful · 75% useful");
});
