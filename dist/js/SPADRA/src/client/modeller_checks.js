export const STAGE_MARK = { passed: "✓", warning: "!", failed: "✗", blocked: "–", not_assessed: "○", not_requested: "·" };
export const STAGE_WORD = { passed: "passed", warning: "passed, with a remark", failed: "failed", blocked: "waiting for an earlier step", not_assessed: "not assessed", not_requested: "not asked for" };
export function readinessSummary(r) {
    const bad = r.stages.find((s) => s.state === "failed");
    if (bad)
        return `Not ready: ${bad.title.toLowerCase()} failed.`;
    return `${r.mesh_ready ? "Ready for a mesher." : "Not ready for a mesher."} Nothing was simulated.`;
}
export const stageLine = (s) => `${STAGE_MARK[s.state]} ${s.title}: ${STAGE_WORD[s.state]}. ${s.message}`;
const n = (x) => String(+x.toPrecision(5));
export function pairLine(p, unit) {
    const who = `${p.names[0]} and ${p.names[1]}`;
    if (p.state === "overlap")
        return `✗ ${who} overlap: they share ${n(p.shared_volume ?? 0)} ${unit}³.`;
    if (p.state === "crossing")
        return `✗ ${who} cross each other.`;
    return p.state === "too_close" ? `! ${who} are ${n(p.distance)} ${unit} apart, less than the clearance.` : `· ${who} touch.`;
}
export function interferenceSummary(r) {
    const hits = r.pairs.filter((p) => p.state !== "touching").length;
    const head = hits ? `${hits} pair${hits === 1 ? "" : "s"} in each other's way` : r.not_assessed.length ? "No clash found, but not every pair could be measured" : "No clashes";
    return `${head} (${r.compared} bodies compared).`;
}
/** The parameters that size a feature, in the feature's own order; one that was deleted is left out. */
export function featureParams(f, params) {
    return f.params.map((name) => params.find((p) => p.name === name)).filter((p) => p !== undefined);
}
