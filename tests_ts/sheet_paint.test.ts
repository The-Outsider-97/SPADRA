import { test } from "node:test";
import assert from "node:assert/strict";
import { installFakeDom, type FakeEl } from "./support/fake_dom.ts";
import type { SheetData, Viewport } from "../src/client/types.ts";

installFakeDom();
const { SheetPainter, sheetSvgText } = await import("../src/client/sheet_paint.ts");

const viewport = (extra: Partial<Viewport> = {}): Viewport => ({
  id: "v1", x: 100, y: 120, anchor: [0, 0], scale: "1:50", view: { name: "Section A" }, unit: "mm", mm_per_unit: 1, layers: [], entities: [], model: [], projection: null, section_marks: [],
  local_extent_mm: [0, -10, 60, 40], title_mm: { x: 0, y: 44, size: 5, text: "SECTION A-A  1:50" }, bounds_mm: [100, 110, 160, 160], ...extra,
}) as Viewport;
const sheet = (extra: Partial<SheetData> = {}): SheetData => ({
  id: "s1", number: "A101", name: "Ground floor", paper: "A3", scale: "1:50", revision: "01", width: 420, height: 297, project: "Demo", viewports: [viewport()], revision_number: 3,
  title_block: {}, notes: [], revisions: [], ...extra,
} as SheetData);
const SVG = (d: SheetData, print = false): FakeEl => new SheetPainter().paint(d, { print }) as unknown as FakeEl;
const texts = (root: FakeEl): FakeEl[] => root.querySelectorAll("text");

test("the sheet is drawn on its paper, in millimetres, with the frame and the title block", () => {
  const svg = SVG(sheet());
  assert.equal(svg.getAttribute("viewBox"), "0 0 420 297");
  assert.ok(svg.querySelectorAll("rect").length >= 3);
  assert.ok(texts(svg).some((t) => t.textContent === "A101"), "the drawing number is in the title block");
});

test("a viewport's title is drawn where the server measured it, above the drawing and not from the browser's own bounds", () => {
  const svg = SVG(sheet());
  const title = texts(svg).find((t) => t.textContent === "SECTION A-A  1:50");
  assert.ok(title, "the title is drawn");
  assert.equal(Number(title.getAttribute("x")), 100);                         // the viewport's x plus the title's offset
  assert.equal(Number(title.getAttribute("y")), 297 - 120 - 44);              // paper y is up, the picture's y is down
  assert.equal(title.getAttribute("font-size"), "5");
});

test("a turned viewport is turned about its own origin, and an unturned one has no transform", () => {
  const turned = SVG(sheet({ viewports: [viewport({ rot: 90 })] }));
  const wrapper = turned.querySelectorAll(":scope > g[data-viewport]")[0] as FakeEl;
  assert.equal(wrapper.getAttribute("transform"), `rotate(-90 100 ${297 - 120})`);
  const plain = SVG(sheet());
  assert.equal((plain.querySelectorAll(":scope > g[data-viewport]")[0] as FakeEl).getAttribute("transform"), null);
});

test("the sheet-name element is the sheet's own name, in the chosen font, size, colour and alignment, and only when it is visible", () => {
  const el = { visible: true, locked: false, dx: 0, dy: 0, font: "Times New Roman", size: 8, weight: "bold", style: "italic", color: "#aa0000", halign: "center", valign: "top", rotation: 0, anchor: [60, 280], rect_mm: [30, 270, 90, 280] };
  const shown = SVG(sheet({ name_element: el as SheetData["name_element"] }));
  const name = shown.querySelector('text[data-part="sheet-name"]') ?? shown.querySelectorAll("text").find((t) => t.dataset["part"] === "sheet-name");
  assert.ok(name, "the element is drawn");
  assert.equal(name.textContent, "Ground floor");
  assert.equal(name.getAttribute("font-style"), "italic");
  assert.equal(name.getAttribute("font-weight"), "700");
  assert.equal(name.getAttribute("fill"), "#aa0000");
  assert.equal(name.getAttribute("text-anchor"), "middle");
  assert.match(name.getAttribute("font-family") ?? "", /Times/);
  assert.equal(Number(name.getAttribute("x")), 60);
  const hidden = SVG(sheet({ name_element: { ...el, visible: false } as SheetData["name_element"] }));
  assert.ok(!hidden.querySelectorAll("text").some((t) => t.dataset["part"] === "sheet-name"));
  assert.ok(hidden.querySelectorAll("text").some((t) => t.textContent === "GROUND FLOOR"), "hiding the element does not change the title block's own name field");
});

test("a rotated name element turns about its anchor", () => {
  const el = { visible: true, locked: false, dx: 0, dy: 0, font: "Arial", size: 6, weight: "bold", style: "normal", color: "", halign: "left", valign: "top", rotation: 90, anchor: [20, 200], rect_mm: [10, 200, 20, 230] };
  const name = texts(SVG(sheet({ name_element: el as SheetData["name_element"] }))).find((t) => t.dataset["part"] === "sheet-name");
  assert.equal(name?.getAttribute("transform"), `rotate(-90 20 ${297 - 200})`);
});

test("what is only for the screen is drawn on screen and left out of print, and print never carries editing aids", () => {
  const changed = sheet({ status: { issued: true, state: "changed", revision: "01", changed: ["A-A"] } });
  const onScreen = SVG(changed), printed = SVG(changed, true);
  const note = (root: FakeEl): boolean => texts(root).some((t) => /Changed since revision/.test(t.textContent));
  assert.ok(note(onScreen), "the marker is on screen");
  assert.ok(!note(printed), "and not on paper");
  assert.equal(printed.querySelectorAll("[data-sheet-selection]").length, 0);
});

test("the document made for print and export has the paper's size, resolved colours and no CSS variables left", () => {
  const text = sheetSvgText(sheet({ name_element: { visible: true, locked: false, dx: 0, dy: 0, font: "Arial", size: 6, weight: "bold", style: "normal", color: "", halign: "left", valign: "top", rotation: 0, anchor: [15, 282], rect_mm: [15, 276, 60, 282] } as SheetData["name_element"] }));
  assert.match(text, /^<svg /);
  assert.match(text, /width="420mm"/);
  assert.match(text, /height="297mm"/);
  assert.match(text, /xmlns="http:\/\/www.w3.org\/2000\/svg"/);
  assert.ok(!text.includes("var(--"), "every colour is a real colour");
  assert.ok(text.includes("#1d232a") && text.includes("#ffffff"));
});
