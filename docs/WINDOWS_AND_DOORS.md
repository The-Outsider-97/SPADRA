# Windows and doors: types, opening indications, custom panels and the glazing grid

This is the reference for the window and door work in SPADRA: the seven window types, the one definition behind every opening indication, custom 3D panels
imported from `.sgeo` files, and the parametric glazing grid. It states what is implemented, the conventions the code follows, the limits, and how each of them
was checked. Defaults are modelling defaults, not certified product or regulatory values.

## 1. How to use it (the short version)

**Give a window or door a custom 3D panel**

1. Select the window or door. In Properties, open **Panel / Leaf** and press **Browse…** (a door or window with no custom panel shows *Default (generated) panel*).
2. Choose a `.sgeo` file. SPADRA checks it and shows its size, material groups, warnings and a front preview. Nothing in the project has changed yet.
3. Press **Use this panel**. Cancel, or a file that is refused, leaves the previous panel exactly as it was. Undo restores it after the change.

Under the row: **Choose another…** swaps the panel, **Replace everywhere…** replaces the content of the panel in every element that uses it, **Remove** goes back to
the generated panel. When a panel is set, **Fit**, **Turn in the wall plane**, **Mirror left-right** and three offsets appear.

**Choose a window type.** Select the window. In **Operation**, press one of the seven pictures (**Window type**). The hand, the opening direction and the
travel then appear as far as the type needs them.

**Add a glazing grid.** Select the window. In **Glazing grid** set **Glazing grid** to *On*, then set **Horizontal bars** and **Vertical bars**.

## 2. The seven window types

| Type | Moving sash | Notes |
|---|---|---|
| Fixed / picture | none | Refuses every motion setting. `show_open` has no effect. |
| Casement | vertical side hinge, inward or outward | One leaf or a pair. |
| Tilt-and-turn | one sash with two exclusive modes: *turn* (side hinge, inward) and *tilt* (bottom hinge, top falls inward) | The two modes are never shown at the same time. |
| Awning | top hinge, the bottom edge projects outward | |
| Hopper | bottom hinge, the top edge falls inward | |
| Horizontal sliding | leaves on parallel tracks, travel along the wall | One leaf or both active. |
| Vertical sliding | hung sashes on parallel tracks, travel up and down | Single- or double-hung. |

A **type change is one atomic command**: the compatible parameters and the compatible panels are kept, anything that no longer applies is dropped, and what was
dropped is listed in the window's `type_notes`. A type change is never refused because of a panel; an incompatible panel is removed with a note instead.

**Operability and state are separate.** Whether a sash can move is a property of the type (*Operability* row). Whether it is shown open is `show_open` and the
motion values (`opening_angle`, `turn_max`, `opening_travel`). Showing a window open is a reversible preview that uses the same transform as the bake.

### Reference side and hand

Hand and in/out are always read **from the interior**. `interior` says which face of the wall is the room side (`far` = the left-hand face of the wall's directed
path, which is the side `swing = +1` opens toward). Standing on the interior face and looking at the window, *left* and *right* are the viewer's.
Sashes in a row are numbered `s1, s2, …` from the viewer's left to right (so the ids survive a wall flip); stacked sashes from the top. For `interior = far` the
viewer's right is toward the wall's start, so `s1` is at the wall's end.

### Wall-local frame

x runs along the wall from its start, y across it (+ toward the far face), z up from the wall's base. Everything below is in this frame, in metres.

## 3. One definition drives every opening indication

`window_ops.descriptors()` builds one descriptor per sash (rectangle, role, motions). Three things are derived from it and nothing else:

* the **3D solid**: the sash geometry moved by `motion_matrix`;
* the **plan symbol**: the sash footprint moved by the same matrix (`plan_shapes`), plus the swing arc of a vertically hinged sash;
* the **section and elevation symbol** (`elevation_parts`): from the hinge edge, the free edge and the same matrix.

| Motion | Plan | Elevation / section across the wall | Section along the wall |
|---|---|---|---|
| Side hinge (casement, tilt-and-turn turn) | open leaf and swing arc | two lines meeting on the hinge edge (a triangle) | left out (it would be a misleading arc) |
| Bottom or top hinge (hopper, awning, tilt) | the open footprint | triangle with its apex on the hinge | the arc it really sweeps |
| Sliding | the leaf, its pocket (dashed), the track (dash-dot) and the travel arrow | arrow along the travel | arrow (vertical slide) |

A line is **solid when the free edge moves toward the viewer** and **dashed when it moves away**. A fixed sash gives nothing. The symbols follow rotation,
wall flips and mirroring, and the interior side.

