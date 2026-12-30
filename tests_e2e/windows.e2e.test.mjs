// Acceptance run for windows in a real browser against the real server: the seven types, opening state, custom panel dialog, glazing grid,
// multi-step undo and redo, mirroring, save and reopen.   node --test tests_e2e/windows.e2e.test.mjs   (build first; SPADRA_SHOTS=<folder> saves pictures)
import { after, before, describe, it } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { createServer } from "node:net";
import { idle } from "./support/idle.mjs";
import { chromium } from "playwright";
import { removeFolder } from "./support/cleanup.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const standardSLAI = resolve(HERE, "..", "..", "..");
const siblingSLAI = resolve(HERE, "..", "..");
const SLAI = existsSync(join(standardSLAI, "applications", "SPADRA")) ? standardSLAI : siblingSLAI;
const PYTHON = process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3");

let server, browser, page, url, dataDir;
const problems = [];

const freePort = () => new Promise((ok, fail) => { const s = createServer(); s.once("error", fail); s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => ok(port)); }); });

async function startServer() {
  dataDir = mkdtempSync(join(tmpdir(), "spadra-e2e-win-"));
  server = spawn(PYTHON, ["-m", "applications.SPADRA", "--no-browser", "--port", String(await freePort()), "--data-dir", dataDir], { cwd: SLAI, stdio: ["ignore", "pipe", "pipe"] });
  let out = "";
  return new Promise((ok, fail) => {
    const timer = setTimeout(() => fail(new Error(`SPADRA did not start:\n${out}`)), 20000);
    server.stdout.on("data", (d) => { out += d; const m = /Open\s*:\s*(http\S+)/.exec(out); if (m) { clearTimeout(timer); ok(m[1]); } });
    server.stderr.on("data", (d) => { out += d; });
    server.on("exit", (code) => { clearTimeout(timer); fail(new Error(`SPADRA exited (${code}):\n${out}`)); });
  });
}

const api = (path, init) => page.evaluate(async ([p, i]) => {
  const r = await fetch(`/api${p}`, { ...(i ?? {}), headers: { "X-SLAI-Spadra": "1", "Content-Type": "application/json" }, credentials: "same-origin" });
  const body = await r.json();
  if (!body.ok) throw new Error(body.error?.message ?? "request failed");
  return body.data;
}, [path, init]);

const settle = () => idle(page, 350);
const scene = async () => (await api("/scene")).objects;
const ofCategory = async (c) => (await scene()).filter((o) => o.category === c);
const planId = async () => (await api("/project/tree")).tree.sections[0].children[1].children[0].id;
const drawing = async () => api(`/drawing/${await planId()}`);
const props = (id) => api("/properties", { method: "POST", body: JSON.stringify({ model: id }) });
const tool = (name) => page.getByRole("button", { name, exact: true }).first().click();
const bounds = (o) => [0, 1, 2].map((i) => [Math.min(...o.vertices.map((v) => v[i])), Math.max(...o.vertices.map((v) => v[i]))]);
const spanXY = (o) => { const b = bounds(o); return Math.hypot(b[0][1] - b[0][0], b[1][1] - b[1][0]); };

// 3D: click where a world point (metres) is on screen, using the view's own projection.
const overlay = () => page.locator(".view-overlay").first();
const click3d = async (p) => {
  const box = await overlay().boundingBox();
  const s = await overlay().evaluate((el, q) => el.spadraView.screenOf(q), p);
  assert.ok(s, `point ${p} is on screen`);
  await page.mouse.move(box.x + s[0], box.y + s[1], { steps: 3 });
  await page.mouse.click(box.x + s[0], box.y + s[1]); await settle();
};
const clickFraction = async (fx, fy) => {
  const b = await page.locator(".view-canvas, .view-overlay").first().boundingBox();
  await page.mouse.move(b.x + b.width * fx, b.y + b.height * fy, { steps: 3 });
  await page.mouse.click(b.x + b.width * fx, b.y + b.height * fy); await settle();
};
/** The axis of a wall mesh: its centre line end points on the floor, and the length. */
const axisOf = (wall) => {
  const bottom = wall.vertices.filter((v) => Math.abs(v[2]) < 1e-9);
  let best = [bottom[0], bottom[1]], far = -1;
  for (const a of bottom) for (const b of bottom) { const d = Math.hypot(a[0] - b[0], a[1] - b[1]); if (d > far) { far = d; best = [a, b]; } }
  const [a, b] = best, cx = bottom.reduce((n, v) => n + v[0], 0) / bottom.length, cy = bottom.reduce((n, v) => n + v[1], 0) / bottom.length;
  return { cx, cy, ux: (b[0] - a[0]) / far, uy: (b[1] - a[1]) / far, length: far };
};
const onWall = (ax, f, z) => [ax.cx + ax.ux * (f - 0.5) * ax.length, ax.cy + ax.uy * (f - 0.5) * ax.length, z];

