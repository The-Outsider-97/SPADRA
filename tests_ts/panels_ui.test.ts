// Small panels and dialogs: agents, assistance, engineering, materials, repairs, windows, curtain walls and errors.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { hasGlyph } from "../../tools/web/src/icons.js";
import { parseConstraints, parseFormulas, parseParameters } from "../src/client/agents_ui.ts";
import { MODE_LABEL, evidenceLine, kindLabel } from "../src/client/assistant.js";
import { KIND_LABEL, STATUS_LABEL, cell } from "../src/client/assistant.ts";
import { ALIGNS, DOOR_TYPES, FRAME_MATERIALS, JOINS, MODES, PANEL_MATERIALS, PANEL_TYPES } from "../src/client/curtainwall.ts";
import { resultRows } from "../src/client/engineering.js";
import { classify, oneLine, present, presentUnexpected } from "../src/client/errors.js";
import { registerSpadraGlyphs } from "../src/client/icons.js";
import { hexRgb01 } from "../src/client/palette.js";
import { shapePaths, swingPath } from "../src/client/projection.js";
import { refusalReasons, repairText, type SupervisedAnswer } from "../src/client/repair_ui.js";
import { actionById } from "../src/client/shortcuts.ts";
import { flatten, openable } from "../src/client/store.js";
import type { BeamAnalysis, PlanSymbol, TreeNode } from "../src/client/types.js";

// ----------------------------------------------------------------------------------------------------
{ // agents ui
  test("parameter lines become quantities, and a malformed line is named", () => {
    const ok = parseParameters("width = 3 m\nthickness=200 mm\n\ncount = 4");
    assert.equal(ok.error, null);
    assert.deepEqual(ok.parameters, { width: { value: 3, unit: "m" }, thickness: { value: 200, unit: "mm" }, count: 4 });
    assert.match(parseParameters("width 3 m").error ?? "", /line 1/);
    assert.match(parseParameters("a = 1\n= 2").error ?? "", /line 2/);
    assert.equal(parseParameters("x = 1,5 m").parameters["x"].value, 1.5);
  });

  test("constraints with a number and unit on the right become structured limits; expressions pass through", () => {
    const c = parseConstraints("height <= 4 m\nthickness >= 250 mm\na + b < c\nratio == 2");
    assert.equal(c.error, null);
    assert.deepEqual(c.constraints[0], { left: "height", op: "<=", right: { value: 4, unit: "m" } });
    assert.deepEqual(c.constraints[1], { left: "thickness", op: ">=", right: { value: 250, unit: "mm" } });
    assert.equal(c.constraints[2], "a + b < c");
    assert.deepEqual(c.constraints[3], { left: "ratio", op: "==", right: 2 });
    assert.match(parseConstraints("height 4").error ?? "", /line 1/);
  });

  test("formula lines need a name and an expression", () => {
    assert.deepEqual(parseFormulas("v = a * b\nw = v / 2").formulas, { v: "a * b", w: "v / 2" });
    assert.match(parseFormulas("a * b").error ?? "", /line 1/);
  });

  test("assistant labels distinguish every kind of answer the master prompt names", () => {
    for (const k of ["success", "proposal", "explanation", "analysis", "calculation", "unsupported", "failed"]) assert.ok(KIND_LABEL[k], k);
    assert.notEqual(new Set(Object.values(KIND_LABEL)).size, 1);
    for (const s of ["pending", "executed", "rejected", "cancelled", "stale", "failed"]) assert.ok(STATUS_LABEL[s], s);
    assert.equal(cell(null), "–");
    assert.equal(cell(3.2, "m"), "3.2 m");
    assert.equal(cell("X: 0 mm"), "X: 0 mm");
  });
}

// ----------------------------------------------------------------------------------------------------
{ // assistance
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
}

