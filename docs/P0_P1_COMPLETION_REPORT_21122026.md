# SPADRA — P0/P1 completion report (2026-12-21)

Request: implement `SPADRA_Research_Implementation_Prompt_2026-12-18.md` (typed numeric integrity, spatial feasibility, authoritative feedback, recovery integrity, and construction-feature recovery from meshes and point clouds), with a benchmark, and match the GitHub repository to the desktop.

Everything below was measured on this code. Where something was **not** run or is a limit, it says so (see *What was not done* and *Limits*).

## 1. Evidence of the starting state

| Item | Value |
|---|---|
| SPADRA repository | `https://github.com/The-Outsider-97/SPADRA.git`, nested at `applications/SPADRA/.git` of the SLAI desktop folder |
| Local branch / HEAD before the work | `claude/review-gpt-dimensions-regulation-20261202`, `b9f89aa` (2026-12-02), working tree mostly uncommitted |
| `origin/main` | `9dac4f4` (2026-12-18), 24 commits ahead of the merge-base `7f8ba51` |
| Desktop tree vs `origin/main` | equal, except the desktop-only Fluff Creature game export (`modeller/gameexport.py` and edits to `modeller/{api,model,ops,render}.py`); `tests/routes.py` existed only on GitHub and was restored |
| SLAI | branch `desktop-sync-20261204`, `c8c30da9` (2026-12-15), 45 commits behind `origin/SLAI-v.2.5` (`ffc6e109`). SLAI was **not modified**; SPADRA is not tracked by SLAI |
| Baseline suite | 161 Python test modules, 3094 tests, 15 skipped (missing optional packages), before the work |
| Environment | Linux VM, Python 3.10.12, numpy 2.2.6, 4 CPUs, Node 22 |

The two research manuscripts named in the prompt (NumCAD, "Beyond the Final Surface") were **not** treated as evidence and no code was copied from outside. Their claims remain unverified here; nothing in this work depends on them.

## 2. Requirement matrix

| Prompt requirement | Where | Status |
|---|---|---|
| Typed numeric integrity, extending existing mechanisms (no second schema) | `numerics.py`: payload scan, SGEO-evaluated `quantity()` (unit and dimension checked), `describe()` for structured command errors; `Project.execute` calls it first | Done |
| Spatial feasibility without banning partial or through-cut features | `supervised.py` `spatial.opening_outside_host` proposal (uses `elements.opening_clearances`); a host is checked, a cut that is meant to go through is not refused | Done |
| Authoritative feedback loop (propose → preflight → isolated run → verify → commit or atomic rollback), structured errors, bounded retries, approval for confirmed dimensions | `supervised.run(..., protect, approve_changes, expected_revision, cancel)`; statuses `needs_approval`, `cancelled`, `rolled_back`, `committed` | Done |
| Recovery integrity (rollback, undo/redo, autosave, revision-bound writes) | `expected_revision` on the supervised commit and on the new accept route; unchanged `Project.execute` rollback/undo | Done (autosave itself was not changed; see Limits) |
| Associate disconnected regions without merging by proximity | `recon_features._associate`: coplanar regions grouped on evidence; one fitted cylinder split into holes by non-overlapping axial ranges, reported in `not_merged` with the alternative reading | Done |
| observed / candidate / validated / accepted | report `state`, `candidate.state`; `accepted` is set only by the accept route | Done |
| Editable SDRW/SGEO features | the accepted candidate becomes Modeller parameters, a profile body, an `extrude` bound to `BaseHeight`, and hole cylinders with `boolean subtract` modifiers (one atomic op `apply_reconstruction`) | Done (Modeller features; no SDRW export of the candidate was added) |
| Bounded deterministic least-squares refinement | `_refine_cylinder`: `scipy.optimize.least_squares`, bounded, seeded, time-capped, cancellable, never accepted if worse | Done |
| BIM-aware UI | `src/client/recon_features_ui.ts`, toolbar item Model → *Recover features*: plan-view overlay, per-hole evidence, associations and kept-apart pieces, residuals, state badge, Accept | Done (no browser run; see below) |
| Report fragmentation and false merges separately | `score_features`; benchmark reports `fragmentation_total` and `false_merges_total` | Done |
| P2 research gates | evaluated after P0/P1 | **Deferred** (section 6) |
| ~350 native fixtures (200/100/50), gates, separate metrics, baseline comparison | `tests/benchmark_p0_p1.py`; manifest and results in `docs/` | Done (section 4) |
| Completion report, docs, migration notes, honest limits | this file, `docs/USER_GUIDE.md`, `README.md` | Done |

