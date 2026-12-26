// Files made in the browser: ZIP, snapshots and interchange.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { ancestors, iconFor } from "../src/client/browser.js";
import { extensionOf, formatsFor, reportSections, statusText } from "../src/client/interchange.js";
import { progressText } from "../src/client/jobs_ui.js";
import { HOME_VIEW, cameraEye, cameraMatrices } from "../src/client/math3d.js";
import { editCommand } from "../src/client/properties.js";
import { ASPECTS, MAX_PIXELS, RESOLUTIONS, defaultSettings, meshArrays, qualityDefaults, sizeFor, snapshotCamera, snapshotFilename, type SnapshotInput } from "../src/client/snapshot_render.js";
import { sizeOf } from "../src/client/snapshot_ui.js";
import type { ConversionReport, Job, Pt3, TreeNode } from "../src/client/types.js";
import { defaultVisual } from "../src/client/visual_shading.js";
import { crc32, zipStore } from "../src/client/zip.js";

// ----------------------------------------------------------------------------------------------------
{ // zip
test("CRC-32 matches the standard check value", () => {
  assert.equal(crc32(new TextEncoder().encode("123456789")), 0xcbf43926);
  assert.equal(crc32(new Uint8Array()), 0);
});

test("a ZIP made here is read back byte for byte by Python's zipfile, which also verifies every CRC", () => {
  const png = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, ...Array.from({ length: 300 }, (_, i) => (i * 7) % 256)]);
  const entries = [{ name: "frame_0001.png", data: png }, { name: "frame_0002.png", data: png.slice().reverse() }, { name: "readme é.txt", data: new TextEncoder().encode("hello") }];
  const dir = mkdtempSync(join(tmpdir(), "zip-"));
  const file = join(dir, "t.zip");
  writeFileSync(file, zipStore(entries, new Date(2026, 10, 2, 13, 55, 30)));
  const script = "import sys, zipfile\nz = zipfile.ZipFile(sys.argv[1])\nassert z.testzip() is None\nsys.stdout.buffer.write('|'.join(f'{i.filename}:{len(z.read(i))}' for i in z.infolist()).encode('utf-8'))\n";
  const out = execFileSync("python3", ["-I", "-c", script, file]).toString().trim();
  assert.equal(out, `frame_0001.png:${png.length}|frame_0002.png:${png.length}|readme é.txt:5`);
  const check = "import sys, zipfile\nz = zipfile.ZipFile(sys.argv[1])\nsys.stdout.buffer.write(z.read('frame_0002.png'))\n";
  assert.deepEqual(new Uint8Array(execFileSync("python3", ["-I", "-c", check, file])), png.slice().reverse());
  assert.ok(readFileSync(file).length > 0);
});

test("an empty ZIP is valid and the same input gives the same bytes", () => {
  assert.equal(zipStore([]).length, 22);
  const e = [{ name: "a.bin", data: new Uint8Array([1, 2, 3]) }];
  const d = new Date(2026, 0, 1, 0, 0, 0);
  assert.deepEqual(zipStore(e, d), zipStore(e, d));
});
}

