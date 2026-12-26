/** SPADRA's standard views, in one place: Front, Back, Right, Left, Top and Bottom (the faces of the view cube) and the Home (isometric) view.
 *
 *  The 3D view and Modeller both read this table, so a view has the same name, the same direction and the same screen axes in each. Each face says which way it
 *  looks from (``n``, pointing at the viewer), which model axis runs to the right on the screen (``u``) and which runs up it (``v``); the three form a right-handed
 *  set (v = n x u). ``yaw`` and ``pitch`` are the camera angles that give that view (see math3d.ts: yaw turns about +Z, pitch lifts the camera above the horizon).
 *
 *  Top and Bottom need the camera straight overhead or underneath. The 3D view stops 0.02 rad short of that so its free orbit never reaches the pole;
 *  Modeller, which has to show an axis view exactly, passes ``Math.PI / 2``. No DOM here, so tests_ts/modeller_view.test.ts drives it directly. */
import { HOME_VIEW, type Camera, type Pt3 } from "./math3d.js";

export type ViewId = "front" | "back" | "right" | "left" | "top" | "bottom";
export interface StandardView { id: ViewId; name: string; n: Pt3; u: Pt3; v: Pt3; yaw: number; pitch: number }

export const VIEW_ORDER: readonly ViewId[] = ["top", "bottom", "left", "right", "front", "back"];

/** The six standard views. ``pole`` is the pitch used for Top (and minus it for Bottom). */
export function standardViews(pole: number = Math.PI / 2): StandardView[] {
  return [
    { id: "front", name: "Front", n: [0, -1, 0], u: [1, 0, 0], v: [0, 0, 1], yaw: 0, pitch: 0 },
    { id: "back", name: "Back", n: [0, 1, 0], u: [-1, 0, 0], v: [0, 0, 1], yaw: Math.PI, pitch: 0 },
    { id: "right", name: "Right", n: [1, 0, 0], u: [0, 1, 0], v: [0, 0, 1], yaw: Math.PI / 2, pitch: 0 },
    { id: "left", name: "Left", n: [-1, 0, 0], u: [0, -1, 0], v: [0, 0, 1], yaw: -Math.PI / 2, pitch: 0 },
    { id: "top", name: "Top", n: [0, 0, 1], u: [1, 0, 0], v: [0, 1, 0], yaw: 0, pitch: pole },
    { id: "bottom", name: "Bottom", n: [0, 0, -1], u: [1, 0, 0], v: [0, -1, 0], yaw: 0, pitch: -pole },
  ];
}

export const HOME = { id: "home" as const, name: "Home", yaw: HOME_VIEW.yaw, pitch: HOME_VIEW.pitch };

/** The standard view a camera is looking along, or null when it is a free view. Angles are compared as directions, so yaw 2π counts as yaw 0, and straight overhead or
 *  underneath counts as Top or Bottom whatever the yaw says (the yaw only turns the picture there; SPADRA's Top and Bottom are at yaw 0). */
export function viewOf(cam: Pick<Camera, "yaw" | "pitch">, tolerance = 1e-6): StandardView | null {
  const wrap = (a: number): number => ((((a + Math.PI) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI)) - Math.PI;
  for (const v of standardViews()) {
    if (Math.abs(cam.pitch - v.pitch) > tolerance) continue;
    if (Math.abs(v.pitch) > Math.PI / 2 - tolerance) { if (Math.abs(wrap(cam.yaw - v.yaw)) <= tolerance) return v; continue; }
    if (Math.abs(wrap(cam.yaw - v.yaw)) <= tolerance) return v;
  }
  return null;
}

/** "Top", "Front" ... for an axis view, "Home" for the isometric view, otherwise "Free". The name Modeller's view indicator shows. */
export function viewLabel(cam: Pick<Camera, "yaw" | "pitch">): string {
  const v = viewOf(cam);
  if (v) return v.name;
  return Math.abs(cam.yaw - HOME.yaw) < 1e-6 && Math.abs(cam.pitch - HOME.pitch) < 1e-6 ? HOME.name : "Free";
}

/** The construction plane that goes with an axis view: through ``origin``, facing the viewer, with the screen's right and up directions as its two axes.
 *  Null for a free view (there the work plane decides, see modeller_plane.ts). */
export function planeOfView(cam: Pick<Camera, "yaw" | "pitch">, origin: Pt3 = [0, 0, 0]): { origin: Pt3; u: Pt3; v: Pt3; n: Pt3; name: string } | null {
  const v = viewOf(cam);
  return v ? { origin: [...origin] as Pt3, u: v.u, v: v.v, n: v.n, name: v.name } : null;
}
