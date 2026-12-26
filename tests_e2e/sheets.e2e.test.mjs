// Sheets in a real browser: arranging, dragging viewports and the sheet name, one Undo for one gesture, locks, stale previews, the keyboard, and the PDF of sheets of different sizes.
import { after, before, describe, it } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { openSession } from "./support/session.mjs";

const SHOTS = process.env.SPADRA_E2E_SHOTS;
let s, page, sheet, plan;
const data = (id = sheet) => s.api(`/sheet/${id}`);
const shot = async (name) => { if (SHOTS) { mkdirSync(SHOTS, { recursive: true }); await page.screenshot({ path: join(SHOTS, `${name}.png`) }); } };
const places = async (id = sheet) => { const d = await data(id); return { vps: Object.fromEntries(d.viewports.map((v) => [v.id, [v.x, v.y, v.rot ?? 0, v.scale]])), name: [d.name_element.dx, d.name_element.dy] }; };
/** Paper millimetres (y up) to the screen, through the SVG's own matrix. */
const at = async ([x, y], id = sheet) => { const h = (await data(id)).height; return page.evaluate(([px, py]) => { const svg = document.querySelector(".sheet-wrap svg"); const p = new DOMPoint(px, py).matrixTransform(svg.getScreenCTM()); return [p.x, p.y]; }, [x, h - y]); };
const middle = (r) => [(r[0] + r[2]) / 2, (r[1] + r[3]) / 2];
const hits = (a, b, gap = 0) => a[0] < b[2] + gap && b[0] < a[2] + gap && a[1] < b[3] + gap && b[1] < a[3] + gap;
const click = async (point, key) => { const [x, y] = await at(point); if (key) await page.keyboard.down(key); await page.mouse.click(x, y); if (key) await page.keyboard.up(key); };
const drag = async (from, delta) => {
  const [x, y] = await at(from), [tx, ty] = await at([from[0] + delta[0], from[1] + delta[1]]);
  await page.mouse.move(x, y); await page.mouse.down();
  await page.keyboard.down("Alt");                                                             // no snapping: the drop is exactly where the pointer goes
  await page.mouse.move((x + tx) / 2, (y + ty) / 2, { steps: 4 }); await page.mouse.move(tx, ty, { steps: 4 });
  await page.mouse.up(); await page.keyboard.up("Alt");
};
const openSheet = async (number) => { await page.getByRole("treeitem", { name: new RegExp(`^${number}`) }).first().dblclick(); await page.waitForSelector(".sheet-wrap svg [data-viewport]"); await s.settle(); };
const tool = (name) => page.locator(".ribbon").getByRole("button", { name, exact: true }).click();
const modelTab = () => page.getByRole("tab", { name: "Model", exact: true }).click();

before(async () => {
  s = await openSession(); page = s.page;
  await s.newProject();
  const tree = await s.api("/project/tree"), level = tree.levels[0].id;
  const room = [[0, 0], [8000, 0], [8000, 5000], [0, 5000]];
  for (let i = 0; i < 4; i++) await s.cmd("model.add_wall", { start: room[i], end: room[(i + 1) % 4], level, thickness: 250, height: 3.2 });
  const views = Object.fromEntries(tree.tree.sections[0].children.flatMap((g) => g.children).map((n) => [n.label, n.id]));
  plan = views["Level 01"];
  sheet = (await s.cmd("sheet.create", { number: "A101", name: "Plattegrond Łódź ≤ 1:100" })).id;
  for (const label of ["Level 01", "South", "East"]) await s.cmd("sheet.place_view", { id: sheet, view_id: views[label], scale: "1:100", x: 60, y: 60 });
  const second = (await s.cmd("sheet.create", { number: "A201", name: "Gevel" })).id;
  await s.cmd("sheet.set", { id: second, key: "paper", value: "A3 Portrait" });
  await s.cmd("sheet.place_view", { id: second, view_id: views["North"], scale: "1:100", x: 40, y: 100 });
  await s.cmd("sheet.set_name_element", { id: sheet, visible: true });
  await page.reload();
  await page.getByRole("treeitem", { name: /^A101/ }).first().waitFor();
  await openSheet("A101");
  await modelTab();
});
after(async () => { await s?.close(); });

