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
| Topology | stable face identity through modifiers; when a face is split, it is reported lost with candidates rather than silently re-pointed |
| Procedural | panelize (faces → flat-offset panels with a gap, thickness, max size and warp report) and space-frame members |
| Profiler interop | profile from a Profiler drawing → body (remembers its source); refresh; plane section → Profiler polyline |
| Project interop | Send to SPADRA (static, embedded or linked), Check upload, Resync, **Edit in Modeller** on an embedded object |
| Library | save/reuse models by category |
| Starting points | blank, tower, column, slab, façade, shell, space frame |
| Assistant | fixed-pattern requests that become proposals (see below) |

## Starting points

* **Tower**: twisted tower with Width, Height, Floors and Twist parameters.
* **Façade**: a doubly curved panelled façade (bend across, twist about the vertical axis) with Columns, Rows, BendAcross, Twist, Gap, PanelThickness, MaxPanel and MaxWarp.
* **Shell** and **Space frame**: a curved shell, and struts and nodes over a surface.

## The assistant

The interpreter is a **fixed set of patterns, not a language model**, and says so. It understands: *Create a curved facade with 24 vertical divisions and a
maximum panel size of 1,500 mm*, *Set Twist to 120 degrees*, *Check the model*. A request becomes a proposal that is dry-run on a scratch copy of the model; you see
the result and its check before approving. Approving a proposal made for an older revision is refused. Approval applies the whole proposal or nothing, as one undo
step, and records it in the model's provenance as coming from the assistant. For the façade request the number of columns is chosen as the smallest count at
which no panel is wider than the limit; if the model cannot meet the limit, the proposal says so and is not applied.

## Not implemented or not verified

* **Constraints and dimensions** are edited in the **Constraints** tab of the right panel (add, change a value, enable or disable, delete, measure-only dimensions, degrees of freedom). The solver's own limits are unchanged: it is iterative and reports failure rather than guessing.
* **Mesh bevel, chamfer and fillet** act on the sampled mesh, so on a curved surface a fillet is as smooth as the sampling. They refuse: a size that would fold the faces over (too wide for the shorter neighbouring face), an edge on the boundary of an open surface, faces that meet at a very small angle, and some mixes of concave and convex corners (the message says which). The round profile is a circular arc only (no conic or custom profiles).
* **NURBS limits.** Only clamped knot vectors (no periodic ones, which are made as closed clamped shapes instead); degree 1 to 7; at most 256 control points in a direction; **no trimming curves**, no degree elevation or knot removal, no surface-surface intersection or Boolean, and no fillet between NURBS surfaces. A NURBS cylinder or cone is its side surface only (it has no end caps; use a B-rep cylinder for a solid). A NURBS surface is not a B-rep: the two body types are separate and cannot be converted into each other (both convert to an editable mesh). Dimensions of the surface are held as control data; the sampling (`u_samples`, `v_samples`) is the only approximation, and the body is reported as not exact.
* **B-rep limits.** Lines and circular arcs for edges; planes and whole untrimmed patches of cylinders, cones, spheres and tori for faces. **Not supported:** trimmed curved faces, free-form or NURBS faces in a B-rep, Boolean union/difference/intersection of B-reps (use the Void feature or the mesh Boolean on the sampled solid), STEP/IGES import or export, sweeps and lofts as B-reps, and drafts. **Fillet and chamfer** are exact only for a *straight edge between two flat faces whose two end faces are perpendicular to it* (a prism-like corner of exactly three faces). They refuse, with the reason, a curved edge, a curved face, a slanted end face, a size larger than the neighbouring edges allow, and two rounds that share a corner (that needs a corner blend patch this kernel does not make). Rounds are applied one edge at a time. The mesh a B-rep shows is a sampled approximation (`segments` per full circle); the **exact** area and volume are reported by the `brep_info` operation.
* **Boolean** needs `trimesh` and `manifold3d`. Without them the modifier reports itself unavailable; it is never replaced by an approximation. It was **not run**
  in the environment these changes were made in (neither package was installed).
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
