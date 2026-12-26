// Selecting elements: the same ones stay selected from view to view, and a drag boxes them in every view. Real pointer, real views, and what the project says about the result.
import { after, before, describe, it } from "node:test";
import assert from "node:assert/strict";
import { openSession } from "./support/session.mjs";
import { idle } from "./support/idle.mjs";

let s, page, ids;
const settle = () => idle(page, 250);
const three = () => page.locator(".view-overlay").first();
const flat = () => page.locator(".view-canvas").first();
const show3d = async () => { await page.getByRole("button", { name: "3D", exact: true }).click(); await settle(); };
const open = async (name) => { await page.getByRole("treeitem", { name }).first().dblclick(); await settle(); };
const selected = async (el) => (await el().evaluate((c) => { const sel = c.spadraView.store.selection; return sel?.kind === "model" ? [...sel.ids] : []; })).sort();
const names = (list) => list.map((id) => Object.keys(ids).find((k) => ids[k] === id) ?? id).sort();
const picked = async (el) => names(await selected(el));
const status = (el) => el().evaluate((c) => c.spadraView.store.status);
const screen = async (el, p) => { const b = await el().boundingBox(), q = await el().evaluate((c, w) => c.spadraView.screenOf(w), p); return [b.x + q[0], b.y + q[1]]; };
const drag = async (from, to, { button = "left", keys = [], shot = "" } = {}) => {
  for (const k of keys) await page.keyboard.down(k);
  await page.mouse.move(...from); await page.mouse.down({ button });
  await page.mouse.move((from[0] + to[0]) / 2, (from[1] + to[1]) / 2, { steps: 4 }); await page.mouse.move(...to, { steps: 4 });
  if (shot && process.env.SPADRA_E2E_SHOTS) await page.screenshot({ path: `${process.env.SPADRA_E2E_SHOTS}/${shot}.png` });
  await page.mouse.up({ button });
  for (const k of keys) await page.keyboard.up(k);
  await settle();
};
const camera = () => three().evaluate((c) => { const { yaw, pitch, target, distance } = c.spadraView.cam; return { yaw, pitch, target: [...target], distance }; });
const elements = async () => (await s.api("/scene")).objects.map((o) => o.id);
const ALL = ["door", "east", "floor", "north", "south", "west"];

before(async () => {
  s = await openSession(); page = s.page; await s.newProject();
  const level = (await s.api("/project/tree")).levels[0].id;
  const wall = async (start, end) => (await s.cmd("model.add_wall", { start, end, level, height: 3, thickness: 200 })).id;
  ids = { south: await wall([0, 0], [8000, 0]), east: await wall([8000, 0], [8000, 6000]), north: await wall([8000, 6000], [0, 6000]), west: await wall([0, 6000], [0, 0]) };
  ids.door = (await s.cmd("model.add_door", { wall: ids.south, offset: 3 })).id;
  ids.floor = (await s.cmd("model.add_floor", { points: [[-500, -500], [8500, -500], [8500, 6500], [-500, 6500]], level })).id;
  await page.reload(); await settle();
  await open(/^Level 01/);
  await page.getByRole("button", { name: "Zoom to fit", exact: true }).first().click(); await settle();
  ids.room = await flat().evaluate((c) => c.spadraView.data.model.find((w) => w.category === "room").id);                    // SPADRA made it by itself: the walls close
});
after(async () => { await s?.close(); });

describe("a selection belongs to the model, not to one view", () => {
  it("stays when going from the plan to 3D, to an elevation, to a sheet and back to the plan", async () => {
    await page.mouse.click(...await screen(flat, [3000, 0])); await settle();
    const first = await picked(flat);
    assert.equal(first.length, 1); assert.ok(["door", "south"].includes(first[0]));
    const title = page.locator(".panel[aria-label='Properties']");
    const before = await title.innerText();
    await show3d();
    assert.deepEqual(await picked(three), first, "3D");
    assert.equal((await title.innerText()).split("\n")[1], before.split("\n")[1], "Properties shows the same element");
    await open(/South/);
    assert.deepEqual(await picked(flat), first, "elevation");
    await page.getByRole("treeitem", { name: /^A\d|Sheet/ }).last().dblclick(); await settle();
    await open(/^Level 01/);
    assert.deepEqual(await picked(flat), first, "back in the plan after a sheet, which selects itself");
  });

  it("says so when the element is not in the view, does not delete it from there, and Esc clears", async () => {
    await open(/^Level 02/);
    assert.equal((await selected(flat)).length, 1);
    assert.match(await status(flat), /not shown in this view/);
    const before = (await elements()).length;
    await flat().focus(); await page.keyboard.press("Delete"); await settle();
    assert.equal((await elements()).length, before, "what cannot be seen is not deleted");
    await page.keyboard.press("Escape"); await settle();
    assert.deepEqual(await selected(flat), []);
    await open(/^Level 01/);
    assert.deepEqual(await selected(flat), [], "and it does not come back");
  });
});

