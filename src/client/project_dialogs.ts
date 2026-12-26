/** Project properties and recovery from a backup (section 19). The facts come from the server; nothing here is estimated. */
import { ApiError } from "../../../tools/web/src/api.js";
import { h, labelled } from "../../../tools/web/src/dom.js";
import { openDialog, toast } from "../../../tools/web/src/ui.js";
import { formatBytes as kitBytes } from "../../../tools/web/src/util.js";
import { ensureClean } from "./dialogs.js";
import type { Store } from "./store.js";
import type { AutosaveInfo, BackupInfo, DamagedProject, ProjectProperties, ProjectSummary } from "./types.js";

/** 1536 → "1.5 KB" (the kit's formatter), with a dash where the size is not known. */
export function formatBytes(n: number | null): string {
  return n === null || !Number.isFinite(n) || n < 0 ? "–" : kitBytes(n);
}

/** "2026-11-02T13:55:01Z" → "2026-11-02 13:55 UTC". Anything that is not an ISO time is shown as it is. */
export function formatStamp(iso: string | null): string {
  if (!iso) return "–";
  const m = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(iso);
  return m ? `${m[1]} ${m[2]} UTC` : iso;
}

/** The elements counted by category, largest first: "2 walls"-style wording is avoided because categories are the model's own names. */
export function elementSummary(counts: Record<string, number>): string {
  const rows = Object.entries(counts).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  return rows.length ? rows.map(([k, n]) => `${k}: ${n}`).join(", ") : "none";
}

export function backupLabel(b: BackupInfo): string {
  return `${formatStamp(b.created)} · revision ${b.revision} · ${formatBytes(b.bytes)}`;
}

/** One line for a recovery copy: when it was written, which project, and how far the work had got. */
export function autosaveLabel(a: AutosaveInfo): string {
  return `${a.name || "Untitled"} · ${formatStamp(a.created)} · revision ${a.revision} · ${formatBytes(a.bytes)}`;
}

/** The recovery copies worth offering: those of the project that is open now are not (its own work is on screen), nor those another running SPADRA is writing. Newest first. */
export function offeredRecoveryCopies(all: AutosaveInfo[]): AutosaveInfo[] {
  return all.filter((a) => !a.current && !a.in_use).sort((x, y) => (x.created < y.created ? 1 : x.created > y.created ? -1 : 0));
}

const friendly = (e: unknown, fallback: string): string => (e instanceof ApiError ? e.friendly : fallback);

export async function propertiesDialog(store: Store, onRecover: () => void): Promise<void> {
  let props: ProjectProperties;
  try { props = await store.api.get<ProjectProperties>("/project/properties"); } catch (e) { toast(friendly(e, "The project's properties could not be read."), { kind: "error" }); return; }
  const name = h("input", { type: "text", id: "project-name", value: props.name, attrs: { maxlength: 80, autocomplete: "off" } });
  const description = h("textarea", { id: "project-description", attrs: { rows: 4, maxlength: 2000 } });
  description.value = props.description;
  const message = h("p", { class: "muted", attrs: { role: "alert" } });
  const row = (k: string, v: string): HTMLElement => h("tr", {}, h("th", { text: k, attrs: { scope: "row" } }), h("td", { text: v }));
  const facts = h("table", { class: "schedule", attrs: { "aria-label": "Project facts" } }, h("tbody", {},
    row("Saved at", props.path ?? "Not saved yet"), row("Format", props.format), row("Drawing unit", `${props.unit} (the 3D model is always in ${props.model_unit})`),
    row("Created", formatStamp(props.created)), row("Last saved", formatStamp(props.modified)), row("Revision", String(props.revision)),
    row("Levels / views / sheets", `${props.counts.levels} / ${props.counts.views} / ${props.counts.sheets}`), row("Model elements", elementSummary(props.counts.elements)),
    row("Unsaved changes", props.dirty ? "Yes" : "No")));
  const files = Object.entries(props.files);
  const fileTable = files.length
    ? h("table", { class: "schedule", attrs: { "aria-label": "Project files" } }, h("thead", {}, h("tr", {}, ["File", "Size", "SHA-256 (as saved)"].map((c) => h("th", { text: c })))),
        h("tbody", {}, files.map(([rel, i]) => h("tr", {}, h("td", { text: rel }), h("td", { class: "num", text: formatBytes(i.bytes) }), h("td", { class: "hash", text: i.sha256 ? `${i.sha256.slice(0, 16)}…` : "–", attrs: { title: i.sha256 ?? "" } })))))
    : h("p", { class: "muted", text: "No files yet: the project is written when it is first saved." });
  const backups = props.backups.length
    ? h("p", { class: "muted", text: `${props.backups.length} backup${props.backups.length === 1 ? "" : "s"} (the newest ${props.backups_kept} are kept). The latest is from ${formatStamp(props.backups[0]!.created)}.` })
    : h("p", { class: "muted", text: props.path ? "No backups yet: one is made each time a saved project is saved again." : "Backups start once the project has been saved." });
  const recover = h("button", { type: "button", id: "project-open-recover", class: "tool-inline", text: "Recover from a backup…", disabled: props.backups.length === 0,
    on: { click: () => { handle.close(false); onRecover(); } } });
  const handle = openDialog<boolean>({
    title: "Project properties", eyebrow: props.name, size: "wide", focus: () => name,
    body: h("div", { css: { display: "grid", gap: "1rem" } }, labelled("Project name", name), labelled("Description", description), message, facts, h("h3", { text: "Files" }), fileTable, h("h3", { text: "Backups" }), backups, recover),
    actions: [{
      label: "Apply", kind: "primary",
      run: async () => {
        const next = name.value.trim();
        if (!next) { message.textContent = "A project needs a name."; return undefined; }
        if (next === props.name && description.value === props.description) return true;        // nothing changed: no edit, no undo step
        const params: Record<string, unknown> = {};
        if (next !== props.name) params["name"] = next;
        if (description.value !== props.description) params["description"] = description.value;
        return (await store.run("project.set", params)) ? true : undefined;
      },
    }],
  });
  await handle.result;
}