// plan: world (drawing) coordinates to screen, after Zoom to fit
const planScreen = async (d) => {
  await page.getByRole("button", { name: "Zoom to fit", exact: true }).first().click(); await settle();
  const box = await page.locator(".view-canvas").first().boundingBox();
  const [lo, hi] = d.bounds;
  const k = Math.min((box.width - 128) / (hi[0] - lo[0]), (box.height - 128) / (hi[1] - lo[1]));
  return ([wx, wy]) => [box.x + box.width / 2 + (wx - (lo[0] + hi[0]) / 2) * k, box.y + box.height / 2 - (wy - (lo[1] + hi[1]) / 2) * k];
};


const cmd = async (op, params) => (await api("/command", { method: "POST", body: JSON.stringify({ op, params }) })).result;
const rowsOf = async (id) => { const p = await props(id); return [...p.top, ...p.groups.flatMap((g) => g.rows)]; };
const rowVal = async (id, key) => (await rowsOf(id)).find((r) => (r.key ?? r.label) === key)?.value;
const panelState = async (id) => (await rowsOf(id)).find((r) => r.type === "panel_asset")?.panel?.state;
const projectInfo = () => api("/project/tree");
const revision = async () => (await projectInfo()).project.revision;
const chosen = (label) => page.getByRole("radio", { name: label, exact: true, checked: true }).waitFor();
const choose = async (label) => { await page.getByRole("radio", { name: label, exact: true }).click(); await chosen(label); await settle(); };
/** Wait until the model has moved on from ``before`` (the server answered and the page redrew). */
const after_ = async (before) => { for (let i = 0; i < 100 && (await revision()) === before; i++) await page.waitForTimeout(100); await settle(); };
const shownAs = async (value) => { const r = await revision(); await page.getByLabel("Shown in 3D").selectOption(value); await after_(r); };
/** Click the window's sill rail in the 3D view (the leaf may be open, the frame never moves). */
const pickWindow = async () => {
  const [win] = await ofCategory("window"), [wall] = await ofCategory("wall");
  const b = bounds(win), ax = axisOf(wall);
  await click3d([(b[0][0] + b[0][1]) / 2, ax.cy + 0.125, b[2][0] + 0.02]);
  if (!(await page.getByRole("radiogroup", { name: "Window type" }).count())) await click3d([(b[0][0] + b[0][1]) / 2, ax.cy - 0.125, b[2][0] + 0.02]);
  await page.getByRole("radiogroup", { name: "Window type" }).waitFor();
};
const select = async (text) => {
  await page.getByLabel("Search the project").fill(text); await settle();
  await page.getByRole("treeitem", { name: new RegExp(`^${text}`) }).first().click(); await settle();
  await page.getByLabel("Search the project").fill(""); await settle();
};
const shot = async (name) => { if (process.env.SPADRA_SHOTS) await page.screenshot({ path: join(process.env.SPADRA_SHOTS, `${name}.png`) }); };
const meshOf = async (id) => JSON.stringify((await scene()).filter((o) => o.id === id || o.id.startsWith(`${id}:`) || o.element === id).map((o) => o.vertices));
const planOf = async () => JSON.stringify((await drawing()).model);
const fixture = (name) => join(HERE, "..", "tests", "fixtures", "panels", name);
const rowButton = (name) => page.locator(".panel-row").first().getByRole("button", { name: new RegExp(`^${name}`) }).first();
const pick = async (buttonName, file) => {
  const [chooser] = await Promise.all([page.waitForEvent("filechooser"), rowButton(buttonName).click()]);
  await chooser.setFiles(file); await settle();
};

const TYPES = { fixed: "Fixed / picture", casement: "Casement (side-hung)", tilt_turn: "Tilt-and-turn", awning: "Awning (top-hung)", hopper: "Hopper (bottom-hung)",
  sliding_h: "Horizontal sliding", sliding_v: "Vertical sliding (hung sash)" };