describe("sheets in a browser", () => {
  it("previews an arrangement without moving anything, and Cancel leaves the sheet as it was", async () => {
    const start = await places(), revision = (await s.api("/project/properties")).revision;
    await tool("Arrange");
    const panel = page.getByRole("dialog", { name: "Arrange the sheet" });
    await panel.waitFor();
    await s.until(() => panel.getByRole("button", { name: "Apply" }).isEnabled(), "a plan is ready");
    await shot("sheet_arrange_preview");
    assert.deepEqual(await places(), start);
    await panel.getByRole("button", { name: "Cancel", exact: true }).click();
    await panel.waitFor({ state: "detached" });
    assert.deepEqual(await places(), start);
    assert.equal((await s.api("/project/properties")).revision, revision);
  });

  it("applies it: nothing overlaps anything on the paper, no scale changed, a locked viewport did not move, one Undo", async () => {
    const d0 = await data(), locked = d0.viewports[0].id;
    await s.cmd("sheet.set_viewport", { id: sheet, viewport: locked, key: "locked", value: true });
    await page.reload(); await page.getByRole("treeitem", { name: /^A101/ }).first().waitFor(); await openSheet("A101"); await modelTab();
    const start = await places();
    await tool("Arrange");
    const panel = page.getByRole("dialog", { name: "Arrange the sheet" });
    await s.until(() => panel.getByRole("button", { name: "Apply" }).isEnabled(), "a plan is ready");
    assert.doesNotMatch(await panel.innerText(), /Still to look at/, "what the plan moves away is not called a remaining problem");
    await panel.getByRole("button", { name: "Apply" }).click();
    await s.until(async () => JSON.stringify(await places()) !== JSON.stringify(start), "the arrangement is applied");
    await panel.waitFor({ state: "detached" });
    const d = await data(), now = await places();
    assert.deepEqual(now.vps[locked], start.vps[locked]);
    for (const id of Object.keys(now.vps)) assert.deepEqual(now.vps[id].slice(2), start.vps[id].slice(2), "rotation and scale are untouched");
    const rects = [...d.viewports.map((v) => v.bounds_mm), d.name_element.rect_mm, [d.width - 10 - 180, 10, d.width - 10, 10 + 66]];
    for (let i = 0; i < rects.length; i++) for (let j = i + 1; j < rects.length; j++) assert.ok(!hits(rects[i], rects[j]), `${i} and ${j} overlap: ${rects[i]} / ${rects[j]}`);
    await shot("sheet_arranged");
    await page.locator(".sheet-wrap").focus(); await page.keyboard.press("Control+z");
    await s.until(async () => JSON.stringify(await places()) === JSON.stringify(start), "one Undo takes the whole arrangement back");
    await page.keyboard.press("Control+y");
    await s.until(async () => JSON.stringify(await places()) === JSON.stringify(now), "and Redo brings it back");
    await s.cmd("sheet.set_viewport", { id: sheet, viewport: locked, key: "locked", value: false });
  });

  it("refuses a preview made for a sheet that has changed since, and moves nothing", async () => {
    await s.cmd("sheet.set_viewport", { id: sheet, viewport: (await data()).viewports[1].id, key: "x", value: 65 });
    await s.cmd("sheet.set_viewport", { id: sheet, viewport: (await data()).viewports[2].id, key: "x", value: 65 });
    await page.reload(); await page.getByRole("treeitem", { name: /^A101/ }).first().waitFor(); await openSheet("A101"); await modelTab();
    await tool("Arrange");
    const panel = page.getByRole("dialog", { name: "Arrange the sheet" });
    await s.until(() => panel.getByRole("button", { name: "Apply" }).isEnabled(), "a plan is ready");
    const other = (await data()).viewports[0];
    await s.cmd("sheet.set_viewport", { id: sheet, viewport: other.id, key: "y", value: other.y + 3 });       // another window changes the sheet under the open preview
    const changed = await places();
    await panel.getByRole("button", { name: "Apply" }).click(); await s.settle(); await s.settle();
    assert.deepEqual(await places(), changed);
    await panel.getByRole("button", { name: "Cancel", exact: true }).click().catch(() => undefined);
  });

  it("drags the sheet name, and a drag of the name with a viewport is one change and one Undo", async () => {
    await page.reload(); await page.getByRole("treeitem", { name: /^A101/ }).first().waitFor(); await openSheet("A101"); await modelTab();
    const start = await places();
    await drag(middle((await data()).name_element.rect_mm), [12, -8]);
    const moved = await s.until(async () => { const p = await places(); return p.name[0] !== start.name[0] && p; }, "the name moved");
    assert.ok(Math.abs(moved.name[0] - start.name[0] - 12) < 0.6 && Math.abs(moved.name[1] - start.name[1] + 8) < 0.6, `${moved.name}`);
    assert.deepEqual(moved.vps, start.vps);

    const d = await data(), vp = d.viewports[2], before = await places(), revision = (await s.api("/project/properties")).revision;
    await s.settle();                                                                          // the project knows before the page has drawn it
    await click(middle(d.name_element.rect_mm));
    await click(middle(vp.content_mm), "Shift"); await s.settle();
    await shot("sheet_mixed_selection");
    await drag(middle(d.name_element.rect_mm), [15, -10]);
    const after = await s.until(async () => { const p = await places(); return p.name[0] !== before.name[0] && p; }, "both moved");
    const dv = [after.vps[vp.id][0] - before.vps[vp.id][0], after.vps[vp.id][1] - before.vps[vp.id][1]], dn = [after.name[0] - before.name[0], after.name[1] - before.name[1]];
    assert.ok(Math.abs(dv[0] - dn[0]) < 1e-6 && Math.abs(dv[1] - dn[1]) < 1e-6, `they move together: ${dv} / ${dn}`);
    assert.equal((await s.api("/project/properties")).revision, revision + 1, "one change");
    await page.locator(".sheet-wrap").focus(); await page.keyboard.press("Control+z");
    await s.until(async () => JSON.stringify(await places()) === JSON.stringify(before), "one Undo puts both back");
    await page.keyboard.press("Control+y");
    await s.until(async () => JSON.stringify(await places()) === JSON.stringify(after), "one Redo moves both again");
  });

  it("does not move a locked viewport by dragging, and turns or locks several as one change", async () => {
    const d = await data(), [a, , c] = d.viewports;
    await s.cmd("sheet.set_viewport", { id: sheet, viewport: a.id, key: "locked", value: true });
    await page.reload(); await page.getByRole("treeitem", { name: /^A101/ }).first().waitFor(); await openSheet("A101"); await modelTab();
    const start = await places();
    await drag(middle((await data()).viewports[0].content_mm), [30, 0]); await s.settle();
    assert.deepEqual((await places()).vps[a.id], start.vps[a.id]);
    await s.cmd("sheet.set_viewport", { id: sheet, viewport: a.id, key: "locked", value: false });
    await page.reload(); await page.getByRole("treeitem", { name: /^A101/ }).first().waitFor(); await openSheet("A101"); await modelTab();
    const rev = async () => (await s.api("/project/properties")).revision, r0 = await rev();
    await page.locator(".sheet-wrap").focus(); await page.keyboard.press("Escape"); await page.keyboard.press("Control+a");
    await tool("Lock");
    await s.until(async () => (await data()).viewports.every((v) => v.locked), "all are locked");
    assert.equal(await rev(), r0 + 1, "locking all of them is one change");
    await page.keyboard.press("Control+z");
    await s.until(async () => (await data()).viewports.every((v) => !v.locked), "and one Undo");
    assert.ok(c);
  });

  it("nudges with the arrow keys from the keyboard alone", async () => {
    await page.reload(); await page.getByRole("treeitem", { name: /^A101/ }).first().waitFor(); await openSheet("A101");
    const vp = (await data()).viewports[1];
    await click(middle(vp.content_mm)); await page.locator(".sheet-wrap").focus();
    for (const key of ["ArrowRight", "ArrowRight", "ArrowUp"]) await page.keyboard.press(key);
    await s.until(async () => { const v = (await data()).viewports[1]; return Math.abs(v.x - vp.x - 2) < 1e-6 && Math.abs(v.y - vp.y - 1) < 1e-6; }, "moved 2 mm right and 1 mm up");
    assert.equal(await page.evaluate(() => document.activeElement?.className), "sheet-wrap", "the sheet keeps the keyboard");
  });

  it("keeps the field being edited, what is typed in it and the caret when the panel refreshes", async () => {
    await page.locator(".sheet-wrap").focus(); await page.keyboard.press("Escape"); await page.keyboard.press("Escape");
    await page.getByRole("treeitem", { name: /^A101/ }).first().click(); await s.settle();
    const field = page.locator("#prop-name");
    await field.click(); await field.fill("Half typed na"); await page.keyboard.press("ArrowLeft"); await page.keyboard.press("ArrowLeft");
    // Refresh the whole shell the way a finished job or a status message does, while the person is typing.
    const refreshed = await page.evaluate(async () => { const { store } = await import("/js/SPADRA/src/client/store.js").catch(() => ({})); store?.setStatus("Something finished"); return !!store; });
    assert.ok(refreshed, "the running store was reached");
    assert.deepEqual(await page.evaluate(() => { const e = document.activeElement; return [e?.id, e?.value, e?.selectionStart]; }), ["prop-name", "Half typed na", 11]);
    await page.keyboard.type("X"); assert.equal(await field.inputValue(), "Half typed Xna");
    await field.fill("Plattegrond Łódź ≤ 1:100"); await page.keyboard.press("Tab"); await s.settle(); await s.settle();
    const focused = await page.evaluate(() => [document.activeElement?.tagName, !!document.activeElement?.closest("[aria-label=Properties]")]);
    assert.ok(focused[1], `Tab goes on to the next field and stays there after the change is saved: ${focused}`);
  });

  it("exports sheets of different sizes as one PDF with their own page sizes, embedded fonts and every character", async () => {
    await openSheet("A101"); await modelTab();
    await tool("Print sheets");
    const dialog = page.getByRole("dialog", { name: /Print or export sheets/ });
    await dialog.waitFor();
    await dialog.getByRole("button", { name: "All sheets" }).click();
    await shot("sheet_print_dialog");
    assert.ok(await dialog.evaluate((d) => [...d.querySelectorAll("*")].every((e) => e.getBoundingClientRect().right <= d.getBoundingClientRect().right + 1)), "nothing is cut off at the side of the dialog");
    const download = page.waitForEvent("download", { timeout: 60000 });
    await dialog.getByRole("button", { name: "Export PDF" }).click();
    const file = await (await download).path();
    const out = spawnSync(process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3"), ["-c", `
import sys, json, pdfplumber
with pdfplumber.open(sys.argv[1]) as pdf:
    print(json.dumps([{"mm": [round(float(p.width)*25.4/72), round(float(p.height)*25.4/72)], "text": p.extract_text() or "", "fonts": sorted({c["fontname"] for c in p.chars})} for p in pdf.pages]))`, file], { encoding: "utf8", env: { ...process.env, PYTHONIOENCODING: "utf-8" } });
    assert.equal(out.status, 0, out.stderr);
    const pages = JSON.parse(out.stdout);
    assert.deepEqual(pages.map((p) => p.mm), [[841, 594], [297, 420]]);
    assert.match(pages[0].text, /Łódź ≤ 1:100/);
    assert.ok(pages.every((p) => p.fonts.length && p.fonts.every((f) => /^[A-Z]{6}\+/.test(f))), JSON.stringify(pages.map((p) => p.fonts)));
    if (SHOTS) writeFileSync(join(SHOTS, "sheets.pdf"), readFileSync(file));
    await dialog.getByRole("button", { name: "Close" }).first().click();
  });

  it("had no console errors or page errors", () => { assert.deepEqual(s.problems, []); });
});
