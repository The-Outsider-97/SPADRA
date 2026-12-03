/** The SLAI Assistant panel (master prompt 15). Every answer, proposal and result comes from the server; this only lays them out and carries the person's decisions. */
import { h, replace } from "../../../tools/web/src/dom.js";
import { ApiError } from "../../../tools/web/src/api.js";
import { glyph } from "../../../tools/web/src/icons.js";
import { toast } from "../../../tools/web/src/ui.js";
import type { Store } from "./store.js";

/** What a proposal reaches beyond the elements it names (the server finds this by trying it on a copy), as one sentence; empty when nothing. */
export function alsoAffects(proposal: { [key: string]: unknown }): string {
  const rows = (proposal["also_affects"] ?? []) as { name: string; effect: string }[];
  if (!rows.length) return "";
  const shown = rows.slice(0, 6).map((r) => `${r.name} (${r.effect})`).join(", ");
  return `This also reaches: ${shown}${rows.length > 6 ? ` and ${rows.length - 6} more` : ""}.`;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Obj = Record<string, any>;

export const KIND_LABEL: Record<string, string> = {
  success: "Successful operation", proposal: "Pending proposal", explanation: "Read-only explanation", analysis: "Preliminary analysis",
  calculation: "Calculation from the model", unsupported: "Unsupported", failed: "Failed", cancelled: "Cancelled",
};
export const STATUS_LABEL: Record<string, string> = { pending: "Waiting for your decision", executed: "Approved and applied", rejected: "Rejected", cancelled: "Cancelled", stale: "Out of date", failed: "Failed, nothing changed" };

export const MODE_LABEL: Record<string, string> = { disabled: "Disabled", manual: "Manual", assisted: "Assisted", proactive: "Proactive" };

/** "model check:hosting" → "Model check · hosting"; "proposal:set_property" → "Proposal · set property". */
export function kindLabel(kind: string): string {
  const [source, rest] = kind.split(":", 2);
  const head = source ? source.charAt(0).toUpperCase() + source.slice(1) : kind;
  return rest ? `${head} · ${rest.replace(/_/g, " ")}` : head;
}

/** What the counts of one kind say, and when they do not yet say anything. */
export function evidenceLine(row: Obj): string {
  const counts = `${row["useful"] ?? 0} useful · ${row["not_useful"] ?? 0} not useful`;
  return row["useful_rate"] === null || row["useful_rate"] === undefined ? `${counts} · ${row["evidence"]}` : `${counts} · ${Math.round(Number(row["useful_rate"]) * 100)}% useful`;
}

/** A cell of a before / after table: numbers are shown with sensible precision. */
export function cell(v: unknown, unit = ""): string {
  if (v === null || v === undefined) return "–";
  const text = typeof v === "number" ? String(Number(v.toPrecision(6))) : String(v);
  return unit ? `${text} ${unit}` : text;
}

export class AssistantPanel {
  readonly el = h("aside", { class: "assistant-panel", hidden: true, attrs: { role: "complementary", "aria-label": "SLAI Assistant" } });
  private readonly list = h("div", { class: "ap-list", attrs: { "aria-live": "polite" } });
  private readonly input = h("input", { type: "text", id: "assistant-input", class: "ap-input", placeholder: "Ask about the model or describe a change", attrs: { maxlength: 600, autocomplete: "off", "aria-label": "Request for the SLAI Assistant" } });
  private readonly chips = h("div", { class: "ap-chips" });
  private readonly modeBar = h("div", { class: "ap-mode" });
  private readonly suggestBox = h("div", { class: "ap-suggest", attrs: { "aria-live": "polite" } });
  private readonly learnBox = h("div", { class: "ap-learn", hidden: true });
  private assistance: Obj = { mode: "manual", modes: [], learning: { enabled: false, kinds: [] } };
  private suggestions: Obj[] = [];
  private suggestNote = "";
  private lastLook = "";
  private looking = false;
  private messages: Obj[] = [];
  private capabilities: Obj[] = [];
  private busy = false;
  private drawnRevision = -1;
  constructor(private readonly store: Store) {
    store.changed.on(() => { const r = store.project?.revision ?? -1; if (this.isOpen && r !== this.drawnRevision) this.draw(); if (this.isOpen) void this.look(); });       // an Undo button disappears once the project has moved on; suggestions follow the selection and the revision
    const send = h("button", { type: "button", class: "ap-send", attrs: { "aria-label": "Send" }, on: { click: () => { void this.ask(); } } }, glyph("arrow-right"));
    this.input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); void this.ask(); } });
    this.el.append(
      h("div", { class: "ap-head" }, h("div", { class: "title" }, glyph("check-circle"), "SLAI Assistant"),
        h("button", { class: "iconbtn", type: "button", attrs: { "aria-label": "Close the assistant" }, on: { click: () => this.close() } }, glyph("close"))),
      h("p", { class: "ap-note", text: "A pattern interpreter, not a language model: it acts on a fixed set of request forms and says so when it cannot. Changes wait for your approval." }),
      this.modeBar, this.learnBox, this.suggestBox, this.list, this.chips, h("div", { class: "ap-form" }, this.input, send));
  }

  get isOpen(): boolean { return !this.el.hidden; }
  async toggle(): Promise<void> { if (this.isOpen) this.close(); else await this.open(); }
  close(): void { this.el.hidden = true; }
  async open(): Promise<void> { this.el.hidden = false; await this.load(); this.input.focus(); }

  /** Only the context the request needs: what is selected, which view and level are active. */
  context(): Obj {
    const sel = this.store.selection;
    const view = this.store.drawing?.view as unknown as Obj | undefined;
    return { selection: sel?.kind === "model" ? sel.ids : [], view: this.store.tab?.ref.id ?? null, level: view?.["level_id"] ?? null };
  }

  async load(): Promise<void> {
    if (!this.store.project) { this.messages = []; this.draw(); return; }
    try {
      const h0 = await this.store.api.get<Obj>("/assistant");
      this.messages = h0["messages"]; this.capabilities = h0["capabilities"];
      this.assistance = await this.store.api.get<Obj>("/assistant/mode");
    } catch (error) { toast(error instanceof ApiError ? error.friendly : "The assistant could not be reached.", { kind: "error" }); }
    this.draw();
    await this.look(true);
  }

  /** Suggestions for the current selection (Assisted) and new findings (Proactive). Text only: choosing to act on one still goes through a proposal and your approval. */
  private async look(force = false): Promise<void> {
    const mode = String(this.assistance["mode"]);
    const ids: string[] = this.context()["selection"];
    const key = `${this.store.project?.revision ?? -1}|${mode}|${ids.join(",")}`;
    if (!this.store.project || this.looking || (!force && key === this.lastLook)) return;
    if (mode !== "assisted" && mode !== "proactive") { this.suggestions = []; this.suggestNote = ""; this.lastLook = key; this.drawSuggestions(); return; }
    this.looking = true;
    try {
      const out = await this.store.api.get<Obj>(`/assistant/suggestions?selection=${encodeURIComponent(ids.join(","))}`);
      this.suggestions = out["suggestions"]; this.suggestNote = String(out["note"] ?? ""); this.lastLook = key;
      if ((out["unavailable"] ?? []).length) this.suggestNote = `Could not run: ${(out["unavailable"] as string[]).join("; ")}. ${this.suggestNote}`;
    } catch (error) { this.suggestions = []; this.suggestNote = error instanceof ApiError ? error.friendly : "Suggestions could not be loaded."; }
    finally { this.looking = false; }
    this.drawSuggestions();
  }

  private async setMode(mode: string): Promise<void> {
    try {
      const out = await this.store.api.post<Obj>("/assistant/mode", { mode });
      this.assistance = out;
      if (Number(out["withdrawn_proposals"]) > 0) toast(`${out["withdrawn_proposals"]} waiting proposal(s) were withdrawn because assistance is off.`);
    } catch (error) { toast(error instanceof ApiError ? error.friendly : "The mode could not be changed.", { kind: "error" }); }
    await this.load();
  }

  private async learning(body: Obj): Promise<void> {
    try { this.assistance["learning"] = await this.store.api.post<Obj>("/assistant/learning", body); }
    catch (error) { toast(error instanceof ApiError ? error.friendly : "That could not be changed.", { kind: "error" }); }
    this.drawMode(); await this.look(true);
  }

  private async feedback(s: Obj, outcome: "dismissed" | "acted"): Promise<void> {
    try { await this.store.api.post<Obj>("/assistant/suggestions/feedback", { key: s["key"], outcome }); }
    catch (error) { toast(error instanceof ApiError ? error.friendly : "That could not be recorded.", { kind: "error" }); }
    await this.look(true);
    if (this.learnBox.hidden === false) { try { this.assistance["learning"] = await this.store.api.get<Obj>("/assistant/learning"); } catch { /* the report refreshes next time */ } this.drawMode(); }
  }

  private drawSuggestions(): void {
    const mode = String(this.assistance["mode"]);
    if (mode !== "assisted" && mode !== "proactive") { replace(this.suggestBox, []); this.suggestBox.hidden = true; return; }
    this.suggestBox.hidden = false;
    const rows = this.suggestions.map((s) => h("li", { class: `ap-sug sev-${s["severity"]}`, data: { key: s["key"] } },
      h("span", { class: "badge", text: s["severity"] }),
      h("span", { class: "ap-sug-text", text: s["message"] }),
      h("span", { class: "muted", text: [kindLabel(String(s["kind"])), s["new"] ? "new" : "", s["usually_dismissed"] ? "you usually dismiss this kind" : ""].filter(Boolean).join(" · ") }),
      h("span", { class: "ap-sug-actions" },
        h("button", { type: "button", class: "plain", text: "Show", on: { click: () => { void this.store.select({ kind: "model", ids: [String(s["ref"])] }); } } }),
        s["fixable"] ? h("button", { type: "button", class: "plain", text: "Propose fix", on: { click: () => { void this.store.select({ kind: "model", ids: [String(s["ref"])] }).then(() => this.feedback(s, "acted")).then(() => this.ask("Fix the connections")); } } }) : null,
        h("button", { type: "button", class: "plain", text: "Dismiss", on: { click: () => { void this.feedback(s, "dismissed"); } } }))));
    replace(this.suggestBox,
      h("div", { class: "ap-sug-head" }, h("strong", { text: "Suggestions" }), h("span", { class: "muted", text: mode === "proactive" ? " for your selection and new findings" : " for your selection" })),
      rows.length ? h("ul", { class: "ap-sug-list" }, rows) : h("p", { class: "muted", text: this.suggestNote || (mode === "proactive" ? "Nothing new to raise." : "Nothing to suggest for the current selection.") }));
  }

  private drawMode(): void {
    const mode = String(this.assistance["mode"]);
    const modes: Obj[] = this.assistance["modes"] ?? [];
    const select = h("select", { class: "ap-mode-select", id: "assistance-mode", attrs: { "aria-label": "Assistance mode" }, on: { change: (e: Event) => { void this.setMode((e.target as HTMLSelectElement).value); } } },
      modes.map((m) => h("option", { value: m["id"], text: MODE_LABEL[m["id"]] ?? m["id"] })));
    select.value = mode;
    const learning: Obj = this.assistance["learning"] ?? { enabled: false, kinds: [] };
    const toggle = h("button", { type: "button", class: "plain ap-learn-toggle", text: learning["enabled"] ? "Learning: on" : "Learning: off", attrs: { "aria-expanded": String(!this.learnBox.hidden) },
      on: { click: () => { this.learnBox.hidden = !this.learnBox.hidden; this.drawMode(); } } });
    replace(this.modeBar,
      h("label", { class: "ap-mode-row", attrs: { for: "assistance-mode" } }, h("span", { text: "Assistance" }), select, toggle),
      h("p", { class: "ap-note", text: (modes.find((m) => m["id"] === mode)?.["description"] as string | undefined) ?? "" }));
    const kinds: Obj[] = learning["kinds"] ?? [];
    const check = h("input", { type: "checkbox", id: "assistance-learning", attrs: { "aria-label": "Learn from my decisions in this project" }, on: { change: (e: Event) => { void this.learning({ enabled: (e.target as HTMLInputElement).checked }); } } });
    check.checked = Boolean(learning["enabled"]);
    replace(this.learnBox,
      h("label", { class: "ap-confirm", attrs: { for: "assistance-learning" } }, check, " Learn from my decisions in this project"),
      h("p", { class: "ap-note", text: String(learning["statement"] ?? "") }),
      kinds.length ? h("ul", { class: "ap-learn-list" }, kinds.map((k) => h("li", {},
        h("span", { text: kindLabel(String(k["kind"])) }), h("span", { class: "muted", text: evidenceLine(k) + (k["effect"] ? ` · ${k["effect"]}` : "") }),
        h("button", { type: "button", class: "plain", text: "Forget", attrs: { "aria-label": `Forget ${k["kind"]}` }, on: { click: () => { void this.learning({ forget: k["kind"] }); } } }))))
        : h("p", { class: "muted", text: "Nothing counted yet." }),
      h("p", { class: "ap-note", text: String(learning["note"] ?? "") }),
      h("div", { class: "ap-actions" }, h("button", { type: "button", class: "plain", text: "Reset everything counted", on: { click: () => { void this.learning({ reset: true }); } } })));
    const off = mode === "disabled";
    this.input.disabled = off;
    this.input.placeholder = off ? "Assistance is off for this project" : "Ask about the model or describe a change";
  }

  private async ask(text?: string): Promise<void> {
    const request = (text ?? this.input.value).trim();
    if (!request || this.busy || !this.store.project) return;
    this.busy = true; this.input.value = "";
    try {
      await this.store.api.post<Obj>("/assistant/ask", { request, context: this.context() });
      await this.load();
    } catch (error) { toast(error instanceof ApiError ? error.friendly : "The assistant could not answer.", { kind: "error" }); }
    finally { this.busy = false; }
  }

  private async decide(path: "approve" | "reject" | "cancel", p: Obj, confirm = false): Promise<void> {
    try {
      await this.store.api.post<Obj>(`/assistant/${path}`, { proposal: p["id"], expected_revision: p["revision"], confirm_high_risk: confirm, proposal_sha256: p["sha256"] });
      if (path === "approve") {
        const gone = new Set((p["steps"] as Obj[]).filter((st) => st["op"] === "model.delete").map((st) => String(st["params"]["id"])));
        const sel = this.store.selection;
        if (sel?.kind === "model" && sel.ids.some((id) => gone.has(id))) { this.store.selection = null; this.store.properties = null; }       // a deleted element is no longer there to describe
        await this.store.refresh();
      }
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 409)) toast(error instanceof ApiError ? error.friendly : "That could not be done.", { kind: "error" });   // a stale or already-decided proposal is explained on its card
      if (path === "approve") await this.store.refresh();
    }
    await this.load();
  }

  private proposalCard(m: Obj): HTMLElement {
    const p: Obj = m["proposal"];
    const live = p["status"] === "pending";
    const warn = h("p", { class: "ap-stale", attrs: { role: "alert" } });
    const confirm = h("input", { type: "checkbox", id: `confirm-${p["id"]}`, attrs: { "aria-label": "I understand this is a high-impact change" } });
    const rows: Obj[] = p["changes"] ?? [];
    const issues: Obj[] = p["validation"]?.["new_issues"] ?? [];
    return h("div", { class: `ap-proposal risk-${p["risk"]}`, data: { status: p["status"] } },
      h("div", { class: "ap-ptitle", text: p["title"] }),
      h("div", { class: "ap-status" }, h("span", { class: "badge", text: STATUS_LABEL[p["status"]] ?? p["status"] }), h("span", { class: "badge risk", text: `${p["risk"]} risk` }), h("span", { class: "muted", text: `made for revision ${p["revision"]}` })),
      h("p", { class: "ap-expl", text: p["explanation"] }),
      rows.length ? h("table", { class: "schedule ap-changes", attrs: { "aria-label": "Proposed changes" } },
        h("thead", {}, h("tr", {}, ["Element", "Parameter", "Now", "After"].map((t) => h("th", { text: t })))),
        h("tbody", {}, rows.slice(0, 40).map((r) => h("tr", {}, h("td", { text: r["name"] ?? "" }), h("td", { text: r["label"] }), h("td", { class: "num", text: cell(r["before"], r["unit"]) }), h("td", { class: "num", text: cell(r["after"], r["unit"]) }))))) : null,
      ...(p["assumptions"] ?? []).map((a: string) => h("p", { class: "ap-assume", text: `Assumed: ${a}` })),
      ...(p["skipped"] ?? []).map((a: string) => h("p", { class: "ap-assume", text: a })),
      h("p", { class: "ap-valid", text: issues.length ? `Would introduce ${issues.length} new issue(s): ${issues.map((i) => i["message"]).join("; ")}` : `Checked by running ${p["validation"]?.["steps"] ?? 0} step(s) on a scratch copy of the project: no new issues. ${p["validation"]?.["checks"] ?? ""}` }),
      p["status_note"] ? h("p", { class: "ap-stale", text: p["status_note"] }) : null,
      alsoAffects(p) ? h("p", { class: "ap-valid ap-also", text: alsoAffects(p) }) : null,
      p["evidence_kind"] === "optimization" ? h("p", { class: "ap-valid", text: "The agent's evidence is in Analyze → Optimization; this proposal only applies its result." }) : null,
      warn,
      live && p["requires_confirmation"] ? h("label", { class: "ap-confirm", attrs: { for: `confirm-${p["id"]}` } }, confirm, " I understand this is a high-impact change") : null,
      h("div", { class: "ap-actions" },
        live ? h("button", { type: "button", class: "review", text: "Approve", on: { click: () => { if (p["requires_confirmation"] && !confirm.checked) { warn.textContent = "Tick the confirmation first."; return; } void this.decide("approve", p, confirm.checked); } } }) : null,
        live ? h("button", { type: "button", class: "plain", text: "Reject", on: { click: () => { void this.decide("reject", p); } } }) : null,
        p["status"] === "stale" && m["request"] ? h("button", { type: "button", class: "plain", text: "Ask again", on: { click: () => { void this.ask(String(m["request"])); } } }) : null,
        p["status"] === "executed" && this.store.project?.revision === p["result"]?.["revision"] ? h("button", { type: "button", class: "plain", text: `Undo (${p["undo_steps"]})`, on: { click: () => { void this.undo(p); } } }) : null));
  }

  private async undo(p: Obj): Promise<void> {
    for (let i = 0; i < Number(p["undo_steps"]); i += 1) await this.store.undo();
    await this.load();
  }

  private draw(): void {
    this.drawnRevision = this.store.project?.revision ?? -1;
    const items = this.messages.map((m) => {
      const kind: string = m["kind"];
      const detail = m["proposal"] && kind !== "proposal" ? this.proposalSummary(m["proposal"]) : null;
      return h("div", { class: `ap-msg kind-${kind}`, data: { kind } },
        m["request"] ? h("div", { class: "ap-you", text: m["request"] }) : null,
        h("div", { class: "ap-reply" },
          h("span", { class: "badge", text: KIND_LABEL[kind] ?? kind }),
          kind === "proposal" ? null : h("p", { class: "ap-text", text: m["text"] }),
          kind === "proposal" ? this.proposalCard(m) : detail,
          (m["agents"] ?? []).length ? h("p", { class: "ap-agents", text: "Agent calls: " + (m["agents"] as Obj[]).map((c) => `${c["agent"]} · ${c["operation"]}`).join("; ") }) : null,
          h("p", { class: "ap-meta", text: `Revision ${m["revision"]}${(m["context"]?.["selection"] ?? []).length ? ` · ${(m["context"]["selection"] as Obj[]).length} selected` : ""}` })));
    });
    // a proposal that has been decided is shown once, in the message that asked for it; its result message only summarises
    replace(this.list, items.length ? items : h("p", { class: "muted", text: this.store.project ? "Ask a question or describe a change." : "Open a project first." }));
    this.drawMode();
    replace(this.chips, this.assistance["mode"] === "disabled" ? [] : this.capabilities.slice(0, 5).map((c) => h("button", { type: "button", class: "ap-chip", text: c["example"], attrs: { title: `${c["kind"]} · needs ${c["needs"]}` }, on: { click: () => { this.input.value = c["example"]; this.input.focus(); } } })));
    this.list.scrollTop = this.list.scrollHeight;
  }

  private proposalSummary(p: Obj): HTMLElement | null {
    const checks: Obj[] = p["result"]?.["verification"] ?? [];
    if (!checks.length) return null;
    return h("ul", { class: "ap-verify" }, checks.map((c) => h("li", { class: c["ok"] ? "ok" : "bad", text: `${c["label"]}: wanted ${cell(c["wanted"])}, found ${cell(c["found"])} ${c["ok"] ? "✓" : "✗"}` })));
  }
}
