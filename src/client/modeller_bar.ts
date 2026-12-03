/** The controls in Modeller's bottom bar: the selection level (Object, Vertex, Edge, Face) and the grid (snap, size, visibility). The grid controls are the ones SPADRA's
 *  own status bar has, with the same classes and the same stored state (``store.snapGrid``, ``store.showGrid``, ``store.gridSpacingMm``), so a change made here is a change
 *  there. Snapping and showing the grid are separate switches: the pointer can snap to a grid that is hidden, and a shown grid can be ignored. */
import { h, replace } from "../../../tools/web/src/dom.js";
import { glyph } from "../../../tools/web/src/icons.js";
import { numberPrompt } from "./dialogs.js";
import { UNIT_MM } from "./geom2d.js";
import { gridReadout, gridSpacing, formatGridSize, GROUND_SNAP_MM, SELECT_TITLE } from "./modeller_grid.js";
import { glyphName } from "./modeller_icons.js";
import { MODE_KEY, MODE_LABEL, SELECT_MODES, type SelectMode } from "./modeller_pick.js";
import { openMenu, type MenuEntry } from "./menus.js";
import { keymap } from "./shortcuts.js";
import { store } from "./store.js";

export interface BarHost {
  unit(): string;
  mode(): SelectMode;
  setMode(mode: SelectMode): void;
  /** The increment the pointer snaps to now (the grid, or the coarser spacing it is drawn at when zoomed far out), in the model's unit. */
  snapStep(): number;
  changed(): void;
}

export class ModellerBar {
  readonly el = h("div", { class: "md-bar", attrs: { role: "group", "aria-label": "Selection level and grid" } });
  private off: (() => void) | null = null;

  constructor(private readonly host: BarHost) {
    this.off = store.changed.on(() => this.update());
    this.update();
  }
  dispose(): void { this.off?.(); this.off = null; }

  /** Rebuild the buttons from the current state. The buttons are few, so replacing them is simpler than keeping a pointer to each. */
  update(): void {
    const unit = this.host.unit(), factor = UNIT_MM[unit] ?? 1, fixed = store.gridSpacingMm;
    const spacing = gridSpacing({ fixedMm: fixed }, unit);
    const step = this.host.snapStep();
    const levels = h("div", { class: "md-levels", attrs: { role: "radiogroup", "aria-label": "Selection level" } },
      ...SELECT_MODES.map((m) => {
        const on = this.host.mode() === m;
        return h("button", { type: "button", class: `md-level${on ? " on" : ""}`, data: { mode: m }, attrs: { role: "radio", "aria-checked": String(on), "aria-label": `${MODE_LABEL[m]} selection`, title: `${SELECT_TITLE[m]} (Alt+${MODE_KEY[m]})` },
          on: { click: () => this.host.setMode(m) } }, glyph(glyphName.selection(m)), h("span", { text: MODE_LABEL[m] }));
      }));
    const bind = keymap.bindings("view.snap")[0];
    const snap = h("button", { type: "button", class: "snap-toggle", text: "Grid snap", attrs: { "aria-pressed": String(store.snapGrid), title: `Snap the pointer to the grid${bind ? ` (${bind})` : ""}. This does not change whether the grid is shown.` },
      on: { click: () => { store.setSnapGrid(!store.snapGrid); this.host.changed(); } } });
    const size: HTMLButtonElement = h("button", { type: "button", class: "grid-size", text: gridReadout(step, unit),
      attrs: { title: fixed === null ? `The grid snaps to ${formatGridSize(GROUND_SNAP_MM / factor, unit)} and steps up when zoomed out. Click to fix a spacing for every view.` : step === spacing.step ? "Fixed grid spacing. Click to change it." : `Fixed spacing ${formatGridSize(spacing.step, unit)}; at this zoom the lines and the snap use ${formatGridSize(step, unit)}. Click to change it.`, "aria-label": `Grid size ${formatGridSize(step, unit)}. Change` },
      on: { click: () => this.menu(size) } });
    const show = h("button", { type: "button", class: "snap-toggle grid-show", text: "Grid", attrs: { "aria-pressed": String(store.showGrid), title: `Show or hide the grid lines (the axes stay). This does not change snapping.` },
      on: { click: () => { store.setShowGrid(!store.showGrid); this.host.changed(); } } });
    replace(this.el, levels, snap, size, show);
  }

  private menu(anchor: HTMLElement): void {
    const unit = this.host.unit(), factor = UNIT_MM[unit] ?? 1;
    const fix = (mm: number): MenuEntry => ({ label: `${formatGridSize(mm / factor, unit)}${store.gridSpacingMm === mm ? "  ✓" : ""}`, icon: "grid", run: () => { store.setGridSpacingMm(mm); this.host.changed(); } });
    openMenu(anchor, [
      { label: `Automatic (${formatGridSize(GROUND_SNAP_MM / factor, unit)}, steps up when zoomed out)${store.gridSpacingMm === null ? "  ✓" : ""}`, icon: "grid", run: () => { store.setGridSpacingMm(null); this.host.changed(); } },
      "separator", ...[1, 5, 10, 50, 100, 500, 1000].map(fix), "separator",
      { label: "Set spacing…", icon: "edit", run: () => { void numberPrompt({ title: "Grid spacing", label: "Spacing", unit, value: (store.gridSpacingMm ?? GROUND_SNAP_MM) / factor, confirmLabel: "Set spacing" })
        .then((v) => { if (v !== null) { store.setGridSpacingMm(v * factor); this.host.changed(); } }); } },
    ], { label: "Grid spacing" });
  }
}
