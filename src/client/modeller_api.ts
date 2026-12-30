/** Modeller's wire types and the thin calls to its HTTP API (``/modeller``). Nothing here decides anything: the server owns every rule. */
import type { Client } from "../../../tools/web/src/api.js";

export type V3 = [number, number, number];
export type Issue = { id: string; severity: "error" | "warning" | "info"; message: string; refs: string[] };
export interface MdStatus { id: string; model_id: string; name: string; revision: number; dirty: boolean; path: string | null; can_undo: boolean; can_redo: boolean; undo_label: string | null; redo_label: string | null;
  unit: string; entities: { objects: number; bodies: number; modifiers: number; parameters: number }; can_repeat: boolean }
export interface MdObject { pinned?: boolean; id: string; name: string; parent: string | null; visible: boolean; locked: boolean; category: string; material: string | null; colour?: string | null; bodies: string[]; matrix: number[];
  transform: { pos: V3; rot: V3; scale: V3 }; group: string | null; profile_source?: { tool: string; sketch: string; sketch_name: string; kind?: string } | null; recovered?: MdRecovered | null }
/** What is left of a recovered part's feature list: the body and step of every feature, the parameters that size it, and the drawing its sketch last came from. */
export interface MdRecovered { state: string; validated: boolean; override: string | null; features: Array<{ feature: string; role: "base" | "add" | "cut"; op: string; body: string; modifier: string | null; enabled: boolean; params: string[]; sketch: boolean; from: string | null }> }
export type StageState = "passed" | "warning" | "failed" | "blocked" | "not_assessed" | "not_requested";
export interface MdReadiness { body: string; name: string; unit: string; mesh_ready: boolean; analysis_defined: boolean; structural_verdict: null; scope: string; stages: Array<{ stage: string; title: string; state: StageState; message: string }> }
export interface MdInterference { unit: string; compared: number; ruled_out: number; clear: boolean; pairs: Array<{ a: string; b: string; names: [string, string]; state: "overlap" | "crossing" | "touching" | "too_close"; shared_volume: number | null; distance: number }>;
  not_assessed: Array<{ a: string; b: string; names: [string, string]; reason: string }> }
export interface MdStep { id: string; kind: string; name?: string; role?: string; status: string; faces: number; vertices: number; ms?: number; reused?: boolean; error?: string }
export interface MdBodyReport { class: string | null; ok: boolean; volume: number | null; area: number | null; open_edges: number; non_manifold_edges: number; components: number; self_intersections: number | null;
  volume_deviation: number | null; area_deviation: number | null; representation: string | null; tolerance: number }
export type Components = Partial<Record<"vertex" | "edge" | "face" | "object", string[]>>;
export interface MdBody { editable?: boolean; pins?: Components; id: string; object: string; name: string; visible: boolean; /** The colour of the body's own material, if it has one; it wins over the object's. */ colour?: string | null; steps: MdStep[]; exact: boolean; class: string | null; representation: string | null; report?: MdBodyReport; issues?: Issue[];
  positions?: number[]; indices?: number[]; tri_faces?: number[]; face_ids?: string[]; vertex_ids?: string[]; edges?: number[]; bounds?: [V3, V3] | null }
export interface MdScene { lost_refs?: string[]; revision: number; name: string; unit: string; objects: MdObject[]; bodies: MdBody[]; view: { hidden?: Record<string, Components>; isolation?: Record<string, Components>; grid: number; snap: boolean; layout: string } }
export interface MdParam { key: string; name: string; type: string; scope: string; owner: string | null; group: string; description: string; expression: string | null; min: number | null; max: number | null;
  read_only: boolean; used_by: string[]; value: number | boolean | string; depends_on: string[]; valid: boolean; error: string | null }