// ----------------------------------------------------------------------------------------------------
{ // snapshot
const input = (over: Partial<SnapshotInput> = {}): SnapshotInput => ({
  items: [], bounds: [[0, 0, 0], [10, 6, 3]], camera: { ...HOME_VIEW, distance: 30, target: [1, 2, 3], ortho: true }, extent: 6, grid: null, axes: null, visual: defaultVisual(), viewHeight: 600,
  colours: { paper: [1, 1, 1], ink: [0, 0, 0], grid: [0.8, 0.8, 0.8], axisX: [1, 0, 0], axisY: [0, 1, 0] }, ...over,
});

test("the presets give the usual sizes: 1080p, 1440p and 4K are 16:9", () => {
  const edge = (id: string): number => RESOLUTIONS.find((r) => r.id === id)?.edge ?? 0;
  assert.deepEqual(sizeFor(edge("1080p"), 16 / 9), { width: 1920, height: 1080 });
  assert.deepEqual(sizeFor(edge("1440p"), 16 / 9), { width: 2560, height: 1440 });
  assert.deepEqual(sizeFor(edge("4k"), 16 / 9), { width: 3840, height: 2160 });
  assert.deepEqual(sizeFor(edge("1080p"), 1), { width: 1920, height: 1920 });
});

test("the long edge stays the long edge for a portrait ratio", () => {
  assert.deepEqual(sizeFor(1920, 9 / 16), { width: 1080, height: 1920 });
  const s = sizeFor(1920, 0);                                                         // a nonsense ratio falls back rather than producing NaN
  assert.ok(Number.isFinite(s.width) && s.width > 0 && Number.isFinite(s.height) && s.height > 0);
});

test("the picture size is independent of the view's size: only its aspect matters, and only when asked", () => {
  const base = { resolution: "1080p", aspect: "view", customW: 640, customH: 480, customRatioW: 3, customRatioH: 2 };
  assert.deepEqual(sizeOf(base, 1.6), { width: 1920, height: 1200 });
  assert.deepEqual(sizeOf({ ...base, aspect: "16:9" }, 1.6), { width: 1920, height: 1080 });
  assert.deepEqual(sizeOf({ ...base, aspect: "custom" }, 1.6), { width: 1920, height: 1280 });
  assert.deepEqual(sizeOf({ ...base, resolution: "custom" }, 1.6), { width: 640, height: 480 });
  assert.deepEqual(sizeOf({ ...base, resolution: "4k" }, 1.6), { width: 3840, height: 2400 });
  assert.ok(ASPECTS.some((a) => a.id === "view") && 3840 * 2400 < MAX_PIXELS);
});

test("quality presets: draft is fast (no occlusion), the rest have it; shadows are the mode's, not a quality option", () => {
  assert.deepEqual(qualityDefaults("draft"), { antialias: true, occlusion: false, toneMapping: true });
  for (const q of ["standard", "high", "maximum"] as const) assert.deepEqual(qualityDefaults(q), { antialias: true, occlusion: true, toneMapping: true });
  const d = defaultSettings(1920, 1080);
  assert.equal(d.format, "png"); assert.equal(d.background.kind, "paper"); assert.equal(d.overlays.edges, false);
  assert.equal("shadows" in d, false); assert.equal(d.visual, undefined);                         // the picture starts from the view's own mode
});

test("the snapshot camera is the view's own unless asked, and never changes the view's", () => {
  const i = input();
  const same = snapshotCamera(i, defaultSettings(1920, 1080));
  assert.deepEqual(same, i.camera);
  assert.notEqual(same, i.camera);
  assert.notEqual(same.target, i.camera.target);
  const persp = snapshotCamera(i, { ...defaultSettings(1920, 1080), projection: "perspective" });
  assert.equal(persp.ortho, false); assert.equal(i.camera.ortho, true);
  const fit = snapshotCamera(i, { ...defaultSettings(1920, 1080), framing: "fit" });
  assert.deepEqual(fit.target, [5, 3, 1.5]);
  assert.deepEqual(i.camera.target, [1, 2, 3]);
  assert.equal(i.camera.distance, 30);
});

test("fit framing puts every corner of the model inside the picture, for both projections and any aspect", () => {
  const i = input();
  const lo = i.bounds?.[0] as Pt3, hi = i.bounds?.[1] as Pt3;
  for (const projection of ["orthographic", "perspective"] as const) for (const [w, h] of [[1920, 1080], [1000, 1000], [1080, 1920]] as const) {
    const cam = snapshotCamera(i, { ...defaultSettings(w, h), projection, framing: "fit" });
    const { viewProjection } = cameraMatrices(cam, w, h, i.extent);
    for (let k = 0; k < 8; k++) {
      const p: Pt3 = [k & 1 ? hi[0] : lo[0], k & 2 ? hi[1] : lo[1], k & 4 ? hi[2] : lo[2]];
      const x = (viewProjection[0] ?? 0) * p[0] + (viewProjection[4] ?? 0) * p[1] + (viewProjection[8] ?? 0) * p[2] + (viewProjection[12] ?? 0);
      const y = (viewProjection[1] ?? 0) * p[0] + (viewProjection[5] ?? 0) * p[1] + (viewProjection[9] ?? 0) * p[2] + (viewProjection[13] ?? 0);
      const wv = (viewProjection[3] ?? 0) * p[0] + (viewProjection[7] ?? 0) * p[1] + (viewProjection[11] ?? 0) * p[2] + (viewProjection[15] ?? 0);
      assert.ok(Math.abs(x / wv) <= 1.0001 && Math.abs(y / wv) <= 1.0001, `${projection} ${w}x${h} corner ${k} is outside: ${x / wv}, ${y / wv}`);
    }
    assert.ok(cameraEye(cam).every(Number.isFinite));
  }
});

test("mesh arrays carry a unit flat normal per triangle and skip faces that refer to nothing", () => {
  const v: Pt3[] = [[0, 0, 0], [2, 0, 0], [0, 2, 0]];
  const { positions, edges } = meshArrays(v, [[0, 1, 2], [0, 1, 9]], [[0, 1], [1, 2], [0, 9]]);
  assert.equal(positions.length, 18);
  for (let k = 0; k < 3; k++) assert.deepEqual([positions[k * 6 + 3], positions[k * 6 + 4], positions[k * 6 + 5]], [0, 0, 1]);
  assert.equal(edges.length, 12);
});

test("a degenerate triangle does not produce NaN normals", () => {
  const { positions } = meshArrays([[0, 0, 0], [1, 0, 0], [2, 0, 0]], [[0, 1, 2]], []);
  assert.ok(Array.from(positions).every(Number.isFinite));
});

test("file names are safe and say the size", () => {
  assert.equal(snapshotFilename("Villa: Nord/Süd?", { width: 1920, height: 1080, format: "png" }), "Villa-NordSüd-3d-1920x1080.png");
  assert.equal(snapshotFilename("", { width: 640, height: 480, format: "jpeg" }), "spadra-3d-640x480.jpg");
  assert.ok(!snapshotFilename("a".repeat(500), { width: 1, height: 1, format: "png" }).includes("a".repeat(100)));
});
}

