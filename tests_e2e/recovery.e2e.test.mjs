// Work that must survive: a killed server, another window's unsaved work, a damaged project, and the recovery of construction features from a mesh, all through the real dialogs.
import { after, before, describe, it } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { openSession, startServer } from "./support/session.mjs";

let s, page;
const dialog = (name) => page.getByRole("dialog", { name });
const menu = async (...items) => { await page.getByRole("tab", { name: "File", exact: true }).or(page.getByRole("button", { name: "File", exact: true })).first().click(); for (const i of items) await page.getByRole("menuitem", { name: i }).first().click(); };

before(async () => { s = await openSession(); page = s.page; await s.newProject(); });
after(async () => { await s?.close(); });

/** An OBJ of a 100 × 60 × 20 plate with a 12 mm through hole of 96 sides, made here so the test depends on no file. */
function plateWithHole() {
  const v = [], f = [], n = 96, r = 6, cx = 40, cy = 30, box = [[0, 0], [100, 0], [100, 60], [0, 60]];
  const ring = (z) => { const base = v.length + 1; for (let i = 0; i < n; i++) v.push([cx + r * Math.cos(2 * Math.PI * i / n), cy + r * Math.sin(2 * Math.PI * i / n), z]); return base; };
  const rect = (z) => { const base = v.length + 1; for (const [x, y] of box) v.push([x, y, z]); return base; };
  const rb = ring(0), rt = ring(20), bb = rect(0), bt = rect(20);
  for (let i = 0; i < 4; i++) { const j = (i + 1) % 4; f.push([bb + i, bb + j, bt + j], [bb + i, bt + j, bt + i]); }
  for (let i = 0; i < n; i++) { const j = (i + 1) % n; f.push([rb + i, rt + j, rb + j], [rb + i, rt + i, rt + j]); }
  const corner = (i) => { const a = 2 * Math.PI * (i + 0.5) / n; const [x, y] = [Math.cos(a), Math.sin(a)]; return x > 0 ? (y > 0 ? 2 : 1) : (y > 0 ? 3 : 0); };
  for (let i = 0; i < n; i++) {
    const j = (i + 1) % n, a = corner(i), b = corner(j);
    f.push([rt + i, bt + a, rt + j], [rb + i, rb + j, bb + a]);
    if (a !== b) f.push([rt + j, bt + a, bt + b], [rb + j, bb + b, bb + a]);
  }
  return [...v.map((p) => `v ${p.map((c) => c.toFixed(6)).join(" ")}`), ...f.map((t) => `f ${t.join(" ")}`)].join("\n");
}

