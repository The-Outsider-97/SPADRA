# Modeller

Modeller (Plug-ins → Modeller) authors native 3D `.sgeo` objects and parametric families. It complements Profiler, which authors 2D `.sdrw` drawings. It
reuses SPADRA's units, the SGEO parameter graph (there is no second formula engine) and Profiler's window conventions, and every change goes through one
transactional pipeline, whoever makes it (you, a script, the assistant).

## How a model works

* A model is **one authored description** (`Model.d`, schema `modeller.model.v1`); meshes are always derived from it. Each body has a base shape (a primitive,
  an extrusion/revolution/sweep of a profile, or an editable mesh) and an ordered **modifier stack**. Unchanged steps of a stack are reused, so changing a late
  step does not recompute the early ones.
* **Parameters** are typed (length, angle, count, …), may have limits and may be formulas over other parameters (`Width / 2`). A number field anywhere accepts a
  number, a unit (`2 m`) or a formula. A cycle, a missing name or an out-of-range value is refused with the reason.
* **Transactions:** every operation is applied to a copy, validated, and committed only if it succeeds and adds no new error. A failed operation leaves the model
  unchanged. A change made against an outdated revision is refused (conflict). One undo step per operation (an assistant proposal is one step).
* **Persistence:** `.sgeo` files carry the model as a `modeller:model` blob (compressed, with a checksum and a schema version) beside the exported geometry.

## What it can do

