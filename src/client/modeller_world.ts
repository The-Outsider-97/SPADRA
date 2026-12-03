/** The colours of Modeller's 3D world, with no DOM: a dark world like the one 3ds Max opens in (the default) and the light one Modeller had before. The viewport asks
 *  for the palette each time it draws, so switching is one assignment; the person's choice is remembered in the browser (``spadra.modeller.world``). Only the world
 *  changes: the objects keep their own colours, the selection stays orange and the hover blue, so what is selected reads the same on either. */
import type { Rgb } from "./modeller_raster.js";

export type WorldId = "dark" | "light";
export const WORLD_IDS: readonly WorldId[] = ["dark", "light"];
export const DEFAULT_WORLD: WorldId = "dark";
export const WORLD_KEY = "spadra.modeller.world";

export interface World {
  id: WorldId;
  label: string;
  /** What the picture is cleared to. */
  background: Rgb;
  /** Edges of the bodies (Lined, Colored and Wireframe) and the wire of the bodies being edited. */
  edge: Rgb;
  /** Text and thin lines drawn over the picture (the empty-model hint, the notice about a reduced view). */
  ink: string;
  gridMinor: Rgb; gridMajor: Rgb; gridMinorAlpha: number; gridMajorAlpha: number;
  axisX: Rgb; axisY: Rgb; axisZ: Rgb;
  /** The little boxes that carry a size or a move distance. */
  tagFill: string; tagBorder: string; tagInk: string;
  /** The rectangle dragged to select. */
  marqueeFill: string;
}

export const WORLDS: Readonly<Record<WorldId, World>> = {
  dark: {
    id: "dark", label: "Dark", background: [0.216, 0.216, 0.216], edge: [0.82, 0.84, 0.87], ink: "rgb(214,217,222)",
    gridMinor: [0.34, 0.34, 0.34], gridMajor: [0.47, 0.47, 0.47], gridMinorAlpha: 0.6, gridMajorAlpha: 0.9,
    axisX: [0.95, 0.22, 0.22], axisY: [0.2, 0.78, 0.32], axisZ: [0.3, 0.55, 1],
    tagFill: "rgba(28,28,30,0.94)", tagBorder: "rgba(170,175,185,0.65)", tagInk: "rgb(235,237,240)", marqueeFill: "rgba(232,89,12,0.16)",
  },
  light: {
    id: "light", label: "Light", background: [0.933, 0.945, 0.961], edge: [0.165, 0.204, 0.255], ink: "rgb(42,52,65)",
    gridMinor: [0.62, 0.66, 0.72], gridMajor: [0.45, 0.5, 0.57], gridMinorAlpha: 0.55, gridMajorAlpha: 0.8,
    axisX: [0.85, 0.28, 0.06], axisY: [0.18, 0.62, 0.27], axisZ: [0.11, 0.49, 0.84],
    tagFill: "rgba(255,255,255,0.92)", tagBorder: "rgba(60,70,85,0.6)", tagInk: "rgb(42,52,65)", marqueeFill: "rgba(232,89,12,0.10)",
  },
};

export const isWorldId = (v: unknown): v is WorldId => v === "dark" || v === "light";
/** The other world: what a click on the switch changes to. */
export const otherWorld = (id: WorldId): WorldId => (id === "dark" ? "light" : "dark");
/** ``#rrggbb`` of a palette colour, for the parts of the page that are styled with CSS. */
export const hexOf = (c: Rgb): string => "#" + c.map((v) => Math.round(Math.min(1, Math.max(0, v)) * 255).toString(16).padStart(2, "0")).join("");

/** The remembered world, or the default when nothing sensible is stored (or storage is unavailable). */
export function loadWorld(read: (key: string) => string | null = (k) => { try { return window.localStorage.getItem(k); } catch { return null; } }): WorldId {
  try { const v = read(WORLD_KEY); return isWorldId(v) ? v : DEFAULT_WORLD; } catch { return DEFAULT_WORLD; }
}
/** Remember the choice; false when the browser would not keep it (the choice then lasts for this window). */
export function saveWorld(id: WorldId, write: (key: string, value: string) => void = (k, v) => window.localStorage.setItem(k, v)): boolean {
  try { write(WORLD_KEY, id); return true; } catch { return false; }
}
