# Selection across views, and fewer test files (25 December 2026)

## What changed for the user

- Selected elements stay selected in every plan, section, elevation and 3D view, also after a visit to a sheet. When an element is not shown in the new view, the status bar says so, and Delete in a drawing leaves it alone.
- Dragging draws a selection box in every view: to the right takes what is inside, to the left what is touched, Shift adds, Esc clears. A room is only taken when it is wholly inside.
- In a plan, dragging an element still moves it. An unselected floor, roof, foundation or room is boxed over instead; select it first, or drag its edge, to move it.
- In the 3D view the left button now selects. Turning is the middle button, Alt+drag, or dragging the view cube, as in the Modeller. It used to be the left button.
- Delete removes everything selected in one undoable step (new command `model.delete_many`, all or none).

New code: `src/client/box_select.ts`. Changed: `store.ts`, `view2d.ts`, `view3d.ts`, `geom2d.ts`, `shortcuts.ts`, `project.py`.

## Tests

No test was dropped: none was a copy of another, and all of them check code that still exists. Same test names before and after the merge: 3,349 Python and 473 client tests.

| | Files before | Files now |
|---|---:|---:|
| Python tests | 171 | 113 |
| Client tests | 51 | 29 |
| Browser suites | 38 | 39 (`selection` is new) |

Browser suites were not merged: each starts its own SPADRA with its own project, so one failure cannot spoil another.

Removed, because nothing used them: `tests/bench_geometry.py`, `tests/measure_performance.py`, `tests/measure_regulation.py`, `_sf_check_tmp.py`. All removed files are in Git at `39fb5b1`.

Results on Linux: 3,358 Python tests, 0 failed, 6 skipped; 473 client tests passed; 351 browser checks passed. Windows (24 December, before this change): 466 client tests and 342 browser checks passed, 2 skipped; 3,359 Python tests with 4 errors in `test_autosave`, where the test removed a folder that still held a locked file. Fixed in `tests/harness.py`; passes with Windows Python under Wine, still to be repeated on Windows.

## Where a merged test file went

| Now | Was |
|---|---|
| `tests/test_modeller_model.py` | modeller_core, modeller_creation, modeller_order, modeller_array_stacking, modeller_validate_units, modeller_materials, modeller_snap, modeller_move_objects |
| `tests/test_modeller_mesh.py` | modeller_topology, modeller_meshedit, modeller_procedural, modeller_sunflower |
| `tests/test_modeller_transfer.py` | modeller_send_move, modeller_send_colour, modeller_plan_outline, modeller_interop, modeller_game_export |
| `tests/test_doors.py` | door_swing, door_frame_leaf, opening_direction, door_panels, door_kinematics |
| `tests/test_wall_rules.py` | wall_reference, wall_locks, wall_editing, wall_rebuild_writes, flip_wall_references |
| `tests/test_curtainwall_details.py` | curtainwall_connections, curtainwall_openings, curtainwall_spacing, curtainwall_roof_door |
| `tests/test_roof_details.py` | roof_windows, roof_edge_cut, roof_ends |
| `tests/test_drainage.py` | gutter_runs, downpipe_assembly, ground_drainage |
| `tests/test_stairs.py` | stair_design, stair_turning |
| `tests/test_families.py` | fault_injection, family_contract, family_types, family_schedule, family_nl |
| `tests/test_geometry.py` | planar, coords, outline, geometry_properties, geometry_routes, cut_hatching |
| `tests/test_rooms.py` | rooms, room_volume |
| `tests/test_sheets.py` | sheets, sheet_contents |
| `tests/test_proposals.py` | proposals, proposal_lifecycle, design_workflow |
| `tests/test_optimization.py` | optimization, optimization_study, beam_optimization |
| `tests/test_assistance.py` | assistance, assistance_routes |
| `tests/test_scripting.py` | scripting, script_records |
| `tests/test_profiles.py` | profiles, sweep_profile |
| `tests/test_profiler_exchange.py` | profiler_numerics, profiler_api, profiler_transfer |
| `tests/test_viewrange.py` | viewrange, view_range_plan |
| `tests/test_regulation.py` | regulation, regulation_safety |
| `tests/test_format_roundtrip.py` | interop_roundtrip, sdrw_roundtrip, prototype_roundtrip |
| `tests/test_interop.py` | interop, interop_fixtures |
| `tests/test_dimensions_associative.py` | dimensions_associative, dimension_links, drawing_constraints |
| `tests/test_utils.py` | utils, portability |
| `tests_ts/modeller_view.test.ts` | modeller_grid, modeller_world, modeller_views, modeller_colour, modeller_icons, modeller_scene |
| `tests_ts/modeller_input.test.ts` | modeller_forms, modeller_plane, modeller_api |
| `tests_ts/panels_ui.test.ts` | agents_ui, assistance, engineering, materials, repair_ui, window_ui, openable, curtainwall, errors |
| `tests_ts/reconstruction_ui.test.ts` | recon_features_ui, reconstruct_topology_ui |
| `tests_ts/regulation_ui.test.ts` | regulation_ui, regulation_alerts |
| `tests_ts/grid.test.ts` | grid_spacing, grid_snap |
| `tests_ts/editing.test.ts` | box_select, element_move, modify |
| `tests_ts/profiler.test.ts` | profiler_window, profiler_api |
| `tests_ts/files.test.ts` | zip, snapshot, interchange |

## When this is pushed to GitHub

`.gitignore` skips new files in `dist/`, and SPADRA does not start when a built file is missing. Two are not on GitHub yet: `box_select.js` (new) and `recon_features_ui.js` (since 21 December, so a fresh copy from GitHub only works after `npm run build`). Add them with

    git add -f dist/js/SPADRA/src/client/box_select.js dist/js/SPADRA/src/client/recon_features_ui.js