// ----------------------------------------------------------------------------------------------------
{ // interchange
  const report = (over: Partial<ConversionReport> = {}): ConversionReport => ({ direction: "import", status: "partial", converted: { objects: 3, meshes: 2 }, lost: ["materials"], approximated: [], unsupported: ["curved faces"], errors: [], warnings: ["unit assumed"], assumptions: [], ...over } as ConversionReport);

  test("a conversion report lists what was kept, then what was not, leaving out empty lists", () => {
    const s = reportSections(report());
    assert.deepEqual(s.map((x) => x.title), ["Carried over", "Not carried over", "Not supported", "Warnings"]);
    assert.deepEqual(s[0]?.items, ["Objects: 3", "Meshes: 2"]);
    assert.deepEqual(reportSections(report({ converted: {}, lost: [], unsupported: [], warnings: [] })), []);
  });

  test("the status line says plainly whether anything was lost", () => {
    assert.match(statusText(report({ status: "complete" })), /Everything/);
    assert.match(statusText(report({ status: "partial" })), /could not be carried over/);
    assert.match(statusText(report({ status: "failed" })), /did not complete/);
  });

  test("the extension is the last part of the name, lower-cased", () => {
    assert.equal(extensionOf("Plan.Final.DXF"), "dxf");
    assert.equal(extensionOf("noext"), "noext");
  });

  test("formats come in the order they are offered, and an installation that lacks a library says why", () => {
    const store = { interop: { importModel: { sgeo: { available: true }, glb: { available: true }, stl: { available: true }, obj: { available: true }, ifc: { available: false, reason: "ifcopenshell is not installed" } },
      exportModel: {}, importDrawing: {}, exportDrawing: { dxf: { available: false, reason: "ezdxf is not installed" } } } } as never;
    const imp = formatsFor(store, "model", "import");
    assert.deepEqual(imp.map((f) => f.id), ["sgeo", "glb", "stl", "obj", "ifc"]);
    assert.equal(imp[4]?.state.available, false);
    assert.deepEqual(formatsFor(store, "model", "export").map((f) => f.id), ["sgeo", "glb", "stl", "obj"]);
    const dxf = formatsFor(store, "drawing", "export").find((f) => f.id === "dxf");
    assert.equal(dxf?.state.available, false);
    assert.equal(formatsFor({ interop: null } as never, "drawing", "import").every((f) => f.state.available), true);
  });

  test("every editable row maps to one command with the parameters the server expects", () => {
    const model = { kind: "model", ref: { model: "w1" } } as never;
    assert.deepEqual(editCommand(model, "width", 200), { op: "model.set_property", params: { id: "w1", key: "width", value: 200 } });
    assert.equal(editCommand(model, "custom:Fire rating", "60")?.op, "model.set_property");
    const sheet = { kind: "sheet", ref: { sheet: "s1" } } as never;
    assert.deepEqual(editCommand(sheet, "vp:v9:scale", "1:50"), { op: "sheet.set_viewport", params: { id: "s1", viewport: "v9", key: "scale", value: "1:50" } });
    assert.deepEqual(editCommand(sheet, "note:n3", "Hello"), { op: "sheet.set_note", params: { id: "s1", note: "n3", key: "text", value: "Hello" } });
    assert.deepEqual(editCommand(sheet, "name", "Plan"), { op: "sheet.set", params: { id: "s1", key: "name", value: "Plan" } });
    const view = { kind: "view", ref: { view: "v1" } } as never;
    assert.equal(editCommand(view, "name", "North")?.op, "view.rename");
    assert.equal(editCommand(view, "depth", 3)?.op, "view.set_section");
    assert.equal(editCommand(view, "looking", "flip")?.op, "view.flip_section");
    assert.equal(editCommand(view, "looking", "other"), null);
    const entity = { kind: "entity", ref: { drawing: "d1", entity: "e1" } } as never;
    assert.deepEqual(editCommand(entity, "tag_field", "mark"), { op: "draw.tag_field", params: { drawing: "d1", id: "e1", field: "mark" } });
    assert.deepEqual(editCommand(entity, "layer", "A-WALL"), { op: "draw.set_layer", params: { drawing: "d1", ids: ["e1"], layer: "A-WALL" } });
    assert.equal(editCommand(entity, "colour", "red"), null);
  });

  const node = (id: string, extra: Partial<TreeNode> = {}): TreeNode => ({ id, label: id, ...extra } as TreeNode);

  test("a row's icon is its own, else what it opens, else what it is", () => {
    assert.equal(iconFor(node("levels")), "levels");
    assert.equal(iconFor(node("r1", { report: "r1" })), "report");
    assert.equal(iconFor(node("family-f1", { dialog: "families", ref: "f1" })), "family");
    assert.equal(iconFor(node("x", { open: { kind: "sheet", id: "s" } })), "page");
    assert.equal(iconFor(node("x", { open: { kind: "drawing", id: "d" }, view_kind: "section" })), "section");
    assert.equal(iconFor(node("w1", { select: { model: "w1" } })), "wall");
    assert.equal(iconFor(node("cat-Stairs")), "stair");
  });

  test("the groups above a row are listed outermost first, and an unknown row has none", () => {
    const tree = [node("a", { children: [node("b", { children: [node("c")] }), node("d")] })];
    assert.deepEqual(ancestors(tree, "c"), ["a", "b"]);
    assert.deepEqual(ancestors(tree, "a"), []);
    assert.deepEqual(ancestors(tree, "zz"), []);
  });

  test("a running job says how far it is; a finished one says how it ended", () => {
    const job = (over: Partial<Job>): Job => ({ id: "j", kind: "export.model", label: "Export the model", status: "running", progress: 0.456, message: "Writing", created: 0, started: 0, finished: null, cancellable: true, error: null, hasFile: false, ...over });
    assert.equal(progressText(job({})), "Export the model: Writing (46%)");
    assert.equal(progressText(job({ status: "failed" })), "Export the model: failed");
    assert.equal(progressText(job({ status: "cancelled" })), "Export the model: cancelled");
  });
}
