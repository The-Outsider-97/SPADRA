import { test } from "node:test";
import assert from "node:assert/strict";
import * as E from "../src/client/sheet_edit.ts";
import type { SheetData, Viewport } from "../src/client/types.ts";

const vp = (id: string, x: number, y: number, ext: [number, number, number, number], extra: Partial<Viewport> = {}): Viewport => {
  const rot = extra.rot ?? 0;
  const base = { id, x, y, anchor: [0, 0], scale: "1:50", view: { name: id }, local_extent_mm: ext, ...extra } as Viewport;
  const c = E.corners(base);
  return { ...base, bounds_mm: [Math.min(...c.map((p) => p[0])), Math.min(...c.map((p) => p[1])), Math.max(...c.map((p) => p[0])), Math.max(...c.map((p) => p[1]))], rot } as Viewport;
};
const sheet = (viewports: Viewport[], extra: Partial<SheetData> = {}): SheetData => ({
  id: "s", number: "A-101", name: "Plans", paper: "A3", scale: "1:50", revision: "", width: 420, height: 297, project: "p", viewports, revision_number: 1,
  area_mm: [15, 15, 405, 282], frame_mm: [10, 10, 410, 287], reserved_mm: [{ name: "title block", rect: [225, 15, 405, 81] }], guides: [], ...extra,
} as SheetData);

test("a viewport is picked where it is drawn, and the one drawn last wins", () => {
  const d = sheet([vp("a", 50, 50, [0, 0, 100, 80]), vp("b", 100, 70, [0, 0, 100, 80])]);
  assert.equal(E.hitViewport(d, 60, 60)?.id, "a");
  assert.equal(E.hitViewport(d, 120, 100)?.id, "b");
  assert.equal(E.hitViewport(d, 5, 5), null);
});

test("a turned viewport is hit inside its turned outline, not in its bounding box", () => {
  const turned = vp("t", 200, 100, [0, 0, 100, 10], { rot: 45 });
  const d = sheet([turned]);
  const inside = E.toPaper(turned, 50, 5);
  assert.equal(E.hitViewport(d, inside[0], inside[1])?.id, "t");
  const b = turned.bounds_mm as E.Rect;
  assert.equal(E.hitViewport(d, b[0] + 1, b[3] - 1), null, "the corner of the bounding box of a diagonal strip is empty paper");
  const [lx, ly] = E.toLocal(turned, inside[0], inside[1]);
  assert.ok(Math.abs(lx - 50) < 1e-9 && Math.abs(ly - 5) < 1e-9);
});

test("dragging to the right takes what lies wholly inside, to the left what it touches", () => {
  const d = sheet([vp("a", 20, 20, [0, 0, 50, 50]), vp("b", 100, 20, [0, 0, 50, 50])], { name_element: { visible: true, rect_mm: [20, 270, 60, 280] } as SheetData["name_element"] });
  assert.deepEqual(E.marquee(d, [10, 10], [80, 90]), ["a"]);
  assert.deepEqual(E.marquee(d, [10, 10], [110, 90]).sort(), ["a"], "b is only partly inside");
  assert.deepEqual(E.marquee(d, [110, 90], [10, 10]).sort(), ["a", "b"], "from the right it takes what it touches");
  assert.deepEqual(E.marquee(d, [10, 265], [100, 285]), [E.NAME_ID], "the sheet name is selectable");
});

test("click, Ctrl-click and Shift-click change the selection as people expect", () => {
  assert.deepEqual(E.clicked([], "a", false), ["a"]);
  assert.deepEqual(E.clicked(["a"], "b", false), ["b"]);
  assert.deepEqual(E.clicked(["a", "b"], "a", false), ["a", "b"], "pressing on one of several keeps the group, so it can be dragged");
  assert.deepEqual(E.clicked(["a"], "b", true), ["a", "b"]);
  assert.deepEqual(E.clicked(["a", "b"], "a", true), ["b"]);
  assert.deepEqual(E.clicked(["a"], null, false), []);
  assert.deepEqual(E.clicked(["a"], null, true), ["a"]);
});

test("a dragged viewport snaps its edge to another viewport's edge and reports the line", () => {
  const d = sheet([vp("a", 20, 20, [0, 0, 100, 80]), vp("b", 200, 20, [0, 0, 100, 80])]);
  const lines = E.snapLines(d, new Set(["b"]), E.DEFAULT_SNAP);
  const dragged: E.Rect = [121.5, 21, 221.5, 101];                        // 1.5 mm to the right of a's right edge at 120
  const pull = E.snapMove(dragged, lines, E.DEFAULT_SNAP);
  assert.ok(Math.abs(pull.dx + 1.5) < 1e-9, `pulled ${pull.dx}`);
  assert.ok(pull.guides.some((g) => g.axis === "x" && g.at === 120));
  assert.ok(Math.abs(pull.dy + 1) < 1e-9, "its bottom edge lines up with a's bottom edge at 20");
});

test("Alt, a switched-off snap and a distance beyond the tolerance all leave the drag alone", () => {
  const d = sheet([vp("a", 20, 20, [0, 0, 100, 80])]);
  const lines = E.snapLines(d, new Set(), E.DEFAULT_SNAP);
  const r: E.Rect = [121.5, 21, 150, 40];
  assert.deepEqual(E.snapMove(r, lines, E.DEFAULT_SNAP, true), { dx: 0, dy: 0, guides: [] });
  assert.deepEqual(E.snapMove(r, lines, { ...E.DEFAULT_SNAP, enabled: false }), { dx: 0, dy: 0, guides: [] });
  const far = E.snapMove([160, 150, 190, 170], lines, { ...E.DEFAULT_SNAP, tolerance: 1 });
  assert.equal(far.guides.length, 0);
});

