/** Why the command was refused: the kernel's own message and the hint that explains it. Repair notices are not reasons. */
export function refusalReasons(answer) {
    const errors = answer.wrong?.length ? answer.wrong : answer.diagnostics.filter((d) => d.severity === "error");
    return errors.filter((d) => !d.code.startsWith("repair.")).map((d) => (d.hint ? `${d.message}: ${d.hint}` : d.message));
}
/** What the proposed repair would change, with its size in millimetres. Only a cutting-plane move exists; an unknown kind is described by the server's own words. */
export function repairText(p) {
    if (p.kind !== "move_cutting_plane")
        return p.effect ?? "an adjustment that passed every check on a copy";
    const mm = Number((p.shift_m * 1000).toPrecision(3));
    return `move the cutting plane ${mm >= 0 ? "+" : "−"}${Math.abs(mm)} mm along its normal (at most ${Number((p.max_shift_m * 1000).toPrecision(3))} mm is allowed). The cut stays parallel to the one you asked for.`;
}
