// End-to-end test of associative dimensions with real pointer and keyboard input: placing, snap feedback, following the model, grips, editing a value, locks,
// chains, and surviving a save and a restart of SPADRA.
//   node --test tests_e2e/dimensions.e2e.test.mjs        (build first: the server serves dist/)
import { after, before, describe, it } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { createServer } from "node:net";
import { idle } from "./support/idle.mjs";
import { chromium } from "playwright";
import { removeFolder } from "./support/cleanup.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const SLAI = resolve(HERE, "..", "..", "..");
const PYTHON = process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3");

let server, browser, page, url, dataDir, plan, level, bottom, top;
const problems = [];
const freePort = () => new Promise((ok, fail) => { const s = createServer(); s.once("error", fail); s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => ok(port)); }); });

async function startServer() {
  server = spawn(PYTHON, ["-m", "applications.SPADRA", "--no-browser", "--port", String(await freePort()), "--data-dir", dataDir], { cwd: SLAI, stdio: ["ignore", "pipe", "pipe"] });
  let out = "";
  return new Promise((ok, fail) => {
    const timer = setTimeout(() => fail(new Error(`SPADRA did not start:\n${out}`)), 30000);
    server.stdout.on("data", (d) => { out += d; const m = /Open\s*:\s*(http\S+)/.exec(out); if (m) { clearTimeout(timer); ok(m[1]); } });
    server.stderr.on("data", (d) => { out += d; });
    server.on("exit", (code) => { clearTimeout(timer); fail(new Error(`SPADRA exited (${code}):\n${out}`)); });
  });
}

const call = (path, body) => page.evaluate(async ([p, b]) => {
  const r = await fetch(`/api${p}`, { method: b === undefined ? "GET" : "POST", body: b === undefined ? undefined : JSON.stringify(b), headers: { "X-SLAI-Spadra": "1", "Content-Type": "application/json" }, credentials: "same-origin" });
  return { status: r.status, ...(await r.json()) };
}, [path, body]);
const api = async (path, body) => { const r = await call(path, body); if (!r.ok) throw new Error(r.error?.message ?? "request failed"); return r.data; };
const cmd = async (op, params) => (await api("/command", { op, params })).result;
const settle = () => idle(page, 400);
const reload = async () => { await page.reload(); await page.waitForTimeout(900); await page.getByRole("treeitem", { name: /^Level 01$/ }).first().click(); await settle(); };
const revision = async () => (await api("/project/tree")).project.revision;
const drawing = () => api(`/drawing/${plan}`);
const dimensions = async () => (await drawing()).entities.filter((e) => e.kind === "dimension");
const dimension = async (id) => (await dimensions()).find((e) => e.id === id);
const measured = (e) => { const { p1, p2, angle_deg: a } = e.geometry; if (a === undefined) return Math.hypot(p2[0] - p1[0], p2[1] - p1[1]); const r = a * Math.PI / 180; return Math.abs((p2[0] - p1[0]) * Math.cos(r) + (p2[1] - p1[1]) * Math.sin(r)); };
const walls = async () => JSON.stringify((await api("/scene")).objects.filter((o) => o.category === "wall").map((o) => [o.id, o.vertices]));
const canvas = () => page.locator(".view-canvas").first();
const screen = async (p) => {
  const box = await canvas().boundingBox();
  const s = await canvas().evaluate((el, q) => el.spadraView.screenOf(q), p);
  return [box.x + s[0], box.y + s[1]];
};
const clickAt = async (p) => { const s = await screen(p); await page.mouse.move(...s, { steps: 3 }); await settle(); await page.mouse.click(...s); await settle(); };
const dimensionTool = async (chain = false) => {
  await page.getByRole("tab", { name: "Annotate", exact: true }).click();
  await page.getByRole("button", { name: "Dimension", exact: true }).first().click();
  await page.getByRole("checkbox", { name: "Chain of dimensions" }).setChecked(chain);
  if (chain) await page.getByRole("checkbox", { name: "Overall dimension of a chain" }).setChecked(false);
  await page.getByRole("combobox", { name: "Dimension direction" }).selectOption("vertical");
  await canvas().focus(); await settle();
};
const undo = async () => { await canvas().focus(); await page.keyboard.press("Control+z"); await settle(); };
const redo = async () => { await canvas().focus(); await page.keyboard.press("Control+y"); await settle(); };
const selectTool = async () => { await page.keyboard.press("Escape"); await page.keyboard.press("v"); await settle(); };
const snapText = () => canvas().getAttribute("data-dim-snap");
/** A plan point on the figure of a dimension, found with the view's own hit test. */
const figureOf = (id) => canvas().evaluate((el, id) => {
  const v = el.spadraView, e = v.entities().find((x) => x.id === id), at = e.geometry.dimline_point, p1 = e.geometry.p1, p2 = e.geometry.p2;
  const mid = [at[0], (p1[1] + p2[1]) / 2];
  for (let dx = 0; dx <= 600; dx += 20) for (const s of [-1, 1]) for (let dy = -100; dy <= 100; dy += 20) { const q = [mid[0] + s * dx, mid[1] + dy]; if (v.dimensionTextAt(q)?.id === id) return q; }
  return null;
}, id);

