# SPADRA — feature recovery, face identity and readiness checks (2026-12-25)

Request: implement `SPADRA_Research_Implementation_Prompt_2026-12-25.md` in the desktop repository, without placeholders or made-up results.

Labels: **implemented** (code and tests exist), **verified** (measured in this work), **deferred** (deliberately not started), **blocked** (cannot be done here).

## 1. In short

- A mesh, a B-rep or a body in Modeller is read into nested extrusions and revolutions, shown in 3D, changed if wanted, and accepted as one editable part. On 100 test solids 96 came out validated; before this work 9 did. None was wrongly called validated.
- Faces keep their identity through Booleans. In 40 reference tests all 40 now hold; before, 8 held, 16 were lost and 16 silently pointed to **another** face.
- **Simulation check** tells you whether a part can go to a mesher. SPADRA has no finite-element solver, so it never reports a stress, a safety factor or a pass.
- Clashes are measured on the solids instead of on bounding boxes, in Modeller and in the project's own check.

## 2. Starting state

| Item | Value |
|---|---|
| SPADRA, desktop | branch `desktop-sync-20261221`, HEAD `b2b3317`, with uncommitted work; that uncommitted state is the baseline for everything here |
| SPADRA, GitHub `main` | `39fb5b186bf6f1b6eabaf9a363035957871bdcbf` (the same as in the prompt) |
| SLAI, desktop | branch `desktop-sync-20261204`, `c8c30da9`; **not modified** |
| SLAI, GitHub | `SLAI-v.2.5` `68c920c4`, `main` `8b14b871` |
| Baseline Python tests | 113 modules, 3,358 tests, all passed |
| Commit, push, merge | **none made**; the work is in the desktop folder, uncommitted |

Defects found in the existing code and proven with a script before they were changed:

| Defect | Effect | Now |
|---|---|---|
| Boolean results had numbered faces (`bool:26`) | after a change of the tool a stored reference stayed "ok" but meant another face | names come from the original face |
| A reference made before a Boolean was lost by it | supports, dimensions and voids lost their face | the reference survives |
| A recovered plate made thicker | its through holes became closed cavities (176,922 instead of 175,979 mm³ at 30 mm) | tools follow the plate |
| A recovered part that was moved | its hole tools stayed behind and the holes vanished | the part is one object |
| Validator | called a sound counterbore self-intersecting | two faces that meet in one point no longer count as crossing |
| Face with a hole near one end | could not be triangulated | fixed |
| `true` as a size | accepted as 1 | refused |
| B-reps in a plain `.sgeo` | skipped when opened in Modeller | opened and kept exactly |
| "2 pieces" for a drilled plate | the wall of a hole was counted as a separate piece | counted as one |
| Project clash check | reported a table standing in a doorway | measured on the solids |

## 3. What was built

| Prompt | Where | Status |
|---|---|---|
| P0.1 Feature references and face lineage | `modeller/lineage.py` (new), `modifiers.py`, `topo.py`, `model.py` | implemented, verified. Pieces that cannot be told apart are marked ambiguous; a removed face is reported lost. Older files keep their old names, so their references keep their meaning |
| P0.2 Authoritative execution and rollback | the existing `Session.run` transaction, stricter arguments in `ops.py`, `set_sketch`; the server compares a candidate with its source again on accept | implemented, verified |
| P0.3 Simulation boundary | `modeller/readiness.py` (new) | implemented, verified: simulation is always *not assessed* |
| P0.4 Untrusted input, limits, stale revisions | size, depth, count and time limits in `recon_solid.py`; candidate check in `recon_apply.py`; `expected_revision`; cancel by token | implemented, verified |
| P1.1 Recursive recovery | `recon_solid.py`, `recon_recover.py`, `modeller/feature.py` (new); `recon_apply.py`, `recon_export.py`, `routes.py` | implemented, verified |
| P1.1 Preview, picking, editing, ambiguity | `feature_view.ts`, `modeller_checks.ts` (new); `recon_features_ui.ts`, `modeller_ui.ts`, `profiler_ui.ts` | implemented, verified in a real browser |
| P1.1 Sketches in Profiler and `.sdrw` | `interop.py` (`sketch_session`, `rings_from_sketch`, `set_sketch`) | implemented, verified: a round trip without a change changes nothing |
| P1.2 Readiness steps | operation `readiness`: specification, operations, solid, mesh, supports and loads, simulation, provenance | implemented, verified |
| P1.3 Labelled mesh and interference | operations `labelled_mesh` and `interference`; `checks.py` | implemented, verified |
| P2 Learned models, GPU or differentiable kernel, volume meshing and FEM | — | **deferred**, no dummy code. FEM is also **blocked**: neither SLAI, SPADRA nor the installed packages contain a mesher or solver |

Reused, not rebuilt: SGEO (Boolean, tessellation, B-rep records), SLAI's spatial collision module (box sweep, exact mesh distance), Modeller's transactions, parameters and rasterizer, Profiler, and the existing plate reader for point lists and drilled plates.

### From the papers to the code

| Paper | Idea used | Not used |
|---|---|---|
| ReFT, arXiv 2612.33158 | recovery by recursion: find a main feature, then solve what is left over and what is too much in the same way; every feature keeps its source faces | the learned parts |
| PhysCAD, arXiv 2612.35089 | separate steps from specification to simulation, each with its own verdict | fine-tuning and the FEM pass rate |
| TorchCAD, arXiv 2612.37246 | faces traced through the CSG tree, labelled meshes, interference checks | a GPU or differentiable kernel |

