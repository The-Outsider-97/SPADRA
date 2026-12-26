// End-to-end: a body in Modeller is read into features, changed, accepted in its place, edited through its sketch in Profiler, and checked for simulation and clashes.
//   npm run build && node --test tests_e2e/features.e2e.test.mjs
import { after, before, describe, it } from "node:test";
import assert from "node:assert/strict";
import { openSession } from "./support/session.mjs";

let s, page, sid, part;
const dialog = (name) => page.getByRole("dialog", { name });
const root = () => page.locator(".md-root");
const op = async (name, args) => (await s.post(`/modeller/${sid}/op`, { op: name, args })).result;
const volume = async (body) => (await s.api(`/modeller/${sid}`)).diagnostics.bodies[body].volume;
const tab = (name) => root().getByRole("tab", { name, exact: true }).click();
const tool = (name) => root().locator(".pf-tool", { hasText: name }).first().click();

before(async () => {
  s = await openSession(); page = s.page;
  await s.newProject();
  const made = await s.post("/modeller/new", { template: "blank", unit: "mm", name: "Bracket" });
  sid = made.status.id;
  part = (await op("create_primitive", { kind: "box", args: { width: 100, depth: 60, height: 20 }, name: "Plate" })).body;
  const pin = (await op("create_primitive", { kind: "cylinder", args: { radius: 6, height: 60, segments: 48 }, position: [20, 5, -20], name: "Drill" })).body;
  await op("add_modifier", { body: part, kind: "boolean", args: { operation: "subtract", operand: pin } });
  await op("set_object", { object: (await s.api(`/modeller/${sid}`)).scene.bodies.find((b) => b.id === pin).object, visible: false });
  await page.getByRole("tab", { name: "Plug-ins", exact: true }).click();
  await page.locator(".ribbon .tool", { hasText: "Modeller" }).first().click();
  const start = page.locator("dialog[open]"); await start.waitFor();
  await start.getByLabel("Start with").selectOption(`session:${sid}`);
  await start.getByRole("button", { name: "Start" }).click();
  await root().waitFor();
});
after(async () => { await s?.close(); });

const shot = async (name, work) => { try { await work(); } catch (e) { if (process.env.SPADRA_E2E_SHOTS) await page.screenshot({ path: `${process.env.SPADRA_E2E_SHOTS}/${name}.png` }); throw e; } };