// ----------------------------------------------------------------------------------------------------
{ // engineering
  const answer = (over: Partial<BeamAnalysis["outputs"]> = {}): BeamAnalysis => ({
    id: "b", name: "Beam", agent: "SLAI STEM Agent", method: "m", note: "n", validation: "analytical_baseline", revision: 1,
    inputs: { span_m: 6, width_m: 0.2, depth_m: 0.4, material: "Steel", support: "simply_supported", load_type: "udl", load: 10, load_unit: "kN/m", youngs_modulus_gpa: 200, youngs_modulus_source: "x", second_moment_m4: 0.00106667, section_modulus_m3: 0.00533 },
    outputs: { max_moment_nm: { value: 45000, unit: "N*m" }, max_shear_n: { value: 30000, unit: "N" }, max_deflection_m: { value: 0.0079101, unit: "m" }, deflection_limit_m: { value: 0.016667, unit: "m" }, ...over },
    assumptions: [], details: { base_engineering_check: { demand: 0.0079101, limit: 0.016667, utilization: 0.4746, passed: true } },
  });

  test("the agent's SI results are shown in kN·m, kN and mm without changing their value", () => {
    const rows = new Map(resultRows(answer()));
    assert.equal(rows.get("Maximum bending moment"), "45 kN·m");
    assert.equal(rows.get("Maximum shear force"), "30 kN");
    assert.equal(rows.get("Maximum deflection"), "7.91 mm");
    assert.equal(rows.get("Engine deflection limit"), "16.67 mm");
    assert.equal(rows.get("Engine deflection check"), "47.5 % of the limit: within");
  });

  test("a result the agent did not provide is not shown", () => {
    const a = answer(); delete a.outputs["deflection_limit_m"]; delete a.details.base_engineering_check;
    const labels = resultRows(a).map(([k]) => k);
    assert.deepEqual(labels, ["Maximum bending moment", "Maximum shear force", "Maximum deflection"]);
  });
}

// ----------------------------------------------------------------------------------------------------
{ // materials
  test("conditional gradient HEX colors reach the shader as their actual RGB channels", () => {
    assert.deepEqual(hexRgb01("#123abc"), [18 / 255, 58 / 255, 188 / 255]);
    assert.deepEqual(hexRgb01("#fffe12"), [1, 254 / 255, 18 / 255]);
    assert.deepEqual(hexRgb01("#ee1ef2"), [238 / 255, 30 / 255, 242 / 255]);
    assert.throws(() => hexRgb01("no color"));
  });
}

// ----------------------------------------------------------------------------------------------------
{ // repair ui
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
}

// ----------------------------------------------------------------------------------------------------
{ // window ui
const TYPES = ["fixed", "casement", "tilt_turn", "awning", "hopper", "sliding_h", "sliding_v"];

test("each of the seven window types has its own picture, under the name the server sends", () => {
  registerSpadraGlyphs();
  for (const t of TYPES) assert.ok(hasGlyph(`window-${t}`), t);
});

test("a window's sliding sash draws its leaf, its track and its arrow with the same dashes as a door's", () => {
  const sym: PlanSymbol = {
    kind: "window",
    shapes: [
      { t: "poly", p: [[0, 0], [600, 0], [600, 40], [0, 40]], role: "leaf", dash: false },
      { t: "poly", p: [[600, 0], [1200, 0], [1200, 40], [600, 40]], role: "pocket", dash: true },
      { t: "line", p: [[0, -20], [1200, -20]], role: "track", dash: true },
      { t: "arrow", p: [[300, 80], [900, 80]], role: "arrow", dash: false },
    ] as PlanSymbol["shapes"],
  };
  const paths = shapePaths(sym);
  assert.equal(paths.length, 4);
  assert.deepEqual(paths.map((x) => x.dash), ["", "5 4", "10 3 2 3", ""]);
  assert.ok(paths[0]!.d.endsWith("Z"));                                  // a leaf is closed
  assert.ok(!paths[2]!.d.endsWith("Z"));                                 // a track is a line
  assert.equal((paths[3]!.d.match(/M/g) ?? []).length, 3);               // the arrow: its shaft and the two strokes of its head
});

test("a paired casement draws one swing per sash: the first in the symbol, the second in `more`", () => {
  const one = { hinge: [0, 0] as [number, number], leaf_end: [500, 0] as [number, number], radius: 500, start_angle: 0, end_angle: Math.PI / 2 };
  const sym: PlanSymbol = { kind: "window", ...one, more: [{ hinge: [1000, 0], leaf_end: [500, 0], radius: 500, start_angle: Math.PI / 2, end_angle: Math.PI }] };
  const d = swingPath(sym);
  assert.equal((d.match(/A/g) ?? []).length, 2);
  assert.equal(swingPath({ kind: "window" }), "");                         // a fixed window has no swing, and says nothing
});
}