## 3. What changed (all under `applications/SPADRA/`)

New: `numerics.py`, `recon_features.py`, `modeller/recon_apply.py`, `src/client/recon_features_ui.ts`, `tests/test_numerics.py`, `tests/test_recon_features.py`, `tests/recon_part_fixtures.py`, `tests/benchmark_p0_p1.py`, `tests_ts/recon_features_ui.test.ts`, the two benchmark JSON files in `docs/`.
Modified: `project.py` (finite-number gate and structured `BadRequest` details), `supervised.py`, `routes.py` (3 routes, new `/api/exec/run` fields), `elements.py` (`opening_clearances`), `modeller/session.py` (registers the op), `src/client/shell.ts` (toolbar item), `dist/` (rebuilt; `dist/` is git-ignored except for files already tracked).

### A defect found in `origin/main` and fixed
`supervised.run` rolled back **every** successful creation command (`commit.nondeterministic`): it compared the fingerprint of an element created in the scratch copy with the id it had there, but the real commit gives the element a different id. Measured on the baseline: 0 of 10 valid door/window placements committed (all `rolled_back`). Fixed by pairing scratch and real ids by position; now 10 of 10 commit.

### Two mistakes of mine found and corrected during verification
- The payload-wide magnitude cap (1e12) rejected a legitimate 6.3 m³ volume in mm³ (`test_modeller_api` failed). The payload gate is now a separate `PAYLOAD_LIMIT = 1e18` (overflow/garbage only); typed SI quantities keep the 1e12 bound. A test covers both.
- My new `tests/recon_fixtures.py` overwrote an existing file with the same name used by `test_reconstruct`. The original was restored from `origin/main` and mine renamed `tests/recon_part_fixtures.py`.

## 4. Verification

### Tests
| Suite | Result |
|---|---|
| Python, 163 modules | 162 modules run as separate `python -m unittest` processes: 3149 tests, all OK, 5 skipped. `test_impact` (22 tests) was run by class and in a split run (below): all OK. Total about 3171 tests, 0 failures |
| `test_impact.Evaluation` | Takes over 170 s per call on this mount because `impact.learned_prediction` globs the whole app folder, including `node_modules`, for every case (existing behaviour, not changed). I ran all 129 cases once with that probe cached (runner only, repo code unchanged): 129 operations, 122 measured, 7 refused as predicted empty, 0 predictions outside bounds, 0 unexplained refusals, oracle 40 of 40. These are the same assertions the five tests make |
| TypeScript typecheck | `tsc -p tsconfig.json`: clean |
| TypeScript unit tests | `tsx --test tests_ts/*.test.ts`: 436 passed, 0 failed (5 new) |
| Client build | `node ../tools/build/build-static.mjs`: built |
| Browser (Playwright) e2e | **Not run**: no browser is installed in the sandbox |
| Windows / Python 3.13 | **Not run** |

New tests: `test_numerics` (22), `test_recon_features` (33), `recon_features_ui.test.ts` (5).

### Benchmark (`tests/benchmark_p0_p1.py`; 350 fixtures, seed 20261218; results in `docs/P0_P1_BENCHMARK_RESULTS_21122026.json`, fixture list and input digests in `docs/P0_P1_BENCHMARK_MANIFEST_21122026.json`)
The same file ran on a checkout of `origin/main` as the baseline. A capability the baseline lacks is *absent*, not failed. No single score is formed.

