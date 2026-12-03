# Modeller interactive modeling: implementation report (1 December 2026)

Repository: `applications/SPADRA`, branch `claude/modeller-bevel-nurbs-brep`, base commit `dd3c568`. Nothing is committed or pushed. The shared UI kit in
SLAI (`applications/tools/web/src`) changed in two files (see "What changed").

## Verdict

**Not complete.** All six P0 items are implemented in code and every piece of logic that can run without a browser is tested and passing. **The DOM layer was
never run in a browser** (no browser could reach an app server from where this was built, and the app itself would not start there: 2 blocking start-up problems in
`--check`, an outdated `jsonschema` and no `torch`). So nothing below is "runtime-verified". Treat the interaction feel, layout and CSS as unproven until someone
runs the app.

| Level | Meaning here |
|---|---|
| Implemented | the code exists and type-checks (`tsc -p tsconfig.json`: clean) |
| Test-verified | covered by an automated test that passes |
| Runtime-verified | seen working in a running app. **None.** |

## Results by P0 item

| P0 | Implemented | Test-verified | Not verified / known gaps |
|---|---|---|---|
| 1 Cursor-driven creation | 22 shapes (9 mesh, 7 B-rep, 5 NURBS, polygon) armed from the Create ribbon; press-drag-release or click-move-click; live preview and dimension labels; snapping; one operation per shape; auto-select; sizes editable in Properties; typed size box; Esc / right click / Backspace; "By numbers" kept | geometry and placement in every axis view and in a free view (24 TS tests, 11 Python tests that run the real Modeller operations); pointer events through `Interaction` to the single create operation (`modeller_interaction.test.ts`) | the HUD and labels as painted; touch input; feel |
| 2 Modifier icons | one mapping `modeller_icons.ts`: 33 modifier glyphs, Boolean per operation, 22 shape glyphs, 4 selection glyphs; used in Modify menus, stack rows, tooltips and accessible names; menu items gained an optional `title` | audit test: none missing, none shared, all registered (6 tests) | how the glyphs look at 16 px; the ribbon category buttons still use the generic "layers" icon (the icons are on the entries inside the menus) |
| 3 Views and projection | Top, Bottom, Left, Right, Front, Back, Home, Perspective / Orthographic, view cube, Fit, same `view_presets.ts`, `view_cube.ts`, `math3d.ts` as the 3D view (which now uses the shared cube too); pole-safe up vector | each view puts its right and up axes right and up in both projections; projection switch keeps scale at the target; no flip at the poles (`modeller_views.test.ts`) | cube hit-testing and animation in a browser; no animated view transition |
| 4 Grid controls | `Grid snap`, `Grid = X`, `Grid` in the bottom bar, same classes and stored state as SPADRA; snap and visibility independent; same spacing menu | spacing, display step-up, snap increment, lines (10 tests); snap on/off through the pointer (`modeller_interaction.test.ts`) | the bar's layout; that the 3D view redraws when the Modeller changes the shared setting |
| 5 Display modes | the five SPADRA modes from `visual_shading.ts` (same `renderPlan`, same `VisualControls` panel) drawn by a software rasterizer with z-buffer, shadow map, edges, lines and points | each mode draws a different picture; wireframe draws no faces; realistic has shadows and no edges (10 raster tests + 1 views test) | pixel parity with the WebGL shaders (the rasterizer mirrors `MESH_FS`; it was not compared pixel by pixel); speed on large models (live view uses half size and decimates above 60,000 triangles; not measured in a browser) |
| 6 Selection levels | Object / Vertex / Edge / Face buttons next to Grid snap, Alt+0..3; picking by logical face and polygon edge; occlusion-correct; rectangle select; Shift / Ctrl; X-ray; level change carries the selection (Blender rules); move by drag; per-level operations in the Mesh ribbon with a confirm-before-make-editable step | 13 pick tests (diagonals not pickable, hidden vertices and edges not pickable, X-ray picks them, regions, conversions, world to local move) and the pointer-to-`move_vertices` test | picking cost on large meshes; the confirm dialog flow; multi-body moves are one undo step per body |

## Reference comparison (read, not reproduced)

* **3ds Max** creates a box by dragging the base, releasing, moving to set the height and clicking; a right click cancels before the last step; keyboard entry exists as a separate rollout; parameters stay editable afterwards. Modeller follows this, and keeps typed entry as "By numbers" and as the prompt box. Sources: Autodesk help, "Creating an Object", "Creating Primitives from the Keyboard", "Box Primitive".
* **Blender** Edit Mode has Vertex, Edge and Face modes on keys 1, 2, 3; going up keeps only complete elements and going down keeps every part; X-ray controls whether hidden elements can be selected. Modeller follows the conversion rule and the X-ray behaviour, with Alt+1..3 (plain digits would be taken by typing). Source: Blender manual, "Mesh Selecting: Introduction".
* Not copied: 3ds Max's Cube creation method, Ctrl-for-square base, and Blender's face-dot selection in X-ray.

## What changed

New in `src/client`: `modeller_plane.ts`, `modeller_create.ts`, `modeller_raster.ts`, `modeller_icons.ts`, `modeller_pick.ts`, `modeller_grid.ts`, `modeller_interaction.ts`, `modeller_bar.ts`, `view_presets.ts`, `view_cube.ts`.
Rewritten: `modeller_viewport.ts`. Edited: `modeller_ui.ts` (Create ribbon arms tools; Edit → Move / Position; Mesh ribbon per level; modifier icons; bottom bar; properties show measured size), `modeller_scene.ts`, `view3d.ts` (uses the shared cube), `spadra.css`, `docs/MODELLER.md`.
Server: `modeller/xform.py`, `ops.py`, `brep_ops.py`, `nurbs_ops.py` (shapes accept a `frame` so a shape drawn on any plane is oriented correctly; B-rep and NURBS origins are centred, mesh origins are on the base).
SLAI: `applications/tools/web/src/math3d.ts` (`cameraUp`, pole-safe) and `ui.ts` (`MenuItem.title`).
Tests: 8 new TS files and `tests/test_modeller_creation.py`.

## Verification run (this session)

* `tsc -p tsconfig.json`: no errors.
* `tsx --test tests_ts/*.test.ts`: 352 tests, 352 pass.
* Python `test_modeller*.py` (12 files): 176 tests, all pass.
* Not run: `npm run build` (so `dist/` is stale: run it before using the app), `npm run test:e2e` (Playwright), the full Python suite, Windows, any browser.
* `dist/build.json` shows a changed timestamp from a start-up check; no `dist` code was rebuilt.

## What to do next

1. `npm run build`, start SPADRA, open Plug-ins → Modeller and walk the six items with a pointer: draw a box in Top, then in a free view; switch views and projection; hide the grid with snapping on; cycle display modes; select a face, an edge and a vertex behind another body; drag a vertex of a box (expect the make-editable prompt).
2. Add a Playwright spec for the same walk (`tests_e2e/`); the unit tests already give it the expected operations.
3. Decide whether Modeller's display mode should follow the project's per-project visual setting instead of its own remembered one.