// ----------------------------------------------------------------------------------------------------
{ // openable
  const n = (id: string, extra: Partial<TreeNode> = {}): TreeNode => ({ id, label: id, ...extra } as TreeNode);

  test("a view that the Project Browser lists three times is offered once, from its first listing", () => {
    const plan = { kind: "drawing" as const, id: "p1" };
    const tree = [
      n("views", { children: [n("model", { open: { kind: "3d", id: "m" }, view_kind: "3d" }), n("p1-view", { label: "Level 01", open: plan, view_kind: "plan" })] }),
      n("models", { children: [n("model-sgeo", { open: { kind: "3d", id: "m" } })] }),
      n("drawings", { children: [n("drawing-p1", { label: "Level 01.sdrw", open: plan })] }),
      n("levels", { children: [n("lv", { label: "Level 01", open: plan })] }),
      n("scenes", { children: [n("scene-animation", { open: { kind: "3d", id: "m", timeline: true } })] }),
    ];
    assert.deepEqual(openable(tree).map((x) => x.id), ["model", "p1-view"]);
    assert.equal(flatten(tree).filter((x) => x.open?.id === "p1").length, 3);
  });

  test("rows that open nothing are not offered", () => {
    assert.deepEqual(openable([n("a", { children: [n("b", { select: { model: "w1" } })] })]), []);
  });
}

// ----------------------------------------------------------------------------------------------------
{ // curtainwall
/** The choices the dialog offers are the choices the server accepts: read them out of curtainwall.py so the two cannot drift apart. */
const py = readFileSync(new URL("../curtainwall.py", import.meta.url), "utf8");
const tuple = (name: string): string[] => {
  const m = new RegExp(`^${name}\\s*=\\s*\\(([^)]*)\\)`, "m").exec(py);
  assert.ok(m, `${name} not found in curtainwall.py`);
  return [...(m as RegExpExecArray)[1].matchAll(/"([^"]+)"/g)].map((x) => x[1]);
};

test("the dialog's spacing rules, alignments and joins are the server's", () => {
  assert.deepEqual(MODES.map(([v]) => v), tuple("MODES"));
  assert.deepEqual(ALIGNS.map(([v]) => v), tuple("ALIGNS"));
  assert.deepEqual(JOINS.map(([v]) => v), tuple("JOINS"));
});

test("frame materials, panel types and door types are the server's", () => {
  assert.deepEqual(FRAME_MATERIALS, tuple("FRAME_MATERIALS"));
  assert.deepEqual(PANEL_TYPES, tuple("WALL_PANEL_TYPES"));          // a door only stands in a field, never as the wall's own panel setting
  assert.deepEqual(DOOR_TYPES, tuple("DOOR_TYPES"));
  assert.ok(PANEL_MATERIALS.includes("Glass"));
});

test("the curtain wall tool is a registered shortcut action", () => {
  const a = actionById("tool.curtainwall");
  assert.ok(a, "tool.curtainwall is registered");
  assert.match(a?.label ?? "", /curtain/i);
});
}

// ----------------------------------------------------------------------------------------------------
{ // errors
  const table = {
    bad_request: { category: "Input", recovery: "Check the value and try again." },
    conflict: { category: "Conflict", recovery: "Reload and try again." },
    storage_error: { category: "Storage", recovery: "Check the folder and the disk." },
    error: { category: "Unexpected", recovery: "Nothing was changed." },
  };

  test("an error code finds its own entry, then storage_*, then the default, then the built-in advice", () => {
    assert.equal(classify("conflict", table).category, "Conflict");
    assert.equal(classify("storage_full", table).category, "Storage");
    assert.equal(classify("brand_new_code", table).category, "Unexpected");
    assert.equal(classify("anything", undefined).category, "Unexpected");
    assert.match(classify("anything", {}).recovery, /Try again/);
  });

  test("the error's own hint wins over the category's advice, and its message is kept whole", () => {
    const p = present({ code: "conflict", message: "Door D01 is on sheet A101", hint: "Remove it from the sheet first" }, table);
    assert.deepEqual([p.category, p.message, p.recovery], ["Conflict", "Door D01 is on sheet A101", "Remove it from the sheet first"]);
    assert.equal(present({ code: "conflict", message: "x" }, table).recovery, "Reload and try again.");
  });

  test("a toast line reads kind, message, advice, with exactly one full stop after the message", () => {
    assert.equal(oneLine({ code: "c", category: "Input", message: "Width must be positive", recovery: "Try again." }), "Input: Width must be positive. Try again.");
    assert.equal(oneLine({ code: "c", category: "Input", message: "Width must be positive.", recovery: "Try again." }), "Input: Width must be positive. Try again.");
    assert.equal(oneLine({ code: "c", category: "Input", message: "Really?", recovery: "Say." }), "Input: Really? Say.");
  });

  test("a failure from the page itself names its cause and promises nothing it cannot know", () => {
    const p = presentUnexpected(new TypeError("Failed to fetch"), "Saving");
    assert.equal(p.code, "client");
    assert.match(p.message, /Saving failed unexpectedly \(Failed to fetch\)/);
    assert.match(presentUnexpected("boom", "That").message, /\(boom\)/);
  });
}
