import { h, labelled } from "../../../tools/web/src/dom.js";
import { openDialog, toast } from "../../../tools/web/src/ui.js";
export async function referencePlaneDialog(store) {
    const data = await store.guard(() => store.api.get("/reference-lines"));
    if (!data)
        return;
    if (!data.lines.length) {
        toast("Draw a straight reference line first.", { kind: "info" });
        return;
    }
    const host = h("select", {}, ...data.lines.map(l => h("option", { value: l.id, text: l.name })));
    const selected = store.selection?.kind === "model" ? store.selection.ids[0] : undefined;
    if (selected && data.lines.some(l => l.id === selected))
        host.value = selected;
    const roles = [["longitudinal", "Creation plane"], ["perpendicular", "Perpendicular longitudinal plane"], ["start", "Start plane"], ["end", "End plane"]];
    const plane = h("select", {}, ...roles.map(([value, text]) => h("option", { value: value, text: text })));
    const element = h("select", {}, h("option", { value: "line", text: "Reference line" }), h("option", { value: "wall", text: "Wall" }));
    const level = h("select", {}, ...store.levels.map(l => h("option", { value: l.id, text: l.name })));
    const fields = [0, 0, store.unit === "m" ? 1 : store.unit === "cm" ? 100 : 1000, 0].map(value => h("input", { type: "number", step: "any", value: String(value) }));
    const labels = ["Start U", "Start V", "End U", "End V"];
    const dialog = openDialog({ title: "Place on reference plane", body: h("div", { css: { display: "grid", gap: ".5rem" } }, labelled("Reference line", host), labelled("Work plane", plane), labelled("Place", element), labelled("Wall level", level), ...fields.map((f, i) => labelled(`${labels[i]} (${store.unit})`, f))),
        actions: [{ label: "Place", kind: "primary", run: async () => {
                    const numbers = fields.map(f => f.valueAsNumber);
                    if (!numbers.every(Number.isFinite)) {
                        toast("Enter four finite coordinates.", { kind: "error" });
                        return undefined;
                    }
                    const result = await store.run("model.place_on_reference", { host: host.value, plane: plane.value, wall: element.value === "wall",
                        level: level.value, start: numbers.slice(0, 2), end: numbers.slice(2) });
                    return result ? true : undefined;
                } }] });
    await dialog.result;
}
