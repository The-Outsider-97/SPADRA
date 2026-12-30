// End-to-end test of the Modeller window: the real server, the real built client, a real browser.
//   npm run build            (the server serves dist/)
//   node --test tests_e2e/modeller_window.e2e.test.mjs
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
const SLAI = process.env.SPADRA_SLAI_ROOT ?? resolve(HERE, "..", "..", "..");
const PYTHON = process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3");
const VIEWPORT = { width: 1672, height: 941 };

let server, browser, page, base, dataDir;
const problems = [];

const freePort = () => new Promise((ok, fail) => { const s = createServer(); s.once("error", fail); s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => ok(port)); }); });

async function startServer() {
  dataDir = mkdtempSync(join(tmpdir(), "spadra-e2e-mdwin-"));
  server = spawn(PYTHON, ["-m", "applications.SPADRA", "--no-browser", "--port", String(await freePort()), "--data-dir", dataDir], { cwd: SLAI, stdio: ["ignore", "pipe", "pipe"] });
  let out = "";
  return new Promise((ok, fail) => {
    const timer = setTimeout(() => fail(new Error(`SPADRA did not start:\n${out}`)), 30000);
    server.stdout.on("data", (d) => { out += d; const m = /Open\s*:\s*(http\S+)/.exec(out); if (m) { clearTimeout(timer); ok(m[1]); } });
    server.stderr.on("data", (d) => { out += d; });
    server.on("exit", (code) => { clearTimeout(timer); fail(new Error(`SPADRA exited (${code}):\n${out}`)); });
  });
}

const api = (path, init) => page.evaluate(async ([p, i]) => {
  const r = await fetch(`/api${p}`, { ...(i ?? {}), headers: { "X-SLAI-Spadra": "1", "Content-Type": "application/json" }, credentials: "same-origin" });
  return (await r.json()).data;
}, [path, init]);

const settle = (ms = 350) => idle(page, ms);
const root = () => page.locator(".pf-root");
const box = async (locator) => (await locator.boundingBox());
const near = (a, b, tolerance, what) => assert.ok(Math.abs(a - b) <= tolerance, `${what}: ${a} is not within ${tolerance} of ${b}`);
const state = () => root().getAttribute("data-state");
const menuTab = (name) => page.getByRole("tab", { name, exact: true });

/** Open Modeller from Plug-ins and start from a template in the dialog that comes first. */
async function openModeller(template = "Twisted tower") {
  await menuTab("Plug-ins").click();
  const button = page.locator(".ribbon .tool", { hasText: "Modeller" }).first();
  await page.waitForFunction(() => { const b = [...document.querySelectorAll(".ribbon .tool")].find((x) => x.textContent?.includes("Modeller")); return b && !b.disabled; });
  await button.click();
  const dialog = page.locator("dialog[open]"); await dialog.waitFor();
  await dialog.getByLabel("Starting point").selectOption({ label: new RegExp(template) }).catch(async () => { await dialog.getByLabel("Starting point").selectOption({ index: 1 }); });
  await dialog.getByRole("button", { name: "Start" }).click();
  await root().waitFor(); await settle(700);
}

/** The share of canvas pixels that differ from the corner pixel (the background): nonzero only when something was drawn. */
const inked = () => page.locator(".md-canvas").evaluate((c) => { const g = c.getContext("2d"); const d = g.getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 0; i < d.length; i += 4) if (Math.abs(d[i] - d[0]) + Math.abs(d[i + 1] - d[1]) + Math.abs(d[i + 2] - d[2]) > 30) n++; return n / (d.length / 4); });

before(async () => {
  const url = await startServer();
  base = new URL(url).origin;
  browser = await chromium.launch({ ...(process.env.SPADRA_CHROMIUM ? { executablePath: process.env.SPADRA_CHROMIUM } : {}) });
  page = await browser.newPage({ viewport: VIEWPORT });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error") problems.push(`console: ${m.text()} ${m.location().url}`); });
  await page.goto(url);
  await page.getByRole("button", { name: "New Project", exact: true }).click();
  await page.getByRole("button", { name: "Create" }).click();
  await page.getByRole("treeitem", { name: /^3D Model/ }).first().waitFor(); await settle();
});

