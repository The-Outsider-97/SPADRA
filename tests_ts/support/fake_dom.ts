/** A minimal DOM, enough to run the sheet painter outside a browser: elements with attributes, children, text and a serialiser. It implements only what the painter and
 *  the shared ``h``/``s`` helpers call; nothing here draws. */
class FakeText { constructor(public data: string) {} }
export class FakeEl {
  readonly attrs = new Map<string, string>();
  readonly children: Array<FakeEl | FakeText> = [];
  readonly dataset: Record<string, string> = {};
  readonly style = { props: new Map<string, string>(), setProperty(k: string, v: string): void { this.props.set(k, v); } };
  parentElement: FakeEl | null = null;
  constructor(readonly tagName: string) {}
  setAttribute(k: string, v: string): void { this.attrs.set(k, String(v)); }
  getAttribute(k: string): string | null { return this.attrs.get(k) ?? null; }
  removeAttribute(k: string): void { this.attrs.delete(k); }
  get attributes(): Array<{ name: string; value: string }> { return [...this.attrs].map(([name, value]) => ({ name, value })); }
  set textContent(t: string) { this.children.length = 0; this.children.push(new FakeText(t)); }
  get textContent(): string { return this.children.map((c) => (c instanceof FakeText ? c.data : c.textContent)).join(""); }
  appendChild<T extends FakeEl | FakeText>(c: T): T { if (c instanceof FakeEl) c.parentElement = this; this.children.push(c); return c; }
  append(...nodes: Array<FakeEl | FakeText | string>): void { for (const n of nodes) this.appendChild(typeof n === "string" ? new FakeText(n) : n); }
  addEventListener(): void { /* nothing is clicked here */ }
  remove(): void { if (this.parentElement) this.parentElement.children.splice(this.parentElement.children.indexOf(this), 1); }
  all(): FakeEl[] { return this.children.flatMap((c) => (c instanceof FakeEl ? [c, ...c.all()] : [])); }
  querySelectorAll(sel: string): FakeEl[] {
    if (sel === "*") return this.all();
    const m = /^(?::scope > )?([a-z]+)?(?:\[data-([a-z-]+)(?:="([^"]*)")?\])?$/.exec(sel);
    if (!m) throw new Error(`fake DOM: selector ${sel}`);
    const direct = sel.startsWith(":scope >");
    const pool = direct ? this.children.filter((c): c is FakeEl => c instanceof FakeEl) : this.all();
    return pool.filter((e) => (!m[1] || e.tagName === m[1]) && (!m[2] || (e.dataset[m[2].replace(/-([a-z])/g, (_x, c: string) => c.toUpperCase())] !== undefined && (m[3] === undefined || e.dataset[m[2].replace(/-([a-z])/g, (_x, c: string) => c.toUpperCase())] === m[3]))));
  }
  querySelector(sel: string): FakeEl | null { return this.querySelectorAll(sel)[0] ?? null; }
}
const esc = (t: string): string => t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
export function serialise(el: FakeEl): string {
  const attrs = [...el.attrs].map(([k, v]) => ` ${k}="${v.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;")}"`).join("");
  const style = el.style.props.size ? ` style="${[...el.style.props].map(([k, v]) => `${k}: ${v}`).join("; ")}"` : "";
  const data = Object.entries(el.dataset).map(([k, v]) => ` data-${k.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}="${v}"`).join("");
  const inner = el.children.map((c) => (c instanceof FakeEl ? serialise(c) : esc(c.data))).join("");
  return `<${el.tagName}${attrs}${style}${data}>${inner}</${el.tagName}>`;
}
export function installFakeDom(): void {
  const g = globalThis as unknown as Record<string, unknown>;
  g["document"] = { createElementNS: (_ns: string, tag: string) => new FakeEl(tag), createElement: (tag: string) => new FakeEl(tag), createTextNode: (t: string) => new FakeText(t) };
  g["XMLSerializer"] = class { serializeToString(el: FakeEl): string { return serialise(el); } };
}