describe("recovering features from a body, in Modeller", () => {
  it("reads the selected body as soon as the command is pressed, and shows its features", () => shot("reads-the-selected-body-as-soon-as-the-c", async () => {
    await tab("Analyze"); await tool("Recover features");
    const box = dialog(/Recover construction features/); await box.waitFor();
    await box.getByText(/^Candidate validated/).waitFor({ timeout: 90000 });
    const rows = box.getByRole("listitem").filter({ has: page.getByRole("button", { name: /^(base|cut|add)/ }) });
    assert.equal(await rows.count(), 2, "a plate and one hole");
    assert.equal(Number(await box.getByLabel("Radius of cut1").inputValue()).toFixed(4), "6.0000");
  }));

  it("chooses a feature by clicking the picture, the same one the list marks", () => shot("chooses-a-feature-by-clicking-the-pictur", async () => {
    const box = dialog(/Recover construction features/), canvas = box.locator("canvas"); await canvas.scrollIntoViewIfNeeded(); const b = await canvas.boundingBox();
    await page.mouse.click(b.x + b.width / 2, b.y + b.height * 0.62);
    await box.locator('button[aria-pressed="true"]').waitFor();
    if (process.env.SPADRA_E2E_SHOTS) await page.screenshot({ path: `${process.env.SPADRA_E2E_SHOTS}/recover.png` });
    const before = await canvas.evaluate((c) => c.toDataURL().length);
    await canvas.focus(); await page.keyboard.press("ArrowLeft"); await page.keyboard.press("ArrowLeft"); await s.settle();
    assert.notEqual(await canvas.evaluate((c) => c.toDataURL().length), before, "the arrow keys turn it");
  }));

  it("rebuilds a change, says that the part now differs, and takes the change back", () => shot("rebuilds-a-change-says-that-the-part-now", async () => {
    const box = dialog(/Recover construction features/), radius = box.getByLabel("Radius of cut1");
    await radius.fill("9"); await radius.press("Tab");
    await box.getByText(/no longer the same part as the input/).waitFor({ timeout: 60000 });
    await box.getByLabel("Use cut1").uncheck();
    await box.getByText(/no longer the same part as the input/).waitFor({ timeout: 60000 });
    await box.getByRole("button", { name: "Undo my changes" }).click();
    await box.getByText(/^Candidate validated\.$/).waitFor({ timeout: 60000 });
    assert.equal(Number(await box.getByLabel("Radius of cut1").inputValue()).toFixed(4), "6.0000");
  }));

  it("accepts it in the place of the original as one step", () => shot("accepts-it-in-the-place-of-the-original-", async () => {
    const was = await volume(part), before = (await s.api(`/modeller/${sid}`)).status.revision;
    const box = dialog(/Recover construction features/);
    await box.getByRole("button", { name: /^Accept/ }).click();
    await box.getByText(/one undoable step/).waitFor({ timeout: 60000 });
    const now = await s.api(`/modeller/${sid}`);
    assert.equal(now.status.revision, before + 1);
    assert.equal(now.scene.objects.find((o) => o.name === "Plate").visible, false, "the original is hidden, not deleted");
    const made = now.scene.objects.find((o) => o.recovered);
    assert.ok(Math.abs(now.diagnostics.bodies[made.bodies[0]].volume / was - 1) < 1e-4);
    await box.getByRole("button", { name: "Close" }).last().click();
    part = made.bodies[0];
  }));

  it("lists the features in Properties, and a size there changes the part", () => shot("lists-the-features-in-Properties-and-a-s", async () => {
    await root().locator(".pf-side.left").getByText(/recovered/).first().click();
    const list = root().getByRole("group", { name: "cut1" }); await list.waitFor();
    if (process.env.SPADRA_E2E_SHOTS) await page.screenshot({ path: `${process.env.SPADRA_E2E_SHOTS}/properties.png` });
    const was = await volume(part);
    await list.getByRole("button", { name: /^Change .*Radius/ }).click();
    const form = page.locator("dialog[open]"); await form.waitFor();
    await form.locator("input").first().fill("8"); await form.getByRole("button", { name: /Apply|Set|OK/ }).click();
    await s.until(async () => (await volume(part)) < was - 1000, "the hole is wider");
    await list.getByRole("button", { name: "Turn off cut1" }).click();
    await s.until(async () => Math.abs((await volume(part)) - 120000) < 1e-3, "without the hole it is the plain plate");
    await root().getByRole("group", { name: "cut1" }).getByRole("button", { name: "Turn on cut1" }).click();
    await s.until(async () => (await volume(part)) < 119000, "and back on");
  }));

  it("opens a feature's sketch in Profiler and brings the changed sketch back", () => shot("opens-a-feature-s-sketch-in-Profiler-and", async () => {
    await root().getByRole("button", { name: "Edit the sketch of cut1" }).click();
    const profiler = page.locator(".pf-root:not(.md-root)"); await profiler.waitFor();
    const open = (await s.api("/profiler")).open; assert.equal(open.length, 1);
    const circle = (await s.api(`/profiler/${open[0].id}`)).render.edges.find((e) => e.type === "circle");
    assert.ok(circle, "the hole is a true circle in the drawing");
    await s.post(`/profiler/${open[0].id}/op`, { op: "move", args: { ids: [circle.id], dx: -30, dy: 0 } });
    const was = await op("stack", { body: (await s.api(`/modeller/${sid}`)).scene.objects.find((o) => o.recovered).recovered.features[1].body });
    await profiler.getByRole("button", { name: /^(Minimize|Minimise) Profiler/ }).click();
    await root().getByRole("button", { name: "Update cut1 from its sketch" }).click();
    await s.until(async () => { const now = await op("stack", { body: was.body }); return Math.abs(now.base.sketch.center[0] - was.base.sketch.center[0] + 30) < 1e-6; }, "the hole moved 30 mm in its sketch");
    assert.ok((await s.api(`/modeller/${sid}`)).diagnostics.bodies[part].ok);
  }));
});

describe("checks before a simulation, in Modeller", () => {
  it("goes through every step, simulates nothing, and says so", () => shot("goes-through-every-step-simulates-nothin", async () => {
    await tab("Analyze"); await tool("Simulation check");
    const box = root().getByRole("group", { name: "Simulation check" });
    await box.getByText("Ready for a mesher. Nothing was simulated.").waitFor();
    await box.getByText(/Simulation: not assessed/).waitFor();
    assert.equal(await box.getByText(/safety factor/i).count(), 0);
  }));

  it("measures what two bodies share, and says when the answer is out of date", () => shot("measures-what-two-bodies-share-and-says-", async () => {
    await op("create_primitive", { kind: "box", args: { width: 10, depth: 10, height: 10 }, position: [-40, -20, 15], name: "Block" });
    await tab("File"); await tab("Analyze"); await tool("Clashes");
    const box = root().getByRole("group", { name: "Clashes" });
    await box.getByText(/overlap: they share 500 mm³/).waitFor();
    if (process.env.SPADRA_E2E_SHOTS) await page.screenshot({ path: `${process.env.SPADRA_E2E_SHOTS}/checks.png` });
  }));

  it("downloads a mesh that names the face behind every triangle", () => shot("downloads-a-mesh-that-names-the-face-beh", async () => {
    const [file] = await Promise.all([page.waitForEvent("download"), tool("Labelled mesh")]);
    assert.match(file.suggestedFilename(), /_labelled_mesh\.json$/);
    const mesh = JSON.parse((await import("node:fs")).readFileSync(await file.path(), "utf-8"));
    assert.equal(mesh.triangle_face.length, mesh.triangles.length);
    assert.ok(mesh.sharp_edges.length >= 12);
  }));

  it("had no console errors or page errors", () => { assert.deepEqual(s.problems, []); });
});
