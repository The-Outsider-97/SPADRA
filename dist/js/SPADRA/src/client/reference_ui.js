import { h, labelled } from "../../../tools/web/src/dom.js";
import { confirmDialog, openDialog, toast } from "../../../tools/web/src/ui.js";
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
export async function moveReferenceDialog(store, id) {
    const fields = ["X", "Y", "Z"].map(axis => {
        const input = h("input", { type: "number", value: "0", step: "any" });
        return { input, label: labelled(`Δ${axis} (${store.unit})`, input) };
    });
    const scale = { mm: .001, cm: .01, m: 1 }[store.unit];
    await openDialog({ title: "Move reference", body: h("div", {}, ...fields.map(f => f.label)),
        actions: [{ label: "Move", kind: "primary", run: async () => {
                    const offsets = fields.map(f => f.input.valueAsNumber * scale);
                    if (!offsets.every(Number.isFinite)) {
                        toast("Enter a distance for each axis.", { kind: "error" });
                        return;
                    }
                    const [dx, dy, dz] = offsets;
                    return await store.run("model.move", { id, dx, dy, dz }) ? true : undefined;
                } }] }).result;
}
export async function deleteReferenceTree(store, id) {
    if (await confirmDialog({ title: "Delete reference and hosted elements?", message: "This removes the selected reference and every element hosted on its work planes, including nested dependents.", confirmLabel: "Delete with dependents", danger: true }))
        await store.run("model.delete", { id, include_reference_dependents: true });
}
export async function dimensionedReference(store, start, level) {
    const unitLength = { mm: 1000, cm: 100, m: 1 }[store.unit];
    const fields = [unitLength, 0, 0].map(value => h("input", { type: "number", step: "any", value: String(value) }));
    let created = false;
    await openDialog({ title: "Reference line dimensions", body: h("div", {}, ...fields.map((f, i) => labelled([`Length (${store.unit})`, "Angle (°)", "Inclination (°)"][i], f))),
        actions: [{ label: "Create", kind: "primary", run: async () => {
                    const values = fields.map(f => f.valueAsNumber);
                    if (!values.every(Number.isFinite)) {
                        toast("Enter a value for each dimension.", { kind: "error" });
                        return;
                    }
                    const [length, angle, inclination] = values;
                    const result = await store.run("model.add_reference_line", { start, level, length, angle, inclination });
                    created = !!result;
                    return created || undefined;
                } }] }).result;
    return created;
}