**Numeric (200: 160 invalid inputs into 12 real commands, 40 valid extremes)**

| | Baseline | Now |
|---|---|---|
| Invalid inputs rejected | 160/160 | 160/160 |
| State unchanged after rejection | 160/160 | 160/160 |
| Error names operation, parameter, expected, actual, remediation | 0/160 | 160/160 |
| Offending parameter named | 153/160 | 160/160 |
| Valid extremes accepted | 40/40 | 40/40 |
| Crashes | 0 | 0 |

**BIM / transaction (50)**

| | Baseline | Now |
|---|---|---|
| Valid opening placements committed through `supervised.run` | 0/10 (all falsely rolled back) | 10/10 |
| Opening beyond its host wall: held for confirmation / refused | 0 / 1 | 9 / 1; after confirmation 9/9 inside the wall; none silently clipped |
| Protected elements held for approval, unchanged until approved, committed after approval | capability absent | 10/10, 10/10, 10/10 |
| Locked-dimension changes | 0 | 0 (5 refused, 5 moved with the locked value held) |
| Stale-revision write rejected, state unchanged | 10/10 (via `Project.execute` only) | 10/10 (also through the supervised pipeline) |
| NaN refused, rollback exact, undo/redo exact, save/reopen equal | 10/10 each | 10/10 each |

**Recovery (100; no baseline: the capability did not exist)**

| | Result |
|---|---|
| In scope (80 fixtures, 143 true holes) | 142 recovered: recall 0.994, precision 1.0 |
| Fragmentation / false merges | 0 / 0 |
| Recall by family | exact meshes, polygons, oriented clouds, coaxial opposed holes 1.0; unoriented clouds 0.95 |
| Below the sampling resolution (10 fixtures, holes of radius 0.6–1.6 mm) | recall 0.4; 0 invented holes |
| Out of scope (10: bosses, cavities, curved or non-convex shapes) | 0 invented holes; 5 candidates built, **0 validated** |
| Candidates validated | 83 of 95; every validated one is a closed solid |
| IoU on the 50 exact meshes that have one | min 0.99995, median 0.99999; 50/50 ≥ 0.99 |
| Chamfer of validated candidates (fixture units, mm) | median 0.157, p95 0.308, max 0.361 |
| Hausdorff of validated candidates | median 0.62, p95 1.77, max 2.25 |
| 95th-percentile surface distance of validated candidates | median 0.31, p95 0.91, max 1.05 |
| Unvalidated candidates (12) | Chamfer up to 2.74 and Hausdorff up to 30 — they fail the gates, as intended |
| Latency | analysis median 1.0 s, p95 1.5 s; analysis plus validation median 3.4 s, p95 8.9 s |
| Peak memory (traced, 15 sampled fixtures) | median 66 MB, max 81 MB |

Gates in the prompt: 100% validity of accepted geometry — met (0 validated candidates that are not closed solids; the accept route refuses a failed validation unless the caller explicitly overrides); IoU ≥ 0.99 on exact synthetic cases — met (50/50); zero locked-dimension changes — met (0).

What "validated" means: the rebuilt part agrees with the input to the stated tolerance (Chamfer, 95th percentile, no input left unexplained, nothing invented, IoU when the input is a closed mesh). It is **not** a statement about the true original part: a hole below the sampling resolution is not seen, so a candidate without it can validate. The gate thresholds are engineering choices, written in `modeller/recon_apply.GATES`; they were adjusted once during development after a candidate missing an 8 mm-deep blind hole passed IoU and Chamfer alone (the "explained" and "not invented" gates were added), and that case is a test.

