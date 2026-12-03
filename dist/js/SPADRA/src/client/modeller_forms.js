/** Arguments that are chosen on the model rather than typed. */
export const SELECTED_TYPES = new Set(["faces", "body", "edges", "vertices"]);
const NUMERIC = new Set(["length", "angle", "number", "integer"]);
/** True for a value that is just a number (so it is sent as one), false for anything that must be read as a formula. */
export function isPlainNumber(text) { return text.trim() !== "" && Number.isFinite(Number(text)); }
/** A typed argument: a plain number stays a number, text such as ``Width / 2`` goes to the server as a formula, and vectors are three numbers or formulas. */
export function parseArg(type, text) {
    const t = text.trim();
    if (type === "boolean")
        return t === "true" || t === "1";
    if (NUMERIC.has(type)) {
        if (t === "")
            throw new Error("a value is needed");
        return isPlainNumber(t) ? Number(t) : t;
    }
    if (type === "vec3l" || type === "vec3n") {
        const parts = t.split(/[,;]/).map((s) => s.trim());
        if (parts.length !== 3 || parts.some((p) => p === ""))
            throw new Error("write three values separated by commas, for example 0, 0, 1");
        return parts.map((p) => (isPlainNumber(p) ? Number(p) : p));
    }
    return t;
}
/** What a field shows for a stored value (a formula is shown as the formula). */
export function showArg(type, value) {
    if (value === null || value === undefined)
        return "";
    if (typeof value === "object" && !Array.isArray(value) && "expr" in value)
        return String(value.expr);
    if (Array.isArray(value))
        return value.map((v) => showArg("number", v)).join(", ");
    if (type === "boolean")
        return value ? "true" : "false";
    return String(value);
}
/** Fields for a set of argument specs. ``current`` holds values already stored (when editing); otherwise the spec's default is offered. Arguments chosen on the model are left out. */
export function fieldsFor(specs, current = {}) {
    const out = [];
    for (const s of specs) {
        if (SELECTED_TYPES.has(s.type))
            continue;
        const value = s.name in current ? current[s.name] : s.default;
        const label = s.name.replace(/_/g, " ");
        if (s.type.startsWith("choice:"))
            out.push({ key: s.name, label, kind: "select", value: String(value ?? ""), options: s.type.slice(7).split("|").map((o) => [o, o]) });
        else if (s.type === "boolean")
            out.push({ key: s.name, label, kind: "check", value: Boolean(value) });
        else
            out.push({ key: s.name, label: NUMERIC.has(s.type) || s.type.startsWith("vec") ? `${label}${s.type === "angle" ? " (degrees)" : ""}` : label, kind: "text", value: showArg(s.type, value),
                note: NUMERIC.has(s.type) ? "A number or a formula such as Width / 2" : undefined });
    }
    return out;
}
/** The arguments typed into a form, ready to send. Throws a sentence naming the argument that cannot be read. */
export function readArgs(specs, values) {
    const out = {};
    for (const s of specs) {
        if (SELECTED_TYPES.has(s.type) || !(s.name in values))
            continue;
        const raw = values[s.name];
        try {
            out[s.name] = s.type === "boolean" ? raw === true : s.type.startsWith("choice:") ? String(raw) : parseArg(s.type, String(raw ?? ""));
        }
        catch (e) {
            throw new Error(`${s.name.replace(/_/g, " ")}: ${e.message}`);
        }
    }
    return out;
}
/** A face id that belongs to ``body`` out of the viewport's "<body>|<face>" selection keys. */
export function facesOf(body, selection) {
    const out = [];
    for (const key of selection) {
        const i = key.indexOf("|");
        if (i > 0 && key.slice(0, i) === body)
            out.push(key.slice(i + 1));
    }
    return out;
}
/** The bodies a selection touches, in the order first met. */
export function bodiesOf(selection) {
    const seen = [];
    for (const key of selection) {
        const b = key.slice(0, Math.max(key.indexOf("|"), 0) || key.length);
        if (b && !seen.includes(b))
            seen.push(b);
    }
    return seen;
}
// ------------------------------------------------------------------------------------------------ constraints and dimensions
export const ANCHOR_POINTS = [["origin", "its origin"], ["min", "its lowest corner"], ["max", "its highest corner"], ["center", "the centre of its box"]];
export const AXES = [["x", "x"], ["y", "y"], ["z", "z"]];
const SLOT_NAMES = { a: "First point", b: "Second point", u: "First axis", v: "Second axis" };
/** What can be added: a constraint is any kind that is not only a measurement; a dimension is a kind the server marks as one. */
export function kindsFor(table, kinds) {
    return Object.entries(kinds).filter(([, k]) => (table === "dimensions" ? k.dimension === true : k.measure_only !== true)).map(([id, k]) => [id, k.label]);
}
/** The form for a new constraint or dimension. The server's kind table says which parts a kind needs (points, axes, an axis, a number); this only lays them out. */
export function constraintFields(table, kinds, objects, unit, defaults = {}) {
    const options = kindsFor(table, kinds);
    const objOptions = objects.map((o) => [o.id, o.name]);
    const first = defaults.first ?? objects[0]?.id ?? "";
    const second = defaults.second ?? objects.find((o) => o.id !== first)?.id ?? first;
    const spec = (v) => kinds[String(v["kind"])];
    const out = [{ key: "kind", label: table === "dimensions" ? "Dimension" : "Constraint", kind: "select", value: options[0]?.[0] ?? "", options }];
    for (const slot of ["a", "b"]) {
        out.push({ key: `${slot}_object`, label: `${SLOT_NAMES[slot]}: object`, kind: "select", value: slot === "a" ? first : second, options: objOptions, show: (v) => spec(v)?.anchors.includes(slot) === true });
        out.push({ key: `${slot}_point`, label: `${SLOT_NAMES[slot]}: at`, kind: "select", value: "origin", options: ANCHOR_POINTS, show: (v) => spec(v)?.anchors.includes(slot) === true });
    }
    for (const slot of ["u", "v"]) {
        out.push({ key: `${slot}_object`, label: `${SLOT_NAMES[slot]}: object`, kind: "select", value: slot === "u" ? first : second, options: objOptions, show: (v) => spec(v)?.axes.includes(slot) === true });
        out.push({ key: `${slot}_axis`, label: `${SLOT_NAMES[slot]}: its axis`, kind: "select", value: slot === "u" ? "x" : "y", options: AXES, show: (v) => spec(v)?.axes.includes(slot) === true });
    }
    out.push({ key: "object", label: "Object", kind: "select", value: first, options: objOptions, show: (v) => v["kind"] === "size" });
    out.push({ key: "axis", label: "Along the world axis", kind: "select", value: "z", options: AXES, show: (v) => spec(v)?.needs_axis === true || v["kind"] === "angle", note: "For an angle: the axis it is measured about." });
    out.push({ key: "value", label: "Value", kind: "text", value: "", show: (v) => { const k = spec(v); return !!k && !!k.value && k.measure_only !== true; },
        note: `A number or a formula over the parameters (lengths in ${unit}, angles in degrees). Leave it empty only where the server says it is optional.` });
    out.push({ key: "move", label: "Object that may move", kind: "select", value: "", options: [["", "Automatic (the second object, or the only one)"], ...objOptions], show: (v) => spec(v)?.measure_only !== true });
    if (table === "dimensions") {
        out.push({ key: "driving", label: "Drives the model (otherwise it only reports)", kind: "check", value: true, show: (v) => spec(v)?.measure_only !== true });
        out.push({ key: "expect", label: "Expected value (flag if it differs)", kind: "text", value: "", show: (v) => v["driving"] !== true || spec(v)?.measure_only === true });
    }
    out.push({ key: "name", label: "Name (optional)", kind: "text", value: "" });
    return out;
}
/** The arguments of ``add_constraint`` / ``add_dimension`` from what was typed. Throws a sentence naming what is missing; the server still checks everything. */
export function readConstraint(table, kinds, values) {
    const kind = String(values["kind"] ?? "");
    const spec = kinds[kind];
    if (!spec)
        throw new Error("choose what to add");
    const out = { kind };
    const need = (key, what) => { const v = String(values[key] ?? ""); if (!v)
        throw new Error(`${what} is needed`); return v; };
    for (const slot of spec.anchors)
        out[slot] = { object: need(`${slot}_object`, SLOT_NAMES[slot].toLowerCase()), point: String(values[`${slot}_point`] || "origin") };
    for (const slot of spec.axes)
        out[slot] = { object: need(`${slot}_object`, SLOT_NAMES[slot].toLowerCase()), axis: String(values[`${slot}_axis`] || "x") };
    if (kind === "size")
        out["object"] = need("object", "the object");
    if (spec.needs_axis || kind === "angle")
        out["axis"] = String(values["axis"] || "z");
    if (spec.value && spec.measure_only !== true) {
        const text = String(values["value"] ?? "").trim();
        if (text !== "")
            out["value"] = parseArg(spec.value, text);
        else if (spec.optional_value !== true && !(table === "dimensions" && values["driving"] === false))
            throw new Error(`${spec.label} needs a value`);
    }
    const move = String(values["move"] ?? "");
    if (move)
        out["move"] = move;
    if (table === "dimensions" && spec.measure_only !== true) {
        out["driving"] = values["driving"] === true;
        const ex = String(values["expect"] ?? "").trim();
        if (ex !== "" && values["driving"] !== true) {
            if (!isPlainNumber(ex))
                throw new Error("the expected value is a number");
            out["expect"] = Number(ex);
        }
    }
    else if (table === "dimensions") {
        const ex = String(values["expect"] ?? "").trim();
        if (ex !== "") {
            if (!isPlainNumber(ex))
                throw new Error("the expected value is a number");
            out["expect"] = Number(ex);
        }
    }
    const name = String(values["name"] ?? "").trim();
    if (name)
        out["name"] = name;
    return out;
}
/** One line for a constraint row: what it holds and how it stands. */
export function describeConstraint(row, kind, unit) {
    const u = kind?.value === "angle" ? "°" : kind?.value === "length" ? ` ${unit}` : "";
    const num = (n) => `${+n.toPrecision(8)}${u}`;
    const parts = [];
    if (row.value !== null)
        parts.push(row.expression ? `${row.expression} = ${num(row.value)}` : num(row.value));
    if (row.measured !== null && (row.value === null || Math.abs(row.measured - row.value) > 1e-6))
        parts.push(`measures ${num(row.measured)}`);
    if (row.status !== "ok" && row.problem)
        parts.push(row.problem);
    return parts.join(" · ");
}
