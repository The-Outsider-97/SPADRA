/** The answer of the supervised geometry pipeline (``/api/exec/run``) in words. The server decides everything (what failed, whether a repair exists, whether it passed every check on a
 *  copy); this file only says it, so a person sees *why* the kernel refused and exactly what the repair would change before agreeing to it. */
export interface SupervisedDiag { code: string; severity: string; message: string; hint?: string }
export interface RepairProposal { id: string; kind: string; shift_m: number; max_shift_m: number; origin?: number[]; was?: number[] | null; effect?: string; validated?: boolean }
export interface SupervisedAnswer { status: string; committed: boolean; diagnostics: SupervisedDiag[]; wrong?: SupervisedDiag[]; proposal?: RepairProposal | null; result?: Record<string, unknown> }

/** Why the command was refused: the kernel's own message and the hint that explains it. Repair notices are not reasons. */
export function refusalReasons(answer: SupervisedAnswer): string[] {
  const errors = answer.wrong?.length ? answer.wrong : answer.diagnostics.filter((d) => d.severity === "error");
  return errors.filter((d) => !d.code.startsWith("repair.")).map((d) => (d.hint ? `${d.message}: ${d.hint}` : d.message));
}

/** What the proposed repair would change, with its size in millimetres. Only a cutting-plane move exists; an unknown kind is described by the server's own words. */
export function repairText(p: RepairProposal): string {
  if (p.kind !== "move_cutting_plane") return p.effect ?? "an adjustment that passed every check on a copy";
  const mm = Number((p.shift_m * 1000).toPrecision(3));
  return `move the cutting plane ${mm >= 0 ? "+" : "−"}${Math.abs(mm)} mm along its normal (at most ${Number((p.max_shift_m * 1000).toPrecision(3))} mm is allowed). The cut stays parallel to the one you asked for.`;
}
