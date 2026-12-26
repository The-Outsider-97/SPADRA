import assert from "node:assert/strict";
import { test } from "node:test";
import { autosaveLabel, backupLabel, elementSummary, formatBytes, formatStamp, offeredRecoveryCopies } from "../src/client/project_dialogs.js";

test("sizes are exact below 1 KB and rounded above", () => {
  assert.equal(formatBytes(0), "0 B");
  assert.equal(formatBytes(1023), "1023 B");
  assert.equal(formatBytes(1536), "1.5 KB");
  assert.equal(formatBytes(150 * 1024), "150 KB");
  assert.equal(formatBytes(5 * 1024 * 1024), "5.0 MB");
  assert.equal(formatBytes(null), "–");
  assert.equal(formatBytes(-1), "–");
  assert.equal(formatBytes(Number.NaN), "–");
});

test("stamps are shown as UTC to the minute and unknown text is left alone", () => {
  assert.equal(formatStamp("2026-11-02T13:55:01Z"), "2026-11-02 13:55 UTC");
  assert.equal(formatStamp("2026-11-02T13:55:01.123456+00:00"), "2026-11-02 13:55 UTC");
  assert.equal(formatStamp(null), "–");
  assert.equal(formatStamp("yesterday"), "yesterday");
});

test("element counts are listed largest first, ties by name", () => {
  assert.equal(elementSummary({}), "none");
  assert.equal(elementSummary({ wall: 3, slab: 1, door: 3 }), "door: 3, wall: 3, slab: 1");
});

test("a backup is described by when, which revision and how big", () => {
  assert.equal(backupLabel({ id: "20261102T135501Z-r4", created: "2026-11-02T13:55:01Z", name: "Hall", revision: 4, bytes: 2048 }), "2026-11-02 13:55 UTC · revision 4 · 2.0 KB");
});

test("autosave preference persists and interval changes leave only one dirty-only timer", async () => {
  const originalWindow = (globalThis as any).window;
  const storage = new Map<string, string>();
  const timers = new Map<number, { run: () => void; ms: number }>();
  let id = 0;
  (globalThis as any).window = {
    localStorage: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => { storage.set(key, value); },
      removeItem: (key: string) => { storage.delete(key); },
    },
    setInterval: (run: () => void, ms: number) => { timers.set(++id, { run, ms }); return id; },
    clearInterval: (timer: number) => { timers.delete(timer); },
  };
  try {
    const { Store } = await import("../src/client/store.js");
    const store = new Store();
    assert.equal(store.autosaveMinutes, 0);
    store.startAutosave();
    const saveTimers = () => new Map([...timers].filter(([, t]) => t.ms !== 60_000 || store.autosaveMinutes === 1));    // the one-minute recovery timer is separate
    assert.equal(saveTimers().size, 0);
    assert.equal(timers.size, 1);                                                                                          // ... and it is always there
    for (const minutes of [5, 10, 15, 30, 60]) {
      store.setAutosaveMinutes(minutes);
      assert.equal(saveTimers().size, 1);
      assert.equal(timers.size, 2);
      assert.equal([...saveTimers().values()][0].ms, minutes * 60_000);
    }
    const reopenedSession = new Store();
    assert.equal(reopenedSession.autosaveMinutes, 60);
    let calls = 0;
    (store as any).save = async () => { calls++; return true; };
    store.project = { dirty: false } as any;
    [...saveTimers().values()][0].run();
    assert.equal(calls, 0);
    store.project = { dirty: true } as any;
    [...saveTimers().values()][0].run();
    assert.equal(calls, 1);
    store.setAutosaveMinutes(0);
    assert.equal(saveTimers().size, 0);
    assert.equal(timers.size, 1);
  } finally {
    (globalThis as any).window = originalWindow;
  }
});

const copy = (over: Record<string, unknown> = {}) => ({ id: "20261221T091500Z-r7", project: "p1", created: "2026-12-21T09:15:00Z", name: "Hall", revision: 7, origin: "C:/work/Hall.spadra", bytes: 2048, current: false, ...over }) as any;