export async function recoverDialog(store: Store): Promise<void> {
  let props: ProjectProperties;
  try { props = await store.api.get<ProjectProperties>("/project/properties"); } catch (e) { toast(friendly(e, "The backups could not be listed."), { kind: "error" }); return; }
  if (!props.path) { toast("This project has not been saved, so it has no backups.", { kind: "info" }); return; }
  if (!props.backups.length) { toast("There are no backups yet. One is made each time a saved project is saved again.", { kind: "info" }); return; }
  const state = await ensureClean(store);
  if (!state) return;
  let handle: ReturnType<typeof openDialog<true>> | null = null;
  const pick = (b: BackupInfo): void => { void store.recover(b.id, state === "discard").then((ok) => { if (ok) { handle?.close(true); toast("Opened the backup as a new, unsaved copy. Use Save As to keep it.", { kind: "ok", timeoutMs: 5000 }); } }); };
  const list = h("ul", { class: "recent-list", attrs: { "aria-label": "Backups" } }, props.backups.map((b) => h("li", {}, h("button", { type: "button", data: { backup: b.id }, on: { click: () => pick(b) } },
    h("strong", { text: backupLabel(b) }), h("span", { class: "path", text: b.name })))));
  handle = openDialog<true>({
    title: "Recover from a backup", size: "wide", noCancel: false,
    body: h("div", { css: { display: "grid", gap: ".8rem" } }, h("p", { text: `Backups of “${props.name}” are copies of the previous version, made each time the project was saved again. Choosing one opens it as a new, unsaved copy; the saved project and the backup are not changed.` }), list),
    actions: [],
  });
  await handle.result;
}

/** A project whose own file list is damaged: its backups are complete projects, so offer them. Resolves to the opened copy, or null when none was chosen. */
export async function damagedProjectDialog(store: Store, damage: DamagedProject, reason: string, discard: boolean): Promise<ProjectSummary | null> {
  const message = h("p", { class: "muted", attrs: { role: "alert" } });
  const pick = async (b: BackupInfo): Promise<void> => {
    try { handle.close(await store.api.post<ProjectSummary>("/project/recover", { backup: b.id, path: damage.path, discard })); }
    catch (e) { message.textContent = friendly(e, "That backup could not be opened."); }
  };
  const list = h("ul", { class: "recent-list", attrs: { "aria-label": "Backups of the damaged project" } }, damage.backups.map((b) => h("li", {}, h("button", { type: "button", data: { backup: b.id }, on: { click: () => { void pick(b); } } },
    h("strong", { text: backupLabel(b) }), h("span", { class: "path", text: b.name })))));
  const handle = openDialog<ProjectSummary>({
    title: "This project is damaged", size: "wide", noCancel: false,
    body: h("div", { css: { display: "grid", gap: ".8rem" } }, h("p", { text: reason }), h("p", { text: "Its folder still holds the versions below. Choosing one opens it as a new, unsaved copy; nothing in the damaged folder is changed." }), list, message),
    actions: [],
  });
  return (await handle.result) ?? null;
}

/** Unsaved work left behind by a crash or a closed window. Choosing one opens it as a new, unsaved project; "Throw away" removes the copies of that project. `quiet` shows nothing when there is nothing to offer. */
export async function recoverUnsavedDialog(store: Store, quiet = false): Promise<void> {
  const copies = offeredRecoveryCopies(await store.listRecoveryCopies());
  if (!copies.length) { if (!quiet) toast("There is no unsaved work to recover.", { kind: "info" }); return; }
  let handle: ReturnType<typeof openDialog<true>> | null = null;
  const pick = (a: AutosaveInfo): void => {
    void (async () => {
      const state = await ensureClean(store);
      if (!state) return;
      if (await store.recoverAutosave(a, state === "discard")) { handle?.close(true); toast("Opened the recovered work as a new, unsaved project. Use Save to keep it.", { kind: "ok", timeoutMs: 6000 }); }
    })();
  };
  const drop = (a: AutosaveInfo, li: HTMLElement): void => { void store.discardRecoveryCopies(a.project).then((ok) => { if (ok) { li.remove(); toast("Removed the recovery copies of that project.", { kind: "ok", timeoutMs: 3000 }); } }); };
  const list = h("ul", { class: "recent-list", attrs: { "aria-label": "Unsaved work" } }, copies.map((a) => {
    const li = h("li", {}, h("button", { type: "button", data: { autosave: a.id }, on: { click: () => pick(a) } }, h("strong", { text: autosaveLabel(a) }), h("span", { class: "path", text: a.origin ?? "never saved" })),
      h("button", { type: "button", class: "tool-inline", text: "Throw away", on: { click: () => drop(a, li) } }));
    return li;
  }));
  handle = openDialog<true>({
    title: "Recover unsaved work", size: "wide", noCancel: false,
    body: h("div", { css: { display: "grid", gap: ".8rem" } }, h("p", { text: "These copies were written automatically while a project had changes that were not saved. Choosing one opens it as a new, unsaved project; the saved project, if there is one, is not changed." }), list),
    actions: [],
  });
  await handle.result;
}