describe("recovering work in a browser", () => {
  it("offers the unsaved work of a server that was killed, opens it as a new project, and keeps the copy until it is saved", async () => {
    const level = (await s.api("/project/tree")).levels[0].id;
    await s.cmd("model.add_wall", { start: [0, 0], end: [6000, 0], level, thickness: 200, height: 3 });
    const written = await s.post("/project/autosave");
    assert.ok(written.autosaved, "a recovery copy is written while there are unsaved changes");
    s.server.kill("SIGKILL");
    await new Promise((ok) => s.server.once("exit", ok));
    const next = await startServer(s.dataDir);
    s.server = next.server;
    await page.goto("about:blank"); await page.goto(next.url);
    const offer = dialog("Recover unsaved work");
    await offer.waitFor();
    await offer.getByRole("list", { name: "Unsaved work" }).getByRole("button").first().click();
    await s.until(async () => (await s.api("/project/properties")).name.endsWith("(recovered)"), "the recovered project is open");
    const props = await s.api("/project/properties");
    assert.deepEqual([props.path, props.dirty, props.counts.elements.wall ?? props.counts.elements.Walls], [null, true, 1]);
    assert.ok(readdirSync(join(s.dataDir, "autosave")).some((d) => !d.startsWith(".")), "the copy stays until the recovered project is saved");
    await s.post("/project/save", {});
    assert.deepEqual((await s.api("/project/autosaves")).autosaves, []);
  });

  it("does not offer the work another window still has open, and leaves it alone", async () => {
    const second = await startServer(s.dataDir), other = await s.context.newPage();
    try {
      await other.goto(second.url);
      const call = (path, body) => other.evaluate(async ([p, b]) => { const r = await fetch(`/api${p}`, { method: "POST", headers: { "X-SLAI-Spadra": "1", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify(b ?? {}) }); return (await r.json()).data; }, [path, body]);
      await call("/project/new", { name: "Other window" });
      await call("/command", { op: "project.set", params: { description: "work in progress" } });
      await call("/project/autosave");
      const seen = (await s.api("/project/autosaves")).autosaves;
      assert.deepEqual(seen.map((a) => [a.name, a.in_use]), [["Other window", true]]);
      await menu(/Recover unsaved work/);
      await page.getByText("There is no unsaved work to recover.").waitFor();
      assert.equal((await s.post("/project/autosave/discard", { project: seen[0].project })).removed, 0, "nor can it be thrown away from here");
    } finally { second.server.kill("SIGKILL"); await other.close(); }
    await s.until(async () => (await s.api("/project/autosaves")).autosaves.every((a) => !a.in_use), "once that window is gone its work is offered");
    await menu(/Recover unsaved work/);
    const offer = dialog("Recover unsaved work");
    await offer.getByText("Other window").waitFor();
    await offer.getByRole("button", { name: "Throw away" }).click();
    await s.until(async () => !(await s.api("/project/autosaves")).autosaves.length, "thrown away on request");
    await page.keyboard.press("Escape");
  });

  it("opens a backup when the project's own file list is damaged, without touching the damaged folder", async () => {
    await s.cmd("project.set", { name: "Harbour" });
    const { path } = await s.post("/project/save", {});
    await s.cmd("project.set", { description: "second version" });
    await s.post("/project/save", {});
    await s.post("/project/close", {});
    writeFileSync(join(path, "project.json"), '{"format": "spadra.project", ');
    const damaged = readFileSync(join(path, "project.json"), "utf8");
    await page.reload();
    await page.getByRole("button", { name: /^Latest Project/ }).click();
    const offer = dialog("This project is damaged");
    await offer.waitFor();
    assert.ok(await offer.getByRole("list", { name: "Backups of the damaged project" }).getByRole("button").count() >= 1);
    await offer.getByRole("list", { name: "Backups of the damaged project" }).getByRole("button").first().click();
    await s.until(async () => (await s.api("/project/properties")).name === "Harbour (recovered)", "the backup is open");
    await page.getByRole("treeitem", { name: /^Level 01/ }).first().waitFor();
    assert.equal(readFileSync(join(path, "project.json"), "utf8"), damaged);
    assert.ok(existsSync(join(path, "model.sgeo")));
  });

  it("saves automatically only when the person chooses it, at the interval chosen", async () => {
    await menu(/^Autosave/);
    const setting = dialog("Automatic saving");
    await setting.waitFor();
    const select = setting.getByLabel(/Autosave interval|Save changes automatically/).first();
    assert.equal(await select.inputValue(), "0", "off until it is chosen");
    await select.selectOption("5"); await setting.getByRole("button", { name: "Apply" }).click();
    await page.reload(); await page.getByRole("treeitem", { name: /^Level 01/ }).first().waitFor();
    assert.equal(await page.evaluate(() => localStorage.getItem("spadra.autosaveMinutes")), "5", "and kept for the next time");
    await page.evaluate(() => localStorage.setItem("spadra.autosaveMinutes", "0"));
  });
});

describe("recovering construction features in a browser", () => {
  it("analyses a mesh, shows the evidence, accepts twice into one model, and undoes", async () => {
    await s.post("/modeller/new", { template: "blank", unit: "mm", name: "Recovered parts" });
    await page.reload(); await page.getByRole("treeitem", { name: /^Level 01/ }).first().waitFor();
    await page.getByRole("tab", { name: "Insert", exact: true }).click();
    await page.getByRole("button", { name: "Recover features" }).first().click();
    const box = dialog(/Recover/);
    await box.waitFor();
    await box.getByLabel("Mesh (OBJ) or points (XYZ)").setInputFiles({ name: "plate.obj", mimeType: "text/plain", buffer: Buffer.from(plateWithHole()) });
    await box.getByRole("button", { name: /Analyse/ }).click();
    await box.getByText(/Candidate validated/).waitFor({ timeout: 60000 });
    await box.getByText(/passed every gate/).waitFor();
    const model = async () => (await s.api("/modeller")).open.find((o) => o.name === "Recovered parts");
    const start = await model();
    await box.getByRole("button", { name: "Accept into model" }).click();
    const first = await s.until(async () => { const m = await model(); return m.revision > start.revision && m; }, "the part is in the model", 60000);
    assert.equal(first.entities.parameters, 3, "base height, overshoot and the hole's radius");
    await box.getByRole("button", { name: /Analyse/ }).click();
    await s.until(() => box.getByRole("button", { name: "Accept into model" }).isEnabled(), "analysed again", 60000);
    await box.getByRole("button", { name: "Accept into model" }).click();
    const second = await s.until(async () => { const m = await model(); return m.entities.parameters === 6 && m; }, "a second part has its own parameters", 60000);
    assert.equal(second.entities.objects, first.entities.objects * 2);
    await box.getByRole("button", { name: "Undo accept" }).click();
    await s.until(async () => (await model()).entities.parameters === 3, "one Undo removes the second part");
  });

  it("had no console errors or page errors", () => { assert.deepEqual(s.problems, []); });
});