before(async () => {
  dataDir = mkdtempSync(join(tmpdir(), "spadra-e2e-dim-"));
  url = await startServer();
  browser = await chromium.launch();
  page = await browser.newPage({ viewport: { width: 1672, height: 941 } });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  await page.goto(url);
  await page.getByRole("button", { name: "New Project", exact: true }).click();
  await page.getByRole("button", { name: "Create" }).click();
  await page.getByRole("treeitem", { name: /^Level 01$/ }).first().waitFor();
  const tree = await api("/project/tree");
  level = tree.levels[0].id;
  plan = tree.tree.sections[0].children[1].children[0].id;
  // Two walls 4 m apart (centre lines), 250 thick: the clear distance between their inner faces is 3750.
  bottom = (await cmd("model.add_wall", { start: [0, 0], end: [6000, 0], level, thickness: 250, height: 3.2 })).id;
  top = (await cmd("model.add_wall", { start: [0, 4000], end: [6000, 4000], level, thickness: 250, height: 3.2 })).id;
  await reload();
  await page.getByRole("button", { name: "Zoom to fit", exact: true }).first().click(); await settle();
});

after(async () => {
  await browser?.close();
  server?.kill();
  if (dataDir) await removeFolder(dataDir);
});

describe("associative dimensions in a browser", () => {
  let first;

  it("says what a point will follow before it is clicked, and places one dimension tied to both wall faces", async () => {
    await dimensionTool();
    await page.mouse.move(...await screen([3000, 125]), { steps: 4 });
    await page.waitForFunction(() => /follows the model/.test(document.querySelector(".view-canvas")?.getAttribute("data-dim-snap") ?? ""));
    await clickAt([3000, 125]); await clickAt([3000, 3875]);
    const before = await walls();
    await clickAt([4000, 2000]);
    const list = await dimensions();
    assert.equal(list.length, 1);
    first = list[0].id;
    assert.ok(Math.abs(measured(list[0]) - 3750) < 1e-6, `clear distance, got ${measured(list[0])}`);
    assert.deepEqual(list[0].dim.refs.map((r) => r.kind), ["face", "face"]);
    assert.equal(list[0].dim.refs[1].element, top);
    assert.equal(await walls(), before, "placing a dimension does not touch the model");
    await selectTool();
  });

  it("follows the model, and one Undo puts both back", async () => {
    await cmd("model.move", { id: top, dy: 0.5 });
    assert.ok(Math.abs(measured(await dimension(first)) - 4250) < 1e-6);
    await reload();
    await undo();
    assert.ok(Math.abs(measured(await dimension(first)) - 3750) < 1e-6);
    await redo();
    assert.ok(Math.abs(measured(await dimension(first)) - 4250) < 1e-6);
    await undo();
  });

  it("drags the dimension line sideways without moving the measured points or the model", async () => {
    await selectTool();
    await page.getByRole("button", { name: "Zoom to fit", exact: true }).first().click(); await settle();
    await clickAt([4000, 1000]);                                                      // on the dimension line, away from its figure
    const before = await dimension(first), model = await walls();
    const grip = await canvas().evaluate((el) => { const v = el.spadraView, g = v.currentGrips(); return g.list[2].at; });
    await page.mouse.move(...await screen(grip)); await page.mouse.down();
    await page.mouse.move(...await screen([grip[0] + 800, grip[1] + 600]), { steps: 6 }); await page.mouse.up(); await settle();
    const now = await dimension(first);
    assert.ok(now.geometry.dimline_point[0] > before.geometry.dimline_point[0] + 500, "the line moved");
    assert.deepEqual(now.geometry.p1, before.geometry.p1); assert.deepEqual(now.geometry.p2, before.geometry.p2);
    assert.equal(await walls(), model);
  });

  it("shows what a witness point will follow while it is dragged, and ties it there on release without moving the model", async () => {
    await selectTool();
    const e = await dimension(first);
    await clickAt([e.geometry.dimline_point[0], 1000]);
    const model = await walls();
    await page.mouse.move(...await screen(e.geometry.p2)); await page.mouse.down();
    await page.mouse.move(...await screen([3000, 4000]), { steps: 8 });
    await settle(); 

    await page.waitForFunction(() => /follows the model/.test(document.querySelector(".view-canvas")?.getAttribute("data-dim-snap") ?? ""), null, { timeout: 5000 });
    assert.doesNotMatch(await snapText(), /Tab/, "a drop takes the nearest, so no Tab is offered");
    await page.mouse.up(); await settle();
    const now = await dimension(first);
    assert.ok(Math.abs(measured(now) - 3875) < 1e-6, `to the centre line, got ${measured(now)}`);
    assert.equal(now.dim.refs[1].kind, "axis");
    assert.equal(now.dim.refs[1].element, top);
    assert.equal(await walls(), model);
    assert.equal(await snapText(), null, "the hint goes with the drag");
    await undo();
    assert.ok(Math.abs(measured(await dimension(first)) - 3750) < 1e-6);
  });

  it("changes the model when a new value is typed on the figure, in one undoable step", async () => {
    await selectTool();
    const at = await figureOf(first);
    assert.ok(at, "the figure can be found");
    const model = await walls();
    await page.mouse.dblclick(...await screen(at)); await settle();
    const field = page.getByRole("textbox", { name: "Dimension value" });
    await field.waitFor();
    await field.fill("4200"); await settle(); await field.press("Enter"); await settle();
    assert.ok(Math.abs(measured(await dimension(first)) - 4200) < 1e-6);
    assert.notEqual(await walls(), model);
    await undo();
    assert.equal(await walls(), model);
  });

  it("refuses to change a locked dimension and leaves the project exactly as it was", async () => {
    await cmd("dimension.set", { drawing: plan, id: first, locked: true });
    await reload(); await selectTool();
    await page.getByRole("button", { name: "Zoom to fit", exact: true }).first().click(); await settle();
    const model = await walls(), rev = await revision();
    await page.mouse.dblclick(...await screen(await figureOf(first))); await settle();
    const field = page.getByRole("textbox", { name: "Dimension value" });
    await field.waitFor();
    await page.getByText(/Locked: unlock it/).first().waitFor();
    await field.fill("5000"); await settle(); await field.press("Enter"); await settle();
    assert.equal(await revision(), rev);
    assert.equal(await walls(), model);
    await field.press("Escape");
    // moving the side the lock does not keep still is a conflict that names the dimension; moving the other side carries the wall along
    const refused = await call("/command", { op: "model.move", params: { id: top, dy: 0.3 } });
    assert.equal(refused.status, 409);
    assert.match(refused.error.message, /locked at 3750/);
    assert.equal(await revision(), rev);
    assert.equal(await walls(), model);
    await cmd("model.move", { id: bottom, dy: -0.3 });
    assert.ok(Math.abs(measured(await dimension(first)) - 3750) < 1e-6, "the lock held the distance");
    await api("/undo", {});
    assert.equal(await walls(), model);
    await cmd("dimension.set", { drawing: plan, id: first, locked: false });
    await reload();
  });

  it("places a chain by clicking its points and pressing Enter, then the line", async () => {
    await page.getByRole("button", { name: "Zoom to fit", exact: true }).first().click(); await settle();
    await dimensionTool(true);
    const count = (await dimensions()).length;
    await clickAt([1500, -125]); await clickAt([1500, 125]); await clickAt([1500, 3875]);
    await page.keyboard.press("Enter"); await settle();
    await clickAt([900, 2000]);
    const added = (await dimensions()).slice(count);
    assert.equal(added.length, 2);
    assert.deepEqual(added.map((e) => Math.round(measured(e))).sort((a, b) => a - b), [250, 3750]);
    // the points were picked along the faces, away from their corners and middles: every one still follows its wall
    assert.deepEqual(added.flatMap((e) => e.dim.refs.map((r) => r.kind)), ["face", "face", "face", "face"]);
    await undo();
    assert.equal((await dimensions()).length, count, "a chain is one undo step");
  });

  it("finishes a chain with a double-click on its last point, as the guide says", async () => {
    await dimensionTool(true);
    const count = (await dimensions()).length;
    await clickAt([2000, -125]); await clickAt([2000, 125]);
    const s = await screen([2000, 3875]);
    await page.mouse.move(...s, { steps: 3 }); await settle();
    await page.mouse.dblclick(...s, { delay: 50 }); await settle();
    await clickAt([900, 2000]);
    const added = (await dimensions()).slice(count);
    assert.deepEqual(added.map((e) => Math.round(measured(e))).sort((a, b) => a - b), [250, 3750]);
    await undo();
  });

  it("takes a click through the text of the option strip, which can cover the drawing when it wraps onto more lines", async () => {
    await page.getByRole("button", { name: "Zoom to fit", exact: true }).first().click(); await settle();
    await dimensionTool();
    const enlarge = (size) => page.evaluate((v) => { for (const el of document.querySelectorAll(".wall-hud .muted")) el.style.fontSize = v; }, size);
    await enlarge("40px");
    const count = (await dimensions()).length, target = await screen([3000, 3875]);
    const text = await page.locator(".wall-hud:visible .muted").first().boundingBox();
    assert.ok(target[0] > text.x && target[0] < text.x + text.width && target[1] > text.y && target[1] < text.y + text.height, "the strip lies over the upper wall");
    await clickAt([3000, 125]); await clickAt([3000, 3875]); await clickAt([4000, 2000]);
    assert.equal((await dimensions()).length, count + 1);
    assert.ok(Math.abs(measured((await dimensions()).at(-1)) - 3750) < 1e-6);
    await page.getByRole("combobox", { name: "Dimension direction" }).selectOption("aligned");      // its controls still take the mouse and keyboard
    await page.getByRole("checkbox", { name: "Chain of dimensions" }).click();
    assert.equal(await page.getByRole("checkbox", { name: "Chain of dimensions" }).isChecked(), true);
    await page.getByRole("checkbox", { name: "Chain of dimensions" }).click();
    await enlarge("");
    await undo();
    await selectTool();
  });

  it("keeps following the model after a save and a restart of SPADRA", async () => {
    const saved = (await api("/project/save", {}));
    const path = saved.path ?? saved.project?.path;
    assert.ok(path, `the project has a file: ${JSON.stringify(saved).slice(0, 200)}`);
    await browser.close(); server.kill();
    await new Promise((r) => setTimeout(r, 800));
    url = await startServer();
    browser = await chromium.launch(); page = await browser.newPage({ viewport: { width: 1672, height: 941 } });
    page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
    await page.goto(url); await page.waitForTimeout(500);
    await api("/project/open", { path });
    assert.ok(Math.abs(measured(await dimension(first)) - 3750) < 1e-6);
    await cmd("model.move", { id: top, dy: 0.25 });
    assert.ok(Math.abs(measured(await dimension(first)) - 4000) < 1e-6);
  });

  it("raised no errors in the browser", () => { assert.deepEqual(problems, []); });
});