before(async () => {
  url = await startServer();
  browser = await chromium.launch({
    ...(process.env.SPADRA_CHROMIUM ? { executablePath: process.env.SPADRA_CHROMIUM } : {}),
    args: ["--use-gl=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
  });
  page = await browser.newPage({ viewport: { width: 1672, height: 941 } });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error") problems.push(`console: ${m.text()} ${m.location().url}`); });
  if (process.env.SPADRA_SHOTS) mkdirSync(process.env.SPADRA_SHOTS, { recursive: true });
  await page.goto(url);
  await page.getByRole("button", { name: "New Project", exact: true }).click();
  await page.getByRole("button", { name: "Create" }).click(); await settle();
  await page.getByRole("button", { name: "3D", exact: true }).click(); await settle();
});

after(async () => {
  await browser?.close();
  server?.kill();
  if (dataDir) await removeFolder(dataDir);
});

let wallId, windowId;

describe("windows in a browser", () => {
  it("places a wall and a window from the tools", async () => {
    const level = (await projectInfo()).levels[0].id;
    await cmd("model.add_wall", { level, start: [0, 0], end: [6000, 0], height: 3, thickness: 250 });
    await page.reload(); await settle();
    await page.getByRole("button", { name: "3D", exact: true }).click(); await settle();
    const [wall] = await ofCategory("wall");
    wallId = wall.id;
    await page.keyboard.press("Home"); await settle();
    await tool("Window");
    await click3d(onWall(axisOf(wall), 0.5, 1.5));
    await page.keyboard.press("Escape"); await settle();
    const windows = await ofCategory("window");
    assert.ok(windows.length >= 1, "a window was placed with the Window tool");
    windowId = windows[0].element ?? windows[0].id.split(":")[0];
    await pickWindow();
    assert.equal(await page.getByRole("radiogroup", { name: "Window type" }).count(), 1);
    await shot("placed");
  });

  for (const [key, label] of Object.entries(TYPES)) {
    it(`shows ${label}: picture button, 3D leaf and plan symbol, closed and open`, async () => {
      const radio = page.getByRole("radio", { name: label, exact: true });
      await choose(label);
      assert.equal(await rowVal(windowId, "operation"), key);
      assert.equal(await radio.getAttribute("aria-checked"), "true");
      const closed = await meshOf(windowId), closedPlan = await planOf();
      assert.ok(closed.length > 10, "the window has 3D geometry");
      if (key === "fixed") { assert.equal(await rowVal(windowId, "show_open"), undefined, "a fixed window offers no open state"); await shot(`type-${key}`); return; }
      await shownAs("open");
      assert.equal(await rowVal(windowId, "show_open"), "open");
      assert.notEqual(await meshOf(windowId), closed, "the leaf moved in 3D");
      await shot(`type-${key}-3d`);
      const symbol = (await drawing()).model.find((m) => m.category === "window").symbol;
      assert.ok(symbol, "the plan carries the window's symbol");
      assert.equal(await planOf(), closedPlan, "the plan symbol is drafting notation: it does not depend on the 3D open state");
      await shownAs("closed");
      assert.equal(await meshOf(windowId), closed, "closing restores the leaf exactly");
    });
  }

  it("can be picked in the floor plan, where the same type pictures appear", async () => {
    await choose(TYPES.casement);
    await page.getByRole("button", { name: "2D", exact: true }).click(); await settle();
    const d = await drawing(), win = d.model.find((m) => m.category === "window");
    const mid = win.polygon.reduce((n, q) => [n[0] + q[0] / win.polygon.length, n[1] + q[1] / win.polygon.length], [0, 0]);
    const screen = await planScreen(d);
    await shot("plan-casement");
    await page.mouse.click(...screen(mid)); await settle();
    await page.getByRole("radiogroup", { name: "Window type" }).waitFor();
    await chosen(TYPES.casement);
    await choose(TYPES.sliding_h); await shot("plan-sliding");
    await choose(TYPES.casement);
    await page.getByRole("button", { name: "3D", exact: true }).click(); await settle();
    await pickWindow();
  });

  it("undoes and redoes several steps with the keyboard", async () => {
    await choose(TYPES.casement);
    const a = await meshOf(windowId);
    await choose(TYPES.awning);
    await shownAs("open");
    const c = await meshOf(windowId);
    await page.locator(".view-overlay").first().focus().catch(() => {});
    await page.evaluate(() => document.activeElement?.blur?.());
    { const r = await revision(); await page.keyboard.press("Control+z"); await after_(r); }
    { const r = await revision(); await page.keyboard.press("Control+z"); await after_(r); }
    assert.equal(await rowVal(windowId, "operation"), "casement");
    assert.equal(await meshOf(windowId), a);
    { const r = await revision(); await page.keyboard.press("Control+y"); await after_(r); }
    { const r = await revision(); await page.keyboard.press("Control+y"); await after_(r); }
    assert.equal(await rowVal(windowId, "operation"), "awning");
    assert.equal(await meshOf(windowId), c);
    await pickWindow();
    await shownAs("closed");
  });

  it("imports a custom panel: cancel changes nothing, a damaged file is refused, use and remove can be undone", async () => {
    await pickWindow();
    const before = await revision(), mesh = await meshOf(windowId);
    await pick("Browse", fixture("panel_plain.sgeo"));
    const dialog = page.getByRole("dialog").last();
    await dialog.getByRole("button", { name: "Use this panel" }).waitFor();
    await shot("panel-dialog");
    await dialog.getByRole("button", { name: "Cancel" }).click(); await settle();
    assert.equal(await revision(), before, "cancel sends nothing");
    assert.equal(await panelState(windowId), "generated");

    const junk = join(dataDir, "damaged.sgeo"); writeFileSync(junk, "not a panel");
    await pick("Browse", junk);
    await page.getByText(/damaged\.sgeo (cannot be used|could not be checked)/).first().waitFor();
    assert.equal(await revision(), before, "a damaged file changes nothing");

    await pick("Browse", fixture("panel_plain.sgeo"));
    { const r = await revision(); await page.getByRole("dialog").last().getByRole("button", { name: "Use this panel" }).click(); await after_(r); }
    assert.equal(await panelState(windowId), "asset");
    const custom = await meshOf(windowId);
    assert.notEqual(custom, mesh);
    await shot("panel-used");

    await rowButton("Remove").click();
    { const r = await revision(); await page.getByRole("dialog").last().getByRole("button", { name: "Remove" }).click(); await after_(r); }
    assert.equal(await panelState(windowId), "generated");
    await page.evaluate(() => document.activeElement?.blur?.());
    { const r = await revision(); await page.keyboard.press("Control+z"); await after_(r); }
    assert.equal(await panelState(windowId), "asset");
    assert.equal(await meshOf(windowId), custom);
    { const r = await revision(); await page.keyboard.press("Control+z"); await after_(r); }
    assert.equal(await panelState(windowId), "generated");
    assert.equal(await meshOf(windowId), mesh);
  });

  it("switches the glazing grid on and sets the bar counts", async () => {
    await choose(TYPES.fixed);
    const plain = await meshOf(windowId);
    { const r = await revision(); await page.getByLabel("Glazing grid", { exact: true }).selectOption("on"); await after_(r); }
    const one = await meshOf(windowId);
    assert.ok(one.length > plain.length, "bars appear");
    { const r = await revision(); await page.getByLabel("Vertical bars").first().fill("3"); await page.keyboard.press("Enter"); await after_(r); }
    assert.equal(await rowVal(windowId, "grid_v"), 3);
    assert.ok((await meshOf(windowId)).length > one.length, "more bars");
    await shot("grid");
  });

  it("keeps the window in place on a mirrored wall and after saving and reopening", async () => {
    await cmd("model.mirror", { ids: [wallId], p1: [8000, -2000], p2: [8000, 2000], copy: true });
    assert.equal((await ofCategory("wall")).length, 2);
    const count = (await ofCategory("window")).length;
    const path = join(dataDir, "windows.spadra");
    const mesh = await meshOf(windowId), plan = await planOf();
    await api("/project/save", { method: "POST", body: JSON.stringify({ path, save_as: true }) });
    await api("/project/new", { method: "POST", body: JSON.stringify({ name: "Other", discard: true }) });
    assert.equal((await ofCategory("window")).length, 0);
    await api("/project/open", { method: "POST", body: JSON.stringify({ path, discard: true }) });
    await page.reload(); await settle();
    assert.equal((await ofCategory("window")).length, count);
    assert.equal(await meshOf(windowId), mesh);
    assert.equal(await planOf(), plan);
    assert.equal(await rowVal(windowId, "grid_v"), 3);
    await shot("reopened");
  });

  it("shows the window in an elevation and a section", async () => {
    const [win] = await ofCategory("window");
    const x = (bounds(win)[0][0] + bounds(win)[0][1]) / 2 * 1000;
    await cmd("view.add_section", { a: [x, -2000], b: [x, 2000], name: "Through window" });
    await page.reload(); await settle();
    const tree = (await projectInfo()).tree;
    const flat = (nodes) => nodes.flatMap((n) => [n, ...flat(n.children ?? [])]);
    for (const [name, file] of [["South", "elevation"], ["Through window", "section"]]) {
      const view = flat(tree.sections).find((n) => n.label === name && n.open?.kind === "drawing");
      assert.ok(view, `${name} is in the project tree`);
      const data = await api(`/drawing/${view.open.id}`);
      assert.ok(JSON.stringify(data).includes(win.element ?? win.id.split(":")[0]), `${name} draws the window`);
      await page.getByRole("treeitem", { name: new RegExp(`^${name}`) }).first().dblclick(); await settle();
      await page.getByRole("button", { name: "Zoom to fit", exact: true }).first().click(); await settle();
      await shot(file);
    }
  });

  it("logged no errors in the browser", () => {
    assert.deepEqual(problems.filter((p) => !/panel\/inspect/.test(p)), []);
  });
});
