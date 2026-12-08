# SPADRA windows and doors: delivery report and acceptance matrix (07-12-2026)

Repository: `G:\GAIA\AI\SLAI`, application `applications\SPADRA`. Nothing has been committed or pushed. `applications/SPADRA` is untracked in this repository's git, so there is no
git revision to diff against; the changed-file register below comes from file modification times (today), and the pre-existing state is described in section 1.

## 1. Revision, architecture, gaps found first

* **Model.** `project.model` is an SGEO document; SPADRA semantics live in `spadra:` metadata and `regenerate_wall` rebuilds every opening hosted in a wall. Commands are
  registered with `@command`; a refused command rolls back whole, and the manifest is cloned into the undo snapshot.
* **Before this work** a window was one box (casement or fixed, hinge + swing only); door leaves had swing and sliding shapes; there was no panel asset, no glazing grid,
  and window plan symbols had no sliding or tilt shapes. Older documents (`docs/SPADRA_completion_report.md`, `docs/PARAMETRIC_MODELING.md`) still say windows have no sliding or
  tilt-and-turn behaviour; `docs/WINDOWS_AND_DOORS.md` supersedes them.
* **Architecture added.** `window_ops.py` (descriptors, motion transform, type changes, mirror), `panel_assets.py` (import, validation, fit, embedding, scope, replace),
  `glazing_grid.py` (bars, regions, limits), property rows in `elements.py`, three commands and one read-only route, schedule columns, and the client row, picker and symbol painting.

## 2. Acceptance matrix

Status: **passed** = automated test run and green here; **blocked** = cannot be run in this environment; **not verified** = no evidence either way.
Gate numbers group the spec's gates as delivered here (the grouping is mine, so match them to your own list by the topic).

| Gate | What | Status | Evidence |
|---|---|---|---|
| A01 | Custom panel: browse, validate, preview, assign, replace, remove; cancel and refused file change nothing | **passed** (server) · GUI **not verified** | `test_window_panels` (Import, Validation, Scope), `/api/panel/inspect`; the client dialog is typechecked, not clicked |
| A02 | Seven window types, exclusive tilt-and-turn modes, operability separate from state, atomic type change | **passed** | `test_window_operation` (19) |
| A03 | One definition drives 3D, plan, section, elevation; flips, mirror, interior side; sheets and exports read the same shapes | **passed** (data) · painting **not verified** visually | `test_window_operation`, `test_opening_direction`, `test_documentation`, `tests_ts/window_ui.test.ts`; canvas and SVG painting not looked at |
| A04 | Panel fit (`intrinsic`/`contain`), rotation, mirror, offsets, impossible fit gives an actionable message | **passed** | `test_window_panels` (Fit, Orientation) |
| A05 | Portability, identity and revision, undo, save and reopen, damaged and missing assets | **passed** | `test_window_panels` (Persistence), `test_glazing_grid.Persistence` |
| A06 | Mirror, duplicate, flip wall, material, schedules, host cut unchanged by the panel | **passed** | `test_window_panels` (Operation, Schedules), `test_mirroring`, `test_documentation` |
| A07 | Grid counts (H+1 rows by V+1 columns), even spacing, butt joints with exact volume, per-sash grids, limits | **passed** | `test_glazing_grid` Counts, Limits |
| A08 | Grid regions for custom panels (explicit region, confirmed rectangle, never the bounding box), `.sdrw` profile, automatic update | **passed** with the caveat below | `test_glazing_grid` CustomPanels, Profiles, Updates |
| A09 | Properties groups, type icons, multi-select, type or instance scope, no mutation on cancel | **passed** (server and typecheck) · GUI **not verified** | `tsc` clean; 430 client tests; the picker, dialog and rectangle row were never rendered in a browser |
| A10 | Performance and host regression (curtain walls, doors, windows) | **passed** | `measure_window_performance.py`, `test_glazing_grid.CurtainWallHost`, `test_curtainwall*` |

## 3. Commands and counts

Run in the test VM, from the repository root with `PYTHONPATH` set to it, `tvenv` Python.

| Command | Result |
|---|---|
| `python -m unittest applications.SPADRA.tests.test_window_operation applications.SPADRA.tests.test_window_panels applications.SPADRA.tests.test_glazing_grid` | **48 + 23 + 19 = 90 tests, OK** (window_operation 19, window_panels 48, glazing_grid 23) |
| Every other `applications/SPADRA/tests/test_*.py`, one module at a time (145 modules, excluding the six listed below) | **2857 tests, all OK** (5 modules skip a few tests) |
| `test_api` · `test_modeller_sunflower` | 24 and 8 tests, OK (each takes about two minutes) |
| `tsc -p tsconfig.json --noEmit` | no errors |
| `tsx --test tests_ts/*.test.ts` | **430 tests, 430 pass** (3 are new, `window_ui.test.ts`) |
| `node ../tools/build/build-static.mjs` | built `dist/` (build output, not tracked); `test_startup` (38) and `test_utils` (15) then pass |