describe("a drag selects in every view", () => {
  it("in a plan: right takes what is inside, left what is touched, also when it starts on the floor; Shift adds", async () => {
    const { revision } = await s.api("/project/properties");
    assert.ok(Number.isInteger(revision));
    await drag(await screen(flat, [-900, 7000]), await screen(flat, [9000, -900]));
    assert.deepEqual(await picked(flat), [...ALL, "room"].sort());
    await page.keyboard.press("Escape"); await settle();
    await drag(await screen(flat, [7000, 3500]), await screen(flat, [8300, 2500]));
    assert.deepEqual(await picked(flat), [], "to the right, inside the floor: the wall is only partly in it");
    assert.match(await status(flat), /Drag to the left/);
    await drag(await screen(flat, [8300, 3500]), await screen(flat, [7000, 2500]));
    assert.deepEqual(await picked(flat), ["east"], "to the left, and the floor around it is not taken");
    await drag(await screen(flat, [1000, 3500]), await screen(flat, [-300, 2500]), { keys: ["Shift"], shot: "select_plan" });
    assert.deepEqual(await picked(flat), ["east", "west"]);
    assert.equal((await s.api("/project/properties")).revision, revision, "nothing was moved");
  });

  it("in an elevation, where a drag used to do nothing on an element", async () => {
    await open(/South/);
    await page.keyboard.press("Escape"); await settle();
    const b = await flat().boundingBox();
    await drag([b.x + 8, b.y + 40], [b.x + b.width - 60, b.y + b.height - 8]);
    const all = await picked(flat);
    assert.ok(["door", "south", "floor"].every((n) => all.includes(n)), String(all));
    const door = await flat().evaluate((c, id) => { const it = c.spadraView.data.projection.items.find((i) => i.id === id); const xs = it.edges.flatMap((e) => [e[0], e[2]]), ys = it.edges.flatMap((e) => [e[1], e[3]]); return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]; }, ids.door);
    const pad = 80;
    await drag(await screen(flat, [door[0] - pad, door[3] + pad]), await screen(flat, [door[2] + pad, door[1] - pad]));
    assert.deepEqual(await picked(flat), ["door"], "the drag starts on the wall and takes the door in it");
  });

  it("in 3D, and the middle button, Alt and the view cube turn the model", async () => {
    await show3d();
    await page.keyboard.press("Escape"); await settle();
    const b = await three().boundingBox(), cam = await camera();
    await drag([b.x + 70, b.y + 60], [b.x + b.width - 5, b.y + b.height - 5], { shot: "select_3d" });
    assert.deepEqual(await picked(three), ALL);
    assert.deepEqual(await camera(), cam, "the camera stays where it is");
    const mid = [b.x + b.width / 2, b.y + b.height / 2];
    await drag(mid, [mid[0] + 60, mid[1]], { button: "middle" });
    const turned = await camera();
    assert.notEqual(turned.yaw, cam.yaw);
    await drag(mid, [mid[0] + 60, mid[1]], { keys: ["Alt"] });
    const again = await camera();
    assert.notEqual(again.yaw, turned.yaw);
    const cube = await three().evaluate((c) => { const f = c.spadraView.cubeFaces.at(-1).poly; return [f.reduce((n, p) => n + p[0], 0) / f.length, f.reduce((n, p) => n + p[1], 0) / f.length]; });
    await drag([b.x + cube[0], b.y + cube[1]], [b.x + cube[0] - 80, b.y + cube[1]]);
    assert.notEqual((await camera()).yaw, again.yaw);
    assert.deepEqual(await picked(three), ALL, "turning keeps the selection");
    await drag(mid, [mid[0] + 50, mid[1] + 20], { button: "right" });
    assert.notDeepEqual((await camera()).target, again.target, "the right button moves the view");
  });

  it("deletes what was boxed in one step, a door together with its wall, and one undo brings it all back", async () => {
    const before = (await elements()).sort();
    await three().focus(); await page.keyboard.press("Delete"); await settle();
    assert.deepEqual((await elements()).filter((id) => Object.values(ids).includes(id)), []);
    await s.post("/undo");
    assert.deepEqual((await elements()).sort(), before);
  });

  it("raised no errors in the browser", () => assert.deepEqual(s.problems, []));
});
