// What an end-to-end test needs around its own steps: the real server on a free port, the real built client, a real browser, and the project's API as the page itself calls it.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const SLAI = process.env.SPADRA_SLAI_ROOT ?? resolve(dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "..");
const PYTHON = process.env.PYTHON ?? (process.platform === "win32" ? "python" : "python3");
const freePort = () => new Promise((ok, fail) => { const s = createServer(); s.once("error", fail); s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => ok(port)); }); });

export async function startServer(dataDir) {
  const server = spawn(PYTHON, ["-m", "applications.SPADRA", "--no-browser", "--port", String(await freePort()), "--data-dir", dataDir], { cwd: SLAI, stdio: ["ignore", "pipe", "pipe"] });
  let out = "";
  const url = await new Promise((ok, fail) => {
    const timer = setTimeout(() => fail(new Error(`SPADRA did not start:\n${out}`)), 30000);
    server.stdout.on("data", (d) => { out += d; const m = /Open\s*:\s*(http\S+)/.exec(out); if (m) { clearTimeout(timer); ok(m[1]); } });
    server.stderr.on("data", (d) => { out += d; });
    server.on("exit", (code) => { clearTimeout(timer); fail(new Error(`SPADRA exited (${code}):\n${out}`)); });
  });
  return { server, url };
}

export async function openSession({ width = 1672, height = 941 } = {}) {
  const dataDir = mkdtempSync(join(tmpdir(), "spadra-e2e-"));
  const problems = [];
  const s = { dataDir, problems, ...(await startServer(dataDir)) };
  s.browser = await chromium.launch({ ...(process.env.SPADRA_CHROMIUM ? { executablePath: process.env.SPADRA_CHROMIUM } : {}),
    args: ["--use-gl=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", ...(process.getuid?.() === 0 ? ["--no-sandbox"] : [])] });
  s.context = await s.browser.newContext({ viewport: { width, height }, acceptDownloads: true });
  s.page = await s.context.newPage();
  s.page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  s.page.on("console", (m) => { if (m.type() === "error" && !/status of 4\d\d/.test(m.text())) problems.push(`console: ${m.text()}`); });      // a refused request is part of several tests
  await s.page.goto(s.url);
  s.api = (path, init) => s.page.evaluate(async ([p, i]) => {
    const r = await fetch(`/api${p}`, { ...(i ?? {}), headers: { "X-SLAI-Spadra": "1", "Content-Type": "application/json" }, credentials: "same-origin" });
    const body = await r.json();
    if (!body.ok) throw new Error(`${p}: ${JSON.stringify(body.error)}`);
    return body.data;
  }, [path, init]);
  s.post = (path, body) => s.api(path, { method: "POST", body: JSON.stringify(body ?? {}) });
  s.cmd = async (op, params) => (await s.post("/command", { op, params })).result;
  s.settle = () => s.page.waitForTimeout(350);
  // Wait for what the project says rather than for a fixed time: a slow computer is not a failure, a wrong answer still is.
  s.until = async (check, what, ms = 15000) => {
    const end = Date.now() + ms;
    for (let last; ;) {
      try { last = await check(); if (last) return last; } catch (e) { last = e; }
      if (Date.now() > end) throw new Error(`${what}: not reached (last: ${last instanceof Error ? last.message : JSON.stringify(last)})`);
      await s.page.waitForTimeout(60);
    }
  };
  s.newProject = async () => {
    await s.page.getByRole("button", { name: "New Project", exact: true }).click();
    await s.page.getByRole("button", { name: "Create" }).click();
    await s.page.getByRole("treeitem", { name: /^Level 01/ }).first().waitFor();
  };
  s.close = async () => { await s.browser?.close(); s.server?.kill(); rmSync(dataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); };
  return s;
}