The **Opening indications** option of a plan, section or elevation (`show_opening_direction`, in the view's *Annotation* group) hides or shows them for every
element in that view. Printed sheets, exports and the view itself read the same option and the same shapes. Door swing notation (the leaf and its arc) is unchanged.

## 4. Custom panels

### What the panel is

The panel is the **leaf**: a window's sash or a door's leaf. It is never the whole hosted element. The frame stays generated, from the frame profile workflow
(the opening profile), and the panel sits inside the clear leaf rectangle. A window with several sashes can have one panel for the window or one per sash
(`sash` argument of `model.set_panel_asset`).

A `.sgeo` file that is a **complete baked assembly** (frame, leaf and glazing in one object) is not silently treated as operable. It is accepted as a leaf panel
only if it fits the leaf; it moves with the sash as one rigid body, and nothing inside it can be separated.

### The panel-local coordinate system

Origin at the centre of the leaf rectangle and mid-thickness; **+x along the wall, +y across the wall, +z up**. The file's geometry is read in its own unit
(converted to metres), centred on its bounding box, and placed in that frame.

### Fit policies, orientation and placement

| Setting | Values | Meaning |
|---|---|---|
| Fit | `intrinsic` | The panel keeps its own size. It must fit inside the leaf, otherwise the change is refused and says by how much. |
| Fit | `contain` | One uniform scale so the panel fits the leaf; the depth scales with it. Never a non-uniform stretch. |
| Turn in the wall plane | 0, 90, 180, 270° | |
| Mirror left-right | yes / no | About the panel's own vertical axis. |
| Offsets | along the wall, across the wall, up (mm) | Stored in metres. |
| Face | ±1 | A half turn about z. Set by *Flip wall*, so the panel stays on the same face. |

A mesh is **never stretched in place of regenerating**: a window resize recomputes the fit from the canonical mesh each time. An impossible fit gives a message that
names the panel's size, the leaf's size and what to change, and the whole command is refused (nothing is half applied).

### Asset validation (the file is data only)

The file is parsed by the SGEO reader; no script or reference inside it is run. It is refused when the schema is invalid, the unit is unknown, a coordinate is not
finite, an index is out of range, the shell is open or non-manifold, a size is below 5 mm or above 10 m, or a limit is exceeded
(**32 MB**, **500 objects**, **200 000 vertices**, **400 000 triangles**). Inward-facing faces are flipped and reported as a warning. Degenerate triangles are
reported.

### Ownership, portability, identity and revision

The asset is **embedded in the project** (`manifest["panel_assets"]`), so the project is portable and does not depend on the original file. Its id is
`pa-<first 12 hex of the SHA-256>`: the same file is stored once however many elements use it. `revision` increases each time **Replace everywhere** changes the
content; the id stays. The asset leaves the project with its last user.

**Scope.** *This element only* (instance) or *Every element of the type* (type). The type scope changes only the elements of the same type that used the **same
previous** panel; those with a panel of their own are left as they were and listed.

A missing or damaged asset (for example an edited project file) never breaks the model: the generated panel is shown and a **Problem** row says what to do.

### Same behaviour as a generated panel

An imported panel moves with its sash (3D, plan and elevation symbols), is mirrored and flipped with the wall, is duplicated with the element, takes the element's
material, appears in the window and door schedules (a *Panel* column), and the wall is cut by the opening exactly as for a generated panel (the hole is the opening;
the panel never changes the host cut).

## 5. Glazing grid (windows only)

| Property | Meaning |
|---|---|
| `grid_enabled` | off by default. Switching it off changes nothing else. |
| `grid_h` | **internal** horizontal bars: the window has `grid_h + 1` rows of panes |
| `grid_v` | **internal** vertical bars: the window has `grid_v + 1` columns of panes |
| bar profile | a rectangle (`grid_width` × `grid_depth`, 3–200 mm) or a closed profile from a `.sdrw` drawing (`grid_profile_source`, the same workflow as the frame profile) |
| `grid_clearance`, `grid_offset` | the distance from the sash edge, and the position across the sash |

Rules: bars are spaced **evenly** across the region; **vertical bars run whole**, **horizontal bars run between the vertical bars' faces** (butt joints, no
overlap, the volume of every bar is counted once). Each sash has its own grid; a per-sash count (`sash:s1:grid_h`) overrides the window's. A count above **20**, or one
that would leave a pane smaller than **20 mm**, is refused with the number that fits. The grid is rebuilt automatically when the window is resized, when its type
changes, and moves with the sash as one rigid body. The glazing area and the window's quantities do not change.

**Region.** For a generated panel the region is the sash. For a custom panel it is the panel's own *glazing region* when the file has an object whose name contains
"glazing" or "glass" (or the tag `panel:role glazing`);
otherwise the grid is refused until the person **confirms a rectangle** (`panel_glazing`: left, bottom, right, top in mm from the leaf centre). The panel's whole
bounding box is never used.

## 6. Limits that are not hidden

* **One material per object.** SGEO stores one material per object, so the bars share the window's material (there is no separate bar material row), and a
  multi-material panel file is built in the element's one material (the groups in the file are shown for information).
* **Imported panels are tessellated.** An imported SGEO family is not regenerated parametrically; its fitted mesh is used.
* **Smaller panels (intrinsic fit)** swing about the sash edge: the arc radius is the sash rectangle, not the panel.
* **Door panels:** one leaf only. A door with several leaves or a sliding door is refused with a message (use the generated leaves). If a door that has a custom panel is
  changed into a sliding or several-leaved door, the panel is removed with a note in the same undoable step.
* **SDRW profile joins** use the profile's overall width.
* Older documents say that windows have no sliding or tilt-and-turn behaviour (`docs/SPADRA_completion_report.md`, `docs/PARAMETRIC_MODELING.md`). That is superseded by
  this page.

## 7. Migration

Projects made before this work open unchanged: a window without the new keys is read as a casement or fixed window exactly as before (`simple_window`), and no
geometry changes until a new property is set. `manifest["panel_assets"]` is added empty when a project is opened. Nothing is rewritten on open.

## 8. How it was checked

Python (from the repository root, with `PYTHONPATH` set to it; the `tvenv` environment of the test VM):

```
python -m unittest applications.SPADRA.tests.test_window_operation applications.SPADRA.tests.test_window_panels applications.SPADRA.tests.test_glazing_grid
python -m applications.SPADRA.tests.measure_window_performance
```

Client: `tsc -p tsconfig.json --noEmit` and `tsx --test tests_ts/*.test.ts`. The SGEO fixtures used by the tests are real packages written by the library
(`tests/fixtures/panels/`, built by `tests/make_panel_fixtures.py`).