These are new preprints. The abstracts of PhysCAD and TorchCAD were read on arXiv; the ReFT page could not be opened, so for it only the description in your prompt was used. No code was copied, and none of their figures is a result of SPADRA.

## 4. Measurements

`python -m applications.SPADRA.tests.benchmark_features --out DIR`, on a Linux machine with 2 processors, Python 3.12. *Before* is the desktop state without this work, same cases, same machine. All results: [FEATURE_RECOVERY_BENCHMARK_25122026.json](FEATURE_RECOVERY_BENCHMARK_25122026.json).

| Group | Cases | Before | After |
|---|---|---|---|
| Reconstruction | 100 | 9 validated, 30 not matching, 37 refused, 24 not possible (B-rep input) | **96 validated**, 4 not matching |
| Transactions | 60 | 55 right, 2 wrongly accepted, 3 not available | **60 right** |
| Readiness | 40 | not available | **40 right** |
| Persistence of references | 40 | 8 right, 16 lost, 16 on another face | **40 right** |

"Wrongly accepted" is counted separately everywhere; after this work it is **0** in all groups.

| Reconstruction, after | Value |
|---|---|
| Shared volume (IoU), median and worst | 1.0000 and 0.9930 (the worst is a torus: the source mesh is coarser than the exact ring) |
| Volume error, median and worst | 2·10⁻¹¹ and 0.7 % |
| Hausdorff and Chamfer distance, median | 0.38 mm and 0.10 mm on parts of about 60–160 mm (points are sampled, so these do not reach zero) |
| Rounds: found that exist, existing that were found | 95 % and 100 % |
| Features per part, median and most | 2 and 7 |
| Main size changed by 25 % afterwards, still a valid solid | 85 of 85 |
| Time, median and 95th percentile | 3.8 s and 16.3 s (before: 2.2 s and 7.5 s, for far fewer results) |

The four that failed are random parts whose pockets, pins and slots almost coincide. They are reported as not validated or as impossible to build, with the reason.

| Speed (median) | Before | After |
|---|---|---|
| Resize a box | 0.47 ms | 0.57 ms |
| Resize a plate with one hole | 8.8 ms | 10.0 ms |
| Resize a plate with 25 holes | 3,374 ms | 2,571 ms |
| Save and open | 29 ms | 29 ms |

Highest memory use in the reconstruction group: 325 MB before, 515 MB after.

## 5. Tests

All on Linux, on the final code:

| Check | Result |
|---|---|
| Python (`tests/test_*.py`) | 116 modules, 3,438 tests: **0 failed**, 8 skipped because they need Windows or something not installed here |
| Client unit tests (`npm test`) | 479 passed |
| `npm run typecheck`, `npm run build` | passed |
| Browser tests (`tests_e2e`, real Chromium) | 40 suites, 361 tests, all passed. The last change after that run was to the self-intersection check in `validate.py` (speed only, same answers); 8 suites (72 tests), including Modeller, Profiler and feature recovery, were run again after it and passed |
| `compat_gate --moving` | passed |
| `compat_gate --pinned` | **fails, for a reason outside this work**: the desktop's own `applications/tools/storage.py` differs from the pinned SLAI release |
| Windows | **not run**. On the desktop folder itself only 61 Modeller tests that need no Boolean library were run (Python 3.10, Linux), all passed |

Errors in this work that the tests and the benchmark caught, now corrected: a first version of the self-intersection check missed two boxes that cross with their sides in one plane; matching faces took minutes on a plate with 25 holes; and alternative readings were described in internal instead of the part's own units.

## 6. Security and limits

- Input is limited to 60,000 triangles, 6 levels, 60 operations and a time budget (30 s, at most 120 s); at most 8 recoveries run at once; each can be stopped. Reaching a limit is reported.
- The client cannot mark anything as validated. The server rebuilds and compares again, and an override is recorded with the part.
- Only extrusions and revolutions are read. Lofts, sweeps, fillets and free-form surfaces are listed as not modelled.
- A triangle mesh has no true curves. A polygon with many sides and a circle look the same.
- The same shape can be built in several ways; the tree is one way, not the original history.
- SGEO evaluates at most 128 parameters and formulas per model. In a part with more, the last features get plain numbers; SPADRA names them.
- Readiness looks at the surface only. No volume mesh is made.
- The shared interface helper `applications/tools/web/src/dom.ts` ignores style names written like `gridTemplateColumns`, so a few older SPADRA dialogs do not get their intended column layout. It is shared SLAI code and was left alone; the new dialogs do not depend on it.

## 7. Files

New: `modeller/lineage.py`, `modeller/feature.py`, `modeller/readiness.py`, `recon_solid.py`, `recon_recover.py`, `src/client/feature_view.ts`, `src/client/modeller_checks.ts`, `tests/solid_fixtures.py`, `tests/test_lineage.py`, `tests/test_feature_tree.py`, `tests/test_readiness.py`, `tests/benchmark_features.py`, `tests_e2e/features.e2e.test.mjs`, this report and its results file.

Changed: `modeller/` (`api`, `brep`, `geom`, `interop`, `model`, `modifiers`, `ops`, `params`, `recon_apply`, `render`, `session`, `sgeo_io`, `topo`, `validate`), `checks.py`, `project.py`, `recon_export.py`, `recon_features.py`, `routes.py`, `validation_layers.py`, four client files, two test files, `README.md`, `docs/USER_GUIDE.md`, `docs/MODELLER.md`, and the built client in `dist/`.
