import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { ModellerApi } from "../src/client/modeller_api.js";

/** The routes the server really registers for Modeller and the plug-in list (read from the Python source, so the client cannot drift from it; run from the SPADRA folder, as npm test does). */
const SERVER = [readFileSync("modeller/api.py", "utf8"), readFileSync("routes.py", "utf8")].join("\n");
const ROUTES = [...SERVER.matchAll(/@router\.route\("(GET|POST)", "([^"]+)"\)/g)].map((m) => ({ method: m[1]!, pattern: new RegExp(`^${m[2]!.replace(/\{[^}]+\}/g, "[^/]+")}$`) }));

interface Call { method: string; path: string; body?: unknown }
function recorder(): { calls: Call[]; client: never } {
  const calls: Call[] = [];
  const answer = (method: string) => async (path: string, body?: unknown) => { calls.push({ method, path: `/api${path.split("?")[0]}`, body }); return {}; };
  return { calls, client: { get: answer("GET"), post: answer("POST"), put: answer("PUT"), delete: answer("DELETE"), upload: async (path: string) => { calls.push({ method: "POST", path: `/api${path.split("?")[0]}` }); return {}; } } as never };
}

test("every Modeller client call goes to a route the server registers, with the method it expects", async () => {
  const { calls, client } = recorder();
  const api = new ModellerApi(client); const sid = "abc123";
  await api.info(); await api.catalog(); await api.create({ template: "blank", name: "M", unit: "mm" }); await api.open({ path: "x.sgeo" }); await api.state(sid);
  await api.op(sid, "create_primitive", {}); await api.preview(sid, "create_primitive"); await api.undo(sid); await api.redo(sid); await api.save(sid, {}); await api.autosave(sid);
  await api.exportFile(sid, { path: "a.sgeo" }); await api.check(sid); await api.send(sid, { mode: "embedded" }); await api.resync({ id: "e1", sid }); await api.importProfile(sid, {});
  await api.refreshProfile(sid, { body: "b1", from: { sid: "p" } }); await api.sectionToProfiler(sid, { body: "b1", axis: "z", offset: 0 }); await api.assistant(sid); await api.ask(sid, "Check the model");
  await api.approve(sid, "p1"); await api.reject(sid, "p1"); await api.library(); await api.close(sid, false); await api.openUpload(new File(["x"], "a.sgeo"));
  assert.ok(calls.length >= 24);
  for (const c of calls) assert.ok(ROUTES.some((r) => r.method === c.method && r.pattern.test(c.path)), `${c.method} ${c.path} is not a server route`);
});

test("an operation carries its name, its arguments and the wish for a fresh view and the revision it was made on", async () => {
  const { calls, client } = recorder();
  await new ModellerApi(client).op("s1", "set_param", { key: "W", value: 5 }, { view: true, expected_revision: 3 });
  assert.deepEqual(calls[0]!.body, { op: "set_param", args: { key: "W", value: 5 }, view: true, expected_revision: 3 });
  await new ModellerApi(client).op("s1", "stack", { body: "b1" });
  assert.deepEqual(calls[1]!.body, { op: "stack", args: { body: "b1" } });
});

test("approving a proposal can name the revision it was made for", async () => {
  const { calls, client } = recorder();
  await new ModellerApi(client).approve("s1", "p1", 4); await new ModellerApi(client).approve("s1", "p2");
  assert.deepEqual(calls[0]!.body, { expected_revision: 4 }); assert.deepEqual(calls[1]!.body, {});
});

test("Modeller is wired into the Plug-ins menu and opens its own window", () => {
  const shell = readFileSync("src/client/shell.ts", "utf8");
  assert.match(shell, /import \{ ModellerWorkspace, openModeller \} from "\.\/modeller_ui\.js"/);
  assert.match(shell, /id === "modeller"\) return T\(id, label, icon, true, \{ run: \(\) => \{ void openModeller\(\); \}/);
  assert.match(shell, /Edit in Modeller/);
});
