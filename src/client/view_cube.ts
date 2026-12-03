/** The view cube: the small cube in the corner of the 3D view that shows which way the camera looks and turns it to look straight at a face when a face is clicked.
 *  The 3D view and Modeller both draw it with this module, so the cube is the same in each. It draws into a 2D canvas context from the camera's view matrix and
 *  hands back the faces it drew (for hit-testing); it holds no state. */
import type { Mat4, Pt3 } from "./math3d.js";
import type { StandardView } from "./view_presets.js";

export interface CubeFace { id: string; name: string; poly: Array<[number, number]>; yaw: number; pitch: number }
export interface CubeStyle { font: string; ink: string; border: string }

/** Where the cube sits: its centre in pixels from the right and top edge of the view, and half its size. */
export const CUBE_RIGHT = 70, CUBE_TOP = 74, CUBE_HALF = 24;

/** Draw the cube for a camera looking through ``view`` (column-major, as math3d.lookAt returns it) in a view ``width`` pixels wide. Returns the faces that face the
 *  viewer, nearest first, with their on-screen outlines. */
export function paintViewCube(ctx: CanvasRenderingContext2D, view: Mat4, width: number, style: CubeStyle, views: readonly StandardView[]): CubeFace[] {
  const cx = width - CUBE_RIGHT, cy = CUBE_TOP, s = CUBE_HALF;
  const rotate = (p: Pt3): [number, number, number] => {
    const g = (i: number): number => view[i] ?? 0;
    return [g(0) * p[0] + g(4) * p[1] + g(8) * p[2], g(1) * p[0] + g(5) * p[1] + g(9) * p[2], g(2) * p[0] + g(6) * p[1] + g(10) * p[2]];
  };
  const visible = views.map((f) => ({ f, depth: rotate(f.n)[2] })).filter((x) => x.depth > 0.01).sort((a, b) => a.depth - b.depth);
  const drawn: CubeFace[] = [];
  ctx.font = `600 10px ${style.font}`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
  for (const { f, depth } of visible) {
    const corner = (su: number, sv: number): [number, number] => {
      const w: Pt3 = [f.n[0] + su * f.u[0] + sv * f.v[0], f.n[1] + su * f.u[1] + sv * f.v[1], f.n[2] + su * f.u[2] + sv * f.v[2]];
      const r = rotate(w);
      return [cx + r[0] * s, cy - r[1] * s];
    };
    const poly: Array<[number, number]> = [corner(-1, -1), corner(1, -1), corner(1, 1), corner(-1, 1)];
    drawn.push({ id: f.id, name: f.name, poly, yaw: f.yaw, pitch: f.pitch });
    ctx.beginPath(); poly.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y))); ctx.closePath();
    ctx.fillStyle = `rgba(255,255,255,${0.55 + 0.35 * depth})`; ctx.fill();
    ctx.strokeStyle = style.border; ctx.lineWidth = 1; ctx.stroke();
    const c = corner(0, 0);
    ctx.fillStyle = style.ink; ctx.fillText(f.name, c[0], c[1]);
  }
  return drawn.reverse();                                                                                  // nearest face first
}

/** The face under a point (even-odd test on each outline), or null. */
export function cubeHit(faces: readonly CubeFace[], x: number, y: number): CubeFace | null {
  for (const f of faces) {
    let inside = false;
    for (let i = 0, j = f.poly.length - 1; i < f.poly.length; j = i++) {
      const [xi, yi] = f.poly[i] as [number, number], [xj, yj] = f.poly[j] as [number, number];
      if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
    }
    if (inside) return f;
  }
  return null;
}