export interface MdParams { parameters: MdParam[]; types: string[]; scopes: string[] }
export interface MdDiagnostics { bodies: Record<string, MdBodyReport & { issues: Issue[]; faces: number; vertices: number }> }
export interface MdView { status: MdStatus; scene: MdScene; params: MdParams; diagnostics: MdDiagnostics }
export interface MdOpResult { result: unknown; changed: boolean; revision: number; label?: string; status?: MdStatus; scene?: MdScene; params?: MdParams; diagnostics?: MdDiagnostics }
export interface MdModifier { id: string; body: string; kind: string; name: string; enabled: boolean; args: Record<string, unknown>; state?: MdStep }
export interface MdStack { body: string; base: { kind: string; args?: Record<string, unknown> }; steps: MdStep[]; modifiers: MdModifier[] }
export interface MdArgSpec { name: string; type: string; default: unknown }
export interface MdCatalog { primitives: Record<string, { label: string; args: MdArgSpec[] }>; modifiers: Array<{ kind: string; label: string; category: string; args: MdArgSpec[]; exact: boolean; doc: string }> }
export interface MdInfo { templates: Array<{ id: string; label: string; detail: string }>; units: string[]; operations: string[]; boolean: { available: boolean; reason?: string } | Record<string, unknown>;
  open: MdStatus[]; models: Array<{ name: string; path: string; modified: number; size: number }>; folders: { models: string; autosave: string };
  recoverable: Array<{ path: string; name?: string; saved_at?: string; damaged?: boolean }>; library: Array<{ id: string; name: string; category: string }>; categories: string[]; modes: string[];
  project: { open: boolean; unit?: string; name?: string } }
export interface MdProposal { id: string; state: "pending" | "applied" | "rejected" | "stale" | "failed"; title: string; request: string; notes: string[]; explanation: string[]; revision: number;
  result: Record<string, unknown>; steps: Array<Record<string, unknown>>; error?: string }
export interface MdMessage { id: string; request: string; kind: "proposal" | "analysis" | "unsupported" | "failed"; body: string; proposal?: string; language_model: boolean }
export interface MdAssistant { proposals: MdProposal[]; messages: MdMessage[]; language_model: boolean; capabilities: Array<{ id: string; kind: string; example: string; needs: string }> }

export interface MdConstraintKind { label: string; anchors: string[]; axes: string[]; value: "length" | "angle" | null; equations: number; dimension?: boolean; needs_axis?: boolean; optional_value?: boolean; measure_only?: boolean }
export interface MdConstraintRow { id: string; table: "constraints" | "dimensions"; kind: string; label: string; name: string | null; enabled: boolean; move: string | null; driving: boolean | null;
  value: number | null; expression?: string | null; measured: number | null; status: "ok" | "broken" | "violated"; problem?: string }
export interface MdConstraints { items: MdConstraintRow[]; pinned: string[]; freedom: { objects: Record<string, number>; free: number }; solve: { moved: Record<string, unknown>; iterations: number; residual: number } | null;
  kinds: Record<string, MdConstraintKind> }