after(async () => {
  await browser?.close();
  server?.kill();
  if (dataDir) await removeFolder(dataDir);
});

describe("the Modeller window", () => {
  it("opens from Plug-ins as a pop-up and draws the model", async () => {
    await openModeller();
    assert.equal(await root().count(), 1);
    assert.equal(await state(), "normal");
    const b = await box(root());
    near(b.width, VIEWPORT.width * 0.75, 4, "width"); near(b.height, VIEWPORT.height * 0.75, 4, "height");
    assert.ok((await inked()) > 0.02, "the tower is drawn on the canvas");
  });

  it("minimises, maximises and restores without losing the model", async () => {
    await root().getByRole("button", { name: "Maximize Modeller" }).click(); await settle();
    assert.equal(await state(), "max");
    await root().getByRole("button", { name: "Minimize Modeller" }).click(); await settle();
    assert.equal(await state(), "min");
    await root().getByRole("button", { name: "Restore Modeller" }).click(); await settle(500);
    assert.equal(await state(), "normal");
    assert.ok((await inked()) > 0.02);
  });

  it("changing a parameter regenerates the model, and Undo takes it back", async () => {
    const before = await page.locator(".md-canvas").evaluate((c) => c.toDataURL());
    await root().getByRole("tab", { name: "Parameters" }).click();
    await root().locator(".pf-row", { hasText: "Twist" }).locator(".pf-value").click();
    const dialog = page.locator("dialog[open]"); await dialog.waitFor();
    await dialog.getByRole("textbox").fill("180"); await dialog.getByRole("button", { name: "Apply" }).click(); await settle(700);
    const changed = await page.locator(".md-canvas").evaluate((c) => c.toDataURL());
    assert.notEqual(changed, before, "the picture changed");
    await root().getByRole("tab", { name: "Edit" }).click();
    await root().getByRole("button", { name: "Undo" }).click(); await settle(700);
    assert.equal(await page.locator(".md-canvas").evaluate((c) => c.toDataURL()), before, "undo restored the picture");
  });

  it("a click on the model selects a whole object by default, and a face at Face level, with nothing wrong in the console", async () => {
    const b = await box(page.locator(".md-canvas"));
    const at = () => page.mouse.click(b.x + b.width / 2, b.y + b.height / 2);
    await at(); await settle();
    assert.match(await root().locator(".pf-status-bar").innerText(), /1 objects? selected/, "Object level is the default");
    await root().getByRole("radio", { name: "Face selection" }).click(); await settle();
    await at(); await settle();
    assert.match(await root().locator(".pf-status-bar").innerText(), /1 faces? selected/);
    await root().getByRole("radio", { name: "Object selection" }).click(); await settle();
    assert.deepEqual(problems, []);
  });

  it("uses the context menu, cancels and commits previews, pins and restores visibility", async () => {
    const b = await box(page.locator(".md-canvas"));
    const menu = async () => {
      await page.mouse.click(b.x+b.width/2,b.y+b.height/2,{button:"right"});
      await page.getByRole("menu",{name:"Modeller selection"}).waitFor({timeout:4000});
    };
    const item = name => page.getByRole("menuitem",{name,exact:true});
    const apply = root().getByRole("button",{name:"Apply",exact:true});
    const select = async name => { await menu(); await item(name).click({timeout:4000}); };
    await select("Move by coordinates");
    await root().getByLabel("X",{exact:true}).fill("25");
    await root().getByText(/Preview · Apply/).waitFor({timeout:5000});
    await page.keyboard.press("Escape"); await settle();
    assert.equal(await apply.count(),0);
    await select("Pin"); await settle();
    await menu(); assert.ok(await item("Delete").isDisabled());
    await item("Unpin").click(); await settle();
    await select("Isolate"); await settle(); await select("Exit isolation"); await settle();
    await select("Make editable"); await apply.click({timeout:6000}); await settle();
    await root().getByRole("radio",{name:"Face selection"}).click();
    await select("Split face");
    await root().getByLabel("Pattern").selectOption("fan");
    await apply.click({timeout:6000}); await settle();
    await root().getByText("Split face applied.").waitFor({timeout:5000});
    await root().getByRole("radio",{name:"Edge selection"}).click();
    await menu();
    await item("Split edge").click({timeout:5000});
    await root().getByLabel("Segments",{exact:true}).fill("3");
    await apply.click({timeout:6000}); await settle();
    await root().getByText("Split edge applied.").waitFor({timeout:5000});
    await root().getByRole("tab",{name:"Edit"}).click();
    for (const name of ["Undo","Redo"]) {
      await root().getByRole("button",{name,exact:true}).click();
      await settle();
    }
    assert.deepEqual(problems,[]);
  });

  it("clones an instance, parents it from the browser, and restores hidden geometry", async () => {
    const canvas = page.locator(".md-canvas"), b = await box(canvas);
    await root().getByRole("tab",{name:"Objects",exact:true}).click();
    const rows = root().locator(".pf-side.left .pf-name");
    const count = await rows.count();
    const menuAction = async name => {
      await page.mouse.click(b.x+18,b.y+b.height-25,{button:"right"});
      await page.getByRole("menuitem",{name,exact:true}).click({timeout:4000});
    };
    const commit = async () => {
      await root().getByRole("button",{name:"Apply",exact:true}).click({timeout:5000});
      await settle(450);
    };
    await root().getByRole("radio",{name:"Object selection"}).click();
    await rows.first().click(); await settle();
    await menuAction("Clone");
    await root().getByLabel("Clone type").selectOption("Instance");
    await commit();
    assert.equal(await rows.count(),count+1);
    await rows.first().click(); await settle();
    await rows.last().click({modifiers:["Shift"]}); await settle();
    await menuAction("Make child");
    await root().getByLabel("Parent",{exact:true}).selectOption({index:1});
    await commit();
    assert.match(await rows.last().getAttribute("title"),/Child of/);
    await rows.last().click(); await settle();
    await menuAction("Hide"); await settle();
    await menuAction("Unhide all"); await settle();
    await rows.last().click(); await settle();
    await menuAction("Delete"); await commit();
    assert.equal(await rows.count(),count);
    assert.deepEqual(problems,[]);
  });

  it("File > Export for games downloads the model as a GLB", async () => {
    await root().getByRole("tab", { name: "File" }).click();
    const [download] = await Promise.all([page.waitForEvent("download"), root().getByRole("button", { name: "Export for games" }).click()]);
    assert.match(download.suggestedFilename(), /\.glb$/);
    const chunks = []; for await (const c of await download.createReadStream()) chunks.push(c);
    assert.equal(Buffer.concat(chunks).subarray(0, 4).toString("latin1"), "glTF");
    await settle();
  });

  it("closes cleanly, leaving the project as it was", async () => {
    const before = await api("/project/tree");
    await root().getByRole("button", { name: "Close Modeller" }).click();
    const dialog = page.locator("dialog[open]"); await dialog.waitFor();
    assert.match(await dialog.innerText(), /unsaved changes\. Save it before closing\?/);      // never dropped without asking
    await dialog.getByRole("button", { name: "Cancel" }).click(); await settle();
    assert.match(await dialog.innerText(), /lose the unsaved changes\?/);                      // declining to save is confirmed once more
    await dialog.getByRole("button", { name: "Close without saving" }).click(); await settle();
    assert.equal(await root().count(), 0);
    assert.deepEqual((await api("/project/tree")).tree, before.tree);
  });
});