| Area | Available |
|---|---|
| Primitives | box, sphere, cylinder, cone, torus, plane, tube, capsule, polyhedron, and profile bodies (extrude, revolve, sweep) |
| Mesh editing | make editable, extrude faces, inset faces, subdivide faces, flip faces, delete faces, extrude open edges and mirror object (these two are available through the operation API and the assistant's pipeline, not as toolbar buttons) |
| Modifiers (33) | chamfer, bevel, fillet, array (linear, grid, radial, path, surface), bend, twist, taper, stretch, skew, curve deform, lattice, morph, displacement, offset, shell, solidify, inset, extrude, revolve, mirror, symmetry, reflection, subdivision, smooth, triangulate, weld, dissolve, bridge, boolean, **panelize**, **space frame** |
| Constraints and dimensions (**Constraints tab** in the right panel, and the operation API) | align, angle, axis distance, coincident, distance, on plane, parallel, perpendicular, size, symmetric; driving or measure-only dimensions; degrees-of-freedom and solve report |
| Bevel, chamfer, fillet (mesh) | the **Chamfer**, **Bevel** and **Fillet** modifiers (Modify → Edges) and the **Bevel edges** button (Mesh ribbon, editable meshes): flat cut, several steps, or a round profile; width, steps and a sharpness angle; convex and concave edges; corners where several bevelled edges meet are blended; refuses a size that is too wide for the faces |
| NURBS surfaces | clamped, rational, tensor-product surfaces: **NURBS shape** (exact sphere, cylinder side, cone side, torus), **NURBS through points** (interpolated), revolve, extrude, skin and control-net creation through the operation API; **Move NURBS point** (position and weight), **Refine NURBS** (knot insertion that keeps the shape), evaluate point, tangents and normal at (u, v). A surface is sampled to a mesh (the sampling is a dimension), and a closed shape is welded watertight |
| B-rep solids | **B-rep shape** (box, cylinder, cone, sphere, torus), **B-rep extrude** (straight and arc sides, round holes) and **B-rep revolve** (any angle); faces are true planes, cylinders, cones, spheres and tori; validator (closed shells, edges used twice in opposite directions, Euler characteristic and genus); **area and volume from the surface formulas**; **exact fillet and chamfer** of straight edges between flat faces (select the two faces that meet at the edge, then Mesh → Bevel edges) |
| Topology | stable face identity through modifiers **and Booleans**: a face of a Boolean result is called after the face it was part of (`f+z:0:0`, or `b4:side:0:3` for a wall cut by body b4), a face cut into pieces gives every piece a name from its neighbours, and pieces that cannot be told apart are marked ambiguous. A reference follows its face, or says that the face is gone; it never moves to another one |
| Recovered features | **Analyze → Recover features**: a body, a B-rep or a mesh read into extrusions and revolutions, added and cut away, as one part with named sizes; every feature can be switched, resized and edited as a sketch in Profiler (see the [user guide](USER_GUIDE.md#recover-construction-features-from-a-mesh-or-points)) |
| Checks before a simulation | **Simulation check** (operation `readiness`), **Clashes** (`interference`) and **Labelled mesh** (`labelled_mesh`); all three read only. There is no solver: simulation is always *not assessed* |
| Procedural | panelize (faces → flat-offset panels with a gap, thickness, max size and warp report) and space-frame members |
| Profiler interop | profile from a Profiler drawing → body (remembers its source); refresh; plane section → Profiler polyline |
| Project interop | Send to SPADRA (static, embedded or linked), Check upload, Resync, **Edit in Modeller** on an embedded object |
| Library | save/reuse models by category |
| Starting points | blank, tower, column, slab, façade, shell, space frame |
| Assistant | fixed-pattern requests that become proposals (see below) |

### Sketch features and B-reps from files

Two base shapes carry recovered parts and can be used by any program through the operation API: `sketch_extrude` (a circle, a rectangle or a path of lines and arcs, pushed from `start` over `height` along the sketch's normal) and `sketch_revolve` (a path turned about an axis). `set_sketch` replaces the outline and keeps the place, the formulas and the names of the sides that did not change. A B-rep in a plain `.sgeo` file opens as an `sgeo_brep` body: its record is kept exactly, its faces can be selected, referenced and cut, and its surfaces are not edited.

A model saved before face names were kept through Booleans still opens with its own numbered names, so its stored references mean what they meant. Newly made models use the new names.

## Starting points

* **Tower**: twisted tower with Width, Height, Floors and Twist parameters.
* **Façade**: a doubly curved panelled façade (bend across, twist about the vertical axis) with Columns, Rows, BendAcross, Twist, Gap, PanelThickness, MaxPanel and MaxWarp.
* **Sunflower**: a whole plant from one `Height` parameter (default 1 m, any model unit): thicker stem, more petals, more leaves and a larger head as it grows, and the highest petal tip stays at Height. The source is `modeller/examples/sunflower.py`, which also shows how to place parts parametrically when object transforms are plain numbers.
* **Shell** and **Space frame**: a curved shell, and struts and nodes over a surface.

## The assistant

The interpreter is a **fixed set of patterns, not a language model**, and says so. It understands: *Create a curved facade with 24 vertical divisions and a
maximum panel size of 1,500 mm*, *Set Twist to 120 degrees*, *Check the model*. A request becomes a proposal that is dry-run on a scratch copy of the model; you see
the result and its check before approving. Approving a proposal made for an older revision is refused. Approval applies the whole proposal or nothing, as one undo
step, and records it in the model's provenance as coming from the assistant. For the façade request the number of columns is chosen as the smallest count at
which no panel is wider than the limit; if the model cannot meet the limit, the proposal says so and is not applied.

## Working in the view

**Drawing a shape.** Choose a shape under Create (Box, Sphere, … B-rep and NURBS shapes, Polygon). The view then asks for what it needs next, in a panel at its
bottom left: a box is drawn by pressing and dragging its base (or click, move, click), then moving up or down and clicking for the height; a sphere, by dragging out
the radius; a cylinder, the radius then the height; a polygon, by clicking its corners and closing it with the first corner or Enter. While you draw, the shape is
previewed with dimension labels, the pointer snaps to the grid (Grid snap in the bottom bar), and **one** operation is sent when the last click is made, so one Undo
removes the whole shape. The new body is selected and its sizes are in Properties. Esc, a right click, or choosing the shape again cancels; Backspace takes a step
back. Typing a size in the prompt box and pressing Enter sets the current stage exactly. **Create → By numbers** keeps the typed-numbers way of making a shape.

The shape is drawn on the plane the view looks straight at (Top: the ground; Front: the front plane at the work plane's depth), or on the ground in a free view.
Sphere, torus and polyhedron are centred on the first click; box, cylinder, cone, capsule and tube stand on the plane. A downward height flips the shape.

**Views.** The view bar (top left) offers Top, Bottom, Left, Right, Front, Back and Home, a Perspective / Orthographic switch, Fit and X-ray, and the view cube
(top right) turns the view to a face. They are the same component and the same camera mathematics as SPADRA's 3D view (`view_presets.ts`, `view_cube.ts`,
`math3d.ts`): Top shows +X right and +Y up, Front +X right and +Z up, and switching projection keeps the apparent size at the target.

**Display modes.** *Display:* in the view bar offers SPADRA's five modes (Wireframe, Lined, Realistic, Colored, Gray) with the controls each one uses (edge
thickness, shadows, sun), from the same registry (`visual_shading.ts`) and the same `renderPlan` that the 3D view's shaders follow. Modeller draws with a software
rasterizer (`modeller_raster.ts`), so it does not need WebGL. The choice is remembered in the browser (`spadra.modeller.visual`), separately from the 3D view's
per-project setting.

**The bottom bar.** `Object | Vertex | Edge | Face` chooses what a click or a rectangle selects (Alt+0, Alt+1, Alt+2, Alt+3). Then **Grid snap**, **Grid = 100.0 mm**
and **Grid**. These are SPADRA's own controls on SPADRA's own stored state (`snapGrid`, `gridSpacingMm`, `showGrid`), so a change here is a change there. Snap and
visibility are independent: the pointer can snap to a hidden grid and a visible grid can be ignored. The readout is the increment the pointer snaps to; zoomed far out
the lines and the snap step up together (×2, ×5, ×10 …) so they stay usable.

**Selecting parts.** Faces and edges are the polygon's, not the render triangles': a quad is one face, and the diagonal that triangulating it adds is not an edge.
A vertex, edge or face hidden behind a nearer surface cannot be picked, in a click or in a rectangle, unless **X-ray** is on. Shift adds, Ctrl toggles, Ctrl+Shift subtracts, a click on
nothing clears. Changing level carries the selection across, as Blender does: going up (vertex → edge → face) keeps only complete elements, going down keeps every part.

Drag left to right for a window around complete entities. Drag right to left to cross their outlines. The crossing rectangle is green and dashed.
Right-click an entity to target it or right-click inside the current selection to keep the batch. Right-drag pans. During drawing a right click still cancels.

**Editing parts.** Select an object and choose **Make editable**. This archives its source definition and bakes the evaluated geometry.
Live dimensions, linked sources and modifiers stop driving the mesh. Use Undo to restore them. Switching to a component level then exposes the Mesh tools.
Choose a right-click operation, inspect the preview in the viewport, adjust Properties, and choose **Apply** or press **Esc**. A batch across bodies has one undo step.
A failed preview leaves Apply disabled. If a reference loses its target, check the warning before committing.

- In Vertex mode, Shift-click corners in order. **Merge vertices** keeps the first corner ID except for Last. Position uses body-local model units.
  **Connect vertices** cuts consecutive diagonals through shared planar faces. For a face with holes, triangulate it first. To start or end inside an edge, split that edge first.
- In Edge mode, **Split edge** divides every selected edge into 2–65 equal segments. Use the slider or enter a segment count.
- In Face mode, **Split face** offers Quad, Fan and Triangles. Use Triangles for concave faces with an unsuitable centre and Fan to split a triangle.
  Subdivide also works on entire editable objects. The Mesh ribbon retains extrusion, bevel, inset, flip and detach.
- Delete removes incident faces for vertices and edges, except that a single simple coplanar seam can dissolve into one face. Inspect open boundaries before export.
- **Pin** fixes objects in the constraint solver. Component pins protect their defining vertices. Gold indicates pins. Orange marks selection and blue marks hover.
- **Clone** offers independent and linked geometry. **Make child** uses the chosen parent from the selection and preserves world placement when representable.
- **Hide** and **Isolate** affect display and picking. Hiding an edge or corner hides its incident faces. **Exit isolation** restores earlier visibility.
  **Unhide all** clears temporary hides. The object browser eye controls the separate object visibility setting.

**Moving.** What is selected moves with the pointer at every level: whole objects (level *Object*), or vertices, edges and faces. Drag something that is already
selected, or arm **Edit → Move** (key **W**) and press on anything: it is picked and carried. The move happens on the plane the view looks at and snaps to the grid
(an object by whole grid steps from where it was picked up, a vertex, edge or face onto the grid itself). **Ctrl**, or **X**, **Y**, **Z** while dragging, locks one
axis, and **Esc** puts everything back. Objects move with one `move_objects` operation, so several objects are one undo step, a locked object refuses the whole move,
and an object whose parent is also picked is not moved twice. Drag an X, Y or Z handle with Move active, or choose **Move by coordinates** to enter a world displacement. Multi-body moves run as one transaction. A body that is still parametric is first
**made editable** after you confirm (its parameters and modifiers are applied; Undo brings them back), and the selection is then cleared because the vertices may be
numbered differently. Moving a whole object does not need that, because it changes only where the object sits.

**World colour.** The viewport opens in a dark world (as 3ds Max does); the **Dark world / Light world** button at the top of the viewport switches, and the choice is
remembered in the browser (`spadra.modeller.world`). The palettes (background, grid, axes, edges, tags, rectangle selection) are in `modeller_world.ts`; the view cube
keeps its own light face so its letters stay readable in both.

**In SPADRA.** A shape sent from the Modeller is a project element like any other and can be moved in the 3D view (select it, drag its ✥ handle; see the user guide). The
distance is remembered with the element (`modeller_offset`), so sending the model again updates the shape *and keeps it where it was moved to*.

**Modifier icons.** Every modifier has its own icon (`modeller_icons.ts`): the Modify menus, the stack rows and the tooltips all use the one mapping, Boolean has one
per operation, and a test fails if a modifier has none, shares one, or would fall back to the generic "info" glyph.

## Not implemented or not verified

* **Not run in a browser.** The pointer logic, picking, snapping, creation maths and the rasterizer have unit tests (`tests_ts/modeller_*.test.ts`), including
  pointer events driving a real `Interaction` to the operation that reaches the model. The DOM layer (`modeller_viewport.ts`, `modeller_bar.ts`, `modeller_ui.ts`),
  its styling and the feel of the interaction have **only been type-checked**; no browser or Playwright run was possible where this was written.
* Rectangle depth tests use a small tolerance. A silhouette vertex can be missed. Enable X-ray for selection through geometry.
* The existing validation limit skips full self-intersection checks above 40,000 triangles. Review the Check panel for skipped checks.


* **Constraints and dimensions** are edited in the **Constraints** tab of the right panel (add, change a value, enable or disable, delete, measure-only dimensions, degrees of freedom). The solver's own limits are unchanged: it is iterative and reports failure rather than guessing.
* **Mesh bevel, chamfer and fillet** act on the sampled mesh, so on a curved surface a fillet is as smooth as the sampling. They refuse: a size that would fold the faces over (too wide for the shorter neighbouring face), an edge on the boundary of an open surface, faces that meet at a very small angle, and some mixes of concave and convex corners (the message says which). The round profile is a circular arc only (no conic or custom profiles).
* **NURBS limits.** Only clamped knot vectors (no periodic ones, which are made as closed clamped shapes instead); degree 1 to 7; at most 256 control points in a direction; **no trimming curves**, no degree elevation or knot removal, no surface-surface intersection or Boolean, and no fillet between NURBS surfaces. A NURBS cylinder or cone is its side surface only (it has no end caps; use a B-rep cylinder for a solid). A NURBS surface is not a B-rep: the two body types are separate and cannot be converted into each other (both convert to an editable mesh). Dimensions of the surface are held as control data; the sampling (`u_samples`, `v_samples`) is the only approximation, and the body is reported as not exact.
* **B-rep limits.** Lines and circular arcs for edges; planes and whole untrimmed patches of cylinders, cones, spheres and tori for faces. **Not supported:** trimmed curved faces, free-form or NURBS faces in a B-rep, Boolean union/difference/intersection of B-reps (use the Void feature or the mesh Boolean on the sampled solid), STEP/IGES import or export, sweeps and lofts as B-reps, and drafts. **Fillet and chamfer** are exact only for a *straight edge between two flat faces whose two end faces are perpendicular to it* (a prism-like corner of exactly three faces). They refuse, with the reason, a curved edge, a curved face, a slanted end face, a size larger than the neighbouring edges allow, and two rounds that share a corner (that needs a corner blend patch this kernel does not make). Rounds are applied one edge at a time. The mesh a B-rep shows is a sampled approximation (`segments` per full circle); the **exact** area and volume are reported by the `brep_info` operation.
* **Boolean** needs `trimesh` and `manifold3d`. Without them the modifier reports itself unavailable; it is never replaced by an approximation. Both are in
  `requirements.txt` and the Boolean tests run with them.
* Edge extrusion handles open edges only. Mirror requires an un-rotated object. Self-intersection checks are skipped (and reported as skipped) above 6,000 triangles.
* A displacement formula is literal text and is not bound to parameters. Space-frame struts and nodes are separate solids, not a union. Flat-offset panels on a
  doubly curved surface are warped; the warp is measured and reported, not hidden.
* The assistant is a pattern interpreter, not a language model.
* Verification so far: Python tests and the TypeScript unit tests run on Linux. Not run: `.sgeo` JSON-schema validation (outdated `jsonschema`), Windows,
  `npm test` through `tsx`, `npm run build`, the browser test (`npm run test:e2e`), and real browser rendering.

## Benchmarks

`python -m applications.SPADRA.benchmarks.modeller_benchmark` (from the SLAI root) writes `benchmarks/modeller_benchmark_results.json`. Figures are for one
Linux VM running pure Python and will differ on your computer; peak memory is Python allocation (tracemalloc), not process memory. In that run: building the
façade (2,880 faces) took 0.87 s; changing its Twist 0.37 s; a 40,000-face plane with bend and twist 3.5 s (peak 103 MB).