export class ModellerApi {
  constructor(private readonly api: Client) {}
  info(): Promise<MdInfo> { return this.api.get("/modeller"); }
  catalog(): Promise<MdCatalog> { return this.api.get("/modeller/catalog"); }
  create(body: { template: string; name: string; unit: string; values?: Record<string, number> }): Promise<MdView> { return this.api.post("/modeller/new", body); }
  open(body: { path?: string; recover?: string; project_object?: string; library?: string }): Promise<MdView & { report: { warnings: string[]; notes: string[]; kind: string } }> { return this.api.post("/modeller/open", body); }
  openUpload(file: File): Promise<MdView & { report: { warnings: string[]; notes: string[]; kind: string } }> { return this.api.upload(`/modeller/import?name=${encodeURIComponent(file.name)}`, file); }
  state(sid: string): Promise<MdView> { return this.api.get(`/modeller/${sid}`); }
  op<T = unknown>(sid: string, op: string, args: Record<string, unknown> = {}, opts: { view?: boolean; expected_revision?: number } = {}): Promise<MdOpResult & { result: T }> {
    return this.api.post(`/modeller/${sid}/op`, { op, args, ...(opts.view === undefined ? {} : { view: opts.view }), ...(opts.expected_revision === undefined ? {} : { expected_revision: opts.expected_revision }) });
  }
  preview(sid: string, op: string, args: Record<string, unknown> = {}): Promise<{ scene: MdScene; diagnostics: MdDiagnostics }> { return this.api.post(`/modeller/${sid}/preview`, { op, args }); }
  undo(sid: string): Promise<MdView & { undone: string }> { return this.api.post(`/modeller/${sid}/undo`); }
  redo(sid: string): Promise<MdView & { redone: string }> { return this.api.post(`/modeller/${sid}/redo`); }
  save(sid: string, body: { path?: string; overwrite?: boolean; force?: boolean }): Promise<{ path: string; status?: MdStatus }> { return this.api.post(`/modeller/${sid}/save`, body); }
  autosave(sid: string): Promise<unknown> { return this.api.post(`/modeller/${sid}/autosave`); }
  exportFile(sid: string, body: { path: string; overwrite?: boolean }): Promise<{ path: string }> { return this.api.post(`/modeller/${sid}/export`, body); }
  check(sid: string, body: Record<string, unknown> = {}): Promise<{ ok: boolean; reason?: string; problems?: string[]; pieces?: Array<Record<string, unknown>>; warnings?: string[] }> { return this.api.post(`/modeller/${sid}/check`, body); }
  send(sid: string, body: { mode?: string; at?: V3; name?: string; close?: boolean; expected_revision?: number }): Promise<{ result: { id: string; ids?: string[] }; closed: boolean; close_blocked?: string; warnings: string[] }> { return this.api.post(`/modeller/${sid}/send`, body); }
  resync(body: { id: string; sid?: string }): Promise<{ result: { updated: string[] } }> { return this.api.post("/modeller/resync", body); }
  importProfile(sid: string, body: Record<string, unknown>): Promise<MdOpResult & { source: Record<string, unknown> }> { return this.api.post(`/modeller/${sid}/import_profile`, body); }
  refreshProfile(sid: string, body: { body: string; from: { sid?: string; path?: string } }): Promise<MdOpResult> { return this.api.post(`/modeller/${sid}/refresh_profile`, body); }
  sketchToProfiler(sid: string, body: { body: string }): Promise<{ profiler: { status: { id: string; name: string } } }> { return this.api.post(`/modeller/${sid}/sketch_to_profiler`, body); }
  sectionToProfiler(sid: string, body: { body: string; axis: string; offset: number; name?: string }): Promise<{ profiler: { status: { id: string; name: string } }; loops: number; closed_loops: number; open_surface: boolean }> {
    return this.api.post(`/modeller/${sid}/section_to_profiler`, body);
  }
  assistant(sid: string): Promise<MdAssistant> { return this.api.get(`/modeller/${sid}/assistant`); }
  ask(sid: string, request: string): Promise<MdAssistant & { message: MdMessage }> { return this.api.post(`/modeller/${sid}/assistant`, { request }); }
  approve(sid: string, pid: string, expectedRevision?: number): Promise<MdAssistant & MdView & { proposal: MdProposal }> { return this.api.post(`/modeller/${sid}/assistant/${pid}/approve`, expectedRevision === undefined ? {} : { expected_revision: expectedRevision }); }
  reject(sid: string, pid: string): Promise<MdAssistant & { proposal: MdProposal }> { return this.api.post(`/modeller/${sid}/assistant/${pid}/reject`, {}); }
  library(): Promise<{ items: Array<{ id: string; name: string; category: string }> }> { return this.api.get("/modeller/library"); }
  close(sid: string, discard: boolean): Promise<{ closed: string }> { return this.api.post(`/modeller/${sid}/close`, { discard }); }
}