**Fixed along the way (mine):** `test_documentation` expected the old door schedule header (a *Panel* column was added; updated), and `test_elements` caught that the Panel row
could not be applied through the generic property setter (it now can).

**Pre-existing or environmental failures, kept apart**

* `test_forms` and `test_foundations` failed in the VM only because `trimesh`, `scipy`, `manifold3d` and `shapely` were missing; after installing them in the VM they pass (54 and 45).
* `test_reconstruct`: 5 raster-plan tests error with "Reconstruction from this source is not available" (no raster reading libraries in the VM); the other 24 pass.
* **Not run to completion, not verified:** `test_bundle` (builds a package; the client build needs the Windows toolchain), `test_regulation` and `test_impact` (each longer than the VM's 3-minute call limit
  when run whole; 14 of 22 `test_impact` tests passed individually, the rest timed out at 160 s and were not re-run). None of the three touches openings, but that is my reading of them, not a run.

## 4. Performance (A10)

`docs/window_performance_measurement.txt` (best of 7, regeneration of the host wall, milliseconds):

| Case | ms |
|---|---|
| Wall with one plain window | 13.9 |
| + custom panel, first build (mesh decoded) | 18.3 |
| + custom panel, mesh cached | 15.6 |
| + custom panel and 3 × 3 grid | 28.7 |
| Resize with a contain-fit panel (re-fitted) | 33.8 |
| Paired casement with a 2 × 2 grid in each sash | 30.0 |

Invalidation is **per wall**, as for every other hosted opening (`regenerate_wall` rebuilds that wall's openings); the imported mesh is cached by asset id and revision
(an LRU), so a resize recomputes the fit from the cached mesh and does not decode the file again. There is no finer, per-sash invalidation inside a wall.

## 5. Gaps and blockers (stated plainly)

1. **No GUI verification.** The Panel geometry row and its dialog, the type pictures, the glazing rectangle row and the painting of window shapes in plan and on sheets were written and
   typechecked, not seen in a browser. The test VM cannot open the app in a browser. Manual check (about 5 minutes): start SPADRA, add a wall and a window; (1) press each of the seven pictures
   and set *Shown in 3D* to Open, check plan, elevation and a placed sheet agree; (2) Panel / Leaf › Browse… with `tests/fixtures/panels/panel_glazed.sgeo`, check the preview, Cancel, then Use;
   (3) Glazing grid On, 2 and 2 bars, resize the window, Undo.
2. **No standalone `.sdrw` fixture file.** The `.sdrw` profile for bars is tested with a closed profile drawn into the project's own drawing by command, which is the same path the frame profile
   workflow uses; a separately authored `.sdrw` file was not loaded. The `.sgeo` fixtures are real packages written by the SGEO library, not third-party assets.
3. **One material per object (SGEO).** Bars take the window's material; a multi-material panel file is built in the element's one material. No separate bar material row exists for that reason.
4. **Imported panels are tessellated**, not parametric; smaller panels (intrinsic fit) swing about the sash edge.
5. **Doors:** custom panels are single hinged leaves only; sliding and several-leaf doors are refused (and an existing panel is removed with a note if the door becomes one).
6. **Property groups.** The groups are *Host / Placement*, *Panel / Leaf*, *Operation*, *Glazing grid* and *Appearance* (Dimensions are the top rows); the frame is the separate opening-profile
   workflow, so there is no *Frame* group on the window itself.
7. **Schedules.** The window schedule gained *Hand*, *Panel* and *Grid* columns and the door schedule a *Panel* column, so exported CSV files have extra columns compared with before.

## 6. Changed-file register (application folder `applications/SPADRA`)

New: `window_ops.py`, `panel_assets.py`, `glazing_grid.py`, `src/client/panel_ui.ts`, `docs/WINDOWS_AND_DOORS.md`, `docs/window_performance_measurement.txt`,
`tests/test_window_operation.py`, `tests/test_window_panels.py`, `tests/test_glazing_grid.py`, `tests/make_panel_fixtures.py`, `tests/measure_window_performance.py`,
`tests/fixtures/panels/*.sgeo` (6), `tests_ts/window_ui.test.ts`.

Changed: `elements.py`, `project.py` (three commands, `panel_assets` default, prune, the *Opening indications* label), `routes.py` (`POST /api/panel/inspect`), `documentation.py`
(schedule columns, window symbol segments), `mirroring.py`, `README.md`, `docs/USER_GUIDE.md`, `tests/test_documentation.py` (expected door header), `src/client/properties.ts`,
`src/client/types.ts`, `src/client/icons.ts` (seven window pictures), `src/client/spadra.css`, `src/client/view2d.ts` and `src/client/sheet.ts` (window shapes).

Removed: my scratch folder `SPADRA_output/_patch_tmp`. `dist/` was rebuilt (ignored build output).

## 7. Commit

Not committed and not pushed. If you want a commit, tell me and I will make one with a message listing the above; I will not push without your explicit word.