test("a recovery copy is described by project, time, revision and size; the open project's own copies are not offered; newest first", () => {
  assert.equal(autosaveLabel(copy()), "Hall · 2026-12-21 09:15 UTC · revision 7 · 2.0 KB");
  assert.equal(autosaveLabel(copy({ name: "" })), "Untitled · 2026-12-21 09:15 UTC · revision 7 · 2.0 KB");
  const offered = offeredRecoveryCopies([copy({ id: "a", created: "2026-12-20T10:00:00Z" }), copy({ id: "b", current: true }), copy({ id: "c", created: "2026-12-21T11:00:00Z" })]);
  assert.deepEqual(offered.map((x) => x.id), ["c", "a"]);
});

test("recovery copies are written every minute but only while there are unsaved changes, silently, and never saved over the project", async () => {
  const originalWindow = (globalThis as any).window;
  const timers = new Map<number, { run: () => void; ms: number }>();
  let id = 0;
  (globalThis as any).window = {
    localStorage: { getItem: () => null, setItem: () => undefined, removeItem: () => undefined },
    setInterval: (run: () => void, ms: number) => { timers.set(++id, { run, ms }); return id; },
    clearInterval: (t: number) => { timers.delete(t); },
  };
  try {
    const { Store } = await import("../src/client/store.js");
    const store = new Store();
    const posts: Array<[string, unknown]> = [];
    let answer: unknown = { autosaved: { id: "x" } };
    let fail = false;
    (store as any).api = { post: async (path: string, body: unknown) => { posts.push([path, body]); if (fail) throw new Error("offline"); return answer; }, get: async () => ({ autosaves: [copy()] }) };
    let saves = 0;
    (store as any).save = async () => { saves++; return true; };
    store.startRecoveryCopies();
    assert.equal(timers.size, 1);
    assert.equal([...timers.values()][0].ms, 60_000);
    store.project = { dirty: false } as any;
    assert.equal(await store.writeRecoveryCopy(), false);
    assert.equal(posts.length, 0);                                                                           // nothing to protect: nothing is written
    store.project = { dirty: true } as any;
    assert.equal(await store.writeRecoveryCopy(), true);
    assert.deepEqual(posts, [["/project/autosave", {}]]);
    answer = { autosaved: null };
    assert.equal(await store.writeRecoveryCopy(), false);                                                   // the server had nothing new to write
    fail = true;
    assert.equal(await store.writeRecoveryCopy(), false);                                                   // a failure is silent, the next minute tries again
    assert.equal(saves, 0);                                                                                 // the project itself is never saved by this
    assert.equal((await store.listRecoveryCopies()).length, 1);
    store.startRecoveryCopies();                                                                            // starting again replaces the timer
    assert.equal(timers.size, 1);
  } finally {
    (globalThis as any).window = originalWindow;
  }
});

test("work another running SPADRA is still writing is not offered as left behind", () => {
  assert.deepEqual(offeredRecoveryCopies([copy({ id: "a", in_use: true }), copy({ id: "b", in_use: false })]).map((a) => a.id), ["b"]);
});

test("a refused open offers backups only when the server names a damaged project that has some", async () => {
  const { damagedProject } = await import("../src/client/store.js");
  const { ApiError } = await import("../../tools/web/src/api.js");
  const details = { path: "C:/work/Hall.spadra", damaged: "project.json", backups: [{ id: "20261224T091500Z-r7", created: "2026-12-24T09:15:00Z", name: "Hall", revision: 7, bytes: 10 }] };
  assert.equal(damagedProject(new ApiError(400, "bad_request", "damaged", "", details))?.path, details.path);
  assert.equal(damagedProject(new ApiError(400, "bad_request", "damaged", "", { ...details, backups: [] })), null);
  assert.equal(damagedProject(new ApiError(404, "not_found", "no such project")), null);
  assert.equal(damagedProject(new Error("x")), null);
});

test("the recovery interval comes from the configuration and 0 turns it off", async () => {
  const originalWindow = (globalThis as any).window;
  const timers = new Map<number, number>();
  let id = 0;
  (globalThis as any).window = { localStorage: { getItem: () => null }, setInterval: (_: () => void, ms: number) => { timers.set(++id, ms); return id; }, clearInterval: (t: number) => { timers.delete(t); } };
  try {
    const { Store } = await import("../src/client/store.js");
    const store = new Store();
    store.boot = { recovery_copy_seconds: 20 } as any;
    store.startRecoveryCopies();
    assert.deepEqual([...timers.values()], [20_000]);
    store.boot = { recovery_copy_seconds: 0 } as any;
    store.startRecoveryCopies();
    assert.deepEqual([...timers.values()], []);
  } finally { (globalThis as any).window = originalWindow; }
});