test("the grid acts only where nothing nearer pulls, and guides pull when enabled", () => {
  const d = sheet([], { guides: [{ id: "g", axis: "x", at: 200 }] });
  const lines = E.snapLines(d, new Set(), { ...E.DEFAULT_SNAP, grid: 10 });
  const onGuide = E.snapMove([201, 100, 231, 130], lines, { ...E.DEFAULT_SNAP, grid: 10 });
  assert.ok(Math.abs(onGuide.dx + 1) < 1e-9);
  assert.ok(onGuide.guides.some((g) => g.label === "guide"));
  const noGuides = E.snapLines(d, new Set(), { ...E.DEFAULT_SNAP, guides: false, grid: 10 });
  assert.ok(!noGuides.xs.some((l) => l.label === "guide"));
  const grid = E.snapMove([103.2, 57.4, 133.2, 87.4], { xs: [], ys: [] }, { ...E.DEFAULT_SNAP, grid: 5 });
  assert.ok(Math.abs(grid.dx - 1.8) < 1e-9, `grid dx ${grid.dx}`);                    // 103.2 goes to 105
  assert.ok(Math.abs(grid.dy + 2.4) < 1e-9, `grid dy ${grid.dy}`);                    // 57.4 goes to 55
});

test("the sheet's margin, centre and reserved regions are snap lines; what is being dragged is not", () => {
  const d = sheet([vp("a", 20, 20, [0, 0, 100, 80])]);
  const lines = E.snapLines(d, new Set(["a"]), E.DEFAULT_SNAP);
  assert.ok(lines.xs.some((l) => l.at === 15 && l.label === "margin"));
  assert.ok(lines.xs.some((l) => l.at === 210 && l.label === "centre of the sheet"));
  assert.ok(lines.xs.some((l) => l.at === 225 && l.label === "title block"));
  assert.ok(!lines.xs.some((l) => l.at === 120), "its own right edge is not a line to snap to");
});

test("spacing indicators measure the clear gap to the nearest neighbour that faces the dragged rectangle", () => {
  const rect: E.Rect = [100, 100, 150, 140];
  const gaps = E.gaps(rect, [{ id: "left", rect: [20, 90, 90, 150] }, { id: "far-left", rect: [0, 90, 10, 150] }, { id: "above", rect: [110, 160, 140, 200] }, { id: "diagonal", rect: [200, 200, 250, 250] }]);
  const left = gaps.find((g) => g.axis === "x" && g.other === "left");
  assert.ok(left && Math.abs(left.size - 10) < 1e-9 && left.from === 90 && left.to === 100);
  const above = gaps.find((g) => g.axis === "y");
  assert.ok(above && Math.abs(above.size - 20) < 1e-9 && above.other === "above");
  assert.ok(!gaps.some((g) => g.other === "diagonal" || g.other === "far-left"));
});

test("overlapping viewports are named, touching ones are not overlapping", () => {
  const found = E.overlapping([{ id: "a", rect: [0, 0, 10, 10] }, { id: "b", rect: [5, 5, 15, 15] }, { id: "c", rect: [15, 0, 25, 10] }]);
  assert.deepEqual([...found].sort(), ["a", "b"]);
});

test("nudging: 1 mm, a tenth with Shift, ten with Ctrl, in the direction of the arrow (y is up on the sheet)", () => {
  assert.equal(E.nudgeStep({ shiftKey: false, ctrlKey: false, metaKey: false }), 1);
  assert.equal(E.nudgeStep({ shiftKey: true, ctrlKey: false, metaKey: false }), 0.1);
  assert.equal(E.nudgeStep({ shiftKey: false, ctrlKey: true, metaKey: false }), 10);
  assert.deepEqual(E.nudgeDelta("ArrowUp", 1), [0, 1]);
  assert.deepEqual(E.nudgeDelta("ArrowLeft", 10), [-10, 0]);
  assert.equal(E.nudgeDelta("a", 1), null);
});

test("the turning handle follows the pointer around the middle and snaps to steps of 15 degrees", () => {
  const centre: [number, number] = [100, 100];
  assert.equal(E.rotationFromPointer(centre, [100, 150], [150, 100], 0, 15), 90);
  assert.equal(E.rotationFromPointer(centre, [100, 150], [150, 100], 10, 0), 100);
  assert.equal(E.rotationFromPointer(centre, [150, 100], [100, 150], 0, 15), -90);
  assert.equal(E.rotationFromPointer(centre, [153, 120], [150, 100], 0, 15), 15, "about 21 degrees snaps to 15");
  assert.equal(E.normaliseAngle(270), -90);
  assert.equal(E.normaliseAngle(-190), 170);
});

test("what the selection occupies is the union of its parts, the sheet name included", () => {
  const d = sheet([vp("a", 20, 20, [0, 0, 50, 50]), vp("b", 100, 40, [0, 0, 50, 50])], { name_element: { visible: true, rect_mm: [20, 270, 60, 280] } as SheetData["name_element"] });
  assert.deepEqual(E.selectionRect(d, ["a", "b"]), [20, 20, 150, 90]);
  assert.deepEqual(E.selectionRect(d, ["a", E.NAME_ID]), [20, 20, 70, 280]);
  assert.equal(E.selectionRect(d, []), null);
});