## 5. Migration notes
- `Project.execute` now refuses `NaN`, infinities and numbers beyond 1e18 anywhere in a request, before the command runs (nothing changes). A `BadRequest` from a command now carries `details.issues[]` with `op`, `parameter`, `expected`, `actual`, `remediation` and `details.operation`. Existing messages are unchanged; clients reading `details` get more keys.
- `supervised.run` accepts `protect`, `approve_changes`, `expected_revision`, `cancel`, and can return `needs_approval` and `cancelled`. Callers that ignore the new statuses should treat anything other than `committed` as "not applied". `/api/exec/run` passes the first three.
- New routes: `POST /api/reconstruct/features/analyze` (read-only), `…/preview`, `…/accept` (requires a Modeller `session`, `expected_revision`; 409 on a stale revision or a failed validation).
- New Modeller op `apply_reconstruction` (one undo step); the candidate's unit must equal the model's unit.
- New files and one rename: nothing existing was renamed; `tests/recon_fixtures.py` is unchanged from `origin/main`.
- No data format changed; projects saved before open as before.

## 6. P2 research gates: deferred
The prompt says to evaluate research ideas only after P0/P1 and to defer them when the evidence is insufficient. It is insufficient: both manuscripts are unverified, no implementation was available to compare, and the synthetic fixtures here do not stand in for real scans. Nothing from them is used or claimed.

## 7. What was not done
- No browser (e2e) run, no Windows or Python 3.13 run, no real-world scan data (all recovery fixtures are synthetic, generated with trimesh and manifold3d).
- The recovery UI was built and unit-tested (parsing, labels, metrics text) and type-checked, but not exercised by hand in a browser.
- No SDRW/SGEO file is written from a recovered candidate; the editable result lives as Modeller parameters, bodies and modifiers.
- SLAI was not touched; the desktop SLAI branch remains 45 commits behind `origin/SLAI-v.2.5`.

## 8. Limits (kept honest)
- Scope is **prismatic parts**: one convex footprint extruded between two parallel planes, with holes parallel to the extrusion. Bosses, oblique holes, internal cavities, curved or non-convex outlines are reported as `unsupported` with the measured reason, never guessed.
- Features smaller than the sampling resolution are missed (recall 0.4 on the below-resolution fixtures).
- For a point cloud without oriented normals, "hole or boss" is decided by the prism hypothesis (recorded in `evidence.polarity_basis`); one of ten such fixtures lost a hole.
- IoU is unavailable for point-cloud inputs (not a closed solid); validation then rests on the distance and coverage gates.
- Equal shape is not proof of design history: the candidate is one editable reconstruction, and alternatives are listed where the evidence allows more than one.
- Unguarded commands still behave as before: `model.add_door` / `add_window` through `Project.execute` silently clamp an offset beyond the wall (9 of 9 benchmark fixtures, baseline and now); only the supervised path asks first. Unknown keys in a command's parameters are silently ignored (the benchmark hit this with a misspelt `height` for a beam).
- Autosave was not changed and not benchmarked beyond save/reopen equality.
- Tolerances (`numerics.TOLERANCES`) and the recovery gates are engineering choices with stated reasons, not standards.

## 9. GitHub sync
The work is committed locally as one fast-forward commit on top of `origin/main` (`9dac4f4`), on branch `desktop-sync-20261221` of `applications/SPADRA/.git`. The working tree equals that commit (`git status` clean), and `origin/main...HEAD` is 0 behind, 1 ahead. **It has not been pushed**: the sandbox this work ran in allows `git fetch` and clone but refuses `git push` (HTTP 403, "only git clone, git fetch and plain downloads from GitHub work here"), and a second route through a push-enabled repository attachment was declined. To finish, run from the SPADRA folder on your own computer:

`git push origin desktop-sync-20261221:main`

The commit has no force and rewrites no history. It also carries the desktop-only Fluff Creature game export, and `tests/routes.py` (an old copy of `routes.py` that exists only on GitHub) was restored, not deleted. The previous local branch `claude/review-gpt-dimensions-regulation-20261202` was left untouched. No `.env` or credential file is in the commit.
